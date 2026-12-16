# Evidence summaries

`EvidenceSummarizer` turns evidence aggregates into a natural-language report.
It checks evidence references and structured occurrence counts, and the model
reviews claim wording. The model never sees the raw input: it reads facts
derived from the aggregates, each with an identifier, counts and line positions.

<figure class="diagram" markdown="span">
  ![Evidence aggregates and an application-configured language model feed the summarizer, which returns an evidence-checked report or a validation error.](../assets/diagrams/summarization.png){ width="506" }
  <figcaption>Summaries are checked against the supplied evidence.</figcaption>
</figure>

## How a summary is produced

Aggregates are reviewed in batches using the configured model. Citations and
quantities in claims are checked against the supplied evidence, and the model
also critiques the report. If review cannot produce a checked report within
the configured limits, `SummaryValidationError` is raised instead of
returning unchecked text. Counts and line positions in the report come from
the evidence, and the report starts with an inventory of recorded severities.
For batched reports, each review distinguishes the current section's severity
counts from the whole-input inventory; other sections' findings are not
required in the current section. The critic sees citable records, not
formatting-only fence delimiters.

## Connect a model

`EvidenceSummarizer` talks to models through the `LanguageModel` ABC. A
model receives a sequence of `ChatMessage` objects, each with a `role` of
`"system"`, `"user"` or `"assistant"` and its `content`, and returns the
reply text. Subclass it to connect any provider:

```python
from collections.abc import Sequence

from parsefabric import ChatMessage, LanguageModel


class EchoModel(LanguageModel):
    """Replies with the last message; replace the body with a provider call."""

    async def complete(self, messages: Sequence[ChatMessage]) -> str:
        return messages[-1].content


print(EchoModel().name)
```

```text
EchoModel
```

`name` defaults to the class name and appears in error messages; override it
to identify the provider and model. ParseFabric never imports a provider
SDK, so the core package has no model dependencies.

[Language models](../extending/language-models.md) shows a model on the
official `openai` client and how to check a model with
`check_language_model`.

Any LangChain chat model works through
[`LangChainLanguageModel`](../integrations/langchain.md#language-models) from the
`langchain` extra.

## Summarize aggregates

<!-- docs-test: skip -->
```python
import asyncio
from pathlib import Path

from openai import AsyncOpenAI

from parsefabric import AggregateRequest, ParseContext, ParseEngine, ParseRequest
from parsefabric.builtins import ApplicationLogParser
from parsefabric.summarization import EvidenceSummarizer


async def summarize(source: str) -> None:
    engine = ParseEngine()
    parser = ApplicationLogParser()
    context = ParseContext(source_id="checkout.log")
    result = await engine.parse(ParseRequest(parser=parser, source=source, context=context))
    aggregates = await engine.aggregate(AggregateRequest(parser=parser, events=result.events))

    async with AsyncOpenAI() as client:
        summarizer = EvidenceSummarizer(
            OpenAIModel(client, "gpt-5-mini"),
            task="Which failures happened, how often, and on which lines?",
            timeout=60,
        )
        summary = await summarizer.summarize(aggregates)
    print(summary.text)
    print(
        f"{summary.aggregates} aggregates, {summary.batches} batches, {summary.calls} model calls"
    )


asyncio.run(summarize(Path("checkout.log").read_text(encoding="utf-8")))
```

`summarize` returns an `EvidenceSummary` with the report `text` and the
number of `aggregates`, `batches` and model `calls`. To attach the report to
a parse result instead, use `summarize_result(result, aggregates=aggregates)`, which
returns a copy of the result with the report in `llm_result`.

## Options

| Argument | Default | Meaning |
| --- | --- | --- |
| `task` | Summarize the most important errors and warnings, how often each occurred, and on which lines | The question the report answers |
| `max_aggregates` | 10 | Most aggregates sent to the model in one call; at least 2 |
| `max_concurrency` | `None` (two concurrent batches) | Most batches reviewed at once. Set a positive integer to override the default. |
| `max_revisions` | 2 | Most repair rounds per batch |
| `timeout` | `None` | Seconds allowed for each model call; `None` waits indefinitely |

Smaller batches keep each model call focused but need more calls. A batch
that passes on the first attempt takes two calls: one draft and one critique.

When one batch fails, outstanding review work is cancelled and the failure is
raised. Malformed critique output is retried separately from the revision
budget and can also cause `SummaryValidationError`.

## Model lifecycle

ParseFabric never opens or closes your model's resources. Create a client
inside the event loop that uses it and close it when you are done, as the
`async with AsyncOpenAI()` block above does. An application that calls
`asyncio.run` more than once, such as a Streamlit app on each rerun, should
create one client per run; the OpenAI-compatible example's `open_model()`
shows the pattern. Configure API keys through environment variables, never
in code.

The runnable examples read their configuration from environment variables:

| Example | Variables |
| --- | --- |
| [`llm_summary_openai_compatible.py`](https://github.com/smuniharish/parsefabric/blob/main/examples/llm_summary_openai_compatible.py) | `PARSEFABRIC_LLM_API_KEY`, and optionally `PARSEFABRIC_LLM_BASE_URL` and `PARSEFABRIC_LLM_MODEL` |
| [`llm_summary.py`](https://github.com/smuniharish/parsefabric/blob/main/examples/llm_summary.py) | `PARSEFABRIC_LLM_MODEL`, a LangChain `init_chat_model` identifier, plus the provider's API key variable |
| [`semantic_llm.py`](https://github.com/smuniharish/parsefabric/blob/main/examples/semantic_llm.py) | The same as the OpenAI-compatible example; a `SemanticParser` asks the model to interpret text, then the result is summarized |

The semantic example allows four repair rounds for its multi-record
interpretation; it still fails explicitly if review cannot approve the result.

## What the checks guarantee

- Every claim in the report cites facts that exist in the supplied evidence.
- Each claim's structured occurrence count matches its primary evidence.
  Numeric values written as digits in claim text must appear in its primary
  or context evidence.
- Rendered counts and line positions come from the supplied facts.
- A batch that cannot be repaired within `max_revisions` raises
  `SummaryValidationError` instead of returning unchecked text.

The model's critique judges whether claims faithfully describe the facts,
but it is a model judgment, not independent verification; it can miss
unsupported interpretations or reject a valid draft. The report covers
only the evidence you supply: a statement that no errors were recorded refers
to severity-labeled errors and warnings in those aggregates, not to every
possible problem. Review reports before acting on them in high-stakes
settings.
