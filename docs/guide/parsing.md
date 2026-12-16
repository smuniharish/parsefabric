# Parsing and evidence

Every parser turns one input into a `ParseResult`: a sequence of events, each
with evidence of where it came from, plus any recorded issues and match
statistics. This page explains those building blocks and how the engine
completes them.

<figure class="diagram" markdown="span">
  ![A source and its ParseContext go to parser.parse, which produces events with line, byte span and pattern evidence; the engine fills missing source, parser, version, partition and correlation fields; failures in a batch with continue_on_error become ParseIssue records; everything ends up in a ParseResult.](../assets/diagrams/parse-flow.png){ width="528" }
  <figcaption>The parser records positions and patterns; the engine fills
  identifying fields that the parser left empty.</figcaption>
</figure>

## Run a parser

Every `ParseEngine` operation takes one request object. To parse one input,
pass a `ParseRequest` with the parser, the source and an optional
`ParseContext`:

<!-- docs-test: skip -->
```python
result = await engine.parse(ParseRequest(parser=parser, source=text, context=context))
```

The engine runs the parse on its [execution backend](execution.md) and then:

- fills evidence fields that the parser left empty (`source_id`,
  `parser_name`, `parser_version`, `partition_id`, `correlation_id`) from the
  context and the parser's identity,
- reports lifecycle events to an [observability sink](observability.md), and
- hands one record to the [provenance recorder](provenance.md), if one is
  configured.

How parses run (the backend, a per-parse `timeout`, the sink, the provenance
recorder and the codec) is engine configuration, set once with keyword
arguments on `ParseEngine`. A request carries only the input of one call.
Requests are immutable and validate their fields at construction. Each engine
operation rejects a wrong request class with `TypeError` before doing work.
`parse_stream` checks the class when called; it consumes items lazily.

You can also call `await parser.parse(source, context=context)` directly;
`context` is keyword-only. The built-in parsers fill their own evidence, so
the events are the same; you only lose the backend, the timeout, the
lifecycle events and the provenance record.

## Batches and streams

A `BatchParseRequest` parses many inputs with one parser. Each input is a
`ParseInput` with its own source and context; any other item raises
`TypeError`. Inputs come from a synchronous or an asynchronous iterable and
are read lazily, only when there is room for another parse.

| Method | Returns | Order |
| --- | --- | --- |
| `parse_stream(request)` | An async iterator that yields each result as soon as it is ready | Input order when `max_concurrency` is 1; completion order otherwise |
| `parse_batch(request)` | A tuple of every result | Always input order |

```python
import asyncio

from parsefabric import BatchParseRequest, ParseContext, ParseEngine, ParseInput
from parsefabric.builtins import ApplicationLogParser

LOGS = {
    "api.log": "upstream timed out\n",
    "db.log": b"\xff not UTF-8",
    "auth.log": "permission denied for user 7\n",
}


async def main() -> None:
    request = BatchParseRequest(
        parser=ApplicationLogParser(),
        inputs=[ParseInput(text, ParseContext(source_id=name)) for name, text in LOGS.items()],
        max_concurrency=2,
        continue_on_error=True,
    )
    for result in await ParseEngine().parse_batch(request):
        if result.errors:
            issue = result.errors[0]
            print(issue.input_index, issue.source_id, issue.error_type)
        else:
            print([event.event_type for event in result.events])


asyncio.run(main())
```

Output:

```text
['timeout']
1 db.log UnicodeDecodeError
['authorization_failure']
```

The batch policy lives on the request:

`max_concurrency`
:   How many parses may be in flight at once; defaults to 1. A value above 1
    needs a parser whose capabilities declare it parallel-safe, otherwise
    building the request raises `CapabilityError`. A value that is not a
    positive integer raises `ValueError`.

`continue_on_error`
:   By default the first failure stops the batch and propagates; outstanding
    parses are cancelled. With `continue_on_error=True`, a failed input
    yields a result whose `errors` holds one `ParseIssue` with the exception
    type, message, traceback, `source_id` and the zero-based `input_index` of
    the input, which identifies it when results arrive out of order. A
    timeout becomes an issue too. Cancellation always propagates.

Concurrency is bounded and back-pressured: `parse_stream` reads the next
input only when fewer than `max_concurrency` parses are in flight, so a slow
consumer slows the producer and memory stays bounded however long the stream
is. Closing or cancelling the iterator cancels outstanding parses. A batch
built from an iterator or a generator can be consumed only once.

## Describe the input

`ParseContext` describes where an input comes from. Every field is optional:

