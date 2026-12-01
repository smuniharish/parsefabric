"""The agxai adapter writes parse lineage into an application-owned agxai runtime."""

import asyncio
import contextlib
import logging
import sys
from collections.abc import Coroutine
from datetime import UTC, datetime
from typing import override

import pytest
from agxai import (
    Evidence,
    Execution,
    ExecutionStatus,
    FailureMode,
    InMemoryProvenanceStore,
    ProvenanceLink,
    ProvenanceStore,
    Run,
    SemanticArtifact,
    StoreFilter,
    XAIConfig,
    XAIInstrumentationError,
    XAIPlugin,
    XAIRuntime,
)
from agxai.core import ExecutionCompletedEvent, ExecutionStartedEvent

from parsefabric import ParseContext, ParsedEvent, ParseResult, ProvenanceError, ProvenanceRecord
from parsefabric.engine import ParseEngine
from parsefabric.integrations.agxai import (
    DERIVED_FROM,
    EVENT_EVIDENCE_TYPE,
    PARSE_EVIDENCE_TYPE,
    SOURCE_TYPE,
    AgxaiProvenanceRecorder,
)
from parsefabric.models import Evidence as EventEvidence
from parsefabric.parser import SemanticParser
from parsefabric.requests import BatchParseRequest, ParseInput, ParseRequest


class _Parser(SemanticParser):
    def __init__(self) -> None:
        super().__init__(name="kv", version="3")

    @override
    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        if source == "fail":
            raise ValueError("bad input")
        return ParseResult(
            events=tuple(
                ParsedEvent(
                    "pair",
                    attributes={"text": line},
                    severity="info",
                    confidence=0.5,
                    evidence=EventEvidence(line_number=number, start_offset=0),
                )
                for number, line in enumerate(str(source).splitlines(), start=1)
            )
        )


class _Plugin(XAIPlugin):
    def __init__(self) -> None:
        self.artifacts: list[SemanticArtifact] = []
        self.flushes = 0

    @override
    async def record(self, artifact: SemanticArtifact) -> None:
        self.artifacts.append(artifact)

    @override
    async def flush(self) -> None:
        self.flushes += 1


class _FailingPlugin(XAIPlugin):
    def __init__(self) -> None:
        self.error = OSError("plugin unavailable")

    @override
    async def record(self, artifact: SemanticArtifact) -> None:
        raise self.error


class _RecordingStore(InMemoryProvenanceStore):
    def __init__(self, *, failing: bool = False) -> None:
        super().__init__()
        self.links: list[ProvenanceLink] = []
        self.failing = failing

    @override
    async def write(self, item: object) -> None:
        if self.failing:
            raise OSError("store unavailable")
        if isinstance(item, ProvenanceLink):
            self.links.append(item)
        # pyrefly: ignore[bad-argument-type]
        await super().write(item)


class _BlockingStartStore(InMemoryProvenanceStore):
    def __init__(self, *, failing: bool = False) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.failing = failing

    @override
    async def write(self, item: object) -> None:
        if isinstance(item, Execution) and item.status is ExecutionStatus.RUNNING:
            self.started.set()
            await self.release.wait()
            if self.failing:
                raise OSError("start failed")
        # pyrefly: ignore[bad-argument-type]
        await super().write(item)


class _FailingFinishStore(InMemoryProvenanceStore):
    def __init__(self) -> None:
        super().__init__()
        self.failing = True

    @override
    async def write(self, item: object) -> None:
        if self.failing and isinstance(item, Execution) and item.ended_at is not None:
            raise OSError("terminal write failed")
        # pyrefly: ignore[bad-argument-type]
        await super().write(item)


CONTEXT = ParseContext(source_id="app.log", correlation_id="req-1", partition_id="p0")


async def _parse(
    recorder: AgxaiProvenanceRecorder,
    source: object = "a=1\nb=2",
    *,
    strict_provenance: bool = False,
) -> ParseResult:
    request = ParseRequest(parser=_Parser(), source=source, context=CONTEXT)
    engine = ParseEngine(provenance=recorder, strict_provenance=strict_provenance)
    return await engine.parse(request)


def _of_type(run: Run, evidence_type: str) -> list[Evidence]:
    return [item for item in run.evidence if item.evidence_type == evidence_type]


def _record(*, error: Exception | None = None) -> ProvenanceRecord:
    now = datetime.now(UTC)
    if error is not None:
        return ProvenanceRecord("kv", "3", CONTEXT, now, now, error=error)
    return ProvenanceRecord("kv", "3", CONTEXT, now, now, result=ParseResult())


