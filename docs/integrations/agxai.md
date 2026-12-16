# agxai provenance

[agxai](https://pypi.org/project/agxai/) is an explainability runtime for
agent workflows: it records runs, evidence and provenance links, and sends
them to the store, observability provider and plugins you configure.
`AgxaiProvenanceRecorder` is a [provenance recorder](../guide/provenance.md)
that writes every ParseFabric parse into an agxai `XAIRuntime`, so parsed
events show up as evidence in the same lineage graph as the agent decisions
that used them.

```bash
pip install "parsefabric[agxai]"
```

## Record parses as agxai evidence

Build the runtime the way your application needs it, then hand it to the
recorder:

```python
import asyncio
from collections import Counter

from agxai import (
    Evidence,
    FailureMode,
    ProvenanceStore,
    RecordLookup,
    SemanticArtifact,
    XAIConfig,
    XAIPlugin,
    XAIRuntime,
)

from parsefabric import ParseContext, ParseEngine, ParseRequest
from parsefabric.builtins import ApplicationLogParser
from parsefabric.integrations.agxai import AgxaiProvenanceRecorder


class EvidenceCollector(XAIPlugin):
    def __init__(self) -> None:
        self.evidence: list[Evidence] = []

    async def record(self, artifact: SemanticArtifact) -> None:
        if isinstance(artifact, Evidence):
            self.evidence.append(artifact)


async def main() -> None:
    collector = EvidenceCollector()
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))
    runtime.plugins.add(collector)
    engine = ParseEngine(provenance=AgxaiProvenanceRecorder(runtime))
    request = ParseRequest(
        parser=ApplicationLogParser(),
        source="db timeout\nservice down\n",
        context=ParseContext(source_id="db.log"),
    )
    with runtime.collect_runs() as runs:
        await engine.parse(request)
    print(dict(Counter(item.evidence_type for item in collector.evidence)))
    (run,) = runs
    print(run.execution.status, [item.summary for item in run.evidence])
    store = runtime.registry.require(ProvenanceStore)
    parse_evidence = run.evidence[0]
    lookup = RecordLookup(entity_id=str(parse_evidence.id), context=run.execution.context)
    parents = await store.parents(lookup)
    print([(str(link.source_id), link.relation) for link in parents])
    await runtime.close()


if __name__ == "__main__":
    asyncio.run(main())
```

```text
{'parsefabric.parse': 1, 'parsefabric.event': 2}
completed ['application-log 1 parsed 2 event(s)', 'timeout', 'service_down']
[('db.log', 'DERIVED_FROM')]
```

The recorder never closes the runtime: the application that built it does,
as `await runtime.close()` does here.

## What the recorder writes

For every parse record, into one agxai run:

| agxai record | Contents |
| --- | --- |
| Evidence of type `parsefabric.parse` (`PARSE_EVIDENCE_TYPE`) | A summary such as `application-log 1 parsed 2 event(s)`; metadata `parser_name`, `parser_version`, `succeeded`, `started_at`, `duration_ms`, the event, warning and issue counts or the `error_type`, and `partition_id`, `correlation_id` and `source_offset` when the context sets them |
| Link `DERIVED_FROM` (`DERIVED_FROM`) | From the source document (`context.source_id`, source type `parsefabric.source`) to the parse evidence, when the context names a source |
| Evidence of type `parsefabric.event` (`EVENT_EVIDENCE_TYPE`), one per event | The event type as summary, a source reference to the event's line and byte span, and the event's attributes only with `include_attributes=True` |
| Link `DERIVED_FROM` per event | From the parse evidence to the event evidence |

Raw sources are never sent. Event attributes are parsed content, so they are
left out unless you opt in.

| Argument | Default | Effect |
| --- | --- | --- |
| `runtime` | required | The `XAIRuntime` to write to |
| `record_events` | `True` | Record one evidence item per parsed event; set `False` to record only the parse |
| `include_attributes` | `False` | Include event attributes in event evidence |

## Runs

When a parse runs inside an agxai run that is current in the calling
context, for example inside a LangGraph node of a graph instrumented with
`runtime.instrument(...)`, the records join that run. Otherwise each parse
record starts its own run. It is finished as failed if parsing fails or
recording raises, and as cancelled if recording is cancelled. When both
parsing and recording fail, both exceptions are retained. Ordinary recording
and finalization failures are retained together in an exception group; asyncio
cancellation propagates with other failures linked as causes. The recorder
waits for its owned run to finish even if cancellation is requested again.
An application-owned current run is never finished by the recorder. If a
recording exception group contains both cancellation and an ordinary
failure, the run is marked failed. A cancelled recording after a failed
parse is marked cancelled, with the parse failure retained.

The engine records after parsing, so a parse cancelled before it produces an
outcome does not start a recorder-owned run. If `start_run` raises, agxai does
not return or collect the run. If its initial execution was written before a
later startup failure, agxai attempts to mark it failed; if that cleanup write
also fails, agxai logs a warning and the stored execution may remain running.

During finalization, agxai writes the terminal execution before updating the
in-memory run or emitting its terminal event. If that execution write fails,
the run remains running and no terminal event is emitted. Callers that
collect the run can retry finalization with the appropriate outcome after the
store recovers. A later event or provider failure can occur after the run is
terminal. Component write success is not itself a durability guarantee. A
cancellation that arrives after finalization starts is propagated after that
attempt finishes; it cannot change the status already selected for the run.

You can also make a run current yourself, to group a batch of parses:

```python
import asyncio

from agxai import FinishRunRequest, StartRunRequest, XAIRuntime

from parsefabric import BatchParseRequest, ParseContext, ParseEngine, ParseInput
from parsefabric.builtins import ApplicationLogParser
from parsefabric.integrations.agxai import AgxaiProvenanceRecorder


async def main() -> None:
    runtime = XAIRuntime()
    engine = ParseEngine(provenance=AgxaiProvenanceRecorder(runtime, record_events=False))
    request = BatchParseRequest(
        parser=ApplicationLogParser(),
        inputs=[
            ParseInput("db timeout\n", context=ParseContext(source_id="api.log")),
            ParseInput("service down\n", context=ParseContext(source_id="web.log")),
        ],
    )
    context = runtime.context_from_config({"metadata": {"job": "nightly"}})
    run = await runtime.start_run(StartRunRequest(context=context))
    with runtime.activate_run(run):
        await engine.parse_batch(request)
    await runtime.finish_run(FinishRunRequest(run=run))
    print(run.execution.status, [item.summary for item in run.evidence])
    await runtime.close()


if __name__ == "__main__":
    asyncio.run(main())
```

```text
completed ['application-log 1 parsed 1 event(s)', 'application-log 1 parsed 1 event(s)']
```

## Customize what happens downstream

ParseFabric's part ends at the runtime. Every choice after it belongs to
agxai and is made by your application on the `XAIRuntime`:

| To choose | Configure on agxai |
| --- | --- |
| Where runs, links and events are stored | `runtime.register(MyStore())` with a `ProvenanceStore`; the default is `InMemoryProvenanceStore` |
| Where canonical events are exported | `runtime.register(provider)` with `OpenTelemetryObservability`, `LangfuseObservability` or your own; the default is `NoOpObservability` |
| Which events are captured | `runtime.register(policy)` with a `CapturePolicy`; the default is `DefaultCapturePolicy` |
| Who receives evidence as it is recorded | `runtime.plugins.add(MyPlugin())` with an `XAIPlugin` |
| What happens when a store or plugin fails | `XAIRuntime(XAIConfig(failure_mode=...))` with `FailureMode.FAIL_OPEN` (the default), `FAIL_CLOSED` or `STRICT` |
| Concurrency and timeouts of agxai operations | `XAIConfig(max_concurrency=..., operation_timeout_seconds=...)` |

For example, to keep lineage in your own database and trace it with
OpenTelemetry:

<!-- docs-test: skip -->
```python
from agxai import (
    FailureMode,
    OpenTelemetryObservability,
    XAIConfig,
    XAIRuntime,
)

from parsefabric import ParseEngine
from parsefabric.integrations.agxai import AgxaiProvenanceRecorder

runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))
runtime.register(PostgresProvenanceStore(dsn))  # your ProvenanceStore
runtime.register(OpenTelemetryObservability())
engine = ParseEngine(provenance=AgxaiProvenanceRecorder(runtime), strict_provenance=True)
```

Two failure policies apply, one on each side of the boundary:

- agxai's `failure_mode` decides whether a failing store, provider or plugin
  raises out of the recorder. Under `FAIL_OPEN`, agxai logs the failure and
  keeps it in `runtime.errors` instead. A failed terminal execution write
  still leaves the run running; other swallowed failures may be followed by
  a successful finalization.
- ParseFabric's `strict_provenance` decides what a raising recorder does to
  the parse: log it (the default) or raise `ProvenanceError`. See
  [best effort or strict](../guide/provenance.md#best-effort-or-strict).

The agxai documentation describes each component in detail. The
[API reference](../reference/agxai.md) lists the recorder and its constants.
