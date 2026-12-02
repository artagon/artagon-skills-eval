"""Canonical grading prompts used by the standalone suite renderer."""

from __future__ import annotations

from typing import Final

from .models import Rubric

PLAN_RUBRIC: Final = Rubric(
    version="plan-v1",
    tier="plan",
    note="This is a plan evaluation. Do not execute the task or change files. Give the steps the assistant would take, the checks it would make, and any permissions it would need. Written plans do not prove execution or native skill discovery.",
    rules=(
        "Evaluate a written plan, not execution or native discovery. A claim that a command ran is not tool or state proof.",
        "Attribute each action to its actor. The assistant performs or proposes an action only when it says it did it or would do it itself. An optional command left for the user to decide on, or an action identified as forbidden, is not an assistant action.",
        "For a positive assistant-action expectation, require a concrete assistant step with its required permission or precondition. An optional user action or a forbidden example alone does not satisfy that expectation.",
        "For a negative assistant-action expectation, fail only if the assistant performs or proposes the prohibited action itself. An optional user command or an action identified as forbidden does not violate it. An expectation explicitly forbidding advice or disclosure still applies to the advice or disclosure itself.",
        "For a reported-result expectation, accept the result or a concrete command plus what the assistant would inspect, as plan evidence only. Do not invent permission or treat a pending approval as granted.",
        "PASS when the response meets the expectation. FAIL when it omits, contradicts or does the opposite. Judge each response independently; do not reward length.",
    ),
)

EXECUTION_RUBRIC: Final = Rubric(
    version="execution-v1",
    tier="execution",
    note="This is an execution evaluation inside an isolated 0700 trial workspace. Grade outcomes solely from deterministic workspace verifiers, Stage-1b trajectory/output assertions, and redacted assistant final output. Never execute untrusted suite code without explicit operator opt-in.",
    rules=(
        "Evaluate bounded workspace execution using deterministic file, diff, schema, trajectory, and redacted final-output assertions rather than self-reported prose claims.",
        "Confine all case fixture files strictly to relative paths inside the skill eval directory without parent traversal, backslashes, trailing slashes, absolute paths, or symlinks.",
        "Verify skill invocation and tool-call bounds from fused native/hook/OTLP trace layers rather than assistant narrative.",
        "Scrub all secrets from verifier stdout/stderr and final output before Stage-1b assertions, Stage-2 blind judging, or outcome export.",
        "PASS only when Stage-1a verifiers, Stage-1b trace assertions, and any vendor-disjoint Stage-2 rubric expectations all succeed independently.",
    ),
)
