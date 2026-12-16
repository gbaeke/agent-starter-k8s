# To do

Open work, most important first. Done items are removed (git history has them); decisions go in the README or
in the plan they belong to.

## Next

- **Authentication on the A2A endpoint.** Anyone who can reach the agent can call it today. Declare a security
  scheme in the Agent Card (Entra ID bearer tokens) and validate the token in the agent; the BFF and the CLI get
  a token for the agent's app registration.
- **Sign-in in the BFF.** Chats belong to an anonymous browser cookie (see *Whose chats* in the README). Replace
  the `OwnerCookie` middleware with Entra ID sign-in (`user:<object id>` as owner) and pass the user's identity
  on to the agent.
- **A second agent that calls this one over A2A**, e.g. a small trip planner that asks the weather agent. Shows
  what "addressable over A2A" buys, and gives a multi-agent trace in Application Insights and Foundry.
- **Evaluation in Foundry** (paused). Two parts: a trace-based evaluation of the agent's recent traces
  (task completion, tool use, coherence), optionally on a schedule; and `make eval`, a fixed set of test
  questions with expectations, run against the agent and scored in Foundry, to compare versions and later gate
  CI. Use the `gpt-6-luna` deployment as judge. Not available for external agents: human evaluation, red teaming.

## AKS

See [AKS.md](AKS.md) for the plan.

- **Bring AKS.md up to date**: the model already runs in Foundry (`infra/main.bicep`), Application Insights and
  the Foundry project exist, and the infrastructure is Bicep.
- **Answer its open questions**: region and DNS name; public internet or internal only; budget for General
  Purpose PostgreSQL and 3–4 nodes.
- **Model through workload identity** instead of the API key in the agent's Secret, then turn off local auth on
  the Foundry account (`disableLocalAuth`).
- **Telemetry exporter with Entra auth** (`azure_monitor_exporter_credential`) instead of the connection string
  alone, once workload identity is there.

## Kubernetes

- **NetworkPolicies**: only the BFF reaches the agent, only the agent reaches the MCP server, only the services
  reach PgBouncer; egress to Azure and Open-Meteo only from the pods that need it.

## Observability

- **Database spans** (optional): psycopg 3 (checkpointer, BFF store) and asyncpg (A2A task store) aren't
  instrumented by the distro. Useful but busy: the checkpointer writes several times per turn.
- **Span link across an approval** (optional): let the approved half of a turn link to the trace that stopped
  at the approval, by storing the trace context with the A2A task. Check first whether Foundry shows links.
- **Remove the `on_interrupt` / `on_resume` log filter** in `agent/telemetry.py` once microsoft-opentelemetry
  implements those LangGraph callbacks (it doesn't in 1.6.1).