async def test_parse_evidence_links_the_source_and_every_event() -> None:
    store = InMemoryProvenanceStore()
    runtime = XAIRuntime()
    runtime.register(ProvenanceStore, store)
    recorder = AgxaiProvenanceRecorder(runtime)
    assert recorder.runtime is runtime
    with runtime.collect_runs() as runs:
        result = await _parse(recorder)
    (run,) = runs
    assert run.execution.status is ExecutionStatus.COMPLETED
    assert run.execution.context.metadata == {
        "parsefabric_parser": "kv",
        "parsefabric_parser_version": "3",
        "parsefabric_source_id": "app.log",
        "parsefabric_correlation_id": "req-1",
    }
    (parse,) = _of_type(run, PARSE_EVIDENCE_TYPE)
    events = _of_type(run, EVENT_EVIDENCE_TYPE)
    assert len(events) == len(result.events) == 2
    assert parse.summary == "kv 3 parsed 2 event(s)"
    assert parse.source is not None
    assert (parse.source.source_id, parse.source.source_type) == ("app.log", SOURCE_TYPE)
    assert parse.metadata["succeeded"] is True
    assert parse.metadata["event_count"] == 2
    assert parse.metadata["partition_id"] == "p0"
    assert parse.metadata["correlation_id"] == "req-1"
    first = events[0]
    assert first.summary == "pair"
    assert first.confidence == 0.5
    assert first.metadata["line_number"] == 1
    assert first.metadata["parser_name"] == "kv"
    assert "attributes" not in first.metadata

    context = run.execution.context
    (into_parse,) = await store.parents(str(parse.id), context=context)
    assert (str(into_parse.source_id), into_parse.relation) == ("app.log", DERIVED_FROM)
    children = await store.children(str(parse.id), context=context)
    assert len(children) == len(events)
    assert {str(link.target_id) for link in children} == {str(item.id) for item in events}
    assert {link.relation for link in children} == {DERIVED_FROM}
    stored = [
        item
        async for item in store.query(
            StoreFilter(
                application_id=context.application_id,
                tenant_id=context.tenant_id,
                run_id=context.run_id,
                item_type=ProvenanceLink,
            )
        )
    ]
    assert len(stored) == 3


async def test_event_attributes_are_sent_only_when_requested() -> None:
    runtime = XAIRuntime()
    with runtime.collect_runs() as runs:
        await _parse(AgxaiProvenanceRecorder(runtime, include_attributes=True))
    events = _of_type(runs[0], EVENT_EVIDENCE_TYPE)
    assert [item.metadata["attributes"] for item in events] == [{"text": "a=1"}, {"text": "b=2"}]


async def test_record_events_false_records_only_the_parse() -> None:
    store = _RecordingStore()
    runtime = XAIRuntime()
    runtime.register(ProvenanceStore, store)
    with runtime.collect_runs() as runs:
        await _parse(AgxaiProvenanceRecorder(runtime, record_events=False))
    (run,) = runs
    assert [item.evidence_type for item in run.evidence] == [PARSE_EVIDENCE_TYPE]
    assert [str(link.source_id) for link in store.links] == ["app.log"]


async def test_parse_without_a_source_id_has_no_source_link() -> None:
    store = _RecordingStore()
    runtime = XAIRuntime()
    runtime.register(ProvenanceStore, store)
    engine = ParseEngine(provenance=AgxaiProvenanceRecorder(runtime))
    with runtime.collect_runs() as runs:
        await engine.parse(ParseRequest(parser=_Parser(), source="a=1"))
        await engine.parse(ParseRequest(parser=_Parser(), source="b=1", context=ParseContext()))
    for run in runs:
        assert run.execution.context.metadata == {
            "parsefabric_parser": "kv",
            "parsefabric_parser_version": "3",
        }
        (parse,) = _of_type(run, PARSE_EVIDENCE_TYPE)
        assert parse.source is None
        assert "correlation_id" not in parse.metadata
    assert len(store.links) == 2
    assert {str(link.source_id) for link in store.links} == {
        str(_of_type(run, PARSE_EVIDENCE_TYPE)[0].id) for run in runs
    }


async def test_failed_parse_gets_its_own_failed_run() -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    with runtime.collect_runs() as runs, pytest.raises(ValueError, match="bad input"):
        await _parse(recorder, "fail")
    (run,) = runs
    assert run.execution.status is ExecutionStatus.FAILED
    assert run.execution.exceptions[0].exception_type == "ValueError"
    (parse,) = run.evidence
    assert parse.summary == "kv 3 failed: ValueError"
    assert parse.metadata["succeeded"] is False
    assert parse.metadata["error_type"] == "ValueError"


