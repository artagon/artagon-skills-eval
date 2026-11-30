---
name: dspy-fundamentals
description: "Build or modernize DSPy programs with typed signatures, modules, and LM configuration. Use for learning DSPy, replacing hard-coded prompts, or saving/loading programs."
license: MIT (intertwine/dspy-agent-skills, Copyright 2026 Bryan Young)
allowed-tools: Read Write Glob Grep
metadata:
  version: "1.2.0"
  dspy-compatibility: "3.5.0"
---

# DSPy Fundamentals

## Goal

Build idiomatic DSPy 3.x programs using typed signatures, composable modules, and multi-provider LM configuration.

## When to Use

- Starting a new DSPy project
- Refactoring f-string / hard-coded prompt code into DSPy
- Configuring LMs across providers
- Designing typed I/O contracts with `dspy.Signature`
- Saving and loading trained programs

## When NOT to Use

- Optimizing an existing program → use `dspy-miprov2-optimizer` or `dspy-gepa-reflective`
- Building a RAG pipeline → use `dspy-rag-pipeline`
- Debugging failures → use `dspy-debugging-observability`

## Related Skills

- Evaluating programs: `dspy-evaluation-suite`
- Composing modules: `dspy-advanced-module-composition`
- Custom module design: `dspy-custom-module-design`

---

## 1. Predictor Types

DSPy 3.5.0 provides four core built-in predictor types (`dspy.ProgramOfThought` and `dspy.CodeAct` were removed in 3.5.0; use `dspy.ReAct` with a sandboxed `dspy.PythonInterpreter` / `dspy.InterpreterPool` tool or `dspy.RLM` for code execution). Choose based on task complexity and reasoning requirements.

| Predictor | When to Use |
|-----------|-------------|
| `dspy.Predict` | Simple I/O tasks with no reasoning needed; classification, extraction, translation |
| `dspy.ChainOfThought` | Tasks that benefit from step-by-step reasoning before the answer; math, logic, multi-hop QA |
| `dspy.ReAct` | Tool-using agents that interleave reasoning and actions (search, sandboxed Python, API calls) |
| `dspy.RLM` | Inputs too large for a single context window; recursive reasoning over 100k+ token datasets |

### dspy.Predict

```python
import dspy

classify = dspy.Predict("text -> sentiment: Literal['positive', 'negative', 'neutral']")
result = classify(text="I love this product!")
print(result.sentiment)  # "positive"
```

### dspy.ChainOfThought

```python
cot = dspy.ChainOfThought("question -> answer")
result = cot(question="If a train travels 60 mph for 2.5 hours, how far does it go?")
print(result.reasoning)  # step-by-step explanation
print(result.answer)     # "150 miles"
```

### dspy.ReAct

```python
def search(query: str) -> list[str]:
    """Search a knowledge base."""
    ...

agent = dspy.ReAct("question -> answer", tools=[search])
result = agent(question="What is the population of Tokyo?")
```

### dspy.RLM

```python
# For inputs > single context window — see dspy-rlm-module skill
rlm = dspy.RLM(
    "data: str -> summary: str",
    max_iters=5,
    max_llm_calls=20
)
```

---

## 2. Signatures: Typed I/O Contracts

A `dspy.Signature` defines the input and output fields with descriptions and types.

### Inline String Syntax

```python
# Simple: "inputs -> outputs"
predict = dspy.Predict("question: str -> answer: str")

# With field type hints
summarize = dspy.Predict("document: str -> summary: str, key_points: list[str]")
```

### Class-Based Signature (preferred for production)

```python
class SentimentAnalysis(dspy.Signature):
    """Analyze the sentiment of customer feedback and identify key themes."""

    text: str = dspy.InputField(desc="Raw customer feedback text")
    sentiment: Literal["positive", "negative", "neutral"] = dspy.OutputField(
        desc="Overall sentiment classification"
    )
    themes: list[str] = dspy.OutputField(
        desc="Key themes mentioned (max 5)"
    )
    confidence: float = dspy.OutputField(
        desc="Confidence score between 0.0 and 1.0"
    )

analyzer = dspy.Predict(SentimentAnalysis)
result = analyzer(text="The product is great but shipping was slow.")
print(result.sentiment, result.themes, result.confidence)
```

### InputField and OutputField

```python
class QASignature(dspy.Signature):
    """Answer questions using the provided context."""

    context: str = dspy.InputField(desc="Relevant background information")
    question: str = dspy.InputField(desc="The question to answer")
    answer: str = dspy.OutputField(desc="Concise answer (1-2 sentences)")
    citations: list[str] = dspy.OutputField(
        desc="Quoted phrases from context supporting the answer"
    )
```

**Docstring as instruction**: The class docstring becomes the task instruction sent to the LM. Write it as a clear imperative sentence.

---

## 3. Modules: dspy.Module Subclassing

