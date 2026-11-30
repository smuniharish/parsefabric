"""Thread pool execution backend."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from parsefabric.execution._executor import ExecutorBackend, validated_workers


class ThreadExecutionBackend(ExecutorBackend):
    """Run parsers that block, such as ones calling synchronous I/O, in an owned thread pool.

    Each parse runs on an event loop that every worker thread creates once
    and reuses, so the event loop of the caller is never blocked. Context
    variables of the caller are visible in the worker thread. Parsers that
    hold the GIL for CPU-bound work gain no parallelism here; use
    `ProcessExecutionBackend`. Cancelling or timing out a parse stops
    waiting for it but cannot interrupt a running thread.

    Args:
        max_workers: Number of threads; defaults to the standard library's
            choice.
        shutdown_timeout: Seconds `shutdown` waits for running work;
            ``None`` waits until it finishes.

    Raises:
        ValueError: If ``max_workers`` is not a positive integer or ``None``,
            or ``shutdown_timeout`` is not a positive finite number or ``None``.
    """

    def __init__(
        self,
        *,
        max_workers: int | None = None,
        shutdown_timeout: float | None = None,
    ) -> None:
        super().__init__(
            ThreadPoolExecutor(max_workers=validated_workers(max_workers)),
            shutdown_timeout=shutdown_timeout,
        )
