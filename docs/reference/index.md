# API reference

The API reference is generated from the docstrings in the source code, so it
always matches the installed version. Every module listed here is public and
covered by the [versioning policy](../development/contributing.md#versioning).
Modules and names that start with an underscore are internal and can change
without notice.

## Modules

| Module | Contents |
| --- | --- |
| [`parsefabric.engine`](engine.md) | `ParseEngine`: parse, stream, batch, aggregate, merge and materialize |
| [`parsefabric.requests`](requests.md) | `ParseRequest`, `ParseInput`, `BatchParseRequest`, `AggregateRequest`, `MergeRequest`, `MaterializeRequest` |
| [`parsefabric.models`](models.md) | `ParsedEvent`, `Evidence`, `ParseContext`, `ParseResult`, `PatternStatistic` |
| [`parsefabric.parser`](parser.md) | `Parser`, `DeterministicParser`, `SemanticParser` |
| [`parsefabric.capabilities`](capabilities.md) | `ParserCapabilities` |
| [`parsefabric.patterns`](patterns.md) | `RegexPattern`, `ExactPattern`, `PredicatePattern`, `StructuredPattern` |
| [`parsefabric.builtins`](builtins.md) | Built-in parsers and `CodeDetector` |
| [`parsefabric.aggregation`](aggregation.md) | Lossless evidence aggregates, the wire format and statistical counting |
| [`parsefabric.execution`](execution.md) | `ExecutionBackend`, `ExecutorBackend` and the asyncio, thread and process backends |
| [`parsefabric.partitioning`](partitioning.md) | `LinePartitioner` and `Partition` |
| [`parsefabric.observability`](observability.md) | Lifecycle events and observability sinks |
| [`parsefabric.provenance`](provenance.md) | `ProvenanceRecord` and `ProvenanceRecorder` |
| [`parsefabric.codecs`](codecs.md) | `AggregateCodec`, `EvidenceCodec`, `JSONCodec` and `StrictJSONCodec` |
| [`parsefabric.serialization`](serialization.md) | JSON and NDJSON encoding of parse results |
| [`parsefabric.compression`](compression.md) | Compression and token-savings metrics |
| [`parsefabric.registry`](registry.md) | `ParserRegistry` and plugin discovery |
| [`parsefabric.llm`](llm.md) | `LanguageModel` and `ChatMessage` |
| [`parsefabric.summarization`](summarization.md) | `EvidenceSummarizer` for language-model reports |
| [`parsefabric.integrations.langchain`](integrations.md) | LangChain models, tools and LangGraph nodes (the `langchain` extra) |
| [`parsefabric.integrations.agxai`](agxai.md) | `AgxaiProvenanceRecorder` (the `agxai` extra) |
| [`parsefabric.testing`](testing.md) | Contract checks for your own implementations of every extension point |
| [`parsefabric.errors`](errors.md) | Exceptions and `ParseIssue` |

## The `parsefabric` namespace

The most common names are re-exported from the package root, so most
applications only need `from parsefabric import ...`:

| Area | Names |
| --- | --- |
| Engine | `ParseEngine` |
| Requests | `ParseRequest`, `ParseInput`, `BatchParseRequest`, `AggregateRequest`, `MergeRequest`, `MaterializeRequest` |
| Models | `ParsedEvent`, `Evidence`, `ParseContext`, `ParseResult`, `PatternStatistic` |
| Parsers | `Parser`, `DeterministicParser`, `SemanticParser`, `ParserCapabilities` |
| Aggregation | `Aggregate`, `Aggregator`, `EvidenceAggregate`, `EvidenceAggregator`, `EvidenceEntry`, `EvidenceGroup`, `RoutingAggregator` |
| Codecs | `AggregateCodec`, `EvidenceCodec`, `JSONCodec`, `StrictJSONCodec` |
| Provenance | `ProvenanceRecord`, `ProvenanceRecorder` |
| Compression | `CompressionMetrics`, `measure_compression` |
| Language models | `LanguageModel`, `ChatMessage` |
| Errors | `ParseFabricError`, `ParseError`, `ConfigurationError`, `CapabilityError`, `ExecutionError`, `ProvenanceError`, `IntegrityError`, `SerializationError`, `RegistryError`, `DuplicateParserError`, `SummaryValidationError`, `ParseIssue` |
| Constants | `MAX_JSON_DEPTH`, `__version__` |

Built-in parsers live in `parsefabric.builtins`, patterns in
`parsefabric.patterns`, and execution backends in `parsefabric.execution`.
