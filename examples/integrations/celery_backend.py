"""Run ParseFabric parses on Celery workers through a custom `ExecutionBackend`.

The driver's `ParseEngine` hands every `ParseRequest` to
`CeleryExecutionBackend.execute`, which sends a versioned JSON job naming the
parser, the source and the context. Workers hold a registry of allowlisted
parsers, parse, and return the serialized `ParseResult`. No Python code or
pickled object ever crosses the broker.

Run with the compose file under examples/integrations/. Celery and Redis are
installed only for this integration example, never by the base package.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import platform
import time
from collections import Counter
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, TypedDict, override

from celery import Celery
from celery.exceptions import TimeoutError as CeleryTimeoutError

from examples.integrations.mixed_job import MIXED_SOURCE, mixed_parser
from examples.integrations.sync_bridge import run_sync
from parsefabric import BatchParseRequest, ParseEngine, ParseInput, ParseRequest
from parsefabric.builtins import ApplicationLogParser
from parsefabric.execution import ExecutionBackend
from parsefabric.models import ParseContext, ParseResult
from parsefabric.registry import InMemoryParserRegistry
from parsefabric.serialization import dumps_result, loads_result

if TYPE_CHECKING:
    from collections.abc import Callable

    from celery.result import AsyncResult

    from parsefabric.aggregation import Aggregate
    from parsefabric.parser import Parser

MAX_SOURCE_BYTES = 1_048_576
TASK_NAME = "parsefabric.examples.parse.v1"
APPLICATION_LOG_PARSER = ("application-log", "1")
MIXED_CONTENT_PARSER = ("mixed-content", "1")
# The parsers every worker holds, by (name, version); jobs may name only these.
WORKER_PARSERS: dict[tuple[str, str], Callable[[], Parser[Aggregate]]] = {
    APPLICATION_LOG_PARSER: ApplicationLogParser,
    MIXED_CONTENT_PARSER: mixed_parser,
}
_JOB_FIELDS = frozenset(("schema_version", "parser_name", "parser_version", "source", "context"))
EXPECTED_MIXED_EVENT_TYPES = {
    "code": 1,
    "error": 1,
    "fence": 2,
    "json_record": 1,
    "metric": 1,
    "other": 1,
    "timeout": 1,
}
EXPECTED_MIXED_PARSER_PROVENANCE = {
    "application-log": 2,
    "json": 1,
    "metrics": 1,
    "mixed-content": 4,
}
EXPECTED_MIXED_PATTERN_PROVENANCE = {
    "code_fence": 3,
    "error": 1,
    "json-line": 1,
    "metric": 1,
    "other": 1,
    "timeout": 1,
}


class _MixedProvenanceSummary(TypedDict):
    parser_names: dict[str, int]
    pattern_names: dict[str, int]


class _MixedResultSummary(TypedDict):
    result_matches_local: bool
    evidence_matches_local: bool
    event_count: int
    event_types: dict[str, int]
    provenance: _MixedProvenanceSummary


celery_app = Celery(
    "parsefabric_example",
    broker=os.environ.get("PARSEFABRIC_CELERY_BROKER_URL", "redis://redis:6379/0"),
    backend=os.environ.get("PARSEFABRIC_CELERY_RESULT_URL", "redis://redis:6379/1"),
)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    result_accept_content=["json"],
    task_publish_retry=False,
    task_acks_late=False,
    result_expires=3600,
    worker_prefetch_multiplier=1,
)

_worker_registry: InMemoryParserRegistry | None = None


async def worker_registry() -> InMemoryParserRegistry:
    """The registry of this worker process, built on first use."""
    global _worker_registry
    if _worker_registry is None:
        registry = InMemoryParserRegistry()
        await registry.register_all(factory() for factory in WORKER_PARSERS.values())
        _worker_registry = registry
    return _worker_registry


def _validated_job(job: object) -> tuple[str, ParseContext]:
    if not isinstance(job, dict) or set(job) != _JOB_FIELDS:
        raise ValueError("job must contain exactly the version-1 job fields")
    if job.get("schema_version") != "1":
        raise ValueError("unsupported job schema version")
    if (job.get("parser_name"), job.get("parser_version")) not in WORKER_PARSERS:
        raise ValueError("worker does not have the requested parser version")
    source = job.get("source")
    if not isinstance(source, str) or len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("source must be text of at most 1 MiB UTF-8")
    raw_context = job.get("context")
    if not isinstance(raw_context, dict):
        raise ValueError("job context must be an object")
    return source, ParseContext(**raw_context)


def job_for(request: ParseRequest) -> dict[str, object]:
    """Describe ``request`` as a version-1 JSON job, validated before submission.

    Raises:
        ValueError: If the parser is not allowlisted or the source is not
            bounded text.
    """
    context = request.context
    job: dict[str, object] = {
        "schema_version": "1",
        "parser_name": request.parser.name,
        "parser_version": request.parser.version,
        "source": request.source,
        "context": asdict(context) if context is not None else {},
    }
    _validated_job(job)
    return job


async def _parse_on_worker(job: dict[str, object]) -> ParseResult:
    source, context = _validated_job(job)
    parser = await (await worker_registry()).get(str(job["parser_name"]))
    if parser.version != job["parser_version"]:
        raise ValueError("worker does not have the requested parser version")
    return await parser.parse(source, context=context)


@celery_app.task(name=TASK_NAME)
def parse_job(job: dict[str, object]) -> str:
    """Worker-side, version-checked JSON envelope; never deserialize Python code."""
    return dumps_result(run_sync(_parse_on_worker(job)))


def _wait_for_result(task_id: str, timeout: float) -> object:
    # Celery's Redis result backend is thread-local; construct it in the
    # thread that waits instead of moving the submitting thread's backend.
    return celery_app.AsyncResult(task_id).get(timeout=timeout, propagate=True)


def _revoke(future: AsyncResult) -> None:
    # Drop the job if no worker has started it; running work is never killed.
    future.revoke(terminate=False)


class CeleryExecutionBackend(ExecutionBackend):
    """Run each parse on a Celery worker that holds the same allowlisted parsers.

    Submission and waiting happen in worker threads, so the event loop is
    never blocked. Cancelling a parse, a Celery timeout and `shutdown`
    revoke jobs that no worker has started; a job already running completes
    and its result is discarded. Parsers are identified by name and version:
    the worker parses with its own registered parser of that identity.

    Args:
        timeout: Seconds to wait for one remote result.

    Raises:
        ValueError: If ``timeout`` is not finite and positive.
    """

    def __init__(self, *, timeout: float = 30.0) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        self._timeout = timeout
        self._closed = False
        self._submitted: set[AsyncResult] = set()

    @property
    def closed(self) -> bool:
        return self._closed

    @override
    async def execute(self, request: ParseRequest) -> ParseResult:
        if self._closed:
            raise RuntimeError("execution backend is shut down")
        job = job_for(request)
        submission = asyncio.ensure_future(
            asyncio.to_thread(parse_job.apply_async, kwargs={"job": job}, retry=False)
        )
        try:
            future = await asyncio.shield(submission)
        except asyncio.CancelledError:
            # The broker may still accept the job; revoke it once it is known.
            with contextlib.suppress(Exception):
                await asyncio.to_thread(_revoke, await submission)
            raise
        self._submitted.add(future)
        try:
            payload = await asyncio.to_thread(_wait_for_result, future.id, self._timeout)
        except asyncio.CancelledError:
            await asyncio.to_thread(_revoke, future)
            raise
        except CeleryTimeoutError as error:
            await asyncio.to_thread(_revoke, future)
            raise TimeoutError("Celery parsing job timed out; running work may continue") from error
        finally:
            self._submitted.discard(future)
        if not isinstance(payload, str):
            raise ValueError("worker returned a non-string parse result")
        return loads_result(payload)

    @override
    async def shutdown(self) -> None:
        """Reject new parses and revoke submitted jobs no worker has started; idempotent."""
        if self._closed:
            return
        self._closed = True
        submitted, self._submitted = list(self._submitted), set()
        for future in submitted:
            await asyncio.to_thread(_revoke, future)


def _validated_minimum_rate(value: str | None) -> float | None:
    if value is None:
        return None
    minimum = float(value)
    if not math.isfinite(minimum) or minimum <= 0:
        raise ValueError("PARSEFABRIC_MIN_RECORDS_PER_SECOND must be finite and positive")
    return minimum


def _validated_count(name: str, default: int) -> int:
    count = int(os.environ.get(name, str(default)))
    if count < 1:
        raise ValueError(f"{name} must be positive")
    return count


def _check_minimum_rate(rate: float, minimum: float | None) -> None:
    if minimum is not None and rate < minimum:
        raise RuntimeError(f"Celery throughput {rate:.2f} below {minimum:.2f} records/s")


async def _expect_worker_rejection(job: dict[str, object], message: str) -> None:
    submitted = await asyncio.to_thread(parse_job.apply_async, kwargs={"job": job}, retry=False)
    try:
        await asyncio.to_thread(_wait_for_result, submitted.id, 30)
    except ValueError as error:
        if message not in str(error):
            raise
    else:
        raise AssertionError(f"worker accepted a job it must reject ({message})")


async def main() -> None:
    # Wait for worker registration, not merely for the Redis socket to open.
    deadline = time.monotonic() + 60
    while not await asyncio.to_thread(celery_app.control.ping, timeout=2):
        if time.monotonic() >= deadline:
            raise TimeoutError("Celery worker did not become ready")
        await asyncio.sleep(1)

    parser = ApplicationLogParser()
    local = ParseEngine()
    request = ParseRequest(
        parser=parser,
        source="database timeout",
        context=ParseContext(source_id="application.log"),
    )
    mixed_request = ParseRequest(
        parser=mixed_parser(),
        source=MIXED_SOURCE,
        context=ParseContext(
            source_id="mixed-fixture.txt",
            correlation_id="celery-mixed-check",
            partition_id="mixed-p0",
            source_offset=23,
        ),
    )
    minimum = _validated_minimum_rate(os.environ.get("PARSEFABRIC_MIN_RECORDS_PER_SECOND"))
    records = _validated_count("PARSEFABRIC_CELERY_RECORDS", 100)
    samples = _validated_count("PARSEFABRIC_CELERY_SAMPLES", 3)
    async with CeleryExecutionBackend() as backend:
        engine = ParseEngine(backend=backend)
        if await engine.parse(request) != await local.parse(request):
            raise AssertionError("remote parser result differs from local parser result")
        actual_mixed = await engine.parse(mixed_request)
        expected_mixed = await local.parse(mixed_request)
        if [event.evidence for event in actual_mixed.events] != [
            event.evidence for event in expected_mixed.events
        ]:
            raise AssertionError("remote mixed-content evidence differs from local parsing")
        if actual_mixed != expected_mixed:
            raise AssertionError("remote mixed-content result differs from local parsing")
        mixed_summary = _mixed_result_summary(actual_mixed)
        if (
            mixed_summary["event_count"] != sum(EXPECTED_MIXED_EVENT_TYPES.values())
            or mixed_summary["event_types"] != EXPECTED_MIXED_EVENT_TYPES
            or mixed_summary["provenance"]["parser_names"] != EXPECTED_MIXED_PARSER_PROVENANCE
            or mixed_summary["provenance"]["pattern_names"] != EXPECTED_MIXED_PATTERN_PROVENANCE
        ):
            raise AssertionError("mixed-content result counts or provenance differ")
        expected_record = await local.parse(ParseRequest(parser=parser, source="database timeout"))
        measurements = []
        for _ in range(samples):
            start = time.perf_counter()
            completed = 0
            batch = BatchParseRequest(
                parser=parser,
                inputs=(ParseInput("database timeout") for _ in range(records)),
                max_concurrency=2,
            )
            async for result in engine.parse_stream(batch):
                if result != expected_record:
                    raise AssertionError("bounded remote batch disagrees with local parsing")
                completed += 1
            elapsed = time.perf_counter() - start
            if completed != records:
                raise AssertionError(f"expected {records} results, got {completed}")
            rate = completed / elapsed
            measurements.append({"seconds": elapsed, "records_per_second": rate})
            _check_minimum_rate(rate, minimum)
        print(
            json.dumps(
                {
                    "backend": "celery",
                    "python_version": platform.python_version(),
                    "records_per_sample": records,
                    "samples": measurements,
                    "minimum_records_per_second": minimum,
                    "mixed_content": mixed_summary,
                }
            )
        )
        try:
            await engine.parse(ParseRequest(parser=parser, source=object()))
        except ValueError as error:
            if "source" not in str(error):
                raise
        else:
            raise AssertionError("invalid job was accepted")
        job: dict[str, Any] = {
            "schema_version": "1",
            "parser_name": "application-log",
            "parser_version": "1",
            "source": "database timeout",
            "context": {},
        }
        await _expect_worker_rejection(dict(job, schema_version="2"), "schema version")
        await _expect_worker_rejection(
            dict(job, parser_name="mixed-content", parser_version="2", source=MIXED_SOURCE),
            "parser version",
        )
    print("Celery worker produced matching application-log and mixed-content results")


def _mixed_result_summary(result: ParseResult) -> _MixedResultSummary:
    """Summarize event types and evidence provenance without exposing attributes."""
    event_types = Counter(event.event_type for event in result.events)
    parser_names = Counter(event.evidence.parser_name or "unknown" for event in result.events)
    pattern_names = Counter(event.evidence.pattern_name or "unknown" for event in result.events)
    return {
        "result_matches_local": True,
        "evidence_matches_local": True,
        "event_count": len(result.events),
        "event_types": dict(sorted(event_types.items())),
        "provenance": {
            "parser_names": dict(sorted(parser_names.items())),
            "pattern_names": dict(sorted(pattern_names.items())),
        },
    }


if __name__ == "__main__":
    asyncio.run(main())
