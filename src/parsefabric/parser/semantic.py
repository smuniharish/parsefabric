"""Provider-neutral semantic parser abstraction."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, override

from parsefabric.capabilities import ParserCapabilities
from parsefabric.llm import LanguageModel
from parsefabric.parser.base import AggregateT_co, Parser, validated_identity

if TYPE_CHECKING:
    from parsefabric.models import ParseContext, ParseResult


class SemanticParser(Parser[AggregateT_co]):
    """Base class for parsers that interpret input with application-supplied logic.

    A semantic parser typically awaits I/O while parsing, such as a language
    model or another service. ParseFabric does not bundle or select a
    provider: inject any `LanguageModel` as ``model`` and call it from
    `parse`. Capabilities default to aggregatable only: output is not assumed
    to be deterministic or safe to parse concurrently, so the default
    aggregator retains every event instead of re-parsing the source.

    Args:
        name: Non-empty parser name.
        version: Non-empty parser version.
        model: Optional model the parser interprets input with.

    Raises:
        TypeError: If ``model`` is not a `LanguageModel`.
        ValueError: If ``name`` or ``version`` is empty or not a string.
    """

    def __init__(
        self, *, name: str, version: str = "1", model: LanguageModel | None = None
    ) -> None:
        self._name, self._version = validated_identity(name, version)
        if model is not None and not isinstance(model, LanguageModel):
            raise TypeError("model must be a LanguageModel")
        self._model = model

    @property
    @override
    def name(self) -> str:
        return self._name

    @property
    @override
    def version(self) -> str:
        return self._version

    @property
    @override
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(aggregatable=True)

    @property
    def model(self) -> LanguageModel | None:
        """The injected language model, if any."""
        return self._model

    @abstractmethod
    @override
    async def parse(
        self,
        source: object,
        *,
        context: ParseContext | None = None,
    ) -> ParseResult:
        """Parse one input into a structured result."""
