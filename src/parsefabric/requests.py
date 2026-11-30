"""Request objects: the single argument of every `ParseEngine` operation.

Each request carries the input of one invocation and nothing else. Where
work runs (`ExecutionBackend`), how long it may take, where lifecycle events
and provenance go are engine configuration, set once on `ParseEngine`.
Requests are immutable; a `BatchParseRequest` built from an iterator can be
consumed only once.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from parsefabric.models import ParseContext
from parsefabric.parser import Parser

if TYPE_CHECKING:
    from parsefabric.aggregation import Aggregate
    from parsefabric.models import ParsedEvent

__all__ = [
    "AggregateRequest",
    "BatchParseRequest",
    "MaterializeRequest",
    "MergeRequest",
    "ParseInput",
    "ParseRequest",
]


def _check_parser(parser: object) -> None:
    if not isinstance(parser, Parser):
        raise TypeError("parser must be a Parser")


def _check_context(context: object) -> None:
    if context is not None and not isinstance(context, ParseContext):
        raise TypeError("context must be a ParseContext or None")


def _check_stream(value: object, name: str) -> None:
    if isinstance(value, str | bytes | bytearray) or not isinstance(
        value, Iterable | AsyncIterable
    ):
        raise TypeError(f"{name} must be a synchronous or asynchronous iterable")


@dataclass(frozen=True, slots=True)
class ParseInput:
    """One input of a batch: the source and where it comes from.

    Attributes:
        source: Input value accepted by the parser, typically text or bytes.
        context: Source, correlation, partition and offset of the input.

    Raises:
        TypeError: If ``context`` is not a `ParseContext` or ``None``.
    """

    source: object
    context: ParseContext | None = None

    def __post_init__(self) -> None:
        _check_context(self.context)


@dataclass(frozen=True, slots=True)
class ParseRequest:
    """Parse one input with one parser.

    This is also the unit of work an `ExecutionBackend` runs. A process-based
    backend pickles it, so the parser, source and context must then be
    picklable.

    Attributes:
        parser: Parser to run.
        source: Input value accepted by ``parser``.
        context: Source, correlation, partition and offset of the input.

    Raises:
        TypeError: If ``parser`` is not a `Parser` or ``context`` is not a
            `ParseContext` or ``None``.
    """

    parser: Parser[Aggregate]
    source: object
    context: ParseContext | None = None

    def __post_init__(self) -> None:
        _check_parser(self.parser)
        _check_context(self.context)


@dataclass(frozen=True, slots=True)
class BatchParseRequest:
    """Parse many inputs with one parser and a bound on outstanding work.

    Attributes:
        parser: Parser to run for every input; it must be parallel-safe when
            ``max_concurrency`` is greater than one.
        inputs: `ParseInput` items from a synchronous or asynchronous
            iterable, consumed lazily.
        max_concurrency: Maximum number of parses in flight.
        continue_on_error: Turn a failed parse into a result carrying a
            `ParseIssue` instead of stopping the batch.

    Raises:
        TypeError: If a field has the wrong type.
        ValueError: If ``max_concurrency`` is not a positive integer.
        CapabilityError: If concurrency is requested for a parser that is
            not parallel-safe.
    """

    parser: Parser[Aggregate]
    inputs: Iterable[ParseInput] | AsyncIterable[ParseInput]
    max_concurrency: int = 1
    continue_on_error: bool = False

    def __post_init__(self) -> None:
        _check_parser(self.parser)
        _check_stream(self.inputs, "inputs")
        if type(self.max_concurrency) is not int or self.max_concurrency < 1:
            raise ValueError("max_concurrency must be a positive integer")
        if not isinstance(self.continue_on_error, bool):
            raise TypeError("continue_on_error must be a bool")
        if self.max_concurrency > 1:
            self.parser.capabilities.require_parallel_safe()


@dataclass(frozen=True, slots=True)
class AggregateRequest[AggregateT: Aggregate]:
    """Aggregate the events of one source document.

    Attributes:
        parser: Parser that produced the events; its aggregator is used.
        events: Events of one source document, in source order.

    Raises:
        TypeError: If a field has the wrong type.
    """

    parser: Parser[AggregateT]
    events: Iterable[ParsedEvent] | AsyncIterable[ParsedEvent]

    def __post_init__(self) -> None:
        _check_parser(self.parser)
        _check_stream(self.events, "events")


@dataclass(frozen=True, slots=True)
class MergeRequest[AggregateT: Aggregate]:
    """Combine aggregates of distinct source documents.

    Attributes:
        parser: Parser that produced the aggregates.
        aggregates: Aggregates to combine.

    Raises:
        TypeError: If a field has the wrong type.
    """

    parser: Parser[AggregateT]
    aggregates: Iterable[Aggregate] | AsyncIterable[Aggregate]

    def __post_init__(self) -> None:
        _check_parser(self.parser)
        _check_stream(self.aggregates, "aggregates")


@dataclass(frozen=True, slots=True)
class MaterializeRequest:
    """Rebuild and verify the original events of one source document.

    Attributes:
        parser: Parser that produced the aggregates.
        source: The original input; parsed again when the aggregator
            references events by position.
        aggregates: Every aggregate of the source document.
        context: Context of the original parse. Defaults to one carrying only
            the aggregates' ``source_id``; pass the original context when it
            also set partition or correlation identifiers.

    Raises:
        TypeError: If a field has the wrong type.
    """

    parser: Parser[Aggregate]
    source: object
    aggregates: Iterable[Aggregate]
    context: ParseContext | None = None

    def __post_init__(self) -> None:
        _check_parser(self.parser)
        _check_context(self.context)
        if isinstance(self.aggregates, str | bytes | bytearray) or not isinstance(
            self.aggregates, Iterable
        ):
            raise TypeError("aggregates must be an iterable")