async def test_each_parse_outside_a_run_starts_a_new_run() -> None:
    runtime = XAIRuntime()
    engine = ParseEngine(provenance=AgxaiProvenanceRecorder(runtime))
    inputs = [ParseInput("a=1", CONTEXT), ParseInput("fail", CONTEXT), ParseInput("b=1")]
    with runtime.collect_runs() as runs:
        await engine.parse_batch(
            BatchParseRequest(parser=_Parser(), inputs=inputs, continue_on_error=True)
        )
    assert [run.execution.status for run in runs] == [
        ExecutionStatus.COMPLETED,
        ExecutionStatus.FAILED,
        ExecutionStatus.COMPLETED,
    ]


async def test_parses_inside_the_current_run_join_it() -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    with runtime.collect_runs() as runs:
        run = await runtime.start_run()
        with runtime.activate_run(run):
            await _parse(recorder)
            with pytest.raises(ValueError, match="bad input"):
                await _parse(recorder, "fail")
    assert runs == [run]
    assert run.execution.ended_at is None
    assert len(_of_type(run, PARSE_EVIDENCE_TYPE)) == 2
    assert len(_of_type(run, EVENT_EVIDENCE_TYPE)) == 2
    await runtime.finish_run(run)
    assert run.execution.status is ExecutionStatus.COMPLETED


async def test_plugins_receive_evidence_and_flush_is_delegated() -> None:
    plugin = _Plugin()
    runtime = XAIRuntime(plugins=(plugin,))
    recorder = AgxaiProvenanceRecorder(runtime)
    await _parse(recorder)
    assert [item.evidence_type for item in plugin.artifacts if isinstance(item, Evidence)] == [
        PARSE_EVIDENCE_TYPE,
        EVENT_EVIDENCE_TYPE,
        EVENT_EVIDENCE_TYPE,
    ]
    await recorder.flush()
    assert plugin.flushes == 1
    await recorder.close()
    await runtime.close()


@pytest.mark.parametrize(
    "arguments",
    [
        {"runtime": object()},
        {"record_events": 1},
        {"include_attributes": "yes"},
    ],
)
def test_recorder_rejects_wrong_argument_types(arguments: dict[str, object]) -> None:
    runtime = arguments.pop("runtime", XAIRuntime())
    with pytest.raises(TypeError):
        # pyrefly: ignore[bad-argument-type]
        AgxaiProvenanceRecorder(runtime, **arguments)


async def test_engine_without_a_recorder_writes_nothing_to_agxai() -> None:
    runtime = XAIRuntime()
    with runtime.collect_runs() as runs:
        result = await ParseEngine().parse(ParseRequest(parser=_Parser(), source="a=1"))
    assert result.events
    assert runs == []


async def test_fail_open_runtime_swallows_store_failures_even_for_strict_engines() -> None:
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_OPEN))
    runtime.register(ProvenanceStore, _RecordingStore(failing=True))
    result = await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
    assert len(result.events) == 2
    assert runtime.errors
    assert all(isinstance(error, OSError) for error in runtime.errors)


async def test_fail_closed_runtime_failure_is_logged_by_a_best_effort_engine(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))
    runtime.register(ProvenanceStore, _RecordingStore(failing=True))
    with (
        runtime.collect_runs() as runs,
        caplog.at_level(logging.ERROR, logger="parsefabric.provenance"),
    ):
        result = await _parse(AgxaiProvenanceRecorder(runtime))
    assert len(result.events) == 2
    assert runs == []
    (entry,) = [item for item in caplog.records if item.name == "parsefabric.provenance"]
    assert isinstance(entry.exc_info, tuple)
    assert isinstance(entry.exc_info[1], XAIInstrumentationError)


async def test_fail_closed_runtime_failure_raises_for_a_strict_engine() -> None:
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))
    runtime.register(ProvenanceStore, _RecordingStore(failing=True))
    with runtime.collect_runs() as runs, pytest.raises(ProvenanceError) as raised:
        await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
    assert isinstance(raised.value.__cause__, XAIInstrumentationError)
    assert runs == []


