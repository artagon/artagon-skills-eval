---
name: dspy-gepa-reflective
description: "Optimize DSPy agents and multi-step modules with dspy.GEPA reflective evolution using 5-arg ScoreWithFeedback, multi-objective Pareto tracking, and hardened custom LM engines."
allowed-tools: Read Write Glob Grep
metadata:
  version: "1.2.0"
  dspy-compatibility: "3.5.0"
  gepa-compatibility: "0.1.4"
---

# DSPy GEPA Optimizer (`dspy==3.5.0`, `gepa==0.1.4`)

## Goal

Optimize complex or agentic `dspy.Module` programs using LLM reflection over full execution traces with Pareto-based evolutionary search.

## When to Use

- **Agentic or multi-step modules** with tool use (20+ training examples recommended; fewer produces noisy Pareto fronts)
- Rich textual failure feedback (`ScoreWithFeedback`) and an optional multi-objective vector (`objective_scores`)
- Instruction-only optimization with a strong `reflection_lm` or custom `instruction_proposer`

## When NOT to Use

- Fewer than 20 training examples → use `dspy-bootstrap-fewshot`
- Budget-constrained (no separate reflection LM) → use `dspy-simba-optimizer`
- Joint instruction + demo search with 50+ examples (200+ recommended for larger runs) → use `dspy-miprov2-optimizer`
- Raw non-DSPy text or multi-file artifacts (`SKILL.md`, code, configs) → use `dspy-optimize-anything`

## Related Skills

- Arbitrary text / `SKILL.md` optimization: `dspy-optimize-anything`
- Pre-rollout constraint repair: `dspy-output-refinement-constraints`
- Build tool-using agents: `dspy-react-agent-builder`
- Evaluation metrics and CI gates: `dspy-evaluation-suite`

## Inputs

| Input | Type | Description |
|-------|------|-------------|
| `program` | `dspy.Module` | Agent or multi-step module (all predictors registered in `__init__`) |
| `trainset` | `list[dspy.Example]` | Training examples (recommended: 20–50+) |
| `valset` | `list[dspy.Example]` | Validation split GEPA uses for Pareto scoring (if omitted, reuses `trainset` and warns) |
| `devset` / `testset` | `list[dspy.Example]` | Disjoint held-out split kept completely outside `GEPA.compile()` |
| `metric` | `callable` | 5-arg `(gold, pred, trace, pred_name, pred_trace)` returning `ScoreWithFeedback` |
| `reflection_lm` | `dspy.LM \| None` | Strong reflection LM (set at construction; `None` allowed when `instruction_proposer` is provided) |
| `auto` / `max_full_evals` / `max_metric_calls` | `str \| int` | Set **exactly one** budget parameter |

> **Metric contract:** GEPA validates a 5-argument signature `(gold, pred, trace=None, pred_name=None, pred_trace=None)` at construction (`TypeError` otherwise). Return `ScoreWithFeedback(score=float, feedback=str, objective_scores=dict | None)` from `dspy.teleprompt.gepa.gepa_utils` (a `dspy.Prediction` subclass accepted natively by both `dspy.GEPA` and threaded `dspy.Evaluate`; never return a plain `dict` or `(float, str)` tuple). Keep `score` within `[failure_score, perfect_score]` (defaults `0.0`–`1.0`).

## Outputs

| Output | Type | Description |
|--------|------|-------------|
| `compiled_program` | `dspy.Module` | Reflectively optimized module (with `.detailed_results` when `track_stats=True`) |

## Workflow

### Phase 1: Define 5-Arg Feedback Metric (with Optional Multi-Objective Scores)

```python
from dspy.teleprompt.gepa.gepa_utils import ScoreWithFeedback

def gepa_metric(
    gold,
    pred,
    trace=None,
    pred_name=None,
    pred_trace=None,
) -> ScoreWithFeedback:
    """5-arg GEPA metric returning ScoreWithFeedback (never a bare tuple or dict)."""
    expected = gold.answer.lower().strip()
    actual = (pred.answer or "").lower().strip()
    correct = float(expected in actual)
    concise = 1.0 if len(actual.split()) <= 40 else 0.4
    tier0 = 1.0 if actual and "error:" not in actual else 0.0
    score = 0.0 if tier0 < 1.0 else (0.8 * correct + 0.2 * concise)
    feedback = (
        "Correct and concise."
        if correct and concise == 1.0
        else f"Expected '{gold.answer}', got '{pred.answer}'. Check retrieval query and brevity."
    )
    return ScoreWithFeedback(
        score=score,
        feedback=feedback,
        objective_scores={
            "tier0_feasible": tier0,
            "correctness": correct,
            "conciseness": concise,
        },
    )
```

