# Installation

## Requirements

ParseFabric supports **Python 3.12, 3.13, 3.14 and 3.15** on Linux, macOS and
Windows. It is a pure-Python package; its dependencies ship prebuilt wheels
for all three platforms.

## Install the package

=== "pip"

    ```bash
    pip install parsefabric
    ```

=== "uv"

    ```bash
    uv add parsefabric
    ```

Check the installation:

```bash
python -c "import parsefabric; print(parsefabric.__version__)"
```

## Optional extras

| Extra | Installs | Use it for |
| --- | --- | --- |
| `langchain` | `langchain-core` | [LangChain and LangGraph](../integrations/langchain.md): LangChain models for evidence summaries, parsers as agent tools and graph nodes |
| `agxai` | `agxai` | [agxai provenance](../integrations/agxai.md): record every parse as agxai evidence and lineage with `AgxaiProvenanceRecorder` |
| `all` | Every extra | Everything above |

```bash
pip install "parsefabric[langchain]"
pip install "parsefabric[agxai]"
pip install "parsefabric[all]"
```

[Evidence summaries](../guide/summaries.md) need no extra: they accept any
`LanguageModel`, so you can connect a provider's own SDK directly. Install
LangGraph yourself when you build graphs; the extra only needs
`langchain-core`.

## What gets installed

| Dependency | Why ParseFabric needs it |
| --- | --- |
| `jc` | Command-output parsers behind `CLIOutputParser` |
| `tree-sitter`, `tree-sitter-language-pack` | Grammar-based code detection in `MixedContentParser` |
| `opentelemetry-api` | The `OpenTelemetryObservabilitySink`; the API alone records nothing until you configure an SDK |
| `structlog` | The `LoggingObservabilitySink` |
| `pydantic` | Structured claims in `EvidenceSummarizer` |
| `typing-extensions` | Typing support used by the package |
| `langchain-core` | Only with the `langchain` extra: the LangChain and LangGraph adapters |
| `agxai` | Only with the `agxai` extra: the provenance adapter |

ParseFabric never configures logging, telemetry export, a model provider or
a provenance store for you; your application decides where data goes.

## Export telemetry

To export lifecycle events as traces, add the OpenTelemetry SDK and an
exporter, for example OTLP over HTTP:

```bash
pip install opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
```

See [Observability](../guide/observability.md) for a complete setup.

## Code-detection grammars

Code detection uses tree-sitter grammars from `tree-sitter-language-pack`.
Grammars that are not yet on disk are **downloaded by
`TreeSitterCodeDetector.prepare()`**, which runs in a worker thread before
the detector's first detection, and cached in a per-user directory. A failed
download is retried with backoff, and a corrupt cached grammar manifest is
discarded and fetched again. For offline or locked-down deployments,
download them ahead of time, for example while building a container image:

```bash
python -c "from tree_sitter_language_pack import pack_with_config; pack_with_config().prefetch(['python', 'javascript', 'typescript', 'java', 'go', 'rust', 'c', 'cpp', 'sql'])"
```

To choose the cache directory, set `TREE_SITTER_LANGUAGE_PACK_CACHE_DIR`
before prefetching and use the same setting when running ParseFabric.
To turn code detection off entirely, create the parser with
`MixedContentParser(code_detector=None)`.

## Install from source

To work on ParseFabric itself, clone the repository and install every
development dependency with [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/smuniharish/parsefabric.git
cd parsefabric
uv sync
```

See [Contributing](../development/contributing.md) for the full workflow.
