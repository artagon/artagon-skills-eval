---
name: dspy-debugging-observability
description: "Trace, debug, and monitor DSPy 3.5 programs with inspect_history, MLflow, local OTLP/DuckDB correlation, and BaseCallback hooks for dspy.lm15.Response and subscription engines."
allowed-tools: Read Write Glob Grep
metadata:
  version: "1.2.0"
  dspy-compatibility: "3.5.0"
---

# DSPy Debugging & Observability (`dspy==3.5.0`)

## Goal

Debug, trace, and monitor DSPy programs using built-in history inspection, MLflow / local OTLP tracing, DuckDB trace correlation, and `dspy==3.5.0`-safe `BaseCallback` hooks.

## When to Use

- Debugging unexpected outputs or adapter formatting issues
- Understanding multi-step module or optimizer execution flow
- Production monitoring (latency, token usage, errors) across API and subscription-CLI engines
- Correlating DSPy/GEPA runs with MLflow, Arize Phoenix (OTLP), or DuckDB trial stores

## Related Skills

- Optimize programs: `dspy-gepa-reflective`, `dspy-optimize-anything`, `dspy-miprov2-optimizer`
- Evaluate quality: `dspy-evaluation-suite`
- Build agents: `dspy-react-agent-builder`

## Inputs

| Input | Type | Description |
|-------|------|-------------|
| `program` | `dspy.Module` | Program to debug or monitor |
| `callback` | `BaseCallback` | Optional custom callback subclass of `dspy.utils.callback.BaseCallback` |

## Outputs

| Output | Type | Description |
|--------|------|-------------|
| `GLOBAL_HISTORY` | `list[dict]` | Raw execution trace from `dspy.clients.base_lm` |
| `metrics` | `dict` | Latency, token counts, reported-usage flags, and error counts from callbacks |

## Workflow

### Phase 1: Basic Inspection with `inspect_history()` & `lm.history`

```python
import dspy

lm = dspy.LM("openai/gpt-4o-mini")
dspy.configure(lm=lm, track_usage=True)

qa = dspy.ChainOfThought("question -> answer")
result = qa(question="What is the capital of France?")

# Print the last rendered prompt and completion
dspy.inspect_history(n=1)

# Access raw history programmatically (DSPy 3.5.0 adds a "request" key on lm.history entries)
from dspy.clients.base_lm import GLOBAL_HISTORY
for entry in GLOBAL_HISTORY[-1:]:
    print(f"Model: {entry['model']}")
    print(f"Usage: {entry.get('usage', {})}")  # OpenAI-style dict keys: prompt_tokens/completion_tokens/total_tokens
    print(f"LM usage via prediction: {result.get_lm_usage()}")
```

In long-running workers, bound memory by configuring `max_history_size` (default `10_000` on both `GLOBAL_HISTORY` / `MAX_HISTORY_SIZE` and per-owner `settings.max_history_size`).

### Phase 2: MLflow Tracing & GEPA Autologging

MLflow integration requires explicit setup before running or compiling modules:

```python
import dspy
import mlflow

# 1. Set local tracking URI and experiment
mlflow.set_tracking_uri("http://localhost:5000")
mlflow.set_experiment("DSPy")

# 2. Enable DSPy autologging
mlflow.dspy.autolog(
    log_traces=True,              # Log traces during inference
    log_traces_from_compile=True, # Disable on large compile runs if trace volume is high
    log_traces_from_eval=True,    # Log traces during dspy.Evaluate
    log_compiles=True,            # Log optimizer metadata
    log_evals=True,               # Log evaluation metrics
)

dspy.configure(lm=dspy.LM("openai/gpt-4o-mini"))

class GroundedQA(dspy.Module):
    def __init__(self, retriever):
        super().__init__()
        self.retriever = retriever
        self.generate = dspy.ChainOfThought("context, question -> answer")

    def forward(self, question: str) -> dspy.Prediction:
        context = self.retriever(question).passages
        return self.generate(context=context, question=question)

# For dspy.GEPA runs, also enable use_mlflow=True, track_stats=True, and log_dir:
# optimizer = dspy.GEPA(metric=gepa_metric, reflection_lm=refl_lm, auto="light",
#                       use_mlflow=True, track_stats=True, log_dir="./gepa_logs")
```

