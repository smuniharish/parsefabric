# Provenance recorders

A provenance recorder receives one `ProvenanceRecord` after every parse and
writes it wherever your lineage lives: an audit log, a message queue, a
database or a provenance system. ParseFabric ships
[`AgxaiProvenanceRecorder`](../integrations/agxai.md); the
[provenance guide](../guide/provenance.md) explains what a record contains
and how the engine treats recorder failures.

Subclass `ProvenanceRecorder` and implement:

| Member | Contract |
| --- | --- |
| `async record(record)` | Persist or forward one `ProvenanceRecord`; the engine awaits it after every parse, so keep it fast or buffer |
| `async flush()` | Optional: deliver buffered records |
| `async close()` | Optional: flush and release connections; your application calls it at shutdown |

A recorder may raise: by default the engine logs the failure on the
`parsefabric.provenance` logger, and with `strict_provenance=True` it raises
`ProvenanceError`. Do not retry forever inside `record`, because the parse
waits for it.

This recorder buffers JSON lines and writes them in batches. It records only
counts and locations, never event attributes:

```python
import asyncio
import io
import json

from parsefabric import ParseContext, ParseEngine, ParseRequest
from parsefabric.builtins import ApplicationLogParser
from parsefabric.provenance import ProvenanceRecord, ProvenanceRecorder
from parsefabric.testing import check_provenance_recorder


class JSONLinesRecorder(ProvenanceRecorder):
    """Buffer one JSON line per parse and write them in batches."""

    def __init__(self, stream: io.TextIOBase, *, batch_size: int = 100) -> None:
        self._stream = stream
        self._batch_size = batch_size
        self._buffer: list[str] = []

    async def record(self, record: ProvenanceRecord) -> None:
        context = record.context
        line = {
            "parser": f"{record.parser_name}@{record.parser_version}",
            "source_id": context.source_id if context else None,
            "succeeded": record.succeeded,
            "events": len(record.result.events) if record.result else 0,
            "error": type(record.error).__name__ if record.error else None,
        }
        self._buffer.append(json.dumps(line, sort_keys=True))
        if len(self._buffer) >= self._batch_size:
            await self.flush()

    async def flush(self) -> None:
        lines, self._buffer = self._buffer, []
        if lines:
            await asyncio.to_thread(self._stream.write, "\n".join(lines) + "\n")

    async def close(self) -> None:
        await self.flush()


async def main() -> None:
    await check_provenance_recorder(JSONLinesRecorder(io.StringIO()))
    output = io.StringIO()
    recorder = JSONLinesRecorder(output)
    engine = ParseEngine(provenance=recorder)
    request = ParseRequest(
        parser=ApplicationLogParser(),
        source="db timeout\n",
        context=ParseContext(source_id="api.log"),
    )
    await engine.parse(request)
    await recorder.close()
    print(output.getvalue(), end="")


if __name__ == "__main__":
    asyncio.run(main())
```

```text
{"error": null, "events": 1, "parser": "application-log@1", "source_id": "api.log", "succeeded": true}
```

`check_provenance_recorder(recorder)` records a successful and a failed
record, then flushes and closes the recorder; it fails if the recorder
raises.

## Guidelines

- **Never store the source.** A record does not contain it; keep it that way
  downstream. Event attributes are parsed content, so store them only when
  your data policy allows it.
- **Expect concurrency.** With `max_concurrency` above 1, `record` is called
  from concurrent parses; protect shared buffers if you await between
  reading and writing them.
- **Join the caller's context.** `record` runs in the context of the parse,
  so context variables such as a current trace or run are visible, as the
  agxai adapter uses to join the current agxai run.
- **Own the lifecycle.** The engine never calls `flush` or `close`.
