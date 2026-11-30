---
name: dspy-optimize-anything
description: "Optimize arbitrary text or multi-file artifacts (prompts, SKILL.md files, code, configs) with gepa==0.1.4 optimize_anything using Actionable Side Information (ASI), multi-objective Pareto frontiers, and hardened subscription-CLI engines."
allowed-tools: Read Write Glob Grep
metadata:
  version: "1.2.0"
  dspy-compatibility: "3.5.0"
  gepa-compatibility: "0.1.4"
---

# GEPA optimize_anything (`gepa==0.1.4`, `dspy==3.5.0`)

## Goal

Optimize any text artifact (`str` or multi-file `dict[str, str]`) — system prompts, `SKILL.md` + `references/*.md`, code, SVGs, or configs — using `gepa.optimize_anything` with Actionable Side Information (ASI) and multi-objective Pareto tracking.

## When to Use

- **Beyond DSPy modules** — optimizing standalone prompts, `SKILL.md` files, code, configs, or SVGs
- **Single hard problem** — solver synthesis or algorithm discovery (`dataset=None`)
- **Multi-task batch** — related tasks with cross-transfer (`dataset=...`)
- **Generalization** — agent skills, policies, or prompts transferring to unseen inputs (`dataset` + `valset` + external quarantined holdout)
- When you can emit both a **score** (or objective score vector) and **diagnostic ASI**

## Related Skills

- Optimizing `dspy.Module` programs: `dspy-gepa-reflective`
- Pre-rollout static repair of candidate proposals: `dspy-output-refinement-constraints`
- Evaluation metrics and CI gates: `dspy-evaluation-suite`
- Trace correlation and callbacks: `dspy-debugging-observability`

## Verified `gepa==0.1.4` API Surface

| Parameter | Type | Description (`gepa==0.1.4`) |
|-----------|------|-----------------------------|
| `seed_candidate` | `str \| dict[str, str] \| None` | Initial text or `{file_key: text}` map; `None` enables seedless synthesis |
| `evaluator` | `Callable \| None` | Returns `float` or `(float, side_info_dict)` (higher is better) |
| `batch_evaluator` | `Callable \| None` | Optional grouped scorer receiving all `(candidate, example)` pairs per stage |
| `dataset` | `list \| None` | Training examples for multi-task and generalization modes |
| `valset` | `list \| None` | Validation split for Pareto tracking and candidate selection |
| `objective` | `str \| None` | Natural-language optimization goal (required when `seed_candidate=None`) |
| `background` | `str \| None` | Domain constraints and invariants injected into reflection |
| `config` | `GEPAConfig \| None` | Composed of `EngineConfig`, `ReflectionConfig`, `TrackingConfig`, `MergeConfig`, `RefinerConfig`, `stop_callbacks`, `callbacks` |

**External holdout quarantine (`gepa==0.1.4`):** `optimize_anything` has **no** `test_set` parameter in `gepa==0.1.4`. Keep your final `testset` strictly outside `optimize_anything` (`test_executions == 0` during search), verify split disjointness before launch, and score only the baseline seed vs selected finalist on `testset` after optimization completes.

**Outputs (`GEPAResult`):** `result.best_candidate`, `result.best_idx`, `result.candidates`, `result.parents`, `result.val_aggregate_scores`, `result.val_aggregate_subscores`, `result.per_objective_best_candidates`, `result.objective_pareto_front`, `result.per_val_instance_best_candidates`, `result.total_metric_calls`. `GEPAResult` has **no** `.pareto_front` attribute.

> **Version Banner (Post-`0.1.4` upstream `main` only — NOT in pinned `gepa==0.1.4`):** Upstream `gepa` `main` after `0.1.4` introduces `OptimizeAnythingConfig`, `max_evals`, `max_token_cost`, `test_set`, and alternative engines (`"best_of_n"`, `"autoresearch"`, `"meta_harness"`). None of those symbols or keyword arguments exist in pinned `gepa==0.1.4` (required by `dspy==3.5.0`). Always use `GEPAConfig(engine=EngineConfig(max_metric_calls=...), reflection=ReflectionConfig(...), merge=MergeConfig(...))` on `gepa==0.1.4`. Note also that upstream `"autoresearch"` / `"meta_harness"` / `ClaudeCodeAgentProposer` invoke Claude with `--permission-mode bypassPermissions` on Linux or when `sandbox=False`; never disable OS sandboxing.

