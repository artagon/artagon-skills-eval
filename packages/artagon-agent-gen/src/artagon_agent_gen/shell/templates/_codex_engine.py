"""Staged 0600 Codex execpolicy verification runner with sanitized env and timeout."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.codex_execpolicy import (
    CodexExecPolicyBundle,
    combined_codex_decision,
    matched_prefix_for_pattern,
)
from artagon_agent_gen.shell._fs_ops import TMP_OPEN_FLAGS

CODEX_ENGINE_TIMEOUT_S: Final[int] = 30
_ALLOWED_ENV_KEYS: Final[tuple[str, ...]] = ("PATH", "LANG", "LC_ALL", "LC_CTYPE")


@dataclass(frozen=True, slots=True, kw_only=True)
class CodexEngineResult:
    """Redacted summary of staged Codex execpolicy verification."""

    status: str
    checked_vectors: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "checked_vectors": self.checked_vectors,
        }


def _build_sanitized_codex_env(
    base_env: Mapping[str, str],
    tmp_dir: Path,
) -> dict[str, str]:
    clean: dict[str, str] = {
        "HOME": str(tmp_dir),
        "TMPDIR": str(tmp_dir),
    }
    for key in _ALLOWED_ENV_KEYS:
        val = base_env.get(key)
        if val is not None:
            clean[key] = val
    return clean


def _stage_codex_snapshots(
    tmp_dir: Path,
    snapshots: Sequence[tuple[str, bytes]],
) -> tuple[str, ...]:
    flags: list[str] = []
    for name, payload in snapshots:
        dst = tmp_dir / name
        fd = os.open(dst, TMP_OPEN_FLAGS, 0o600)
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                view = view[written:]
        finally:
            os.close(fd)
        flags.extend(("--rules", str(dst)))
    return tuple(flags)


def _invoke_codex_check(
    codex_bin: str,
    rule_flags: Sequence[str],
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: int,
) -> dict[str, object]:
    cmd = (codex_bin, "execpolicy", "check", *rule_flags, "--", *argv)
    try:
        proc = subprocess.run(  # noqa: S603 - explicit validated local codex binary with -- delimiter
            cmd,
            cwd=cwd,
            env=dict(env),
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DomainError(
            f"codex execpolicy check timed out after {timeout_s}s",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
            details={"codex_engine": "failed_timeout", "timeout_s": timeout_s},
        ) from exc
    except OSError as exc:
        raise DomainError(
            "codex execpolicy invocation failed",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
            details={"codex_engine": "failed_exec"},
        ) from exc
    if proc.returncode != 0:
        raise DomainError(
            f"codex execpolicy check failed (exit {proc.returncode})",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"codex_engine": "failed_engine", "returncode": proc.returncode},
        )
    try:
        raw = cast("object", json.loads(proc.stdout.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DomainError(
            "codex execpolicy check returned malformed JSON output",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
            details={"codex_engine": "failed_malformed_output"},
        ) from exc
    if not isinstance(raw, dict):
        raise DomainError(
            "codex execpolicy check output must be a JSON object",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
            details={"codex_engine": "failed_malformed_output"},
        )
    raw_dict = cast("dict[str, object]", raw)
    if not isinstance(raw_dict.get("matchedRules"), list):
        raise DomainError(
            "codex execpolicy check output missing matchedRules list",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
            details={"codex_engine": "failed_malformed_output"},
        )
    return raw_dict


type _MatchIdentity = tuple[tuple[str, ...], str, str]


def _expected_match_identities(
    bundles: Sequence[CodexExecPolicyBundle],
    argv: Sequence[str],
) -> frozenset[_MatchIdentity]:
    expected: set[_MatchIdentity] = set()
    for bundle in bundles:
        for rule in bundle.rules:
            prefix = matched_prefix_for_pattern(rule.pattern, argv)
            if prefix is not None:
                expected.add((prefix, rule.decision, rule.justification))
    return frozenset(expected)


def _parse_observed_identities(matched_rules: Sequence[object]) -> frozenset[_MatchIdentity]:
    observed: set[_MatchIdentity] = set()
    for item in matched_rules:
        if not isinstance(item, dict):
            raise DomainError(
                "codex execpolicy check returned non-object matchedRules entry",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
                details={"codex_engine": "failed_malformed_output"},
            )
        inner = cast("dict[str, object]", item).get("prefixRuleMatch")
        if not isinstance(inner, dict):
            raise DomainError(
                "codex execpolicy check returned matchedRules entry without prefixRuleMatch",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
                details={"codex_engine": "failed_malformed_output"},
            )
        match_obj = cast("dict[str, object]", inner)
        prefix = match_obj.get("matchedPrefix")
        decision = match_obj.get("decision")
        justification = match_obj.get("justification")
        if (
            not isinstance(prefix, list)
            or not all(isinstance(tok, str) for tok in cast("list[object]", prefix))
            or not isinstance(decision, str)
            or not isinstance(justification, str)
        ):
            raise DomainError(
                "codex execpolicy check returned malformed prefixRuleMatch identity",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
                details={"codex_engine": "failed_malformed_output"},
            )
        observed.add((tuple(cast("list[str]", prefix)), decision, justification))
    return frozenset(observed)


def _assert_vector_result(
    payload: Mapping[str, object],
    *,
    bundles: Sequence[CodexExecPolicyBundle],
    argv: tuple[str, ...],
) -> None:
    matched_rules = cast("list[object]", payload["matchedRules"])
    expected_ids = _expected_match_identities(bundles, argv)
    observed_ids = _parse_observed_identities(matched_rules)
    if observed_ids != expected_ids:
        raise DomainError(
            "codex execpolicy check matched rule identities did not match expected policy set",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={
                "codex_engine": "failed_decision_mismatch",
                "expected_match_count": len(expected_ids),
                "observed_match_count": len(observed_ids),
            },
        )
    expected_combined = combined_codex_decision(bundles, argv)
    observed_decision = payload.get("decision")
    if observed_decision != expected_combined:
        raise DomainError(
            "codex execpolicy check combined decision did not match expected policy precedence",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={
                "codex_engine": "failed_decision_mismatch",
                "expected_decision": expected_combined,
                "observed_decision": str(observed_decision)
                if observed_decision is not None
                else None,
            },
        )


def verify_codex_execpolicies(
    bundles: Sequence[CodexExecPolicyBundle],
    snapshots: Sequence[tuple[str, bytes]],
    *,
    require_codex: bool,
    base_env: Mapping[str, str],
    codex_bin: str | None = None,
    timeout_s: int = CODEX_ENGINE_TIMEOUT_S,
) -> CodexEngineResult:
    """Verify staged .rules snapshots via live `codex execpolicy check` (patterns + precedence)."""
    if not bundles or not snapshots:
        if require_codex:
            raise DomainError(
                "codex execpolicy check required (--require-codex) but bundle has no exec_policies",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
                details={"codex_engine": "failed_empty"},
            )
        return CodexEngineResult(status="skipped_empty", checked_vectors=0)
    resolved_bin = (
        codex_bin if codex_bin is not None else shutil.which("codex", path=base_env.get("PATH"))
    )
    if resolved_bin is None:
        if require_codex:
            raise DomainError(
                "codex binary is required (--require-codex) but was not found on PATH",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
                details={"codex_engine": "failed_missing"},
            )
        return CodexEngineResult(status="skipped_absent", checked_vectors=0)
    checked = 0
    with tempfile.TemporaryDirectory(prefix="ag-codex-rules-") as raw_tmp:
        tmp_dir = Path(raw_tmp)
        os.chmod(tmp_dir, 0o700)
        rule_flags = _stage_codex_snapshots(tmp_dir, snapshots)
        clean_env = _build_sanitized_codex_env(base_env, tmp_dir)
        for bundle in bundles:
            for rule in bundle.rules:
                for vec in (*rule.match, *rule.not_match):
                    payload = _invoke_codex_check(
                        resolved_bin,
                        rule_flags,
                        vec,
                        cwd=tmp_dir,
                        env=clean_env,
                        timeout_s=timeout_s,
                    )
                    _assert_vector_result(payload, bundles=bundles, argv=vec)
                    checked += 1
    return CodexEngineResult(status="passed", checked_vectors=checked)


__all__ = [
    "CODEX_ENGINE_TIMEOUT_S",
    "CodexEngineResult",
    "verify_codex_execpolicies",
]
