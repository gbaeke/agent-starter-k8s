"""Wraps the deep agent in the A2A protocol and serves it.

- Agent Card at /.well-known/agent-card.json, JSON-RPC (A2A 1.0) at /
- DELETE /threads/{context_id}: forget a conversation (A2A has no such call)
- GET /healthz for Kubernetes probes

Conversations live in the LangGraph checkpointer, A2A tasks in the A2A task
store, both in this agent's own PostgreSQL database. Nothing is kept in the
process, so any number of replicas can serve any request.
"""

import asyncio
import os
import warnings
from dataclasses import dataclass

import uvicorn
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import DatabaseTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

import known_errors
import threads
from agent import Access, AgentConfig, ModelSettings, build_agent
from common.errors import as_app_error
from common.logs import setup_logging
from common.settings import ConfigError, env_int, env_str, env_url, load_settings
from common.telemetry import TelemetrySettings
from common.validation import parse_uuid
from executor import DeepAgentExecutor
from gateway import EntraToken
from telemetry import AgentIdentity, setup_agent_telemetry

log = setup_logging("weather-agent")
# a2a-sdk redefines its TaskModel when a custom table name is used; harmless.
warnings.filterwarnings("ignore", message=".*TaskModel.*")
MCP_RETRIES, MCP_RETRY_SECONDS = 30, 2


@dataclass(frozen=True)
class Settings:
    agent_config: str
    database_url: str
    public_url: str
    version: str
    port: int
    db_pool_max: int
    mcp_url: str | None
    model: ModelSettings
    token_scope: str | None  # AKS: Entra scope of AI Gateway; the model key is then not used
    tool_prefix: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            agent_config=env_str("AGENT_CONFIG"),
            database_url=env_url("DATABASE_URL", schemes=("postgresql",)),
            public_url=env_url("PUBLIC_URL", "http://localhost:8000"),
            version=env_str("APP_VERSION", "dev"),
            port=env_int("PORT", 8000, lo=1, hi=65535),
            db_pool_max=env_int("DB_POOL_MAX", 5, lo=1, hi=50),
            mcp_url=env_url("MCP_URL") if env_str("MCP_URL", "-") != "-" else None,
            model=ModelSettings(
                model=env_str("MODEL"),  # provider:deployment, e.g. openai:gpt-6-luna
                base_url=env_url("MODEL_BASE_URL", schemes=("https",)),  # https://<account>.openai.azure.com/openai/v1/
                api_key=optional("MODEL_API_KEY"),
            ),
            token_scope=optional("GATEWAY_TOKEN_SCOPE"),  # https://ai.gateway.azure.com/.default
            tool_prefix=optional("MCP_TOOL_PREFIX") or "",  # e.g. weather_: the gateway's tool namespace
        )

    def __post_init__(self) -> None:
        if not (self.model.api_key or self.token_scope):
            raise ConfigError("Set MODEL_API_KEY (direct to Foundry) or GATEWAY_TOKEN_SCOPE (through AI Gateway).")


def optional(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def agent_card(config: AgentConfig, settings: Settings) -> AgentCard:
    return AgentCard(
        name=config.display_name,
        description=config.description,
        version=settings.version,
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        capabilities=AgentCapabilities(streaming=True),
        supported_interfaces=[
            AgentInterface(protocol_binding="JSONRPC", url=settings.public_url, protocol_version="1.0")
        ],
        skills=[
            AgentSkill(
                id=config.name,
                name=config.display_name,
                description=config.description,
                tags=[config.name],
                examples=config.examples,
            )
        ],
    )


async def build_with_retry(config: AgentConfig, access: Access, checkpointer):
    """The MCP server may start after us; retry until its tools load, then give up (the pod restarts)."""
    for attempt in range(1, MCP_RETRIES + 1):
        try:
            return await build_agent(config, access, checkpointer)
        except Exception as exc:  # noqa: BLE001 - logged, retried, and re-raised as RuntimeError below
            log.info("waiting for MCP server attempt=%s error=%s", attempt, type(exc).__name__)
            await asyncio.sleep(MCP_RETRY_SECONDS)
    raise RuntimeError(f"MCP server {config.mcp_url} not reachable after {MCP_RETRIES} attempts")


async def error_response(_request: Request, exc: Exception) -> JSONResponse:
    error = as_app_error(exc, log, known_errors.classify)
    return JSONResponse({"error": error.to_dict()}, status_code=error.status)


def build_app(handler: DefaultRequestHandler, card: AgentCard, stores: threads.Stores) -> Starlette:
    async def delete_thread(request: Request) -> Response:
        context_id = parse_uuid(request.path_params["context_id"], field="Conversation id")
        await threads.forget(stores, [context_id])
        log.info("deleted thread %s", context_id)
        return Response(status_code=204)

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    return Starlette(
        routes=[
            *create_agent_card_routes(card),
            *create_jsonrpc_routes(handler, "/"),
            Route("/threads/{context_id}", delete_thread, methods=["DELETE"]),
            Route("/healthz", healthz, methods=["GET"]),
        ],
        exception_handlers={Exception: error_response},
        # Incoming requests join the caller's trace (W3C traceparent), so the turn's spans sit under the BFF's
        # call. A no-op when telemetry is off. Probes are left out (OTEL_PYTHON_EXCLUDED_URLS), and so are the
        # ASGI send/receive spans: a streamed answer would get one per chunk.
        middleware=[Middleware(OpenTelemetryMiddleware, exclude_spans=["send", "receive"])],
    )


async def main() -> None:
    settings = load_settings(Settings.from_env)
    config = AgentConfig.load(settings.agent_config, settings.mcp_url)
    log.info("starting agent=%s version=%s mcp=%s model=%s via_gateway=%s", config.name, settings.version,
             config.mcp_url, settings.model.model, bool(settings.token_scope))  # fmt: skip
    # Before the agent is built, so its model and MCP clients are instrumented. The id is what Foundry matches
    # traces on (make foundry-register); the name is the graph's own name, which Deep Agents puts in the spans.
    identity = AgentIdentity(f"{config.name}-agent", config.name, config.description, settings.version)
    setup_agent_telemetry(load_settings(TelemetrySettings.from_env), identity)
    token = EntraToken(settings.token_scope) if settings.token_scope else None
    access = Access(settings.model, token, settings.tool_prefix)
    try:
        await serve(config, settings, access)
    finally:
        if token:
            await token.close()


async def serve(config: AgentConfig, settings: Settings, access: Access) -> None:
    async with threads.open_stores(settings.database_url, settings.db_pool_max) as stores:
        agent = await build_with_retry(config, access, stores.checkpointer)
        card = agent_card(config, settings)
        task_store = DatabaseTaskStore(stores.engine, table_name=threads.TASK_TABLE)
        handler = DefaultRequestHandler(
            agent_executor=DeepAgentExecutor(agent, config), task_store=task_store, agent_card=card
        )
        app = build_app(handler, card, stores)
        server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=settings.port, log_level="warning"))
        await server.serve()


if __name__ == "__main__":
    asyncio.run(main())
