"""Provenance: a durable record of which parser produced which events from which source.

The engine builds one `ProvenanceRecord` per completed or failed parse and
hands it to the `ProvenanceRecorder` configured on `ParseEngine`. Recording is disabled
unless a recorder is configured. The core defines only this boundary;
adapters such as `parsefabric.integrations.agxai` translate records into a
provenance system and own every choice of storage, export and transport.

Provenance is not observability: lifecycle events (`ObservabilitySink`)
describe operations for operators, while provenance records describe the
lineage of results.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from parsefabric._validation import validated_identifier

if TYPE_CHECKING:
    from datetime import datetime

    from parsefabric.models import ParseContext, ParseResult

__all__ = [
    "ProvenanceRecord",
    "ProvenanceRecorder",
]


@dataclass(frozen=True, slots=True)
class ProvenanceRecord:
    """The lineage of one parse: the parser, the input's context and the outcome.

    Exactly one of ``result`` and ``error`` is set. The source itself is
    never included, so recorders cannot leak raw input; events carry their
    `Evidence`, which locates them in the source.

    Attributes:
        parser_name: Name of the parser that ran.
        parser_version: Version of that parser.
        context: Context the input was parsed with.
        started_at: Timezone-aware time the parse started.
        completed_at: Timezone-aware time the parse ended.
        result: The enriched result of a successful parse.
        error: The exception of a failed parse, including a timeout.

    Raises:
        ValueError: If a parser identifier is invalid, both or neither of
            ``result`` and ``error`` are set, or a timestamp is not timezone-aware.
    """

    parser_name: str
    parser_version: str
    context: ParseContext | None
    started_at: datetime
    completed_at: datetime
    result: ParseResult | None = None
    error: Exception | None = None

    def __post_init__(self) -> None:
        validated_identifier("parser_name", self.parser_name)
        validated_identifier("parser_version", self.parser_version)
        if (self.result is None) == (self.error is None):
            raise ValueError("a provenance record needs exactly one of result and error")
        if self.started_at.utcoffset() is None or self.completed_at.utcoffset() is None:
            raise ValueError("provenance timestamps must be timezone-aware")

    @property
    def succeeded(self) -> bool:
        """Whether the parse returned a result."""
        return self.result is not None


class ProvenanceRecorder(ABC):
    """Application-owned destination for provenance records.

    Subclass it to write lineage anywhere: a provenance store, an audit log,
    a test recorder. Only `record` is required; override `flush` and `close`
    when the destination buffers records or holds connections. The engine
    awaits `record` after each completed or failed parse, so buffer or batch
    slow destinations. A cancelled parse produces no record.

    By default a failing recorder is logged on the ``parsefabric.provenance``
    logger and never changes the parse result; ``ParseEngine(...,
    strict_provenance=True)`` raises `ProvenanceError` instead.
    """

    @abstractmethod
    async def record(self, record: ProvenanceRecord) -> None:
        """Persist or forward one provenance record.

        Args:
            record: The lineage of one parse.
        """

    async def flush(self) -> None:  # noqa: B027 - optional hook, no-op by default
        """Deliver buffered records. The default does nothing."""

    async def close(self) -> None:  # noqa: B027 - optional hook, no-op by default
        """Flush and release resources. The default does nothing."""
