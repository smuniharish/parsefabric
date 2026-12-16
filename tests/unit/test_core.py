import json
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from parsefabric import Evidence, ParseContext, ParsedEvent, ParserCapabilities, ProvenanceRecord
from parsefabric.aggregation import (
    Aggregate,
    CountAggregate,
    EventAggregator,
    EvidenceAggregate,
    EvidenceEntry,
    EvidenceGroup,
)
from parsefabric.errors import CapabilityError, ParseIssue
from parsefabric.models import JSONValue, ParseResult, PatternStatistic
from parsefabric.observability import LifecycleEvent
from parsefabric.partitioning import Partition
from parsefabric.patterns import RegexPattern
from parsefabric.serialization import dumps_result, loads_result


def test_evidence_rejects_invalid_span() -> None:
    with pytest.raises(ValueError, match="end_offset"):
        Evidence(start_offset=10, end_offset=9)


@pytest.fixture(
    params=[
        (ParseContext, {}, "source_id"),
        (ParseContext, {}, "correlation_id"),
        (ParseContext, {}, "partition_id"),
        (Evidence, {}, "source_id"),
        (Evidence, {}, "correlation_id"),
        (Evidence, {}, "partition_id"),
        (Evidence, {}, "parser_name"),
        (Evidence, {}, "parser_version"),
        (Evidence, {}, "pattern_name"),
        (ParseResult, {}, "parser_name"),
        (ParseResult, {}, "parser_version"),
        (ParseResult, {}, "correlation_id"),
        (ParseIssue, {"error_type": "Error", "message": "\t \n"}, "error_type"),
        (ParseIssue, {"error_type": "Error", "message": ""}, "source_id"),
        (ParsedEvent, {"attributes": {"message": " "}}, "event_type"),
        (PatternStatistic, {"matches": 1}, "pattern_name"),
        (RegexPattern, {"name": "name", "expression": "x"}, "event_type"),
        (Aggregate, {"count": 1, "first_seen": None, "last_seen": None}, "event_type"),
        (
            EvidenceGroup,
            {"severity": " ", "evidence": (EvidenceEntry(" ", 1, (None,)),)},
            "pattern",
        ),
        (
            EvidenceAggregate,
            {
                "event_type": "item",
                "count": 1,
                "first_seen": None,
                "last_seen": None,
                "parser_name": None,
                "parser_version": None,
                "groups": (EvidenceGroup(None, None, (EvidenceEntry(" ", 1, (None,)),)),),
                "events_sha256": "0" * 64,
            },
            "source_id",
        ),
        (LifecycleEvent, {"name": "ParseStarted"}, "name"),
        (LifecycleEvent, {"name": "ParseStarted"}, "parser_name"),
        (LifecycleEvent, {"name": "ParseStarted"}, "partition_id"),
        (
            Partition,
            {"source_id": None, "start_line": 1, "start_offset": 0, "content": ""},
            "partition_id",
        ),
        (
            ProvenanceRecord,
            {
                "parser_name": "demo",
                "parser_version": "1",
                "context": None,
                "started_at": datetime(2026, 1, 1, tzinfo=UTC),
                "completed_at": datetime(2026, 1, 1, tzinfo=UTC),
                "result": ParseResult(),
            },
            "parser_name",
        ),
    ],
    ids=lambda case: f"{case[0].__name__}.{case[2]}",
)
def identifier_field(request: pytest.FixtureRequest) -> tuple[type, dict[str, Any], str]:
    return request.param


@pytest.mark.parametrize("value", ["", "\t\u2003", " leading", "trailing\n", 0, b"x", "\ud800"])
def test_identifier_fields_reject_invalid_values(
    identifier_field: tuple[type, dict[str, Any], str], value: object
) -> None:
    model, base, field = identifier_field
    with pytest.raises(ValueError, match=field):
        model(**(base | {field: value}))


@pytest.mark.parametrize("value", ["x", "0", "archive/incident 1", "\u65e5\u672c\u8a9e", "e\u0301"])
def test_identifier_fields_preserve_valid_values(
    identifier_field: tuple[type, dict[str, Any], str], value: str
) -> None:
    model, base, field = identifier_field
    assert getattr(model(**(base | {field: value})), field) == value


def test_optional_identifiers_accept_none_but_required_identifiers_do_not() -> None:
    assert ParseContext(None, None, None) == ParseContext()
    with pytest.raises(ValueError, match="event_type"):
        ParsedEvent(cast("str", None))


async def test_invalid_partition_source_id_does_not_consume_records() -> None:
    from parsefabric.builtins import ApplicationLogParser
    from parsefabric.partitioning import LinePartitioner

    async def unread_records():
        pytest.fail("partitioner consumed a record before validating source_id")
        yield ""

    with pytest.raises(ValueError, match="source_id"):
        await anext(
            LinePartitioner().partition(
                unread_records(), source_id=" ", capabilities=ApplicationLogParser().capabilities
            )
        )


