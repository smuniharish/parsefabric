"""Parse a stream incrementally, with bounded concurrency and tolerated failures.

Run: python examples/streaming.py
"""

import asyncio
from collections.abc import AsyncIterator

from parsefabric import BatchParseRequest, ParseEngine, ParseInput
from parsefabric.builtins import ApplicationLogParser


async def requests() -> AsyncIterator[ParseInput]:
    """Simulate log lines arriving from a socket or queue."""
    for number in range(1, 7):
        await asyncio.sleep(0)
        yield ParseInput(f"request {number} timed out")
    yield ParseInput(b"\xff not UTF-8")


async def main() -> None:
    engine = ParseEngine()
    parser = ApplicationLogParser()

    print("in order:")
    in_order = BatchParseRequest(parser=parser, inputs=requests(), continue_on_error=True)
    async for result in engine.parse_stream(in_order):
        if result.errors:
            print(f"  failed: {result.errors[0].error_type}")
        else:
            print(f"  {result.events[0].attributes['message']}")

    events = 0
    failures = 0
    concurrent = BatchParseRequest(
        parser=parser, inputs=requests(), max_concurrency=3, continue_on_error=True
    )
    async for result in engine.parse_stream(concurrent):
        events += len(result.events)
        failures += len(result.errors)
    print(f"concurrently: {events} events, {failures} recorded failure")


if __name__ == "__main__":
    asyncio.run(main())
