import asyncio
import os
import pickle
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from typing import cast, override

import pytest

from parsefabric import ExecutionError, ParseContext, ParseResult
from parsefabric.capabilities import ParserCapabilities
from parsefabric.engine import ParseEngine
from parsefabric.errors import ParseFabricError
from parsefabric.execution import (
    AsyncExecutionBackend,
    ExecutionBackend,
    ExecutorBackend,
    ProcessExecutionBackend,
    ThreadExecutionBackend,
    run_request,
)
from parsefabric.execution._executor import _process_loops, _WorkerLoops
from parsefabric.models import ParsedEvent
from parsefabric.observability import LifecycleEvent, ObservabilitySink
from parsefabric.parser import Parser
from parsefabric.requests import BatchParseRequest, ParseInput, ParseRequest
from parsefabric.testing import check_execution_backend
from tests.support.parsers import REQUEST_ID, WhereParser


class RecordingSink(ObservabilitySink):
    def __init__(self) -> None:
        self.events: list[LifecycleEvent] = []

    async def emit(self, event: LifecycleEvent) -> None:
        self.events.append(event)

    @property
    def names(self) -> list[str]:
        return [event.name for event in self.events]


class RecordingBackend(ExecutionBackend):
    """Custom backend that records every request and runs parallel-safe parsers inline."""

    def __init__(self) -> None:
        self.requests: list[ParseRequest] = []
        self.shutdowns = 0

    async def execute(self, request: ParseRequest) -> ParseResult:
        request.parser.capabilities.require_parallel_safe()
        self.requests.append(request)
        return await run_request(request)

    async def shutdown(self) -> None:
        self.shutdowns += 1


