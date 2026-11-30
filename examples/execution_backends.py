"""Run the same parser on the event loop, in threads, in processes and on custom backends.

The engine hands every parse to its backend's ``execute``; the backend only
decides where the parse runs.

Run: python examples/execution_backends.py
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import override

from parsefabric import BatchParseRequest, ParseEngine, ParseInput, ParseRequest, ParseResult
from parsefabric.builtins import ApplicationLogParser
from parsefabric.execution import (
    AsyncExecutionBackend,
    ExecutionBackend,
    ExecutorBackend,
    ProcessExecutionBackend,
    ThreadExecutionBackend,
)

LINES = [f"order {number} payment timed out" for number in range(1, 9)]


class AuditedBackend(ExecutionBackend):
    """A custom backend: count the parses it runs, then delegate to another backend."""

    def __init__(self, delegate: ExecutionBackend) -> None:
        self._delegate = delegate
        self.executed: list[str] = []

    @override
    async def execute(self, request: ParseRequest) -> ParseResult:
        self.executed.append(request.parser.name)
        return await self._delegate.execute(request)

    @override
    async def shutdown(self) -> None:
        await self._delegate.shutdown()


def batch(parser: ApplicationLogParser) -> BatchParseRequest:
    return BatchParseRequest(
        parser=parser, inputs=[ParseInput(line) for line in LINES], max_concurrency=4
    )


async def main() -> None:
    parser = ApplicationLogParser()
    results = {}
    for backend in (
        AsyncExecutionBackend(),
        ThreadExecutionBackend(max_workers=2),
        ProcessExecutionBackend(max_workers=2),
        # Any concurrent.futures.Executor; the backend owns and shuts it down.
        ExecutorBackend(ThreadPoolExecutor(max_workers=2, thread_name_prefix="parse")),
    ):
        async with backend:
            engine = ParseEngine(backend=backend)
            results[type(backend).__name__] = await engine.parse_batch(batch(parser))
    for name, batch_results in results.items():
        events = [event.event_type for result in batch_results for event in result.events]
        print(f"{name:<24} {len(batch_results)} inputs, events {sorted(set(events))}")
    first, *others = results.values()
    print("identical results:", all(result == first for result in others))

    async with AuditedBackend(ProcessExecutionBackend(max_workers=2)) as audited:
        engine = ParseEngine(backend=audited)
        counts = [len(result.events) async for result in engine.parse_stream(batch(parser))]
    print(f"streamed {len(counts)} inputs, {sum(counts)} events")
    print(f"audited executions: {len(audited.executed)} by {sorted(set(audited.executed))}")


if __name__ == "__main__":
    asyncio.run(main())