## Workflow

### Phase 1: Install

```bash
pip install "gepa>=0.1.4,<0.2" "dspy>=3.5.0,<3.6"
```

### Phase 2: Define Evaluator with Structured ASI & Objective Scores

Return `(scalar_score, side_info)` or log diagnostics via `oa.log(...)`. Include `side_info["scores"]` whenever running with the default `frontier_type="hybrid"` (or `"objective"`), and attach rendered visuals via `gepa.Image` for multimodal tasks.

```python
import gepa.optimize_anything as oa

def evaluate_artifact(candidate: dict[str, str], example: dict) -> tuple[float, dict]:
    outcome = run_harness(candidate["prompt"], example)
    oa.log(f"Task {example['id']}: {outcome.summary}")
    scores = {
        "tier0_feasible": 1.0 if outcome.invariants_ok else 0.0,
        "verifier_pass": float(outcome.passed),
        "exec_efficiency": outcome.efficiency_0_to_1,
        "parsimony": 1.0 - min(len(candidate["prompt"]), 4000) / 4000.0,
    }
    scalar = 0.0 if not outcome.invariants_ok else (0.7 * scores["verifier_pass"] + 0.3 * scores["exec_efficiency"])
    return scalar, {
        "scores": scores,  # required by EngineConfig default frontier_type="hybrid"
        "FailureDiff": outcome.stderr[:2000],
        "TraceSummary": outcome.trace_summary,
    }
```

Component-scoped objective scores are also supported under `side_info[f"{param_name}_specific_info"]["scores"]` (namespaced as `f"{param_name}::{key}"`).

### Phase 3: Configure `GEPAConfig` (`gepa==0.1.4`) & Choose Mode

Watch three critical `gepa==0.1.4` defaults:
1. **`EngineConfig.frontier_type` defaults to `"hybrid"`** (unlike `gepa.optimize`, which defaults to `"instance"`). `GEPAState` raises `ValueError` if `frontier_type` is `"hybrid"` or `"objective"` and `side_info["scores"]` is missing. Either emit `side_info["scores"]` or set `frontier_type="instance"` explicitly for scalar-only evaluators.
2. **`cache_evaluation_storage="auto"` pickle hazard:** When `cache_evaluation=True` and `run_dir` is set, `"auto"` resolves to `"disk"` and uses Python `pickle` (`*.pkl`). Always pin `cache_evaluation_storage="memory"` on hardened surfaces.
3. **`ReflectionConfig.reflection_lm` metered default:** Defaults to `"openai/gpt-5.1"`, and `RefinerConfig(refiner_lm=None)` copies it via LiteLLM. Always override `reflection_lm` (or set `reflection_lm=None` with `custom_candidate_proposer=...`) and keep `refiner=None` on subscription-only runs.

```python
from gepa.optimize_anything import (
    EngineConfig,
    GEPAConfig,
    MergeConfig,
    ReflectionConfig,
    optimize_anything,
)

cfg = GEPAConfig(
    engine=EngineConfig(
        seed=0,
        max_metric_calls=120,
        parallel=True,
        max_workers=4,
        raise_on_exception=True,
        frontier_type="hybrid",              # use "instance" only for scalar-only evaluators
        candidate_selection_strategy="pareto",
        cache_evaluation=True,
        cache_evaluation_storage="memory",   # NEVER "disk" or "auto"+run_dir (pickle risk)
    ),
    reflection=ReflectionConfig(
        reflection_lm=None,                  # disable default "openai/gpt-5.1" fallback
        custom_candidate_proposer=my_proposer,
        reflection_minibatch_size=3,
    ),
    merge=MergeConfig(max_merge_invocations=5, merge_val_overlap_floor=5),
    refiner=None,                            # keep None to avoid hidden LiteLLM fallback
)

# Mode 1: Single-Task (dataset=None, valset=None)
# result = optimize_anything(seed_candidate=seed, evaluator=eval_one, config=cfg)

# Mode 2: Multi-Task (dataset=tasks, valset=None)
# result = optimize_anything(seed_candidate=seed, evaluator=eval_task, dataset=tasks, config=cfg)

# Mode 3: Generalization (dataset=train, valset=val; testset quarantined outside!)
result = optimize_anything(
    seed_candidate={"prompt": initial_prompt},
    evaluator=evaluate_artifact,
    dataset=train_tasks,
    valset=val_tasks,
    background="Keep instructions concise and deterministic.",
    config=cfg,
)

# Mode 4: Seedless synthesis (seed_candidate=None + objective=...)
# result = optimize_anything(evaluator=eval_one, objective="Synthesize a fast CSV parser.", config=cfg)
```

