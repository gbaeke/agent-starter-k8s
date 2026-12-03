"""Load test: many conversations at once, each approving its tool call on a new connection.

    python stress.py http://weather-agent:8000 [concurrency=5] [conversations=10]

Every turn makes real model calls; keep the numbers modest.
"""

import asyncio
import statistics
import sys
import time
import uuid

from common.a2a_client import fetch_card
from common.errors import AppError
from turns import TurnResult, run_turn

CITIES = ["Antwerp", "Ghent", "Lisbon", "Oslo", "Madrid", "Vienna", "Dublin", "Prague"]


async def conversation(card, n: int) -> list[TurnResult] | str:
    ctx = str(uuid.uuid4())
    try:
        asked = await run_turn(card, ctx, f"What's the weather in {CITIES[n % len(CITIES)]} today?")
        if asked.kind != "input_required":
            return f"expected approval, got {asked.kind}"
        done = await run_turn(card, ctx, "approve", task_id=asked.task_id)
    except AppError as exc:
        return exc.user_message
    return [asked, done] if done.kind == "completed" else f"ended in {done.kind}: {done.prompt[:80]}"


def pct(values: list[float], p: int) -> float:
    return statistics.quantiles(values, n=100)[p - 1] if len(values) > 1 else (values or [float("nan")])[0]


async def main(url: str, concurrency: int, total: int) -> int:
    card, gate = await fetch_card(url), asyncio.Semaphore(concurrency)

    async def limited(n: int):
        async with gate:
            return await conversation(card, n)

    start = time.perf_counter()
    results = await asyncio.gather(*(limited(n) for n in range(total)))
    wall = time.perf_counter() - start
    turns = [t for r in results if isinstance(r, list) for t in r]
    errors = [r for r in results if isinstance(r, str)]
    seconds = [t.seconds for t in turns]
    print(f"concurrency={concurrency} conversations={total} ok={total - len(errors)} failed={len(errors)}")
    print(f"wall={wall:.1f}s turns={len(turns)} throughput={len(turns) / wall:.2f} turns/s")
    if seconds:
        print(f"turn time p50={pct(seconds, 50):.1f}s p95={pct(seconds, 95):.1f}s max={max(seconds):.1f}s")
    for error in sorted(set(errors)):
        print(f"  x{errors.count(error)} {error}")
    return 1 if errors else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    args = [*sys.argv[2:4], None, None]
    sys.exit(asyncio.run(main(sys.argv[1], int(args[0] or 5), int(args[1] or 10))))
