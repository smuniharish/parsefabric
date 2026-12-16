"""Check that ParseFabric is installed and works in this Python environment.

Runs offline and changes nothing. Prints one PASS, FAIL, or INFO line per check:

    python scripts/verify_setup.py              # core; LangChain and agxai when installed
    python scripts/verify_setup.py --langchain  # require the LangChain extra
    python scripts/verify_setup.py --agxai      # require the agxai extra
    python scripts/verify_setup.py --json       # one JSON object on stdout

Exit codes: 0 every check passed, 1 a check failed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import re
import sys
from importlib import metadata

REQUIRED: dict[str, tuple[tuple[int, ...], tuple[int, ...] | None]] = {
    "jc": ((1, 26, 3), (2,)),
    "opentelemetry-api": ((1, 46, 1), (2,)),
    "pydantic": ((2, 14, 4), (3,)),
    "structlog": ((26, 1, 0), None),
    "tree-sitter": ((0, 27, 0), (1,)),
    "tree-sitter-language-pack": ((2, 2, 0), (3,)),
    "typing-extensions": ((4, 16, 0), (5,)),
}
LANGCHAIN: dict[str, tuple[tuple[int, ...], tuple[int, ...] | None]] = {
    "langchain-core": ((1, 9, 5), (2,)),
}
AGXAI: dict[str, tuple[tuple[int, ...], tuple[int, ...] | None]] = {
    "agxai": ((2, 0, 2), (3,)),
}
OPTIONAL = ("langgraph", "opentelemetry-sdk")
LOG = (
    "2026-10-04T08:15:00Z INFO checkout started\n"
    "2026-10-04T08:15:02Z ERROR payment gateway timed out after 30s\n"
    "2026-10-04T08:15:03Z ERROR payment gateway timed out after 30s\n"
)

failures: list[str] = []
results: list[dict[str, str]] = []
as_json = False


def emit(status: str, message: str) -> None:
    results.append({"status": status, "message": message})
    if not as_json:
        print(f"{status}  {message}")


def report(passed: bool, message: str) -> bool:
    emit("PASS" if passed else "FAIL", message)
    if not passed:
        failures.append(message)
    return passed


def installed(distribution: str) -> str | None:
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return None


def release(version: str) -> tuple[int, ...]:
    """The numeric release of a version string: "1.2.12rc1" -> (1, 2, 12)."""
    numbers = []
    for part in version.split(".")[:3]:
        digits = re.match(r"\d+", part)
        numbers.append(int(digits.group()) if digits else 0)
    return tuple(numbers)


def dotted(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def extra(distribution: str) -> str:
    if distribution in LANGCHAIN:
        return "langchain"
    if distribution in AGXAI:
        return "agxai"
    return ""


def check_environment(*, langchain: bool, agxai: bool) -> bool:
    report(
        sys.version_info >= (3, 12),
        f"Python {platform.python_version()} (3.12 or newer required)",
    )
    version = installed("parsefabric")
    if version is None:
        return report(False, "parsefabric is not installed: pip install parsefabric")
    report(release(version)[:1] == (2,), f"parsefabric {version} (2.x expected by this skill)")
    required = dict(REQUIRED)
    if langchain:
        required |= LANGCHAIN
    if agxai:
        required |= AGXAI
    for distribution, (lowest, below) in required.items():
        found = installed(distribution)
        compatible = (
            found is not None
            and lowest <= release(found)
            and (below is None or release(found) < below)
        )
        bounds = f">={dotted(lowest)}" + (f",<{dotted(below)}" if below else "")
        report(
            compatible,
            f"{distribution} {found or 'is not installed'} ({bounds} required)"
            + (f'; install "parsefabric[{extra(distribution)}]"' if not compatible else ""),
        )
    extras = {name: installed(name) for name in OPTIONAL}
    present = [f"{name} {version}" for name, version in extras.items() if version]
    absent = [name for name, version in extras.items() if not version]
    emit(
        "INFO",
        f"optional integrations: {', '.join(present) or 'none'}"
        + (f" (not installed: {', '.join(absent)})" if absent else ""),
    )
    return not failures


async def check_parsing() -> None:
    from parsefabric import (
        AggregateRequest,
        DeserializeRequest,
        MaterializeRequest,
        ParseContext,
        ParseEngine,
        ParseRequest,
        SerializeRequest,
    )
    from parsefabric.builtins import ApplicationLogParser

    parser = ApplicationLogParser()
    engine = ParseEngine()
    context = ParseContext(source_id="verify.log")
    result = await engine.parse(ParseRequest(parser=parser, source=LOG, context=context))
    found = sorted({(event.event_type, event.evidence.line_number) for event in result.events})
    report(
        found == [("error", 2), ("error", 3), ("timeout", 2), ("timeout", 3)] and not result.errors,
        f"parsed {len(result.events)} events with line evidence: {found}",
    )
    aggregates = await engine.aggregate(AggregateRequest(parser=parser, events=result.events))
    stored = await engine.serialize(SerializeRequest(aggregates))
    restored = await engine.deserialize(DeserializeRequest(stored))
    events = await engine.materialize(
        MaterializeRequest(parser=parser, source=LOG, aggregates=restored, context=context)
    )
    report(
        restored == aggregates and events == result.events,
        f"lossless round trip through {len(stored)} stored characters",
    )


async def check_mixed_content() -> None:
    from parsefabric import ParseContext
    from parsefabric.builtins import MixedContentParser

    parser = MixedContentParser(code_detector=None)
    text = LOG + "prose that no parser claims\n"
    result = await parser.parse(text, context=ParseContext(source_id="mixed"))
    kinds = [event.event_type for event in result.events]
    report(
        kinds == ["log", "log", "log", "other"] and not result.errors,
        f"mixed content kept every line: {kinds}",
    )


async def check_batch_and_provenance() -> None:
    from parsefabric import (
        BatchParseRequest,
        ParseContext,
        ParseEngine,
        ParseInput,
        ProvenanceRecord,
        ProvenanceRecorder,
    )
    from parsefabric.builtins import ApplicationLogParser

    class ListRecorder(ProvenanceRecorder):
        def __init__(self) -> None:
            self.records: list[ProvenanceRecord] = []

        async def record(self, record: ProvenanceRecord) -> None:
            self.records.append(record)

    recorder = ListRecorder()
    engine = ParseEngine(provenance=recorder)
    inputs = [
        ParseInput(line, ParseContext(source_id=f"line-{index}"))
        for index, line in enumerate(LOG.splitlines(keepends=True))
    ]
    results = await engine.parse_batch(
        BatchParseRequest(parser=ApplicationLogParser(), inputs=inputs, max_concurrency=2)
    )
    counts = [len(result.events) for result in results]
    report(
        counts == [0, 2, 2]
        and all(record.succeeded for record in recorder.records)
        and len(recorder.records) == 3,
        f"parse_batch kept input order {counts}; {len(recorder.records)} provenance records",
    )


async def check_agxai() -> None:
    from agxai import XAIRuntime

    from parsefabric import ParseContext, ParseEngine, ParseRequest
    from parsefabric.builtins import ApplicationLogParser
    from parsefabric.integrations.agxai import PARSE_EVIDENCE_TYPE, AgxaiProvenanceRecorder

    runtime = XAIRuntime()
    try:
        engine = ParseEngine(provenance=AgxaiProvenanceRecorder(runtime), strict_provenance=True)
        request = ParseRequest(
            parser=ApplicationLogParser(), source=LOG, context=ParseContext(source_id="verify.log")
        )
        with runtime.collect_runs() as runs:
            await engine.parse(request)
        types = [item.evidence_type for run in runs for item in run.evidence]
    finally:
        await runtime.close()
    report(
        types.count(PARSE_EVIDENCE_TYPE) == 1 and len(types) == 5,
        f"agxai recorded {len(types)} evidence items for one parse",
    )


async def check_langchain() -> None:
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from parsefabric.integrations.langchain import LangChainLanguageModel
    from parsefabric.testing import check_language_model

    model = LangChainLanguageModel(FakeListChatModel(responses=["OK"]))
    reply = await check_language_model(model)
    report(reply == "OK", f"{model.name} passes the LanguageModel contract")


def main() -> int:
    global as_json
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--langchain", action="store_true", help="Require the LangChain extra.")
    parser.add_argument("--agxai", action="store_true", help="Require the agxai extra.")
    parser.add_argument("--json", action="store_true", help="Print one JSON object to stdout.")
    arguments = parser.parse_args()
    as_json = arguments.json
    langchain = arguments.langchain or installed("langchain-core") is not None
    agxai = arguments.agxai or installed("agxai") is not None
    if not langchain:
        emit("INFO", 'LangChain checks skipped; install "parsefabric[langchain]" to enable them.')
    if not agxai:
        emit("INFO", 'agxai checks skipped; install "parsefabric[agxai]" to enable them.')
    if check_environment(langchain=langchain, agxai=agxai):
        checks = [check_parsing, check_mixed_content, check_batch_and_provenance]
        if langchain:
            checks.append(check_langchain)
        if agxai:
            checks.append(check_agxai)
        for check in checks:
            try:
                asyncio.run(check())
            except Exception as error:  # report every failing check, then the summary
                report(False, f"{check.__name__}: {type(error).__name__}: {error}")
    summary = "All checks passed." if not failures else f"{len(failures)} check(s) failed."
    if as_json:
        print(json.dumps({"ok": not failures, "summary": summary, "checks": results}, indent=2))
    else:
        print(summary)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