### Phase 3: Custom `BaseCallback` for `dspy==3.5.0` (`Response` vs `list[str]`)

**DSPy 3.5.0 breaking callback shape:**
- Adapter-driven LM calls (`Predict`, `ChainOfThought`, `ReAct`, `Refine`) pass **`outputs: dspy.lm15.Response`** to `on_lm_end` (with `outputs.usage: dspy.lm15.Usage` exposing `input_tokens`, `output_tokens`, `total_tokens`, and `outputs.model`), while `on_lm_start` receives `inputs` containing `prompt: Request`, `options`, `cache`, and `rollout_id`.
- Direct calls like `lm("hi")` still pass `outputs: list[str]`.
- Subscription-CLI engines emit `Usage()` (fields `None` / unreported) and zero metered API spend — **never assume hardcoded OpenAI pricing** or fabricate dollar costs for subscription engines. Accept an optional caller-supplied pricing map only for explicitly metered API models.

```python
import logging
import time
from typing import Any

import dspy
from dspy.lm15 import Response
from dspy.utils.callback import BaseCallback

logger = logging.getLogger(__name__)

class ProductionMonitoringCallback(BaseCallback):
    """Track latency, token usage, and errors across DSPy 3.5.0 API and subscription engines."""

    def __init__(self, metered_pricing: dict[str, tuple[float, float]] | None = None) -> None:
        super().__init__()
        self.metered_pricing = metered_pricing or {}  # optional {model_substr: (in_per_1k, out_per_1k)}
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.estimated_metered_usd: float | None = 0.0 if metered_pricing else None
        self.unreported_usage_calls = 0
        self.call_count = 0
        self.errors: list[str] = []
        self.start_times: dict[str, float] = {}

    def on_lm_start(self, call_id: str, instance: Any, inputs: dict[str, Any]) -> None:
        self.start_times[call_id] = time.monotonic()

    def on_lm_end(self, call_id: str, outputs: Any, exception: Exception | None = None) -> None:
        latency = time.monotonic() - self.start_times.pop(call_id, time.monotonic())
        if exception is not None:
            self.errors.append(str(exception))
            logger.error("LM call failed after %.2fs: %s", latency, exception)
            return

        model = "unknown"
        in_tok = out_tok = tot_tok = None

        if isinstance(outputs, Response):
            # DSPy 3.5.0 adapter-driven path: dspy.lm15.Response + dspy.lm15.Usage
            model = outputs.model or model
            if outputs.usage is not None:
                in_tok = outputs.usage.input_tokens
                out_tok = outputs.usage.output_tokens
                tot_tok = outputs.usage.total_tokens
        elif isinstance(outputs, dict):
            # Legacy dict fallback
            model = str(outputs.get("model", model))
            usage = outputs.get("usage") or {}
            in_tok = usage.get("input_tokens", usage.get("prompt_tokens"))
            out_tok = usage.get("output_tokens", usage.get("completion_tokens"))
            tot_tok = usage.get("total_tokens")
        # Direct lm("hi") emits list[str] with no embedded Usage object

        self.call_count += 1
        if tot_tok is None and (in_tok is None or out_tok is None):
            self.unreported_usage_calls += 1
        else:
            in_val = int(in_tok or 0)
            out_val = int(out_tok or 0)
            tot_val = int(tot_tok if tot_tok is not None else in_val + out_val)
            self.input_tokens += in_val
            self.output_tokens += out_val
            self.total_tokens += tot_val
            if self.estimated_metered_usd is not None:
                for key, (in_rate, out_rate) in self.metered_pricing.items():
                    if key in model:
                        self.estimated_metered_usd += (in_val / 1000.0) * in_rate + (out_val / 1000.0) * out_rate
                        break

        logger.info("LM call model=%s latency=%.2fs tokens=%s", model, latency, tot_tok)

    def get_metrics(self) -> dict[str, Any]:
        return {
            "call_count": self.call_count,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "unreported_usage_calls": self.unreported_usage_calls,
            "estimated_metered_usd": self.estimated_metered_usd,
            "error_count": len(self.errors),
        }

monitor = ProductionMonitoringCallback()
with dspy.context(lm=dspy.LM("openai/gpt-4o-mini"), adapter=dspy.ChatAdapter(), callbacks=[monitor]):
    qa = dspy.ChainOfThought("question -> answer")
    result = qa(question="Summarize DSPy 3.5 callback outputs.")
print(monitor.get_metrics())
```

