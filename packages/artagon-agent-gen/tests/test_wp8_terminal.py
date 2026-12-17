"""WP8 terminal hygiene: sanitized text output, NO_COLOR precedence, JSON pre-scan, safe JSON."""

from __future__ import annotations

import json
import subprocess
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from artagon_agent_gen.cli.app import main as cli_main, wants_json_output
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_agent_drift_text,
    emit_compile_text,
    emit_domain_error,
    emit_json,
    emit_mcp_check_failure,
    emit_mcp_sync_text,
    escape_markup,
    make_stderr_console,
    safe_block,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shims.terminal_safe import is_dangerous_codepoint

if TYPE_CHECKING:
    from artagon_agent_gen.domain.config.drift import DriftReport
    from artagon_agent_gen.shell.mcp._outcomes import McpCheckOutcome, McpSyncOutcome
    from artagon_agent_gen.shell.targets.compiler import CompileResult

OSC52 = "\x1b]52;c;ZXZpbA==\x07"
CSI = "\x1b[31mred\x1b[0m"
C1_CSI = "\x9b2J"
BIDI = "\u202eevil\u202c"
TAG = "\U000e0041\U000e0042"
PAYLOADS = (OSC52, CSI, C1_CSI, BIDI, TAG)
INJECTION = "".join(PAYLOADS)
ENVELOPE_KEYS = {"ok", "command", "exit_code", "reason_code", "error", "details"}


@pytest.fixture(autouse=True)
def _plain_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")


def _assert_clean(text: str) -> None:
    bad = sorted({f"U+{ord(ch):04X}" for ch in text if is_dangerous_codepoint(ord(ch))})
    assert not bad, f"raw dangerous code points reached the terminal: {bad}"


def _ns(**fields: object) -> SimpleNamespace:
    return SimpleNamespace(**fields)


def _drift(diff: str) -> SimpleNamespace:
    entry = _ns(rel_path=f"a{BIDI}.md", kind=_ns(value="modified"), diff=diff)
    return _ns(entries=(entry,))


def test_drift_diff_injection_is_escaped(capsys: pytest.CaptureFixture[str]) -> None:
    emit_agent_drift_text(cast("DriftReport", _drift(f"-old\n+{INJECTION}\n")))
    captured = capsys.readouterr()
    _assert_clean(captured.err)
    assert "\\x1b]52;c;ZXZpbA==\\x07" in captured.err
    assert captured.out == ""


def test_clean_diff_keeps_literal_backslashes(capsys: pytest.CaptureFixture[str]) -> None:
    emit_agent_drift_text(cast("DriftReport", _drift("-a\\b\n+c\\d\tx\n")))
    err = capsys.readouterr().err
    assert "-a\\b\n+c\\d\tx\n" in err
    assert safe_block("p\\q") == "p\\q"
    assert safe_block("p\\q\x1b") == "p\\\\q\\x1b"


def test_mcp_check_drift_diff_is_escaped(capsys: pytest.CaptureFixture[str]) -> None:
    outcome = _ns(home_path_leaks=(), drift=_drift(INJECTION))
    rc = emit_mcp_check_failure(OutputFormat.TEXT, cast("McpCheckOutcome", outcome))
    assert rc == int(ExitCode.DRIFT)
    _assert_clean(capsys.readouterr().err)


def test_mcp_sync_preview_and_warnings_are_escaped(capsys: pytest.CaptureFixture[str]) -> None:
    item = _ns(destination=_ns(rel_path=f".mcp{TAG}.json"), preview_content=f"{{{OSC52}}}\n")
    outcome = _ns(
        dry_run=True,
        planned=_ns(plan=_ns(files=(item,)), warnings=(f"warn {CSI}",)),
        report=_ns(written=(), unchanged=()),
    )
    emit_mcp_sync_text(cast("McpSyncOutcome", outcome))
    captured = capsys.readouterr()
    _assert_clean(captured.out)
    assert "\\x1b]52" in captured.out
    assert "warn \\x1b[31m" in captured.out


def test_compile_warning_and_paths_are_escaped(capsys: pytest.CaptureFixture[str]) -> None:
    target = _ns(value="claude")
    art = _ns(rel_path=f"x{C1_CSI}.md", target=target, content=b"body")
    warn = _ns(severity="warn", target=target, agent=BIDI, code="W1", message=INJECTION)
    result = _ns(artifacts=(art,), warnings=(warn,))
    emit_compile_text(f"compile{OSC52}", cast("CompileResult", result))
    _assert_clean(capsys.readouterr().out)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_domain_error_text_is_escaped(payload: str, capsys: pytest.CaptureFixture[str]) -> None:
    err = DomainError(
        f"bad {payload}", exit_code=ExitCode.POLICY, reason_code=ReasonCode.POLICY_VIOLATION
    )
    emit_domain_error(OutputFormat.TEXT, f"cmd [red]{payload}", err)
    captured = capsys.readouterr()
    _assert_clean(captured.err)
    assert captured.out == ""


def test_escape_markup_sanitizes_then_escapes() -> None:
    escaped = escape_markup(f"[red]{OSC52}[/red]")
    _assert_clean(escaped)
    assert escaped.startswith("\\[red]")