## Multi-Objective Pareto Optimization (Beyond Axis-Max)

Direct `gepa==0.1.4` semantics carry two mathematical caveats:
- `GEPAState` tracks **independent axis-wise maximums** (`objective_pareto_front`, `per_objective_best_candidates`), **not** the full multi-dimensional non-dominated Pareto set. A balanced knee candidate `(0.93, 0.91)` is omitted from `per_objective_best_candidates` if extremes `(0.98, 0.35)` and `(0.35, 0.98)` exist.
- `result.best_idx` and `result.best_candidate` choose pure scalar `argmax(result.val_aggregate_scores)`, ignoring `val_aggregate_subscores` and safety floors.

Layer four defenses around GEPA:
1. **Tier-0 Lexicographic Hard Gate:** Filter all `result.candidates` first; reject any candidate with `tier0_feasible < 1.0` (spec violation, secret leak, unauthorized file diff, sibling regression) regardless of numerical scores.
2. **True Non-Dominated Sorting over `result.val_aggregate_subscores`:** Run Pareto dominance across **all** feasible `result.candidates`, never only `per_objective_best_candidates`.
3. **In-Loop `EpsilonParetoAcceptance`:** Supply an `AcceptanceCriterion` to `EngineConfig.acceptance_criterion` so proposals failing Tier-0 are rejected and non-dominated gains exceeding noise margin `eps` enter the archive.
4. **Explicit Policy Selection:** Pick from the non-dominated front via `lexicographic` (safety-first), `knee` (min L2 to utopia point), `hypervolume`, or `epsilon_constraint`, then validate on the external quarantined `testset`.

```python
class EpsilonParetoAcceptance:
    """gepa==0.1.4 AcceptanceCriterion enforcing Tier-0 safety + epsilon-Pareto progress."""

    def __init__(self, *, eps: float = 0.03, tier0_key: str = "tier0_feasible") -> None:
        self._eps = eps
        self._tier0_key = tier0_key

    def should_accept(self, proposal, state) -> bool:
        after_objs = proposal.eval_after.objective_scores or []
        before_objs = proposal.eval_before.objective_scores or []
        if not after_objs:
            return sum(proposal.subsample_scores_after) > sum(proposal.subsample_scores_before) + self._eps
        if any(o.get(self._tier0_key, 1.0) < 1.0 for o in after_objs):
            return False
        keys = [k for k in after_objs[0] if k != self._tier0_key]
        mean_after = {k: sum(o.get(k, 0.0) for o in after_objs) / len(after_objs) for k in keys}
        mean_before = {k: sum(o.get(k, 0.0) for o in before_objs) / max(len(before_objs), 1) for k in keys}
        no_drop = all(mean_after[k] >= mean_before[k] - self._eps for k in keys)
        clear_gain = any(mean_after[k] > mean_before[k] + self._eps for k in keys)
        return no_drop and clear_gain

    def reject_reason(self, proposal, state) -> str:
        return "Rejected by EpsilonParetoAcceptance (Tier-0 violation or within noise epsilon)."

def non_dominated_indices(result, *, tier0_key: str = "tier0_feasible") -> list[int]:
    subscores = result.val_aggregate_subscores or []
    feasible = [
        (i, {k: v for k, v in row.items() if k != tier0_key})
        for i, row in enumerate(subscores)
        if row.get(tier0_key, 1.0) >= 1.0
    ]
    front = []
    for i, vi in feasible:
        dominated = any(
            j != i
            and all(vj.get(k, 0.0) >= vi.get(k, 0.0) for k in vi)
            and any(vj.get(k, 0.0) > vi.get(k, 0.0) for k in vi)
            for j, vj in feasible
        )
        if not dominated:
            front.append(i)
    return front
```