All custom programs extend `dspy.Module`. The `forward()` method defines the computation graph.

```python
class RAGAnswerer(dspy.Module):
    def __init__(self, num_docs: int = 3):
        self.retrieve = dspy.Retrieve(k=num_docs)
        self.generate = dspy.ChainOfThought("context, question -> answer")

    def forward(self, question: str):
        docs = self.retrieve(question=question)
        context = "\n".join(docs.passages)
        return self.generate(context=context, question=question)
```

### forward() Contract

- `forward()` MUST accept the same field names as the signature's input fields
- `forward()` MUST return a `dspy.Prediction` object (or the result of a predictor call, which is a `dspy.Prediction`)
- Sub-predictors are assigned as instance attributes in `__init__()` — this registers them for optimization

```python
class MultiHopQA(dspy.Module):
    def __init__(self):
        self.hop1 = dspy.ChainOfThought("question -> search_query")
        self.hop2 = dspy.ChainOfThought("question, context -> answer")

    def forward(self, question: str):
        query = self.hop1(question=question).search_query
        context = search(query)
        return self.hop2(question=question, context=context)
```

---

## 4. LM Configuration

### Provider Prefixes

```python
import dspy

# OpenAI
lm = dspy.LM("openai/gpt-4o")
lm = dspy.LM("openai/gpt-4o-mini", temperature=0.7, max_tokens=2048)

# Anthropic
lm = dspy.LM("anthropic/claude-opus-4-7")
lm = dspy.LM("anthropic/claude-sonnet-4-6")

# Azure OpenAI
lm = dspy.LM("azure/gpt-4o", api_base="https://your-resource.openai.azure.com/")

# Google Vertex AI
lm = dspy.LM("vertex_ai/gemini-2.0-flash")

# AWS Bedrock
lm = dspy.LM("bedrock/anthropic.claude-opus-4-7-20251001-v1:0")

# Ollama (local)
lm = dspy.LM("ollama/llama3.2", api_base="http://localhost:11434")
```

### Custom LM Engines (DSPy 3.5+)

For a backend that is not an HTTP provider (an agent CLI, a local subprocess), implement the `Engine` / `AsyncEngine` protocol from `dspy.clients.engines.base` (`Engine` requires `complete(request) -> Response` only; streaming is split into `StreamingEngine` / `AsyncStreamingEngine`) and pass it to `dspy.LM(..., engine=...)`. The engine owns its connection, so `dspy.LM(engine=...)` refuses `api_key`, `api_base`, `timeout`, and other client settings; give them to the engine's constructor. `BaseLM.forward()` / `aforward()` and `lm(messages=...)` are **removed** in DSPy 3.5.0.

```python
import dspy
from dspy.clients.engines.base import Engine
from dspy.lm15 import Message, Request, Response, Usage

class MyCliEngine(Engine):
    def complete(self, request: Request) -> Response:
        text = run_cli(system=request.system, prompt=request.messages[-1].text)
        return Response(
            id=None, model=request.model,
            message=Message.assistant(text),
            finish_reason="stop", usage=Usage(),  # Usage(): not reported, not zero
        )

lm = dspy.LM("my-cli", engine=MyCliEngine(), cache=False, num_retries=0)
```

An agent CLI behind an engine keeps its own tools and can still run commands and change files; prompt instructions are not a sandbox. Disable tools (`--tools ""`), pass prompts over stdin (never argv), scrub metered API keys, and run inside an OS-level sandbox when isolation matters.

### Global Configuration

```python
dspy.configure(
    lm=dspy.LM("openai/gpt-4o-mini"),
    track_usage=True,       # track token usage across calls
    async_max_workers=8     # parallel async calls
)
```

### Context-Scoped Configuration

In DSPy 3.5.0, `dspy.adapters.utils._get_adapter()` defaults to `XMLAdapter(use_native_function_calling=True)` when `adapter` is unset. Pass `adapter=` explicitly inside `dspy.context(...)` whenever your prompts or custom engines expect `ChatAdapter` or `JSONAdapter`:

```python
# Override LM and pin adapter safely per request without changing global config
with dspy.context(lm=dspy.LM("anthropic/claude-haiku-4-5-20251001"), adapter=dspy.ChatAdapter()):
    result = my_program(question="fast question")
```

---

## 5. Typed Outputs via Pydantic

For complex structured outputs, annotate output fields with Pydantic models:

```python
from pydantic import BaseModel

class ExtractedEntities(BaseModel):
    people: list[str]
    organizations: list[str]
    locations: list[str]
    dates: list[str]

class EntityExtractor(dspy.Signature):
    """Extract named entities from the text."""
    text: str = dspy.InputField()
    entities: ExtractedEntities = dspy.OutputField()

extractor = dspy.Predict(EntityExtractor)
result = extractor(text="Apple CEO Tim Cook met with EU regulators in Brussels on Monday.")
print(result.entities.people)        # ["Tim Cook"]
print(result.entities.organizations) # ["Apple", "EU"]
print(result.entities.locations)     # ["Brussels"]
```

