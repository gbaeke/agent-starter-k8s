"""A small A2A chat client for the terminal; works with any A2A agent.

    python chat.py http://weather-agent:8000

All turns share one contextId (one conversation). When the agent asks for
approval, type `approve` or a reason to reject.
"""

import asyncio
import sys
import uuid

from common.a2a_client import AgentEvent, connect, fetch_card
from common.errors import AppError


def show(event: AgentEvent, answering: bool) -> bool:
    """Print one event; returns whether the answer has started."""
    if event.kind == "token":
        print(("" if answering else "agent > ") + event.text, end="", flush=True)
        return True
    labels = {"status": "  [{}]", "input_required": "agent > {}", "failed": "agent > (failed) {}"}
    if event.kind in labels:
        print(labels[event.kind].format(event.text), flush=True)
    return answering


async def turn(card, context_id: str, text: str, task_id: str | None) -> str | None:
    """Send one message; returns the task id when the agent waits for an approval."""
    answering, pending = False, None
    async with connect(card) as agent:
        async for event in agent.send(context_id, text, task_id):
            answering = show(event, answering)
            pending = event.task_id if event.kind == "input_required" else pending
    print()
    return pending


async def main(url: str) -> None:
    card = await fetch_card(url)
    print(f"Connected to {card.name}: {card.description}\nType a message, or 'exit' to quit.\n")
    context_id, pending = str(uuid.uuid4()), None
    while (text := (await asyncio.to_thread(input, "you > ")).strip()) not in ("exit", "quit"):
        if text:
            try:
                pending = await turn(card, context_id, text, pending)
            except AppError as exc:
                print(f"error: {exc.user_message}\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python chat.py <agent url>")
    asyncio.run(main(sys.argv[1]))