@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_start_event_failure_attempts_to_terminalize_the_execution(
    cleanup_fails: bool, caplog: pytest.LogCaptureFixture
) -> None:
    class FailStartedEventStore(_RecordingStore):
        def __init__(self) -> None:
            super().__init__()
            self.execution: Execution | None = None

        @override
        async def write(self, item: object) -> None:
            if isinstance(item, ExecutionStartedEvent):
                raise OSError("start event failed")
            if (
                cleanup_fails
                and isinstance(item, Execution)
                and item.status is ExecutionStatus.FAILED
            ):
                raise OSError("cleanup write failed")
            await super().write(item)
            if isinstance(item, Execution):
                self.execution = item

    store = FailStartedEventStore()
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))
    runtime.register(ProvenanceStore, store)
    with (
        runtime.collect_runs() as runs,
        caplog.at_level(logging.WARNING, logger="agxai.runtime.runtime"),
        pytest.raises(ProvenanceError) as raised,
    ):
        await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
    assert runs == []
    assert isinstance(raised.value.__cause__, XAIInstrumentationError)
    assert isinstance(raised.value.__cause__.__cause__, OSError)
    assert str(raised.value.__cause__.__cause__) == "start event failed"
    assert ("could not persist failed startup state" in caplog.text) is cleanup_fails
    execution = store.execution
    assert execution is not None
    expected = ExecutionStatus.RUNNING if cleanup_fails else ExecutionStatus.FAILED
    assert execution.status is expected
    stored = await store.get(str(execution.id), context=execution.context)
    assert isinstance(stored, Execution)
    assert stored.status is expected


async def test_strict_runtime_without_a_plugin_rejects_evidence() -> None:
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.STRICT))
    with pytest.raises(ProvenanceError) as raised:
        await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
    assert "requires a plugin" in str(raised.value.__cause__)
    plugin = _Plugin()
    strict = XAIRuntime(XAIConfig(failure_mode=FailureMode.STRICT), plugins=(plugin,))
    assert (await _parse(AgxaiProvenanceRecorder(strict), strict_provenance=True)).events
    assert len(plugin.artifacts) == 3


@pytest.mark.parametrize("strict", [False, True])
async def test_recording_failure_finishes_owned_run_as_failed(
    strict: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    failure = OSError("provenance write failed")

    async def fail_recording(run: Run, record: ProvenanceRecord) -> None:
        raise failure

    monkeypatch.setattr(recorder, "_record_into", fail_recording)
    with (
        runtime.collect_runs() as runs,
        caplog.at_level(logging.ERROR, logger="parsefabric.provenance"),
    ):
        if strict:
            with pytest.raises(ProvenanceError) as raised:
                await _parse(recorder, strict_provenance=True)
            assert raised.value.__cause__ is failure
        else:
            assert (await _parse(recorder)).events
            recorded_error = caplog.records[-1].exc_info
            assert isinstance(recorded_error, tuple)
            assert recorded_error[1] is failure
    (run,) = runs
    assert run.execution.status is ExecutionStatus.FAILED
    assert run.execution.ended_at is not None
    assert run.execution.exceptions[0].exception_type == "OSError"


async def test_fail_closed_plugin_failure_marks_the_run_failed() -> None:
    plugin = _FailingPlugin()
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED), plugins=(plugin,))
    with runtime.collect_runs() as runs, pytest.raises(ProvenanceError) as raised:
        await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
    recording_error = raised.value.__cause__
    assert isinstance(recording_error, XAIInstrumentationError)
    assert recording_error.__cause__ is plugin.error
    assert runs[0].execution.status is ExecutionStatus.FAILED
    assert runs[0].execution.exceptions[0].exception_type == "XAIInstrumentationError"


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("failure_mode", [FailureMode.FAIL_CLOSED, FailureMode.STRICT])
async def test_terminal_store_failure_respects_the_engine_policy(
    strict: bool, failure_mode: FailureMode, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = XAIRuntime(XAIConfig(failure_mode=failure_mode), plugins=(_Plugin(),))
    store = _FailingFinishStore()
    runtime.register(ProvenanceStore, store)
    with (
        runtime.collect_runs() as runs,
        caplog.at_level(logging.ERROR, logger="parsefabric.provenance"),
    ):
        if strict:
            with pytest.raises(ProvenanceError) as raised:
                await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
            failure = raised.value.__cause__
        else:
            assert (await _parse(AgxaiProvenanceRecorder(runtime))).events
            recorded_error = caplog.records[-1].exc_info
            assert isinstance(recorded_error, tuple)
            failure = recorded_error[1]
    assert isinstance(failure, XAIInstrumentationError)
    assert isinstance(failure.__cause__, OSError)
    assert str(failure.__cause__) == "terminal write failed"
    (run,) = runs
    assert run.execution.status is ExecutionStatus.RUNNING
    assert run.execution.ended_at is None
    stored = await store.get(str(run.execution.id), context=run.execution.context)
    assert isinstance(stored, Execution)
    assert stored.status is ExecutionStatus.RUNNING


async def test_fail_open_terminal_write_can_be_retried_after_recovery() -> None:
    store = _FailingFinishStore()
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_OPEN))
    runtime.register(ProvenanceStore, store)
    with runtime.collect_runs() as runs:
        assert (await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)).events
    (run,) = runs
    assert run.execution.status is ExecutionStatus.RUNNING
    assert run.execution.ended_at is None
    assert isinstance(runtime.errors[-1], OSError)
    context = run.execution.context
    events = StoreFilter(
        application_id=context.application_id,
        tenant_id=context.tenant_id,
        run_id=context.run_id,
        item_type=ExecutionCompletedEvent,
    )
    assert [item async for item in store.query(events)] == []
    store.failing = False
    await runtime.finish_run(run)
    (retried,) = runs
    assert retried.execution.status is ExecutionStatus.COMPLETED
    stored = await store.get(str(retried.execution.id), context=context)
    assert isinstance(stored, Execution)
    assert stored.status is ExecutionStatus.COMPLETED
    assert len([item async for item in store.query(events)]) == 1


