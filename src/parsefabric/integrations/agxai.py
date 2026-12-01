"""agxai provenance adapter.

Requires ``pip install "parsefabric[agxai]"``.

`AgxaiProvenanceRecorder` translates every `ProvenanceRecord` into agxai
evidence and provenance links on an application-owned ``agxai.XAIRuntime``.
ParseFabric never chooses agxai's downstream components: the provenance
store, the observability provider (Langfuse, OpenTelemetry, a custom provider
or none), the capture policy, the plugins and the failure mode are all
configured on the runtime, for example with ``runtime.register(
ProvenanceStore, MyStore())``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, override

from parsefabric.provenance import ProvenanceRecord, ProvenanceRecorder

try:
    from agxai import (
        Evidence,
        EvidenceInput,
        ProvenanceInput,
        Run,
        SourceReferenceInput,
        XAIRuntime,
    )
except ImportError as error:  # pragma: no cover - requires an environment without the extra
    raise ImportError(
        'parsefabric.integrations.agxai requires: pip install "parsefabric[agxai]"'
    ) from error

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from typing import NoReturn

    from parsefabric.models import JSONValue, ParsedEvent

__all__ = [
    "DERIVED_FROM",
    "EVENT_EVIDENCE_TYPE",
    "PARSE_EVIDENCE_TYPE",
    "SOURCE_TYPE",
    "AgxaiProvenanceRecorder",
]

PARSE_EVIDENCE_TYPE = "parsefabric.parse"
"""agxai evidence type of the evidence recorded for one parse."""

EVENT_EVIDENCE_TYPE = "parsefabric.event"
"""agxai evidence type of the evidence recorded for one parsed event."""

SOURCE_TYPE = "parsefabric.source"
"""agxai source type of the source documents parses read."""

DERIVED_FROM = "DERIVED_FROM"
"""Relation of the provenance links: the target was derived from the source."""


def _without_none(values: dict[str, JSONValue]) -> dict[str, JSONValue]:
    return {key: value for key, value in values.items() if value is not None}


def _raise_primary(
    error: BaseException, other: BaseException, *additional: BaseException
) -> NoReturn:
    causes = [other, *additional]
    original = error.__cause__
    if original is None and not error.__suppress_context__:
        original = error.__context__
    if original is not None and all(original is not cause for cause in causes):
        causes.insert(0, original)
    if len(causes) == 1:
        raise error from causes[0]
    raise error from BaseExceptionGroup("Additional provenance failures", causes)


async def _wait_until_done[T](
    operation: Callable[[], Awaitable[T]],
) -> tuple[T, asyncio.CancelledError | None]:
    # Capture BaseException inside the task so control-flow exceptions can be
    # re-raised in the caller after shielded startup or cleanup has settled.
    async def capture() -> T | BaseException:
        try:
            return await operation()
        except BaseException as error:
            return error

    task = asyncio.create_task(capture())
    cancellation: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError as error:
            if cancellation is None:
                cancellation = error
    try:
        outcome = task.result()
    except asyncio.CancelledError as error:
        outcome = error
    if isinstance(outcome, BaseException):
        if cancellation is not None:
            _raise_primary(cancellation, outcome)
        raise outcome
    return outcome, cancellation


def _cancelled(error: BaseException) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return all(_cancelled(item) for item in error.exceptions)
    return isinstance(error, (asyncio.CancelledError, GeneratorExit, KeyboardInterrupt))


class AgxaiProvenanceRecorder(ProvenanceRecorder):
    """Record ParseFabric provenance as agxai evidence and lineage.

    For every parse the recorder writes, into one agxai run:

    * one evidence item of type `PARSE_EVIDENCE_TYPE` describing the parser,
      the outcome and the counts, linked `DERIVED_FROM` the source document
      when the context names one;
    * when ``record_events`` is true, one evidence item of type
      `EVENT_EVIDENCE_TYPE` per parsed event, carrying the event's
      `Evidence` location and linked `DERIVED_FROM` the parse evidence.

    When the parse runs inside an agxai run that is current in the calling
    context, such as an instrumented LangGraph node, records join that run;
    otherwise recording starts its own run, finished according to the parse
    and recording outcomes. Cancellation during recording finishes that run
    as cancelled. Raw sources are never sent, and event attributes only with
    ``include_attributes``.

    agxai delivers evidence to its plugins and provenance links and runs to
    its provenance store; agxai's failure mode decides whether a failing
    store or plugin raises. The recorder does not close the runtime: the
    application that built it does.

    Args:
        runtime: The configured agxai runtime.
        record_events: Record one evidence item per parsed event.
        include_attributes: Include event attributes in event evidence; they
            may contain parsed content.

    Raises:
        TypeError: If an argument has the wrong type.
    """

    def __init__(
        self,
        runtime: XAIRuntime,
        *,
        record_events: bool = True,
        include_attributes: bool = False,
    ) -> None:
        if not isinstance(runtime, XAIRuntime):
            raise TypeError("runtime must be an agxai XAIRuntime")
        if not isinstance(record_events, bool) or not isinstance(include_attributes, bool):
            raise TypeError("record_events and include_attributes must be bools")
        self._runtime = runtime
        self._record_events = record_events
        self._include_attributes = include_attributes

    @property
    def runtime(self) -> XAIRuntime:
        """The agxai runtime records are written to."""
        return self._runtime

    @override
    async def record(self, record: ProvenanceRecord) -> None:
        run = self._runtime.current_run
        if run is not None:
            await self._record_into(run, record)
            return
        context = record.context
        run, start_cancelled = await _wait_until_done(
            lambda: self._runtime.start_run(
                {
                    "metadata": _without_none(
                        {
                            "parsefabric_parser": record.parser_name,
                            "parsefabric_parser_version": record.parser_version,
                            "parsefabric_source_id": context.source_id if context else None,
                            "parsefabric_correlation_id": (
                                context.correlation_id if context else None
                            ),
                        }
                    )
                }
            )
        )
        operation_error: BaseException | None = None
        try:
            if start_cancelled is not None:
                raise start_cancelled
            await self._record_into(run, record)
        except BaseException as error:
            operation_error = error

        outcome_error: BaseException | None = record.error
        combined_error: BaseExceptionGroup | None = None
        if operation_error is not None:
            if outcome_error is None:
                outcome_error = operation_error
            elif outcome_error is not operation_error:
                combined_error = BaseExceptionGroup(
                    "Parse and provenance recording failed", [outcome_error, operation_error]
                )
                outcome_error = combined_error
        try:
            _, finish_cancelled = await _wait_until_done(
                lambda: self._runtime.finish_run(
                    run,
                    error=outcome_error,
                    cancelled=operation_error is not None and _cancelled(operation_error),
                )
            )
        except BaseException as finish_error:
            if operation_error is not None and not isinstance(operation_error, Exception):
                others: list[BaseException] = []
                if record.error is not None and record.error is not operation_error:
                    others.append(record.error)
                _raise_primary(operation_error, finish_error, *others)
            if not isinstance(finish_error, Exception):
                if outcome_error is not None:
                    _raise_primary(finish_error, outcome_error)
                raise
            if outcome_error is not None:
                raise BaseExceptionGroup(
                    "Provenance recording and finalization failed", [outcome_error, finish_error]
                ) from None
            raise

        if finish_cancelled is not None:
            if operation_error is not None and not isinstance(operation_error, Exception):
                others = []
                if record.error is not None and record.error is not operation_error:
                    others.append(record.error)
                _raise_primary(operation_error, finish_cancelled, *others)
            if outcome_error is not None:
                _raise_primary(finish_cancelled, outcome_error)
            raise finish_cancelled
        if operation_error is not None:
            if record.error is not None and not isinstance(operation_error, Exception):
                _raise_primary(operation_error, record.error)
            if combined_error is not None:
                raise combined_error
            raise operation_error

    @override
    async def flush(self) -> None:
        """Flush the runtime's observability provider and plugins."""
        await self._runtime.flush()

    async def _record_into(self, run: Run, record: ProvenanceRecord) -> None:
        runtime = self._runtime
        context = record.context
        source = (
            SourceReferenceInput(source_id=context.source_id, source_type=SOURCE_TYPE)
            if context is not None and context.source_id is not None
            else None
        )
        result = record.result
        duration = (record.completed_at - record.started_at).total_seconds() * 1000
        if result is not None:
            summary = (
                f"{record.parser_name} {record.parser_version} parsed {len(result.events)} event(s)"
            )
            outcome: dict[str, JSONValue] = {
                "event_count": len(result.events),
                "warning_count": len(result.warnings),
                "issue_count": len(result.errors),
            }
        else:
            error_type = type(record.error).__name__
            summary = f"{record.parser_name} {record.parser_version} failed: {error_type}"
            outcome = {"error_type": error_type}
        parse_evidence = await runtime.record_evidence(
            EvidenceInput(
                evidence_type=PARSE_EVIDENCE_TYPE,
                summary=summary,
                source=source,
                metadata=_without_none(
                    {
                        "parser_name": record.parser_name,
                        "parser_version": record.parser_version,
                        "succeeded": record.succeeded,
                        "partition_id": context.partition_id if context else None,
                        "correlation_id": context.correlation_id if context else None,
                        "source_offset": context.source_offset if context else None,
                        "started_at": record.started_at.isoformat(),
                        "duration_ms": round(duration, 3),
                        **outcome,
                    }
                ),
            ),
            run=run,
        )
        if source is not None:
            await runtime.record_provenance(
                ProvenanceInput(
                    source_id=source.source_id,
                    target_id=parse_evidence.id,
                    relation=DERIVED_FROM,
                ),
                run=run,
            )
        if result is None or not self._record_events:
            return
        for event in result.events:
            event_evidence = await self._record_event(run, event, source)
            await runtime.record_provenance(
                ProvenanceInput(
                    source_id=parse_evidence.id,
                    target_id=event_evidence.id,
                    relation=DERIVED_FROM,
                ),
                run=run,
            )

    async def _record_event(
        self, run: Run, event: ParsedEvent, source: SourceReferenceInput | None
    ) -> Evidence:
        evidence = event.evidence
        metadata: dict[str, JSONValue] = _without_none(
            {
                "event_type": event.event_type,
                "severity": event.severity,
                "timestamp": event.timestamp.isoformat() if event.timestamp else None,
                "start_offset": evidence.start_offset,
                "end_offset": evidence.end_offset,
                "line_number": evidence.line_number,
                "parser_name": evidence.parser_name,
                "parser_version": evidence.parser_version,
                "pattern_name": evidence.pattern_name,
                "partition_id": evidence.partition_id,
                "correlation_id": evidence.correlation_id,
            }
        )
        if self._include_attributes:
            metadata["attributes"] = dict(event.attributes)
        return await self._runtime.record_evidence(
            EvidenceInput(
                evidence_type=EVENT_EVIDENCE_TYPE,
                summary=event.event_type,
                source=source,
                confidence=event.confidence,
                metadata=metadata,
            ),
            run=run,
        )
