"""The agxai adapter writes parse lineage into an application-owned agxai runtime."""

import logging
from typing import override

import pytest
from agxai import (
    Evidence,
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

from parsefabric import ParseContext, ParsedEvent, ParseResult, ProvenanceError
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
    assert [str(link.target_id) for link in children] == [str(item.id) for item in events]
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
    with caplog.at_level(logging.ERROR, logger="parsefabric.provenance"):
        result = await _parse(AgxaiProvenanceRecorder(runtime))
    assert len(result.events) == 2
    (entry,) = [item for item in caplog.records if item.name == "parsefabric.provenance"]
    assert isinstance(entry.exc_info, tuple)
    assert isinstance(entry.exc_info[1], XAIInstrumentationError)


async def test_fail_closed_runtime_failure_raises_for_a_strict_engine() -> None:
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.FAIL_CLOSED))
    runtime.register(ProvenanceStore, _RecordingStore(failing=True))
    with pytest.raises(ProvenanceError) as raised:
        await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
    assert isinstance(raised.value.__cause__, XAIInstrumentationError)


async def test_strict_runtime_without_a_plugin_rejects_evidence() -> None:
    runtime = XAIRuntime(XAIConfig(failure_mode=FailureMode.STRICT))
    with pytest.raises(ProvenanceError) as raised:
        await _parse(AgxaiProvenanceRecorder(runtime), strict_provenance=True)
    assert "requires a plugin" in str(raised.value.__cause__)
    plugin = _Plugin()
    strict = XAIRuntime(XAIConfig(failure_mode=FailureMode.STRICT), plugins=(plugin,))
    assert (await _parse(AgxaiProvenanceRecorder(strict), strict_provenance=True)).events
    assert len(plugin.artifacts) == 3