async def test_terminal_event_failure_follows_a_persisted_terminal_execution() -> None:
    class FailCompletedEventStore(_RecordingStore):
        @override
        async def write(self, item: object) -> None:
            if isinstance(item, ExecutionCompletedEvent):
                raise OSError("completion event failed")
            await super().write(item)

    store = FailCompletedEventStore()
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))
    runtime.register(ProvenanceStore, store)
    with runtime.collect_runs() as runs, pytest.raises(ProvenanceError) as raised:
        await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
    assert isinstance(raised.value.__cause__, XAIInstrumentationError)
    assert isinstance(raised.value.__cause__.__cause__, OSError)
    (run,) = runs
    assert run.execution.status is ExecutionStatus.COMPLETED
    stored = await store.get(str(run.execution.id), context=run.execution.context)
    assert isinstance(stored, Execution)
    assert stored.status is ExecutionStatus.COMPLETED


async def test_parse_and_recording_failures_are_both_preserved(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    recording_error = OSError("provenance write failed")

    async def fail_recording(run: Run, record: ProvenanceRecord) -> None:
        raise recording_error

    monkeypatch.setattr(recorder, "_record_into", fail_recording)
    with (
        runtime.collect_runs() as runs,
        caplog.at_level(logging.ERROR, logger="parsefabric.provenance"),
        pytest.raises(ValueError, match="bad input") as raised,
    ):
        await _parse(recorder, "fail", strict_provenance=True)
    recorded_error = caplog.records[-1].exc_info
    assert isinstance(recorded_error, tuple)
    group = recorded_error[1]
    assert isinstance(group, ExceptionGroup)
    assert group.exceptions == (raised.value, recording_error)
    assert runs[0].execution.status is ExecutionStatus.FAILED
    assert runs[0].execution.exceptions[0].exception_type == "ExceptionGroup"


@pytest.mark.parametrize("strict", [False, True])
async def test_failed_parse_and_recording_in_a_continuing_batch_respect_the_policy(
    strict: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    recording_error = OSError("provenance write failed")
    engine = ParseEngine(provenance=recorder, strict_provenance=strict)
    request = BatchParseRequest(
        parser=_Parser(), inputs=[ParseInput("fail", CONTEXT)], continue_on_error=True
    )

    async def fail_recording(run: Run, record: ProvenanceRecord) -> None:
        raise recording_error

    monkeypatch.setattr(recorder, "_record_into", fail_recording)
    with (
        runtime.collect_runs() as runs,
        caplog.at_level(logging.ERROR, logger="parsefabric.provenance"),
    ):
        if strict:
            with pytest.raises(ProvenanceError) as raised:
                await engine.parse_batch(request)
            group = raised.value.__cause__
        else:
            (result,) = await engine.parse_batch(request)
            assert result.errors[0].error_type == "ValueError"
            recorded_error = caplog.records[-1].exc_info
            assert isinstance(recorded_error, tuple)
            group = recorded_error[1]
    assert isinstance(group, ExceptionGroup)
    assert isinstance(group.exceptions[0], ValueError)
    assert group.exceptions[1] is recording_error
    assert runs[0].execution.status is ExecutionStatus.FAILED


async def test_recording_and_finalization_failures_are_both_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    recording_error = OSError("provenance write failed")
    finalization_error = RuntimeError("finish failed")
    finish = runtime.finish_run
    calls = 0

    async def fail_recording(run: Run, record: ProvenanceRecord) -> None:
        raise recording_error

    async def fail_finish(
        run: Run, error: BaseException | None = None, *, cancelled: bool = False
    ) -> None:
        nonlocal calls
        calls += 1
        await finish(run, error, cancelled=cancelled)
        raise finalization_error

    monkeypatch.setattr(recorder, "_record_into", fail_recording)
    monkeypatch.setattr(runtime, "finish_run", fail_finish)
    with runtime.collect_runs() as runs, pytest.raises(ExceptionGroup) as raised:
        await recorder.record(_record())
    assert raised.value.exceptions == (recording_error, finalization_error)
    assert calls == 1
    assert runs[0].execution.status is ExecutionStatus.FAILED


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (ExceptionGroup("recording", [OSError("write failed")]), ExecutionStatus.FAILED),
        (
            BaseExceptionGroup("cancellation", [asyncio.CancelledError("cancelled")]),
            ExecutionStatus.CANCELLED,
        ),
        (
            BaseExceptionGroup(
                "mixed", [asyncio.CancelledError("cancelled"), OSError("write failed")]
            ),
            ExecutionStatus.FAILED,
        ),
        (GeneratorExit("closed"), ExecutionStatus.CANCELLED),
        (KeyboardInterrupt("interrupted"), ExecutionStatus.CANCELLED),
        (SystemExit("stopped"), ExecutionStatus.FAILED),
    ],
)
async def test_control_flow_and_group_failures_preserve_the_original(
    failure: BaseException, status: ExecutionStatus, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)

    async def fail_recording(run: Run, record: ProvenanceRecord) -> None:
        raise failure

    monkeypatch.setattr(recorder, "_record_into", fail_recording)
    with runtime.collect_runs() as runs, pytest.raises(type(failure)) as raised:
        await recorder.record(_record())
    assert raised.value is failure
    assert runs[0].execution.status is status
    assert runs[0].execution.ended_at is not None