### Phase 4: Local OTLP, MLflow 3, and DuckDB Trace Correlation

For multi-trial optimization and agent evaluation, correlate DSPy callbacks with local OpenTelemetry (OTLP -> Arize Phoenix or MLflow 3) and read-only DuckDB trace tables:

- **Local OTLP export:** Attach a shared `campaign_id` / `trial_id` attribute in callback metadata and export spans to a local OTLP collector (`http://127.0.0.1:4318/v1/traces` for Phoenix or MLflow 3). Keep tracing local-only when reflecting over proprietary repos.
- **DuckDB 6-table correlation:** Join DSPy candidate evaluations against compacted trial tables (`trials`, `spans`, `tool_calls`, `mcp_calls`, `file_diffs`, `hook_events`) via read-only `SELECT`/`WITH` SQL to compute latency, token totals (`input_tokens + output_tokens + COALESCE(reasoning_tokens, 0)`), tool/hook error rates, and Actionable Side Information (ASI).
- **Redaction & quarantine hygiene:** Scrub PII/secrets (e.g., emails, tokens, credentials) inside callbacks *before* emitting spans or logs, and never export unredacted quarantined holdout prompts to shared tracking servers.

### Phase 5: Sampling & PII Redaction for High-Volume Production

```python
import random
import re
from typing import Any
from dspy.utils.callback import BaseCallback

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

class RedactingSamplingCallback(BaseCallback):
    """Sample 10% of LM traces with email PII redaction."""

    def __init__(self, sample_rate: float = 0.1) -> None:
        super().__init__()
        self.sample_rate = sample_rate
        self.sampled_calls: list[dict[str, Any]] = []

    def on_lm_end(self, call_id: str, outputs: Any, exception: Exception | None = None) -> None:
        if random.random() < self.sample_rate:
            summary = EMAIL_RE.sub("[REDACTED_EMAIL]", str(outputs)[:500])
            self.sampled_calls.append({"call_id": call_id, "summary": summary, "error": str(exception) if exception else None})
```

## Best Practices

1. **Handle both `dspy.lm15.Response` and `list[str]`** in `on_lm_end` so callbacks work for both adapter calls and direct `lm("...")` calls.
2. **Never fabricate USD costs on subscription engines** — Record `unreported_usage_calls` when `Usage()` has `None` counts.
3. **Redact PII/secrets before logging** — Never write raw credentials or quarantined holdout examples to MLflow/OTLP.
4. **Bound history retention** — Configure `max_history_size` in long-running workers.
5. **Sample high-volume traces** — Keep lightweight counters on 100% of calls and full payload sampling at 1–10%.

## Limitations

- Callbacks run synchronously by default; offload heavy OTLP/DB writes to background batch processors.
- `GLOBAL_HISTORY` and per-owner histories cap at `10,000` entries by default (`MAX_HISTORY_SIZE` / `settings.max_history_size`).
- Direct `lm("prompt")` calls emit `list[str]` to `on_lm_end` without a `Response.usage` object (read `lm.history[-1]["usage"]` if needed).

## Official Documentation

- **DSPy Documentation**: https://dspy.ai/
- **DSPy GitHub**: https://github.com/stanfordnlp/dspy
- **Observability Guide**: https://dspy.ai/tutorials/observability/