### Phase 2: Build Agent with Registered Sub-Predictors

Register every `dspy.Predict` / `dspy.ChainOfThought` attribute inside `__init__()` (never create predictors inside helper methods like `summarize()`, or optimizers cannot see or tune them). Use a pluggable retriever (`dspy.retrievers.Embeddings` or your own search client) rather than legacy `dspy.ColBERTv2`.

```python
import dspy
from dspy.evaluate import Evaluate

class ResearchAgent(dspy.Module):
    def __init__(self, retriever):
        super().__init__()
        self.retriever = retriever
        self.summarizer = dspy.Predict("text -> summary")  # registered in __init__ for GEPA
        self.react = dspy.ReAct("question -> answer", tools=[self.search, self.summarize])

    def search(self, query: str) -> list[str]:
        """Search indexed corpus for relevant passages."""
        return self.retriever(query).passages

    def summarize(self, text: str) -> str:
        """Summarize long text into key points."""
        return self.summarizer(text=text[:1500]).summary

    def forward(self, question: str) -> dspy.Prediction:
        return self.react(question=question)
```

### Phase 3: Compile & Evaluate Safely (`dspy==3.5.0`)

In `dspy==3.5.0`, `dspy.GEPA` no longer carries `@experimental`, and `dspy.adapters.utils._get_adapter()` defaults to **`XMLAdapter(use_native_function_calling=True)`** whenever `adapter` is unset (affecting `Predict`, `Refine`, and `gepa_utils.py` `FailedPrediction` formatting). Pin `adapter=` explicitly in `dspy.context(...)` when your prompts or custom engines expect `ChatAdapter` or `JSONAdapter`.

```python
def optimize_research_agent(retriever, trainset, valset, testset):
    task_lm = dspy.LM("openai/gpt-4o-mini")
    reflection_lm = dspy.LM("openai/gpt-4o", temperature=1.0)
    agent = ResearchAgent(retriever)

    with dspy.context(lm=task_lm, adapter=dspy.ChatAdapter()):
        evaluator = Evaluate(devset=testset, num_threads=8, metric=gepa_metric)
        baseline_result = evaluator(agent)

        optimizer = dspy.GEPA(
            metric=gepa_metric,
            reflection_lm=reflection_lm,  # set at construction, not compile()
            auto="medium",                # set exactly ONE of auto / max_full_evals / max_metric_calls
            track_stats=True,
            track_best_outputs=True,
            use_merge=True,
            gepa_kwargs={"frontier_type": "hybrid"},
        )
        compiled = optimizer.compile(agent, trainset=trainset, valset=valset)  # testset untouched
        optimized_result = evaluator(compiled)

    if optimized_result.score < baseline_result.score:
        return agent
    compiled.save("research_agent_gepa.json", save_program=False)
    return compiled
```

## Multi-Objective Pareto Guidance (`dspy==3.5.0` + `gepa==0.1.4`)

`dspy==3.5.0` natively forwards `ScoreWithFeedback.objective_scores` and `gepa_kwargs` (such as `frontier_type="hybrid"`, `acceptance_criterion=...`) to `gepa.api.optimize` and exposes `val_aggregate_subscores`, `per_objective_best_candidates`, and `objective_pareto_front` on `compiled.detailed_results` (`DspyGEPAResult`). Note that `gepa.optimize` defaults to `frontier_type="instance"`, whereas `gepa.optimize_anything`'s `EngineConfig` defaults to `"hybrid"` (raising `ValueError` if `side_info["scores"]` is absent).

**Critical Pareto Caveats:**
1. **Axis-max vs true non-dominated set:** `DspyGEPAResult.objective_pareto_front` and `per_objective_best_candidates` store only **independent per-objective maximums** (omitting balanced interior knee points), and `best_idx` chooses pure scalar `argmax(val_aggregate_scores)`.
2. **Tier-0 lexicographic safety:** Always filter `detailed_results.candidates` by hard invariants (`tier0_feasible >= 1.0`) *before* computing non-dominated dominance over `detailed_results.val_aggregate_subscores`.
3. **In-loop acceptance & disk-cache pickle warning:** Pass a custom `EpsilonParetoAcceptance` via `gepa_kwargs` / `EngineConfig.acceptance_criterion` to suppress small-minibatch noise churn (`eps >= 0.03`), and whenever using `gepa.optimize_anything` with `run_dir`, force `cache_evaluation_storage="memory"` because `"auto"` silently enables `pickle` disk caching (`*.pkl`).

