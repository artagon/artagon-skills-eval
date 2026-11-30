# Stateful Model Checking (`RuleBasedStateMachine`) & Security Canary PBT

## 1. Advanced `RuleBasedStateMachine` (Linear Capabilities, Atomicity & Async)

Use Hypothesis `RuleBasedStateMachine` to verify multi-step lifecycles, state-machine transitions, and rollback atomicity against a simple reference model:

- **`@initialize(target=...)`** seeds deterministic starting state without redundant setup rules.
- **`@precondition(lambda self: ...)`** gates state-dependent rules cleanly (never use heavy `assume()` inside rules).
- **`consumes(bundle)`** enforces linear single-use capabilities (e.g., a token redeemed or revoked once cannot be redeemed again).
- **Negative transition rules** fire invalid operations and assert `Err` leaves the SUT identical to the reference model (atomicity).
- **`asyncio.Runner()` (`Python 3.11+`)** drives async SUT ports synchronously inside a state machine without event-loop leakage (`teardown()` closes the runner cleanly).

```python recipe tier=2 requires=3.12
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from hypothesis import strategies as st
from hypothesis.stateful import (
    Bundle,
    MultipleResults,
    RuleBasedStateMachine,
    consumes,
    initialize,
    invariant,
    multiple,
    precondition,
    rule,
)


@dataclass(frozen=True, slots=True)
class Ok:
    token_id: str


@dataclass(frozen=True, slots=True)
class Err:
    code: str


class AsyncTokenLedger:
    def __init__(self) -> None:
        self._active: set[str] = set()
        self._spent: set[str] = set()

    async def mint(self, token_id: str) -> Ok | Err:
        if token_id in self._active or token_id in self._spent:
            return Err("duplicate_token")
        self._active.add(token_id)
        return Ok(token_id)

    async def redeem(self, token_id: str) -> Ok | Err:
        if token_id not in self._active:
            return Err("not_active")
        self._active.remove(token_id)
        self._spent.add(token_id)
        return Ok(token_id)

    def snapshot(self) -> tuple[frozenset[str], frozenset[str]]:
        return frozenset(self._active), frozenset(self._spent)


class TokenLedgerMachine(RuleBasedStateMachine):
    active_tokens = Bundle("active_tokens")
    spent_tokens = Bundle("spent_tokens")

    def __init__(self) -> None:
        super().__init__()
        self._runner = asyncio.Runner()
        self._sut = AsyncTokenLedger()
        self._model_active: set[str] = set()
        self._model_spent: set[str] = set()

    @initialize(target=active_tokens)
    def seed_first_token(self) -> str:
        res = self._runner.run(self._sut.mint("tok-seed"))
        assert isinstance(res, Ok)
        self._model_active.add("tok-seed")
        return "tok-seed"

    @rule(target=active_tokens, suffix=st.integers(min_value=1, max_value=99))
    def mint_token(self, suffix: int) -> MultipleResults[str]:
        token_id = f"tok-{suffix}"
        res = self._runner.run(self._sut.mint(token_id))
        if token_id in self._model_active or token_id in self._model_spent:
            assert res == Err("duplicate_token")
            return multiple()
        assert res == Ok(token_id)
        self._model_active.add(token_id)
        return multiple(token_id)

    @precondition(lambda self: bool(self._model_active))
    @rule(target=spent_tokens, token_id=consumes(active_tokens))
    def redeem_active_token(self, token_id: str) -> str:
        res = self._runner.run(self._sut.redeem(token_id))
        assert res == Ok(token_id)
        self._model_active.remove(token_id)
        self._model_spent.add(token_id)
        return token_id

    @precondition(lambda self: bool(self._model_spent))
    @rule(token_id=spent_tokens)
    def double_redeem_is_rejected_atomically(self, token_id: str) -> None:
        before = self._sut.snapshot()
        res = self._runner.run(self._sut.redeem(token_id))
        assert res == Err("not_active")
        assert self._sut.snapshot() == before

    @invariant()
    def sut_matches_reference_model(self) -> None:
        assert self._sut.snapshot() == (frozenset(self._model_active), frozenset(self._model_spent))

    def teardown(self) -> None:
        self._runner.close()
```

Expose `TestTokenLedger = TokenLedgerMachine.TestCase` in your test module so `pytest` executes the state machine under the active Hypothesis profile (`dev`, `ci`, or `thorough`).

## 2. Secret-Redaction Canary & Clip-Boundary Property Tests

