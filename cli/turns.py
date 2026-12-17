"""One A2A turn as a result record, shared by smoke.py and stress.py."""

import time
from dataclasses import dataclass, field

from common.a2a_client import connect


@dataclass
class TurnResult:
    kind: str = "none"  # the last state: completed, input_required, failed
    task_id: str | None = None
    answer: str = ""
    progress: list[str] = field(default_factory=list)
    apps: list[str] = field(default_factory=list)  # resource URIs of the MCP Apps Views that came back
    prompt: str = ""
    seconds: float = 0.0
    first_token: float | None = None


async def run_turn(card, context_id: str, text: str, task_id: str | None = None) -> TurnResult:
    """Send one message on a new connection (so turns can land on different replicas)."""
    result, start = TurnResult(), time.perf_counter()
    async with connect(card) as agent:
        async for event in agent.send(context_id, text, task_id):
            if event.kind == "token":
                result.answer += event.text
                result.first_token = result.first_token or time.perf_counter() - start
                continue
            if event.kind == "app":
                result.apps.append(str(event.data.get("resourceUri", "")))
                continue
            result.kind, result.task_id = event.kind, event.task_id or result.task_id
            if event.kind == "status":
                result.progress.append(event.text)
            else:
                result.prompt = event.text
    result.seconds = time.perf_counter() - start
    return result
