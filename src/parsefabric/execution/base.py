"""Backend-neutral execution contract."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from parsefabric.models import ParseResult
    from parsefabric.requests import ParseRequest


async def run_request(request: ParseRequest) -> ParseResult:
    """Run the parser of ``request`` on its source and context.

    Backends call this wherever the work runs: inline, in a worker thread, in
    a worker process or on a remote worker that received the request.

    Args:
        request: The parse to run.

    Returns:
        The parser's unmodified result.
    """
    return await request.parser.parse(request.source, context=request.context)


class ExecutionBackend(ABC):
    """Where the `ParseEngine` runs each parse: the event loop, threads, processes or a cluster.

    The engine hands every `ParseRequest` to its backend's `execute` and
    owns everything around it: lifecycle events, timeouts, error handling,
    concurrency limits and provenance. A backend only decides where
    `run_request` runs. Backends are asynchronous context managers that
    release their resources on exit; the application owns their lifetime.

    To run parses elsewhere, such as on a task queue, subclass it and
    implement `execute` and `shutdown`.

    Cancelling an `execute` call stops waiting for it. Work already running
    in a thread or a process cannot be interrupted and runs to completion.
    """

    @abstractmethod
    async def execute(self, request: ParseRequest) -> ParseResult:
        """Run one parse and return the parser's result.

        Args:
            request: The parse to run.

        Returns:
            The parser's result.

        Raises:
            Exception: Whatever the parser raises, or a backend failure.
        """

    @abstractmethod
    async def shutdown(self) -> None:
        """Release resources owned by this backend; idempotent."""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.shutdown()
