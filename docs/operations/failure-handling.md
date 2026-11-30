# Failure handling

ParseFabric reports failures explicitly. Nothing is retried, dropped or
approved silently: a failure either raises an exception or is recorded in the
result, depending on what you ask for.

## Parsing

- Parser exceptions propagate by default. In a `BatchParseRequest` with
  `continue_on_error=True`, the engine records the failure as a `ParseIssue`
  in that input's result `errors` and emits a `ParseFailed` lifecycle event,
  so one bad input does not stop a stream. `engine.parse` always raises.
- An engine `timeout` raises `TimeoutError`, which `continue_on_error` also
  turns into a `ParseIssue`. The timeout covers time spent waiting for a
  worker; work already running in a thread or process keeps running.
- Cancellation always propagates; it is never converted into a parse issue.
- Some parsers record expected problems themselves. `JSONParser` and
  `CLIOutputParser` return an `unparsed` event plus a `ParseIssue` for input
  they cannot decode, and `CLIOutputParser` warns when its backend finds no
  records in non-blank output. `TimestampedLogParser` raises `ParseError`
  naming the first line that is not a valid record.
- `MixedContentParser` falls back instead of failing: a fenced block that its
  parser rejects is kept as `code` events with a result warning naming the
  fence and the reason, and lines that nothing claims
  become `other` events.
- ParseFabric never retries a parse. Parsers can have side effects and a
  stream may not be replayable, so retry policy belongs to your application.

## Streams and execution

- Closing or cancelling a `parse_stream` iterator cancels the outstanding
  parses and waits for them to settle. Without `continue_on_error`, the first
  failure is raised and the remaining parses are cancelled.
- `ProcessExecutionBackend` and `ExecutorBackend` with a process pool raise
  `ExecutionError` for a request that cannot be pickled, before anything is
  submitted.
- A backend that is shut down raises `RuntimeError` for new work.
- Python cannot interrupt work that is already running in a thread or a
  process. Cancelling stops waiting for it, and `shutdown` waits for it to
  finish. Shutdown is idempotent.
- If a process worker dies, `ProcessExecutionBackend` raises
  `BrokenProcessPool` and refuses further work. It does not restart workers or
  resubmit work: shut it down, create a new backend, and decide whether the
  work is safe to repeat.

## Provenance

- A failing provenance recorder is logged on the `parsefabric.provenance`
  logger and never changes the result, unless the engine is built with
  `strict_provenance=True`, which raises `ProvenanceError`.
- A recorder failure for a parse that itself failed is only logged, so the
  parse error is the one you see. See [provenance](../guide/provenance.md).

## Aggregation and storage

| Situation | Result |
| --- | --- |
| Events from more than one source, out of source order, or from two versions of one parser | `ValueError` from `aggregate` |
| A stored document that is malformed, has unknown or missing fields, or has inconsistent counts | `SerializationError` from `deserialize` or `loads_result` |
| Source, context or parser version that does not reproduce the aggregates | `IntegrityError` from `materialize` |
| Merging two aggregates of the same source document | `CapabilityError` from `merge_aggregates` |

## Evidence summaries

- Drafts and critiques must match strict schemas. Malformed output is never
  accepted as approval; malformed critiques are retried separately from the
  revision budget and can raise `SummaryValidationError`.
- A batch that still fails after `max_revisions` repairs raises
  `SummaryValidationError`.
- Summarizing an empty set of aggregates raises `ValueError`.

## Exceptions

Every ParseFabric exception derives from `ParseFabricError`, so one `except`
clause can catch them all. Exceptions that signal invalid values also derive
from `ValueError`.

| Exception | Raised when |
| --- | --- |
| `ParseError` | A parser cannot interpret its input |
| `ConfigurationError` | A parser or runtime configuration is invalid |
| `CapabilityError` | An operation conflicts with a parser's declared capabilities |
| `SerializationError` | A value cannot be encoded to, or decoded from, a supported JSON format |
| `IntegrityError` | Aggregates cannot be materialized into verified original events |
| `RegistryError` | A registry operation is invalid |
| `DuplicateParserError` | A parser name is already registered |
| `SummaryValidationError` | A language-model summary did not pass review |
| `ExecutionError` | An execution backend cannot run a request, for example because it cannot be pickled |
| `ProvenanceError` | A provenance recorder failed while the engine enforces strict provenance |
