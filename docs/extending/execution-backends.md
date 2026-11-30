# Execution backends

An execution backend decides where each parse runs. The `ParseEngine` hands
every `ParseRequest` to `await backend.execute(request)` and owns everything
around it: lifecycle events, the timeout, `continue_on_error`, concurrency
limits and provenance. A backend only decides where the parse runs.
ParseFabric ships backends for the event loop, threads and processes, and
`ExecutorBackend` adapts any `concurrent.futures.Executor`; see
[Streaming and execution](../guide/execution.md#choose-a-backend). Write your
own to run parses on a task queue, a cluster or a remote service.

Subclass `ExecutionBackend` and implement:

| Member | Contract |
| --- | --- |
| `async execute(request)` | Run one `ParseRequest` and return the parser's `ParseResult`; raise whatever the parser raises, or a backend failure |
| `async shutdown()` | Release the backend's resources; calling it again does nothing |

The async context manager comes from the base class and calls `shutdown` on
exit. Wherever the work runs, call `run_request(request)` there: it awaits
`request.parser.parse(request.source, context=request.context)`, so every
backend parses the same way.

A backend that caps how many parses run at once across every engine sharing
it, and runs them on the event loop:

```python
import asyncio

from parsefabric import BatchParseRequest, ParseEngine, ParseInput, ParseRequest, ParseResult
from parsefabric.builtins import ApplicationLogParser
from parsefabric.execution import ExecutionBackend, run_request
from parsefabric.testing import check_execution_backend


class SharedLimitBackend(ExecutionBackend):
    """Run parses on the event loop, at most `limit` at a time across every caller."""

    def __init__(self, limit: int) -> None:
        self._slots = asyncio.Semaphore(limit)
        self.peak = 0
        self._running = 0

    async def execute(self, request: ParseRequest) -> ParseResult:
        async with self._slots:
            self._running += 1
            self.peak = max(self.peak, self._running)
            try:
                return await run_request(request)
            finally:
                self._running -= 1

    async def shutdown(self) -> None:
        return None


async def main() -> None:
    await check_execution_backend(SharedLimitBackend(limit=2))
    lines = [f"order {number} payment timed out" for number in range(6)]
    async with SharedLimitBackend(limit=2) as backend:
        engine = ParseEngine(backend=backend)
        request = BatchParseRequest(
            parser=ApplicationLogParser(),
            inputs=[ParseInput(line) for line in lines],
            max_concurrency=4,
        )
        results = await engine.parse_batch(request)
    events = sum(len(result.events) for result in results)
    print(f"{len(results)} inputs, {events} events, within the limit: {backend.peak <= 2}")


asyncio.run(main())
```

```text
6 inputs, 6 events, within the limit: True
```

## Remote and distributed backends

To run parses on another machine, send the request's data, not Python
objects: the parser's name and version, the source and the `ParseContext`.
Workers hold a registry of the parsers they allow, parse with
`run_request` or `parser.parse(source, context=context)`, and return the
result serialized with `dumps_result`; `execute` decodes it with
`loads_result` and returns it. The Celery reference integration works this
way; see [Distributed runtimes](../integrations/distributed-runtimes.md).

<!-- docs-test: skip -->
```python
class QueueBackend(ExecutionBackend):
    """Sketch: submit each parse as a JSON job to a task queue."""

    async def execute(self, request: ParseRequest) -> ParseResult:
        context = request.context
        job = {
            "parser_name": request.parser.name,
            "parser_version": request.parser.version,
            "source": request.source,
            "context": asdict(context) if context else None,
        }
        document = await self._queue.submit_and_wait(json.dumps(job))
        return loads_result(document)

    async def shutdown(self) -> None:
        await self._queue.close()
```

Guidelines for your own backend:

- **Cancellation.** The engine cancels the awaiting `execute` call when the
  caller is cancelled, a stream is closed or the timeout expires. Cancel or
  revoke work that has not started; work that is already running may finish.
- **Timeouts.** Do not add a timeout of your own for the whole parse: the
  engine's `timeout` already covers the time the request spends queued in
  your backend.
- **Errors.** Raise the parser's exception, or `ExecutionError` when the
  backend itself cannot run the request, for example because it cannot be
  serialized. The engine turns either into a `ParseIssue` under
  `continue_on_error`.
- **No events or retries.** The engine emits the `Parse*` lifecycle events
  for every backend, so a backend does not report its own. Retrying is the
  application's decision.
- **Shutdown.** Make `shutdown` idempotent; reject or fail `execute` calls
  after it.

## Check it

`check_execution_backend(backend)` checks that `execute` returns the
parser's result for a request including its context, runs concurrent
requests independently, propagates the parser's exception, and that the
backend shuts down twice without error. The check uses a module-level
contract parser, so process and cluster backends must be able to import
`parsefabric.testing` in their workers. See [Test your extensions](testing.md).
