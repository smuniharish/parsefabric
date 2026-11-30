"""Execution on any `concurrent.futures.Executor`, shared by the pool backends."""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import pickle
import threading
from concurrent.futures import Executor, ThreadPoolExecutor
from functools import partial
from typing import TYPE_CHECKING, Any, override

from parsefabric._validation import validated_timeout
from parsefabric.errors import ExecutionError
from parsefabric.execution.base import ExecutionBackend, run_request

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from parsefabric.models import ParseResult
    from parsefabric.requests import ParseRequest


class _WorkerLoops:
    """One reusable event loop per worker thread, closed when the backend shuts down.

    A pickled instance, such as one sent to a worker process, is restored as
    the worker process's own registry, which is closed when that process exits.
    """

    def __init__(self) -> None:
        self._local = threading.local()
        self._lock = threading.Lock()
        self._runners: list[asyncio.Runner] = []

    def run(self, coroutine: Coroutine[Any, Any, ParseResult]) -> ParseResult:
        runner: asyncio.Runner | None = getattr(self._local, "runner", None)
        if runner is None:
            runner = asyncio.Runner()
            self._local.runner = runner
            with self._lock:
                self._runners.append(runner)
        return runner.run(coroutine, context=contextvars.copy_context())

    def close(self) -> None:
        with self._lock:
            runners, self._runners = self._runners, []
        for runner in runners:
            runner.close()

    def __reduce__(self) -> tuple[Callable[[], _WorkerLoops], tuple[()]]:
        return _process_loops, ()


_PROCESS_LOOPS: _WorkerLoops | None = None


def _process_loops() -> _WorkerLoops:
    global _PROCESS_LOOPS
    if _PROCESS_LOOPS is None:
        _PROCESS_LOOPS = _WorkerLoops()
        atexit.register(_PROCESS_LOOPS.close)
    return _PROCESS_LOOPS


def _run_in_worker(loops: _WorkerLoops, request: ParseRequest) -> ParseResult:
    return loops.run(run_request(request))


def _run_pickled(loops: _WorkerLoops, payload: bytes) -> ParseResult:
    return loops.run(run_request(pickle.loads(payload)))  # noqa: S301 - payload pickled by the parent


def validated_workers(max_workers: object) -> int | None:
    """Return ``max_workers`` if it is ``None`` or a positive integer."""
    if max_workers is not None and (type(max_workers) is not int or max_workers < 1):
        raise ValueError("max_workers must be a positive integer or None")
    return max_workers


class ExecutorBackend(ExecutionBackend):
    """Run parses on a `concurrent.futures.Executor` that the backend owns.

    Use it to plug in any executor, such as a distributed or custom pool;
    `ThreadExecutionBackend` and `ProcessExecutionBackend` are built on it.
    Each parse runs on an event loop that every worker thread creates once
    and reuses.

    A `ThreadPoolExecutor` receives the request itself, and the caller's
    context variables are visible in the worker. Every other executor
    receives the request pickled once by the backend, so the parser, source
    and context must be picklable; a request that is not raises
    `ExecutionError` before anything is submitted.

    `shutdown` cancels queued work, waits for running work and closes the
    worker event loops.

    Args:
        executor: Executor that runs the work; the backend takes ownership.
        shutdown_timeout: Seconds `shutdown` waits for running work;
            ``None`` waits until it finishes.

    Raises:
        TypeError: If ``executor`` is not a `concurrent.futures.Executor`.
        ValueError: If ``shutdown_timeout`` is not a positive finite number
            or ``None``.
    """

    def __init__(self, executor: Executor, *, shutdown_timeout: float | None = None) -> None:
        if not isinstance(executor, Executor):
            raise TypeError("executor must be a concurrent.futures.Executor")
        self._executor = executor
        self._threaded = isinstance(executor, ThreadPoolExecutor)
        self._shutdown_timeout = validated_timeout("shutdown_timeout", shutdown_timeout)
        self._loops = _WorkerLoops()
        self._closed = False

    @property
    def closed(self) -> bool:
        """Whether `shutdown` has been called."""
        return self._closed

    @override
    async def execute(self, request: ParseRequest) -> ParseResult:
        """Run the parse on the executor and return its result.

        Raises:
            RuntimeError: If the backend is shut down.
            ExecutionError: If the executor needs a pickled request and the
                request cannot be pickled.
            Exception: Whatever the parser raises.
        """
        if self._closed:
            raise RuntimeError("execution backend is shut down")
        loop = asyncio.get_running_loop()
        if self._threaded:
            context = contextvars.copy_context()
            call = partial(_run_in_worker, self._loops, request)
            future = loop.run_in_executor(self._executor, context.run, call)
        else:
            try:
                payload = pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL)
            except Exception as error:
                raise ExecutionError(
                    f"parse request for parser {request.parser.name!r} cannot be pickled; "
                    "use a picklable parser, source and context, or a thread backend"
                ) from error
            future = loop.run_in_executor(self._executor, _run_pickled, self._loops, payload)
        # Cancelling this await also cancels the executor future if it has not started.
        return await future

    def _shutdown(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._loops.close()

    @override
    async def shutdown(self) -> None:
        """Cancel queued work, wait for running work and close worker loops; idempotent.

        Raises:
            TimeoutError: If running work outlasts ``shutdown_timeout``. The
                executor keeps shutting down in the background.
        """
        if self._closed:
            return
        self._closed = True
        try:
            async with asyncio.timeout(self._shutdown_timeout):
                await asyncio.shield(asyncio.to_thread(self._shutdown))
        except TimeoutError:
            raise TimeoutError(
                f"execution backend did not shut down within {self._shutdown_timeout} seconds"
            ) from None
