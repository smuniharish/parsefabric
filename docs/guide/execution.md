# Streaming and execution

ParseFabric separates **what** a parser does from **where** it runs. The
engine streams inputs through a parser with bounded concurrency and hands
every single parse to its execution backend; the backend decides whether the
parse runs on the event loop, in a thread, in a process or on your own
infrastructure. The partitioner splits large documents into pieces that parse
independently.

<figure class="diagram" markdown="span">
  ![parse_stream and parse_batch read ParseInput items with at most max_concurrency parses in flight; the engine applies its timeout and hands each ParseRequest to backend.execute, which runs it on the event loop, in threads, in processes, on any executor or on your own backend such as Celery; LinePartitioner splits large documents whose results are re-based and aggregated.](../assets/diagrams/execution.png){ width="487" }
  <figcaption>The engine owns concurrency, timeouts and events; the backend
  only decides where each parse runs.</figcaption>
</figure>

## Stream inputs

`parse_stream` and `parse_batch` take a `BatchParseRequest`: one parser and
`ParseInput` items from any iterable or async iterable. See
[Batches and streams](parsing.md#batches-and-streams) for ordering and
`continue_on_error`.

```python
--8<--
examples/streaming.py
--8<--
```

Output:

```text
--8<-- "examples/expected/streaming.txt"
```

Concurrency is bounded and back-pressured. The engine reads the next input
only when fewer than `max_concurrency` parses are in flight, so at most that
many inputs are in memory, and a slow consumer of `parse_stream` slows the
producer. Concurrency above 1 requires a parser whose capabilities declare
`parallel_safe`; otherwise building the request raises `CapabilityError`.
Closing or cancelling the iterator cancels the outstanding parses.

## Choose a backend

The engine runs every parse with `await backend.execute(request)`. Pass the
backend once, when you build the engine:

<!-- docs-test: skip -->
```python
async with ThreadExecutionBackend(max_workers=4) as backend:
    engine = ParseEngine(backend=backend, timeout=30)
    results = await engine.parse_batch(request)
```

Parsers are independent of backends: the same parser runs on all of them and
produces identical results. Pick the backend from what the parser spends its
time on:

| Parser workload | Backend | Notes |
| --- | --- | --- |
| Awaits I/O, or does light work | `AsyncExecutionBackend` | The default. Runs on the caller's event loop; cancellation and timeouts interrupt the parse at its next `await` |
| Blocks on synchronous I/O, or calls libraries that release the GIL | `ThreadExecutionBackend(max_workers=...)` | Keeps the event loop responsive; context variables of the caller are visible in the worker |
| CPU-bound parsing | `ProcessExecutionBackend(max_workers=...)` | True parallelism in spawn-based worker processes; requests must be picklable |
| Runs on an executor you already have | `ExecutorBackend(executor)` | Any `concurrent.futures.Executor`; the backend takes ownership of it |
| Runs on a task queue, a cluster or a remote service | Your own `ExecutionBackend` subclass | Implement `execute` and `shutdown`; see [Execution backends](../extending/execution-backends.md) |

```python
--8<--
examples/execution_backends.py
--8<--
```

Output:

```text
--8<-- "examples/expected/execution_backends.txt"
```

Backends are asynchronous context managers: leaving the `async with` block
calls `shutdown`. The application owns the backend and its lifetime, so one
backend can serve several engines.

### Threads

`ThreadExecutionBackend(max_workers=None, shutdown_timeout=None)` runs each
parse on a worker thread. Every worker creates one event loop and reuses it
for later parses, so clients bound to a loop stay usable across calls, and
the caller's context variables are copied into the worker. Parsers that hold
the GIL for CPU-bound work gain no parallelism on threads.

### Processes

`ProcessExecutionBackend(max_workers=None, shutdown_timeout=None)` runs each
parse in a worker process started with the `spawn` method on every platform,
so workers never inherit the parent's threads or locks. The backend pickles
the whole `ParseRequest` once in the parent and the worker unpickles it, so:

- the parser, the source and the context must be picklable;
- the parser class must be importable by the worker: define it at module
  level in an importable module, not inside a function or in a notebook
  cell or `__main__` script that the worker cannot import;
- parsers that hold live resources, such as network clients or language
  models, belong on the async or thread backend instead.

A request that cannot be pickled raises `ExecutionError` before anything is
submitted:

```python
import asyncio

from parsefabric import ExecutionError, ParseEngine, ParseRequest
from parsefabric.builtins import ApplicationLogParser
from parsefabric.execution import ProcessExecutionBackend


async def main() -> None:
    async with ProcessExecutionBackend(max_workers=1) as backend:
        engine = ParseEngine(backend=backend)
        source = (line for line in ["db timeout"])  # generators cannot be pickled
        try:
            await engine.parse(ParseRequest(parser=ApplicationLogParser(), source=source))
        except ExecutionError as error:
            print(type(error).__name__, "-", type(error.__cause__).__name__)


asyncio.run(main())
```

Output:

```text
ExecutionError - TypeError
```

The built-in parsers are picklable. Each worker process reuses one event
loop. A process pool is not a security sandbox; see
[Security](../operations/security.md).

### Any executor

`ExecutorBackend(executor, shutdown_timeout=None)` runs parses on any
`concurrent.futures.Executor`, such as a custom or distributed pool; the
thread and process backends are built on it. A `ThreadPoolExecutor` receives
the request itself; every other executor receives the request pickled once
by the backend, with the same picklability rules as the process backend.
The backend takes ownership of the executor: its `shutdown` shuts the
executor down.

## Timeouts

`ParseEngine(timeout=seconds)` bounds every parse the engine runs, through
`parse`, `parse_stream`, `parse_batch` and the verification parse of
`materialize`. The timeout covers the whole wait, **including the time the
request spends queued** in a busy thread or process pool, and a parse that
outlasts it raises `TimeoutError`. In a batch with `continue_on_error=True`
the timeout becomes a `ParseIssue` for that input and the batch carries on:

```python
import asyncio

from parsefabric import (
    BatchParseRequest,
    ParseEngine,
    ParseInput,
    ParseResult,
    SemanticParser,
)


class SlowService(SemanticParser):
    """Stands in for a parser that awaits a slow service."""

    async def parse(self, source, *, context=None):
        await asyncio.sleep(float(source))
        return ParseResult()


async def main() -> None:
    engine = ParseEngine(timeout=0.05)
    request = BatchParseRequest(
        parser=SlowService(name="slow-service"),
        inputs=[ParseInput("0"), ParseInput("10")],
        continue_on_error=True,
    )
    for result in await engine.parse_batch(request):
        print([issue.error_type for issue in result.errors])


asyncio.run(main())
```

Output:

```text
[]
['TimeoutError']
```

On `AsyncExecutionBackend` the timeout cancels the parse at its next
`await`. A parse already running in a thread or a process **keeps running**
after the timeout: Python cannot interrupt it, so the engine only stops
waiting for it, and the worker stays busy until the parse finishes.

## Cancellation

Cancelling the task that awaits a parse, or closing a `parse_stream`
iterator, cancels the outstanding parses:

- a request still **queued** in a thread or process pool is cancelled and
  never runs;
- a request already **running** in a thread or process is not killed: the
  engine stops waiting for it and it runs to completion;
- on `AsyncExecutionBackend` the parse is cancelled at its next `await`.

Cancellation always propagates; `continue_on_error` never turns it into an
issue.

## Shutdown

`await backend.shutdown()` releases the backend's resources and does nothing
when called again. The thread, process and executor backends cancel queued
work, wait for running work and close their worker event loops; after
shutdown, `execute` raises `RuntimeError`. Pass `shutdown_timeout=` to bound
the wait: `shutdown` then raises `TimeoutError` while the pool finishes in
the background.

!!! warning "Cancellation stops waiting, not running work"

    Neither a timeout nor cancellation interrupts work that already started
    in a thread or a process; shutdown waits for it, up to
    `shutdown_timeout` seconds when set. If a process worker dies, the pool
    raises `BrokenProcessPool` and refuses further work: shut the backend
    down and create a new one. Backends never retry work on their own. See
    [Failure handling](../operations/failure-handling.md).

## Partition large documents

A large line-oriented document can be split into bounded partitions that
parse independently, for example on several processes.
`LinePartitioner(max_lines=..., max_bytes=...)` yields `Partition` objects
that hold the partition's `content`, its first line number (`start_line`) and
its byte offset in the document (`start_offset`). It only accepts parsers
whose capabilities declare line framing, such as `ApplicationLogParser`.

Parse each partition with `ParseContext(source_offset=partition.start_offset)`
so byte spans stay document-relative, then re-base line numbers with
`start_line`:

```python
--8<--
examples/partitioning.py
--8<--
```

Output:

```text
--8<-- "examples/expected/partitioning.txt"
```

The partitioner normalizes every record's line terminator to a newline, so
partitioned parsing produces the same events as parsing the normalized
document whole. Records that contain a line boundary, or that exceed
`max_bytes` on their own, are rejected.

To run partitions on Celery, Apache Spark or Apache Flink, see
[Distributed runtimes](../integrations/distributed-runtimes.md).
