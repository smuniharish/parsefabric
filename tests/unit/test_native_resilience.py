"""Cancellation, worker loss, and aborted streams retain explicit ownership."""

import asyncio
import gc
import threading
from collections.abc import AsyncIterator, Iterator
from concurrent.futures.process import BrokenProcessPool

import pytest

from parsefabric import ParseContext, ParsedEvent, ParserCapabilities, ParseResult
from parsefabric.engine import ParseEngine
from parsefabric.execution import ProcessExecutionBackend, ThreadExecutionBackend
from parsefabric.parser import DeterministicParser, Parser
from parsefabric.requests import BatchParseRequest, ParseInput, ParseRequest
from tests.support.parsers import WhereParser


async def _values() -> AsyncIterator[ParseInput]:
    for value in ("first", "second", "third"):
        yield ParseInput(value)


class _FailingParser(DeterministicParser):
    def __init__(self) -> None:
        super().__init__([], name="fails")

    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        raise ValueError(f"expected failure: {source}")


@pytest.mark.parametrize("async_input", [False, True])
async def test_parallel_parse_observes_every_completed_failure_on_abort(
    async_input: bool,
) -> None:
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    unhandled: list[str] = []
    loop.set_exception_handler(lambda _, context: unhandled.append(str(context.get("message"))))
    try:
        source = _values() if async_input else [ParseInput(value) for value in ("a", "b", "c")]

        async def drain() -> None:
            request = BatchParseRequest(parser=_FailingParser(), inputs=source, max_concurrency=3)
            async for _ in ParseEngine().parse_stream(request):
                pytest.fail("failed parser yielded success")

        with pytest.raises(ValueError, match="expected failure"):
            await drain()
        await asyncio.sleep(0)
        gc.collect()
        await asyncio.sleep(0)
        assert not unhandled
    finally:
        loop.set_exception_handler(previous)


async def test_input_iteration_failure_cancels_scheduled_parses() -> None:
    def failing_input() -> Iterator[ParseInput]:
        yield ParseInput("sleep:10")
        raise RuntimeError("input iterator failed")

    engine = ParseEngine()
    request = BatchParseRequest(parser=WhereParser(), inputs=failing_input(), max_concurrency=3)
    with pytest.raises(RuntimeError, match="iterator failed"):
        await engine.parse_batch(request)
    assert (await engine.parse(ParseRequest(parser=WhereParser(), source="x"))).events


class _GatedParser(Parser):
    def __init__(self) -> None:
        self.started, self.release, self.completed = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )

    @property
    def name(self) -> str:
        return "gated"

    @property
    def version(self) -> str:
        return "1"

    @property
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities()

    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        if source == "quick":
            return ParseResult(events=(ParsedEvent("quick"),))
        self.started.set()
        if not self.release.wait(timeout=5):
            raise TimeoutError("test did not release worker")
        self.completed.set()
        return ParseResult()


async def test_thread_cancellation_does_not_claim_to_stop_running_work() -> None:
    parser = _GatedParser()
    backend = ThreadExecutionBackend(max_workers=1)
    task = asyncio.create_task(backend.execute(ParseRequest(parser=parser, source="slow")))
    try:
        assert await asyncio.to_thread(parser.started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not parser.completed.is_set()
        parser.release.set()
        assert await asyncio.to_thread(parser.completed.wait, 5)
        quick = await backend.execute(ParseRequest(parser=parser, source="quick"))
        assert quick.events[0].event_type == "quick"
    finally:
        parser.release.set()
        await backend.shutdown()
        await asyncio.gather(task, return_exceptions=True)
    await backend.shutdown()
    with pytest.raises(RuntimeError, match="shut down"):
        await backend.execute(ParseRequest(parser=parser, source="quick"))


async def test_real_process_loss_breaks_pool_explicitly_and_new_pool_recovers() -> None:
    backend = ProcessExecutionBackend(max_workers=1)
    try:
        async with asyncio.timeout(15):
            with pytest.raises(BrokenProcessPool):
                await backend.execute(ParseRequest(parser=WhereParser(), source="exit"))
            with pytest.raises(BrokenProcessPool):
                await backend.execute(ParseRequest(parser=WhereParser(), source="x"))
    finally:
        await backend.shutdown()
    async with ProcessExecutionBackend(max_workers=1) as replacement:
        async with asyncio.timeout(15):
            result = await replacement.execute(ParseRequest(parser=WhereParser(), source="x"))
            assert result.events[0].attributes["source"] == "x"


@pytest.mark.parametrize("backend_type", [ThreadExecutionBackend, ProcessExecutionBackend])
async def test_engine_timeout_leaves_the_pool_usable(
    backend_type: type[ThreadExecutionBackend] | type[ProcessExecutionBackend],
) -> None:
    async with backend_type(max_workers=1) as backend:
        engine = ParseEngine(backend=backend, timeout=0.01)
        with pytest.raises(TimeoutError):
            await engine.parse(ParseRequest(parser=WhereParser(), source="block:0.05"))
        relaxed = ParseEngine(backend=backend)
        result = await relaxed.parse(ParseRequest(parser=WhereParser(), source="x"))
        assert result.events[0].attributes["source"] == "x"
