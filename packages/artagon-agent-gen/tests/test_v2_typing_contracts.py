"""Static typing contract tests (batched mypy + basedpyright positive & negative fixtures)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
PYPROJECT = REPO_ROOT / "pyproject.toml"

_POSITIVE_SOURCE = """\
from __future__ import annotations

from typing import assert_never

from pydantic import BaseModel, SecretStr

from artagon_agent_gen.domain.base import FrozenBase, FrozenModel
from artagon_agent_gen.domain.errors import DomainError, Err, ExitCode, Ok, ReasonCode, Result
from artagon_agent_gen.domain.primitives import (
    AgentSlug,
    KebabSlug,
    McpServerKey,
    RawAgentSlug,
    RawEnvVarName,
    RawKebabSlug,
    RawMcpServerKey,
)
from artagon_agent_gen.domain.security.secrets import (
    EnvRefValue,
    LiteralSecretValue,
    McpSecretOrRef,
)
from artagon_agent_gen.ports.filesystem import PinnedRootId


def accept_agent(slug: AgentSlug) -> AgentSlug:
    return slug


def accept_server(key: McpServerKey) -> McpServerKey:
    return key


def accept_kebab(slug: KebabSlug) -> KebabSlug:
    return slug


class GoodBase(FrozenBase):
    name: str


class GoodStrict(FrozenModel):
    count: int


class DirectFrozenModel(BaseModel, frozen=True):
    label: str


def handle_secret(secret: McpSecretOrRef) -> str:
    match secret:
        case EnvRefValue(env_var=var):
            return var
        case LiteralSecretValue(value=val):
            return val.get_secret_value()
    assert_never(secret)


def handle_result(res: Result[int, str]) -> str:
    match res:
        case Ok(value=v):
            return str(v)
        case Err(error=e):
            return e
    assert_never(res)


_a = accept_agent(RawAgentSlug("reviewer"))
_s = accept_server(RawMcpServerKey("github"))
_k = accept_kebab(RawKebabSlug("my-slug"))
_b = GoodBase(name="ok").evolve(name="next")
_m = GoodStrict(count=1).evolve(count=2)
_d = DirectFrozenModel(label="ok")
_p = PinnedRootId(dev=1, ino=2, canonical_root="/")
_e = DomainError("boom", exit_code=ExitCode.VALIDATION, reason_code=ReasonCode.VALIDATION_FAILED)
_r1 = handle_secret(EnvRefValue(kind="env_ref", env_var=RawEnvVarName("API_KEY")))
_r2 = handle_secret(LiteralSecretValue(kind="literal_secret", value=SecretStr("tok")))
_r3 = handle_result(Ok(1))
"""

_NEGATIVE_SOURCE = """\
from __future__ import annotations

from typing import assert_never

from pydantic import BaseModel

from artagon_agent_gen.domain.errors import DomainError, ExitCode, Ok, ReasonCode, Result
from artagon_agent_gen.domain.primitives import (
    AgentSlug,
    KebabSlug,
    McpServerKey,
    RawAgentSlug,
    RawMcpServerKey,
)
from artagon_agent_gen.domain.security.secrets import EnvRefValue, McpSecretOrRef
from artagon_agent_gen.ports.filesystem import PinnedRootId


def accept_agent(slug: AgentSlug) -> AgentSlug:
    return slug


def accept_server(key: McpServerKey) -> McpServerKey:
    return key


def accept_kebab(slug: KebabSlug) -> KebabSlug:
    return slug


class DirectFrozenModel(BaseModel, frozen=True):
    label: str


# NEG-1: swap McpServerKey -> AgentSlug
_bad_swap_1 = accept_agent(RawMcpServerKey("github"))  # MARK:SWAP_SERVER_TO_AGENT

# NEG-2: swap AgentSlug -> McpServerKey
_bad_swap_2 = accept_server(RawAgentSlug("reviewer"))  # MARK:SWAP_AGENT_TO_SERVER

# NEG-3: raw str -> KebabSlug
_bad_raw_str = accept_kebab("plain-string")  # MARK:RAW_STR_TO_KEBAB

# NEG-4: frozen attribute mutation on slotted domain dataclass Ok[int]
_ok_val = Ok(1)
_ok_val.value = 2  # MARK:MUTATE_FROZEN_OK

# NEG-5: frozen attribute mutation on PinnedRootId & PEP 681 frozen BaseModel
_root = PinnedRootId(dev=1, ino=2, canonical_root="/")
_root.dev = 99  # MARK:MUTATE_FROZEN_ROOT

_frozen_model = DirectFrozenModel(label="a")
_frozen_model.label = "b"  # MARK:MUTATE_FROZEN_MODEL

_err = DomainError("x", exit_code=ExitCode.POLICY, reason_code=ReasonCode.POLICY_VIOLATION)
_err.exit_code = ExitCode.DRIFT  # MARK:MUTATE_DOMAIN_ERROR


# NEG-6: non-exhaustive match on McpSecretOrRef
def bad_secret_match(secret: McpSecretOrRef) -> str:
    match secret:
        case EnvRefValue(env_var=var):
            return var
    assert_never(secret)  # MARK:MISSING_SECRET_VARIANT


# NEG-7: non-exhaustive match on Result[int, str]
def bad_result_match(res: Result[int, str]) -> int:
    match res:
        case Ok(value=v):
            return v
    assert_never(res)  # MARK:MISSING_RESULT_VARIANT