class GatedParser(Parser):
    """Parser blocking its worker thread until released; records the sources it ran."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.started = threading.Event()
        self.ran: list[object] = []

    @property
    def name(self) -> str:
        return "gated"

    @property
    def version(self) -> str:
        return "1"

    @property
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(parallel_safe=True)

    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        self.ran.append(source)
        self.started.set()
        self.release.wait(5)
        return ParseResult(events=(ParsedEvent("gated", {"source": str(source)}),))


class PickleRoundTripExecutor(Executor):
    """Custom executor that pickles each call and runs it on a fresh thread."""

    def __init__(self) -> None:
        self.submitted = 0
        self.shutdown_calls: list[tuple[bool, bool]] = []

    @override
    def submit[**P, T](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> Future[T]:
        self.submitted += 1
        future: Future[T] = Future()
        payload = pickle.dumps((fn, args, kwargs))

        def run() -> None:
            function, arguments, keywords = pickle.loads(payload)
            try:
                future.set_result(function(*arguments, **keywords))
            except Exception as error:
                future.set_exception(error)

        threading.Thread(target=run).start()
        return future

    @override
    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self.shutdown_calls.append((wait, cancel_futures))


def _request(source: object = "x", context: ParseContext | None = None) -> ParseRequest:
    return ParseRequest(parser=WhereParser(), source=source, context=context)


async def test_async_backend_awaits_the_parser_on_the_current_loop() -> None:
    request = _request(context=ParseContext(source_id="a.log"))
    async with AsyncExecutionBackend() as backend:
        result = await backend.execute(request)
    attributes = result.events[0].attributes
    assert attributes["loop"] == id(asyncio.get_running_loop())
    assert attributes["thread"] == threading.get_ident()
    assert result.events[0].evidence.source_id == "a.log"


async def test_thread_backend_runs_in_a_worker_thread_with_the_callers_context() -> None:
    backend = ThreadExecutionBackend(max_workers=1)
    token = REQUEST_ID.set("first")
    try:
        first = (await backend.execute(_request())).events[0].attributes
        REQUEST_ID.set("second")
        second = (await backend.execute(_request())).events[0].attributes
    finally:
        REQUEST_ID.reset(token)
        await backend.shutdown()
    assert first["thread"] != threading.get_ident()
    assert first["loop"] != id(asyncio.get_running_loop())
    assert (first["request_id"], second["request_id"]) == ("first", "second")
    assert first["loop"] == second["loop"]


async def test_worker_loops_are_closed_on_shutdown() -> None:
    loops: list[asyncio.AbstractEventLoop] = []

    class LoopParser(WhereParser):
        async def parse(
            self, source: object, *, context: ParseContext | None = None
        ) -> ParseResult:
            loops.append(asyncio.get_running_loop())
            return ParseResult()

    backend = ThreadExecutionBackend(max_workers=1)
    await backend.execute(ParseRequest(parser=LoopParser(), source="x"))
    assert not loops[0].is_closed()
    await backend.shutdown()
    assert loops[0].is_closed()
    assert backend.closed


async def test_process_backend_runs_requests_in_a_reused_worker_process() -> None:
    async with ProcessExecutionBackend(max_workers=1) as backend:
        first = (await backend.execute(_request("a"))).events[0].attributes
        second = (await backend.execute(_request("b"))).events[0].attributes
        with pytest.raises(ValueError, match=r"^where failure$"):
            await backend.execute(_request("fail"))
    assert first["pid"] != os.getpid()
    assert (first["pid"], first["loop"]) == (second["pid"], second["loop"])
    assert (first["source"], second["source"]) == ("a", "b")


async def test_process_backend_rejects_an_unpicklable_request_before_submitting() -> None:
    class LocalParser(WhereParser):
        pass

    async with ProcessExecutionBackend(max_workers=1) as backend:
        with pytest.raises(ExecutionError, match="cannot be pickled") as caught:
            await backend.execute(ParseRequest(parser=LocalParser(), source="x"))
    assert isinstance(caught.value, ParseFabricError)
    assert caught.value.__cause__ is not None


async def test_executor_backend_pickles_requests_for_a_custom_executor() -> None:
    executor = PickleRoundTripExecutor()
    backend = ExecutorBackend(executor)
    result = await backend.execute(_request("custom", ParseContext(source_id="c.log")))
    with pytest.raises(ValueError, match="where failure"):
        await backend.execute(_request("fail"))
    await backend.shutdown()
    await backend.shutdown()
    assert result.events[0].attributes["source"] == "custom"
    assert result.events[0].evidence.source_id == "c.log"
    assert executor.submitted == 2
    assert executor.shutdown_calls == [(True, True)]


async def test_executor_backend_passes_requests_directly_to_a_thread_pool() -> None:
    parser = GatedParser()
    parser.release.set()

    def unpicklable() -> None:
        pass

    async with ExecutorBackend(ThreadPoolExecutor(max_workers=1)) as backend:
        result = await backend.execute(ParseRequest(parser=parser, source=unpicklable))
    assert result.events[0].event_type == "gated"
    assert parser.ran == [unpicklable]


def test_executor_backend_requires_an_executor() -> None:
    with pytest.raises(TypeError, match=r"concurrent\.futures\.Executor"):
        # pyrefly: ignore[bad-argument-type]
        ExecutorBackend(object())


async def test_a_shut_down_backend_rejects_work() -> None:
    backend = ThreadExecutionBackend()
    await backend.shutdown()
    with pytest.raises(RuntimeError, match="shut down"):
        await backend.execute(_request())


async def test_cancelling_a_queued_parse_drops_it_before_it_runs() -> None:
    parser = GatedParser()
    backend = ThreadExecutionBackend(max_workers=1)
    running = asyncio.create_task(backend.execute(ParseRequest(parser=parser, source="running")))
    await asyncio.to_thread(parser.started.wait, 5)
    queued = asyncio.create_task(backend.execute(ParseRequest(parser=parser, source="queued")))
    await asyncio.sleep(0.01)
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    parser.release.set()
    assert (await running).events[0].attributes["source"] == "running"
    await backend.shutdown()
    assert parser.ran == ["running"]


async def test_shutdown_timeout_bounds_waiting_for_running_work() -> None:
    parser = GatedParser()
    backend = ThreadExecutionBackend(max_workers=1, shutdown_timeout=0.05)
    running = asyncio.create_task(backend.execute(ParseRequest(parser=parser, source="x")))
    await asyncio.to_thread(parser.started.wait, 5)
    with pytest.raises(TimeoutError, match=r"did not shut down within 0\.05 seconds"):
        await backend.shutdown()
    parser.release.set()
    assert (await running).events[0].event_type == "gated"
    await backend.shutdown()
    assert backend.closed


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), True, "1"])
def test_shutdown_timeout_must_be_positive_and_finite(timeout: object) -> None:
    with pytest.raises(ValueError, match="shutdown_timeout"):
        # pyrefly: ignore[bad-argument-type]
        ThreadExecutionBackend(shutdown_timeout=timeout)
    with pytest.raises(ValueError, match="shutdown_timeout"):
        # pyrefly: ignore[bad-argument-type]
        ProcessExecutionBackend(shutdown_timeout=timeout)


@pytest.mark.parametrize("workers", [0, -1, True, 1.5])
def test_max_workers_must_be_a_positive_integer(workers: object) -> None:
    with pytest.raises(ValueError, match="max_workers"):
        # pyrefly: ignore[bad-argument-type]
        ThreadExecutionBackend(max_workers=workers)
    with pytest.raises(ValueError, match="max_workers"):
        # pyrefly: ignore[bad-argument-type]
        ProcessExecutionBackend(max_workers=workers)


def test_pickled_worker_loops_resolve_to_the_process_registry() -> None:
    restored = pickle.loads(pickle.dumps(_WorkerLoops()))
    assert restored is _process_loops() is _process_loops()


@pytest.mark.parametrize(
    "make_backend",
    [
        AsyncExecutionBackend,
        lambda: ThreadExecutionBackend(max_workers=2),
        lambda: ProcessExecutionBackend(max_workers=2),
        lambda: ExecutorBackend(ThreadPoolExecutor(max_workers=2)),
        lambda: ExecutorBackend(PickleRoundTripExecutor()),
        RecordingBackend,
    ],
    ids=["async", "thread", "process", "executor-threads", "executor-custom", "custom"],
)
async def test_backends_pass_the_execution_contract(
    make_backend: Callable[[], ExecutionBackend],
) -> None:
    await check_execution_backend(make_backend())


# Engine delegation, ordering, back pressure and cancellation.


class TrackingParser(Parser):
    """Async parser that sleeps ``source`` seconds and tracks concurrency and cancellation."""

    def __init__(self) -> None:
        self.active = 0
        self.peak = 0
        self.cancelled = 0
        self.both_active = asyncio.Event()

    @property
    def name(self) -> str:
        return "tracking"

    @property
    def version(self) -> str:
        return "1"

    @property
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(parallel_safe=True)

    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        assert isinstance(source, int | float)
        self.active += 1
        self.peak = max(self.peak, self.active)
        if self.active == 2:
            self.both_active.set()
        try:
            await asyncio.sleep(source)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.active -= 1
        return ParseResult(events=(ParsedEvent("slept", {"delay": source}),))


def _delays(result: ParseResult) -> object:
    return result.events[0].attributes["delay"]


@pytest.mark.parametrize(
    ("argument", "value"),
    [("backend", object()), ("sink", object()), ("codec", object()), ("provenance", object())],
)
def test_engine_rejects_misconfigured_components(argument: str, value: object) -> None:
    with pytest.raises(TypeError, match=argument):
        ParseEngine(**{argument: value})  # pyrefly: ignore[bad-argument-type]


def test_engine_validates_policy_arguments() -> None:
    with pytest.raises(TypeError, match="strict_provenance"):
        # pyrefly: ignore[bad-argument-type]
        ParseEngine(strict_provenance="yes")
    with pytest.raises(ValueError, match="timeout"):
        ParseEngine(timeout=0)


def test_engine_exposes_its_configuration() -> None:
    backend = RecordingBackend()
    sink = RecordingSink()
    engine = ParseEngine(backend=backend, sink=sink)
    assert engine.backend is backend
    assert engine.sink is sink
    assert engine.provenance is None
    assert type(ParseEngine().backend) is AsyncExecutionBackend


async def test_engine_rejects_operations_without_a_request() -> None:
    engine = ParseEngine()
    with pytest.raises(TypeError, match="request must be a ParseRequest"):
        # pyrefly: ignore[bad-argument-type]
        await engine.parse(WhereParser())
    with pytest.raises(TypeError, match="request must be a BatchParseRequest"):
        # pyrefly: ignore[bad-argument-type]
        await engine.parse_batch(_request())
    with pytest.raises(TypeError, match="request must be a BatchParseRequest"):
        # pyrefly: ignore[bad-argument-type]
        await anext(engine.parse_stream(_request()))


async def test_engine_delegates_every_parse_to_its_backend() -> None:
    backend = RecordingBackend()
    engine = ParseEngine(backend=backend)
    request = _request("one", ParseContext(source_id="one.log"))
    result = await engine.parse(request)
    batch = await engine.parse_batch(
        BatchParseRequest(parser=WhereParser(), inputs=[ParseInput("two"), ParseInput("three")])
    )
    assert backend.requests[0] is request
    assert [item.source for item in backend.requests] == ["one", "two", "three"]
    assert result.events[0].evidence.source_id == "one.log"
    assert [item.events[0].attributes["source"] for item in batch] == ["two", "three"]
    assert backend.shutdowns == 0


async def test_engine_timeout_raises_and_becomes_an_issue_when_continuing() -> None:
    sink = RecordingSink()
    engine = ParseEngine(sink=sink, timeout=0.01)
    with pytest.raises(TimeoutError):
        await engine.parse(ParseRequest(parser=TrackingParser(), source=5))
    assert sink.names[-1] == "ParseFailed"
    assert sink.events[-1].attributes["error_type"] == "TimeoutError"
    (result,) = await engine.parse_batch(
        BatchParseRequest(
            parser=TrackingParser(),
            inputs=[ParseInput(5, ParseContext(source_id="slow.log"))],
            continue_on_error=True,
        )
    )
    (issue,) = result.errors
    assert (issue.error_type, issue.source_id, issue.input_index) == (
        "TimeoutError",
        "slow.log",
        0,
    )


async def test_engine_rejects_a_result_that_is_not_a_parse_result() -> None:
    class WrongResult(WhereParser):
        async def parse(
            self, source: object, *, context: ParseContext | None = None
        ) -> ParseResult:
            return "not a result"  # pyrefly: ignore[bad-return]

    with pytest.raises(TypeError, match="returned str, expected a ParseResult"):
        await ParseEngine().parse(ParseRequest(parser=WrongResult(), source="x"))


async def test_sequential_stream_yields_results_in_input_order() -> None:
    inputs = [ParseInput(0.03), ParseInput(0.0), ParseInput(0.01)]
    parser = TrackingParser()
    stream = ParseEngine().parse_stream(BatchParseRequest(parser=parser, inputs=inputs))
    assert [_delays(result) async for result in stream] == [0.03, 0.0, 0.01]
    assert parser.peak == 1


async def test_batch_accepts_an_async_iterable_that_is_not_a_generator() -> None:
    class Inputs:
        async def __aiter__(self) -> AsyncIterator[ParseInput]:
            yield ParseInput("first")
            yield ParseInput("second")

    results = await ParseEngine().parse_batch(
        BatchParseRequest(parser=WhereParser(), inputs=Inputs())
    )
    assert [result.events[0].attributes["source"] for result in results] == ["first", "second"]


async def test_concurrent_stream_yields_completion_order_and_batch_input_order() -> None:
    def request() -> BatchParseRequest:
        return BatchParseRequest(
            parser=TrackingParser(),
            inputs=[ParseInput(0.2), ParseInput(0.1), ParseInput(0.0)],
            max_concurrency=3,
        )

    engine = ParseEngine()
    assert [_delays(result) async for result in engine.parse_stream(request())] == [
        0.0,
        0.1,
        0.2,
    ]
    assert [_delays(result) for result in await engine.parse_batch(request())] == [0.2, 0.1, 0.0]


async def test_stream_reads_inputs_only_when_there_is_room() -> None:
    parser = TrackingParser()
    pulled = 0

    async def inputs() -> AsyncIterator[ParseInput]:
        nonlocal pulled
        for _ in range(12):
            pulled += 1
            yield ParseInput(0.002)

    received = 0
    request = BatchParseRequest(parser=parser, inputs=inputs(), max_concurrency=3)
    async for _ in ParseEngine().parse_stream(request):
        received += 1
        assert pulled - received <= 3
        await asyncio.sleep(0.005)
    assert (received, parser.peak) == (12, 3)


async def test_closing_a_stream_early_cancels_outstanding_parses() -> None:
    sink = RecordingSink()
    parser = TrackingParser()

    async def inputs() -> AsyncIterator[ParseInput]:
        yield ParseInput(0.0)
        for _ in range(5):
            yield ParseInput(10)

    stream = cast(
        "AsyncGenerator[ParseResult]",
        ParseEngine(sink=sink).parse_stream(
            BatchParseRequest(parser=parser, inputs=inputs(), max_concurrency=3)
        ),
    )
    first = await anext(stream)
    await stream.aclose()
    assert _delays(first) == 0.0
    assert parser.cancelled == 2
    assert parser.active == 0
    assert sink.names.count("ParseCancelled") == 2


async def test_closing_a_stream_early_closes_async_generator_inputs() -> None:
    closed: list[bool] = []

    async def inputs() -> AsyncIterator[ParseInput]:
        try:
            for _ in range(5):
                yield ParseInput(0.0)
        finally:
            closed.append(True)

    stream = cast(
        "AsyncGenerator[ParseResult]",
        ParseEngine().parse_stream(BatchParseRequest(parser=TrackingParser(), inputs=inputs())),
    )
    await anext(stream)
    await stream.aclose()
    assert closed == [True]


async def test_cancelling_a_concurrent_stream_cancels_in_flight_parses() -> None:
    sink = RecordingSink()
    parser = TrackingParser()
    request = BatchParseRequest(
        parser=parser, inputs=[ParseInput(10), ParseInput(10)], max_concurrency=2
    )

    async def consume() -> list[ParseResult]:
        return [result async for result in ParseEngine(sink=sink).parse_stream(request)]

    task = asyncio.create_task(consume())
    async with asyncio.timeout(5):
        await parser.both_active.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert parser.cancelled == 2
    assert sink.names.count("ParseCancelled") == 3


async def test_stream_rejects_inputs_that_are_not_parse_inputs() -> None:
    request = BatchParseRequest(parser=WhereParser(), inputs=["raw"])  # pyrefly: ignore
    with pytest.raises(TypeError, match="batch inputs must be ParseInput items"):
        await ParseEngine().parse_batch(request)


async def test_stream_stops_at_the_first_failure_unless_continuing() -> None:
    def request(*, continue_on_error: bool) -> BatchParseRequest:
        return BatchParseRequest(
            parser=WhereParser(),
            inputs=[ParseInput("a"), ParseInput("fail"), ParseInput("c")],
            continue_on_error=continue_on_error,
        )

    engine = ParseEngine()
    with pytest.raises(ValueError, match="where failure"):
        await engine.parse_batch(request(continue_on_error=False))
    results = await engine.parse_batch(request(continue_on_error=True))
    assert [len(result.events) for result in results] == [1, 0, 1]
    assert results[1].errors[0].input_index == 1
