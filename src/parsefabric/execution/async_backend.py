"""Asyncio execution backend."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from parsefabric.execution.base import ExecutionBackend, run_request

if TYPE_CHECKING:
    from parsefabric.models import ParseResult
    from parsefabric.requests import ParseRequest


class AsyncExecutionBackend(ExecutionBackend):
    """Await parsers directly on the current event loop; the engine's default.

    Use it for parsers whose `Parser.parse` awaits I/O or does light work.
    Cancellation and timeouts interrupt the parse at its next ``await``.
    Parsers that block or burn CPU belong on `ThreadExecutionBackend` or
    `ProcessExecutionBackend`.
    """

    @override
    async def execute(self, request: ParseRequest) -> ParseResult:
        return await run_request(request)

    @override
    async def shutdown(self) -> None:
        """Do nothing: the backend owns no resources."""
