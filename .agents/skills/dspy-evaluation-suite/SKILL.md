---
name: dspy-evaluation-suite
description: "Evaluate DSPy program quality and compare baselines or optimizers with dspy.Evaluate and task-specific metrics."
allowed-tools: Read Write Glob Grep
metadata:
  version: "1.2.0"
  dspy-compatibility: "3.5.0"
---

# DSPy Evaluation Suite

## Goal

Systematically evaluate DSPy programs using built-in and custom metrics with parallel execution.

## When to Use

- Measuring program performance before/after optimization
- Comparing different program variants
- Establishing baselines
- Validating production readiness

## Related Skills

- Use with any optimizer: `dspy-bootstrap-fewshot`, `dspy-miprov2-optimizer`, `dspy-gepa-reflective`
- Evaluate RAG pipelines: `dspy-rag-pipeline`

## Inputs

| Input | Type | Description |
|-------|------|-------------|
| `program` | `dspy.Module` | Program to evaluate |
| `devset` | `list[dspy.Example]` | Evaluation examples |
| `metric` | `callable` | Scoring function |
| `num_threads` | `int` | Parallel threads |

## Outputs

| Output | Type | Description |
|--------|------|-------------|
| `score` | `float` | Average metric score |
| `results` | `list` | Per-example results |

## Workflow

### Phase 1: Setup Evaluator

```python
from dspy.evaluate import Evaluate

evaluator = Evaluate(
    devset=devset,
    metric=my_metric,
    num_threads=8,
    display_progress=True
)
```

### Phase 2: Run Evaluation

```python
result = evaluator(my_program)
print(f"Score: {result.score:.2f}%")
# Access individual results: (example, prediction, score) tuples
for example, pred, score in result.results[:3]:
    print(f"Example: {example.question[:50]}... Score: {score}")
```

## Built-in Metrics

### answer_exact_match

```python
import dspy

# Normalized, case-insensitive comparison
metric = dspy.evaluate.answer_exact_match
```

### SemanticF1

LLM-based semantic evaluation:

```python
from dspy.evaluate import SemanticF1

semantic = SemanticF1()
score = semantic(example, prediction)
```

## Custom Metrics

### Basic Metric

```python
def exact_match(example, pred, trace=None):
    """Returns bool, int, or float."""
    return example.answer.lower().strip() == pred.answer.lower().strip()
```

### Multi-Factor Metric

```python
def quality_metric(example, pred, trace=None):
    """Score based on multiple factors."""
    score = 0.0
    
    # Correctness (50%)
    if example.answer.lower() in pred.answer.lower():
        score += 0.5
    
    # Conciseness (25%)
    if len(pred.answer.split()) <= 20:
        score += 0.25
    
    # Has reasoning (25%)
    if hasattr(pred, 'reasoning') and pred.reasoning:
        score += 0.25
    
    return score
```

### GEPA-Compatible Metric

GEPA metrics MUST return `ScoreWithFeedback(score=..., feedback=..., objective_scores=...)` from
`dspy.teleprompt.gepa.gepa_utils`, NOT a plain tuple or dict.
`ScoreWithFeedback` is a `dspy.Prediction` subclass accepted natively by both `dspy.GEPA` and
`dspy.Evaluate` (no manual `extract_score` adapter is needed). `dspy.Evaluate` runs metrics in
parallel threads and raises `TypeError` if the aggregator receives a plain dict or tuple instead of
a `dspy.Prediction`. The full five-parameter signature is:

```python
from dspy.teleprompt.gepa.gepa_utils import ScoreWithFeedback

def feedback_metric(
    gold,
    pred,
    trace=None,
    pred_name=None,
    pred_trace=None
) -> ScoreWithFeedback:
    """Returns ScoreWithFeedback for GEPA optimizer — NOT a (float, str) tuple."""
    correct = gold.answer.lower() in pred.answer.lower()

    if correct:
        feedback = "Correct answer provided."
    else:
        feedback = f"Expected '{gold.answer}', got '{pred.answer}'"

    return ScoreWithFeedback(score=float(correct), feedback=feedback)
```

## Production Example

