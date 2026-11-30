"""Check reconstruction of evidence returned by a real runtime."""

from examples.integrations.sync_bridge import run_sync
from parsefabric.engine import ParseEngine
from parsefabric.models import ParseContext, ParseResult
from parsefabric.parser import Parser
from parsefabric.requests import AggregateRequest, MaterializeRequest


def verify_materialization(
    parser: Parser, source: str, context: ParseContext, result: ParseResult
) -> None:
    engine = ParseEngine()
    aggregates = run_sync(engine.aggregate(AggregateRequest(parser=parser, events=result.events)))
    restored = run_sync(
        engine.materialize(
            MaterializeRequest(parser=parser, source=source, aggregates=aggregates, context=context)
        )
    )
    if restored != result.events:
        raise AssertionError("remote event aggregation/materialization differs")
