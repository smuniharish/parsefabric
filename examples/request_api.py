"""Every engine operation takes one request object.

Shows a single parse, an ordered batch, a stream, per-batch error handling,
the engine's timeout, and aggregate, merge and materialize requests.

Run: python examples/request_api.py
"""

import asyncio
from collections.abc import AsyncIterator
from typing import override

from parsefabric import (
    AggregateRequest,
    BatchParseRequest,
    MaterializeRequest,
    MergeRequest,
    ParseContext,
    ParseEngine,
    ParseInput,
    Parser,
    ParserCapabilities,
    ParseRequest,
    ParseResult,
)
from parsefabric.builtins import ApplicationLogParser

DOCUMENTS = {
    "api.log": "ERROR upstream timeout\nWARN slow response from payments\n",
    "worker.log": "ERROR upstream timeout\nERROR connection refused by db-1\n",
    "batch.log": "WARN disk usage at 91%\n",
}


class SlowParser(Parser):
    """A parser that outlasts the engine's timeout."""

    @property
    @override
    def name(self) -> str:
        return "slow"

    @property
    @override
    def version(self) -> str:
        return "1"

    @property
    @override
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(deterministic=True, parallel_safe=True)

    @override
    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        await asyncio.sleep(5)
        return ParseResult(parser_name=self.name, parser_version=self.version)


def inputs() -> list[ParseInput]:
    return [
        ParseInput(source, ParseContext(source_id=source_id))
        for source_id, source in DOCUMENTS.items()
    ]


async def live_lines() -> AsyncIterator[ParseInput]:
    for number in range(1, 5):
        await asyncio.sleep(0)
        yield ParseInput(f"ERROR job {number} timeout\n", ParseContext(source_id=f"job-{number}"))


async def main() -> None:
    parser = ApplicationLogParser()
    engine = ParseEngine()

    single = await engine.parse(
        ParseRequest(parser=parser, source=DOCUMENTS["api.log"], context=inputs()[0].context)
    )
    print("parse:", [event.event_type for event in single.events])

    batch = await engine.parse_batch(
        BatchParseRequest(parser=parser, inputs=inputs(), max_concurrency=3)
    )
    for source_id, result in zip(DOCUMENTS, batch, strict=True):
        print(f"batch: {source_id:<10} {[event.event_type for event in result.events]}")

    streamed = [
        result
        async for result in engine.parse_stream(
            BatchParseRequest(parser=parser, inputs=live_lines(), max_concurrency=2)
        )
    ]
    print("stream:", sum(len(result.events) for result in streamed), "events from 4 inputs")

    mixed = [*inputs()[:1], ParseInput(42), *inputs()[1:2]]
    tolerant = await engine.parse_batch(
        BatchParseRequest(parser=parser, inputs=mixed, continue_on_error=True)
    )
    for result in tolerant:
        for issue in result.errors:
            print(f"continue_on_error: input {issue.input_index} failed with {issue.error_type}")
    print("continue_on_error: results", len(tolerant))

    bounded = ParseEngine(timeout=0.05)
    try:
        await bounded.parse(ParseRequest(parser=SlowParser(), source="anything"))
    except TimeoutError:
        print("timeout: parse cancelled after 0.05s")
    timed_out = await bounded.parse_batch(
        BatchParseRequest(
            parser=SlowParser(), inputs=[ParseInput("a"), ParseInput("b")], continue_on_error=True
        )
    )
    print("timeout in batch:", [result.errors[0].error_type for result in timed_out])

    per_document = [
        await engine.aggregate(AggregateRequest(parser=parser, events=result.events))
        for result in batch
    ]
    merged = await engine.merge_aggregates(
        MergeRequest(
            parser=parser,
            aggregates=[aggregate for aggregates in per_document for aggregate in aggregates],
        )
    )
    for aggregate in merged:
        print(f"merged: {aggregate.source_id:<10} {aggregate.event_type!r} x{aggregate.count}")

    restored = await engine.materialize(
        MaterializeRequest(
            parser=parser,
            source=DOCUMENTS["worker.log"],
            aggregates=per_document[1],
            context=ParseContext(source_id="worker.log"),
        )
    )
    print("materialize exact:", restored == batch[1].events)


if __name__ == "__main__":
    asyncio.run(main())