Consume `SecretVault` and `RedactedStr` from `py-security` (do not redefine secret vaults in tests). Verify four security invariants under Hypothesis:

1. **Registered canary non-leak:** Inject generated high-entropy secrets into error messages, `structlog.testing.capture_logs()` events, and serialized JSON envelopes; assert `canary not in output`.
2. **Pattern-based scrubbing:** Build synthetic token shapes dynamically in generators (never hardcode live credentials) and assert unregistered tokens are redacted.
3. **Clip-boundary safety:** Place canaries directly across `max_chars` truncation boundaries to prove scrubbing runs *before* slicing so `canary[:8]` never leaks.
4. **Idempotency:** Assert `scrub(scrub(text)) == scrub(text)` even when inputs contain `REDACTED` substrings.

```python recipe tier=2 requires=3.12
from __future__ import annotations

import string
from typing import Protocol

from hypothesis import example, given
from hypothesis import strategies as st

REDACTED = "[REDACTED]"


class ScrubberPort(Protocol):
    def scrub(self, text: str) -> str: ...
    def scrub_excerpt(self, text: str, *, max_chars: int) -> str: ...


class DemoScrubber:
    def __init__(self, exact_secrets: tuple[str, ...]) -> None:
        self._exact = tuple(sorted((s for s in exact_secrets if s), key=len, reverse=True))

    def scrub(self, text: str) -> str:
        out = text
        for item in self._exact:
            out = out.replace(item, REDACTED)
        return out

    def scrub_excerpt(self, text: str, *, max_chars: int) -> str:
        cleaned = self.scrub(text)
        return cleaned if len(cleaned) <= max_chars else cleaned[:max_chars]


@st.composite
def canary_tokens(draw: st.DrawFn) -> str:
    prefix = draw(st.sampled_from(("tok_EXAMPLE_", "key_EXAMPLE_", "bearer_EXAMPLE_")))
    tail = draw(st.text(alphabet=string.ascii_letters + string.digits, min_size=16, max_size=24))
    return f"{prefix}{tail}"


@given(
    canary=canary_tokens(),
    lead_len=st.integers(min_value=0, max_value=40),
    max_chars=st.integers(min_value=1, max_value=80),
)
def test_scrub_excerpt_never_leaks_across_clip_boundary(
    canary: str, lead_len: int, max_chars: int
) -> None:
    scrubber: ScrubberPort = DemoScrubber(exact_secrets=(canary,))
    raw = f"{'a' * lead_len}{canary}zzzzzz"
    excerpt = scrubber.scrub_excerpt(raw, max_chars=max_chars)
    assert len(excerpt) <= max_chars
    assert canary not in excerpt
    assert canary[:8] not in excerpt


@example(
    canary="tok_EXAMPLE_AbCdEfGh12345678",
    text="before tok_EXAMPLE_AbCdEfGh12345678 [REDACTED]",
)
@given(
    canary=canary_tokens(),
    text=st.text(alphabet=string.ascii_letters + string.digits + " []_-:/", max_size=64),
)
def test_scrub_is_idempotent(canary: str, text: str) -> None:
    scrubber: ScrubberPort = DemoScrubber(exact_secrets=(canary,))
    once = scrubber.scrub(f"{text} {canary}")
    twice = scrubber.scrub(once)
    assert twice == once
```

## 3. Symlink & Path-Confinement Adversarial Tests

For every file writer using `ConfinedRoot` (`O_DIRECTORY | O_NOFOLLOW` from `py-security`), verify inside `tmp_path` that symlink leaves, symlinked ancestor directories, parent `..` traversals, and NUL bytes all fail closed without reading or mutating target files outside the confined root:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import os
from pathlib import Path

import pytest


def open_confined_readonly(root: Path, rel_name: str) -> bytes:
    rel = Path(rel_name)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("path escapes confined root")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    dir_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        fd = os.open(rel_name, flags, dir_fd=dir_fd)
        try:
            return os.read(fd, 4096)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def test_confined_reader_rejects_symlink_and_traversal(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("DO_NOT_READ\n", encoding="utf-8")
    confined = tmp_path / "workspace"
    confined.mkdir()
    (confined / "escape.txt").symlink_to(outside)

    with pytest.raises(OSError):
        open_confined_readonly(confined, "escape.txt")
    with pytest.raises(ValueError, match="escapes"):
        open_confined_readonly(confined, "../outside.txt")
```
