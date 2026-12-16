"""Lossless grouped evidence aggregation and its canonical encoding."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from parsefabric import (
    Evidence,
    EvidenceAggregator,
    EvidenceEntry,
    EvidenceGroup,
    IntegrityError,
    ParseContext,
    ParsedEvent,
    ParseResult,
    SemanticParser,
)
from parsefabric.aggregation import (
    Aggregate,
    CountAggregate,
    EventAggregator,
    EvidenceAggregate,
)
from parsefabric.builtins import MixedContentParser, TimestampedLogParser
from parsefabric.codecs import EvidenceCodec
from parsefabric.engine import ParseEngine
from parsefabric.errors import CapabilityError, SerializationError
from parsefabric.requests import (
    AggregateRequest,
    DeserializeRequest,
    MaterializeRequest,
    ParseRequest,
    SerializeRequest,
)
from tests.support.grouped import rows

LOG = """2026-10-01T08:00:00Z INFO service started
2026-10-01T08:00:01Z ERROR db timeout
2026-10-01T08:00:02Z ERROR db timeout
2026-10-01T08:00:03Z ERROR db timeout
2026-10-01T08:00:04Z WARN retrying
2026-10-01T08:00:05Z ERROR db timeout
"""


async def _run(
    parser: object, source: str, source_id: str = "ops.log"
) -> tuple[ParseResult, tuple[EvidenceAggregate, ...]]:
    engine = ParseEngine()
    result = await engine.parse(
        # pyrefly: ignore[bad-argument-type]
        ParseRequest(parser=parser, source=source, context=ParseContext(source_id=source_id))
    )
    # pyrefly: ignore[bad-argument-type]
    aggregates = await engine.aggregate(AggregateRequest(parser=parser, events=result.events))
    return result, aggregates


def _evidence(aggregate: Aggregate) -> EvidenceAggregate:
    assert isinstance(aggregate, EvidenceAggregate)
    return aggregate


def _event(line: int, message: str, start: int | None = None) -> ParsedEvent:
    return ParsedEvent(
        "log",
        {"message": message},
        severity="ERROR",
        evidence=Evidence(
            source_id="s",
            parser_name="p",
            line_number=line,
            start_offset=start,
            end_offset=None if start is None else start + 10,
        ),
    )


async def test_groups_identical_messages_by_severity() -> None:
    result, aggregates = await _run(TimestampedLogParser(), LOG)
    document = _evidence(aggregates[0])
    assert len(aggregates) == 1

    assert document.event_type == "log"
    assert (document.source_id, document.parser_name) == ("ops.log", "timestamped-log")
    assert document.count == 6
    assert not hasattr(document, "dependent")
    assert rows(document) == [
        ("INFO", "service started", "1", 1),
        ("ERROR", "db timeout", "2,3,4,6", 4),
        ("WARN", "retrying", "5", 1),
    ]
    # Every occurrence of a message is one entry: the message is stored once.
    assert (await ParseEngine().serialize(SerializeRequest(aggregates))).count("db timeout") == 1
    assert not document.retains_events

    events = await ParseEngine().materialize(
        MaterializeRequest(parser=TimestampedLogParser(), source=LOG, aggregates=aggregates)
    )
    assert events == result.events


async def test_wire_format_has_no_dependency_mode() -> None:
    parser = TimestampedLogParser()
    _, aggregates = await _run(parser, LOG)
    (_data,) = json.loads(await ParseEngine().serialize(SerializeRequest(aggregates)))["aggregates"]
    (error,) = [group for group in aggregates[0].groups if group.severity == "ERROR"]
    assert isinstance(error, EvidenceGroup)
    assert error.pattern == "timestamped-log"
    assert [entry.positions for entry in error.evidence] == [(2, 3, 4, 6)]


async def test_recurrences_after_gaps_share_one_entry() -> None:
    aggregator = EvidenceAggregator(reproducible=True)
    events = [_event(1, "x", 0), _event(2, "y", 11), _event(4, "x", 40), _event(5, "x")]
    (document,) = await aggregator.aggregate(events)
    (group,) = document.groups
    assert [(entry.message, entry.positions) for entry in group.evidence] == [
        ("x", (1, 4, 5)),
        ("y", (2,)),
    ]


async def test_materialize_detects_changed_source_with_same_structure() -> None:
    parser = TimestampedLogParser()
    _, aggregates = await _run(parser, LOG)
    changed = LOG.replace("retrying", "retryinG")

    with pytest.raises(IntegrityError):
        await ParseEngine().materialize(
            MaterializeRequest(parser=parser, source=changed, aggregates=aggregates)
        )


async def test_materialize_detects_wrong_context_and_tampering() -> None:
    parser = TimestampedLogParser()
    engine = ParseEngine()
    _, (document,) = await _run(parser, LOG)
    document = _evidence(document)
    first, *others = document.groups
    moved = dataclasses.replace(
        first,
        evidence=(dataclasses.replace(first.evidence[0], positions=(4,)),),
    )

    with pytest.raises(IntegrityError):
        await engine.materialize(
            MaterializeRequest(
                parser=parser,
                source=LOG,
                aggregates=(document,),
                context=ParseContext(source_id="other.log"),
            )
        )
    with pytest.raises(IntegrityError):
        await engine.materialize(
            MaterializeRequest(
                parser=parser,
                source=LOG,
                aggregates=(dataclasses.replace(document, events_sha256="0" * 64),),
            ),
        )
    with pytest.raises(IntegrityError, match="do not match"):
        await engine.materialize(
            MaterializeRequest(
                parser=parser,
                source=LOG,
                aggregates=(dataclasses.replace(document, groups=(moved, *others)),),
            )
        )
    with pytest.raises(ValueError, match="add up"):
        dataclasses.replace(document, count=document.count + 1)
    with pytest.raises(IntegrityError, match="duplicate"):
        await engine.materialize(
            MaterializeRequest(parser=parser, source=LOG, aggregates=(document, document))
        )


def _malformed(data: dict[str, Any], change: str) -> None:
    group = data["groups"][0]
    entry = group["evidence"][0]
    match change:
        case "event_type":
            data["event_type"] = ""
        case "groups":
            data["groups"] = "nope"
        case "group":
            data["groups"] = [[]]
        case "empty":
            group["evidence"] = []
        case "pattern":
            group["pattern"] = 1
        case "occurrences":
            entry["occurrences"] = 0
        case "positions":
            entry["positions"] = [1, 2]
        case "negative":
            entry["positions"] = [0]
        case "message":
            del entry["message"]
        case "count":
            data["count"] = 2
        case "sha":
            data["events_sha256"] = "X"
        case "time":
            data["first_seen"] = 5


@pytest.mark.parametrize(
    "change",
    [
        "event_type",
        "groups",
        "group",
        "empty",
        "pattern",
        "occurrences",
        "positions",
        "negative",
        "message",
        "count",
        "sha",
        "time",
    ],
)
async def test_decoding_rejects_malformed_aggregates(change: str) -> None:
    parser = TimestampedLogParser()
    _, aggregates = await _run(parser, "2026-10-01T08:00:00+00:00 INFO ready\n")
    document = json.loads(await ParseEngine().serialize(SerializeRequest(aggregates)))
    _malformed(document["aggregates"][0], change)
    with pytest.raises(SerializationError):
        await ParseEngine().deserialize(DeserializeRequest(json.dumps(document)))


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"format": "other/1", "aggregates": []}',
        '{"format": "parsefabric.aggregates/1"}',
    ],
)
async def test_decoding_rejects_unknown_envelopes(text: str) -> None:
    with pytest.raises(SerializationError):
        await ParseEngine().deserialize(DeserializeRequest(text))


async def test_zero_events_materialize_to_nothing() -> None:
    parser = TimestampedLogParser()
    engine = ParseEngine()
    assert await EvidenceAggregator().aggregate([]) == ()
    assert (
        await engine.materialize(MaterializeRequest(parser=parser, source="", aggregates=())) == ()
    )
    with pytest.raises(IntegrityError):
        await engine.materialize(MaterializeRequest(parser=parser, source=LOG, aggregates=()))


class _Intent(SemanticParser):
    def __init__(self) -> None:
        super().__init__(name="intent")

    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        assert isinstance(source, str)
        events = tuple(
            self._with_parser_evidence(
                ParsedEvent(
                    "intent",
                    {"message": "question" if line.endswith("?") else "statement"},
                ),
                context,
            )
            for line in source.splitlines()
        )
        return ParseResult(
            events=tuple(
                dataclasses.replace(
                    event,
                    evidence=dataclasses.replace(event.evidence, line_number=number),
                )
                for number, event in enumerate(events, start=1)
            ),
            parser_name=self.name,
            parser_version=self.version,
        )


async def test_non_reproducible_parsers_retain_events() -> None:
    parser = _Intent()
    source = "why?\nok\nhow?\n"
    result, (document,) = await _run(parser, source, "chat")
    document = _evidence(document)

    aggregator = parser.aggregator
    assert isinstance(aggregator, EvidenceAggregator)
    assert not aggregator.reproducible
    assert not aggregator.requires_source
    entries = [entry for group in document.groups for entry in group.evidence]
    assert [entry.message for entry in entries] == ["question", "statement"]
    assert [entry.sequence for entry in entries] == [(0, 2), (1,)]
    assert sum(len(entry.events) for entry in entries) == 3
    restored = await ParseEngine().materialize(
        MaterializeRequest(parser=parser, source="ignored", aggregates=(document,))
    )
    assert restored == result.events

    # Retained events survive the canonical encoding.
    engine = ParseEngine()
    encoded = await engine.serialize(SerializeRequest((document,)))
    (decoded,) = await engine.deserialize(DeserializeRequest(encoded))
    assert decoded == document
    assert await ParseEngine().materialize(
        MaterializeRequest(parser=parser, source="ignored", aggregates=(decoded,))
    ) == (result.events)

    (group,) = document.groups
    first = group.evidence[0]
    forged_event = dataclasses.replace(first.events[0], attributes={"message": "x"})
    forged = dataclasses.replace(
        group,
        evidence=(
            dataclasses.replace(first, events=(forged_event, *first.events[1:])),
            *group.evidence[1:],
        ),
    )
    with pytest.raises(IntegrityError):
        await ParseEngine().materialize(
            MaterializeRequest(
                parser=parser,
                source="ignored",
                aggregates=(dataclasses.replace(document, groups=(forged,)),),
            )
        )
    with pytest.raises(ValueError, match="retained events must match"):
        dataclasses.replace(first, events=first.events * 2, sequence=first.sequence * 2)


async def test_mixed_content_splits_aggregates_and_dispatches_messages() -> None:
    source = 'intro\n{"a": 1,\n "b": [2]}\n2026-10-01T08:00:00Z ERROR x\n'
    parser = MixedContentParser()
    result, aggregates = await _run(parser, source, "mixed")

    assert [item.event_type for item in aggregates] == ["other", "log"]
    assert all(_evidence(item).parser_name == "mixed-content" for item in aggregates)
    # Fallback events carry their text; the log fallback its level and message.
    assert rows(aggregates[0]) == [
        (None, {"text": "intro"}, "1", 1),
        (None, {"text": '{"a": 1,'}, "2", 1),
        (None, {"text": ' "b": [2]}'}, "3", 1),
    ]
    assert rows(aggregates[1]) == [("ERROR", "x", "4", 1)]
    assert parser.aggregator.requires_source
    assert (
        await ParseEngine().materialize(
            MaterializeRequest(parser=parser, source=source, aggregates=aggregates)
        )
        == result.events
    )


async def test_custom_message_function() -> None:
    aggregator = EvidenceAggregator(
        reproducible=True,
        # pyrefly: ignore[missing-attribute]
        message=lambda event: event.attributes["message"].upper(),
    )
    (document,) = await aggregator.aggregate([_event(1, "a"), _event(2, "a")])
    assert document.groups[0].evidence == (EvidenceEntry("A", 2, (1, 2)),)
    with pytest.raises(TypeError):
        # pyrefly: ignore[bad-argument-type]
        EvidenceAggregator(message="nope")
    with pytest.raises(TypeError):
        # pyrefly: ignore[bad-argument-type]
        EvidenceAggregator(reproducible=1)


async def test_aggregates_round_trip_through_the_parser_wire_format() -> None:
    parser = TimestampedLogParser()
    result, aggregates = await _run(parser, LOG)
    text = await ParseEngine().serialize(SerializeRequest(aggregates))
    assert json.loads(text)["format"] == EvidenceCodec.FORMAT == "parsefabric.aggregates/1"
    assert "kind" not in json.loads(text)["aggregates"][0]
    assert " " not in text.replace("db timeout", "").replace("service started", "")
    restored = await ParseEngine().deserialize(DeserializeRequest(text))
    assert restored == aggregates
    assert await ParseEngine().deserialize(DeserializeRequest(text.encode())) == aggregates
    engine = ParseEngine()
    pretty = await engine.serialize(SerializeRequest(aggregates, indent=2))
    assert pretty.startswith('{\n  "format"')
    assert await engine.deserialize(DeserializeRequest(pretty)) == aggregates
    assert EvidenceCodec().format == EvidenceCodec.FORMAT
    assert (
        await ParseEngine().materialize(
            MaterializeRequest(parser=parser, source=LOG, aggregates=restored)
        )
        == result.events
    )


async def test_serialization_is_closed_to_parser_evidence() -> None:
    events = (await TimestampedLogParser().parse(LOG)).events
    counts = await EventAggregator(group_by=("message",)).aggregate(events)
    assert all(isinstance(item, CountAggregate) for item in counts)
    with pytest.raises(TypeError, match="EvidenceCodec encodes EvidenceAggregate"):
        await ParseEngine().serialize(SerializeRequest(counts))
    # Lossy counts keep their own plain JSON form, outside the evidence format.
    assert tuple(CountAggregate.from_dict(item.to_dict()) for item in counts) == counts
    assert not hasattr(Aggregate, "kind")


async def test_grouped_documents_cannot_be_merged() -> None:
    _, (document,) = await _run(TimestampedLogParser(), LOG)
    aggregator = EvidenceAggregator()

    assert await aggregator.merge([document]) == (document,)
    with pytest.raises(CapabilityError):
        await aggregator.merge([document, document])


async def test_aggregate_rejects_mixed_sources_and_out_of_order_events() -> None:
    first = ParsedEvent("x", {}, evidence=Evidence(source_id="a", line_number=2))
    other = ParsedEvent("x", {}, evidence=Evidence(source_id="b", line_number=3))
    earlier = ParsedEvent("x", {}, evidence=Evidence(source_id="a", line_number=1))
    aggregator = EvidenceAggregator()

    with pytest.raises(ValueError, match="separately"):
        await aggregator.aggregate([first, other])
    with pytest.raises(ValueError, match="source order"):
        await aggregator.aggregate([first, earlier])


async def test_statistical_aggregation_is_lossy_and_not_materializable() -> None:
    aggregator = EventAggregator()
    assert not aggregator.lossless
    with pytest.raises(CapabilityError):
        await aggregator.materialize(())
