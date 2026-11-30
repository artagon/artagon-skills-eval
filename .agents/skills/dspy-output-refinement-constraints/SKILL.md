---
name: dspy-output-refinement-constraints
description: "Validate and improve DSPy outputs with Refine or BestOfN when format, content, or quality constraints require multiple generation attempts."
allowed-tools: Read Write Glob Grep
metadata:
  version: "1.2.0"
  dspy-compatibility: "3.5.0"
---

# DSPy Output Refinement & Constraints

## Goal

Improve output quality using iterative refinement (dspy.Refine) and best-of-N selection (dspy.BestOfN) with custom constraint validation.

## When to Use

- Outputs need format validation (JSON, specific structure)
- Length constraints (max tokens, word count)
- Content requirements (must include X, avoid Y)
- Quality improvement through multiple attempts
- Replacing deprecated Assert/Suggest patterns

## Related Skills

- Design signatures: `dspy-signature-designer`
- Optimize programs: `dspy-miprov2-optimizer`
- Evaluate quality: `dspy-evaluation-suite`

## Inputs

| Input | Type | Description |
|-------|------|-------------|
| `module` | `dspy.Module` | Module to refine |
| `reward_fn` | `callable` | Constraint validation function |
| `N` | `int` | Number of attempts |
| `threshold` | `float` | Minimum reward to accept |

## Outputs

| Output | Type | Description |
|--------|------|-------------|
| `refined_output` | `dspy.Prediction` | Validated, refined result |

## Workflow

### Phase 1: dspy.Refine for Iterative Improvement

Refine iteratively improves outputs across multiple attempts:

```python
import dspy

dspy.configure(lm=dspy.LM("openai/gpt-4o-mini"))

# Base module
summarizer = dspy.ChainOfThought("document -> summary: str")

# Reward function: checks constraints
def summary_reward(args, pred):
    summary = pred.summary
    word_count = len(summary.split())

    if word_count > 100 or len(summary) < 50:
        return 0.0
    if "important" not in summary.lower():
        return 0.5
    return 1.0

# Refine module
refined_summarizer = dspy.Refine(
    module=summarizer,
    reward_fn=summary_reward,
    N=3,
    threshold=1.0
)

# Use it
result = refined_summarizer(document="Long document text here...")
print(result.summary)
```

DSPy 3.5 notes: `Refine` and `BestOfN` accept an optional `fail_count`
(default `N`), the number of failed attempts tolerated before the error is
re-raised. `Refine` does more than retry: after each attempt below `threshold`,
it runs an `OfferFeedback` LM call via `_get_adapter()` (which defaults to
`XMLAdapter(use_native_function_calling=True)` in DSPy 3.5.0, so pin `adapter=`
inside `dspy.context(...)` when you require `ChatAdapter`) and passes the
advice as a `hint_` input on the next attempt while formatting `Reasoning`
values safely.

### Phase 2: dspy.BestOfN for Selection

Generate N outputs and pick the best:

```python
import dspy

def json_reward(args, pred):
    """Validate JSON format and fields."""
    import json
    try:
        data = json.loads(pred.output)
        if not {'name', 'age', 'email'}.issubset(data.keys()):
            return 0.3
        if '@' not in data.get('email', ''):
            return 0.5
        return 1.0
    except json.JSONDecodeError:
        return 0.0

# BestOfN: try 5 times, pick best
extractor = dspy.Predict("text -> output: str")
best_extractor = dspy.BestOfN(module=extractor, reward_fn=json_reward, N=5, threshold=1.0)

result = best_extractor(text="John Doe, 30 years old, john@example.com")
print(result.output)  # Best valid JSON
```

### Phase 3: Multi-Constraint Reward Functions

Complex validation with scoring:

```python
import dspy
import re

def comprehensive_reward(args, pred):
    """Validate format, length, and content."""
    text = pred.answer
    score = 0.0

    # Length: 50-150 words (33%)
    word_count = len(text.split())
    if 50 <= word_count <= 150:
        score += 0.33

    # Format: capitalized, ends with period (33%)
    if re.match(r'^[A-Z]', text) and text.endswith('.'):
        score += 0.33

    # Content: required terms present (34%)
    if all(term in text.lower() for term in ['data', 'analysis']):
        score += 0.34

    return score

# Use with Refine
qa = dspy.ChainOfThought("question -> answer: str")
refined_qa = dspy.Refine(module=qa, reward_fn=comprehensive_reward, N=4, threshold=0.9)

result = refined_qa(question="What is data science?")
```

## Production Example