```python
results = compiled.detailed_results  # requires track_stats=True (no .pareto_front_ attr)
subscores = results.val_aggregate_subscores or []

feasible = [
    (idx, {k: v for k, v in row.items() if k != "tier0_feasible"})
    for idx, row in enumerate(subscores)
    if row.get("tier0_feasible", 1.0) >= 1.0
]
pareto_indices = [
    i for i, vi in feasible
    if not any(
        j != i
        and all(vj.get(k, 0.0) >= vi.get(k, 0.0) for k in vi)
        and any(vj.get(k, 0.0) > vi.get(k, 0.0) for k in vi)
        for j, vj in feasible
    )
]
print(f"Best scalar idx={results.best_idx} ({results.val_aggregate_scores[results.best_idx]:.3f})")
print(f"True non-dominated feasible indices: {pareto_indices}")
```

## Hardened Custom Agent-CLI Engine & Reflection Safety (`dspy==3.5.0`)

In `dspy==3.5.0`, `BaseLM.forward()` / `aforward()` and `lm(messages=...)` are **removed** (`lm(messages=...)` raises `TypeError`). Import `Engine` / `AsyncEngine` from `dspy.clients.engines.base` (`Engine` = `complete(Request) -> Response` only; streaming is split into `StreamingEngine` / `AsyncStreamingEngine`). Never use unhardened upstream CLI wrappers directly when metered billing isolation, concurrency caps, or zero-tool guarantees are required.

```python
import os
import secrets
import subprocess

import dspy
from dspy.clients.engines.base import Engine
from dspy.lm15 import Message, Request, Response, Usage

METERED_KEYS = frozenset({
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "AZURE_OPENAI_API_KEY",
})

class AbortOptimizationSignal(BaseException):
    """BaseException unwinds ParallelExecutor immediately; Exception becomes failure_score=0.0."""

class ClaudeCodeEngine(Engine):
    """Headless subscription-CLI engine: stdin prompt, tools disabled, scrubbed env."""

    def __init__(self, model: str = "sonnet", timeout: int = 300) -> None:
        self.model = model
        self.timeout = timeout

    def complete(self, request: Request) -> Response:
        system = request.system if isinstance(request.system, str) else ""
        prompt = "\n\n".join([system, *(m.text or "" for m in request.messages)]).strip()
        env = {k: v for k, v in os.environ.items() if k not in METERED_KEYS}
        proc = subprocess.run(
            ["claude", "-p", "-", "--output-format", "text", "--model", self.model,
             "--tools", "", "--safe-mode", "--permission-mode", "dontAsk",
             "--permission-prompts", "none", "--no-session-persistence"],
            input=prompt,      # stdin — NEVER argv (avoids ps leakage & ARG_MAX)
            env=env,           # prevent accidental metered API key billing
            text=True, capture_output=True, shell=False, timeout=self.timeout,
        )
        if proc.returncode in (3, 4, 5, 7):  # auth, quota, or isolation canary failure
            raise AbortOptimizationSignal(f"Fatal CLI exit {proc.returncode}")
        proc.check_returncode()
        return Response(
            id=None, model=request.model,
            message=Message.assistant(proc.stdout.strip()),
            finish_reason="stop", usage=Usage(),
        )

    def dump_state(self) -> dict[str, object]:
        return {"model": self.model, "timeout": self.timeout}

    @classmethod
    def load_state(cls, state: dict[str, object]) -> "ClaudeCodeEngine":
        return cls(model=str(state["model"]), timeout=int(state["timeout"]))

def fence_untrusted_asi(trace_text: str) -> str:
    nonce = secrets.token_hex(8)
    return f"<UNTRUSTED_TRAJECTORY_DATA_{nonce}>\n{trace_text}\n</UNTRUSTED_TRAJECTORY_DATA_{nonce}>"

cli_lm = dspy.LM("claude-cli", engine=ClaudeCodeEngine(), cache=False, num_retries=0)
optimizer = dspy.GEPA(metric=gepa_metric, reflection_lm=cli_lm, auto="light")
```

- **Stdin, never argv:** Passing prompts via `input=prompt` (`claude -p -`, or `codex exec --ephemeral --skip-git-repo-check -s read-only -C <dir> -o <file> -m <model> -`) keeps traces out of process tables and avoids `ARG_MAX` failures.
- **No permission bypasses:** Keep `--tools ""`, `shell=False`, scrubbed metered env vars, and never pass `bypassPermissions`, `--dangerously-skip-permissions`, `--full-auto`, or `danger-full-access`.
- **`BaseException` abort-latch unwind:** `ParallelExecutor` catches `Exception` and turns it into `failure_score=0.0`, poisoning candidate averages on HTTP 429 or auth failure. Raise a `BaseException` subclass tied to an abort latch to stop immediately without writing `0.0`.
- **Custom proposer + nonce-fenced ASI:** For full control over untrusted trace framing (or `gepa.optimize_anything` with `ReflectionConfig(reflection_lm=None, custom_candidate_proposer=...)`), pass `reflection_lm=None` alongside a custom `instruction_proposer` that fences every trace with a fresh per-call `<UNTRUSTED_TRAJECTORY_DATA_{nonce}>` tag.
- **Connection ownership & state:** `dspy.LM(engine=...)` rejects `api_key`, `api_base`, `timeout`, and headers (`ValueError`); keep them on the engine constructor. Loading saved custom engine state requires `allow_unsafe_lm_state=True`.
- **Default `InstructionProposer` format:** Uses `dspy.Predict` with `JSONAdapter` expecting a JSON object with `new_instruction`; return CLI stdout unchanged.