## Hardened Subscription-CLI Engine & Reflection Safety (`dspy==3.5.0`)

In `dspy==3.5.0`:
- `BaseLM.forward()` / `aforward()` and `lm(messages=...)` are **removed**. Implement the `Engine` / `AsyncEngine` protocol from `dspy.clients.engines.base` (`Engine` requires `complete(Request) -> Response` only; streaming moved to `StreamingEngine` / `AsyncStreamingEngine`).
- `dspy.adapters.utils._get_adapter()` defaults to **`XMLAdapter(use_native_function_calling=True)`** when `adapter` is omitted. Whenever invoking DSPy modules or `dspy.GEPA` inside `dspy.context(lm=...)`, pass an explicit `adapter=` (such as `dspy.ChatAdapter()`).

```python
import os
import secrets
import subprocess

import dspy
from dspy.clients.engines.base import Engine
from dspy.lm15 import Message, Request, Response, Usage

METERED_ENV_VARS = frozenset({
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY",
    "AZURE_OPENAI_API_KEY", "OPENROUTER_API_KEY", "AWS_ACCESS_KEY_ID",
})

class AbortOptimizationSignal(BaseException):
    """Unwinds ParallelExecutor / GEPA immediately; Exception would be swallowed as 0.0."""

class ClaudeCodeEngine(Engine):
    """Hardened headless subscription-CLI engine: stdin prompt, tools off, scrubbed env."""

    def __init__(self, model: str = "sonnet", timeout: int = 300) -> None:
        self.model = model
        self.timeout = timeout

    def _scrubbed_env(self) -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if k not in METERED_ENV_VARS}

    def complete(self, request: Request) -> Response:
        system = request.system if isinstance(request.system, str) else ""
        prompt = "\n\n".join([system, *(m.text or "" for m in request.messages)]).strip()
        proc = subprocess.run(
            ["claude", "-p", "-", "--output-format", "text", "--model", self.model,
             "--tools", "", "--safe-mode", "--permission-mode", "dontAsk",
             "--permission-prompts", "none", "--no-session-persistence"],
            input=prompt,             # stdin — NEVER positional argv (ps leak / ARG_MAX)
            env=self._scrubbed_env(), # zero metered API key fallback
            text=True, capture_output=True, shell=False, timeout=self.timeout,
        )
        if proc.returncode in (3, 4, 5, 7):  # auth, quota, or isolation canary fault
            raise AbortOptimizationSignal(f"Fatal CLI exit {proc.returncode}")
        proc.check_returncode()
        return Response(
            id=None, model=request.model,
            message=Message.assistant(proc.stdout.strip()),
            finish_reason="stop", usage=Usage(),
        )

def fence_untrusted_asi(raw_trace: str) -> str:
    nonce = secrets.token_hex(8)
    return f"<UNTRUSTED_TRAJECTORY_DATA_{nonce}>\n{raw_trace}\n</UNTRUSTED_TRAJECTORY_DATA_{nonce}>"

cli_lm = dspy.LM("claude-cli", engine=ClaudeCodeEngine(), cache=False, num_retries=0)
# Inside DSPy calls, always pin adapter explicitly in DSPy 3.5.0:
# with dspy.context(lm=cli_lm, adapter=dspy.ChatAdapter()): ...
```

- **Never pass prompts on argv:** Stdin prevents leaking traces in `ps` and avoids OS `ARG_MAX` crashes.
- **No permission bypasses:** Always disable tools (`--tools ""`), keep `shell=False`, scrub metered billing env vars, and never pass `bypassPermissions`, `--dangerously-skip-permissions`, `--full-auto`, or `danger-full-access`.
- **`BaseException` abort latch:** `ParallelExecutor` and `dspy.Evaluate` catch `Exception` and silently substitute `failure_score=0.0`, corrupting Pareto rankings on HTTP 429 / auth / canary faults. Raise a `BaseException` subclass tied to an abort latch to unwind cleanly.
- **Nonce-fenced untrusted ASI:** Wrap tool outputs, verifier logs, and model traces with a per-call random nonce tag inside `custom_candidate_proposer` (with `reflection_lm=None`) so prompt injections in traces cannot hijack candidate rewrites.

