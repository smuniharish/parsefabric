# Upgrading to 2.0

ParseFabric 2.0 gives every engine operation one request object, runs every
parse on the engine's execution backend, and adds provenance recording. This
page maps each 1.x call to its 2.0 form and shows how to use the current
development API. The [changelog](changelog.md) distinguishes released and
unreleased changes.

## Engine

In the current development API, every engine operation takes one request object from
`parsefabric` (also importable from `parsefabric.requests`), and
`ParseEngine` takes keyword arguments only.

| 1.x | 2.0 |
| --- | --- |
| `ParseEngine(sink)` | `ParseEngine(sink=sink)` |
| `await engine.parse(parser, source, context)` | `await engine.parse(ParseRequest(parser=parser, source=source, context=context))` |
| `await engine.parse(parser, source, context, continue_on_error=True)` | Catch the exception, or use `parse_batch` with one `ParseInput` and `continue_on_error=True` |
| `engine.parse_iter(parser, sources, context=context)` | `engine.parse_stream(BatchParseRequest(parser=parser, inputs=[ParseInput(s, context) for s in sources]))` |
| `engine.parse_async_iter(parser, sources, max_concurrency=n)` | `engine.parse_stream(BatchParseRequest(parser=parser, inputs=..., max_concurrency=n))` |
| `await engine.parse_many(parser, sources)` | `await engine.parse_batch(BatchParseRequest(parser=parser, inputs=...))` |
| `await engine.aggregate(parser, events)` | `await engine.aggregate(AggregateRequest(parser=parser, events=events))` |
| `await engine.merge_aggregates(parser, partials)` | `await engine.merge_aggregates(MergeRequest(parser=parser, aggregates=partials))` |
| `await engine.materialize(parser, source, aggregates, context)` | `await engine.materialize(MaterializeRequest(parser=parser, source=source, aggregates=aggregates, context=context))` |

### Aggregate storage on `main`

Wrap the aggregates and optional indentation in `SerializeRequest` before
calling `serialize`. Wrap the encoded document in `DeserializeRequest` before
calling `deserialize`. See [the storage example](guide/aggregation.md#store-aggregates).

Things to know about the request objects:

- Each batch input is a `ParseInput(source, context)`, so every input carries
  its own `ParseContext`; there is no shared `context=` for a stream.
- Batch inputs must be `ParseInput` instances; anything else raises
  `TypeError` when the engine reaches it.
- `parse_stream` yields results in input order when `max_concurrency` is 1
  and in completion order otherwise. `parse_batch` always returns input
  order.
- `max_concurrency` above 1 with a parser that is not `parallel_safe` raises
  `CapabilityError` when the request is built.
- Requests validate their fields when they are built and raise `TypeError`
  or `ValueError`. A wrong request class raises `TypeError` before work starts.
- Stored aggregate documents do not need conversion. See
  [identifier validation](guide/parsing.md#identifier-validation) for accepted
  identifiers. For evidence summaries, omitting `max_concurrency` or passing
  `None` limits reviews to two concurrent batches.

See [parsing](guide/parsing.md#batches-and-streams) for examples.

## Parsers

| 1.x | 2.0 |
| --- | --- |
| `class MyParser(AsyncParser)` | `class MyParser(Parser)`: `Parser.parse` is already a coroutine |
| `SemanticParser` built on `AsyncParser` | `SemanticParser` subclasses `Parser` directly |
| `async def parse(self, source, context=None)` | `async def parse(self, source, *, context=None)` |
| `await parser.parse(text, context)` | `await parser.parse(text, context=context)` |
| `CommandOutputBackend.parse(command, text)` | `parse(*, command, text)` |
| `Aggregator.materialize(aggregates, events)` | `materialize(aggregates, *, events=None)` |

## Execution backends

The engine hands every parse to its backend, so you choose where parsing
runs once, on the engine.

| 1.x | 2.0 |
| --- | --- |
| `await backend.run(function, *args)` | `ParseEngine(backend=backend)`; the engine calls `await backend.execute(request)` |
| `backend.map(function, items, max_in_flight=n)` | `engine.parse_stream(BatchParseRequest(..., max_concurrency=n))` |
| `ThreadExecutionBackend(max_workers=4, sink=sink)` | `ThreadExecutionBackend(max_workers=4)` and `ParseEngine(sink=sink, ...)` |
| `backend.emit(...)` | `parsefabric.observability.publish(sink, event=...)` |
| `ExecutionSubmitted`, `ExecutionStarted`, `ExecutionCompleted`, `ExecutionFailed`, `ExecutionCancelled` events | The engine's `ParseStarted`, `ParseCompleted`, `ParseFailed` and `ParseCancelled` events, for every backend |
| Custom backend implementing `run`, `map` and `shutdown` | Subclass `ExecutionBackend` and implement `execute(request)` and `shutdown()`; `run_request(request)` runs a request in the current loop |
| Your own `concurrent.futures.Executor` | `ExecutorBackend(executor)` |
| Per-call timeouts around `run` | `ParseEngine(timeout=seconds)`, which covers queue time and raises `TimeoutError` |

`ProcessExecutionBackend` pickles the whole `ParseRequest`; an input that
cannot be pickled raises `ExecutionError`. See
[execution](guide/execution.md) and
[custom backends](extending/execution-backends.md).

## Helpers with keyword-only arguments

| 1.x | 2.0 |
| --- | --- |
| `measure_compression(source, output)` | `measure_compression(source, output=output)` |
| `summarizer.summarize_result(result, aggregates)` | `summarize_result(result, aggregates=aggregates)` |
| `publish(sink, event)` | `publish(sink, event=event)` |

## Contract checks

Each check takes the object under test positionally and its samples by
keyword.

| 1.x | 2.0 |
| --- | --- |
| `check_parser(parser, source, context)` | `check_parser(ParseRequest(parser=parser, source=source, context=context))` |
| `check_aggregator(aggregator, events)` | `check_aggregator(aggregator, events=events)` |
| `check_codec(codec, aggregates)` | `check_codec(codec, aggregates=aggregates)` |
| `check_partitioner(partitioner, lines, capabilities=...)` | `check_partitioner(partitioner, lines=lines, capabilities=...)` |
| `check_parser_registry(registry, parsers)` | `check_parser_registry(registry, parsers=parsers)` |
| `check_tokenizer(tokenizer, samples)` | `check_tokenizer(tokenizer, samples=samples)` |
| `check_code_detector(detector, expected)` | `check_code_detector(detector, expected=expected)` |
| `check_command_output_backend(backend, command, output)` | `check_command_output_backend(backend, command=command, output=output)` |
| `check_pattern(pattern, matching, other)` | `check_pattern(pattern, matching=matching, other=other)` |
| `check_execution_backend(backend)` | Unchanged call; it now checks `execute` and `shutdown` |
| | `check_provenance_recorder(recorder)` is new |

## New in 2.0

- [Provenance](guide/provenance.md): `ParseEngine(provenance=recorder,
  strict_provenance=...)`, `ProvenanceRecord`, `ProvenanceRecorder` and
  `ProvenanceError`.
- The [agxai integration](integrations/agxai.md), installed with
  `pip install "parsefabric[agxai]"`.
- `ExecutionError` for work an execution backend cannot run, such as an
  input that cannot be pickled.
