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
    CodexPrefixRule,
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


def _matches_rule_identity(
    matched_rules: Sequence[object],
    rule: CodexPrefixRule,
    expected_prefix: tuple[str, ...] | None,
) -> bool:
    for item in matched_rules:
        if not isinstance(item, dict):
            continue
        inner = cast("dict[str, object]", item).get("prefixRuleMatch")
        if not isinstance(inner, dict):
            continue
        match_obj = cast("dict[str, object]", inner)
        prefix = match_obj.get("matchedPrefix")
        if (
            match_obj.get("decision") == rule.decision
            and match_obj.get("justification") == rule.justification
            and isinstance(prefix, list)
            and (expected_prefix is None or tuple(cast("list[object]", prefix)) == expected_prefix)
        ):
            return True
    return False


def _assert_vector_result(
    payload: Mapping[str, object],
    *,
    rule: CodexPrefixRule,
    bundles: Sequence[CodexExecPolicyBundle],
    argv: tuple[str, ...],
    expect_rule_match: bool,
) -> None:
    matched_rules = cast("list[object]", payload["matchedRules"])
    expected_prefix = matched_prefix_for_pattern(rule.pattern, argv) if expect_rule_match else None
    has_identity = _matches_rule_identity(matched_rules, rule, expected_prefix)
    if expect_rule_match and not has_identity:
        raise DomainError(
            "codex execpolicy check missed expected rule pattern identity on match vector",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={
                "codex_engine": "failed_decision_mismatch",
                "expected_decision": rule.decision,
            },
        )
    if not expect_rule_match and has_identity:
        raise DomainError(
            "codex execpolicy check unexpectedly matched rule identity on not_match vector",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"codex_engine": "failed_decision_mismatch"},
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
                for vec in rule.match:
                    payload = _invoke_codex_check(
                        resolved_bin,
                        rule_flags,
                        vec,
                        cwd=tmp_dir,
                        env=clean_env,
                        timeout_s=timeout_s,
                    )
                    _assert_vector_result(
                        payload, rule=rule, bundles=bundles, argv=vec, expect_rule_match=True
                    )
                    checked += 1
                for vec in rule.not_match:
                    payload = _invoke_codex_check(
                        resolved_bin,
                        rule_flags,
                        vec,
                        cwd=tmp_dir,
                        env=clean_env,
                        timeout_s=timeout_s,
                    )
                    _assert_vector_result(
                        payload, rule=rule, bundles=bundles, argv=vec, expect_rule_match=False
                    )
                    checked += 1
    return CodexEngineResult(status="passed", checked_vectors=checked)


__all__ = [
    "CODEX_ENGINE_TIMEOUT_S",
    "CodexEngineResult",
    "verify_codex_execpolicies",
]
