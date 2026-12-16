"""Run parse requests and aggregate, materialize or serialize their evidence."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Iterable
from contextlib import aclosing
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from parsefabric._validation import validated_timeout
from parsefabric.aggregation import Aggregate
from parsefabric.codecs import AggregateCodec, EvidenceCodec
from parsefabric.errors import CapabilityError, ParseIssue, ProvenanceError
from parsefabric.execution import AsyncExecutionBackend, ExecutionBackend
from parsefabric.models import ParseContext, ParsedEvent, ParseResult
from parsefabric.observability import (
    LifecycleEvent,
    LifecycleValue,
    NullObservabilitySink,
    ObservabilitySink,
    publish,
)
from parsefabric.provenance import ProvenanceRecord, ProvenanceRecorder
from parsefabric.requests import (
    AggregateRequest,
    BatchParseRequest,
    DeserializeRequest,
    MaterializeRequest,
    MergeRequest,
    ParseInput,
    ParseRequest,
    SerializeRequest,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from parsefabric.parser import Parser

__all__ = [
    "ParseEngine",
]

_PROVENANCE_LOGGER = logging.getLogger("parsefabric.provenance")


async def _iterate[T](
    items: Iterable[T] | AsyncIterable[T],
) -> AsyncGenerator[T, None]:
    """Yield the items of a synchronous or asynchronous iterable.

    Closing this generator also closes ``items`` when it is an asynchronous
    generator, so its cleanup runs when a consumer stops early.
    """
    if isinstance(items, AsyncGenerator):
        async with aclosing(items):
            async for item in items:
                yield item
    elif isinstance(items, AsyncIterable):
        async for item in items:
            yield item
    else:
        for item in items:
            yield item


def _check_type(value: object, kind: type, name: str) -> None:
    if not isinstance(value, kind):
        raise TypeError(f"{name} must be a {kind.__name__}")


class ParseEngine:
    """Run parse requests and enrich their evidence.

    Every operation takes one request object. The engine's configuration
    says how requests run: the `ExecutionBackend` that runs each parse, the
    per-parse timeout, where lifecycle events and provenance records go and
    how aggregates are stored. The application owns the backend, the sink and
    the recorder, and closes them.
    Passing the wrong request type raises ``TypeError`` before work starts.

    Args:
        backend: Where parses run. Defaults to `AsyncExecutionBackend`,
            which awaits parsers on the current event loop.
        sink: Destination for lifecycle events. Defaults to a sink that
            discards them.
        codec: Format used by `serialize` and `deserialize`. Defaults to
            `EvidenceCodec`.
        provenance: Destination for one `ProvenanceRecord` per parse.
            Defaults to none: provenance is not recorded.
        strict_provenance: Raise `ProvenanceError` when the recorder fails
            instead of logging the failure and returning the result.
        timeout: Seconds one parse may take, including time queued in the
            backend; ``None`` waits indefinitely.

    Raises:
        TypeError: If an argument has the wrong type.
        ValueError: If ``timeout`` is not a positive finite number or ``None``.
    """

    def __init__(
        self,
        *,
        backend: ExecutionBackend | None = None,
        sink: ObservabilitySink | None = None,
        codec: AggregateCodec | None = None,
        provenance: ProvenanceRecorder | None = None,
        strict_provenance: bool = False,
        timeout: float | None = None,
    ) -> None:
        for value, kind, name in (
            (backend, ExecutionBackend, "backend"),
            (sink, ObservabilitySink, "sink"),
            (codec, AggregateCodec, "codec"),
            (provenance, ProvenanceRecorder, "provenance"),
        ):
            if value is not None:
                _check_type(value, kind, name)
        _check_type(strict_provenance, bool, "strict_provenance")
        self._backend = backend if backend is not None else AsyncExecutionBackend()
        self._sink = sink if sink is not None else NullObservabilitySink()
        self._observed = type(self._sink) is not NullObservabilitySink
        self._codec = codec if codec is not None else EvidenceCodec()
        self._provenance = provenance
        self._strict_provenance = strict_provenance
        self._timeout = validated_timeout("timeout", timeout)

    @property
    def backend(self) -> ExecutionBackend:
        """The backend every parse runs on."""
        return self._backend

    @property
    def sink(self) -> ObservabilitySink:
        """The sink receiving lifecycle events."""
        return self._sink

    @property
    def codec(self) -> AggregateCodec:
        """The codec used by `serialize` and `deserialize`."""
        return self._codec

    @property
    def provenance(self) -> ProvenanceRecorder | None:
        """The recorder receiving provenance records, if any."""
        return self._provenance

    async def _emit(
        self,
        name: str,
        parser: Parser[Aggregate],
        partition_id: str | None = None,
        **attributes: LifecycleValue,
    ) -> None:
        if self._observed:
            await publish(
                self._sink,
                event=LifecycleEvent(
                    name,
                    parser_name=parser.name,
                    partition_id=partition_id,
                    attributes=attributes,
                ),
            )

    async def parse(self, request: ParseRequest) -> ParseResult:
        """Run one parse on the backend and fill in missing evidence.

        Events whose evidence already names the source, parser, version,
        partition and correlation are returned unchanged; missing fields are
        filled from the request's context and the parser identity.

        Args:
            request: The parser, source and context.

        Returns:
            The enriched parse result.

        Raises:
            TypeError: If ``request`` is not a `ParseRequest` or the parser
                does not return a `ParseResult`.
            TimeoutError: If the parse outlasts the engine's ``timeout``.
            ProvenanceError: If the recorder fails and provenance is strict.
            Exception: Whatever the parser or backend raises. Cancellation
                always propagates.
        """
        _check_type(request, ParseRequest, "request")
        return await self._parse(request, continue_on_error=False, input_index=None)

    async def _parse(
        self,
        request: ParseRequest,
        *,
        continue_on_error: bool,
        input_index: int | None,
        record: bool = True,
    ) -> ParseResult:
        parser, context = request.parser, request.context
        partition_id = context.partition_id if context else None
        await self._emit("ParserSelected", parser)
        await self._emit("ParseStarted", parser, partition_id)
        started_at = datetime.now(UTC)
        try:
            async with asyncio.timeout(self._timeout):
                result = await self._backend.execute(request)
            if not isinstance(result, ParseResult):
                raise TypeError(
                    f"parser {parser.name!r} returned {type(result).__name__}, "
                    "expected a ParseResult"
                )
        except asyncio.CancelledError:
            await self._emit("ParseCancelled", parser, partition_id)
            raise
        except Exception as error:
            await self._emit("ParseFailed", parser, partition_id, error_type=type(error).__name__)
            if record:
                await self._record(
                    ProvenanceRecord(
                        parser_name=parser.name,
                        parser_version=parser.version,
                        context=context,
                        started_at=started_at,
                        completed_at=datetime.now(UTC),
                        error=error,
                    ),
                    raising=continue_on_error,
                )
            if not continue_on_error:
                raise
            return ParseResult(
                errors=(
                    ParseIssue.from_exception(
                        error,
                        source_id=context.source_id if context else None,
                        input_index=input_index,
                    ),
                ),
                parser_name=parser.name,
                parser_version=parser.version,
                correlation_id=context.correlation_id if context else None,
            )

        enriched = self._enrich(parser, result, context)
        if self._observed:
            for statistic in enriched.pattern_statistics:
                if statistic.matches:
                    await self._emit(
                        "PatternMatched",
                        parser,
                        pattern_name=statistic.pattern_name,
                        match_count=statistic.matches,
                    )
            if partition_id is not None:
                await self._emit(
                    "PartitionCompleted", parser, partition_id, event_count=len(enriched.events)
                )
            await self._emit(
                "ParseCompleted", parser, partition_id, event_count=len(enriched.events)
            )
        if record:
            await self._record(
                ProvenanceRecord(
                    parser_name=parser.name,
                    parser_version=parser.version,
                    context=context,
                    started_at=started_at,
                    completed_at=datetime.now(UTC),
                    result=enriched,
                ),
                raising=True,
            )
        return enriched

    async def _record(self, record: ProvenanceRecord, *, raising: bool) -> None:
        """Hand ``record`` to the recorder under the engine's provenance policy.

        A failure is logged unless provenance is strict and ``raising`` is
        true; ``raising`` is false while a parse error is already propagating.
        """
        recorder = self._provenance
        if recorder is None:
            return
        try:
            await recorder.record(record)
        except Exception as error:
            if self._strict_provenance and raising:
                raise ProvenanceError(
                    f"provenance recorder {type(recorder).__name__} failed for parser "
                    f"{record.parser_name!r}"
                ) from error
            _PROVENANCE_LOGGER.exception(
                "provenance recorder %s failed for parser %s",
                type(recorder).__name__,
                record.parser_name,
            )

    @staticmethod
    def _enrich(
        parser: Parser[Aggregate],
        result: ParseResult,
        context: ParseContext | None,
    ) -> ParseResult:
        def enrich_event(event: ParsedEvent) -> ParsedEvent:
            evidence = event.evidence
            source_id = evidence.source_id or (context.source_id if context else None)
            parser_name = evidence.parser_name or parser.name
            parser_version = evidence.parser_version or parser.version
            partition_id = evidence.partition_id or (context.partition_id if context else None)
            correlation_id = evidence.correlation_id or (
                context.correlation_id if context else None
            )
            if (
                source_id == evidence.source_id
                and parser_name == evidence.parser_name
                and parser_version == evidence.parser_version
                and partition_id == evidence.partition_id
                and correlation_id == evidence.correlation_id
            ):
                return event
            return event.with_evidence(
                replace(
                    evidence,
                    source_id=source_id,
                    parser_name=parser_name,
                    parser_version=parser_version,
                    partition_id=partition_id,
                    correlation_id=correlation_id,
                )
            )

        events = tuple(enrich_event(event) for event in result.events)
        parser_name = result.parser_name or parser.name
        parser_version = result.parser_version or parser.version
        correlation_id = result.correlation_id or (context.correlation_id if context else None)
        # Built-in parsers already fill every field; skip rebuilding their results.
        if (
            parser_name == result.parser_name
            and parser_version == result.parser_version
            and correlation_id == result.correlation_id
            and all(new is old for new, old in zip(events, result.events, strict=True))
        ):
            return result
        return ParseResult(
            events=events,
            warnings=result.warnings,
            errors=result.errors,
            pattern_statistics=result.pattern_statistics,
            parser_name=parser_name,
            parser_version=parser_version,
            correlation_id=correlation_id,
            llm_result=result.llm_result,
        )

    def parse_stream(self, request: BatchParseRequest) -> AsyncIterator[ParseResult]:
        """Parse a stream of inputs, yielding each result as soon as it is ready.

        At most ``request.max_concurrency`` parses are in flight and inputs
        are read only when there is room, so a slow consumer slows the
        producer. With one parse in flight results arrive in input order;
        with more, in completion order. Closing or cancelling the iterator
        cancels outstanding parses and consumes their outcomes.

        Args:
            request: The parser, the inputs and the batch policy.

        Yields:
            One enriched result per input. Issues recorded with
            ``continue_on_error`` carry the input's zero-based ``input_index``,
            which identifies the input when results arrive out of order.

        Raises:
            TypeError: If ``request`` is not a `BatchParseRequest` or an
                input is not a `ParseInput`.
            Exception: The first failure when ``continue_on_error`` is false.
        """
        indexed = self._indexed(request)

        async def stream() -> AsyncIterator[ParseResult]:
            async with indexed as results:
                async for _, result in results:
                    yield result

        return stream()

    async def parse_batch(self, request: BatchParseRequest) -> tuple[ParseResult, ...]:
        """Parse a finite batch and return every result in input order.

        Concurrency, back pressure and error handling are those of
        `parse_stream`.

        Args:
            request: The parser, the inputs and the batch policy.

        Returns:
            The enriched results in input order.

        Raises:
            TypeError: If ``request`` is not a `BatchParseRequest`.
        """
        async with self._indexed(request) as results:
            collected = [item async for item in results]
        collected.sort(key=lambda item: item[0])
        return tuple(result for _, result in collected)

    def _indexed(self, request: BatchParseRequest) -> _IndexedResults:
        _check_type(request, BatchParseRequest, "request")
        return _IndexedResults(self, request)

    async def aggregate[AggregateT: Aggregate](
        self, request: AggregateRequest[AggregateT]
    ) -> tuple[AggregateT, ...]:
        """Aggregate events with the parser's `Parser.aggregator`.

        Args:
            request: The parser and the events of one source document.

        Returns:
            The aggregates; lossless `EvidenceAggregate` items by default.

        Raises:
            TypeError: If ``request`` is not an `AggregateRequest`.
            CapabilityError: If the parser is not aggregatable.
        """
        _check_type(request, AggregateRequest, "request")
        parser = request.parser
        return await self._observe_aggregation(parser, lambda: parser.aggregate(request.events))

    async def merge_aggregates[AggregateT: Aggregate](
        self, request: MergeRequest[AggregateT]
    ) -> tuple[AggregateT, ...]:
        """Combine aggregates of distinct source documents.

        Args:
            request: The parser and the aggregates to combine.

        Returns:
            The combined aggregates.

        Raises:
            TypeError: If ``request`` is not a `MergeRequest`.
            CapabilityError: If the parser is not aggregatable or the
                aggregates split one source document.
        """
        _check_type(request, MergeRequest, "request")
        parser = request.parser
        return await self._observe_aggregation(
            parser, lambda: parser.merge_aggregates(request.aggregates)
        )

    async def _observe_aggregation[AggregateT: Aggregate](
        self,
        parser: Parser[Aggregate],
        operation: Callable[[], Awaitable[tuple[AggregateT, ...]]],
    ) -> tuple[AggregateT, ...]:
        if not parser.capabilities.aggregatable:
            raise CapabilityError("parser capabilities do not allow aggregation")
        await self._emit("AggregationStarted", parser)
        try:
            result = await operation()
        except asyncio.CancelledError:
            await self._emit("AggregationCancelled", parser)
            raise
        except Exception as error:
            await self._emit("AggregationFailed", parser, error_type=type(error).__name__)
            raise
        await self._emit("AggregationCompleted", parser, aggregate_count=len(result))
        return result

    async def materialize(self, request: MaterializeRequest) -> tuple[ParsedEvent, ...]:
        """Rebuild every original event from lossless aggregates and verify it.

        When the parser's aggregator requires the source, the source is
        parsed again on the backend; that verification parse is not recorded
        as provenance. Otherwise the events retained in the aggregates are
        used. The aggregates are rebuilt from those candidate events and must
        match exactly, including their SHA-256 checksums.

        Args:
            request: The parser, the original source, its aggregates and the
                original context.

        Returns:
            The verified original events in source order.

        Raises:
            TypeError: If ``request`` is not a `MaterializeRequest`.
            CapabilityError: If the parser's aggregator is lossy.
            IntegrityError: If the events do not reproduce the aggregates.
        """
        _check_type(request, MaterializeRequest, "request")
        parser = request.parser
        selected = tuple(request.aggregates)
        aggregator = parser.aggregator
        if not aggregator.lossless:
            raise CapabilityError(
                f"{type(aggregator).__name__} is a lossy aggregator and cannot materialize"
            )
        await self._emit("MaterializeStarted", parser)
        try:
            events = None
            if aggregator.requires_source:
                context = request.context
                if context is None:
                    source_id = getattr(selected[0], "source_id", None) if selected else None
                    context = ParseContext(
                        source_id=source_id if isinstance(source_id, str) else None
                    )
                parsed = await self._parse(
                    ParseRequest(parser=parser, source=request.source, context=context),
                    continue_on_error=False,
                    input_index=None,
                    record=False,
                )
                events = parsed.events
            result = await aggregator.materialize(selected, events=events)
        except asyncio.CancelledError:
            await self._emit("MaterializeCancelled", parser)
            raise
        except Exception as error:
            await self._emit("MaterializeFailed", parser, error_type=type(error).__name__)
            raise
        await self._emit("MaterializeCompleted", parser, event_count=len(result))
        return result

    async def serialize(self, request: SerializeRequest) -> str:
        """Encode aggregates with the engine's `codec`.

        Args:
            request: Aggregates to store or transport and optional indentation.

        Returns:
            The encoded document.

        Raises:
            TypeError: If ``request`` is not a `SerializeRequest` or the
                codec does not support one of the aggregate types.
        """
        _check_type(request, SerializeRequest, "request")
        return await self._codec.encode(request.aggregates, indent=request.indent)

    async def deserialize(self, request: DeserializeRequest) -> tuple[Aggregate, ...]:
        """Decode and validate a document produced by `serialize`.

        Args:
            request: The encoded document as text or bytes.

        Returns:
            The validated aggregates.

        Raises:
            TypeError: If ``request`` is not a `DeserializeRequest`.
            SerializationError: If the document is not valid for the codec.
        """
        _check_type(request, DeserializeRequest, "request")
        return await self._codec.decode(request.data)


class _IndexedResults:
    """Bounded, cancellable stream of ``(input_index, result)`` pairs of one batch.

    Used as an asynchronous context manager so that outstanding parses are
    cancelled and awaited however the consumer stops.
    """

    def __init__(self, engine: ParseEngine, request: BatchParseRequest) -> None:
        self._engine = engine
        self._request = request
        self._inputs = _iterate(request.inputs)
        self._pending: set[asyncio.Task[tuple[int, ParseResult]]] = set()
        self._results = self._produce()

    async def __aenter__(self) -> AsyncIterator[tuple[int, ParseResult]]:
        return self._results

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self._results.aclose()
        for task in self._pending:
            task.cancel()
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)
        await self._inputs.aclose()
        if exc_type is asyncio.CancelledError:
            await self._engine._emit("ParseCancelled", self._request.parser)

    async def _next_request(self) -> ParseRequest | None:
        try:
            item = await anext(self._inputs)
        except StopAsyncIteration:
            return None
        if not isinstance(item, ParseInput):
            raise TypeError("batch inputs must be ParseInput items")
        return ParseRequest(parser=self._request.parser, source=item.source, context=item.context)

    async def _one(self, index: int, request: ParseRequest) -> tuple[int, ParseResult]:
        result = await self._engine._parse(
            request,
            continue_on_error=self._request.continue_on_error,
            input_index=index,
        )
        return index, result

    async def _produce(self) -> AsyncGenerator[tuple[int, ParseResult], None]:
        limit = self._request.max_concurrency
        index = 0
        exhausted = False
        while True:
            while not exhausted and len(self._pending) < limit:
                request = await self._next_request()
                if request is None:
                    exhausted = True
                elif limit == 1:
                    yield await self._one(index, request)
                    index += 1
                else:
                    self._pending.add(asyncio.create_task(self._one(index, request)))
                    index += 1
            if not self._pending:
                return
            completed, _ = await asyncio.wait(self._pending, return_when=asyncio.FIRST_COMPLETED)
            for task in completed:
                self._pending.remove(task)
                yield task.result()
