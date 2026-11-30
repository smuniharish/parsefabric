# Runtime components

Read this when writing an execution backend, provenance recorder,
partitioner, observability
sink, language model, parser registry, tokenizer, code detector or command
output backend. The full guides are under
[Extending ParseFabric](https://parsefabric.readthedocs.io/en/latest/extending/).

## Execution backends

- Subclass `ExecutionBackend` and implement
  `async execute(request: ParseRequest) -> ParseResult` and
  `async shutdown()`. Backends are async context managers.
- `execute` runs `await run_request(request)` from `parsefabric.execution`
  wherever the work belongs, returns the parser's result unchanged, and
  propagates the parser's exception.
- The engine owns lifecycle events, timeouts, `continue_on_error`,
  `max_concurrency` and provenance. A backend never emits events and never
  retries.
- Concurrent `execute` calls must be independent. Cancelling a call must
  cancel queued work; running work may finish.
- Raise `ExecutionError` for a request the backend cannot run, such as one
  that cannot be pickled, and `RuntimeError` after `shutdown`.
- `shutdown` is idempotent and waits for running work.
- Cluster backends send the request to other processes: the parser must be
  picklable and importable by the workers, or the job names an allowlisted
  parser that workers look up in a registry. Ship results as JSON with
  `dumps_result` and `loads_result`.
- To use an existing `concurrent.futures.Executor`, wrap it in
  `ExecutorBackend(executor)` instead of writing a backend.

<!-- docs-test: skip -->
```python
class QueueBackend(ExecutionBackend):
    async def execute(self, request: ParseRequest) -> ParseResult:
        job = {"parser": request.parser.name, "source": request.source}
        return loads_result(await self._client.submit(job))

    async def shutdown(self) -> None:
        await self._client.close()
```

## Provenance recorders

- Subclass `ProvenanceRecorder` from `parsefabric.provenance` and implement
  `async record(record: ProvenanceRecord)`. `flush` and `close` default to
  no-ops; the application calls them, never the engine.
- The engine calls `record` once per parse and per batch input, after the
  parse, including failed parses. `record.result` or `record.error` is set,
  never both; `record.succeeded` tells which.
- A record has `parser_name`, `parser_version`, `context` (possibly `None`), and
  timezone-aware `started_at` and `completed_at`. It holds no raw source;
  do not add one unless the application asks for it.
- Raise on failure instead of hiding it: the engine logs recorder failures
  on `parsefabric.provenance`, or raises `ProvenanceError` with
  `strict_provenance=True`.
- Concurrent `record` calls happen under `parse_stream` with
  `max_concurrency` above 1; guard shared state with an `asyncio.Lock`.
- To write into agxai, use the built-in `AgxaiProvenanceRecorder` instead of
  a new recorder; the parsefabric skill covers it.

<!-- docs-test: skip -->
```python
class AuditRecorder(ProvenanceRecorder):
    async def record(self, record: ProvenanceRecord) -> None:
        await self._audit.write(
            parser=record.parser_name,
            version=record.parser_version,
            source_id=record.context.source_id if record.context else None,
            succeeded=record.succeeded,
        )
```

## Partitioners

- `partition(lines, *, source_id, capabilities)` is an async iterator of
  `Partition(partition_id=, source_id=, start_line=, start_offset=, content=)`.
- Call `capabilities.require_partitionable()` first.
- Partitions are in source order, contiguous in lines and UTF-8 bytes, and
  start at line 1 and byte 0. Synchronous and asynchronous input must give
  the same partitions.

## Observability sinks

- `async emit(event)` must be fast and must not raise; buffer and send in
  `flush`. `close` flushes and releases connections.
- A `LifecycleEvent` has `name`, `parser_name`, `partition_id`, scalar
  `attributes` and `occurred_at`. It never contains parsed content.
- An exception from a sink is logged on `parsefabric.observability` and
  never fails the observed operation, but a raising sink still fails its
  contract check.

## Language models

- Implement `async complete(messages: Sequence[ChatMessage]) -> str`;
  override `name` for logs.
- The model owns authentication, retries and rate limits; the caller owns
  the time budget, such as `EvidenceSummarizer(timeout=...)`.
- Create the client once, inside the event loop that uses it; read keys
  from environment variables; close it at shutdown.
- Test with a scripted model; `check_language_model` calls it once.

## Parser registries

- Implement `async register_all(parsers, *, replace=False)`,
  `unregister(name)`, `get(name)` and `names()`. `register`, `metadata` and
  `discover` have defaults.
- `register_all` is atomic: a duplicate name raises `DuplicateParserError`
  and registers nothing. `get` of an unknown name raises `RegistryError`.
- `names` are sorted.

## Tokenizers

- `async count(text)` returns a non-negative integer, zero for empty text,
  never smaller when text is appended. `count_bytes` must agree for UTF-8.
- Offload slow tokenizers with `asyncio.to_thread`.

## Code detectors

- `async detect(text)` returns a language name or `None` for prose, the same
  answer every time.
- Download models or grammars in `prepare`, never in the constructor.

## Command output backends

- `name`, `validate(command)` (raise `ValueError` for unsupported commands)
  and `async parse(*, command, text)` returning JSON records.
- `CLIOutputParser(command=..., backend=...)` turns the records into events.
