"""Smoke test for the weather agent, end to end.

    python smoke.py http://weather-agent:8000 [runs=2]

Each run is one conversation:
1. asks for the weather; the agent must ask approval for get_weather,
2. approves on a new connection (it may land on the other replica),
3. asks a follow-up that only works if the checkpoint kept the conversation.

Exit code 0 means every run passed.
"""

import asyncio
import sys
import uuid

from common import a2ui
from common.a2a_client import Extras, fetch_card
from turns import TurnResult, run_turn

QUESTION = "What's the weather in Antwerp, Belgium right now?"
FOLLOW_UP = "Which city did I just ask about? Answer with the city name only."


def report(label: str, r: TurnResult) -> None:
    print(f"--- {label}: {r.kind} in {r.seconds:.1f}s")
    for line in r.progress:
        print(f"    [{line}]")
    if r.prompt:
        print(f"    says: {r.prompt}")
    if r.answer:
        print(f"    answer: {r.answer[:300]!r}")


def check(ok: bool, what: str) -> bool:
    print(f"    {'ok  ' if ok else 'FAIL'} {what}")
    return ok


async def one_run(card) -> bool:
    ctx = str(uuid.uuid4())
    print(f"=== conversation {ctx}")
    asked = await run_turn(card, ctx, QUESTION)
    report("ask", asked)
    if not check(asked.kind == "input_required" and "get_weather" in asked.prompt, "asks approval for get_weather"):
        return False
    # This turn says it draws A2UI cards, as the web UI does; the ask before it doesn't, as the CLI.
    draws_cards = Extras(metadata=a2ui.renderer_capabilities())
    approved = await run_turn(card, ctx, "approve", task_id=asked.task_id, extras=draws_cards)
    report("approve (new connection, same task)", approved)
    ok = check(approved.kind == "completed" and approved.task_id == asked.task_id, "approved task completes")
    ok &= check(any("Got the weather" in p for p in approved.progress), "tool ran and returned")
    ok &= check(bool(approved.answer), "streams an answer")
    ok &= check(approved.cards == 1, "sends the forecast card (A2UI)")
    follow = await run_turn(card, ctx, FOLLOW_UP)
    report("follow-up (same context)", follow)
    return ok & check(follow.kind == "completed" and "antwerp" in follow.answer.lower(), "remembers the conversation")


async def main(url: str, runs: int) -> int:
    card = await fetch_card(url)
    print(f"Agent: {card.name} {card.version} at {card.supported_interfaces[0].url}")
    results = [await one_run(card) for _ in range(runs)]
    print("OK" if all(results) else f"FAILED ({results.count(False)} of {runs} runs)")
    return 0 if all(results) else 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(asyncio.run(main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2)))
