"""Module-level parsers shared by tests; importable, so process workers can unpickle them."""

from __future__ import annotations

import asyncio
import contextvars
import os
import threading
import time

from parsefabric.capabilities import ParserCapabilities
from parsefabric.models import ParseContext, ParsedEvent, ParseResult
from parsefabric.parser import Parser

REQUEST_ID: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="none")
"""Context variable `WhereParser` reports, to observe context propagation."""


class WhereParser(Parser):
    """Parallel-safe parser reporting where it ran.

    The source selects the behavior: ``"fail"`` raises `ValueError`,
    ``"exit"`` terminates the worker process,
    ``"sleep:<seconds>"`` awaits, ``"block:<seconds>"`` blocks the thread and
    anything else returns at once. Every result holds one event carrying the
    source, the process, thread and event loop that ran it and `REQUEST_ID`.
    """

    @property
    def name(self) -> str:
        return "where"

    @property
    def version(self) -> str:
        return "1"

    @property
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(parallel_safe=True, aggregatable=True)

    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        text = str(source)
        if text == "fail":
            raise ValueError("where failure")
        if text == "exit":
            os._exit(17)
        kind, _, delay = text.partition(":")
        if kind == "sleep":
            await asyncio.sleep(float(delay))
        elif kind == "block":
            time.sleep(float(delay))  # noqa: ASYNC251 - deliberately blocks the worker
        event = ParsedEvent(
            "where",
            {
                "source": text,
                "pid": os.getpid(),
                "thread": threading.get_ident(),
                "loop": id(asyncio.get_running_loop()),
                "request_id": REQUEST_ID.get(),
            },
        )
        return ParseResult(
            events=(self._with_parser_evidence(event, context),),
            parser_name=self.name,
            parser_version=self.version,
        )


class StatefulSequenceParser(Parser):
    """Stateful parser whose order-sensitive capabilities block partitioning."""

    def __init__(self) -> None:
        self._previous: str | None = None

    @property
    def name(self) -> str:
        return "stateful-sequence"

    @property
    def version(self) -> str:
        return "1"

    @property
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(
            deterministic=True,
            stateful=True,
            requires_order=True,
        )

    async def parse(
        self,
        source: object,
        *,
        context: ParseContext | None = None,
    ) -> ParseResult:
        if not isinstance(source, str):
            raise TypeError("stateful sequence parser accepts only str")
        event = self._with_parser_evidence(
            ParsedEvent(
                event_type="sequence_item",
                attributes={"value": source, "previous": self._previous},
            ),
            context,
        )
        self._previous = source
        return ParseResult(
            events=(event,),
            parser_name=self.name,
            parser_version=self.version,
            correlation_id=context.correlation_id if context else None,
        )
