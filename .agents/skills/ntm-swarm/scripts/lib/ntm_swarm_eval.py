"""Anchored JSON and worker handshake for the existing NTM lifecycle owner.

This helper does not allocate trials or create tmux sessions. The shell owner
supplies its existing ownership record and remains responsible for pane cleanup.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
import tomllib
from contextlib import contextmanager, suppress
from pathlib import Path

CLEANUP_OPERATION_BUDGET_SECONDS = 30

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts/lib"))
try:
    import skill_experiment_contract as contract
    from skill_experiment_native import (
        _identity,
        _manifest,
        _owned_group_observation,
        _startup_diagnostic,
    )
except ModuleNotFoundError:
    print(
        "ntm-eval-owner: eval-run requires the repository scientific Python helpers; installed ordinary NTM commands remain available",
        file=sys.stderr,
    )
    raise SystemExit(8) from None


def stderr_best_effort(message):
    """Write one fixed record to an optional private pipe, never shared stderr."""
    try:
        if not isinstance(message, str):
            return
        data = (message + "\n").encode("ascii")
        if len(data) > 256:
            return
        parsed = _startup_diagnostic(data)
        if data != b"ntm-eval-owner:v1 code=guard_failure\n" and (
            parsed is None
            or data != (f"ntm-eval-startup:v1 stage={parsed[0]} code={parsed[1]}\n").encode("ascii")
        ):
            return
        channel = os.environ.get("NTM_EVAL_DIAGNOSTIC_FD", "")
        if not re.fullmatch(r"[0-9]{1,9}", channel) or int(channel) < 3:
            return
        descriptor = int(channel)
        if (
            signal.getsignal(signal.SIGPIPE) != signal.SIG_IGN
            or not stat.S_ISFIFO(os.fstat(descriptor).st_mode)
            or os.get_blocking(descriptor)
        ):
            return
        # Both ends are owned by the native caller. With its nonblocking mode
        # preserved, this small record either writes once or is silently lost.
        os.write(descriptor, data)
    except (OSError, ValueError, UnicodeError):
        pass


@contextmanager
def startup_operation(stage, operation):
    """Emit fixed context without exposing exception text, paths or config."""
    try:
        yield
    except (contract.ContractError, OSError, ValueError, KeyError, TypeError) as error:
        error._startup_reported = True
        stderr_best_effort(f"ntm-eval-startup:v1 stage={stage} code={operation}")
        raise


def harness():
    files = {
        "worker": ROOT / "scripts/lib/skill_experiment_native.py",
        "contract": ROOT / "scripts/lib/skill_experiment_contract.py",
        "owner_helper": Path(__file__),
        "owner_library": Path(__file__).with_name("ntm_swarm.sh"),
        "owner_eval_library": Path(__file__).with_suffix(".sh"),
        "agent_mode": Path(__file__).parent.parent / "ntm-agent-mode.sh",
    }
    return {
        "scope": "external-repository",
        "files": {
            role: {"path": str(path), "sha256": contract.snapshot_file(path)["sha256"]}
            for role, path in files.items()
        },
    }


def paths(path, digest, directory, *, reconcile=False):
    timeout = os.environ.get("MCP_TOOL_TIMEOUT")
    if (
        not reconcile
        and timeout is not None
        and (not re.fullmatch(r"[0-9]{1,9}", timeout) or int(timeout) < 1)
    ):
        raise contract.ContractError("MCP_TOOL_TIMEOUT must be a bounded positive integer")
    runtime = os.environ.get("NTM_EVAL_PYTHON")
    runtime_hash = os.environ.get("NTM_EVAL_PYTHON_SHA256")
    if not reconcile and (runtime or runtime_hash):
        if not runtime or not runtime_hash or os.path.realpath(sys.executable) != runtime:
            raise contract.ContractError("eval interpreter differs from caller runtime")
        contract._sha(runtime_hash)
        contract.snapshot_file(runtime, runtime_hash, max_bytes=contract.MAX_BUNDLE_BYTES)
    contract._sha(digest)
    manifest = _manifest(contract.load_json_snapshot(path, digest), validate_files=not reconcile)
    output = Path(manifest["output_dir"])
    if Path(path) != output / "manifest.json" or Path(directory) != output / "owner":
        raise contract.ContractError(
            "eval manifest or owner directory is outside its approved location"
        )
    if not reconcile and (Path(directory) / "claim.json").exists():
        claim = contract.load_json_snapshot(Path(directory) / "claim.json")
        if claim.get("harness") != harness():
            raise contract.ContractError("repository eval harness changed since claim")
        admission = contract.consume_native_admission(manifest, digest, ROOT, consume=False)
        if admission != claim.get("admission"):
            raise contract.ContractError("authoritative native admission changed")
        verify_spawn_config(claim, manifest["client"], Path(directory))
        verify_spawn_adapter(claim)
    return manifest, output, Path(directory)


def public_snapshot(snapshot):
    return {key: value for key, value in snapshot.items() if key != "data"}


def spawn_tools(bash):
    # An existing caller override may enforce another policy. Never replace it.
    if os.environ.get("NTM_TMUX_BINARY"):
        raise contract.ContractError(
            "eval pane setup does not support an existing NTM_TMUX_BINARY override"
        )
    executable = shutil.which("tmux")
    if not executable:
        raise contract.ContractError("eval pane setup requires tmux")
    interpreter = os.path.realpath(sys.executable)
    if any(character.isspace() for character in interpreter):
        raise contract.ContractError(
            "eval pane setup requires a fixed interpreter path without whitespace"
        )
    python = contract.snapshot_file(interpreter, max_bytes=contract.MAX_BUNDLE_BYTES)
    native_headers = {
        b"\x7fELF",
        b"\xfe\xed\xfa\xce",
        b"\xce\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf",
        b"\xcf\xfa\xed\xfe",
        b"\xca\xfe\xba\xbe",
        b"\xbe\xba\xfe\xca",
        b"\xca\xfe\xba\xbf",
        b"\xbf\xba\xfe\xca",
    }
    if python["data"][:4] not in native_headers or not os.access(interpreter, os.X_OK):
        raise contract.ContractError("eval pane setup requires a native Python executable")
    return {
        "bash": bash,
        "tmux": public_snapshot(
            contract.snapshot_file(
                os.path.realpath(executable), max_bytes=contract.MAX_BUNDLE_BYTES
            )
        ),
        "python": public_snapshot(python),
    }


def write_spawn_adapter(directory, session, tools):
    """Select a clean initial shell only for this fresh, single-worker session."""
    # tmux executes a multi-argument command directly, without default-shell -c.
    # NTM's original pane guard still runs against the resulting Bash process.
    verification = """def verified(role):
    pin = context[role]
    descriptor = os.open(pin["path"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size != pin["size"]:
            raise ValueError("runtime file shape changed")
        content = bytearray()
        while len(content) <= pin["size"]:
            chunk = os.read(descriptor, min(65536, pin["size"] + 1 - len(content)))
            if not chunk: break
            content.extend(chunk)
        after = os.fstat(descriptor)
        fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
        if (any(getattr(before, key) != getattr(after, key) for key in fields)
                or after.st_dev != pin["identity"]["device"] or after.st_ino != pin["identity"]["inode"]
                or hashlib.sha256(content).hexdigest() != pin["sha256"]):
            raise ValueError("runtime file identity changed")
    finally:
        os.close(descriptor)
    return pin["path"]
"""
    bootstrap = """try:
    bash = verified("bash")
    hooks = {"PROMPT_COMMAND", "PS0", "PS1", "PS2", "PS4", "BASH_ENV", "ENV",
             "SHELLOPTS", "BASHOPTS", "BASH_XTRACEFD"}
    environment = {key: value for key, value in os.environ.items()
                   if key not in hooks and not key.startswith("BASH_FUNC_")
                   and not value.startswith("() {")}
    environment.update(HISTFILE=os.devnull, HISTSIZE="0", HISTFILESIZE="0")
    os.execve(bash, [bash, "--noprofile", "--norc", "-i"], environment)
except (OSError, ValueError, KeyError, TypeError):
    print("ntm-eval-owner: pinned pane bootstrap refused execution", file=sys.stderr)
    raise SystemExit(3)
"""

    def write_program(name, context, body):
        program = (
            "import hashlib, json, os, stat, sys\ncontext = json.loads("
            + repr(json.dumps(context, sort_keys=True))
            + ")\n"
            + verification
            + body
        )
        data = ("#!" + tools["python"]["path"] + " -IS\n" + program).encode()
        destination = directory / name
        with contract._directory(directory, create=True) as parent:
            descriptor = os.open(
                destination.name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o500,
                dir_fd=parent,
            )
            try:
                pending = data
                while pending:
                    pending = pending[os.write(descriptor, pending) :]
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.fsync(parent)
        return public_snapshot(contract.snapshot_file(destination))

    bootstrap_pin = write_program("pane-bootstrap", tools, bootstrap)
    context = {**tools, "session": session, "bootstrap": bootstrap_pin}
    adapter = """def owns_creation(argv):
    if not argv or argv[0] != "new-session":
        return False
    index, owned = 1, False
    while index < len(argv):
        argument = argv[index]
        if argument == "--" or argument == "-" or not argument.startswith("-"):
            break
        options = argument[1:]
        while options:
            option, options = options[0], options[1:]
            if option in "AdDEPX":
                continue
            if option not in "cefFnstxy":
                return owned
            if options:
                value, options = options, ""
            else:
                index += 1
                if index >= len(argv):
                    return owned
                value = argv[index]
            owned = owned or (option == "s" and value == context["session"])
        index += 1
    return owned
try:
    argv = sys.argv[1:]
    tmux = verified("tmux")
    if owns_creation(argv):
        if (len(argv) != 10 or argv[:3] != ["new-session", "-d", "-s"]
                or argv[4] != "-c" or argv[6] != "-x" or argv[8] != "-y"
                or not argv[7].isdigit() or not argv[9].isdigit()):
            raise ValueError("unsupported owned session creation arguments")
        argv += ["--", verified("python"), "-I", "-S", verified("bootstrap")]
    environment = dict(os.environ)
    environment.pop("NTM_TMUX_BINARY", None)
    os.execve(tmux, [tmux, *argv], environment)
except (OSError, ValueError, KeyError, TypeError):
    print("ntm-eval-owner: pinned pane adapter refused execution", file=sys.stderr)
    raise SystemExit(3)
"""
    return {**context, "adapter": write_program("tmux-adapter", context, adapter)}


def verify_spawn_adapter(claim, actual=False):
    context = claim["spawn_context"]
    for role in ("adapter", "bootstrap", "tmux", "bash", "python"):
        pin = context[role]
        if (
            public_snapshot(
                contract.snapshot_file(
                    pin["path"], pin["sha256"], max_bytes=contract.MAX_BUNDLE_BYTES
                )
            )
            != pin
        ):
            raise contract.ContractError("eval pane adapter runtime changed")
    if actual and os.environ.get("NTM_TMUX_BINARY") != context["adapter"]["path"]:
        raise contract.ContractError("actual tmux adapter differs from the claimed adapter")


def route_config(path, client):
    """Admit the managed mode wrapper and known model/search template only."""
    source = contract.snapshot_file(path)
    config = tomllib.loads(source["data"].decode())
    key = "codex" if client == "codex" else "antigravity"
    command = config.get("agents", {}).get(key)
    if not isinstance(command, str):
        raise contract.ContractError("unknown managed client launch route")
    # The normal managed Codex template has this optional persona branch.
    # No persona is supplied for evals; validate its exact shape, while leaving
    # the actual configuration untouched for NTM to render.
    checked = command
    persona = re.search(r"\{\{if \.SystemPromptFile\}\}(.*?)\{\{end\}\}", checked)
    if persona:
        if not re.fullmatch(
            r"""\s+-c\s+developer_instructions=["']?\$\(cat\s+\{\{shellQuote \.SystemPromptFile\}\}\)["']?\s*""",
            persona[1],
        ):
            raise contract.ContractError("unknown managed persona template")
        checked = checked[: persona.start()] + checked[persona.end() :]
    if any(token in checked for token in (";", "&&", "||", "`", "$(", "\n", "\r")):
        raise contract.ContractError("unknown managed client launch route")
    for expression in re.findall(r"\{\{(.*?)\}\}", checked):
        if expression not in {
            "if .Model",
            "if .ReasoningEffort",
            "end",
            "agyBinary",
            ".Model",
            "shellQuote .Model",
            "shellQuote .ReasoningEffort",
        } and not re.fullmatch(
            r'shellQuote \(\.(?:Model|ReasoningEffort) \| default "[A-Za-z0-9_.-]+"\)', expression
        ):
            raise contract.ContractError("unknown managed launch template")
    # Preserve the CLI token while removing optional Go-template declarations.
    reduced = checked.replace("{{agyBinary}}", "agy")
    reduced = re.sub(r"\{\{.*?\}\}", "", reduced)
    tokens = shlex.split(reduced)
    expected_key = "cod" if client == "codex" else "agy"
    if (
        len(tokens) < 4
        or Path(tokens[0]).name not in {"ntm-agent-mode", "ntm-agent-mode.sh"}
        or tokens[1:4] != ["exec", expected_key, client]
        or any(
            token not in {"--search", "--model", "-m", "-c", "--config", "model_reasoning_effort="}
            for token in tokens[4:]
        )
    ):
        raise contract.ContractError("unknown custom launch route; no launch flags were removed")
    requested = os.path.expanduser(tokens[0])
    executable = shutil.which(requested) if "/" not in requested else requested
    if not executable or not Path(executable).is_absolute():
        raise contract.ContractError("managed wrapper cannot be resolved")
    resolved = Path(executable).resolve(strict=True)
    canonical = Path(__file__).parent.parent / "ntm-agent-mode.sh"
    if resolved != canonical:
        raise contract.ContractError("custom mode wrapper differs from the pinned harness")
    wrapper = public_snapshot(contract.snapshot_file(resolved))
    prefix = re.match(r"""^\s*(?:'[^']*'|"[^"]*"|[^\s]+)(?P<tail>\s+.*)$""", command)
    if prefix is None:
        raise contract.ContractError("unsupported managed wrapper encoding")
    # Private config uses the exact reviewed wrapper path, preventing the
    # tmux server's PATH or a later alias change from choosing another program.
    normalized = shlex.quote(str(canonical)) + prefix["tail"]
    return {
        "config": public_snapshot(source),
        "wrapper": wrapper,
        "template_sha256": contract.canonical_hash(command),
        "normalized_template_sha256": contract.canonical_hash(normalized),
    }, normalized


def verify_spawn_config(claim, client, directory, actual_path=None):
    base, _ = route_config(claim["base_route"]["config"]["path"], client)
    if base != claim["base_route"]:
        raise contract.ContractError("managed base config or wrapper changed since claim")
    record_path = directory / "spawn-config.json"
    if not record_path.exists() and not record_path.is_symlink():
        if actual_path is not None:
            raise contract.ContractError("pinned spawn config missing")
        return
    record = contract.load_json_snapshot(record_path)
    pin = record["config"]
    if actual_path is not None and str(actual_path) != pin["path"]:
        raise contract.ContractError("actual NTM spawn config differs from the pinned config")
    if public_snapshot(contract.snapshot_file(pin["path"], pin["sha256"])) != pin:
        raise contract.ContractError("private spawn config identity changed")
    observed, _ = route_config(pin["path"], client)
    if (
        observed["template_sha256"] != base["normalized_template_sha256"]
        or observed["wrapper"] != base["wrapper"]
    ):
        raise contract.ContractError("actual spawn route differs from the admitted route")


def pin_spawn_config(manifest, directory, source_path):
    claim = contract.load_json_snapshot(directory / "claim.json")
    verify_spawn_config(claim, manifest["client"], directory)
    observed, normalized = route_config(source_path, manifest["client"])
    if (
        observed["template_sha256"] != claim["base_route"]["template_sha256"]
        or observed["wrapper"] != claim["base_route"]["wrapper"]
    ):
        raise contract.ContractError("generated config launch route changed since claim")
    source = contract.snapshot_file(source_path, observed["config"]["sha256"])
    key = "codex" if manifest["client"] == "codex" else "antigravity"
    text = source["data"].decode()
    lines = text.splitlines(keepends=True)
    section = None
    count = 0
    for index, line in enumerate(lines):
        header = re.fullmatch(r"\s*\[([^\[\]]+)\]\s*(?:#.*)?\n?", line)
        if header:
            section = header[1]
        elif section == "agents" and re.match(r"\s*" + key + r"\s*=", line):
            lines[index] = key + " = " + json.dumps(normalized, ensure_ascii=False) + "\n"
            count += 1
    if count != 1:
        raise contract.ContractError("unsupported generated launch config layout")
    data = "".join(lines).encode()
    before = tomllib.loads(text)
    before["agents"][key] = normalized
    if tomllib.loads(data.decode()) != before:
        raise contract.ContractError("private config changed unrelated settings")
    # Keep the private snapshot beside the managed config, preserving relative
    # agent-definition paths. Never place secret-bearing config in trial data.
    destination = Path(source_path).with_name("eval-" + manifest["nonce"] + ".toml")
    with contract._directory(destination.parent) as parent:
        descriptor = os.open(
            destination.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o400,
            dir_fd=parent,
        )
        try:
            pending = data
            while pending:
                pending = pending[os.write(descriptor, pending) :]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.fsync(parent)
    pin = public_snapshot(contract.snapshot_file(destination))
    contract.write_json_once(directory / "spawn-config.json", {"config": pin})
    verify_spawn_config(claim, manifest["client"], directory, destination)
    return {"config_path": str(destination)}


def bound(directory, original, original_digest, *, reconcile=False):
    dispatch = contract.load_json_snapshot(directory / "dispatch.json")
    pinned = contract.load_json_snapshot(
        directory / "bound-manifest.json", dispatch["manifest_sha256"]
    )
    _manifest(pinned, validate_files=not reconcile)
    if (
        {key: value for key, value in pinned.items() if key != "ntm"}
        != {key: value for key, value in original.items() if key != "ntm"}
        or dispatch.get("original_manifest_sha256") != original_digest
        or dispatch.get("identity") != _identity(pinned, dispatch["manifest_sha256"])
    ):
        raise contract.ContractError("bound manifest changed the registered attempt")
    return pinned, dispatch


def client_route(argv, manifest):
    if not argv:
        raise contract.ContractError("managed client route missing")
    executable = shutil.which(argv[0])
    expected = shutil.which(manifest["client"])
    if not executable or not expected or os.path.realpath(executable) != os.path.realpath(expected):
        raise contract.ContractError("custom client executable is unsupported")
    index = 1
    while index < len(argv):
        flag = argv[index]
        if flag == "--search" and manifest["client"] == "codex":
            index += 1
        elif flag in {"--model", "-m"} and index + 1 < len(argv):
            if argv[index + 1] != manifest["requested_model"]:
                raise contract.ContractError("managed route model differs from frozen request")
            index += 2
        elif flag in {"-c", "--config"} and index + 1 < len(argv) and manifest["client"] == "codex":
            if not re.fullmatch(r'model_reasoning_effort=(?:"?[a-z]+"?)', argv[index + 1]):
                raise contract.ContractError("unknown managed config override")
            index += 2
        else:
            raise contract.ContractError("unknown managed argument; route was not weakened")
    return [str(Path(executable).absolute()), *argv[1:]]


def empty_group(group):
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False


def provider_witness(output, identity, worker_pid):
    """A PID file alone never authorizes signaling an unrelated process."""
    try:
        claim = contract.load_json_snapshot(output / "provider-start.json")
        if any(claim.get(key) != value for key, value in identity.items()):
            return None
        pid, group = claim.get("provider_pid"), claim.get("provider_pgid")
        if type(pid) is not int or pid <= 0 or group != pid:
            return None
        observed = (
            subprocess.run(
                ["ps", "-o", "ppid=", "-o", "lstart=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            )
            .stdout.strip()
            .split(None, 1)
        )
        if len(observed) != 2 or observed[0] != str(worker_pid) or os.getpgid(pid) != group:
            return None
        return {
            "provider_pid": pid,
            "provider_pgid": group,
            "process_start_identity": observed[1].strip(),
            "ownership_basis": "observed-live-worker-child",
        }
    except (contract.ContractError, OSError, subprocess.SubprocessError, ValueError):
        return None


def cleanup_provider(output, identity, witness):
    result = {
        "quiescent": None,
        "signals": [],
        "scope": "owned-provider-process-group",
        "ownership_basis": "non-child-observation-only",
        "reason": "provider start evidence unavailable",
    }
    try:
        claim = contract.load_json_snapshot(output / "provider-start.json")
        if any(claim.get(key) != value for key, value in identity.items()):
            raise contract.ContractError("provider start identity mismatch")
        pid, group = claim.get("provider_pid"), claim.get("provider_pgid")
        if type(pid) is not int or pid <= 0 or group != pid:
            raise contract.ContractError("provider group claim invalid")
        result.update(provider_pid=pid, provider_pgid=group)
        if witness and witness.get("provider_pid") == pid and witness.get("provider_pgid") == group:
            result["process_start_identity"] = witness.get("process_start_identity")
        else:
            try:
                observed = contract.load_json_snapshot(output / "provider-identity.json")
                if (
                    all(observed.get(key) == value for key, value in identity.items())
                    and observed.get("provider_pid") == pid
                    and observed.get("provider_pgid") == group
                ):
                    result["process_start_identity"] = observed.get("process_start_identity")
            except (contract.ContractError, OSError, ValueError):
                pass
        if empty_group(group):
            return {**result, "quiescent": True, "reason": "already quiescent"}
        # A saved observation of the worker's child cannot reserve its PID.
        # Only the worker can retain that direct-child authority through its
        # final group signals. This launcher observes; it never guesses.
        return {
            **result,
            "reason": "provider ownership is not retained by this launcher; no signal sent",
        }
    except (contract.ContractError, OSError, subprocess.SubprocessError, ValueError) as error:
        result["reason"] = "provider cleanup uncertain: " + type(error).__name__
    return result


def cleanup_worker(process, *, authority_lost=False):
    """Resolve the retained worker group before the one final bounded reap."""
    began = time.monotonic()
    deadline = began + 6
    result = {
        "signals": [],
        "group_empty": None,
        "reaped": False,
        "exit_code": None,
        "scope": "retained-direct-worker-process-group",
        "ownership_error": None,
        "budget_seconds": 6,
    }

    def observe():
        left = deadline - time.monotonic() - 0.25
        if left <= 0:
            raise TimeoutError("worker cleanup observation deadline expired")
        return _owned_group_observation(process, min(1, left))

    def no_live_members(observed):
        return observed["leader_exited"] and not observed["members"]

    try:
        if authority_lost:
            raise ChildProcessError("worker child authority was already lost")
        current = observe()
        if not no_live_members(current):
            # This observation is fresh, and no reap occurs before any signal.
            os.killpg(process.pid, signal.SIGTERM)
            result["signals"].append("TERM")
            grace = min(deadline - 0.75, time.monotonic() + 5)
            while time.monotonic() < grace:
                current = observe()
                if current["leader_exited"]:
                    break
                time.sleep(0.05)
            if not no_live_members(current):
                current = observe()
                if not no_live_members(current):
                    os.killpg(process.pid, signal.SIGKILL)
                    result["signals"].append("KILL")
        while time.monotonic() < deadline - 0.25:
            current = observe()
            if no_live_members(current) and not current["zombie_members"]:
                break
            time.sleep(0.05)
        result["group_empty"] = no_live_members(current) and not current["zombie_members"]
    except ChildProcessError as error:
        authority_lost = True
        result.update(reaped=None, ownership_error=type(error).__name__)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        result["ownership_error"] = type(error).__name__
    # No group observation or signal follows this reap; the PID may be reused.
    # Popen.wait() can synthesize status zero after ECHILD. Only an actual
    # waitpid result supplies exit evidence; known lost authority stays unknown.
    if not authority_lost:
        try:
            while True:
                waited, status = os.waitpid(process.pid, os.WNOHANG)
                if waited == process.pid:
                    process.returncode = os.waitstatus_to_exitcode(status)
                    result.update(reaped=True, exit_code=process.returncode)
                    break
                if waited != 0:
                    raise ChildProcessError("worker wait returned another child")
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                time.sleep(min(0.05, left))
        except ChildProcessError as error:
            result.update(reaped=None, reap_error=type(error).__name__)
        except OSError as error:
            result["reap_error"] = type(error).__name__
    result["elapsed_seconds"] = time.monotonic() - began
    return result


def cleanup_context(path, digest, directory, ownership_path):
    """Read retained ownership after expiry; this path cannot dispatch work."""
    manifest = _manifest(contract.load_json_snapshot(path, digest))
    output = Path(manifest["output_dir"])
    if Path(path) != output / "manifest.json" or Path(directory) != output / "owner":
        raise contract.ContractError("cleanup manifest is outside its approved location")
    claim = contract.load_json_snapshot(Path(directory) / "claim.json")
    record = contract.load_json_snapshot(ownership_path)
    journal = contract.load_json_snapshot(Path(ownership_path).parent / "eval.json")
    if (
        claim.get("original_manifest_sha256") != digest
        or record.get("lifecycle_owner") != "ntm-swarm"
        or record.get("session") != claim.get("session")
        or journal.get("run_id") != record.get("run_id")
        or journal.get("manifest_sha256") != digest
        or journal.get("owner_directory") != str(directory)
    ):
        raise contract.ContractError("retained eval ownership differs from this attempt")
    return manifest, claim, record


def machine_status(manifest, record, directory, fields, raw):
    pane, pid, started, created, cwd, session, index = fields
    if (
        not re.fullmatch(r"%[0-9]+", pane)
        or not pid.isdigit()
        or int(pid) <= 0
        or not started
        or not created.isdigit()
        or not index.isdigit()
        or session != record["session"]
        or Path(cwd).resolve() != Path(record["project_root"]).resolve()
    ):
        raise contract.ContractError("owned scientific pane identity is incomplete")
    creation = contract.load_json_snapshot(directory / "creation.json")
    if (
        creation.get("run_id") != record["run_id"]
        or creation.get("session") != session
        or int(created) < creation["spawn_started"]
    ):
        raise contract.ContractError("scientific pane lacks this spawn's creation proof")
    proof = {
        "run_id": record["run_id"],
        "session": session,
        "pane_id": pane,
        "pane_pid": int(pid),
        "process_start_identity": started,
        "session_created": int(created),
        "cwd": cwd,
    }
    proof_path = directory / "pane-proof.json"
    if proof_path.exists() or proof_path.is_symlink():
        if contract.load_json_snapshot(proof_path) != proof:
            raise contract.ContractError("scientific pane generation changed")
    else:
        contract.write_json_once(proof_path, proof)
    if not isinstance(raw, dict) or raw.get("session", session) != session:
        raise contract.ContractError("NTM status belongs to another session")
    reported = raw.get("panes", [])
    if (
        not isinstance(reported, list)
        or len(reported) > 1
        or any(not isinstance(row, dict) or row.get("pane_id") != pane for row in reported)
    ):
        raise contract.ContractError("NTM status contains an unowned pane")
    original = reported[0] if reported else {}
    # Type here is the assigned slot, never observed CLI loading or execution.
    requested = manifest["client"]
    row = {
        **original,
        "pane_id": pane,
        "index": int(index),
        "type": requested,
        "variant": manifest["requested_model"],
        "pane_started_at": "owned-worker:" + str(pid) + ":" + started,
        "observed_type": original.get("type", "not-reported"),
        "type_basis": "requested-provider-slot",
        "execution_kind": "gated-scientific-worker",
    }
    return {
        **raw,
        "session": session,
        "exists": True,
        "working_directory": record["project_root"],
        "panes": [row],
        "eval_pane_proof": proof,
    }


def launch(original, digest, output, directory, argv):
    claim = contract.load_json_snapshot(directory / "claim.json")
    expires_at = claim["admission"]["expires_at"]
    remaining = min(original["limits"]["wall_seconds"], expires_at - time.time())
    if remaining <= 0:
        raise contract.ContractError("authoritative native deadline expired before worker launch")
    deadline = time.monotonic() + remaining
    while not (directory / "dispatch.json").exists():
        if time.monotonic() >= deadline:
            raise contract.ContractError("owner did not bind the attempt")
        time.sleep(0.1)
    manifest, dispatch = bound(directory, original, digest)
    identity = dispatch["identity"]
    if os.environ.get("TMUX_PANE") != manifest["ntm"]["pane"]:
        raise contract.ContractError("worker launch pane differs from owner binding")
    route = client_route(argv, manifest)
    # An exclusive launch record makes manual respawn non-replayable too.
    contract.write_json_once(directory / "launch-claim.json", identity)
    environment = dict(
        os.environ, NTM_EVAL_CLIENT_ARGV=json.dumps(route), NTM_EVAL_DEADLINE_WALL=str(expires_at)
    )
    worker = ROOT / "scripts/lib/skill_experiment_native.py"
    process = None
    started = ""
    interrupted = False
    termination_cause = "none"
    failure = None
    witness = None
    pending_signals = []

    def stop(signum, frame):
        # A narrow probe may catch InterruptedError as OSError. Preserve the
        # intent independently so its caller still stops on the next boundary.
        pending_signals.append(signum)
        if process is None:
            return
        raise InterruptedError("owner launch interrupted")

    previous = {
        number: signal.signal(number, stop)
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    }
    previous_sigchld = signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    worker_cleanup = None
    try:
        if pending_signals:
            raise InterruptedError("owner interrupted before worker launch")
        process = subprocess.Popen(
            [
                sys.executable,
                str(worker),
                "worker",
                str(directory / "bound-manifest.json"),
                dispatch["manifest_sha256"],
            ],
            env=environment,
            start_new_session=True,
        )
        if pending_signals:
            raise InterruptedError("owner interrupted during worker launch")
        started = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(process.pid)],
            capture_output=True,
            text=True,
            timeout=1,
            check=False,
        ).stdout.strip()
        contract.write_json_once(
            directory / "worker-start.json",
            {
                **identity,
                "worker_pid": process.pid,
                "worker_pgid": process.pid,
                "process_start_identity": started,
                "client_route_sha256": contract.canonical_hash(route),
            },
        )
        while True:
            if pending_signals:
                raise InterruptedError("owner launch interrupted during a probe")
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired("owned scientific worker", remaining)
            try:
                observed = _owned_group_observation(process, min(1, left))
            except subprocess.TimeoutExpired:
                continue
            if pending_signals:
                raise InterruptedError("owner launch interrupted during a probe")
            if observed["leader_exited"]:
                break
            if witness is None:
                witness = provider_witness(output, identity, process.pid)
            if pending_signals:
                raise InterruptedError("owner launch interrupted during a probe")
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    except subprocess.TimeoutExpired:
        interrupted = True
        termination_cause = "deadline_expired"
    except InterruptedError:
        interrupted = True
        termination_cause = "owner_interrupted"
    except Exception as error:
        failure = error
        termination_cause = "worker_failure"
    finally:
        # Repeated pane signals cannot interrupt reap or erase its terminal
        # evidence. Restore the caller's handlers even when persistence fails.
        for number in previous:
            signal.signal(number, signal.SIG_IGN)
        try:
            if process is not None:
                worker_cleanup = cleanup_worker(
                    process, authority_lost=isinstance(failure, ChildProcessError)
                )
                if (
                    worker_cleanup["group_empty"] is not True
                    or worker_cleanup["signals"]
                    or not worker_cleanup["reaped"]
                ) and termination_cause == "none":
                    termination_cause = "worker_failure"
            provider_cleanup = cleanup_provider(output, identity, witness)
            contract.write_json_once(
                directory / "provider-cleanup.json",
                {
                    **identity,
                    **provider_cleanup,
                    "worker_pid": process.pid if process else None,
                    "worker_process_start_identity": started,
                },
            )
            quiescent = worker_cleanup["group_empty"] if worker_cleanup else None
            contract.write_json_once(
                directory / "worker-exit.json",
                {
                    **identity,
                    "worker_pid": process.pid if process else None,
                    "worker_pgid": process.pid if process else None,
                    "process_start_identity": started,
                    "exit_code": worker_cleanup["exit_code"] if worker_cleanup else None,
                    "reaped": worker_cleanup["reaped"] if worker_cleanup else False,
                    "worker_group_empty": quiescent,
                    "interrupted": interrupted,
                    "cleanup": worker_cleanup,
                    "termination_cause": termination_cause,
                    "failure": type(failure).__name__ if failure else None,
                },
            )
        finally:
            signal.signal(signal.SIGCHLD, previous_sigchld)
            for number, handler in previous.items():
                signal.signal(number, handler)
    if failure is not None:
        raise failure
    return {
        "exit_code": worker_cleanup["exit_code"] if worker_cleanup else None,
        "worker_group_empty": quiescent,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "inspect",
            "claim",
            "journal",
            "creation",
            "machine-status",
            "pin-config",
            "verify-spawn",
            "bind",
            "authorize",
            "check",
            "finish",
            "launch",
        ),
    )
    parser.add_argument("manifest")
    parser.add_argument("sha256")
    parser.add_argument("directory")
    parser.add_argument("extra", nargs="*")
    args = parser.parse_args()
    if args.command == "finish":
        return terminal_finish(args.manifest, args.sha256, Path(args.directory), args.extra)
    if args.command in {"creation", "machine-status"}:
        manifest, claim, record = cleanup_context(
            args.manifest, args.sha256, args.directory, args.extra[0]
        )
        directory = Path(args.directory)
        if args.command == "creation":
            log_path, started = args.extra[1:]
            text = contract.snapshot_file(log_path)
            expected = "Creating session '" + record["session"] + "'"
            if (
                not any(
                    expected in line and "[OK]" in line
                    for line in text["data"].decode().splitlines()
                )
                or not started.isdigit()
            ):
                raise contract.ContractError("NTM creation receipt missing for this attempt")
            contract.write_json_once(
                directory / "creation.json",
                {
                    "run_id": record["run_id"],
                    "session": record["session"],
                    "spawn_started": int(started),
                    "spawn_receipt_sha256": text["sha256"],
                },
            )
            return {"creation_verified": True}
        data = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise contract.ContractError("NTM status exceeds byte limit")
        return machine_status(
            manifest, record, directory, args.extra[1:], contract.parse_json(data)
        )
    # Reconciliation can inspect an existing dispatch after expiry, but cannot
    # create one, rebind a worker, authorize a start, or certify protocol-ready.
    if args.command in {"inspect", "claim"}:
        with startup_operation(args.command, "manifest_runtime_validation"):
            manifest, output, directory = paths(args.manifest, args.sha256, args.directory)
    else:
        manifest, output, directory = paths(args.manifest, args.sha256, args.directory)
    if args.command == "inspect":
        with startup_operation("inspect", "runtime_snapshot"):
            runtime = os.path.realpath(sys.executable)
            runtime_hash = contract.snapshot_file(runtime, max_bytes=contract.MAX_BUNDLE_BYTES)[
                "sha256"
            ]
        return {
            "client": manifest["client"],
            "requested_model": manifest["requested_model"],
            "nonce": manifest["nonce"],
            "wall_seconds": manifest["limits"]["wall_seconds"],
            "python_executable": runtime,
            "python_sha256": runtime_hash,
        }
    if args.command == "claim":
        config, session, bash, scratch = args.extra
        with startup_operation("claim", "cleanup_context"):
            if not Path(bash).is_absolute() or not Path(scratch).is_absolute():
                raise contract.ContractError("cleanup runtime and scratch paths must be absolute")
            cleanup_pin = {
                "root": str(ROOT),
                "scratch": scratch,
                "frontdoor": public_snapshot(
                    contract.snapshot_file(Path(__file__).parent.parent / "ntm-swarm.sh")
                ),
                "bash": public_snapshot(
                    contract.snapshot_file(
                        os.path.realpath(bash), max_bytes=contract.MAX_BUNDLE_BYTES
                    )
                ),
            }
        with startup_operation("claim", "route_config"):
            route_pin, _ = route_config(config, manifest["client"])
        with startup_operation("claim", "spawn_tools"):
            tools = spawn_tools(cleanup_pin["bash"])
        with startup_operation("claim", "native_admission"):
            admission = contract.consume_native_admission(manifest, args.sha256, ROOT, consume=True)
        with startup_operation("claim", "spawn_adapter"):
            spawn_context = write_spawn_adapter(directory, session, tools)
        with startup_operation("claim", "claim_record"):
            contract.write_json_once(
                directory / "claim.json",
                {
                    "schema_version": 1,
                    "original_manifest_sha256": args.sha256,
                    "session": session,
                    "attempt_id": manifest["attempt_id"],
                    "trial_id": manifest["trial_id"],
                    "nonce": manifest["nonce"],
                    "launch_template_sha256": route_pin["template_sha256"],
                    "base_route": route_pin,
                    "admission": admission,
                    "harness": harness(),
                    "cleanup_context": cleanup_pin,
                    "spawn_context": spawn_context,
                    "terminal": {
                        "identity": _identity(manifest, args.sha256),
                        "protocol_hash": manifest["protocol_hash"],
                        "schedule_hash": manifest["schedule_hash"],
                        "manifest_path": args.manifest,
                        "owner_directory": str(directory),
                    },
                    "runtime": {
                        "python_executable": os.path.realpath(sys.executable),
                        "python_sha256": contract.snapshot_file(
                            os.path.realpath(sys.executable), max_bytes=contract.MAX_BUNDLE_BYTES
                        )["sha256"],
                        "mcp_tool_timeout": os.environ.get("MCP_TOOL_TIMEOUT"),
                    },
                },
            )
        return {
            "claimed": True,
            "expires_at": admission["expires_at"],
            "tmux_adapter_path": spawn_context["adapter"]["path"],
        }
    if args.command == "pin-config":
        return pin_spawn_config(manifest, directory, args.extra[0])
    if args.command == "verify-spawn":
        claim = contract.load_json_snapshot(directory / "claim.json")
        verify_spawn_config(claim, manifest["client"], directory, args.extra[0])
        verify_spawn_adapter(claim, actual=True)
        return {"spawn_config_valid": True}
    if args.command == "journal":
        record = contract.load_json_snapshot(args.extra[0])
        claim = contract.load_json_snapshot(directory / "claim.json")
        if (
            record.get("session") != claim["session"]
            or record.get("lifecycle_owner") != "ntm-swarm"
        ):
            raise contract.ContractError("eval journal ownership mismatch")
        contract.write_json_once(
            Path(args.extra[0]).parent / "eval.json",
            {
                **claim,
                "run_id": record["run_id"],
                "manifest": args.manifest,
                "manifest_sha256": args.sha256,
                "owner_directory": str(directory),
                "replay_policy": "never",
            },
        )
        return {"journaled": True}
    if args.command == "bind":
        ownership = contract.load_json_snapshot(args.extra[0])
        claim = contract.load_json_snapshot(directory / "claim.json")
        agents = [
            agent for agent in ownership.get("agents", {}).values() if agent.get("present") is True
        ]
        if (
            ownership.get("lifecycle_owner") != "ntm-swarm"
            or ownership.get("session") != claim["session"]
            or ownership.get("expected_panes") != 1
            or len(agents) != 1
            or ownership.get("status") != "running"
        ):
            raise contract.ContractError("one fresh owned pane is required")
        manifest["ntm"] = {
            "run_id": ownership["run_id"],
            "session": ownership["session"],
            "pane": agents[0]["pane_id"],
            "generation": 1,
        }
        _manifest(manifest)
        written = contract.write_json_once(directory / "bound-manifest.json", manifest)
        identity = _identity(manifest, written["sha256"])
        dispatch = {
            "identity": identity,
            "manifest_sha256": written["sha256"],
            "original_manifest_sha256": args.sha256,
            "pane_started_at": agents[0].get("pane_started_at"),
        }
        contract.write_json_once(directory / "dispatch.json", dispatch)
        return dispatch
    if args.command == "launch":
        return launch(manifest, args.sha256, output, directory, args.extra)
    _pinned, dispatch = bound(directory, manifest, args.sha256)
    identity = dispatch["identity"]
    if args.command == "authorize":
        if contract.load_json_snapshot(output / "ready.json") != identity:
            raise contract.ContractError("worker-prepared identity mismatch")
        worker_start = contract.load_json_snapshot(directory / "worker-start.json")
        if (
            any(worker_start.get(key) != value for key, value in identity.items())
            or not worker_start.get("process_start_identity")
            or type(worker_start.get("worker_pid")) is not int
            or worker_start["worker_pid"] <= 0
        ):
            raise contract.ContractError("worker process identity missing before start gate")
        contract.write_json_once(output / "start.json", identity)
        return {"authorized": True}
    if args.command == "check":
        ready = contract.load_json_snapshot(output / "protocol-ready.json")
        if any(ready.get(key) != value for key, value in identity.items()):
            raise contract.ContractError("protocol-ready identity mismatch")
        return {"protocol_ready": True}
    raise contract.ContractError("unsupported owner command")


def cleanup_group_observation(pid, timeout):
    """Observe the direct child and its group without releasing its PID."""
    observed = subprocess.run(
        ["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "stat="],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    live, leaders = [], []
    for line in observed.stdout.splitlines():
        fields = line.split()
        if len(fields) != 4 or not all(field.isdigit() for field in fields[:3]):
            raise ValueError("invalid process group observation")
        if int(fields[0]) == pid:
            leaders.append(fields)
        elif int(fields[2]) == pid and not fields[3].startswith("Z"):
            live.append(int(fields[0]))
    if (
        len(leaders) != 1
        or int(leaders[0][1]) != os.getpid()
        or int(leaders[0][2]) != pid
        or leaders[0][3][0] not in "DRSITtUWZX"
    ):
        raise ChildProcessError("direct-child ownership observation unavailable")
    return {"leader_exited": leaders[0][3].startswith("Z"), "members": live}


def monitored_cleanup(directory, identity, digest, claim, extra, *, persist=True):
    """Bound the canonical front door, including its locks and EXIT handlers.

    Only the newly spawned, unreaped child's process group can be signaled.
    No lock is removed here and no persisted PID authorizes a signal.
    """
    started, session, bash, root, scratch, config = extra
    began = time.monotonic()
    deadline = began + CLEANUP_OPERATION_BUDGET_SECONDS
    result = {
        **identity,
        "original_manifest_sha256": digest,
        "scope": "owned-cleanup-command-process-group",
        "budget_seconds": CLEANUP_OPERATION_BUDGET_SECONDS,
        "attempted": started == "1",
        "timed_out": False,
        "complete": False,
        "child_pid": None,
        "child_pgid": None,
        "child_reaped": None,
        "child_group_empty": None,
        "exit_code": None,
        "signals": [],
        "ownership_basis": "unreaped-direct-child-pid",
        "group_observation": "unknown",
    }
    process = None
    previous_sigchld = None
    sigchld_changed = False

    def child_signals():
        # The shell finalizer ignores repeated signals; the cleanup child must
        # still be able to handle TERM normally before the monitor uses KILL.
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, signal.SIG_DFL)

    try:
        context = claim.get("cleanup_context", {})
        runtime = context.get("bash", {})
        if (
            started not in {"0", "1"}
            or session != claim["session"]
            or root != str(ROOT)
            or root != context.get("root")
            or scratch != context.get("scratch")
            or config != claim["base_route"]["config"]["path"]
            or not Path(bash).is_absolute()
            or os.path.realpath(bash) != runtime.get("path")
        ):
            raise contract.ContractError("cleanup context differs from the claimed owner")
        contract.snapshot_file(
            runtime["path"], runtime["sha256"], max_bytes=contract.MAX_BUNDLE_BYTES
        )
        frontdoor = str(Path(__file__).parent.parent / "ntm-swarm.sh")
        if context.get("frontdoor", {}).get("path") != frontdoor:
            raise contract.ContractError("cleanup front door differs from claimed owner")
        contract.snapshot_file(frontdoor, context["frontdoor"]["sha256"])
        if started == "1":
            environment = dict(
                os.environ, NTM_SWARM_SCRATCH_DIR=scratch, NTM_SWARM_BASE_CONFIG=config
            )
            # An inherited ignored SIGCHLD could auto-reap the leader and
            # release its PID before observation. This single-threaded monitor
            # owns child reaping until all possible group signals are finished.
            previous_sigchld = signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            sigchld_changed = True
            process = subprocess.Popen(
                [runtime["path"], frontdoor, "cleanup", session],
                cwd=root,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                preexec_fn=child_signals,
            )
            result.update(child_pid=process.pid, child_pgid=process.pid)
            resolved = False
            ownership_verified = False
            try:
                waitid_available = hasattr(os, "waitid") and hasattr(os, "WNOWAIT")
                if not waitid_available:
                    result["ownership_basis"] = "unreaped-direct-child-pid-ppid-pgid-state"
                # Never poll/wait here: WNOWAIT reserves the direct child's
                # PID even after its exit. On runtimes without waitid, default
                # SIGCHLD plus no reap preserves the same child, while one ps
                # snapshot verifies parent/group/state without releasing it.
                while time.monotonic() < deadline - 2:
                    if waitid_available:
                        try:
                            exited = os.waitid(
                                os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT
                            )
                        except OSError:
                            ownership_verified = False
                            raise
                        ownership_verified = True
                        if exited is None:
                            time.sleep(0.05)
                            continue
                    try:
                        observed = cleanup_group_observation(
                            process.pid, min(2, max(0.01, deadline - time.monotonic() - 2))
                        )
                    except subprocess.TimeoutExpired:
                        # Retry a transient slow process listing only within
                        # the same operation deadline; no success is inferred.
                        # A previously verified direct child stays reserved:
                        # SIGCHLD remains default, this Popen stays referenced,
                        # and no poll/wait/reap occurs before the signal phase.
                        # Each signal still requires a fresh observation.
                        result["observation_timeouts"] = result.get("observation_timeouts", 0) + 1
                        continue
                    except (OSError, ValueError, subprocess.SubprocessError):
                        ownership_verified = False
                        raise
                    ownership_verified = True
                    if observed["leader_exited"]:
                        members = observed["members"]
                        result["group_observation"] = (
                            "live_members" if members else "no_live_members"
                        )
                        if members:
                            result["descendants_after_leader_exit"] = True
                        else:
                            resolved = True
                        break
                    time.sleep(0.1)
                result["timed_out"] = not resolved and time.monotonic() >= deadline - 2
            except (OSError, ValueError, NotImplementedError, subprocess.SubprocessError) as error:
                result["group_observation_error"] = type(error).__name__
            if not resolved and ownership_verified:
                for number, label in ((signal.SIGTERM, "TERM"), (signal.SIGKILL, "KILL")):
                    try:
                        if waitid_available:
                            os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                        else:
                            remaining = deadline - time.monotonic() - 0.5
                            if remaining <= 0:
                                raise TimeoutError("child ownership observation budget exhausted")
                            cleanup_group_observation(process.pid, min(1, remaining))
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        result["ownership_basis"] = "unavailable"
                        result["termination_uncertainty"] = "nonreaping_child_ownership_unavailable"
                        result["group_observation"] = "unknown"
                        result["group_observation_error"] = type(error).__name__
                        break
                    try:
                        os.killpg(process.pid, number)
                        result["signals"].append(label)
                    except (ProcessLookupError, PermissionError) as error:
                        result["signal_error"] = type(error).__name__
                        break
                    if number == signal.SIGTERM:
                        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
                # Keep the ownership witness until live members are gone or
                # the bounded observation budget is exhausted. Zombies cannot
                # perform more work but remain conservative group evidence.
                while time.monotonic() < deadline - 0.5:
                    try:
                        members = cleanup_group_observation(
                            process.pid, min(2, max(0.01, deadline - time.monotonic() - 0.5))
                        )["members"]
                        result["group_observation"] = (
                            "live_members" if members else "no_live_members"
                        )
                        if not members:
                            break
                    except subprocess.TimeoutExpired:
                        result["observation_timeouts"] = result.get("observation_timeouts", 0) + 1
                        continue
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        result["group_observation_error"] = type(error).__name__
                        break
                    time.sleep(0.05)
            elif not resolved:
                result["ownership_basis"] = "unavailable"
                result["termination_uncertainty"] = "nonreaping_child_ownership_unavailable"
            # No signaling after this final reap, even if observation was
            # unavailable or an in-group member still could not be resolved.
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=max(0, deadline - time.monotonic() - 0.25))
            result.update(
                exit_code=process.returncode,
                child_reaped=process.returncode is not None,
                child_group_empty=empty_group(process.pid),
            )
            result["complete"] = (
                process.returncode == 0
                and not result["timed_out"]
                and not result["signals"]
                and result["child_group_empty"]
                and result["group_observation"] == "no_live_members"
            )
    except (
        contract.ContractError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        result["error"] = type(error).__name__
    finally:
        if sigchld_changed:
            signal.signal(signal.SIGCHLD, previous_sigchld)
    while (
        (directory / "launch-claim.json").exists()
        and not (
            (directory / "worker-exit.json").exists()
            or (directory / "worker-exit.json").is_symlink()
        )
        and time.monotonic() < deadline
    ):
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    result["elapsed_seconds"] = time.monotonic() - began
    if persist:
        contract.write_json_once(directory / "cleanup-operation.json", result)
    return result


def terminal_finish(path, digest, directory, extra):
    """Cleanup depends only on captured local ownership, never shared Git."""
    claim = contract.load_json_snapshot(directory / "claim.json")
    contract._sha(digest)
    if claim.get("original_manifest_sha256") != digest:
        raise contract.ContractError("captured cleanup identity differs from this owner")
    # Older claims already captured cleanup authority without the optional
    # terminal summary. It must not become a new precondition for cleanup.
    terminal = claim.get("terminal")
    terminal = terminal if isinstance(terminal, dict) else {}
    identity = terminal.get("identity")
    if (
        not isinstance(identity, dict)
        or identity.get("manifest_sha256") != digest
        or any(identity.get(key) != claim.get(key) for key in ("trial_id", "attempt_id", "nonce"))
        or terminal.get("manifest_path") != path
        or terminal.get("owner_directory") != str(directory)
    ):
        terminal = {}
        identity = {key: claim.get(key) for key in ("trial_id", "attempt_id", "nonce")}
        identity.update(manifest_sha256=digest, ntm=None)
    operation = None
    if extra and extra[0] == "monitored":
        operation = monitored_cleanup(directory, identity, digest, claim, extra[3:], persist=False)
    try:
        manifest, output, _ = paths(path, digest, str(directory), reconcile=True)
        return finish(
            manifest, digest, output, directory, extra, claim=claim, cleanup_operation=operation
        )
    except (
        contract.ContractError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ) as error:
        # Missing/changed original files or an unexpected reconciliation error
        # cannot erase a cleanup operation that already ran. This locally
        # correlated fallback is explicitly unverified and cannot authorize.
        if operation is not None and not (directory / "cleanup-operation.json").exists():
            contract.write_json_once(directory / "cleanup-operation.json", operation)
        cleanup = operation["complete"] if operation else bool(extra) and extra[0] == "true"
        result = {
            "schema_version": 1,
            "identity": identity,
            "trial_id": identity["trial_id"],
            "attempt_id": identity["attempt_id"],
            "original_manifest_sha256": digest,
            "manifest_sha256": digest,
            "protocol_hash": terminal.get("protocol_hash"),
            "schedule_hash": terminal.get("schedule_hash"),
            "ntm": identity["ntm"],
            "binding_status": "invalid",
            "authority_valid": False,
            "authority_error": type(error).__name__,
            "evidence_errors": ["terminal_reconciliation"],
            "lifecycle_valid": False,
            "terminal_valid": False,
            "protocol_ready": False,
            "start_authorized": False,
            "deadline_expired": time.time() >= claim["admission"]["expires_at"],
            "termination_cause": "owner_failure",
            "cleanup_complete": cleanup,
            "outcome": "incomplete_evidence" if cleanup else "incomplete_cleanup",
            "cleanup_operation": operation,
            "cleanup_evidence": {
                "owner_cleanup_complete": cleanup,
                "worker_reaped": None,
                "worker_group_empty": None,
                "provider_group_quiescent": None,
                "fallback_signals_sent": None,
            },
            "admission": claim["admission"],
            "runtime": claim["runtime"],
            "reason": "cleanup retained; terminal authority or evidence unavailable",
        }
        contract.write_json_once(directory / "owner-receipt.json", result)
        return result


def finish(manifest, digest, output, directory, extra, *, claim=None, cleanup_operation=None):
    """Retain terminal evidence; this function cannot bind or authorize work."""
    cleanup = bool(extra) and extra[0] == "true"
    evidence_errors = []
    evidence_mismatches = {}

    def read_evidence(path, role):
        try:
            snapshot = contract.snapshot_file(path)
            value = contract.parse_json(snapshot["data"])
            if not isinstance(value, dict):
                raise contract.ContractError("evidence must be an object")
            return value, snapshot["sha256"]
        except (contract.ContractError, OSError, ValueError):
            evidence_errors.append(role)
            return {}, None

    binding_status = "unbound"
    pinned = manifest
    dispatch = {"manifest_sha256": digest, "identity": _identity(manifest, digest)}
    if any(
        (directory / name).exists() or (directory / name).is_symlink()
        for name in ("dispatch.json", "bound-manifest.json")
    ):
        try:
            pinned, dispatch = bound(directory, manifest, digest, reconcile=True)
            binding_status = "bound"
        except (contract.ContractError, OSError, ValueError, KeyError, TypeError, AttributeError):
            evidence_errors.append("binding")
            binding_status = "invalid"
    identity = dispatch["identity"]

    claim = claim if claim is not None else contract.load_json_snapshot(directory / "claim.json")
    if cleanup_operation is not None:
        cleanup_operation.update(identity)
        contract.write_json_once(directory / "cleanup-operation.json", cleanup_operation)
        cleanup = cleanup_operation["complete"]
    # Shared authority is evidence to reconcile after cleanup, never a cleanup
    # precondition. Its loss cannot convert a captured claim into new authority.
    authority_valid = False
    authority_error = None
    try:
        admission = contract.reconcile_native_admission(manifest, digest, ROOT)
        if (
            claim.get("admission") != admission
            or claim.get("original_manifest_sha256") != digest
            or any(claim.get(key) != manifest[key] for key in ("trial_id", "attempt_id", "nonce"))
        ):
            raise contract.ContractError("original consumed admission differs from owner claim")
        authority_valid = True
    except (
        contract.ContractError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        authority_error = type(error).__name__
        evidence_errors.append("authority_unavailable")

    def correlate(value, role, *, nested=False):
        candidate = value.get("identity") if nested else {key: value.get(key) for key in identity}
        if (
            candidate != identity
            or contract.canonical_bytes(candidate) != contract.canonical_bytes(identity)
            or binding_status != "bound"
        ):
            if value:
                evidence_mismatches[role] = "attempt_identity"
                evidence_errors.append(role + "_identity")
            return {}
        return value

    def mismatch(role):
        evidence_mismatches[role] = "process_identity"
        evidence_errors.append(role + "_process_identity")

    def process_fields(
        value, pid="provider_pid", pgid="provider_pgid", stamp="process_start_identity"
    ):
        return (
            type(value.get(pid)) is int
            and value[pid] > 0
            and type(value.get(pgid)) is int
            and value[pgid] == value[pid]
            and isinstance(value.get(stamp), str)
            and bool(value[stamp])
        )

    ready, _ = read_evidence(output / "protocol-ready.json", "protocol_ready")
    receipt, receipt_sha256 = read_evidence(output / "receipt.json", "worker_receipt")
    exited, _ = read_evidence(directory / "worker-exit.json", "worker_exit")
    worker_start, _ = read_evidence(directory / "worker-start.json", "worker_start")
    provider_cleanup, _ = read_evidence(directory / "provider-cleanup.json", "provider_cleanup")
    provider_start, _ = read_evidence(output / "provider-start.json", "provider_start")
    provider_identity, _ = read_evidence(output / "provider-identity.json", "provider_identity")
    ready = correlate(ready, "protocol_ready")
    receipt = correlate(receipt, "worker_receipt", nested=True)
    exited = correlate(exited, "worker_exit")
    worker_start = correlate(worker_start, "worker_start")
    provider_start = correlate(provider_start, "provider_start")
    provider_identity = correlate(provider_identity, "provider_identity")
    provider_cleanup = correlate(provider_cleanup, "provider_cleanup")
    if worker_start and not process_fields(worker_start, "worker_pid", "worker_pgid"):
        mismatch("worker_start")
        worker_start = {}
    if exited and (
        not process_fields(exited, "worker_pid", "worker_pgid")
        or not worker_start
        or any(
            exited.get(key) != worker_start.get(key)
            for key in ("worker_pid", "worker_pgid", "process_start_identity")
        )
    ):
        mismatch("worker_exit")
        exited = {}
    if provider_identity and (
        not process_fields(provider_identity)
        or not provider_start
        or type(provider_start.get("provider_pid")) is not int
        or type(provider_start.get("provider_pgid")) is not int
        or any(
            provider_identity.get(key) != provider_start.get(key)
            for key in ("provider_pid", "provider_pgid")
        )
    ):
        mismatch("provider_identity")
        provider_identity = {}
    if ready and (
        not provider_identity
        or any(
            ready.get(key) != provider_identity.get(key)
            for key in ("provider_pid", "provider_pgid", "process_start_identity")
        )
    ):
        mismatch("protocol_ready")
        ready = {}
    if provider_cleanup and (
        not process_fields(provider_cleanup)
        or not provider_identity
        or not worker_start
        or any(
            provider_cleanup.get(key) != provider_identity.get(key)
            for key in ("provider_pid", "provider_pgid", "process_start_identity")
        )
        or provider_cleanup.get("worker_pid") != worker_start.get("worker_pid")
        or provider_cleanup.get("worker_process_start_identity")
        != worker_start.get("process_start_identity")
    ):
        mismatch("provider_cleanup")
        provider_cleanup = {}
    provider = receipt.get("provider", {})
    terminal = receipt.get("terminal", {})
    if not isinstance(provider, dict) or not isinstance(terminal, dict):
        evidence_errors.append("worker_receipt_shape")
        provider, terminal = {}, {}
    if provider and (
        not process_fields(provider, "pid", "pgid")
        or not provider_identity
        or provider.get("pid") != provider_identity.get("provider_pid")
        or provider.get("pgid") != provider_identity.get("provider_pgid")
        or provider.get("process_start_identity") != provider_identity.get("process_start_identity")
    ):
        mismatch("worker_receipt")
        provider, terminal = {}, {}
    recorded_config, _ = read_evidence(directory / "spawn-config.json", "spawn_config")
    pane_proof, _ = read_evidence(directory / "pane-proof.json", "pane_proof")
    runtime_drift = False
    try:
        runtime = claim["runtime"]
        if (
            os.path.realpath(sys.executable) != runtime["python_executable"]
            or os.environ.get("MCP_TOOL_TIMEOUT") != runtime["mcp_tool_timeout"]
        ):
            raise contract.ContractError("terminal runtime differs from claimed runtime")
        contract.snapshot_file(
            runtime["python_executable"],
            runtime["python_sha256"],
            max_bytes=contract.MAX_BUNDLE_BYTES,
        )
    except (contract.ContractError, OSError, ValueError, KeyError, TypeError):
        runtime_drift = True
        evidence_errors.append("runtime_drift")
    input_drift = False
    try:
        _manifest(manifest)
        if authority_valid:
            contract._native_admission_context(manifest, ROOT, verify_payload=True)
    except (contract.ContractError, OSError, ValueError, KeyError, TypeError):
        input_drift = True
        evidence_errors.append("input_drift")
    config_drift = False
    try:
        verify_spawn_config(claim, manifest["client"], directory)
    except (contract.ContractError, OSError, ValueError, KeyError, TypeError):
        config_drift = True
        evidence_errors.append("config_drift")
    try:
        observed_harness = harness()
    except (contract.ContractError, OSError, ValueError):
        observed_harness = None
    if observed_harness != claim.get("harness"):
        evidence_errors.append("harness_drift")
    start_authorized = False
    if (output / "start.json").exists() or (output / "start.json").is_symlink():
        start, _ = read_evidence(output / "start.json", "start_gate")
        start_authorized = binding_status == "bound" and start == identity
        if not start_authorized:
            evidence_errors.append("start_gate_identity")
    deadline_expired = time.time() >= claim["admission"]["expires_at"]
    termination_cause = exited.get("termination_cause", "none")
    if termination_cause not in {"none", "deadline_expired", "owner_interrupted", "worker_failure"}:
        termination_cause = "worker_failure"
    requested_cause = extra[1] if len(extra) > 1 else "none"
    failure_stage = extra[2] if len(extra) > 2 else "none"
    if failure_stage not in {"none", "claim", "spawn", "bind", "authorize", "check", "deadline"}:
        failure_stage = "none"
    if deadline_expired or requested_cause == "deadline_expired":
        termination_cause = "deadline_expired"
    elif requested_cause != "none":
        termination_cause = "owner_failure"
    identities_match = receipt.get("identity") == identity and all(
        ready.get(key) == value
        and exited.get(key) == value
        and worker_start.get(key) == value
        and provider_cleanup.get(key) == value
        for key, value in identity.items()
    )
    terminal_valid = binding_status == "bound" and bool(receipt) and terminal.get("valid") is True
    lifecycle = (
        authority_valid
        and binding_status == "bound"
        and identities_match
        and start_authorized
        and terminal_valid
        and cleanup
        and not evidence_errors
        and not config_drift
        and not deadline_expired
        and termination_cause == "none"
        and provider_cleanup.get("quiescent") is True
        and not provider_cleanup.get("signals")
        and exited.get("reaped") is True
        and exited.get("worker_group_empty") is True
        and exited.get("interrupted") is False
        and exited.get("exit_code") == 0
        and exited.get("worker_pid") == worker_start.get("worker_pid")
        and bool(worker_start.get("process_start_identity"))
        and exited.get("process_start_identity") == worker_start.get("process_start_identity")
        and provider.get("reaped") is True
        and provider.get("group_quiescent") is True
        and bool(provider.get("process_start_identity"))
        and provider.get("pid") == ready.get("provider_pid")
        and provider.get("pgid") == ready.get("provider_pgid")
        and provider.get("process_start_identity") == ready.get("process_start_identity")
    )
    cleanup_evidence = {
        "owner_cleanup_complete": cleanup,
        "worker_reaped": exited.get("reaped") if type(exited.get("reaped")) is bool else None,
        "worker_group_empty": exited.get("worker_group_empty")
        if type(exited.get("worker_group_empty")) is bool
        else None,
        "provider_group_quiescent": provider_cleanup.get("quiescent")
        if type(provider_cleanup.get("quiescent")) is bool
        else None,
        "fallback_signals_sent": bool(provider_cleanup["signals"])
        if isinstance(provider_cleanup.get("signals"), list)
        else None,
    }
    if termination_cause == "deadline_expired":
        outcome = "timeout"
    elif provider.get("barrier") in {
        "authentication_required",
        "trust_required",
        "approval_required",
    }:
        outcome = "blocked"
    elif lifecycle:
        outcome = "completed"
    elif not cleanup or any(
        cleanup_evidence[key] is False
        for key in ("worker_reaped", "worker_group_empty", "provider_group_quiescent")
    ):
        outcome = "incomplete_cleanup"
    else:
        outcome = "incomplete_evidence"
    result = {
        "schema_version": 1,
        "trial_id": pinned["trial_id"],
        "attempt_id": pinned["attempt_id"],
        "original_manifest_sha256": digest,
        "manifest_sha256": dispatch["manifest_sha256"],
        "protocol_hash": pinned["protocol_hash"],
        "schedule_hash": pinned["schedule_hash"],
        "identity": identity,
        "outcome": outcome,
        "deadline_expired": deadline_expired,
        "termination_cause": termination_cause,
        "evidence_errors": evidence_errors,
        "evidence_mismatches": evidence_mismatches,
        "input_drift": input_drift,
        "runtime_drift": runtime_drift,
        "authority_valid": authority_valid,
        "authority_error": authority_error,
        "cleanup_operation": cleanup_operation,
        "binding_status": binding_status,
        "failure_stage": failure_stage,
        "start_authorized": start_authorized,
        "config_drift": config_drift,
        "cleanup_evidence": cleanup_evidence,
        "ntm": pinned["ntm"],
        "protocol_ready": identities_match,
        "terminal_valid": terminal_valid,
        "worker_exit": exited.get("reaped") is True,
        "cleanup_complete": cleanup,
        "lifecycle_valid": lifecycle,
        "worker_receipt_sha256": receipt_sha256,
        "worker_receipt_path": str(output / "receipt.json"),
        "client_route_sha256": worker_start.get("client_route_sha256"),
        "harness": observed_harness,
        "runtime": claim["runtime"],
        "admission": claim["admission"],
        "spawn_config": recorded_config,
        "pane_proof": pane_proof,
        "pane_type_basis": "requested-provider-slot; observed CLI requires provider receipts",
        "provider_cleanup": provider_cleanup,
        "reason": None if lifecycle else "incomplete or contradictory owned lifecycle evidence",
    }
    contract.write_json_once(directory / "owner-receipt.json", result)
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(main(), sort_keys=True))
    except (contract.ContractError, OSError, ValueError, KeyError, TypeError):
        stderr_best_effort("ntm-eval-owner:v1 code=guard_failure")
        raise SystemExit(3) from None