def test_capabilities_reject_unsafe_partitioning() -> None:
    with pytest.raises(ValueError, match="partitionable"):
        ParserCapabilities(stateful=True, partitionable=True)
    with pytest.raises(CapabilityError):
        ParserCapabilities(stateful=True).require_partitionable()


def test_context_and_result_serialization_round_trip() -> None:
    result = ParseResult(
        events=(
            ParsedEvent(
                "failure",
                {"count": 2},
                timestamp=datetime(2026, 1, 1, tzinfo=UTC),
                evidence=Evidence(source_id="input", line_number=4),
            ),
        ),
        parser_name="demo",
        parser_version="1",
        correlation_id="c-1",
    )
    recovered = loads_result(dumps_result(result))
    assert recovered == result
    assert ParseContext(source_id="input").source_id == "input"


def test_serialization_rejects_future_versions_and_non_json_attributes() -> None:
    from parsefabric.errors import SerializationError

    future = ParseResult().to_dict() | {"schema_version": "2"}
    with pytest.raises(SerializationError, match="schema version"):
        loads_result(json.dumps(future))
    with pytest.raises(ValueError, match="JSON-compatible"):
        ParsedEvent("invalid", {"value": cast("JSONValue", object())})


def test_event_attributes_are_owned_by_the_event() -> None:
    attributes: dict[str, JSONValue] = {"items": [1]}
    event = ParsedEvent("x", attributes)
    nested = attributes["items"]
    assert isinstance(nested, list)
    nested.append(2)
    exported = event.to_dict()["attributes"]
    assert isinstance(exported, dict)
    exported["items"] = []
    assert event.attributes == {"items": [1]}


async def test_aggregate_is_associative_and_merges_time_bounds() -> None:
    aggregator = EventAggregator(group_by=("code",))
    events = [
        ParsedEvent("error", {"code": "x"}, datetime(2026, 1, day, tzinfo=UTC)) for day in (1, 2, 3)
    ]
    whole = await aggregator.aggregate(events)
    left = await aggregator.aggregate(events[:1])
    right = await aggregator.aggregate(events[1:])
    merged = await aggregator.merge((*left, *right))
    assert merged == whole
    assert merged[0].count == 3


async def test_event_accumulator_adds_events_and_partial_summaries_incrementally() -> None:
    aggregator = EventAggregator(group_by=("code",))
    accumulator = aggregator.accumulator()
    accumulator.add([ParsedEvent("error", {"code": "x"})])
    accumulator.merge(await aggregator.aggregate([ParsedEvent("error", {"code": "x"})]))
    assert accumulator.result() == await aggregator.aggregate(
        [
            ParsedEvent("error", {"code": "x"}),
            ParsedEvent("error", {"code": "x"}),
        ]
    )


def test_aggregate_rejects_mismatched_merge() -> None:
    one = CountAggregate("one", 1, None, None, {})
    two = CountAggregate("two", 1, None, None, {})
    with pytest.raises(ValueError, match="different"):
        one.merge(two)


def test_aggregate_merge_adds_counts_and_widens_the_time_range() -> None:
    early, late = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 3, 1, tzinfo=UTC)
    one = CountAggregate("event", 2, early, early, {"code": "x"})
    two = CountAggregate("event", 3, late, late, {"code": "x"})
    assert one.merge(two) == CountAggregate("event", 5, early, late, {"code": "x"})
    untimed = CountAggregate("event", 1, None, None, {"code": "x"})
    assert untimed.merge(untimed) == CountAggregate("event", 2, None, None, {"code": "x"})


def test_aggregate_merge_distinguishes_json_booleans_from_numbers() -> None:
    boolean = CountAggregate("event", 1, None, None, {"value": True})
    number = CountAggregate("event", 1, None, None, {"value": 1})

    with pytest.raises(ValueError, match="different groups"):
        boolean.merge(number)


def test_aggregate_rejects_invalid_runtime_values() -> None:
    with pytest.raises(ValueError, match="count"):
        Aggregate("error", True, None, None)
    with pytest.raises(ValueError, match="timestamps"):
        Aggregate("error", 1, cast("datetime", 1), None)


async def test_statistical_aggregates_are_typed_and_lossy() -> None:
    (aggregate,) = await EventAggregator(group_by=("code",)).aggregate(
        [ParsedEvent("error", {"code": "x"}, timestamp=datetime(2026, 2, 1, tzinfo=UTC))]
    )
    assert isinstance(aggregate, CountAggregate)
    assert aggregate.key_attributes == {"code": "x"}
    assert not EventAggregator().lossless
    assert not EventAggregator().requires_source
    with pytest.raises(CapabilityError, match="lossy"):
        await EventAggregator().materialize((aggregate,))