async def test_same_parse_and_recording_exception_is_not_duplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    failure = ValueError("parse failed")

    async def fail_recording(run: Run, record: ProvenanceRecord) -> None:
        raise failure

    monkeypatch.setattr(recorder, "_record_into", fail_recording)
    with runtime.collect_runs() as runs, pytest.raises(ValueError) as raised:
        await recorder.record(_record(error=failure))
    assert raised.value is failure
    assert runs[0].execution.status is ExecutionStatus.FAILED
    assert runs[0].execution.exceptions[0].exception_type == "ValueError"


@pytest.mark.parametrize("parse_failed", [False, True])
@pytest.mark.parametrize("finish_failed", [False, True])
async def test_cancellation_preserves_parse_and_finalization_errors(
    parse_failed: bool, finish_failed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    cancellation = asyncio.CancelledError("cancelled")
    previous_cause = LookupError("original cause")
    cancellation.__cause__ = previous_cause
    parse_error = ValueError("parse failed")
    finalization_error = OSError("finish failed")
    finish = runtime.finish_run
    calls = 0

    async def cancel_recording(run: Run, record: ProvenanceRecord) -> None:
        raise cancellation

    async def fail_finish(
        run: Run, error: BaseException | None = None, *, cancelled: bool = False
    ) -> None:
        nonlocal calls
        calls += 1
        await finish(run, error, cancelled=cancelled)
        if finish_failed:
            raise finalization_error

    monkeypatch.setattr(recorder, "_record_into", cancel_recording)
    monkeypatch.setattr(runtime, "finish_run", fail_finish)
    with runtime.collect_runs() as runs, pytest.raises(asyncio.CancelledError) as raised:
        await recorder.record(_record(error=parse_error if parse_failed else None))
    assert raised.value is cancellation
    cause = cancellation.__cause__
    expected: tuple[BaseException, ...] = (previous_cause,)
    if finish_failed:
        expected += (finalization_error,)
    if parse_failed:
        expected += (parse_error,)
    if len(expected) == 1:
        assert cause is previous_cause
    else:
        assert isinstance(cause, BaseExceptionGroup)
        assert cause.exceptions == expected
    assert calls == 1
    assert runs[0].execution.status is ExecutionStatus.CANCELLED


@pytest.mark.parametrize("recording_failed", [False, True])
async def test_cancelled_finalization_preserves_recording_failure(
    recording_failed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    recording_error = OSError("recording failed")
    cancellation = asyncio.CancelledError("finalization cancelled")
    finish = runtime.finish_run
    calls = 0

    async def maybe_fail_recording(run: Run, record: ProvenanceRecord) -> None:
        if recording_failed:
            raise recording_error

    async def cancel_finish(
        run: Run, error: BaseException | None = None, *, cancelled: bool = False
    ) -> None:
        nonlocal calls
        calls += 1
        await finish(run, error, cancelled=cancelled)
        raise cancellation

    monkeypatch.setattr(recorder, "_record_into", maybe_fail_recording)
    monkeypatch.setattr(runtime, "finish_run", cancel_finish)
    with runtime.collect_runs() as runs, pytest.raises(asyncio.CancelledError) as raised:
        await recorder.record(_record())
    assert raised.value is cancellation
    assert cancellation.__cause__ is (recording_error if recording_failed else None)
    assert calls == 1
    assert runs[0].execution.ended_at is not None


@pytest.mark.parametrize("parse_failed", [False, True])
async def test_repeated_cancellation_finishes_the_owned_run_once(
    parse_failed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    recording = asyncio.Event()
    finishing = asyncio.Event()
    release = asyncio.Event()
    finish = runtime.finish_run
    calls: list[tuple[BaseException | None, bool]] = []
    parse_error = ValueError("parse failed")

    async def block_recording(run: Run, record: ProvenanceRecord) -> None:
        recording.set()
        await asyncio.Event().wait()

    async def blocked_finish(
        run: Run, error: BaseException | None = None, *, cancelled: bool = False
    ) -> None:
        calls.append((error, cancelled))
        finishing.set()
        await release.wait()
        await finish(run, error, cancelled=cancelled)

    monkeypatch.setattr(recorder, "_record_into", block_recording)
    monkeypatch.setattr(runtime, "finish_run", blocked_finish)
    with runtime.collect_runs() as runs:
        task = asyncio.create_task(
            recorder.record(_record(error=parse_error if parse_failed else None))
        )
        try:
            await asyncio.wait_for(recording.wait(), timeout=2)
            task.cancel()
            await asyncio.wait_for(finishing.wait(), timeout=2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(task, timeout=2)
        finally:
            release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
    assert task.cancelled()
    assert len(calls) == 1
    if parse_failed:
        outcome = calls[0][0]
        assert isinstance(outcome, BaseExceptionGroup)
        assert outcome.exceptions[0] is parse_error
        assert isinstance(outcome.exceptions[1], asyncio.CancelledError)
        cause = raised.value.__cause__
        assert isinstance(cause, BaseExceptionGroup)
        assert parse_error in cause.exceptions
    else:
        assert isinstance(calls[0][0], asyncio.CancelledError)
    assert calls[0][1] is True
    assert runs[0].execution.status is ExecutionStatus.CANCELLED
    assert runs[0].execution.ended_at is not None


async def test_cancellation_during_start_finishes_the_created_run() -> None:
    store = _BlockingStartStore()
    runtime = XAIRuntime()
    runtime.register(ProvenanceStore, store)
    recorder = AgxaiProvenanceRecorder(runtime)
    with runtime.collect_runs() as runs:
        task = asyncio.create_task(recorder.record(_record()))
        try:
            await asyncio.wait_for(store.started.wait(), timeout=2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            store.release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
        finally:
            store.release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
    assert len(runs) == 1
    assert runs[0].execution.status is ExecutionStatus.CANCELLED
    assert runs[0].execution.ended_at is not None


async def test_cancellation_during_failed_start_preserves_the_start_failure() -> None:
    store = _BlockingStartStore(failing=True)
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))
    runtime.register(ProvenanceStore, store)
    task = asyncio.create_task(AgxaiProvenanceRecorder(runtime).record(_record()))
    try:
        await asyncio.wait_for(store.started.wait(), timeout=2)
        task.cancel()
        store.release.set()
        with pytest.raises(asyncio.CancelledError) as raised:
            await asyncio.wait_for(task, timeout=2)
    finally:
        store.release.set()
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    start_error = raised.value.__cause__
    assert isinstance(start_error, XAIInstrumentationError)
    assert isinstance(start_error.__cause__, OSError)
    assert str(start_error.__cause__) == "start failed"


async def _check_cancelled_start_task() -> None:
    create_task = asyncio.create_task

    def cancel_before_start(coroutine: Coroutine[object, object, object]) -> asyncio.Task[object]:
        task = create_task(coroutine)
        task.cancel()
        return task

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(asyncio, "create_task", cancel_before_start)
        with pytest.raises(asyncio.CancelledError):
            await AgxaiProvenanceRecorder(XAIRuntime()).record(_record())


async def test_cancelled_lifecycle_task_does_not_spin() -> None:
    code = (
        "import asyncio; "
        "from tests.unit.test_integrations_agxai import _check_cancelled_start_task; "
        "asyncio.run(_check_cancelled_start_task())"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-W", "error", "-c", code, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()
    assert process.returncode == 0, stderr.decode()
    await _check_cancelled_start_task()


@pytest.mark.parametrize("recording_failed", [False, True])
async def test_cancellation_during_finalization_preserves_the_recording_outcome(
    recording_failed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    finishing = asyncio.Event()
    release = asyncio.Event()
    finish = runtime.finish_run
    recording_error = OSError("recording failed")
    calls = 0

    async def maybe_fail_recording(run: Run, record: ProvenanceRecord) -> None:
        if recording_failed:
            raise recording_error

    async def blocked_finish(
        run: Run, error: BaseException | None = None, *, cancelled: bool = False
    ) -> None:
        nonlocal calls
        calls += 1
        finishing.set()
        await release.wait()
        await finish(run, error, cancelled=cancelled)

    monkeypatch.setattr(recorder, "_record_into", maybe_fail_recording)
    monkeypatch.setattr(runtime, "finish_run", blocked_finish)
    with runtime.collect_runs() as runs:
        task = asyncio.create_task(recorder.record(_record()))
        try:
            await asyncio.wait_for(finishing.wait(), timeout=2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(task, timeout=2)
        finally:
            release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
    assert raised.value.__cause__ is (recording_error if recording_failed else None)
    assert calls == 1
    expected = ExecutionStatus.FAILED if recording_failed else ExecutionStatus.COMPLETED
    assert runs[0].execution.status is expected
    assert runs[0].execution.ended_at is not None


async def test_cancellation_during_failed_finalization_preserves_both_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    finishing = asyncio.Event()
    release = asyncio.Event()
    recording_error = OSError("recording failed")
    finalization_error = RuntimeError("finalization failed")
    finish = runtime.finish_run
    calls = 0

    async def fail_recording(run: Run, record: ProvenanceRecord) -> None:
        raise recording_error

    async def blocked_finish(
        run: Run, error: BaseException | None = None, *, cancelled: bool = False
    ) -> None:
        nonlocal calls
        calls += 1
        finishing.set()
        await release.wait()
        await finish(run, error, cancelled=cancelled)
        raise finalization_error

    monkeypatch.setattr(recorder, "_record_into", fail_recording)
    monkeypatch.setattr(runtime, "finish_run", blocked_finish)
    with runtime.collect_runs() as runs:
        task = asyncio.create_task(recorder.record(_record()))
        try:
            await asyncio.wait_for(finishing.wait(), timeout=2)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(task, timeout=2)
        finally:
            release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
    cause = raised.value.__cause__
    assert isinstance(cause, BaseExceptionGroup)
    assert cause.exceptions == (finalization_error, recording_error)
    assert calls == 1
    assert runs[0].execution.status is ExecutionStatus.FAILED


async def test_recording_failure_does_not_finish_an_external_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    failure = OSError("provenance write failed")

    async def fail_recording(run: Run, record: ProvenanceRecord) -> None:
        raise failure

    monkeypatch.setattr(recorder, "_record_into", fail_recording)
    run = await runtime.start_run()
    with runtime.activate_run(run), pytest.raises(OSError) as raised:
        await recorder.record(_record())
    assert raised.value is failure
    assert run.execution.status is ExecutionStatus.RUNNING
    assert run.execution.ended_at is None
    await runtime.finish_run(run)


async def test_recording_cancellation_does_not_finish_an_external_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = XAIRuntime()
    recorder = AgxaiProvenanceRecorder(runtime)
    recording = asyncio.Event()

    async def block_recording(run: Run, record: ProvenanceRecord) -> None:
        recording.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(recorder, "_record_into", block_recording)
    run = await runtime.start_run()
    with runtime.activate_run(run):
        task = asyncio.create_task(recorder.record(_record()))
        await asyncio.wait_for(recording.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert run.execution.status is ExecutionStatus.RUNNING
    assert run.execution.ended_at is None
    await runtime.finish_run(run)