```python
import dspy
from dspy.evaluate import Evaluate, SemanticF1
from dspy.teleprompt.gepa.gepa_utils import ScoreWithFeedback
import json
import logging
from typing import Optional
from dataclasses import dataclass

logger = logging.getLogger(__name__)

@dataclass
class EvalSuiteSummary:
    score: float
    num_examples: int
    correct: int
    incorrect: int
    errors: int

def comprehensive_metric(example, pred, trace=None) -> float:
    """Multi-dimensional evaluation metric."""
    scores = []
    
    # 1. Correctness
    if hasattr(example, 'answer') and hasattr(pred, 'answer'):
        correct = example.answer.lower().strip() in pred.answer.lower().strip()
        scores.append(1.0 if correct else 0.0)
    
    # 2. Completeness (answer not empty or error)
    if hasattr(pred, 'answer'):
        complete = len(pred.answer.strip()) > 0 and "error" not in pred.answer.lower()
        scores.append(1.0 if complete else 0.0)
    
    # 3. Reasoning quality (if available)
    if hasattr(pred, 'reasoning'):
        has_reasoning = len(str(pred.reasoning)) > 20
        scores.append(1.0 if has_reasoning else 0.5)
    
    return sum(scores) / len(scores) if scores else 0.0

class EvaluationSuite:
    def __init__(self, devset, num_threads=8):
        self.devset = devset
        self.num_threads = num_threads
    
    def evaluate(self, program, metric=None) -> EvalSuiteSummary:
        """Run full evaluation with detailed results."""
        metric = metric or comprehensive_metric

        evaluator = Evaluate(
            devset=self.devset,
            metric=metric,
            num_threads=self.num_threads,
            display_progress=True
        )

        eval_result = evaluator(program)

        # Extract individual scores from results
        scores = [score for example, pred, score in eval_result.results]
        correct = sum(1 for s in scores if s >= 0.5)
        errors = sum(1 for s in scores if s == 0)

        return EvalSuiteSummary(
            score=eval_result.score,
            num_examples=len(self.devset),
            correct=correct,
            incorrect=len(self.devset) - correct - errors,
            errors=errors
        )
    
    def compare(self, programs: dict, metric=None) -> dict:
        """Compare multiple programs."""
        results = {}
        
        for name, program in programs.items():
            logger.info(f"Evaluating: {name}")
            results[name] = self.evaluate(program, metric)
        
        # Rank by score
        ranked = sorted(results.items(), key=lambda x: x[1].score, reverse=True)
        
        print("\n=== Comparison Results ===")
        for rank, (name, result) in enumerate(ranked, 1):
            print(f"{rank}. {name}: {result.score:.2f}")
        
        return results
    
    def export_report(self, program, output_path: str, metric=None):
        """Export detailed evaluation report."""
        result = self.evaluate(program, metric)
        
        report = {
            "summary": {
                "score": result.score,
                "total": result.num_examples,
                "correct": result.correct,
                "accuracy": result.correct / result.num_examples
            },
            "config": {
                "num_threads": self.num_threads,
                "num_examples": len(self.devset)
            }
        }
        
        with open(output_path, 'w') as f:
            json.dump(report, f, indent=2)
        
        logger.info(f"Report saved to {output_path}")
        return report

# Usage
suite = EvaluationSuite(devset, num_threads=8)

# Single evaluation
result = suite.evaluate(my_program)
print(f"Score: {result.score:.2f}")  # result.score is a 0-100 percentage, not a fraction

# Compare variants
results = suite.compare({
    "baseline": baseline_program,
    "optimized": optimized_program,
    "finetuned": finetuned_program
})
```

## Multi-Axis Metric Design

Production metrics should score on multiple axes with explicit weighting rather than a single boolean. Each axis contributes a weighted float to the final `score`:

