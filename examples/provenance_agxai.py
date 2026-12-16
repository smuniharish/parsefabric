"""Record parse provenance with agxai, with your own components, or not at all.

1. The default agxai runtime keeps runs and lineage links in memory.
2. The same recorder writes into an application-owned agxai ProvenanceStore
   and XAIPlugin registered on the runtime.
3. A custom ParseFabric ProvenanceRecorder writes an audit trail directly.
4. An engine without a recorder records no provenance.

Requires: pip install "parsefabric[agxai]"
Run: python examples/provenance_agxai.py
"""

import asyncio
from collections import Counter
from typing import override

from agxai import (
    CanonicalEvent,
    Evidence,
    Execution,
    InMemoryProvenanceStore,
    ProvenanceLink,
    ProvenanceStore,
    SemanticArtifact,
    StoreFilter,
    XAIConfig,
    XAIPlugin,
    XAIRuntime,
)

from parsefabric import (
    BatchParseRequest,
    ParseContext,
    ParseEngine,
    ParseInput,
    ParseRequest,
    ProvenanceRecord,
    ProvenanceRecorder,
)
from parsefabric.builtins import ApplicationLogParser
from parsefabric.integrations.agxai import AgxaiProvenanceRecorder

SOURCE = "ERROR payment gateway timeout\nWARN retry scheduled\n"
CONTEXT = ParseContext(source_id="checkout.log")


async def lineage_links(store: ProvenanceStore, runtime: XAIRuntime) -> list[ProvenanceLink]:
    query = StoreFilter(
        application_id=runtime.config.application_id,
        tenant_id=runtime.config.tenant_id,
        item_type=ProvenanceLink,
    )
    return [item async for item in store.query(query) if isinstance(item, ProvenanceLink)]


async def default_runtime() -> None:
    runtime = XAIRuntime()
    try:
        engine = ParseEngine(provenance=AgxaiProvenanceRecorder(runtime))
        await engine.parse(
            ParseRequest(parser=ApplicationLogParser(), source=SOURCE, context=CONTEXT)
        )
        store = runtime.registry.require(ProvenanceStore)
        links = await lineage_links(store, runtime)
        from_source = [link for link in links if link.source_id == "checkout.log"]
        print(f"default store: {type(store).__name__}")
        print(
            f"  {len(links)} {links[0].relation} links: {len(from_source)} from checkout.log "
            f"to the parse, {len(links) - len(from_source)} from the parse to its events"
        )
        print(f"  instrumentation errors: {len(runtime.errors)}")
    finally:
        await runtime.close()


class AuditedStore(InMemoryProvenanceStore):
    """An application store: here it counts writes before keeping them in memory."""

    def __init__(self) -> None:
        super().__init__()
        self.writes: Counter[str] = Counter()

    @override
    async def write(self, item: Execution | ProvenanceLink | CanonicalEvent) -> None:
        self.writes[type(item).__name__] += 1
        await super().write(item)


class EvidenceIndex(XAIPlugin):
    """A plugin receiving every evidence item, for example to index it for search."""

    def __init__(self) -> None:
        self.summaries: list[str] = []

    @override
    async def record(self, artifact: SemanticArtifact) -> None:
        if isinstance(artifact, Evidence):
            self.summaries.append(f"{artifact.evidence_type}: {artifact.summary}")


async def custom_components() -> None:
    index = EvidenceIndex()
    runtime = XAIRuntime(XAIConfig(application_id="checkout"))
    runtime.plugins.add(index)
    store = AuditedStore()
    runtime.register(store)
    try:
        recorder = AgxaiProvenanceRecorder(runtime, record_events=False)
        engine = ParseEngine(provenance=recorder)
        await engine.parse(
            ParseRequest(parser=ApplicationLogParser(), source=SOURCE, context=CONTEXT)
        )
        await recorder.flush()
        print("custom store writes:", dict(sorted(store.writes.items())))
        for summary in index.summaries:
            print(f"  plugin evidence {summary}")
    finally:
        await runtime.close()


class AuditTrail(ProvenanceRecorder):
    """Write one line per parse to an audit trail; the source itself is never seen."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    @override
    async def record(self, record: ProvenanceRecord) -> None:
        source_id = record.context.source_id if record.context else None
        if record.result is not None:
            outcome = f"{len(record.result.events)} events"
        else:
            outcome = f"failed: {type(record.error).__name__}"
        self.lines.append(f"{record.parser_name} v{record.parser_version} {source_id}: {outcome}")


async def custom_recorder() -> None:
    trail = AuditTrail()
    engine = ParseEngine(provenance=trail)
    inputs = [
        ParseInput(SOURCE, CONTEXT),
        ParseInput(42, ParseContext(source_id="corrupt.log")),
    ]
    await engine.parse_batch(
        BatchParseRequest(parser=ApplicationLogParser(), inputs=inputs, continue_on_error=True)
    )
    print("custom recorder:")
    for line in trail.lines:
        print(f"  {line}")


async def disabled() -> None:
    engine = ParseEngine()
    result = await engine.parse(
        ParseRequest(parser=ApplicationLogParser(), source=SOURCE, context=CONTEXT)
    )
    print(f"provenance disabled: recorder {engine.provenance}, {len(result.events)} events parsed")


async def main() -> None:
    await default_runtime()
    await custom_components()
    await custom_recorder()
    await disabled()


if __name__ == "__main__":
    asyncio.run(main())