## Optimizing `SKILL.md` Files & Anti-Goodhart Rules

Decouple skill optimization to avoid credit-assignment ambiguity:
1. **Stage 1 — Description routing (body byte-frozen):** Mutate only frontmatter `description`. Enforce `agentskills.io` invariants (`name <= 64`, `1 <= len(description) <= 1024`, zero `<`/`>` XML tags). Always score against the **full shuffled sibling skill catalog** (minimum top-10 nearest siblings) so broadening one description cannot cannibalize adjacent skills (ACT-R fan effect); track `pos_recall`, `neg_rejection`, `sibling_isolation`, `desc_parsimony`, and `cross_cli_min_floor`.
2. **Pre-rollout static repair gate:** Wrap candidate proposals with `dspy.Refine(N=3, threshold=1.0)` (see `dspy-output-refinement-constraints`) to reject invalid YAML, `> 1024`-char descriptions, XML tags, keyword-stuffing lists, or oversized step diffs *before* spending a CLI rollout.
3. **Stage 2 — Body + `references/*.md` (frontmatter frozen):** Keep `SKILL.md` `< 500` lines, include an explicit efficiency objective (`SkillMOO`), and inject a **`SkillOpt` rejected-edit buffer** (last `K=5` rejected candidate diffs + regressed objective) in `side_info` with an instruction to prune or substitute rather than append.
4. **Stage 3 — External quarantined holdout gate:** Evaluate only the finalist vs seed baseline with `R >= 3` repeats, paired bootstrap 95% CI, and Holm-Bonferroni correction before emitting a promotion patch.

## Integration with DSPy (`dspy.GEPA` vs `optimize_anything`)

Use `dspy.GEPA` for typed `dspy.Module` programs and `gepa.optimize_anything` for raw text or multi-file artifacts:

```python
import dspy
from gepa.optimize_anything import EngineConfig, GEPAConfig, ReflectionConfig, optimize_anything

# DSPy module optimization
with dspy.context(lm=cli_lm, adapter=dspy.ChatAdapter()):
    optimizer = dspy.GEPA(
        metric=gepa_metric,
        reflection_lm=cli_lm,
        auto="medium",
        gepa_kwargs={"frontier_type": "hybrid"},
    )
    compiled = optimizer.compile(agent, trainset=trainset, valset=valset)

# Arbitrary multi-file artifact optimization
result = optimize_anything(
    seed_candidate={"SKILL.md": skill_text},
    evaluator=evaluate_artifact,
    dataset=train_tasks,
    valset=val_tasks,
    config=GEPAConfig(
        engine=EngineConfig(max_metric_calls=60, frontier_type="hybrid", cache_evaluation=True, cache_evaluation_storage="memory"),
        reflection=ReflectionConfig(reflection_lm=None, custom_candidate_proposer=my_proposer),
        refiner=None,
    ),
)
```

## Best Practices

1. **Rich, bounded, nonce-fenced ASI** — Cap and redact failure diagnostics (`<= 64 KiB`) and include both failing diffs and passing exemplars.
2. **Explicit `frontier_type` and `side_info["scores"]`** — Match your evaluator output to `EngineConfig.frontier_type` (`"hybrid"` with `scores`, or `"instance"` for scalar-only).
3. **True non-dominated post-filtering** — Select winners from `result.val_aggregate_subscores` after Tier-0 hard gating; never trust raw `result.best_candidate` alone on multi-objective runs.
4. **Memory-only eval cache** — Set `cache_evaluation_storage="memory"` whenever `run_dir` is enabled to eliminate `pickle` deserialization risk.
5. **External holdout discipline** — Keep `testset` completely out of `optimize_anything` (`test_executions == 0` during search).

## Limitations

- Pinned `gepa==0.1.4` has no built-in `test_set`, `OptimizeAnythingConfig`, or `max_evals` parameter (use `EngineConfig(max_metric_calls=...)` and external holdout gating).
- `GEPAState` stores axis-wise maxima rather than the full non-dominated set; post-hoc non-dominated sorting is required for knee/trade-off selection.
- Noisy evaluators degrade small-minibatch reflection; pair `EpsilonParetoAcceptance` with repeat evaluation (`R >= 3`) on finalists.
