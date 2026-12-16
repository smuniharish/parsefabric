# Changelog

All notable changes to ParseFabric are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.0.1] - 2026-12-16

### Added

- `SerializeRequest` and `DeserializeRequest` complete the request-object API.

### Changed

- Pass a request object to `ParseEngine.serialize` and `ParseEngine.deserialize`.
  The codec contract and stored document format are unchanged.
- Identifiers must be non-empty Unicode strings without surrounding whitespace.
- Evidence summaries review up to two batches at once by default, using
  bounded workers and keeping the report in source order.
- Update the optional agxai integration to agxai 2.x request models, and raise
  the minimum supported agxai release to 2.0.2.
- Refresh runtime, example, and development dependencies from stable PyPI
  releases, including `tree-sitter-language-pack` 2.2.0 for code detection.
- Distinguish section-level severity counts from the whole-input inventory
  during batched summary review, separate claims from audit records during
  critique, and identify repeated evidence in repair feedback.

### Fixed

- Reject the wrong request type before engine work starts, and report
  malformed mixed-content patterns and routes at construction.
- Finish recorder-owned agxai runs according to recording failures and
  cancellation, retaining related parse and finalization errors.
- Retry failed code-detection grammar downloads with backoff, discarding a
  corrupt cached grammar manifest so it is fetched again.

## [2.0.0] - 2026-12-01

