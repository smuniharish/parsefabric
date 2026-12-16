# Quickstart

This page walks through the core workflow: parse text, read the evidence,
handle input that cannot be parsed, parse a stream, and store events
compactly. Every snippet is a complete program that you can run as is.

ParseFabric is asynchronous. Scripts start the event loop with
`asyncio.run`; inside an async application or a notebook, `await` the same
calls directly.

## Parse a document

```python
import asyncio

from parsefabric import ParseContext, ParseEngine, ParseRequest
from parsefabric.builtins import ApplicationLogParser

LOG = """\
2026-10-04T08:15:02Z INFO checkout started
2026-10-04T08:15:04Z ERROR payment gateway timed out after 30s
2026-10-04T08:15:09Z WARN retrying payment in 5s
"""


async def main() -> None:
    request = ParseRequest(
        parser=ApplicationLogParser(),
        source=LOG,
        context=ParseContext(source_id="checkout.log"),
    )
    result = await ParseEngine().parse(request)
    for event in result.events:
        print(event.evidence.line_number, event.event_type, event.severity)


asyncio.run(main())
```

Output:

```text
2 timeout ERROR
2 error ERROR
3 retry None
3 warning WARNING
```

`ParseEngine.parse` takes one `ParseRequest` (the parser, the source and an
optional `ParseContext`) and returns a `ParseResult`. Every engine operation
takes a single request object like this one. The application-log parser checks every line against
patterns for common failure signals (timeouts, refused connections,
authentication failures, retries and more) and for `ERROR` and `WARN`
levels. A line that matches several patterns produces several events; a line
that matches none, such as line 1, produces no event.

## Read the evidence

Every event records where it came from:

```python
import asyncio
import json

from parsefabric import ParseContext, ParseEngine, ParseRequest
from parsefabric.builtins import ApplicationLogParser


async def main() -> None:
    result = await ParseEngine().parse(
        ParseRequest(
            parser=ApplicationLogParser(),
            source="2026-10-04T08:15:04Z ERROR payment gateway timed out after 30s\n",
            context=ParseContext(source_id="checkout.log"),
        )
    )
    print(json.dumps(result.events[0].to_dict(), indent=2))


asyncio.run(main())
```

Output:

```json
{
  "schema_version": "1",
  "event_type": "timeout",
  "attributes": {
    "message": "2026-10-04T08:15:04Z ERROR payment gateway timed out after 30s"
  },
  "timestamp": null,
  "severity": "ERROR",
  "confidence": null,
  "evidence": {
    "source_id": "checkout.log",
    "start_offset": 0,
    "end_offset": 63,
    "line_number": 1,
    "parser_name": "application-log",
    "parser_version": "1",
    "pattern_name": "timeout",
    "partition_id": null,
    "correlation_id": null
  }
}
```

| Evidence field | Meaning |
| --- | --- |
| `source_id` | The source you named in the `ParseContext` |
| `start_offset`, `end_offset` | UTF-8 byte span of the line, terminator included |
| `line_number` | 1-based line number |
| `parser_name`, `parser_version` | The parser that produced the event |
| `pattern_name` | The pattern that matched |
| `partition_id`, `correlation_id` | Set when you parse partitions or correlate work |

## Handle input that cannot be parsed

`ParseEngine.parse` raises the parser's exception. A batch with
`continue_on_error=True` records each failure as a `ParseIssue` in that
input's result instead, and carries on with the other inputs:

```python
import asyncio

from parsefabric import BatchParseRequest, ParseEngine, ParseInput
from parsefabric.builtins import ApplicationLogParser


async def main() -> None:
    request = BatchParseRequest(
        parser=ApplicationLogParser(),
        inputs=[ParseInput(b"\xff not UTF-8")],
        continue_on_error=True,
    )
    (result,) = await ParseEngine().parse_batch(request)
    for issue in result.errors:
        print(issue.error_type, "-", issue.message)


asyncio.run(main())
```

Output:

```text
UnicodeDecodeError - 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte
```

## Parse a stream

`parse_stream` reads `ParseInput` items lazily from any iterable or async
iterable and yields one result per input as soon as it is ready. By default
one parse runs at a time, so results arrive in input order:

```python
import asyncio

from parsefabric import BatchParseRequest, ParseEngine, ParseInput
from parsefabric.builtins import ApplicationLogParser

LINES = ["request 1 timed out", "request 2 completed", "connection refused by db-1"]


async def main() -> None:
    request = BatchParseRequest(
        parser=ApplicationLogParser(),
        inputs=(ParseInput(line) for line in LINES),
    )
    async for result in ParseEngine().parse_stream(request):
        print([event.event_type for event in result.events])


asyncio.run(main())
```

Output:

```text
['timeout']
[]
['connection_failure']
```

Set `max_concurrency` to parse several inputs at once; results then arrive in
completion order. `parse_batch` takes the same request and returns every
result in input order. See [Parsing and evidence](../guide/parsing.md#batches-and-streams)
and [Streaming and execution](../guide/execution.md).

## Store and restore events

Aggregation groups repeated events into compact evidence without losing any
of them. The aggregates serialize to JSON and rebuild the exact original
events:

```python
import asyncio

from parsefabric import (
    AggregateRequest,
    DeserializeRequest,
    MaterializeRequest,
    ParseContext,
    ParseEngine,
    ParseRequest,
    SerializeRequest,
)
from parsefabric.builtins import ApplicationLogParser

LOG = "database timeout\n" * 3 + "service down\n"


async def main() -> None:
    engine = ParseEngine()
    parser = ApplicationLogParser()
    context = ParseContext(source_id="db.log")
    result = await engine.parse(ParseRequest(parser=parser, source=LOG, context=context))

    aggregates = await engine.aggregate(AggregateRequest(parser=parser, events=result.events))
    stored = await engine.serialize(SerializeRequest(aggregates))
    print(f"{len(result.events)} events in {len(aggregates)} aggregates")
    for aggregate in aggregates:
        for group in aggregate.groups:
            for entry in group.evidence:
                print(aggregate.event_type, entry.occurrences, list(entry.positions))

    restored = await engine.materialize(
        MaterializeRequest(
            parser=parser,
            source=LOG,
            aggregates=await engine.deserialize(DeserializeRequest(stored)),
            context=context,
        )
    )
    print("identical:", restored == result.events)


asyncio.run(main())
```

Output:

```text
4 events in 2 aggregates
timeout 3 [1, 2, 3]
service_down 1 [4]
identical: True
```

The application-log parser is deterministic, so its aggregates store line
positions instead of whole events. `materialize` parses the source again and
verifies the result against the aggregates, checksums included. See
[Aggregation and storage](../guide/aggregation.md).

## Next steps

- Learn how results and evidence are structured in
  [Parsing and evidence](../guide/parsing.md).
- Pick a parser from the [built-in parsers](../guide/builtin-parsers.md), or
  [write your own](../guide/custom-parsers.md).
- Parse documents that mix logs, JSON and code with
  [mixed content](../guide/mixed-content.md).
- Browse the runnable [examples](../examples.md).
