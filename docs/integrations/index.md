# Integrations

ParseFabric's core depends on no framework. Integrations connect it to the
tools around it:

| Page | Connects ParseFabric to |
| --- | --- |
| [LangChain and LangGraph](langchain.md) | LangChain chat models as `LanguageModel`s, parsers as agent tools and graph nodes; install the `langchain` extra |
| [agxai provenance](agxai.md) | agxai evidence, lineage and runs: one agxai evidence record per parse through `AgxaiProvenanceRecorder`; install the `agxai` extra |
| [Distributed runtimes](distributed-runtimes.md) | Celery, Apache Spark and Apache Flink, through custom `ExecutionBackend.execute` implementations and batch jobs |

For OpenTelemetry tracing, see [Observability](../guide/observability.md#export-traces).