```python
def production_metric(gold, pred, trace=None, pred_name=None, pred_trace=None) -> ScoreWithFeedback:
    """Multi-axis metric: correctness + faithfulness + format + cost."""
    score = 0.0
    reasons = []

    # Correctness (50% weight — primary axis)
    correct = gold.answer.lower().strip() in pred.answer.lower().strip()
    score += 0.5 if correct else 0.0
    reasons.append(f"Correctness: {'pass' if correct else 'fail'}")

    # Faithfulness / groundedness (25% weight)
    if hasattr(pred, "reasoning") and pred.reasoning:
        faithful = gold.answer.lower() in pred.reasoning.lower()
        score += 0.25 if faithful else 0.0
        reasons.append(f"Faithfulness: {'pass' if faithful else 'fail'}")

    # Format adherence (15% weight)
    well_formatted = len(pred.answer.split()) <= 50 and not pred.answer.startswith(" ")
    score += 0.15 if well_formatted else 0.0
    reasons.append(f"Format: {'pass' if well_formatted else 'fail'}")

    # Cost / conciseness (10% weight)
    concise = len(pred.answer.split()) <= 20
    score += 0.10 if concise else 0.0
    reasons.append(f"Conciseness: {'pass' if concise else 'fail'}")

    feedback = " | ".join(reasons)
    return ScoreWithFeedback(score=score, feedback=feedback)
```

## EvaluationResult Fields

`dspy.Evaluate.__call__()` returns an `EvaluationResult` object:

- **`.score`** — aggregate float percentage in the 0-100 range (e.g. 67.3), computed as the sum of per-example scores × 100 / dataset size
- **`.results`** — list of `(example, prediction, score)` tuples for per-example inspection

```python
evaluator = dspy.Evaluate(devset=devset, metric=my_metric, num_threads=8)
result = evaluator(my_program)

print(f"Aggregate score: {result.score:.2f}")  # 0-100 percentage

# Per-example inspection
for example, pred, score in result.results[:5]:
    print(f"  Score={score:.2f} | Q: {example.question[:40]}...")
```

## CI pytest Fixture Pattern

Use this pattern for reproducible evaluation in CI:

```python
import pytest
import dspy
import os

@pytest.fixture(scope="session")
def dspy_lm():
    """Session-scoped LM fixture; DSPy disk cache avoids repeated API calls."""
    os.environ.setdefault("DSPY_CACHEDIR", ".dspy_cache")
    lm = dspy.LM("openai/gpt-4o-mini")
    dspy.configure(lm=lm)
    return lm

def test_program_quality(dspy_lm, devset, my_program):
    evaluator = dspy.Evaluate(
        devset=devset,
        metric=production_metric,
        num_threads=4,
        save_as_json="eval_results.json"  # writes per-example results to this file
    )
    result = evaluator(my_program)

    # Fail CI if score drops below threshold
    assert result.score >= 70.0, (
        f"Quality regression: score {result.score:.2f} below 70.0 threshold"
    )
```

- **`DSPY_CACHEDIR`**: Caches LM responses on disk; subsequent CI runs for the same inputs are free.
- **`save_as_json="eval_results.json"`**: Writes per-example results to the given file for audit trails and score history.
- **Threshold assertion**: The test fails (not just warns) when `result.score` drops below the recorded threshold.

## Best Practices

1. **Hold out test data** - Never optimize on evaluation set
2. **Multi-axis metrics** - Combine correctness, faithfulness, format, cost (see above)
3. **Statistical significance** - Use enough examples (100+)
4. **Track over time** - Version control evaluation results; use `save_as_json="eval_results.json"` for artifacts
5. **GEPA metrics** - Always return `ScoreWithFeedback(score, feedback)`, never a bare tuple or dict

## Limitations

- Metrics are task-specific; no universal measure
- SemanticF1 requires LLM calls (cost)
- Parallel evaluation can hit rate limits
- Edge cases may not be captured

## Official Documentation

- **DSPy Documentation**: https://dspy.ai/
- **DSPy GitHub**: https://github.com/stanfordnlp/dspy
- **Evaluation API**: https://dspy.ai/api/evaluation/
- **Metrics Guide**: https://dspy.ai/learn/evaluation/metrics/

## Sources

Enriched with content from [intertwine/dspy-agent-skills](https://github.com/intertwine/dspy-agent-skills) `dspy-evaluation-harness` (MIT, Copyright 2026 Bryan Young).