"""

_MYPY_LINE_RE = re.compile(r"^(.+?):(\d+): error: .* \[([a-z0-9-]+)\]$")


def _marker_lines(source: str) -> dict[str, int]:
    markers: dict[str, int] = {}
    for lineno, line in enumerate(source.splitlines(), start=1):
        match = re.search(r"# MARK:([A-Z0-9_]+)", line)
        if match is not None:
            markers[match.group(1)] = lineno
    return markers


@pytest.mark.typing
def test_batched_mypy_and_basedpyright_contracts(tmp_path: Path) -> None:
    pos_file = tmp_path / "positive_control.py"
    neg_file = tmp_path / "negative_cases.py"
    pos_file.write_text(_POSITIVE_SOURCE, encoding="utf-8")
    neg_file.write_text(_NEGATIVE_SOURCE, encoding="utf-8")
    marks = _marker_lines(_NEGATIVE_SOURCE)
    assert len(marks) == 9

    # 1. Batched mypy run covering BOTH positive control and negative cases
    mypy_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--config-file",
            str(PYPROJECT),
            "--hide-error-context",
            "--no-error-summary",
            str(pos_file),
            str(neg_file),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert mypy_proc.returncode == 1, (
        f"Expected mypy errors on negative fixture:\n{mypy_proc.stdout}\n{mypy_proc.stderr}"
    )

    mypy_pos_errors: list[str] = []
    mypy_neg_by_line: dict[int, set[str]] = {}
    for line in mypy_proc.stdout.splitlines():
        m = _MYPY_LINE_RE.match(line.strip())
        if m is None:
            continue
        file_str, line_num_s, code = m.group(1), m.group(2), m.group(3)
        if Path(file_str).name == pos_file.name:
            mypy_pos_errors.append(line)
        elif Path(file_str).name == neg_file.name:
            mypy_neg_by_line.setdefault(int(line_num_s), set()).add(code)

    assert mypy_pos_errors == [], f"Unexpected mypy errors on positive control: {mypy_pos_errors}"
    assert "arg-type" in mypy_neg_by_line.get(marks["SWAP_SERVER_TO_AGENT"], set())
    assert "arg-type" in mypy_neg_by_line.get(marks["SWAP_AGENT_TO_SERVER"], set())
    assert "arg-type" in mypy_neg_by_line.get(marks["RAW_STR_TO_KEBAB"], set())
    assert "misc" in mypy_neg_by_line.get(marks["MUTATE_FROZEN_OK"], set())
    assert "misc" in mypy_neg_by_line.get(marks["MUTATE_FROZEN_ROOT"], set())
    assert "misc" in mypy_neg_by_line.get(marks["MUTATE_FROZEN_MODEL"], set())
    assert "misc" in mypy_neg_by_line.get(marks["MUTATE_DOMAIN_ERROR"], set())
    assert "arg-type" in mypy_neg_by_line.get(marks["MISSING_SECRET_VARIANT"], set())
    assert "arg-type" in mypy_neg_by_line.get(marks["MISSING_RESULT_VARIANT"], set())

    # 2. Batched basedpyright run covering BOTH positive control and negative cases
    bp_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "basedpyright",
            "--project",
            str(PYPROJECT),
            "--outputjson",
            str(pos_file),
            str(neg_file),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert bp_proc.returncode == 1, (
        f"Expected basedpyright errors:\n{bp_proc.stdout}\n{bp_proc.stderr}"
    )
    payload = json.loads(bp_proc.stdout)
    diagnostics = payload.get("generalDiagnostics", [])

    bp_pos_errors: list[dict[str, object]] = []
    bp_neg_by_line: dict[int, set[str]] = {}
    for diag in diagnostics:
        fname = Path(str(diag.get("file", ""))).name
        if fname == pos_file.name:
            bp_pos_errors.append(diag)
        elif fname == neg_file.name:
            start_line = int(diag["range"]["start"]["line"]) + 1
            rule = str(diag.get("rule", ""))
            bp_neg_by_line.setdefault(start_line, set()).add(rule)

    assert bp_pos_errors == [], (
        f"Unexpected basedpyright errors on positive control: {bp_pos_errors}"
    )
    assert "reportArgumentType" in bp_neg_by_line.get(marks["SWAP_SERVER_TO_AGENT"], set())
    assert "reportArgumentType" in bp_neg_by_line.get(marks["SWAP_AGENT_TO_SERVER"], set())
    assert "reportArgumentType" in bp_neg_by_line.get(marks["RAW_STR_TO_KEBAB"], set())
    assert "reportAttributeAccessIssue" in bp_neg_by_line.get(marks["MUTATE_FROZEN_OK"], set())
    assert "reportAttributeAccessIssue" in bp_neg_by_line.get(marks["MUTATE_FROZEN_ROOT"], set())
    assert "reportAttributeAccessIssue" in bp_neg_by_line.get(marks["MUTATE_FROZEN_MODEL"], set())
    assert "reportAttributeAccessIssue" in bp_neg_by_line.get(marks["MUTATE_DOMAIN_ERROR"], set())
    assert "reportArgumentType" in bp_neg_by_line.get(marks["MISSING_SECRET_VARIANT"], set())
    assert "reportArgumentType" in bp_neg_by_line.get(marks["MISSING_RESULT_VARIANT"], set())
