"""Split a large log into partitions, parse them in processes and verify parity.

Run: python examples/partitioning.py
"""

import asyncio
from collections.abc import Iterable
from dataclasses import replace

from parsefabric import (
    AggregateRequest,
    BatchParseRequest,
    MaterializeRequest,
    ParseContext,
    ParsedEvent,
    ParseEngine,
    ParseInput,
    ParseRequest,
    ParseResult,
)
from parsefabric.builtins import ApplicationLogParser
from parsefabric.execution import ProcessExecutionBackend
from parsefabric.partitioning import LinePartitioner, Partition

SOURCE_ID = "application.log"


def partition_input(partition: Partition) -> ParseInput:
    """Describe one partition; offsets stay document-relative."""
    return ParseInput(
        partition.content,
        ParseContext(
            source_id=partition.source_id,
            partition_id=partition.partition_id,
            source_offset=partition.start_offset,
        ),
    )


def rebase(partition: Partition, result: ParseResult) -> list[ParsedEvent]:
    """Turn partition-relative line numbers into document line numbers.

    The partition identifier is dropped so that the events compare equal to
    a whole-document parse.
    """
    return [
        event.with_evidence(
            replace(
                event.evidence,
                line_number=partition.start_line + (event.evidence.line_number or 1) - 1,
                partition_id=None,
            )
        )
        for event in result.events
    ]


async def parse_partitioned(lines: Iterable[str]) -> tuple[int, list[ParsedEvent]]:
    """Parse ``lines`` partition by partition and check the whole-document result."""
    parser = ApplicationLogParser()
    partitions = [
        partition
        async for partition in LinePartitioner(max_lines=500).partition(
            lines, source_id=SOURCE_ID, capabilities=parser.capabilities
        )
    ]
    async with ProcessExecutionBackend(max_workers=2) as backend:
        results = await ParseEngine(backend=backend).parse_batch(
            BatchParseRequest(
                parser=parser,
                inputs=[partition_input(partition) for partition in partitions],
                max_concurrency=4,
            )
        )
    events = [
        event
        for partition, result in zip(partitions, results, strict=True)
        for event in rebase(partition, result)
    ]

    source = "".join(partition.content for partition in partitions)
    engine = ParseEngine()
    context = ParseContext(source_id=SOURCE_ID)
    whole = await engine.parse(ParseRequest(parser=parser, source=source, context=context))
    if tuple(events) != whole.events:
        raise RuntimeError("partitioned events differ from whole-document parsing")
    aggregates = await engine.aggregate(AggregateRequest(parser=parser, events=events))
    restored = await engine.materialize(
        MaterializeRequest(parser=parser, source=source, aggregates=aggregates, context=context)
    )
    if restored != whole.events:
        raise RuntimeError("aggregates do not rebuild the events")
    return len(partitions), events


async def main() -> None:
    lines = ["database timeout", "service down", "connection refused"] * 1000
    partitions, events = await parse_partitioned(lines)
    print(f"{len(lines)} lines in {partitions} partitions -> {len(events)} events")
    print("identical to parsing the whole document: True")
    print("aggregates rebuild every event: True")


if __name__ == "__main__":
    asyncio.run(main())
