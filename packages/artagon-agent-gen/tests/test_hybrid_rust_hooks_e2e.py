"""Cross-language Split A E2E: Python compile/pin/dispatch <-> Rust agent-gen-hooks (UDS + HTTPS).

Requires the Rust release binaries from ``rust/agent-gen-hooks-rs``. They are built on
demand with ``cargo build --release --locked`` when missing unless
``AGENT_GEN_HOOKS_NO_BUILD=1`` is set (fail-closed prebuilt-only mode for CI/release).
Python-only environments can deselect this module with ``-m "not rust_e2e"`` (deselection is not a skip).
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Final

import pytest
from jsonschema import Draft202012Validator

pytestmark = pytest.mark.rust_e2e

RUST_ROOT: Final = Path(__file__).resolve().parents[3] / "rust" / "agent-gen-hooks-rs"
RELEASE: Final = RUST_ROOT / "target" / "release"
RULE_ID: Final = "security-guards-r0"
TOKEN: Final = "e2e-bearer-SENTINEL_9f3c"
SECRET: Final = "ghp_SENTINEL9f3c" + "Q7" * 12
BUNDLE: Final = {
    "name": "security-guards",
    "rules": [
        {
            "event": {"kind": "canonical", "event": "pre_tool_use"},
            "matcher": "Bash",
            "fail_closed": True,
            "handler": {
                "kind": "policy",
                "reason": "Blocked destructive shell command or leaked credential",
                "tools": ["Bash"],
                "command_regex": [r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f\b"],
                "scan_secrets": True,
                "scan_hidden_unicode": True,
            },
        }
    ],
}


def _payload(command: str) -> bytes:
    body = {
        "session_id": "e2e",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }
    return json.dumps(body).encode("utf-8")


ALLOW: Final = _payload("ls -la")
BLOCKED: Final = {
    "destructive": _payload("rm -rf /tmp/e2e-target"),
    "secret": _payload(f"echo {SECRET}"),
    "glassworm": _payload("echo hi\U000e0001"),
}


@pytest.fixture(scope="module")
def rust_bins() -> tuple[Path, Path]:
    env_hooks = os.environ.get("AGENT_GEN_HOOKS_BIN", "").strip()
    env_dispatch = os.environ.get("AGENT_GEN_HOOK_DISPATCH_BIN", "").strip()
    hooks = Path(env_hooks) if env_hooks else RELEASE / "agent-gen-hooks"
    dispatch = Path(env_dispatch) if env_dispatch else RELEASE / "agent-gen-hook-dispatch"
    if not (hooks.is_file() and dispatch.is_file()):
        if os.environ.get("AGENT_GEN_HOOKS_NO_BUILD", "").strip() == "1":
            pytest.fail(
                f"AGENT_GEN_HOOKS_NO_BUILD=1 requires prebuilt Rust binaries: {hooks}, {dispatch}"
            )
        cargo = shutil.which("cargo")
        if cargo is None:
            pytest.fail("Rust toolchain missing: install cargo or deselect with -m 'not rust_e2e'")
        subprocess.run(
            [cargo, "build", "--release", "--locked", "--workspace"],
            cwd=RUST_ROOT,
            check=True,
            capture_output=True,
        )
    return hooks, dispatch


@dataclass(frozen=True, slots=True)
class Layout:
    root: Path
    project: Path
    env: dict[str, str]

    @property
    def ir(self) -> Path:
        return self.project / "out" / "hooks" / "policy-ir.json"

    def cli(self, *args: str, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-m", "artagon_agent_gen.cli", *args],
            cwd=self.project,
            env=self.env,
            input=stdin,
            capture_output=True,
            check=False,
            timeout=60,
        )


@pytest.fixture
def layout(rust_bins: tuple[Path, Path]) -> Iterator[Layout]:
    root = Path(tempfile.mkdtemp(prefix="ag"))
    root.chmod(0o700)
    project, run, cfg = root / "project", root / "run", root / "cfg"
    for directory in (project, run, cfg):
        directory.mkdir(mode=0o700)
    (project / "hooks.json").write_text(json.dumps(BUNDLE), encoding="utf-8")
    env = {
        **os.environ,
        "AGENT_GEN_HOOKS_BIN": str(rust_bins[0]),
        "AGENT_GEN_HOOK_DISPATCH_BIN": str(rust_bins[1]),
        "XDG_CONFIG_HOME": str(cfg),
        "XDG_RUNTIME_DIR": str(run),
        "TMPDIR": str(run),
        "PATH": f"{RELEASE}{os.pathsep}{os.environ.get('PATH', '')}",
        "NO_COLOR": "1",
    }
    env.pop("AGENT_GEN_HOOKS_NO_EXEC", None)
    try:
        yield Layout(root=root, project=project, env=env)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _compile(layout: Layout, *extra: str, out: str = "out") -> dict[str, object]:
    res = layout.cli(
        "hooks", "compile", "hooks.json", "-o", out, "-t", "claude",
        "--allow-bundled-hooks", "-f", "json", *extra,
    )  # fmt: skip
    assert res.returncode == 0, res.stdout + res.stderr
    payload: dict[str, object] = json.loads(res.stdout)
    return payload


def _pin(layout: Layout) -> Path:
    res = layout.cli("hooks", "pin", str(layout.ir), "--write", "--format", "json")
    assert res.returncode == 0, res.stdout + res.stderr
    store = Path(layout.env["XDG_CONFIG_HOME"]) / "agent-gen" / "trust.toml"
    assert store.stat().st_mode & 0o777 == 0o600
    digest = hashlib.sha256(layout.ir.read_bytes()).hexdigest()
    assert digest in store.read_text(encoding="utf-8")
    return store


def _wait(check: Callable[[], bool], proc: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 15
    while not check():
        if proc.poll() is not None:
            _, err = proc.communicate()
            pytest.fail(f"agent-gen-hooks exited early: {err.decode(errors='replace')}")
        assert time.monotonic() < deadline, "hook server did not become ready"
        time.sleep(0.02)


def _stop(proc: subprocess.Popen[bytes]) -> bytes:
    proc.send_signal(signal.SIGTERM)
    _, err = proc.communicate(timeout=15)
    assert b"SENTINEL" not in err
    return err


def _serve(layout: Layout, hooks_bin: Path, *args: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [str(hooks_bin), "serve", "--ir", str(layout.ir), *args],
        cwd=layout.project,
        env={**layout.env, "AGENT_GEN_HOOK_TOKEN": TOKEN},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _uds_ready(layout: Layout) -> Callable[[], bool]:
    def check() -> bool:
        res = layout.cli("hooks", "status", "--format", "json")
        return res.returncode == 0

    return check


def test_python_compile_pin_and_uds_dispatch_round_trip(
    layout: Layout, rust_bins: tuple[Path, Path]
) -> None:
    compiled = _compile(layout, "--fast-server")
    ir_doc = json.loads(layout.ir.read_text(encoding="utf-8"))
    schema_ref = resources.files("artagon_agent_gen") / "data/schemas/hook-policy.v1.schema.json"
    Draft202012Validator(json.loads(schema_ref.read_text(encoding="utf-8"))).validate(ir_doc)
    assert compiled["policy_ir"]["sha256"] == hashlib.sha256(layout.ir.read_bytes()).hexdigest()
    claude = json.loads((layout.project / "out" / "claude" / "hooks.json").read_text("utf-8"))
    emitted = claude["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "agent-gen-hook-dispatch --harness claude --event PreToolUse" in emitted
    assert f"--rule-id {RULE_ID}" in emitted
    assert "--fail-closed" in emitted
    _pin(layout)
    server = _serve(layout, rust_bins[0])
    try:
        _wait(_uds_ready(layout), server)
        dispatch_args = (
            "hooks", "dispatch", "--harness", "claude", "--event", "PreToolUse",
            "--rule-id", RULE_ID, "--deadline-ms", "4750", "--fail-closed",
        )  # fmt: skip
        allowed = layout.cli(*dispatch_args, stdin=ALLOW)
        assert allowed.returncode == 0, allowed.stderr
        for label, payload in BLOCKED.items():
            via_python = layout.cli(*dispatch_args, stdin=payload)
            assert via_python.returncode == 2, (label, via_python.stderr)
            assert b"SENTINEL" not in via_python.stdout + via_python.stderr
            via_harness = subprocess.run(
                ["/bin/sh", "-c", emitted],
                cwd=layout.project,
                env=layout.env,
                input=payload,
                capture_output=True,
                check=False,
                timeout=30,
            )
            assert via_harness.returncode == 2, (label, via_harness.stderr)
            assert b"SENTINEL" not in via_harness.stdout + via_harness.stderr
        harness_allow = subprocess.run(
            ["/bin/sh", "-c", emitted], cwd=layout.project, env=layout.env,
            input=ALLOW, capture_output=True, check=False, timeout=30,
        )  # fmt: skip
        assert harness_allow.returncode == 0, harness_allow.stderr

        # A07: emitted deployment-bound dispatch command must resist ambient PATH hijacking.
        poison_dir = layout.root / "poison-bin"
        poison_dir.mkdir(mode=0o700)
        fake_dispatch = poison_dir / "agent-gen-hook-dispatch"
        fake_dispatch.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_dispatch.chmod(0o700)
        hijacked_env = {**layout.env, "PATH": f"{poison_dir}{os.pathsep}/usr/bin:/bin"}
        via_hijacked_path = subprocess.run(
            ["/bin/sh", "-c", emitted],
            cwd=layout.project,
            env=hijacked_env,
            input=BLOCKED["destructive"],
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert via_hijacked_path.returncode == 2, (
            f"PATH hijack bypassed deployment-bound dispatcher: emitted={emitted!r}"
        )
    finally:
        _stop(server)


def test_unpinned_or_tampered_ir_is_refused_by_rust(layout: Layout) -> None:
    _compile(layout, "--fast-server")
    verify = layout.cli("hooks", "verify", "--ir", str(layout.ir), "--format", "json")
    assert verify.returncode == 6, verify.stdout + verify.stderr
    _pin(layout)
    assert layout.cli("hooks", "verify", "--ir", str(layout.ir)).returncode == 0
    layout.ir.write_bytes(layout.ir.read_bytes().replace(b"Blocked", b"Allowed"))
    tampered = layout.cli("hooks", "verify", "--ir", str(layout.ir))
    assert tampered.returncode == 6, tampered.stdout + tampered.stderr


def test_rust_bundle_pin_authorizes_python_hook_allowlist(layout: Layout) -> None:
    args = ("hooks", "validate", "hooks.json", "-t", "claude", "--fast-server", "-f", "json")
    denied = layout.cli(*args)
    assert denied.returncode == 6, denied.stdout + denied.stderr
    pinned = layout.cli(
        "hooks", "pin", "hooks.json", "--kind", "bundle", "--name", "security-guards", "--write",
    )  # fmt: skip
    assert pinned.returncode == 0, pinned.stdout + pinned.stderr
    store = Path(layout.env["XDG_CONFIG_HOME"]) / "agent-gen" / "trust.toml"
    allowed = layout.cli(*args, "--hook-allowlist", str(store))
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr
    assert json.loads(allowed.stdout)["policy_ir"]["rules"] == 1


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _post(
    port: int, ctx: ssl.SSLContext, path: str, body: bytes, *, token: str | None = TOKEN
) -> tuple[int, dict[str, object]]:
    conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=15)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    try:
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
    finally:
        conn.close()
    assert b"SENTINEL" not in raw
    return resp.status, (json.loads(raw) if raw.strip() else {})


def test_claude_https_route_denies_and_fails_closed_on_oversize(
    layout: Layout, rust_bins: tuple[Path, Path]
) -> None:
    port = _free_port()
    _compile(layout, "--hook-server-port", str(port))
    claude = json.loads((layout.project / "out" / "claude" / "hooks.json").read_text("utf-8"))
    handler = claude["hooks"]["PreToolUse"][0]["hooks"][0]
    url_path = f"/v1/claude/PreToolUse/{RULE_ID}"
    assert handler["url"] == f"https://127.0.0.1:{port}{url_path}"
    assert handler["onFailure"] == "block"
    _pin(layout)
    tls_dir = layout.root / "tls"
    server = _serve(
        layout, rust_bins[0], "--transport", "https", "--bind", f"127.0.0.1:{port}",
        "--tls-dir", str(tls_dir),
    )  # fmt: skip
    try:

        def tcp_ready() -> bool:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            except OSError:
                return False
            return (tls_dir / "ca.pem").is_file()

        _wait(tcp_ready, server)
        ctx = ssl.create_default_context(cafile=str(tls_dir / "ca.pem"))
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        status, body = _post(port, ctx, url_path, ALLOW)
        assert status == 200
        assert body.get("hookSpecificOutput", {}).get("permissionDecision") != "deny"
        for label, payload in BLOCKED.items():
            status, body = _post(port, ctx, url_path, payload)
            assert status == 200, label
            detail = body["hookSpecificOutput"]
            assert detail["hookEventName"] == "PreToolUse", label
            assert detail["permissionDecision"] == "deny", label
        status, body = _post(port, ctx, url_path, b"x" * 262_145)
        assert status == 200
        assert body["hookSpecificOutput"]["permissionDecision"] == "deny"
        unauthorized, _ = _post(port, ctx, url_path, ALLOW, token=TOKEN[::-1])
        assert unauthorized in {401, 403}
    finally:
        _stop(server)


def test_multiharness_antigravity_copilot_ask_and_non_fail_closed_exits(
    layout: Layout, rust_bins: tuple[Path, Path]
) -> None:
    multi_bundle = {
        "name": "multi-guards",
        "rules": [
            {
                "event": {"kind": "canonical", "event": "pre_tool_use"},
                "matcher": "Bash|bash|run_command",
                "fail_closed": False,
                "handler": {
                    "kind": "policy",
                    "reason": "Blocked cross-harness destructive command",
                    "tools": ["Bash", "bash", "run_command"],
                    "command_regex": [r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f\b"],
                    "scan_secrets": True,
                },
            },
            {
                "event": {"kind": "canonical", "event": "pre_tool_use"},
                "matcher": "Bash|bash|run_command",
                "fail_closed": False,
                "handler": {
                    "kind": "policy",
                    "action": "ask",
                    "reason": "Confirm git push",
                    "tools": ["Bash", "bash", "run_command"],
                    "command_regex": [r"\bgit\s+push\b"],
                },
            },
        ],
    }
    (layout.project / "multi.json").write_text(json.dumps(multi_bundle), encoding="utf-8")
    res = layout.cli(
        "hooks", "compile", "multi.json", "-o", "out",
        "-t", "claude", "-t", "codex", "-t", "copilot", "-t", "antigravity",
        "-t", "kimi", "-t", "grok",
        "--fast-server", "--allow-bundled-hooks", "-f", "json",
    )  # fmt: skip
    assert res.returncode == 0, res.stdout + res.stderr
    _pin(layout)
    server = _serve(layout, rust_bins[0])
    try:
        _wait(_uds_ready(layout), server)
        block_cases: list[tuple[str, str, bytes, int]] = [
            (
                "antigravity",
                "PreToolUse",
                json.dumps(
                    {
                        "conversationId": "c1",
                        "toolCall": {
                            "name": "run_command",
                            "args": {"CommandLine": "rm -rf /tmp/agy-e2e"},
                        },
                    }
                ).encode("utf-8"),
                2,
            ),
            (
                "antigravity",
                "PreToolUse",
                json.dumps(
                    {
                        "conversationId": "c1",
                        "toolCall": {"name": "run_command", "args": {"CommandLine": "ls -la"}},
                    }
                ).encode("utf-8"),
                0,
            ),
            (
                "copilot",
                "preToolUse",
                json.dumps(
                    {
                        "toolName": "bash",
                        "toolArgs": json.dumps({"command": "rm -rf /tmp/cop-str-e2e"}),
                    }
                ).encode("utf-8"),
                2,
            ),
            (
                "copilot",
                "preToolUse",
                json.dumps(
                    {
                        "toolName": "bash",
                        "toolArgs": {"command": "rm -rf /tmp/cop-obj-e2e"},
                    }
                ).encode("utf-8"),
                2,
            ),
            (
                "copilot",
                "preToolUse",
                json.dumps(
                    {"toolName": "bash", "toolArgs": json.dumps({"command": "git status"})}
                ).encode("utf-8"),
                0,
            ),
        ]
        for harness, event, payload, expected in block_cases:
            out = layout.cli(
                "hooks", "dispatch", "--harness", harness, "--event", event,
                "--rule-id", "multi-guards-r0", "--deadline-ms", "4750",
                stdin=payload,
            )  # fmt: skip
            assert out.returncode == expected, (harness, out.stdout, out.stderr)

        # Non-Claude Ask rule must block conservatively (exit 2), never fail open (exit 5).
        ask_out = layout.cli(
            "hooks", "dispatch", "--harness", "copilot", "--event", "preToolUse",
            "--rule-id", "multi-guards-r1", "--deadline-ms", "4750",
            stdin=json.dumps(
                {"toolName": "bash", "toolArgs": json.dumps({"command": "git push origin main"})}
            ).encode("utf-8"),
        )  # fmt: skip
        assert ask_out.returncode == 2, (ask_out.stdout, ask_out.stderr)

        # Non-fail-closed malformed JSON stdin must exit 5, never hard-block with exit 2.
        malformed_out = layout.cli(
            "hooks", "dispatch", "--harness", "codex", "--event", "PreToolUse",
            "--rule-id", "multi-guards-r0", "--deadline-ms", "4750",
            stdin=b"[",
        )  # fmt: skip
        assert malformed_out.returncode == 5, (malformed_out.stdout, malformed_out.stderr)
    finally:
        _stop(server)