| Field | Meaning |
| --- | --- |
| `source_id` | Name of the source, such as a file name or stream identifier |
| `correlation_id` | Identifier that ties the parse to a request, job or trace |
| `partition_id` | Identifier of the partition when a document is split |
| `source_offset` | Byte offset of this input within its document; shifts every byte span |

### Identifier validation

Source, correlation and partition IDs, parser names and versions, pattern names
and other identity fields must be non-empty Unicode strings with no leading or
trailing whitespace. Invalid identifiers raise `ValueError`. Valid identifiers
are kept exactly as supplied: internal spaces and Unicode are allowed, and
there is no trimming or normalization. Use `None` for an unknown identifier
where the field is optional. This rule does not apply to free text such as
event messages and warnings.

## Events

A `ParsedEvent` is one normalized finding:

| Field | Meaning |
| --- | --- |
| `event_type` | Kind of finding, such as `timeout` or `json_record` |
| `attributes` | JSON-compatible details, such as `message` or `level` |
| `timestamp` | Timezone-aware time of the finding, if known |
| `severity` | Severity label, such as `ERROR`, if known |
| `confidence` | Number between 0 and 1, for parsers that estimate it |
| `evidence` | Where the event came from |

Events are immutable and validated when they are created. Attributes must be
JSON-compatible (strings, finite numbers, booleans, `None`, lists and
string-keyed objects, nested at most `MAX_JSON_DEPTH` levels) and are copied,
so a mapping you keep using cannot change an event. Naive timestamps,
confidence outside 0–1 and invalid event types raise `ValueError`.

## Evidence

`Evidence` records the provenance of one event:

| Field | Filled by |
| --- | --- |
| `line_number` | The parser: 1-based line of the match |
| `start_offset`, `end_offset` | The parser: UTF-8 byte span, line terminator included |
| `pattern_name` | The parser: the pattern that matched |
| `source_id` | The parser or the engine, from the context |
| `parser_name`, `parser_version` | The parser or the engine, from the parser's identity |
| `partition_id`, `correlation_id` | The parser or the engine, from the context |

Byte offsets refer to the UTF-8 encoding of the input, so you can slice the
original bytes with `data[start_offset:end_offset]` even when the text
contains non-ASCII characters. Line-oriented parsers split lines on the same
boundaries as `str.splitlines`.

## Results

| Field | Meaning |
| --- | --- |
| `events` | Parsed events in source order |
| `warnings` | Non-fatal messages from the parser |
| `errors` | `ParseIssue` records of failures that were recorded instead of raised |
| `pattern_statistics` | Match count of every pattern, including patterns that never matched |
| `parser_name`, `parser_version` | The parser that produced the result |
| `correlation_id` | The correlation identifier of the parse |
| `llm_result` | An optional [evidence summary](summaries.md) attached to the result |

## Failures

`ParseEngine.parse` raises whatever the parser or the backend raises, and
`TimeoutError` when the parse outlasts the engine's `timeout`; cancellation
always propagates. To record failures instead of raising them, parse a batch
with `continue_on_error=True` (see [Batches and streams](#batches-and-streams)),
even for a single input. Some parsers record expected problems as issues on
their own: `JSONParser` and `CLIOutputParser`, for example, return an
`unparsed` event and an issue for input they cannot decode.

All ParseFabric exceptions derive from `ParseFabricError`; see the
[errors reference](../reference/errors.md).

## Serialize results

`dumps_result` and `loads_result` convert results to and from strict JSON, and
`iter_ndjson` writes one result per line for log pipelines:

```python
import asyncio

from parsefabric import ParseContext, ParseEngine, ParseRequest
from parsefabric.builtins import ApplicationLogParser
from parsefabric.serialization import dumps_result, iter_ndjson, loads_result


async def main() -> None:
    engine = ParseEngine()
    parser = ApplicationLogParser()
    context = ParseContext(source_id="api.log")
    results = [
        await engine.parse(ParseRequest(parser=parser, source=line, context=context))
        for line in ("upstream timed out", "permission denied for user 7")
    ]

    restored = loads_result(dumps_result(results[0]))
    print("round trip:", restored == results[0])
    lines = list(iter_ndjson(results))
    event_types = [loads_result(line).events[0].event_type for line in lines]
    print(len(lines), "NDJSON lines:", event_types)


asyncio.run(main())
```

Output:

```text
round trip: True
2 NDJSON lines: ['timeout', 'authorization_failure']
```

Decoding is strict: unknown or missing fields, duplicate keys, non-finite
numbers and invalid UTF-8 raise `SerializationError`. Every result and event
carries a `schema_version` that identifies its format.