@pytest.mark.parametrize(
    ("env", "colored"),
    [
        ({"FORCE_COLOR": "1"}, True),
        ({"FORCE_COLOR": "1", "NO_COLOR": "1"}, False),
        ({"FORCE_COLOR": "1", "NO_COLOR": ""}, True),
        ({"NO_COLOR": "1"}, False),
    ],
)
def test_no_color_beats_force_color(
    env: dict[str, str],
    colored: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    console = make_stderr_console()
    console.print("[red]colored[/red]")
    err = capsys.readouterr().err
    assert ("\x1b[" in err) is colored
    assert (console.color_system is None) is not colored


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["targets", "--format", "json"], True),
        (["targets", "--format=json"], True),
        (["targets", "-f", "json"], True),
        (["targets", "-fjson"], True),
        (["--format", "json", "targets"], True),
        (["targets", "--format=text"], False),
        (["targets", "-ftext"], False),
        (["targets", "--format", "text"], False),
        (["targets", "-f"], False),
        (["targets", "--format"], False),
        (["targets", "--", "--format", "json"], False),
        (["targets", "--", "-fjson"], False),
        (["targets", "-fjson", "--format", "text"], False),
        (["targets", "--format", "text", "-fjson"], True),
        (["targets", "--force", "json"], False),
        ([], False),
    ],
)
def test_wants_json_output_prescan(argv: list[str], expected: bool) -> None:
    assert wants_json_output(argv) is expected


def _parse_envelope(stdout: str) -> dict[str, object]:
    _assert_clean(stdout)
    assert stdout.isascii()
    parsed = cast("dict[str, object]", json.loads(stdout))
    assert set(parsed) == ENVELOPE_KEYS
    assert parsed["ok"] is False
    return parsed


@pytest.mark.parametrize("fmt", [["-fjson"], ["--format=json"], ["-f", "json"]])
def test_parse_error_with_json_emits_envelope(
    fmt: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli_main(["targets", *fmt, f"--bogus{OSC52}"])
    captured = capsys.readouterr()
    assert rc == int(ExitCode.VALIDATION)
    envelope = _parse_envelope(captured.out)
    assert envelope["exit_code"] == int(ExitCode.VALIDATION)
    assert envelope["reason_code"] == ReasonCode.VALIDATION_FAILED.value
    assert envelope["command"] == "targets"
    assert "--bogus" in str(envelope["error"])
    _assert_clean(captured.err)


def test_root_parse_error_with_json_emits_envelope(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["--format", "json", "targets"])
    envelope = _parse_envelope(capsys.readouterr().out)
    assert rc == envelope["exit_code"] == int(ExitCode.VALIDATION)
    assert envelope["command"] == "agent-gen"


def test_parse_error_text_mode_is_escaped_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["targets", f"--bogus{OSC52}{BIDI}"])
    captured = capsys.readouterr()
    assert rc == int(ExitCode.VALIDATION)
    assert captured.out == ""
    _assert_clean(captured.err)
    assert "Usage:" in captured.err
    assert "--bogus" in captured.err


def test_unhandled_domain_error_json_envelope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _raise(*_args: object, **_kwargs: object) -> None:
        raise DomainError(
            f"boom {CSI}", exit_code=ExitCode.POLICY, reason_code=ReasonCode.POLICY_VIOLATION
        )

    monkeypatch.setattr("artagon_agent_gen.cli.app.app", _raise)
    assert cli_main(["targets", "-fjson"]) == int(ExitCode.POLICY)
    envelope = _parse_envelope(capsys.readouterr().out)
    assert envelope["command"] == "targets"
    assert envelope["reason_code"] == ReasonCode.POLICY_VIOLATION.value
    assert envelope["details"] == {}
    assert cli_main(["targets"]) == int(ExitCode.POLICY)
    captured = capsys.readouterr()
    _assert_clean(captured.err)
    assert "(exit 3)" in captured.err


def test_internal_failure_json_envelope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("SECRET_CANARY")

    monkeypatch.setattr("artagon_agent_gen.cli.app.app", _boom)
    assert cli_main(["targets", "--format", "json"]) == 70
    captured = capsys.readouterr()
    envelope = _parse_envelope(captured.out)
    assert envelope["reason_code"] == ReasonCode.INTERNAL_ERROR.value
    assert "SECRET_CANARY" not in captured.out + captured.err


def test_emit_json_matches_stdlib_for_ordinary_payloads(
    capsys: pytest.CaptureFixture[str],
) -> None:
    payload: dict[str, object] = {"b": [1, 2.5, None, True], "a": {"z": "x"}, "u": "é😀"}
    emit_json(payload)
    assert capsys.readouterr().out == json.dumps(payload, indent=2, sort_keys=True) + "\n"


def test_emit_json_surrogate_and_nan_fallback(capsys: pytest.CaptureFixture[str]) -> None:
    payload: dict[str, object] = {
        "lone": "x\ud800y",
        "nested": [{"k\udfff": OSC52}],
        "nan": float("nan"),
    }
    emit_json(payload)
    out = capsys.readouterr().out
    _assert_clean(out)
    parsed = cast("dict[str, object]", json.loads(out))
    assert parsed["lone"] == "x\\ud800y"
    assert parsed["nested"] == [{"k\\udfff": "\\x1b]52;c;ZXZpbA==\\x07"}]
    assert parsed["nan"] == "nan"


def test_cli_app_import_stays_lazy() -> None:
    probe = (
        "import sys, artagon_agent_gen.cli.app\n"
        "lazy = ('artagon_agent_gen.cli.failures', 'artagon_agent_gen.cli.safe_json', "
        "'artagon_agent_gen.domain.errors', 'pydantic', 'rpds', 'structlog')\n"
        "print(','.join(m for m in lazy if m in sys.modules))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=60
    )
    assert proc.stdout.strip() == ""
