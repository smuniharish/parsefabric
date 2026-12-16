"""ParseFabric: composable parsers with traceable, losslessly aggregated evidence.

The package root exports the engine, its request objects, the result
models, the parser contracts, aggregation types, the provenance and
language-model contracts and errors.
Built-in parsers live in `parsefabric.builtins`, patterns in
`parsefabric.patterns`, execution backends in `parsefabric.execution`,
lifecycle sinks in `parsefabric.observability`, partitioners in
`parsefabric.partitioning`, summaries in `parsefabric.summarization` and
framework and provenance adapters in `parsefabric.integrations`.
"""

from importlib.metadata import version

from parsefabric._json import MAX_JSON_DEPTH
from parsefabric.aggregation import (
    Aggregate,
    Aggregator,
    EvidenceAggregate,
    EvidenceAggregator,
    EvidenceEntry,
    EvidenceGroup,
    RoutingAggregator,
)
from parsefabric.capabilities import ParserCapabilities
from parsefabric.codecs import AggregateCodec, EvidenceCodec, JSONCodec, StrictJSONCodec
from parsefabric.compression import CompressionMetrics, measure_compression
from parsefabric.engine import ParseEngine
from parsefabric.errors import (
    CapabilityError,
    ConfigurationError,
    DuplicateParserError,
    ExecutionError,
    IntegrityError,
    ParseError,
    ParseFabricError,
    ParseIssue,
    ProvenanceError,
    RegistryError,
    SerializationError,
    SummaryValidationError,
)
from parsefabric.llm import ChatMessage, LanguageModel
from parsefabric.models import (
    Evidence,
    ParseContext,
    ParsedEvent,
    ParseResult,
    PatternStatistic,
)
from parsefabric.parser import DeterministicParser, Parser, SemanticParser
from parsefabric.provenance import ProvenanceRecord, ProvenanceRecorder
from parsefabric.requests import (
    AggregateRequest,
    BatchParseRequest,
    DeserializeRequest,
    MaterializeRequest,
    MergeRequest,
    ParseInput,
    ParseRequest,
    SerializeRequest,
)

__version__ = version("parsefabric")

__all__ = [
    "MAX_JSON_DEPTH",
    "Aggregate",
    "AggregateCodec",
    "AggregateRequest",
    "Aggregator",
    "BatchParseRequest",
    "CapabilityError",
    "ChatMessage",
    "CompressionMetrics",
    "ConfigurationError",
    "DeserializeRequest",
    "DeterministicParser",
    "DuplicateParserError",
    "Evidence",
    "EvidenceAggregate",
    "EvidenceAggregator",
    "EvidenceCodec",
    "EvidenceEntry",
    "EvidenceGroup",
    "ExecutionError",
    "IntegrityError",
    "JSONCodec",
    "LanguageModel",
    "MaterializeRequest",
    "MergeRequest",
    "ParseContext",
    "ParseEngine",
    "ParseError",
    "ParseFabricError",
    "ParseInput",
    "ParseIssue",
    "ParseRequest",
    "ParseResult",
    "ParsedEvent",
    "Parser",
    "ParserCapabilities",
    "PatternStatistic",
    "ProvenanceError",
    "ProvenanceRecord",
    "ProvenanceRecorder",
    "RegistryError",
    "RoutingAggregator",
    "SemanticParser",
    "SerializationError",
    "SerializeRequest",
    "StrictJSONCodec",
    "SummaryValidationError",
    "__version__",
    "measure_compression",
]
