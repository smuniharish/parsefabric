"""Process pool execution backend."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

from parsefabric.execution._executor import ExecutorBackend, validated_workers


class ProcessExecutionBackend(ExecutorBackend):
    """Run CPU-bound parsers in an owned, spawn-based process pool.

    Every `ParseRequest` is pickled once in the caller and unpickled in a
    worker, so its parser, source and context must be picklable and the
    parser class importable by the worker; the built-in parsers are. A
    request that cannot be pickled raises `ExecutionError`. Parsers holding
    live resources, such as network clients or language models, belong on
    `AsyncExecutionBackend` or `ThreadExecutionBackend`.

    Workers are started with the ``spawn`` method on every platform, so they
    never inherit the parent's threads or locks. Cancelling or timing out a
    parse stops waiting for it and drops it if it has not started; a parse
    already running in a worker runs to completion. A process pool is not a
    security sandbox.

    Args:
        max_workers: Number of processes; defaults to the standard library's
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
            ProcessPoolExecutor(
                max_workers=validated_workers(max_workers),
                mp_context=get_context("spawn"),
            ),
            shutdown_timeout=shutdown_timeout,
        )
