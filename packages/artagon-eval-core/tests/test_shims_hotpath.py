from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.hotpath

TRAMPOLINE = "artagon_eval_core.shims.trampoline"
HOOK_SINK = "artagon_eval_core.shims.hook_sink"
HMAC_KEY = "ab" * 32
SECRET = "synthetic-credential-for-hotpath-test"  # noqa: S105 - public test fixture
EMAIL = "example.user@example.invalid"


def _descriptor(tmp_path: Path, **overrides: object) -> Path:
    binary = Path(sys.executable).resolve()
    data: dict[str, object] = {
        "schema_version": "harness-eval-descriptor/v1",
        "trial_id": "trial-1",
        "campaign_id": "campaign-1",
        "arm_id": "arm-1",
        "task_id": "task-1",
        "harness": "claude",
        "auth_mode": "subscription",
        "pin_mode": "host",
        "execution_mode": "headless",
        "trial_root": str(tmp_path),
        "workspace_dir": str(tmp_path),
        "real_binary": str(binary),
        "expected_binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "shim_receipt_path": str(tmp_path / "receipt.json"),
        "child_execs_path": str(tmp_path / "child-execs.jsonl"),
        "hook_socket_path": str(tmp_path / "hook.sock"),
        "hook_fallback_path": str(tmp_path / "hook.jsonl"),
        "hook_hmac_key_hex": HMAC_KEY,
        "extra_argv": [],
        "injected_env": {},
        "scrubbed_env_keys": [],
        "hook_stdout_acks": {"PreToolUse": '{"ack":true}\n'},
    }
    data.update(overrides)
    path = tmp_path / "descriptor.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)
    return path


def _run_module(
    module: str,
    *args: str,
    stdin: bytes = b"",
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(
            (
                "ANTHROPIC_",
                "OPENAI_",
                "CODEX_",
                "AZURE_OPENAI_",
                "GEMINI_",
                "GOOGLE_",
                "COPILOT_",
                "GITHUB_",
                "KIMI_",
                "MOONSHOT_",
                "DAYTONA_",
                "OPENROUTER_",
                "ARTHARNESS_",
            )
        )
        and key not in {"GH_TOKEN", "PYTHONPATH", "PYTHONSAFEPATH"}
    }
    if env:
        clean_env.update(env)
    return subprocess.run(
        [sys.executable, "-P", "-s", "-m", module, *args],
        input=stdin,
        capture_output=True,
        check=False,
        env=clean_env,
        timeout=10,
    )


def _hook(descriptor: Path, payload: dict[str, object]) -> subprocess.CompletedProcess[bytes]:
    return _run_module(
        HOOK_SINK,
        "--descriptor",
        str(descriptor),
        "--event",
        "PreToolUse",
        stdin=json.dumps(payload).encode(),
        env={"TEST_API_KEY": SECRET},
    )


