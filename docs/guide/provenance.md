# Provenance

Provenance is a durable record of **which parser produced which events from
which source**. Lifecycle events ([observability](observability.md)) tell
operators what the engine is doing right now; provenance records tell you,
later, where a result came from.

ParseFabric defines only the boundary: after a parse succeeds or fails, the
engine builds one `ProvenanceRecord` and hands it to the `ProvenanceRecorder`
you configure. A cancelled parse produces no record.
Where records go, how they are stored and how they are exported is up to the
recorder. ParseFabric ships one adapter, for
[agxai](../integrations/agxai.md), and you can write your own in a few lines
([provenance recorders](../extending/provenance-recorders.md)).

<figure class="diagram" markdown="span">
  ![ParseEngine hands one ProvenanceRecord per parse to a ProvenanceRecorder: the agxai adapter or your own. The agxai adapter writes to an application-owned XAIRuntime, which sends records to the provenance store, observability provider, plugins and capture policy the application chose.](../assets/diagrams/provenance.png){ width="784" }
  <figcaption>The core defines the recorder boundary; every component after
  it is chosen by your application.</figcaption>
</figure>

## Record provenance

Pass a recorder to the engine. Every parse, including each input of
`parse_stream` and `parse_batch`, produces exactly one record when it
succeeds or raises an ordinary exception. Cancellation during parsing
propagates without producing a record:

```python
import asyncio

from parsefabric import (
    BatchParseRequest,
    ParseContext,
    ParseEngine,
    ParseInput,
    ProvenanceRecord,
    ProvenanceRecorder,
)
from parsefabric.builtins import ApplicationLogParser


class ListRecorder(ProvenanceRecorder):
    def __init__(self) -> None:
        self.records: list[ProvenanceRecord] = []

    async def record(self, record: ProvenanceRecord) -> None:
        self.records.append(record)


async def main() -> None:
    recorder = ListRecorder()
    engine = ParseEngine(provenance=recorder)
    request = BatchParseRequest(
        parser=ApplicationLogParser(),
        inputs=[
            ParseInput("db timeout\n", context=ParseContext(source_id="api.log")),
            ParseInput(b"\xff not UTF-8", context=ParseContext(source_id="bad.log")),
        ],
        continue_on_error=True,
    )
    await engine.parse_batch(request)
    for record in recorder.records:
        if record.result is not None:
            outcome = f"{len(record.result.events)} event(s)"
        else:
            outcome = type(record.error).__name__
        print(record.context.source_id, record.parser_name, record.succeeded, outcome)


if __name__ == "__main__":
    asyncio.run(main())
```

```text
api.log application-log True 1 event(s)
bad.log application-log False UnicodeDecodeError
```

The verification parse inside `materialize` is not recorded: it rebuilds
events you already recorded when you first parsed the source.

## What a record contains

| Field | Contents |
| --- | --- |
| `parser_name`, `parser_version` | The parser that ran |
| `context` | The `ParseContext` the input was parsed with: source, partition, correlation and offsets |
| `started_at`, `completed_at` | Timezone-aware start and end times |
| `result` | The enriched `ParseResult` of a successful parse, with every event's `Evidence` |
| `error` | The exception of a failed parse, including a `TimeoutError` |
| `succeeded` | Whether `result` is set |

Exactly one of `result` and `error` is set. The source itself is never part
of a record, so a recorder cannot leak raw input by accident; each event's
`Evidence` locates it in the source by line and byte span instead. Event
attributes are parsed content, so decide deliberately whether your recorder
stores them.

## Best effort or strict

By default provenance is **best effort**: if the recorder raises, the engine
logs the failure on the `parsefabric.provenance` logger and returns the parse
result unchanged. A provenance outage never stops parsing.

Set `strict_provenance=True` when a result without a provenance record must
not be used. A recorder failure then raises `ProvenanceError`, chained to the
recorder's exception, even under `continue_on_error`:

```python
import asyncio

from parsefabric import (
    ParseEngine,
    ParseRequest,
    ProvenanceError,
    ProvenanceRecord,
    ProvenanceRecorder,
)
from parsefabric.builtins import ApplicationLogParser


class OfflineRecorder(ProvenanceRecorder):
    async def record(self, record: ProvenanceRecord) -> None:
        raise ConnectionError("audit store unavailable")


async def main() -> None:
    request = ParseRequest(parser=ApplicationLogParser(), source="db timeout\n")
    relaxed = ParseEngine(provenance=OfflineRecorder())
    print(len((await relaxed.parse(request)).events))
    strict = ParseEngine(provenance=OfflineRecorder(), strict_provenance=True)
    try:
        await strict.parse(request)
    except ProvenanceError as error:
        print(type(error).__name__, "-", type(error.__cause__).__name__)


if __name__ == "__main__":
    asyncio.run(main())
```

```text
1
ProvenanceError - ConnectionError
```

When a parse error is already propagating, it remains the error you get; a
recorder failure is logged. With `continue_on_error=True`, a parse failure
would instead become a `ParseIssue`, so strict provenance still raises if
recording it fails.

## Turn provenance off

Provenance is off unless you configure a recorder: `ParseEngine()` records
nothing and adds no overhead. To turn it off for one workload, build that
engine without `provenance=`.

## Recorder lifecycle

The engine awaits `record` after each completed or failed parse, so a slow
destination slows parsing down. Buffer or batch in the recorder and deliver
in `flush`. The engine never calls `flush` or `close`; the application that
built the recorder calls them, for example at shutdown.

## Provenance with agxai

[agxai](https://pypi.org/project/agxai/) is an explainability runtime that
stores evidence and lineage. Install the extra and pass an
`AgxaiProvenanceRecorder` built on your own `XAIRuntime`:

```bash
pip install "parsefabric[agxai]"
```

The adapter turns each record into agxai evidence linked to the source
document, and joins the agxai run that is already current, for example inside
an instrumented LangGraph node. ParseFabric never chooses agxai's provenance
store, observability provider, capture policy, plugins or failure mode: you
configure them on the runtime. See [agxai provenance](../integrations/agxai.md)
for the full mapping, a runnable example and downstream customization.