ParseFabric 2.0 gives every engine operation one request object, runs every
parse through an execution backend, and adds an optional provenance boundary
with an agxai adapter. See [Upgrading to 2.0](https://parsefabric.readthedocs.io/en/latest/upgrading/)
for an old-to-new mapping of every changed call.

### Added

- Request objects in `parsefabric.requests`, exported from `parsefabric`:
  `ParseRequest`, `BatchParseRequest`, `ParseInput`, `AggregateRequest`,
  `MergeRequest` and `MaterializeRequest`. Requests are frozen and validate
  their fields when they are created.
- `ParseEngine.parse_stream` yields results as they finish, in input order
  when `max_concurrency` is 1, and `ParseEngine.parse_batch` returns every
  result in input order. Each `ParseInput` carries its own context.
- `ParseEngine(backend=...)`: the engine hands every parse to
  `ExecutionBackend.execute(request)`, so the same request runs on the event
  loop, threads, processes, any `concurrent.futures.Executor` or a custom
  cluster backend.
- `ParseEngine(timeout=...)`: a per-parse timeout that covers time spent
  waiting for a worker and raises `TimeoutError`, recorded as an issue with
  `continue_on_error`.
- `parsefabric.provenance`: `ProvenanceRecord` and the `ProvenanceRecorder`
  base class. `ParseEngine(provenance=..., strict_provenance=...)` records
  one record per parse, best effort by default.
- `parsefabric.integrations.agxai` (the `agxai` extra):
  `AgxaiProvenanceRecorder` records each parse, and optionally each event,
  as agxai evidence with `DERIVED_FROM` lineage links, joining the current agxai
  run when one is active. Stores, observability providers, capture
  policies, plugins and failure modes stay configured on the application's
  own `XAIRuntime`.
- `ExecutionError` for requests a backend cannot run, such as unpicklable
  requests on a process pool, and `ProvenanceError` for recorder failures
  under strict provenance.
- `check_provenance_recorder` in `parsefabric.testing`, and a
  `run_request` helper in `parsefabric.execution` for custom backends.
- Live PyPI download badges on the README and documentation home page.

### Changed

- Every engine operation takes one request object:
  `parse(ParseRequest)`, `parse_stream(BatchParseRequest)`,
  `parse_batch(BatchParseRequest)`, `aggregate(AggregateRequest)`,
  `merge_aggregates(MergeRequest)` and `materialize(MaterializeRequest)`.
  `ParseEngine` arguments are keyword-only.
- `ExecutionBackend` is now `execute(request)` and `shutdown()`. Backends no
  longer take an observability sink; the engine's `Parse*` lifecycle events
  cover every backend. `ThreadExecutionBackend` and
  `ProcessExecutionBackend` take keyword-only `max_workers` and
  `shutdown_timeout`.
- `ProcessExecutionBackend` pickles each whole request once in the parent
  and reuses one event loop per worker.
- `SemanticParser` subclasses `Parser` directly.
- `context` is keyword-only in `Parser.parse`, and secondary arguments are
  keyword-only in `CommandOutputBackend.parse`, `Aggregator.materialize`,
  `measure_compression`, `EvidenceSummarizer.summarize_result`, `publish`
  and every contract check in `parsefabric.testing` after the first.
- `check_parser` takes a `ParseRequest`, and `check_execution_backend`
  exercises `execute` and `shutdown`.
- Simplified public architecture diagrams and summary guidance while
  retaining integration and evidence contracts.
- Documented independently installable upstream agent skills, now covering
  the 2.0 API and agxai provenance.
- Updated documentation, lint and build tooling; package publishing is a
  manual maintainer-controlled process.

### Removed

- `AsyncParser`; subclass `Parser`, whose `parse` is already a coroutine.
- `ParseEngine.parse_iter`, `parse_async_iter` and `parse_many`, replaced by
  `parse_stream` and `parse_batch`.
- `continue_on_error` on single parses; use `parse_batch` or catch the
  exception.
- `ExecutionBackend.run`, `ExecutionBackend.map` and `max_in_flight`, and the
  `ExecutionSubmitted`, `ExecutionStarted`, `ExecutionCompleted`,
  `ExecutionFailed` and `ExecutionCancelled` lifecycle events.

### Fixed

- Clarified when code-detection grammars are downloaded and how malformed
  summary reviews are handled.

## [1.0.1] - 2026-11-18

### Changed

- Simplified public architecture diagrams and summary guidance while
  retaining integration and evidence contracts.
- Documented independently installable upstream agent skills.
- Updated documentation, lint and build tooling; package publishing is now a
  manual maintainer-controlled process.

### Fixed

- Clarified when code-detection grammars are downloaded and how malformed
  summary reviews are handled.

## [1.0.0] - 2026-11-09

ParseFabric is stable: every component is an abstract base class with a
default implementation, everything that can do I/O or call user code is
`async`, and every extension point ships a contract check.

### Added

- Abstract base classes for every replaceable component, each injected
  through the constructor of the component that uses it: `Parser`,
  `AsyncParser`, `SemanticParser`, `Pattern`, `Aggregator`, `AggregateCodec`,
  `JSONCodec`, `Partitioner`, `ExecutionBackend`, `ObservabilitySink`,
  `LanguageModel`, `ParserRegistry`, `Tokenizer`, `CodeDetector` and
  `CommandOutputBackend`.
- `parsefabric.testing`, with one contract check per abstract base class
  (`check_parser`, `check_codec`, `check_execution_backend`, and so on).
- `LanguageModel`, a provider-neutral model interface with structured
  output. `SemanticParser` and `EvidenceSummarizer` accept any
  implementation.
- `parsefabric.integrations.langchain` (the `langchain` extra):
  `LangChainLanguageModel` adapts any LangChain chat model, `parser_tool`
  exposes a parser as an agent tool, and `parser_node` turns it into an async
  LangGraph node.
- `ExecutorBackend` runs parsing on any `concurrent.futures.Executor`.
  Execution backends accept async iterables.
- `CodeDetector.prepare()` fetches tree-sitter grammars explicitly; no
  constructor touches the network.
- `ParseIssue.input_index` and the original traceback for every recorded
  failure.
- A throughput benchmark gate for regressions.
- Python 3.15 support.
- Two Agent Skills: `parsefabric` for applications and `parsefabric-extend`
  for extensions, each with references, offline scripts, tested templates and
  evaluations. Both install with `npx skills add smuniharish/parsefabric`.

### Changed

- Observability sinks, partitioners, codecs, registry discovery, code
  detection and command-output parsing are `async`. jc and tree-sitter work
  runs off the event loop. A failing sink never breaks a parse.
- `EvidenceSummarizer` runs on plain asyncio, with bounded concurrency and
  timeouts.
- Evidence aggregates store repeated events more compactly: a bursty log is
  stored 91% smaller than its source, up from 82%.
- Thread backends keep one event loop per worker. Thread, process and
  executor backends take a `shutdown_timeout`.
- Improved parsing and execution performance.
- Routing order is deterministic, and `materialize` keeps the correlation and
  partition identifiers of its context.
- Strict JSON uses the standard library.
- Packaging uses `uv_build`, every dependency is on its latest stable
  release, and type checking uses pyrefly.
- The documentation is built with Zensical and has an Extending section with
  one guide per abstract base class.

### Fixed

- Spans no longer leak when aggregation or materialization is cancelled.
- Malformed critic output no longer consumes a summary revision.
- jc and fenced-block parser errors are reported instead of dropped.

## [0.1.0] - 2026-10-05

The first public release.

### Added

- `ParseEngine` to parse single inputs and streams, with input-order
  (`parse_iter`, `parse_many`) and bounded-concurrency (`parse_async_iter`)
  streaming, evidence completion from `ParseContext`, and optional error
  tolerance that records failures as `ParseIssue` values.
- Immutable, validated models: `ParsedEvent`, `Evidence`, `ParseContext`,
  `ParseResult` and `PatternStatistic`, with strict JSON and NDJSON
  serialization (`dumps_result`, `loads_result`, `iter_ndjson`).
- The parser contract `Parser` with declared `ParserCapabilities`, the
  pattern-based `DeterministicParser`, and `AsyncParser` and `SemanticParser`
  for I/O-bound and model-backed parsing.
- Patterns: `RegexPattern`, `ExactPattern`, `PredicatePattern` and
  `StructuredPattern`.
- Built-in parsers: `ApplicationLogParser`, `TimestampedLogParser`,
  `JSONParser`, `PythonTracebackParser`, `CLIOutputParser` (backed by jc) and
  `MixedContentParser` with routes, fence routes and tree-sitter
  `CodeDetector`.
- Lossless evidence aggregation managed by the package, the versioned
  `parsefabric.aggregates/1` wire format with SHA-256 checksums, verified
  materialization, statistical counting with `EventAggregator`, and
  compression metrics.
- Execution backends for asyncio, threads and spawn-based processes, and
  `LinePartitioner` for parsing large documents in independent partitions.
- Lifecycle events with OpenTelemetry and structlog sinks.
- `ParserRegistry` with entry-point plugin discovery.
- `EvidenceSummarizer` for language-model reports over aggregates, with
  deterministic claim checks, model critique and bounded revision.
- Runnable examples with recorded output, reference integrations for Celery,
  Apache Spark and Apache Flink, and an Agent Skill for AI coding agents.

[Unreleased]: https://github.com/smuniharish/parsefabric/commits/main/
[2.0.1]: https://pypi.org/project/parsefabric/2.0.1/
[2.0.0]: https://pypi.org/project/parsefabric/2.0.0/
[1.0.1]: https://pypi.org/project/parsefabric/1.0.1/
[1.0.0]: https://pypi.org/project/parsefabric/1.0.0/
[0.1.0]: https://pypi.org/project/parsefabric/0.1.0/
