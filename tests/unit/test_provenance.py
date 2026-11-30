"""The engine records one provenance record per parse under its provenance policy."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta, timezone
from typing import override

import pytest

from parsefabric import (
    ParseContext,
    ParsedEvent,
    ParseResult,
    ProvenanceError,
    ProvenanceRecord,
    ProvenanceRecorder,
)
from parsefabric.builtins import ApplicationLogParser
from parsefabric.engine import ParseEngine
from parsefabric.parser import SemanticParser
from parsefabric.requests import (
    AggregateRequest,
    BatchParseRequest,
    MaterializeRequest,
    ParseInput,
    ParseRequest,
)

NOW = datetime.now(UTC)


class _Parser(SemanticParser):
    def __init__(self) -> None:
        super().__init__(name="prov", version="7")

    @override
    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        if source == "fail":
            raise ValueError("boom")
        if source == "slow":
            await asyncio.sleep(10)
        return ParseResult(events=(ParsedEvent("seen", attributes={"source": str(source)}),))


class _Recorder(ProvenanceRecorder):
    def __init__(self, *, failing: bool = False) -> None:
        self.records: list[ProvenanceRecord] = []
        self.failing = failing

    @override
    async def record(self, record: ProvenanceRecord) -> None:
        if self.failing:
            raise RuntimeError("recorder down")
        self.records.append(record)


def test_record_needs_exactly_one_outcome_and_aware_timestamps() -> None:
    result = ParseResult()
    success = ProvenanceRecord("p", "1", None, NOW, NOW, result=result)
    assert success.succeeded
    failure = ProvenanceRecord("p", "1", None, NOW, NOW, error=ValueError("x"))
    assert not failure.succeeded
    with pytest.raises(ValueError, match="exactly one of result and error"):
        ProvenanceRecord("p", "1", None, NOW, NOW)
    with pytest.raises(ValueError, match="exactly one of result and error"):
        ProvenanceRecord("p", "1", None, NOW, NOW, result=result, error=ValueError("x"))
    naive = datetime(2026, 1, 1)  # noqa: DTZ001
    with pytest.raises(ValueError, match="timezone-aware"):
        ProvenanceRecord("p", "1", None, naive, NOW, result=result)
    with pytest.raises(ValueError, match="timezone-aware"):
        ProvenanceRecord("p", "1", None, NOW, naive, result=result)
    offset = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=5)))
    assert ProvenanceRecord("p", "1", None, offset, offset, result=result).succeeded


async def test_default_flush_and_close_do_nothing() -> None:
    recorder = _Recorder()
    await recorder.flush()
    await recorder.close()
    assert recorder.records == []


async def test_engine_records_each_parse_with_its_outcome() -> None:
    recorder = _Recorder()
    engine = ParseEngine(provenance=recorder)
    context = ParseContext(source_id="doc", correlation_id="c")
    result = await engine.parse(ParseRequest(parser=_Parser(), source="ok", context=context))
    with pytest.raises(ValueError, match="boom"):
        await engine.parse(ParseRequest(parser=_Parser(), source="fail"))
    success, failure = recorder.records
    assert success.result is result
    assert (success.parser_name, success.parser_version, success.context) == ("prov", "7", context)
    assert success.started_at <= success.completed_at
    assert success.started_at.tzinfo is not None
    assert isinstance(failure.error, ValueError)
    assert failure.context is None


async def test_engine_records_timeouts_and_every_batch_input() -> None:
    recorder = _Recorder()
    engine = ParseEngine(provenance=recorder, timeout=0.01)
    inputs = [ParseInput("a"), ParseInput("fail"), ParseInput("slow"), ParseInput("b")]
    results = await engine.parse_batch(
        BatchParseRequest(parser=_Parser(), inputs=inputs, continue_on_error=True)
    )
    assert [bool(result.errors) for result in results] == [False, True, True, False]
    outcomes = [
        type(record.error).__name__ if record.error else "ok" for record in recorder.records
    ]
    assert outcomes == ["ok", "ValueError", "TimeoutError", "ok"]


async def test_materialize_verification_parse_is_not_recorded() -> None:
    recorder = _Recorder()
    engine = ParseEngine(provenance=recorder)
    parser = ApplicationLogParser()
    source = "2026-01-01T00:00:00Z ERROR checkout timeout\n"
    context = ParseContext(source_id="log")
    result = await engine.parse(ParseRequest(parser=parser, source=source, context=context))
    aggregates = await engine.aggregate(AggregateRequest(parser=parser, events=result.events))
    restored = await engine.materialize(
        MaterializeRequest(parser=parser, source=source, aggregates=aggregates)
    )
    assert restored == result.events
    assert len(recorder.records) == 1


async def test_failing_verification_parse_is_not_recorded() -> None:
    recorder = _Recorder()
    engine = ParseEngine(provenance=recorder)
    parser = ApplicationLogParser()
    source = "2026-01-01T00:00:00Z ERROR checkout timeout\n"
    result = await engine.parse(ParseRequest(parser=parser, source=source))
    aggregates = await engine.aggregate(AggregateRequest(parser=parser, events=result.events))
    with pytest.raises(TypeError):
        await engine.materialize(
            MaterializeRequest(parser=parser, source=object(), aggregates=aggregates)
        )
    assert len(recorder.records) == 1


async def test_best_effort_recorder_failure_is_logged_and_result_kept(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = ParseEngine(provenance=_Recorder(failing=True))
    with caplog.at_level(logging.ERROR, logger="parsefabric.provenance"):
        result = await engine.parse(ParseRequest(parser=_Parser(), source="ok"))
    assert result.events[0].attributes == {"source": "ok"}
    (entry,) = [item for item in caplog.records if item.name == "parsefabric.provenance"]
    assert "_Recorder" in entry.getMessage()
    assert isinstance(entry.exc_info, tuple)
    assert isinstance(entry.exc_info[1], RuntimeError)


async def test_strict_recorder_failure_raises_provenance_error() -> None:
    engine = ParseEngine(provenance=_Recorder(failing=True), strict_provenance=True)
    with pytest.raises(ProvenanceError, match="_Recorder failed for parser 'prov'") as raised:
        await engine.parse(ParseRequest(parser=_Parser(), source="ok"))
    assert isinstance(raised.value.__cause__, RuntimeError)


async def test_parse_error_wins_over_a_strict_recorder_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = ParseEngine(provenance=_Recorder(failing=True), strict_provenance=True)
    with (
        caplog.at_level(logging.ERROR, logger="parsefabric.provenance"),
        pytest.raises(ValueError, match="boom"),
    ):
        await engine.parse(ParseRequest(parser=_Parser(), source="fail"))
    assert [item.name for item in caplog.records] == ["parsefabric.provenance"]


async def test_strict_recorder_failure_stops_a_continuing_batch() -> None:
    engine = ParseEngine(provenance=_Recorder(failing=True), strict_provenance=True)
    request = BatchParseRequest(
        parser=_Parser(), inputs=[ParseInput("fail")], continue_on_error=True
    )
    with pytest.raises(ProvenanceError) as raised:
        await engine.parse_batch(request)
    assert isinstance(raised.value.__cause__, RuntimeError)


async def test_best_effort_continuing_batch_keeps_the_issue(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = ParseEngine(provenance=_Recorder(failing=True))
    request = BatchParseRequest(
        parser=_Parser(), inputs=[ParseInput("fail")], continue_on_error=True
    )
    with caplog.at_level(logging.ERROR, logger="parsefabric.provenance"):
        (result,) = await engine.parse_batch(request)
    assert result.errors[0].error_type == "ValueError"
    assert len(caplog.records) == 1


async def test_engine_without_a_recorder_parses_normally() -> None:
    result = await ParseEngine().parse(ParseRequest(parser=_Parser(), source="ok"))
    assert result.events


async def test_cancelled_parse_does_not_start_recording() -> None:
    started = asyncio.Event()

    class WaitingParser(_Parser):
        @override
        async def parse(
            self, source: object, *, context: ParseContext | None = None
        ) -> ParseResult:
            started.set()
            await asyncio.Event().wait()
            return ParseResult()

    recorder = _Recorder()
    engine = ParseEngine(provenance=recorder)
    task = asyncio.create_task(engine.parse(ParseRequest(parser=WaitingParser(), source="slow")))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert recorder.records == []
