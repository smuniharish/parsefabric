# Streaming, execution backends and partitioning

Read this when parsing many inputs, large files, or work on several cores or
machines. The full guide is
[Streaming and execution](https://parsefabric.readthedocs.io/en/latest/guide/execution/).

## Stream inputs

Every batch is one `BatchParseRequest(parser=..., inputs=..., max_concurrency=1,
continue_on_error=False)` whose `inputs` are `ParseInput(source, context)`
items, so each input carries its own context.

| Method | Concurrency | Result order |
| --- | --- | --- |
| `engine.parse_stream(request)` with `max_concurrency=1` | One input at a time | Input order |
| `engine.parse_stream(request)` with `max_concurrency=n` | Up to `n` at once | Completion order |
| `await engine.parse_batch(request)` | Up to `max_concurrency`, finite batch | Input order, as a tuple |

<!-- docs-test: skip -->
```python
request = BatchParseRequest(
    parser=parser,
    inputs=(ParseInput(line, ParseContext(source_id="queue")) for line in lines),
    max_concurrency=8,
    continue_on_error=True,
)
async for result in engine.parse_stream(request):
    ...
```

- `inputs` is any iterable or async iterable of `ParseInput`; it is consumed
  lazily, with at most `max_concurrency` parses in flight (backpressure).
- With `continue_on_error=True`, a failing input yields a result with a
  `ParseIssue` (carrying its `input_index`) instead of ending the stream.
  Without it, the first failure is raised and the rest are cancelled.
  `engine.parse` always raises.
- `max_concurrency` above 1 needs a `parallel_safe` parser, otherwise the
  request raises `CapabilityError`. Closing the iterator cancels outstanding
  parses.

## Execution backends

The engine hands every parse to `backend.execute(request)`. Choose the
backend once, as `ParseEngine(backend=...)`; all are in
`parsefabric.execution` and are async context managers:

| Work | Backend | Notes |
| --- | --- | --- |
| Async, I/O-bound parsers | `AsyncExecutionBackend()` | The default; runs on the event loop |
| Blocking I/O, libraries that release the GIL | `ThreadExecutionBackend(max_workers=n)` | Each worker thread has its own event loop |
| CPU-heavy parsing | `ProcessExecutionBackend(max_workers=n)` | Spawn-based pool; requests are pickled |
| An executor you already own | `ExecutorBackend(executor)` | Any `concurrent.futures.Executor` |
| A cluster or job queue | Subclass `ExecutionBackend` | The parsefabric-extend skill covers it |

<!-- docs-test: skip -->
```python
async with ProcessExecutionBackend(max_workers=4) as backend:
    engine = ParseEngine(backend=backend, timeout=30)
    results = await engine.parse_batch(
        BatchParseRequest(parser=parser, inputs=inputs, max_concurrency=8)
    )
```

- Process work pickles the whole `ParseRequest`: parser classes must be
  importable at module level, and the program must start under
  `if __name__ == "__main__":`. An unpicklable request raises
  `ExecutionError` before it is submitted.
- Cancelling cancels queued work only; a running thread or process is not
  killed. `ParseEngine(timeout=...)` covers time waiting for a worker, raises
  `TimeoutError`, and leaves running work to finish.
- `shutdown()` is idempotent; `shutdown_timeout=` bounds it. A backend that
  is shut down raises `RuntimeError` for new work. After a broken process
  pool, create a new backend. Backends never retry.

## Partition large documents

`LinePartitioner(max_lines=..., max_bytes=...)` from
`parsefabric.partitioning` splits a line-oriented document for parsers whose
capabilities declare `"line"` framing, such as `ApplicationLogParser`.

<!-- docs-test: skip -->
```python
partitions = [
    partition
    async for partition in LinePartitioner(max_lines=500).partition(
        lines, source_id="app.log", capabilities=parser.capabilities
    )
]
```

1. Parse each partition with
   `ParseContext(source_id=partition.source_id, source_offset=partition.start_offset)`
   so byte spans stay document-relative.
2. Re-base line numbers:
   `partition.start_line + event.evidence.line_number - 1`, applied with
   `event.with_evidence(replace(event.evidence, line_number=...))`.
3. Sort the results by `start_line`, then aggregate all the events of the
   document **together**; never merge per-partition aggregates of one
   document.

The partitioner normalizes line terminators to `\n`, so compare against the
joined `partition.content` values, not the raw file, when you verify.
`examples/partitioning.py` in the repository is a complete, verified
pipeline.

## Distributed runtimes

Celery, Apache Spark and Apache Flink adapters are shown in
[Distributed runtimes](https://parsefabric.readthedocs.io/en/latest/integrations/distributed-runtimes/).
Each is an `ExecutionBackend` whose `execute` sends one job. The driver sends
versioned JSON jobs naming an allowlisted parser, workers
return results as versioned JSON from `dumps_result`, and the driver decodes
them with `loads_result`, then aggregates and verifies the events in one
place. Never let a job name an arbitrary import path.
