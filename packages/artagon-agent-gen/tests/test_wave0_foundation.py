"""Wave 0 foundation: Result railway, GitHubIdent, sealed trust, and ReadRoot/WriteRoot split."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext as ModelsTrustContext
from artagon_agent_gen.domain.hooks.trust import (
    OperatorTrustContext,
    TrustGrant,
    mint_operator_trust_context,
)
from artagon_agent_gen.domain.primitives import GitHubIdent, RawSafeRelPath
from artagon_agent_gen.domain.result import (
    Error,
    Ok,
    capture,
    collect,
    fail,
    ok,
    structural_details,
    unwrap_or_raise,
)
from artagon_agent_gen.ports.filesystem import WriteEntry
from artagon_agent_gen.shell.fs import DirFdConfinedRoot, DirFdFilesystemAdapter, DirFdWriteRoot
from artagon_agent_gen.shell.fs_result import ResultFilesystemAdapter

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "artagon_agent_gen"


def _boom() -> int:
    raise DomainError("nope", exit_code=ExitCode.POLICY, reason_code=ReasonCode.POLICY_VIOLATION)


def test_result_railway_helpers() -> None:
    assert unwrap_or_raise(ok(3)) == 3
    assert capture(lambda: 5) == Ok(5)
    captured = capture(_boom)
    assert isinstance(captured, Error)
    assert captured.error.exit_code is ExitCode.POLICY
    with pytest.raises(DomainError) as exc_info:
        _ = unwrap_or_raise(captured)
    assert exc_info.value.reason_code is ReasonCode.POLICY_VIOLATION
    failed = fail("bad", exit_code=ExitCode.VALIDATION, reason_code=ReasonCode.DSL_UNSUPPORTED)
    assert isinstance(failed, Error)
    assert failed.error.to_dict()["reason_code"] == "dsl_unsupported"
    assert collect([ok(1), ok(2)]) == Ok((1, 2))
    first_error = collect([ok(1), failed, captured])
    assert isinstance(first_error, Error)
    assert first_error.error is failed.error
    assert collect([]) == Ok(())


def test_capture_does_not_swallow_non_domain_errors() -> None:
    def _type_error() -> int:
        raise TypeError("programming error")

    with pytest.raises(TypeError):
        _ = capture(_type_error)


def test_structural_details_allowlist() -> None:
    details = structural_details(
        file="a.yaml", line=3, column=7, field_path="rules.0", undeclared_vars=("b", "a", "a")
    )
    assert details == {
        "file": "a.yaml",
        "line": 3,
        "column": 7,
        "field_path": "rules.0",
        "undeclared_vars": ("a", "b"),
    }
    assert structural_details() == {}
    err = DomainError(
        "x",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
        details=details,
    )
    assert err.to_dict()["details"] == {**details, "undeclared_vars": ["a", "b"]}
    for bad in (0, -1, True):
        with pytest.raises(ValueError, match="1-based"):
            _ = structural_details(line=bad)


@pytest.mark.parametrize("value", ["artagon", "Artagon-Tools", "my.repo_v2", "a", "-x", "a..b"])
def test_github_ident_accepts(value: str) -> None:
    assert TypeAdapter(GitHubIdent).validate_python(value) == value


@pytest.mark.parametrize("value", [".", "..", "", "a/b", "a b", "a\x1b", "ünï", "a" * 101])
def test_github_ident_rejects(value: str) -> None:
    with pytest.raises(ValidationError):
        _ = TypeAdapter(GitHubIdent).validate_python(value)


def test_operator_trust_is_capability_sealed() -> None:
    assert ModelsTrustContext is OperatorTrustContext
    default = OperatorTrustContext()
    assert not default.grants_anything
    assert default.grant_for("bundled_hooks") is None
    for kwargs in (
        {"trust_bundled_hooks": True},
        {"trust_project_stdio_mcp": True},
        {"trust_dynamic_dsl": True},
    ):
        with pytest.raises(TypeError, match="capability-sealed"):
            _ = OperatorTrustContext(**kwargs)
    with pytest.raises(TypeError, match="capability-sealed"):
        _ = OperatorTrustContext(trust_bundled_hooks=True, _mint=object())
    with pytest.raises(TypeError, match="capability-sealed"):
        _ = TrustGrant("bundled_hooks", _token=object())
    minted = mint_operator_trust_context(trust_bundled_hooks=True, trust_dynamic_dsl=True)
    grant = minted.grant_for("bundled_hooks")
    assert grant is not None
    assert grant.kind == "bundled_hooks"
    assert grant == minted.grant_for("bundled_hooks")
    assert hash(grant) == hash(minted.grant_for("bundled_hooks"))
    assert repr(grant) == "TrustGrant('bundled_hooks')"
    assert minted.grant_for("project_stdio_mcp") is None
    assert minted.grant_for("dynamic_dsl") is not None
    assert minted.is_hook_authorized()
    assert minted == mint_operator_trust_context(trust_bundled_hooks=True, trust_dynamic_dsl=True)
    assert "_mint" not in repr(minted)


def _calls_named(tree: ast.AST, name: str) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if called == name:
                return True
    return False


def test_trust_mint_has_single_production_call_site() -> None:
    callers = sorted(
        str(path.relative_to(SRC_ROOT))
        for path in SRC_ROOT.rglob("*.py")
        if _calls_named(ast.parse(path.read_text(encoding="utf-8")), "mint_operator_trust_context")
    )
    assert callers == ["cli/trust.py"]


def test_dirfd_roots_split_read_and_write_capabilities(tmp_path: Path) -> None:
    adapter = DirFdFilesystemAdapter()
    entry = WriteEntry(rel_path=RawSafeRelPath("out/a.txt"), payload=b"hi\n")
    with adapter.open_root(tmp_path, writable=False) as read_root:
        assert type(read_root) is DirFdConfinedRoot
        assert read_root.writable is False
        with pytest.raises(DomainError) as exc_info:
            _ = adapter.write_atomic_cas(read_root, entry)
        assert exc_info.value.exit_code is ExitCode.IO_CONFIG
    with adapter.open_root(tmp_path, writable=True) as write_root:
        assert isinstance(write_root, DirFdWriteRoot)
        assert write_root.writable is True
        snap = adapter.write_atomic_cas(write_root, entry)
        assert snap.exists
    assert (tmp_path / "out" / "a.txt").read_bytes() == b"hi\n"


def test_result_filesystem_adapter_railway(tmp_path: Path) -> None:
    fs = ResultFilesystemAdapter()
    entry = WriteEntry(rel_path=RawSafeRelPath("x/y.txt"), payload=b"data")
    write_root = unwrap_or_raise(fs.open_write_root(tmp_path))
    try:
        written = unwrap_or_raise(fs.write_cas(write_root, entry))
        assert written.sha256 is not None
    finally:
        fs.close_root(write_root)
    read_root = unwrap_or_raise(fs.open_read_root(tmp_path))
    try:
        snap = unwrap_or_raise(fs.read_snapshot(read_root, RawSafeRelPath("x/y.txt")))
        assert snap.content == b"data"
        assert unwrap_or_raise(fs.list_files(read_root)) == (RawSafeRelPath("x/y.txt"),)
        escaped = fs.read_snapshot(read_root, RawSafeRelPath("../etc/passwd"))
        assert isinstance(escaped, Error)
        assert escaped.error.exit_code is ExitCode.PATH_SAFETY
    finally:
        fs.close_root(read_root)
    missing = fs.open_read_root(tmp_path / "absent")
    assert isinstance(missing, Error)
    missing_write = fs.open_write_root(tmp_path / "absent")
    assert isinstance(missing_write, Error)
