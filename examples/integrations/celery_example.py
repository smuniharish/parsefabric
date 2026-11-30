"""Run the maintained Celery checks and reconstruct remote mixed evidence."""

import asyncio
import gc
from typing import Any, override
from unittest.mock import patch

import celery

from examples.integrations.celery_backend import CeleryExecutionBackend, main, parse_job
from examples.integrations.mixed_job import MIXED_SOURCE, mixed_parser
from examples.integrations.result_checks import verify_materialization
from parsefabric import BatchParseRequest, ParseEngine, ParseInput, ParseRequest, ParseResult
from parsefabric.builtins import ApplicationLogParser
from parsefabric.models import ParseContext
from parsefabric.observability import LifecycleEvent, ObservabilitySink


class _RecordingSink(ObservabilitySink):
    def __init__(self) -> None:
        self.events: list[LifecycleEvent] = []

    @override
    async def emit(self, event: LifecycleEvent) -> None:
        self.events.append(event)


async def verify_batch_failure_cleanup() -> None:
    """Fail two concurrent remote parses on the real worker and check the engine cleans up."""
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: unhandled.append(context))
    sink = _RecordingSink()
    rejected = 0
    both_rejected = asyncio.Event()
    submit = parse_job.apply_async
    parser = ApplicationLogParser()

    def incompatible_submission(*args: object, **kwargs: Any) -> Any:
        envelope = kwargs["kwargs"]
        kwargs["kwargs"] = {"job": dict(envelope["job"], schema_version="2")}
        return submit(*args, **kwargs)

    try:
        async with CeleryExecutionBackend() as backend:
            execute = backend.execute

            async def synchronized_failure(request: ParseRequest) -> ParseResult:
                nonlocal rejected
                try:
                    return await execute(request)
                except ValueError as error:
                    if "schema version" not in str(error):
                        raise
                    rejected += 1
                    if rejected == 2:
                        both_rejected.set()
                    await asyncio.wait_for(both_rejected.wait(), timeout=30)
                    raise

            engine = ParseEngine(backend=backend, sink=sink)
            batch = BatchParseRequest(
                parser=parser,
                inputs=[ParseInput("database timeout"), ParseInput("connection refused")],
                max_concurrency=2,
            )
            # Both failures originate on the real worker; only their client-side
            # completion is synchronized so the engine cleans up a full batch.
            with (
                patch.object(parse_job, "apply_async", incompatible_submission),
                patch.object(backend, "execute", synchronized_failure),
            ):
                try:
                    async for _ in engine.parse_stream(batch):
                        raise AssertionError("incompatible batch job unexpectedly succeeded")
                except ValueError as error:
                    if "schema version" not in str(error):
                        raise
                else:
                    raise AssertionError("batch did not propagate the worker failure")
            gc.collect()
            await asyncio.sleep(0)
            if rejected != 2 or unhandled:
                raise AssertionError(
                    f"batch cleanup lost failures: rejected={rejected}, unhandled={unhandled}"
                )
            outcomes = [
                event.name
                for event in sink.events
                if event.name in {"ParseFailed", "ParseCancelled"}
            ]
            if len(outcomes) != 2 or "ParseFailed" not in outcomes:
                raise AssertionError(f"engine did not observe both remote parses: {outcomes}")
            request = ParseRequest(parser=parser, source="database timeout")
            if await engine.parse(request) != await ParseEngine().parse(request):
                raise AssertionError("backend could not recover after a failed batch")
    finally:
        loop.set_exception_handler(previous_handler)
    print(
        "Celery batch cleanup verified: 2 real worker failures propagated/consumed, "
        "0 unhandled task exceptions, subsequent remote job succeeded",
        flush=True,
    )


async def verify() -> None:
    print(f"Celery runtime: {celery.__version__}", flush=True)
    await main()
    context = ParseContext(
        source_id="materialization.txt",
        correlation_id="celery-materialization",
        partition_id="mixed-0",
        source_offset=23,
    )
    async with CeleryExecutionBackend() as backend:
        result = await ParseEngine(backend=backend).parse(
            ParseRequest(parser=mixed_parser(), source=MIXED_SOURCE, context=context)
        )
    verify_materialization(mixed_parser(), MIXED_SOURCE, context, result)
    print("Celery remote mixed-content materialization verified", flush=True)
    await verify_batch_failure_cleanup()


if __name__ == "__main__":
    asyncio.run(verify())