```python
import dspy
import json
import logging

logger = logging.getLogger(__name__)

class StructuredExtractor(dspy.Module):
    """Extract structured data with validation."""

    def __init__(self):
        self.extractor = dspy.Predict(
            "text -> json_output: str"
        )
        self.refined = dspy.Refine(
            module=self.extractor,
            reward_fn=self.validation_reward,
            N=3,
            threshold=0.9
        )

    def validation_reward(self, args, pred):
        """Validate JSON structure and business logic."""
        try:
            data = json.loads(pred.json_output)
            score = 0.0

            # Required fields
            if {'product', 'price', 'quantity'}.issubset(data.keys()):
                score += 0.4

            # Type validation
            if isinstance(data.get('price'), (int, float)) and data['price'] > 0:
                score += 0.3
            if isinstance(data.get('quantity'), int) and data['quantity'] > 0:
                score += 0.3

            return score
        except (json.JSONDecodeError, TypeError) as e:
            logger.warning(f"Validation failed: {e}")
            return 0.0

    def forward(self, text: str):
        try:
            return self.refined(text=text)
        except Exception as e:
            logger.error(f"Extraction failed: {e}")
            return dspy.Prediction(json_output='{}')

# Usage
extractor = StructuredExtractor()
result = extractor(text="iPhone 15, $999, quantity: 50")
print(result.json_output)
```

## Pre-Rollout `SKILL.md` Validation & Anti-Goodhart Gate

When optimizing agent skills with `dspy-optimize-anything` or `dspy-gepa-reflective`, wrap candidate description or body proposals in `dspy.Refine(N=3, threshold=1.0)` so broken or over-stuffed mutations are repaired *before* spending expensive CLI rollouts:

```python
import dspy

class ProposeSkillDescription(dspy.Signature):
    """Rewrite a concise agentskills.io SKILL.md description to improve routing recall
    while keeping explicit negative boundaries against listed sibling skills."""

    current_description: str = dspy.InputField()
    sibling_confusions: str = dspy.InputField(desc="Nonce-fenced sibling-catalog confusion diagnostics")
    rejected_edits: str = dspy.InputField(desc="SkillOpt rejected-edit buffer: last K failed rewrites")
    revised_description: str = dspy.OutputField(desc="Single plain-text paragraph, <= 1024 chars, no XML")

def skill_description_preflight(args: dict, pred: dspy.Prediction) -> float:
    desc = str(getattr(pred, "revised_description", "") or "").strip()
    checks = [
        1 <= len(desc) <= 1024,                       # agentskills.io hard length limit
        "<" not in desc and ">" not in desc,          # zero XML tags
        desc.count(",") <= 8,                         # anti-Goodhart keyword-stuffing guard
        not overlaps_sibling_trigger(desc),           # sibling-catalog boundary check
        edit_distance_ratio(args["current_description"], desc) <= 0.45,  # SkillOpt step cap
    ]
    return sum(checks) / len(checks)

# Always pin explicit adapter= under DSPy 3.5.0 inside dspy.context(...)
gated_proposer = dspy.Refine(
    module=dspy.Predict(ProposeSkillDescription),
    N=3,
    reward_fn=skill_description_preflight,
    threshold=1.0,
    fail_count=3,
)
```

Combine this pre-rollout static gate with sibling-catalog routing evaluation (preventing ACT-R fan-effect cannibalization), a `SkillOpt` rejected-edit buffer to stop oscillatory edits, and body line-count limits (`< 500` lines).

## Migration from Assert/Suggest

DSPy 2.6+ deprecates `dspy.Assert`/`dspy.Suggest`. Use Refine with reward functions:

```python
# Old: dspy.Assert(len(output) < 100, "Too long")
# New:
def reward(args, pred):
    return 1.0 if len(pred.output) < 100 else 0.0

refined = dspy.Refine(module=module, reward_fn=reward, N=3, threshold=1.0)
```

## Best Practices

1. **Score gradually** - Use 0.0-1.0 range, not binary pass/fail
2. **Multiple constraints** - Weight each constraint (e.g., 25% each for 4 checks)
3. **Handle exceptions** - Reward functions should never raise, return 0.0 on error
4. **Limit attempts** - 3-5 attempts for Refine, 5-10 for BestOfN
5. **Log failures** - Track which constraints fail most often

## Limitations

- Each attempt costs an additional LLM call
- Reward functions don't receive feedback prompts (unlike GEPA)
- BestOfN is expensive (N × cost)
- No automatic constraint learning (manual reward design)
- Refine may not improve if base module is fundamentally wrong

## Official Documentation

- **DSPy Documentation**: https://dspy.ai/
- **DSPy GitHub**: https://github.com/stanfordnlp/dspy
- **Refine Module**: https://dspy.ai/api/modules/Refine/
