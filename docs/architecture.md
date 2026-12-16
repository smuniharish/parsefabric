# Architecture

ParseFabric is a small set of composable layers: parsers turn input into
events with evidence, the engine takes one request object per operation and
completes the evidence, execution backends decide where each parse runs,
aggregation stores events losslessly, and an optional provenance recorder
keeps the lineage of every parse. Each layer depends only on the contracts of the layers below it.

This overview describes public responsibilities, integration boundaries and
extension points. Detailed implementation choices can change; the source
code and the project's published history are public.

<figure class="diagram" markdown="span">
  ![Parse requests name a parser, a source and a context; the parse engine applies its timeout and concurrency limits and hands each request to backend.execute on an asyncio, thread, process, executor or cluster backend; results become lossless evidence aggregates that can be serialized, materialized or summarized; the engine sends lifecycle events to observability sinks and one provenance record per parse to an optional recorder.](assets/diagrams/architecture.png){ width="724" }
  <figcaption>The main components and how data flows between them.</figcaption>
</figure>

## Components

| Component | Responsibility |
| --- | --- |
| Models | Immutable, validated events, evidence, contexts and results |
| Patterns | Named, prioritized rules that recognize a value and produce an event |
| Parsers | Turn one input into a result and declare their capabilities |
| Built-in parsers | Application and timestamped logs, JSON, tracebacks, command output and mixed content |
| Requests | Frozen, validated [engine inputs](reference/requests.md) for parsing, aggregation, materialization, and storage |
| Engine | Validates requests, bounds concurrency, applies timeouts, hands every parse to its backend, completes evidence, tolerates failures on request, and reports lifecycle events and provenance |
| Aggregation | Groups events into checksummed evidence and rebuilds events |
| Codecs | Encode and decode whole aggregate documents through the engine's storage requests |
| Execution | `ExecutionBackend.execute(request)` runs one parse on the event loop, threads, processes, any executor or custom infrastructure |
| Partitioning | Splits large line-oriented documents into independent partitions |
| Observability | Lifecycle events and sinks for OpenTelemetry and structlog |
| Provenance | One `ProvenanceRecord` per parse, handed to an application-owned `ProvenanceRecorder` such as the agxai adapter |
| Registry | Names parsers and discovers installed parser plugins |
| Summarization | Language-model reports over aggregates, with every claim checked |

## Design principles

**Evidence first.** Every event records its source, line, byte span, pattern
and parser version, so any finding can be traced back to the exact input that
produced it.

**Lossless by default.** Every parser aggregates with the lossless
`EvidenceAggregator` unless it chooses another, and every aggregate carries a
checksum. Materializing either returns exactly the original events or raises
`IntegrityError`.

**Strict boundaries.** Results and aggregates use versioned JSON formats with
exact field sets. Decoding rejects unknown fields, duplicate keys, non-finite
numbers and inconsistent counts instead of guessing. The engine rejects an
incorrect request type before calling an execution or storage component.

**Explicit capabilities.** Parsers declare whether they are deterministic,
parallel-safe, stateful or partitionable, and orchestration code checks those
declarations before it schedules concurrent or partitioned work.

**Asynchronous core, pluggable execution.** Parsing is `async` throughout.
Parsers do not know where they run: the engine owns concurrency, timeouts
and events, and hands each `ParseRequest` to `backend.execute`, so the same
parser produces the same results on every backend.

**No hidden global state.** There is no global registry, and ParseFabric never
configures logging, telemetry export, a model provider or a provenance store.
Applications own those decisions.

**Provenance at a boundary.** The core defines `ProvenanceRecorder` and never
imports a provenance system. Adapters such as `AgxaiProvenanceRecorder` live
behind optional extras, and everything downstream of them, such as stores,
exporters and plugins, is configured by the application.

**Language models are optional and checked.** The core parsers are
deterministic. Model-backed parsing and summaries are opt-in, see only the
data you give them, and never return unchecked claims as checked.

## Extension points

Every replaceable component is an abstract base class with a default
implementation, passed in through a constructor. See
[Extending ParseFabric](extending/index.md) for the rules every extension
follows and the contract checks that verify it.

| Extend | By subclassing or using |
| --- | --- |
| Line formats | [`Pattern`](extending/patterns.md) and `DeterministicParser` |
| Other formats | [`Parser` or `SemanticParser`](extending/parsers.md) |
| Mixed documents | Routes and fence routes on `MixedContentParser` |
| How events are grouped | [`Aggregator`](extending/aggregators.md) |
| How aggregates and JSON are encoded | [`AggregateCodec` and `JSONCodec`](extending/codecs.md) |
| How large documents are split | [`Partitioner`](extending/partitioners.md) |
| Where work runs | [`ExecutionBackend`](extending/execution-backends.md) |
| Where telemetry goes | [`ObservabilitySink`](extending/observability-sinks.md) |
| Where lineage goes | [`ProvenanceRecorder`](extending/provenance-recorders.md) |
| Which model writes summaries | [`LanguageModel`](extending/language-models.md) |
| How tokens are counted | [`Tokenizer`](extending/tokenizers.md) |
| How code is recognized | [`CodeDetector`](extending/code-detectors.md) |
| How command output is parsed | [`CommandOutputBackend`](extending/command-output-backends.md) |
| How parsers are named and found | [`ParserRegistry`](extending/registries.md) and the `parsefabric.parsers` entry-point group |

## Learn more

| Topic | Page |
| --- | --- |
| The parse flow and evidence | [Parsing and evidence](guide/parsing.md) |
| How mixed documents are classified | [Mixed content](guide/mixed-content.md) |
| How aggregates are built and verified | [Aggregation and storage](guide/aggregation.md) |
| Streaming, backends and partitioning | [Streaming and execution](guide/execution.md) |
| Provenance records and agxai | [Provenance](guide/provenance.md) |
| The summary review process | [Evidence summaries](guide/summaries.md) |