---

## 6. Save and Load

Two modes depending on whether you need to share the program or just its learned state:

### Mode 1: State-Only JSON (default — share parameters, not code)

```python
# Save learned parameters only (instructions, demos)
program.save("my_program.json", save_program=False)

# Load — requires the module class to be importable
loaded = MyProgram()
loaded.load("my_program.json")
```

### Mode 2: Full Program Directory (portable — includes source code)

```python
# Save everything: parameters + serialized source
program.save("my_program_dir/", save_program=True)

# Load without needing the original class definition (allow_pickle=True required for trusted files)
loaded = dspy.load("my_program_dir/", allow_pickle=True)
```

Use `save_program=True` when deploying to environments where the source class may not be available. Use `save_program=False` when the module definition is version-controlled alongside the weights.

---

## 7. Anti-Patterns

These patterns produce code that DSPy cannot optimize or that silently degrades quality.

| Anti-Pattern | Problem | Fix |
|---|---|---|
| **Hard-coded f-string prompts** | LM calls bypass DSPy graph; optimizer cannot improve them | Replace with `dspy.Predict(signature)` calls |
| **`dspy.OpenAI(...)` constructor** | Deprecated since 3.0; replaced by `dspy.LM("openai/...")` | Use `dspy.LM("openai/model-name")` |
| **`dspy.TypedPredictor`** | Deprecated; replaced by native typed `dspy.Predict(Signature)` | Use `dspy.Predict(TypedSignature)` |
| **Untyped outputs** | Outputs returned as raw strings; no structural validation | Annotate output fields with Python types or Pydantic models |
| **Non-serializable module state** | `__init__` stores Python objects (database handles, lambdas) that cannot be JSON-serialized | Store only DSPy sub-predictors and primitive config in `__init__`; initialize connections in `forward()` or `setup()` |
| **Calling LM directly in `forward()`** | Bypasses DSPy tracing; optimizer cannot see or improve these calls | Wrap all LM calls in `dspy.Predict` or other predictor types |
| **Modifying `self.predict.demos` manually** | Bypasses DSPy's demo management; causes undefined behavior during optimization | Let the optimizer manage demos; read them only for inspection |
| **Returning raw strings from `forward()`** | Breaks optimizer tracing contract | Always return the result of a predictor call (a `dspy.Prediction`) |
| **Using `dspy.settings.configure()` (legacy)** | Deprecated API; silently ignored in 3.x | Use `dspy.configure()` |
| **Sharing one `dspy.LM` instance across threads without thread-safe config** | Race conditions on temperature/kwargs | Create one `dspy.LM` per thread or use `dspy.context` scoping |
| **Subclassing `BaseLM` and implementing `forward()`** | Removed in DSPy 3.5.0 | Implement `dspy.clients.engines.base.Engine` (`complete(Request) -> Response`) and pass to `dspy.LM(engine=...)` |
| **OpenAI-style `lm(messages=[...])` dictionary calls** | Removed in DSPy 3.5.0 (raises `TypeError`) | Use `lm(Request(...))` or string convenience calls `lm("prompt")` |

---

## 8. Production Example

```python
import dspy
from pydantic import BaseModel
from typing import Literal

dspy.configure(lm=dspy.LM("openai/gpt-4o-mini"), track_usage=True)


class ArticleSummary(BaseModel):
    headline: str
    key_points: list[str]
    sentiment: Literal["positive", "negative", "neutral"]
    word_count_estimate: int


class SummarizeArticle(dspy.Signature):
    """Summarize a news article extracting the headline, key points, sentiment, and estimated word count."""

    article: str = dspy.InputField(desc="Full article text")
    summary: ArticleSummary = dspy.OutputField(desc="Structured article summary")


class ArticleSummarizer(dspy.Module):
    def __init__(self):
        self.summarize = dspy.ChainOfThought(SummarizeArticle)

    def forward(self, article: str):
        return self.summarize(article=article)


summarizer = ArticleSummarizer()
result = summarizer(article="...")
print(result.summary.headline)
print(result.summary.key_points)

# Save state after optimization
summarizer.save("summarizer.json", save_program=False)

# Reload
loaded = ArticleSummarizer()
loaded.load("summarizer.json")
```

---

## Sources

Ported and adapted from [intertwine/dspy-agent-skills](https://github.com/intertwine/dspy-agent-skills) (MIT, Copyright 2026 Bryan Young). Updated to DSPy 3.5.0 patterns (`Engine`/`StreamingEngine` split, explicit `adapter=` in `dspy.context`, serialization security, and removal of `BaseLM.forward`, `ProgramOfThought`, and `CodeAct`).
