# Provenance and agxai

Read this when an application must record which parser produced which
events from which source, or must feed parses into agxai. The full guides are
[Provenance](https://parsefabric.readthedocs.io/en/latest/guide/provenance/)
and [agxai provenance](https://parsefabric.readthedocs.io/en/latest/integrations/agxai/).

## The boundary

Provenance is off by default. Pass a `ProvenanceRecorder` to the engine to
turn it on; pass none to keep it off:

<!-- docs-test: skip -->
```python
engine = ParseEngine(provenance=recorder, strict_provenance=False)
```

- The engine sends one `ProvenanceRecord` per `engine.parse` call and per
  `parse_stream` or `parse_batch` input, including failed ones. The
  verification parse inside `materialize` is not recorded.
- A record holds `parser_name`, `parser_version`, `context`, timezone-aware
  `started_at` and `completed_at`, and exactly one of `result` or `error`;
  `record.succeeded` tells which. It never holds the raw source.
- Best effort by default: a failing recorder is logged on the
  `parsefabric.provenance` logger and the result is unchanged. With
  `strict_provenance=True` the engine raises `ProvenanceError`, chained to
  the recorder's error. When the parse itself failed, the parse error wins
  and the recorder failure is only logged.
- The engine never calls the recorder's `flush()` or `close()`; the
  application does, at shutdown.
- A custom recorder subclasses `ProvenanceRecorder` and implements
  `async record(record)`; the parsefabric-extend skill covers it.

## agxai

Install `parsefabric[agxai]`. The application builds and owns the
`XAIRuntime`; the adapter only writes into it:

<!-- docs-test: skip -->
```python
from agxai import XAIRuntime

from parsefabric import ParseEngine
from parsefabric.integrations.agxai import AgxaiProvenanceRecorder

runtime = XAIRuntime()
recorder = AgxaiProvenanceRecorder(runtime, record_events=True, include_attributes=False)
engine = ParseEngine(provenance=recorder)
...
await runtime.close()  # the recorder never closes the runtime
```

- Each parse becomes evidence of type `parsefabric.parse`
  (`PARSE_EVIDENCE_TYPE`), linked `DERIVED_FROM` from `context.source_id`
  when the context names a source. With `record_events=True` (the default)
  each event becomes `parsefabric.event` (`EVENT_EVIDENCE_TYPE`) evidence
  with its line and byte span, linked `DERIVED_FROM` from the parse evidence.
- Event attributes are parsed content and are sent only with
  `include_attributes=True`. Raw sources are never sent.
- Parses inside a current agxai run (for example a run made current with
  `runtime.activate_run(run)`, or an instrumented graph) join it; otherwise
  each parse gets its own run, finished as failed when the parse failed.
- `recorder.flush()` calls `runtime.flush()`.

## Downstream choices belong to agxai

Never hard-code a store, exporter or plugin in ParseFabric code. Configure
them on the application's runtime:

| To choose | Configure |
| --- | --- |
| Where lineage is stored | `runtime.register(ProvenanceStore, store)`; default `InMemoryProvenanceStore` |
| Where events are exported | `runtime.register(ObservabilityProvider, provider)`, for example `OpenTelemetryObservability()`; default `NoOpObservability` |
| Which events are captured | `runtime.register(CapturePolicy, policy)` |
| Who receives evidence | `XAIRuntime(plugins=(plugin,))` with `XAIPlugin` subclasses |
| What a failing store or plugin does | `XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))`; default `FAIL_OPEN` |

agxai's `failure_mode` decides whether a downstream failure reaches the
recorder; ParseFabric's `strict_provenance` decides whether a recorder
failure reaches the caller. Use `FAIL_CLOSED` with `strict_provenance=True`
when lineage is mandatory.