def _verify_hmac(record: dict[str, object]) -> None:
    actual = record.pop("hmac_sha256")
    assert isinstance(actual, str)
    canonical = json.dumps(
        record, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    expected = hmac.new(bytes.fromhex(HMAC_KEY), canonical, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(actual, expected)


@pytest.mark.parametrize("module", ["wire", "scrub", "trampoline", "hook_sink"])
def test_fresh_safe_path_imports_exclude_heavy_dependencies(module: str, tmp_path: Path) -> None:
    # Use a process-local exit observer to inspect the actual -m entrypoint.
    observer = tmp_path / "sitecustomize.py"
    observer.write_text(
        "import atexit, sys, os\n"
        "def record():\n"
        "    with open(os.environ['IMPORT_REPORT'],'w') as report:\n"
        "        report.write('\\n'.join(sys.modules))\n"
        "atexit.register(record)\n",
        encoding="utf-8",
    )
    report = tmp_path / "imports"
    desc = _descriptor(tmp_path, expected_binary_sha256="0" * 64)
    args = {"trampoline": [str(desc), "--"], "hook_sink": [str(desc), "Stop"]}.get(module, [])
    result = _run_module(
        "artagon_eval_core.shims." + module,
        *args,
        stdin=b"{}",
        env={"PYTHONPATH": str(tmp_path), "IMPORT_REPORT": str(report)},
    )
    assert result.returncode == (5 if module == "trampoline" else 0)
    banned = set(
        [
            "pydantic",
            "expression",
            "structlog",
            "detect_secrets",
            "yaml",
            "typer",
            "click",
            "pluggy",
            "duckdb",
            "pyarrow",
            "google",
            "opentelemetry",
            "tomlkit",
            "jinja2",
            "jmespath",
        ]
    )
    loaded = {name.partition(".")[0] for name in report.read_text().splitlines()}
    assert loaded.isdisjoint(banned), sorted(loaded & banned)


def test_trampoline_pins_binary_writes_receipt_and_preserves_arguments(tmp_path: Path) -> None:
    descriptor = _descriptor(tmp_path)
    result = _run_module(
        TRAMPOLINE,
        "--descriptor",
        str(descriptor),
        "--",
        "-c",
        "import sys; print(repr(sys.argv[1:]))",
        "two words",
        "--literal",
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout.decode().strip() == "['two words', '--literal']"
    probe = _run_module(TRAMPOLINE, str(descriptor), "--", "--version")
    assert probe.returncode == 0
    assert json.loads((tmp_path / "child-execs.jsonl").read_bytes())["kind"] == "metadata_probe"
    receipt = json.loads((tmp_path / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["schema_version"] == "harness-eval-shim-exec/v1"
    assert receipt["trial_id"] == "trial-1"
    assert (
        receipt["observed_binary_sha256"]
        == hashlib.sha256(Path(sys.executable).resolve().read_bytes()).hexdigest()
    )


def test_trampoline_rejects_mismatched_pin_before_child_exec(tmp_path: Path) -> None:
    descriptor = _descriptor(tmp_path, expected_binary_sha256="0" * 64)
    result = _run_module(
        TRAMPOLINE,
        "--descriptor",
        str(descriptor),
        "--",
        "-c",
        "print('child-ran')",
    )
    assert result.returncode != 0
    assert b"child-ran" not in result.stdout
    assert not (tmp_path / "receipt.json").exists()


def test_trampoline_consumes_0600_credential_without_receipt_leak(tmp_path: Path) -> None:
    secret_file = tmp_path / "credential"
    secret_file.write_text(SECRET, encoding="utf-8")
    secret_file.chmod(0o600)
    descriptor = _descriptor(
        tmp_path,
        auth_mode="api_key",
        api_key_env_name="TEST_API_KEY",
        secret_api_key_path=str(secret_file),
    )
    result = _run_module(
        TRAMPOLINE,
        "--descriptor",
        str(descriptor),
        "--",
        "-c",
        "import os,sys; sys.exit(0 if os.environ.get('TEST_API_KEY') else 9)",
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert not secret_file.exists()
    assert SECRET.encode() not in (tmp_path / "receipt.json").read_bytes()
    assert SECRET.encode() not in result.stdout + result.stderr


def test_trampoline_rejects_insecure_credential_mode(tmp_path: Path) -> None:
    secret_file = tmp_path / "credential"
    secret_file.write_text(SECRET, encoding="utf-8")
    secret_file.chmod(0o644)
    descriptor = _descriptor(
        tmp_path,
        auth_mode="api_key",
        api_key_env_name="TEST_API_KEY",
        secret_api_key_path=str(secret_file),
    )
    result = _run_module(TRAMPOLINE, "--descriptor", str(descriptor), "--", "-c", "pass")
    assert result.returncode != 0
    assert secret_file.exists()
    assert not (tmp_path / "receipt.json").exists()
    assert SECRET.encode() not in result.stdout + result.stderr


def test_one_shot_env_scrubbing_and_child_status(tmp_path: Path) -> None:
    staged = tmp_path / "env.json"
    staged.write_text(json.dumps({"PROJECTED_VALUE": "fixture"}))
    staged.chmod(0o600)
    descriptor = _descriptor(
        tmp_path,
        secret_env_path=str(staged),
        scrubbed_env_keys=["SCRUB_"],
        injected_env={"INJECTED": "yes"},
    )
    child = (
        "import os,sys;sys.exit(17 if os.getenv('INJECTED')=='yes' and "
        "os.getenv('PROJECTED_VALUE')=='fixture' and 'SCRUB_THIS' not in os.environ else 1)"
    )
    result = _run_module(
        TRAMPOLINE, str(descriptor), "--", "-c", child, env={"SCRUB_THIS": "dropped"}
    )
    assert result.returncode == 17
    assert not staged.exists()
    assert json.loads((tmp_path / "receipt.json").read_bytes())["secret_file_consumed"]


def test_subscription_billing_guard_rejects_injected_metered_env(tmp_path: Path) -> None:
    desc = _descriptor(tmp_path, injected_env={"OPENAI_API_KEY": SECRET})
    result = _run_module(TRAMPOLINE, str(desc), "--", "-c", "pass")
    assert result.returncode == 4
    assert SECRET.encode() not in result.stderr
    assert not (tmp_path / "receipt.json").exists()


def test_hook_fallback_is_authenticated_and_scrubbed(tmp_path: Path) -> None:
    descriptor = _descriptor(tmp_path)
    result = _hook(
        descriptor,
        {"tool_name": "read", "email": EMAIL, "nested": {"message": SECRET}},
    )
    assert result.returncode == 0
    assert result.stdout == b'{"ack":true}\n'
    raw = (tmp_path / "hook.jsonl").read_bytes()
    assert SECRET.encode() not in raw
    assert EMAIL.encode() not in raw
    record: dict[str, object] = json.loads(raw)
    assert record["schema_version"] == "harness-eval-hook-event/v1"
    assert record["transport"] == "hmac_append"
    _verify_hmac(record)


def test_hook_socket_frame_is_authenticated_and_scrubbed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    socket_path = Path("hook.sock")
    descriptor = _descriptor(tmp_path, hook_socket_path=str(socket_path))
    received: list[bytes] = []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(socket_path))
        server.listen(1)
        server.settimeout(5)

        def receive() -> None:
            conn, _ = server.accept()
            with conn:
                chunks: list[bytes] = []
                while chunk := conn.recv(65536):
                    chunks.append(chunk)
                received.append(b"".join(chunks))

        thread = threading.Thread(target=receive, daemon=True)
        thread.start()
        result = _hook(descriptor, {"email": EMAIL, "message": SECRET})
        thread.join(timeout=5)

    assert result.returncode == 0
    assert not thread.is_alive()
    assert len(received) == 1
    assert SECRET.encode() not in received[0]
    assert EMAIL.encode() not in received[0]
    record: dict[str, object] = json.loads(received[0])
    assert record["transport"] == "unix_socket"
    _verify_hmac(record)
    assert not (tmp_path / "hook.jsonl").exists()


def test_hook_rejects_invalid_hmac_key_without_writing_frame(tmp_path: Path) -> None:
    descriptor = _descriptor(tmp_path, hook_hmac_key_hex="invalid")
    result = _hook(descriptor, {"message": SECRET})
    assert SECRET.encode() not in result.stdout + result.stderr
    assert not (tmp_path / "hook.jsonl").exists()


def test_hook_rejects_symlink_fallback(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("original", encoding="utf-8")
    (tmp_path / "hook.jsonl").symlink_to(target)
    descriptor = _descriptor(tmp_path)
    result = _hook(descriptor, {"message": "hello"})
    assert SECRET.encode() not in result.stdout + result.stderr
    assert target.read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize("token_name", ["CLAUDE_EVAL_OAUTH_TOKEN", "COPILOT_EVAL_GITHUB_TOKEN"])
def test_api_key_mode_strips_dedicated_eval_oauth_tokens(tmp_path: Path, token_name: str) -> None:
    secret_file = tmp_path / "credential"
    secret_file.write_text(SECRET, encoding="utf-8")
    secret_file.chmod(0o600)
    descriptor = _descriptor(
        tmp_path,
        auth_mode="api_key",
        api_key_env_name="TEST_API_KEY",
        secret_api_key_path=str(secret_file),
    )
    child = (
        "import os,sys;"
        f"sys.exit(0 if os.environ.get('TEST_API_KEY') and {token_name!r} not in os.environ else 9)"
    )
    result = _run_module(
        TRAMPOLINE,
        str(descriptor),
        "--",
        "-c",
        child,
        env={token_name: "synthetic-subscription-token"},
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")


def _fallback_frames(tmp_path: Path) -> list[dict[str, object]]:
    frames: list[dict[str, object]] = []
    for line in (tmp_path / "hook.jsonl").read_bytes().splitlines():
        record: dict[str, object] = json.loads(line)
        _verify_hmac(record)
        frames.append(record)
    return frames


def test_identity_fields_survive_ambient_secrets_and_short_values_do_not_redact(
    tmp_path: Path,
) -> None:
    trial_id = "trial-identity-1"
    descriptor = _descriptor(tmp_path, trial_id=trial_id)
    env = {"SHORT_TOKEN": "1", "IDENT_TOKEN": trial_id}
    hook = _run_module(
        HOOK_SINK,
        str(descriptor),
        "Stop",
        stdin=json.dumps({"note": f"{trial_id} step 1"}).encode(),
        env=env,
    )
    assert hook.returncode == 0
    (frame,) = _fallback_frames(tmp_path)
    assert frame["trial_id"] == trial_id
    assert frame["harness"] == "claude"
    assert frame["payload"] == {"note": "[REDACTED_SECRET] step 1"}

    launch = _run_module(TRAMPOLINE, str(descriptor), "--", "-c", "pass", env=env)
    assert launch.returncode == 0, launch.stderr.decode(errors="replace")
    assert json.loads((tmp_path / "receipt.json").read_bytes())["trial_id"] == trial_id
    probe = _run_module(TRAMPOLINE, str(descriptor), "--", "--version", env=env)
    assert probe.returncode == 0
    assert json.loads((tmp_path / "child-execs.jsonl").read_bytes())["trial_id"] == trial_id


def test_hook_still_redacts_a_short_declared_secret(tmp_path: Path) -> None:
    declared = "zq7"
    descriptor = _descriptor(tmp_path, otlp_bearer_token=declared)
    result = _run_module(HOOK_SINK, str(descriptor), "Stop", stdin=b'{"m": "xzq7y", "n": 17}')
    assert result.returncode == 0
    (frame,) = _fallback_frames(tmp_path)
    assert frame["payload"] == {"m": "x[REDACTED_SECRET]y", "n": 17}
    assert b"zq7" not in (tmp_path / "hook.jsonl").read_bytes()


@pytest.mark.parametrize(
    ("stdin", "event", "expected"),
    [
        (
            b'{"v": 1e999, "w": [-1e999, 2.5]}',
            "Stop",
            {"payload": {"v": None, "w": [None, 2.5]}, "truncated": False},
        ),
        (
            b"[" * 1100 + b"]" * 1100,
            "Stop",
            {"payload": {}, "truncated": True, "reason": "payload_too_deep"},
        ),
        (
            b'{"k\\ud800": "v\\udfff"}',
            "Stop",
            {"payload": {"k\\ud800": "v\\udfff"}, "truncated": False},
        ),
        (b"{}", "Stop\udcff", {"event_name": "Stop\\udcff", "truncated": False}),
        (b"not json", "Stop", {"payload": {}, "truncated": True}),
    ],
    ids=["non-finite-float", "deep-nesting", "lone-surrogate", "undecodable-event", "bad-json"],
)
def test_hook_always_delivers_one_authenticated_frame_for_hostile_input(
    tmp_path: Path, stdin: bytes, event: str, expected: dict[str, object]
) -> None:
    descriptor = _descriptor(tmp_path)
    result = _run_module(HOOK_SINK, str(descriptor), event, stdin=stdin)
    assert result.returncode == 0
    assert result.stderr == b""
    (frame,) = _fallback_frames(tmp_path)
    assert frame["trial_id"] == "trial-1"
    assert frame["schema_version"] == "harness-eval-hook-event/v1"
    assert {key: frame[key] for key in expected} == expected
    assert ("reason" in frame) is ("reason" in expected)


def test_hot_path_modules_do_not_load_typing_dataclasses_tempfile_or_msgspec(
    tmp_path: Path,
) -> None:
    probe = (
        "import json, sys\n"
        "before = set(sys.modules)\n"
        "from artagon_eval_core.shims import _hot_io, hook_sink, trampoline, wire\n"
        "data = wire.encode_json_bytes({'a': 1}, force_stdlib=True)\n"
        "_hot_io.primary_receipt(sys.argv[1], data)\n"
        "try:\n"
        "    _hot_io.primary_receipt(sys.argv[1], b'second')\n"
        "except FileExistsError:\n"
        "    print(json.dumps(sorted(set(sys.modules) - before)))\n"
    )
    receipt = tmp_path / "receipts" / "receipt.json"
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONSAFEPATH"}}
    result = subprocess.run(
        [sys.executable, "-P", "-s", "-c", probe, str(receipt)],
        capture_output=True,
        check=True,
        env=env,
        timeout=10,
    )
    loaded = set(json.loads(result.stdout))
    banned = {"dataclasses", "typing", "tempfile", "importlib.util", "inspect", "msgspec", "shutil"}
    assert loaded.isdisjoint(banned), sorted(loaded & banned)
    assert receipt.read_bytes() == b'{"a":1}\n'
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert [path.name for path in receipt.parent.iterdir()] == ["receipt.json"]


def _accept_frames(
    server: socket.socket, stop_event: threading.Event, received: list[bytes]
) -> None:
    while not stop_event.is_set():
        try:
            conn, _ = server.accept()
        except TimeoutError:
            continue
        except OSError:
            break
        with conn:
            chunks: list[bytes] = []
            while chunk := conn.recv(65536):
                chunks.append(chunk)
            frame = b"".join(chunks).strip()
            if frame:
                received.append(frame)


def _measure_hotpath_samples(
    descriptor: Path, env: dict[str, str]
) -> tuple[list[float], list[float]]:
    stdlib_prelude = (
        "import dataclasses, fcntl, functools, hashlib, hmac, importlib.util, "
        "json, os, re, signal, socket, stat, sys, time, types, typing\n"
    )
    baseline_probe = (
        stdlib_prelude + "with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as _w:\n"
        "    _w.connect(sys.argv[1])\n"
        "t0 = time.perf_counter_ns()\n"
        "with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as _s:\n"
        "    _s.connect(sys.argv[1])\n"
        "    _s.sendall(b'\\n')\n"
        "t1 = time.perf_counter_ns()\n"
        "print((t1 - t0) / 1_000_000.0)\n"
    )
    shim_probe = (
        stdlib_prelude + "with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as _w:\n"
        "    _w.connect(sys.argv[2])\n"
        "os.close(os.open(sys.argv[1], os.O_RDONLY))\n"
        "t0 = time.perf_counter_ns()\n"
        "from artagon_eval_core.shims import hook_sink\n"
        "rc = hook_sink.main(['--descriptor', sys.argv[1], '--event', 'PreToolUse'])\n"
        "t1 = time.perf_counter_ns()\n"
        "assert rc == 0\n"
        "print((t1 - t0) / 1_000_000.0)\n"
    )
    sample_payload = '{"tool_name":"Bash","tool_use_id":"perf-1"}'
    baseline_ms: list[float] = []
    shim_ms: list[float] = []
    for _ in range(21):
        p_base = subprocess.run(
            [sys.executable, "-P", "-s", "-c", baseline_probe, "hook.sock"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        baseline_ms.append(float(p_base.stdout.strip()))
        p_shim = subprocess.run(
            [sys.executable, "-P", "-s", "-c", shim_probe, str(descriptor), "hook.sock"],
            env=env,
            input=sample_payload,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        lines = p_shim.stdout.strip().splitlines()
        assert lines[0] == '{"ack":true}'
        shim_ms.append(float(lines[-1]))
    return baseline_ms, shim_ms


def test_hook_invocation_overhead_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify cold shim import + Unix-socket round-trip across 21 fresh -P -s subprocesses.

    Follows ADR-0012 and reference `test_ahe_hooks.py`: pre-loading CPython's stdlib
    prerequisites and performing a 0-byte `AF_UNIX` warmup handshake before `t0` inside
    each fresh `-P -s` subprocess isolates true cold `artagon_eval_core.shims.*` import +
    descriptor decode + secret scrub + HMAC-SHA256 + Unix-socket round-trip from macOS
    Endpoint Security kernel auth stalls (`ES_EVENT_TYPE_AUTH_EXEC`, `amfid`,
    `ES_EVENT_TYPE_AUTH_UIPC_CONNECT`).
    """
    monkeypatch.chdir(tmp_path)
    pycache_dir = tmp_path / "pycache"
    pycache_dir.mkdir(parents=True, exist_ok=True)
    descriptor = _descriptor(tmp_path, hook_socket_path="hook.sock")
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "PYTHONSAFEPATH"}
    }
    env["PYTHONPYCACHEPREFIX"] = str(pycache_dir)

    received: list[bytes] = []
    stop_event = threading.Event()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind("hook.sock")
        server.listen(64)
        server.settimeout(0.2)
        listener = threading.Thread(
            target=_accept_frames, args=(server, stop_event, received), daemon=True
        )
        listener.start()
        try:
            cli_res = subprocess.run(
                [
                    sys.executable,
                    "-P",
                    "-s",
                    "-m",
                    HOOK_SINK,
                    "--descriptor",
                    str(descriptor),
                    "--event",
                    "PreToolUse",
                ],
                env=env,
                input=b'{"tool_name":"Bash","tool_use_id":"warmup"}',
                capture_output=True,
                timeout=10,
                check=False,
            )
            assert cli_res.returncode == 0, cli_res.stderr.decode(errors="replace")
            assert cli_res.stdout == b'{"ack":true}\n'
            baseline_ms, shim_ms = _measure_hotpath_samples(descriptor, env)
            deadline = time.monotonic() + 2.0
            while len(received) < 22 and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            stop_event.set()
            listener.join(timeout=2.0)

    assert len(received) >= 22
    for raw_frame in received:
        record: dict[str, object] = json.loads(raw_frame)
        assert record["transport"] == "unix_socket"
        _verify_hmac(record)

    delta = statistics.median(shim_ms) - statistics.median(baseline_ms)
    p95 = sorted(shim_ms)[19]
    timing = (
        f"cold delta {delta:.2f} ms "
        f"(shim med={statistics.median(shim_ms):.2f} ms, "
        f"base med={statistics.median(baseline_ms):.2f} ms), "
        f"socket p95 {p95:.2f} ms"
    )
    assert delta <= 5.0, timing
    assert p95 <= 250.0, timing
