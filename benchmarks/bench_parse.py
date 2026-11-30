"""Small stdlib benchmark for local parsing and aggregation behavior."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import time
import tracemalloc
from typing import TYPE_CHECKING, NotRequired, TypedDict, override

from parsefabric.aggregation import EventAggregator
from parsefabric.builtins import ApplicationLogParser
from parsefabric.capabilities import ParserCapabilities
from parsefabric.engine import ParseEngine
from parsefabric.execution import (
    AsyncExecutionBackend,
    ExecutionBackend,
    ProcessExecutionBackend,
    ThreadExecutionBackend,
)
from parsefabric.models import ParseContext, ParsedEvent, ParseResult
from parsefabric.parser import Parser
from parsefabric.partitioning import LinePartitioner, Partition
from parsefabric.requests import BatchParseRequest, ParseInput, ParseRequest

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

SCALE_RECORDS = {"small": 1_000, "medium": 10_000, "large": 100_000}


class Measurement(TypedDict):
    name: str
    wall_seconds: float
    caller_cpu_seconds: float
    caller_peak_traced_bytes: int
    event_count: NotRequired[int]
    records_per_second: NotRequired[float]
    aggregate_count: NotRequired[int]
    serialized_bytes: NotRequired[int]
    partition_count: NotRequired[int]
    checksum: NotRequired[int]


async def measure[T](
    name: str,
    operation: Callable[[], Awaitable[T] | T],
) -> tuple[Measurement, T]:
    tracemalloc.start()
    cpu_start = time.process_time()
    wall_start = time.perf_counter()
    try:
        value = operation()
        if inspect.isawaitable(value):
            value = await value
        elapsed = time.perf_counter() - wall_start
        cpu_seconds = time.process_time() - cpu_start
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return (
        Measurement(
            name=name,
            wall_seconds=elapsed,
            caller_cpu_seconds=cpu_seconds,
            caller_peak_traced_bytes=peak_bytes,
        ),
        value,
    )


def cpu_heavy_parse(text: str) -> int:
    """Return a stable checksum after repeated pure-Python text processing."""
    checksum = 0
    for _ in range(8):
        for character in text:
            checksum = ((checksum << 5) - checksum + ord(character)) & 0xFFFFFFFF
    return checksum


class ChecksumParser(Parser):
    """A CPU-bound parser: one event carrying the checksum of the whole input."""

    @property
    @override
    def name(self) -> str:
        return "checksum"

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
        if not isinstance(source, str):
            raise TypeError("checksum input must be text")
        checksum = cpu_heavy_parse(source)
        return ParseResult(
            events=(ParsedEvent("checksum", {"checksum": checksum}),),
            parser_name=self.name,
            parser_version=self.version,
        )


async def execute_backend(text: str, backend: ExecutionBackend) -> ParseResult:
    async with backend:
        engine = ParseEngine(backend=backend)
        return await engine.parse(ParseRequest(parser=ApplicationLogParser(), source=text))


def partition_input(partition: Partition) -> ParseInput:
    return ParseInput(
        partition.content,
        ParseContext(
            source_id=partition.source_id,
            partition_id=partition.partition_id,
            source_offset=partition.start_offset,
        ),
    )


async def execute_partitioned_process(
    lines: list[str],
    parser: ApplicationLogParser,
) -> tuple[int, int]:
    event_count = 0
    partition_count = 0
    partitions = LinePartitioner(max_lines=1000).partition(
        lines,
        capabilities=parser.capabilities,
    )
    inputs = (partition_input(partition) async for partition in partitions)
    async with ProcessExecutionBackend(max_workers=2) as backend:
        request = BatchParseRequest(parser=parser, inputs=inputs, max_concurrency=4)
        async for result in ParseEngine(backend=backend).parse_stream(request):
            event_count += len(result.events)
            partition_count += 1
    return event_count, partition_count


async def execute_cpu_heavy_process(text: str) -> int:
    async with ProcessExecutionBackend(max_workers=1) as backend:
        engine = ParseEngine(backend=backend)
        result = await engine.parse(ParseRequest(parser=ChecksumParser(), source=text))
    checksum = result.events[0].attributes["checksum"]
    if not isinstance(checksum, int):
        raise TypeError("checksum parser returned a non-integer checksum")
    return checksum


async def consume_stream(parser: ApplicationLogParser, lines: list[str]) -> int:
    total = 0
    request = BatchParseRequest(parser=parser, inputs=(ParseInput(line) for line in lines))
    async for item in ParseEngine().parse_stream(request):
        total += len(item.events)
    return total


async def consume_concurrent_stream(lines: list[str]) -> int:
    async def source() -> AsyncIterator[ParseInput]:
        for line in lines:
            yield ParseInput(line)

    event_count = 0
    request = BatchParseRequest(parser=ApplicationLogParser(), inputs=source(), max_concurrency=32)
    async for result in ParseEngine().parse_stream(request):
        event_count += len(result.events)
    return event_count


async def count_partitions(lines: list[str], parser: ApplicationLogParser) -> int:
    partitioner = LinePartitioner(max_lines=1000)
    return sum([1 async for _ in partitioner.partition(lines, capabilities=parser.capabilities)])


def resolve_record_count(args: argparse.Namespace, argument_parser) -> tuple[str, int]:
    if args.records is not None:
        if args.records < 1:
            argument_parser.error("--records must be positive")
        return "custom", args.records
    return args.scale, SCALE_RECORDS[args.scale]


async def run(record_count: int) -> list[Measurement]:
    lines = [
        (f"request {index} timeout" if index % 2 else f"request {index} connection refused")
        for index in range(record_count)
    ]
    text = "\n".join(lines)
    parser = ApplicationLogParser()
    measurements = []

    measurement, result = await measure("regex_heavy_single_input", lambda: parser.parse(text))
    measurement["event_count"] = len(result.events)
    measurement["records_per_second"] = record_count / measurement["wall_seconds"]
    measurements.append(measurement)

    measurement, stream_event_count = await measure(
        "sequential_stream", lambda: consume_stream(parser, lines)
    )
    measurement["event_count"] = stream_event_count
    measurement["records_per_second"] = record_count / measurement["wall_seconds"]
    measurements.append(measurement)

    measurement, concurrent_event_count = await measure(
        "concurrent_stream", lambda: consume_concurrent_stream(lines)
    )
    measurement["event_count"] = concurrent_event_count
    measurement["records_per_second"] = record_count / measurement["wall_seconds"]
    measurements.append(measurement)

    measurement, aggregates = await measure(
        "aggregation", lambda: EventAggregator().aggregate(result.events)
    )
    measurement["aggregate_count"] = len(aggregates)
    measurements.append(measurement)

    measurement, partition_count = await measure(
        "partitioning", lambda: count_partitions(lines, parser)
    )
    measurement["partition_count"] = partition_count
    measurements.append(measurement)

    measurement, partitioned_counts = await measure(
        "partitioned_process_backend", lambda: execute_partitioned_process(lines, parser)
    )
    measurement["event_count"], measurement["partition_count"] = partitioned_counts
    measurements.append(measurement)

    measurement, payload = await measure(
        "json_serialization",
        lambda: json.dumps(result.to_dict(), separators=(",", ":")),
    )
    measurement["serialized_bytes"] = len(payload.encode("utf-8"))
    measurements.append(measurement)

    backends: tuple[tuple[str, Callable[[], ExecutionBackend]], ...] = (
        ("async", AsyncExecutionBackend),
        ("thread", lambda: ThreadExecutionBackend(max_workers=1)),
        ("process", lambda: ProcessExecutionBackend(max_workers=1)),
    )
    for backend_name, make_backend in backends:
        measurement, backend_result = await measure(
            f"{backend_name}_backend",
            lambda make_backend=make_backend: execute_backend(text, make_backend()),
        )
        measurement["event_count"] = len(backend_result.events)
        measurements.append(measurement)

    measurement, checksum = await measure("cpu_heavy_parse", lambda: cpu_heavy_parse(text))
    measurement["checksum"] = checksum
    measurements.append(measurement)

    measurement, process_checksum = await measure(
        "cpu_heavy_process_backend", lambda: execute_cpu_heavy_process(text)
    )
    measurement["checksum"] = process_checksum
    measurements.append(measurement)
    return measurements


def main() -> None:
    argument_parser = argparse.ArgumentParser()
    argument_parser.add_argument(
        "--records",
        type=int,
        help="override --scale with an explicit record count",
    )
    argument_parser.add_argument(
        "--scale",
        choices=tuple(SCALE_RECORDS),
        default="medium",
        help="representative dataset size (small, medium, or large)",
    )
    args = argument_parser.parse_args()
    scale, record_count = resolve_record_count(args, argument_parser)
    measurements = asyncio.run(run(record_count))
    print(
        json.dumps(
            {
                "scale": scale,
                "records": record_count,
                "measurements": measurements,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