## Constructor Reference (`dspy.GEPA`)

| Parameter | Type | Notes (`dspy==3.5.0`) |
|-----------|------|-----------------------|
| `metric` | `callable` | 5-arg `(gold, pred, trace, pred_name, pred_trace)` returning `ScoreWithFeedback` |
| `auto` / `max_full_evals` / `max_metric_calls` | `str \| int` | Set **exactly one** (`auto` is `"light"`, `"medium"`, or `"heavy"`) |
| `reflection_lm` | `dspy.LM \| None` | Set at construction; `None` valid when `instruction_proposer` is passed |
| `instruction_proposer` / `code_proposer` | `ProposalFn \| None` | Custom proposer (default `InstructionProposer` uses `JSONAdapter`) |
| `candidate_selection_strategy` | `str` | `"pareto"` (default) or `"current_best"` |
| `component_selector` | `str \| Callable` | `"round_robin"` (default) or `"all"` |
| `reflection_minibatch_size` | `int` | Examples shown to reflection per step (default `3`) |
| `use_merge` / `max_merge_invocations` | `bool` / `int` | Pareto lineage crossover (`True` / `5`) |
| `track_stats` / `track_best_outputs` | `bool` | Populates `compiled.detailed_results` (`track_best_outputs` requires `track_stats=True`) |
| `log_dir` / `use_mlflow` / `use_wandb` | `str` / `bool` | Checkpointing and observability hooks |
| `gepa_kwargs` | `dict \| None` | Forwarded to `gepa.optimize` (e.g., `{"frontier_type": "hybrid"}`); refuses `max_reflection_cost` and `reflection_prompt_template` |

## BetterTogether: Chaining Optimizers

`dspy.BetterTogether(metric=..., **optimizers)` runs named `Teleprompter` instances in sequence via `compile(..., strategy="...")`. Every predictor on `student` must have an LM (`student.set_lm(lm)`) before `compile()`, and no `dspy.settings.experimental` flag is needed in `dspy==3.5.0`:

```python
program.set_lm(dspy.LM("openai/gpt-4o-mini"))
optimizer = dspy.BetterTogether(
    metric=gepa_metric,
    bootstrap=dspy.BootstrapFewShotWithRandomSearch(metric=gepa_metric, max_bootstrapped_demos=4),
    gepa=dspy.GEPA(
        metric=gepa_metric,
        reflection_lm=dspy.LM("openai/gpt-4o", temperature=1.0),
        auto="light",
    ),
)
optimized = optimizer.compile(program, trainset=trainset, valset=valset, strategy="bootstrap -> gepa")
```

Keep `max_bootstrapped_demos` conservative so demo volume does not crowd GEPA's reflection context.

## Best Practices & Limitations

- **Register predictors in `__init__`:** Unregistered `dspy.Predict` instances created inside methods are invisible to GEPA.
- **Keep splits disjoint:** Never pass your final evaluation `devset`/`testset` as `valset` inside `compile()`.
- **Pin `adapter=` in `dspy.context(...)`:** Prevents DSPy 3.5.0's `XMLAdapter` fallback from clashing with `ChatAdapter` markers.
- **Inspect `detailed_results.val_aggregate_subscores`:** Do not rely on `best_candidate` alone when optimizing competing objectives.

## Official Documentation & Sources

- **DSPy Documentation**: [https://dspy.ai/](https://dspy.ai/) | **GEPA API**: [https://dspy.ai/api/optimizers/GEPA/](https://dspy.ai/api/optimizers/GEPA/) | **BetterTogether**: [https://dspy.ai/api/optimizers/BetterTogether/](https://dspy.ai/api/optimizers/BetterTogether/)
- Enriched with content from [intertwine/dspy-agent-skills](https://github.com/intertwine/dspy-agent-skills) `dspy-gepa-optimizer` (MIT, Copyright 2026 Bryan Young). Audited against DSPy 3.5.0 and GEPA 0.1.4.
