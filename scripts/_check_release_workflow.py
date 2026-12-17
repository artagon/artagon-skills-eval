"""Pure-stdlib structural verifier for `.github/workflows/release.yml` Codex rules gate."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Final, NoReturn, cast

_CODEX_ENV_TO_LOCK: Final[tuple[tuple[str, str], ...]] = (
    ("CODEX_RELEASE_TAG", "tag"),
    ("CODEX_ASSET_NAME", "asset"),
    ("CODEX_ASSET_BIN", "binary"),
    ("CODEX_ASSET_SHA256", "sha256"),
)


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:idx].rstrip()
    return line.rstrip()


def _extract_job_blocks(workflow_text: str) -> dict[str, list[str]]:
    jobs: dict[str, list[str]] = {}
    in_jobs = False
    current_job: str | None = None
    for raw_line in workflow_text.splitlines():
        if not in_jobs:
            if raw_line.rstrip() == "jobs:":
                in_jobs = True
            continue
        if raw_line and not raw_line.startswith(" "):
            break
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$", raw_line)
        if match is not None:
            job_name = match.group(1)
            current_job = job_name
            jobs[job_name] = []
            continue
        if current_job is not None:
            jobs[current_job].append(raw_line)
    return jobs


def _parse_job_needs(job_lines: list[str]) -> tuple[str, ...]:
    needs: list[str] = []
    collecting_list = False
    for raw_line in job_lines:
        clean = _strip_yaml_comment(raw_line)
        if not clean.strip():
            continue
        if collecting_list:
            item_match = re.match(r"^      -\s+([A-Za-z0-9_-]+)\s*$", clean)
            if item_match is not None:
                needs.append(item_match.group(1))
                continue
            collecting_list = False
        inline_list = re.match(r"^    needs:\s*\[([^\]]*)\]\s*$", clean)
        if inline_list is not None:
            return tuple(tok.strip() for tok in inline_list.group(1).split(",") if tok.strip())
        inline_scalar = re.match(r"^    needs:\s+([A-Za-z0-9_-]+)\s*$", clean)
        if inline_scalar is not None:
            return (inline_scalar.group(1),)
        if re.match(r"^    needs:\s*$", clean) is not None:
            collecting_list = True
    return tuple(needs)


def _extract_env_map(job_lines: list[str]) -> dict[str, str]:
    env_map: dict[str, str] = {}
    for raw_line in job_lines:
        clean = _strip_yaml_comment(raw_line)
        match = re.match(r'^\s+(CODEX_[A-Z0-9_]+):\s*["\']?([^"\']+)["\']?\s*$', clean)
        if match is not None:
            env_map[match.group(1)] = match.group(2).strip()
    return env_map


def _collect_block_line(raw_line: str, block_indent: int, bodies: list[str]) -> bool:
    if not raw_line.strip():
        bodies.append("")
        return True
    if len(raw_line) - len(raw_line.lstrip(" ")) > block_indent:
        if not raw_line.lstrip().startswith("#"):
            bodies.append(raw_line)
        return True
    return False


def _extract_executed_run_bodies(job_lines: list[str]) -> str:
    """Extract strictly executed `run:` shell bodies (excluding step `name:` and `#` comments)."""
    bodies: list[str] = []
    block_indent: int | None = None
    for raw_line in job_lines:
        if block_indent is not None:
            if _collect_block_line(raw_line, block_indent, bodies):
                continue
            block_indent = None
        clean = _strip_yaml_comment(raw_line)
        run_match = re.match(r"^(\s+)run:\s*(.*)$", clean)
        if run_match is None:
            continue
        rhs = run_match.group(2).strip()
        if rhs in ("|", "|-", "|+", ">", ">-", ">+"):
            block_indent = len(run_match.group(1))
        elif rhs:
            bodies.append(rhs)
    return "\n".join(bodies)


def _check_unconditional_job(
    job_name: str,
    job_lines: list[str],
    fail: Callable[[str], NoReturn],
) -> None:
    """Reject `continue-on-error` or `if:` clauses that can skip or mute a required gate job."""
    for raw_line in job_lines:
        clean = _strip_yaml_comment(raw_line)
        if re.match(r"^\s+continue-on-error:\s*(?!false\s*$).+$", clean, re.IGNORECASE):
            fail(f"release.yml job '{job_name}' forbids continue-on-error")
        if re.match(r"^\s+(?:-\s+)?if:\s*.+$", clean):
            fail(f"release.yml job '{job_name}' forbids conditional 'if:' skipping on gate steps")


def _check_publish_condition(publish_lines: list[str], fail: Callable[[str], NoReturn]) -> None:
    for raw_line in publish_lines:
        clean = _strip_yaml_comment(raw_line)
        if re.match(r"^    if:\s*", clean) and re.search(
            r"\b(?:always|failure|cancelled)\s*\(", clean
        ):
            fail(
                "release.yml publish 'if:' must not bypass needs via always()/failure()/cancelled()"
            )


def _check_codex_pins_against_lock(
    repo_root: Path,
    prep_lines: list[str],
    fail: Callable[[str], NoReturn],
) -> None:
    env_map = _extract_env_map(prep_lines)
    lock_path = repo_root / "nix/locked-versions.json"
    if not lock_path.is_file():
        fail("Missing nix/locked-versions.json for Codex release pin verification")
    locked = cast(dict[str, object], json.loads(lock_path.read_text(encoding="utf-8")))
    codex_lock = cast(dict[str, object], locked.get("codex_release", {}))
    for env_key, lock_key in _CODEX_ENV_TO_LOCK:
        expected = str(codex_lock.get(lock_key, ""))
        observed = env_map.get(env_key, "")
        if not expected or observed != expected:
            fail(f"release.yml {env_key} ({observed!r}) != locked-versions.json ({expected!r})")


def _check_verify_run_commands(verify_run: str, fail: Callable[[str], NoReturn]) -> None:
    if re.search(r"\b(?:curl|wget)\b", verify_run) is not None:
        fail("verify-codex-rules must not invoke curl/wget; stage inputs in prepare job")
    for required_tok in (
        "unshare --net",
        "--no-index",
        "--require-hashes",
        "--no-deps",
        "SHA256SUMS.inputs",
        "rc == 5",
    ):
        if required_tok not in verify_run:
            fail(
                f"verify-codex-rules run body missing required offline/check token: {required_tok}"
            )
    neg_re = re.compile(
        r'PATH=""[^\n]*agent-gen[^\n]*rules\s+check[\s\S]{0,240}--codex-engine\s+--require-codex'
    )
    pos_re = re.compile(
        r'PATH="\$INPUTS_ABS/bin[^"]*"[^\n]*agent-gen[^\n]*rules\s+check[\s\S]{0,240}--codex-engine\s+--require-codex'
    )
    if neg_re.search(verify_run) is None or (
        re.search(r'p\.get\(\\?"details\\?"[\s\S]{0,80}failed_missing', verify_run) is None
    ):
        fail(
            "verify-codex-rules missing negative control asserting exit 5 and details.codex_engine=failed_missing"
        )
    if pos_re.search(verify_run) is None or (
        re.search(r"codex_engine.{0,60}passed", verify_run) is None
    ):
        fail("verify-codex-rules missing active positive check using staged Codex binary")


def _check_prepare_job(
    repo_root: Path, prep_lines: list[str], fail: Callable[[str], NoReturn]
) -> None:
    _check_unconditional_job("prepare-codex-rules-inputs", prep_lines, fail)
    prep_run = _extract_executed_run_bodies(prep_lines)
    for tok in ("uv export --frozen", "--require-hashes", "sha256sum -c -", "SHA256SUMS.inputs"):
        if tok not in prep_run:
            fail(f"prepare-codex-rules-inputs missing required staging token: {tok}")
    _check_codex_pins_against_lock(repo_root, prep_lines, fail)


def validate_codex_release_workflow(
    repo_root: Path,
    fail: Callable[[str], NoReturn],
) -> None:
    """Structurally verify release.yml publish->verify-codex-rules->prepare offline gate."""
    rel_yml = repo_root / ".github/workflows/release.yml"
    if not rel_yml.is_file():
        if (repo_root / ".git").exists():
            fail("Missing .github/workflows/release.yml in git checkout")
        return
    jobs = _extract_job_blocks(rel_yml.read_text(encoding="utf-8"))
    for required_job in ("prepare-codex-rules-inputs", "verify-codex-rules", "publish"):
        if required_job not in jobs:
            fail(f"release.yml missing required job: {required_job}")
    if "verify-codex-rules" not in _parse_job_needs(jobs["publish"]):
        fail("release.yml jobs.publish.needs must include verify-codex-rules")
    _check_publish_condition(jobs["publish"], fail)
    if "prepare-codex-rules-inputs" not in _parse_job_needs(jobs["verify-codex-rules"]):
        fail("release.yml jobs.verify-codex-rules.needs must include prepare-codex-rules-inputs")
    _check_prepare_job(repo_root, jobs["prepare-codex-rules-inputs"], fail)
    _check_unconditional_job("verify-codex-rules", jobs["verify-codex-rules"], fail)
    _check_verify_run_commands(_extract_executed_run_bodies(jobs["verify-codex-rules"]), fail)


def validate_rules_release_gate(
    repo_root: Path,
    agent_gen_version: str | None,
    fail: Callable[[str], NoReturn],
) -> None:
    """Enforce >=2.2.0 agent-gen, flake.nix parity, and offline Codex release workflow gate."""
    if agent_gen_version is None or not (repo_root / "authoring/rules/bundle.yaml").is_file():
        return
    if tuple(int(p) for p in agent_gen_version.split(".")) < (2, 2, 0):
        fail(f"Intermediate agent-gen {agent_gen_version} < 2.2.0 forbidden with authoring/rules/")
    if f'version = "{agent_gen_version}"' not in (repo_root / "flake.nix").read_text("utf-8"):
        fail(f"flake.nix missing agent-gen version {agent_gen_version}")
    validate_codex_release_workflow(repo_root, fail)


def _parse_checksums(sums_path: Path, fail: Callable[[str], NoReturn]) -> dict[str, str]:
    recorded: dict[str, str] = {}
    with sums_path.open(encoding="utf-8") as handle:
        for raw in handle:
            if not raw.strip():
                continue
            parts = raw.split(maxsplit=1)
            if len(parts) != 2:
                fail(f"Malformed SHA256SUMS line: {raw!r}")
            digest, fname = parts[0].strip(), parts[1].strip().lstrip("*")
            if fname in recorded:
                fail(f"Duplicate SHA256SUMS entry: {fname}")
            recorded[fname] = digest
    return recorded


def verify_dist_checksums(
    dist_dir: Path,
    expected_files: set[str],
    fail: Callable[[str], NoReturn],
) -> None:
    """Verify SHA256SUMS inventory and every SHA-256 digest in dist_dir."""
    sums_path = dist_dir / "SHA256SUMS"
    if not sums_path.is_file():
        fail("Missing SHA256SUMS")
    recorded = _parse_checksums(sums_path, fail)
    if set(recorded) != expected_files:
        fail(f"SHA256SUMS inventory mismatch: {sorted(set(recorded) ^ expected_files)}")
    for fname, expected_digest in recorded.items():
        if hashlib.sha256((dist_dir / fname).read_bytes()).hexdigest() != expected_digest:
            fail(f"SHA256 mismatch for {fname}")


__all__ = [
    "validate_codex_release_workflow",
    "validate_rules_release_gate",
    "verify_dist_checksums",
]
