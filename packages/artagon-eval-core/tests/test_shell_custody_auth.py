"""Property and example tests for shell custody, subscription auth, keyring, and materializer."""

from __future__ import annotations

import functools
import json
import os
import stat
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import assume, given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.domain.auth import SubscriptionAuth
from artagon_eval_core.domain.billing import METERED_BILLING_ENV_VARS
from artagon_eval_core.domain.errors import BillingGuardError, EvalError, EvalResult
from artagon_eval_core.domain.planner_models import PinnedBinaryIdentity, TrialPlan
from artagon_eval_core.domain.primitives import (
    CatalogHarnessName,
    parse_campaign_id,
    parse_task_id,
    parse_trial_id,
)
from artagon_eval_core.ports.effects import (
    HoldoutLedgerUpdate,
    KeyringProjectionSpec,
    SubprocessResult,
)
from artagon_eval_core.ports.fakes import FakeSubprocessPort
from artagon_eval_core.shell.catalog_loader import (
    KeychainServices,
    ProviderSeed,
    ProvidersSeed,
    load_all_capabilities,
    load_capability,
    load_keychain_services,
    load_providers_seed,
    load_schema,
)
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort, tamper
from artagon_eval_core.shell.custody_hmac import (
    HOLDOUT_LEDGER_NAME,
    PosixHmacCustodyPort,
    default_custody_dir,
)
from artagon_eval_core.shell.keyring import PosixKeyringPort, service_candidates_for_env
from artagon_eval_core.shell.keyring_dbus import (
    READONLY_SECRET_SERVICE_CALL_RULES,
    build_dbus_proxy_argv,
    dbus_proxy_lease,
)
from artagon_eval_core.shell.materializer import (
    ISOLATED_HOME_SUBDIRS,
    MaterializerDeps,
    billing_canary,
    home_isolation_canary,
    materialize_trial,
    operator_skill_canary,
    prepare_isolated_home,
)
from artagon_eval_core.shell.materializer_auth import AuthProbe, preflight_subscription_auth
from artagon_eval_core.shell.model_resolver import HostModelSources, resolve_model_effort
from artagon_eval_core.shell.workspace import (
    TrialLayout,
    create_trial_layout,
    resolve_eval_base_dir,
)

_DUMMY = "dummy-token-value-123456"
_SHA = "a" * 64
_HEX64 = st.from_regex(r"[0-9a-f]{64}", fullmatch=True)
_SKILL_ID = st.from_regex(r"[a-z][a-z0-9]{0,8}(-[a-z0-9]{1,8}){0,2}", fullmatch=True)
_CREDENTIAL_FREE_ENV = st.dictionaries(
    st.sampled_from(["PATH", "LANG", "TERM", "FOO", "BAR"]),
    st.text(alphabet="abc/", max_size=8),
)


def _value[T](result: EvalResult[T]) -> T:
    match result:
        case Ok(value):
            return value
        case Error(err):
            pytest.fail(f"unexpected Error: {err.reason_code}")


def _err[T](result: EvalResult[T]) -> EvalError:
    match result:
        case Error(err):
            return err
        case _:
            pytest.fail("expected Error result")


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def _real(path: Path) -> Path:
    """Resolve symlinks in a temp path; macOS `/var` is a symlink to `/private/var`."""
    return Path(os.path.realpath(path))


def _no_token(name: str) -> EvalResult[str]:
    del name
    return Error(tamper("no_token"))


def _no_api_key(name: str) -> EvalResult[str]:
    del name
    return Error(tamper("no_api_key"))


def _probe(
    env: Mapping[str, str],
    operator_home: Path,
    *,
    system: str = "Darwin",
    read_token: Callable[[str], EvalResult[str]] = _no_token,
) -> AuthProbe:
    return AuthProbe(
        env=env,
        system_name=system,
        operator_home=operator_home,
        read_eval_token=read_token,
    )


@functools.cache
def _services() -> KeychainServices:
    return _value(load_keychain_services())


@functools.cache
def _seed() -> ProvidersSeed:
    return _value(load_providers_seed())


def _ledger_port(root: Path) -> PosixHmacCustodyPort:
    return PosixHmacCustodyPort(PosixFilesystemPort(), state_dir=root / "state")


def _increment(
    port: PosixHmacCustodyPort, skill_id: str, digest: str, *, allow_reuse: bool = False
) -> EvalResult[HoldoutLedgerUpdate]:
    return port.increment_holdout_ledger(
        skill_id=skill_id, test_digest=digest, allow_holdout_reuse=allow_reuse
    )


# ------------------------------------------------------------ holdout ledger


@pytest.mark.property
@given(skill_id=_SKILL_ID, digest=_HEX64)
def test_holdout_ledger_caps_each_pair_at_three_evaluations(skill_id: str, digest: str) -> None:
    with tempfile.TemporaryDirectory() as raw:
        port = _ledger_port(_real(Path(raw)))
        for expected in (1, 2, 3):
            update = _value(_increment(port, skill_id, digest))
            assert update.new_eval_count == expected
        refused = _err(_increment(port, skill_id, digest))
    assert refused.reason_code == "holdout_limit"
    assert int(refused.exit_code) == 5


@pytest.mark.property
@given(a=_SKILL_ID, b=_SKILL_ID, digest_a=_HEX64, digest_b=_HEX64)
def test_distinct_skill_digest_pairs_count_independently(
    a: str, b: str, digest_a: str, digest_b: str
) -> None:
    assume((a, digest_a) != (b, digest_b))
    with tempfile.TemporaryDirectory() as raw:
        port = _ledger_port(_real(Path(raw)))
        first = _value(_increment(port, a, digest_a))
        other = _value(_increment(port, b, digest_b))
        again = _value(_increment(port, a, digest_a))
    assert first.new_eval_count == 1
    assert other.new_eval_count == 1
    assert again.new_eval_count == 2


def test_allow_reuse_resets_the_ledger_after_the_cap(tmp_path: Path) -> None:
    port = _ledger_port(_real(tmp_path))
    for _ in range(3):
        _ = _value(_increment(port, "skill-a", _SHA))
    reset = _value(_increment(port, "skill-a", _SHA, allow_reuse=True))
    assert reset.new_eval_count == 1
    assert reset.ledger_reset_by_operator is True


def test_deleted_ledger_file_fails_closed(tmp_path: Path) -> None:
    root = _real(tmp_path)
    port = _ledger_port(root)
    _ = _value(_increment(port, "skill-a", _SHA))
    (root / "state" / HOLDOUT_LEDGER_NAME).unlink()
    err = _err(_increment(port, "skill-a", _SHA))
    assert err.reason_code == "holdout_ledger_missing"
    assert int(err.exit_code) == 5


def test_rolled_back_ledger_count_fails_closed(tmp_path: Path) -> None:
    root = _real(tmp_path)
    port = _ledger_port(root)
    _ = _value(_increment(port, "skill-a", _SHA))
    _ = _value(_increment(port, "skill-a", _SHA))
    ledger = root / "state" / HOLDOUT_LEDGER_NAME
    doc = json.loads(ledger.read_text(encoding="utf-8"))
    key = next(iter(doc["entries"]))
    doc["entries"][key] = 1  # roll the count back; the HMAC tag no longer matches
    ledger.write_text(json.dumps(doc), encoding="utf-8")
    err = _err(_increment(port, "skill-a", _SHA))
    assert int(err.exit_code) == 5


def test_custody_state_and_ledger_are_owner_only(tmp_path: Path) -> None:
    root = _real(tmp_path)
    _ = _value(_increment(_ledger_port(root), "skill-a", _SHA))
    state = root / "state"
    keys = sorted((state / "hmac-keys").glob("*.key"))
    assert _mode(state) == 0o700
    assert _mode(state / HOLDOUT_LEDGER_NAME) == 0o600
    assert keys
    for key in keys:
        assert _mode(key) == 0o600


# ------------------------------------------------------- subscription auth


@pytest.mark.property
@given(
    harness=st.sampled_from(("claude", "codex", "agy", "copilot")),
    env=_CREDENTIAL_FREE_ENV,
)
def test_darwin_without_credentials_fails_closed_for_every_harness(
    harness: CatalogHarnessName, env: dict[str, str]
) -> None:
    with tempfile.TemporaryDirectory() as raw:
        probe = _probe(env, _real(Path(raw)))
        err = _err(preflight_subscription_auth(harness, probe))
    assert int(err.exit_code) == 3
    assert err.reason_code == f"{harness}_subscription_missing"


def test_agy_on_darwin_ignores_dbus_session(tmp_path: Path) -> None:
    probe = _probe({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/bus"}, _real(tmp_path))
    err = _err(preflight_subscription_auth("agy", probe))
    assert int(err.exit_code) == 3
    assert err.reason_code == "agy_subscription_missing"


def test_agy_on_linux_with_dbus_uses_keyring_session(tmp_path: Path) -> None:
    probe = _probe(
        {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/bus"},
        _real(tmp_path),
        system="Linux",
    )
    source = _value(preflight_subscription_auth("agy", probe))
    assert source.kind == "keyring_session"


def test_claude_regular_credential_file_is_accepted(tmp_path: Path) -> None:
    home = _real(tmp_path)
    (home / ".claude").mkdir()
    (home / ".claude" / ".credentials.json").write_text("{}", encoding="utf-8")
    source = _value(preflight_subscription_auth("claude", _probe({}, home)))
    assert source.kind == "credential_file"


def test_claude_symlinked_credential_file_fails_with_tamper(tmp_path: Path) -> None:
    home = _real(tmp_path)
    real = home / "real-credentials.json"
    real.write_text("{}", encoding="utf-8")
    (home / ".claude").mkdir()
    os.symlink(real, home / ".claude" / ".credentials.json")
    err = _err(preflight_subscription_auth("claude", _probe({}, home)))
    assert int(err.exit_code) == 5
    assert err.reason_code == "credential_symlink"


def test_copilot_on_darwin_ignores_config_json_and_accepts_hosts_json(tmp_path: Path) -> None:
    home = _real(tmp_path)
    (home / ".copilot").mkdir()
    (home / ".copilot" / "config.json").write_text("{}", encoding="utf-8")
    err = _err(preflight_subscription_auth("copilot", _probe({}, home)))
    assert int(err.exit_code) == 3
    (home / ".copilot" / "hosts.json").write_text("{}", encoding="utf-8")
    source = _value(preflight_subscription_auth("copilot", _probe({}, home)))
    assert source.kind == "credential_file"


def test_copilot_env_token_is_accepted(tmp_path: Path) -> None:
    probe = _probe({"COPILOT_GITHUB_TOKEN": _DUMMY}, _real(tmp_path))
    source = _value(preflight_subscription_auth("copilot", probe))
    assert source.kind == "env_token"


def test_copilot_eval_token_is_accepted(tmp_path: Path) -> None:
    probe = _probe({}, _real(tmp_path), read_token=lambda name: Ok(_DUMMY))
    source = _value(preflight_subscription_auth("copilot", probe))
    assert source.kind == "eval_token"


def test_claude_eval_token_is_accepted(tmp_path: Path) -> None:
    probe = _probe({}, _real(tmp_path), read_token=lambda name: Ok(_DUMMY))
    source = _value(preflight_subscription_auth("claude", probe))
    assert source.kind == "eval_token"


def test_unsupported_harness_fails_with_exit_3(tmp_path: Path) -> None:
    err = _err(preflight_subscription_auth("grok", _probe({}, _real(tmp_path))))
    assert int(err.exit_code) == 3
    assert err.reason_code == "subscription_auth_unsupported"


# ------------------------------------------------- O_NOFOLLOW symlink refusal


@pytest.mark.property
@given(name=st.from_regex(r"[a-z]{1,8}", fullmatch=True), payload=st.binary(max_size=64))
def test_symlinked_file_is_refused_by_every_nofollow_operation(name: str, payload: bytes) -> None:
    fs = PosixFilesystemPort()
    with tempfile.TemporaryDirectory() as raw:
        root = _real(Path(raw))
        target = root / "target.bin"
        target.write_bytes(payload)
        link = root / name
        os.symlink(target, link)
        reads = (fs.read_regular_bytes(link), fs.read_regular_utf8(link))
        hashed = fs.sha256_regular_file(link)
        written = fs.atomic_write_0600(link, b"replacement")
        errors = [_err(result) for result in (*reads, hashed, written)]
        unchanged = target.read_bytes() == payload
    assert all(int(err.exit_code) == 5 for err in errors)
    assert unchanged


def test_resolve_contained_refuses_symlinked_directory_component(tmp_path: Path) -> None:
    root = _real(tmp_path)
    (root / "real").mkdir()
    (root / "real" / "x").write_bytes(b"payload")
    os.symlink(root / "real", root / "link")
    fs = PosixFilesystemPort()
    err = _err(fs.resolve_contained(root, "link/x"))
    assert err.reason_code == "symlink_component"
    assert _value(fs.resolve_contained(root, "real/x")) == root / "real" / "x"
    assert _value(fs.read_regular_bytes(root / "real" / "x")) == b"payload"


# ------------------------------------------------------ filesystem port examples


def test_atomic_write_creates_0600_file_then_replaces_content(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    path = _real(tmp_path) / "secret.txt"
    _ = _value(fs.atomic_write_0600(path, b"first"))
    assert _mode(path) == 0o600
    _ = _value(fs.atomic_write_0600(path, b"second"))
    assert path.read_bytes() == b"second"
    assert _mode(path) == 0o600


def test_create_private_dir_is_owner_only(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    target = _real(tmp_path) / "private"
    _ = _value(fs.create_private_dir_0700(target))
    assert _mode(target) == 0o700


def test_remove_confined_tree_removes_child_and_rejects_boundary(tmp_path: Path) -> None:
    boundary = _real(tmp_path) / "base"
    child = boundary / "trial-1"
    (child / "ws").mkdir(parents=True)
    (child / "ws" / "file.txt").write_text("x", encoding="utf-8")
    fs = PosixFilesystemPort()
    _ = _value(fs.remove_confined_tree(child, boundary=boundary))
    assert not child.exists()
    err = _err(fs.remove_confined_tree(boundary, boundary=boundary))
    assert err.reason_code == "unsafe_remove"
    assert boundary.is_dir()


def test_confine_scratch_dir_accepts_only_run_under_scratch_skill_eval(tmp_path: Path) -> None:
    repo = _real(tmp_path) / "repo"
    (repo / "scratch" / "skill-eval").mkdir(parents=True)
    fs = PosixFilesystemPort()
    confined = _value(fs.confine_scratch_dir(repo, "scratch/skill-eval/run-1"))
    assert confined.path == repo / "scratch" / "skill-eval" / "run-1"
    assert (repo / "scratch" / "skill-eval" / "run-1").is_dir()
    err = _err(fs.confine_scratch_dir(repo, "scratch/other/run-1"))
    assert err.reason_code == "run_dir_outside_scratch"


def test_exclusive_lock_yields_ok_inside_the_context(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    with fs.exclusive_lock(_real(tmp_path) / "custody.lock") as locked:
        assert _value(locked) is None


def test_read_regular_bytes_rejects_file_over_limit(tmp_path: Path) -> None:
    path = _real(tmp_path) / "big.bin"
    path.write_bytes(b"ab")
    err = _err(PosixFilesystemPort().read_regular_bytes(path, max_bytes=1))
    assert err.reason_code == "file_too_large"
    assert int(err.exit_code) == 5


# ---------------------------------------------------------- HMAC custody


@pytest.mark.property
@given(digest=_HEX64)
def test_provenance_round_trip_accepts_the_signed_digest(digest: str) -> None:
    with tempfile.TemporaryDirectory() as raw:
        port = _ledger_port(_real(Path(raw)))
        key = _value(port.mint_campaign_key(parse_campaign_id("camp-1")))
        tag = _value(
            port.sign_provenance(
                key, task_id=parse_task_id("t1"), split="train", payload_sha256=digest
            )
        )
        verified = _value(
            port.verify_provenance(
                key,
                header_line=tag.header_line,
                task_id=parse_task_id("t1"),
                split="train",
                payload_sha256=digest,
            )
        )
    assert verified.hmac_tag == tag.hmac_tag


def test_provenance_rejects_changed_digest_header_and_test_split(tmp_path: Path) -> None:
    port = _ledger_port(_real(tmp_path))
    key = _value(port.mint_campaign_key(parse_campaign_id("camp-1")))
    tag = _value(
        port.sign_provenance(key, task_id=parse_task_id("t1"), split="train", payload_sha256=_SHA)
    )
    changed_digest = _err(
        port.verify_provenance(
            key,
            header_line=tag.header_line,
            task_id=parse_task_id("t1"),
            split="train",
            payload_sha256="b" * 64,
        )
    )
    assert int(changed_digest.exit_code) == 5
    changed_header = _err(
        port.verify_provenance(
            key,
            header_line=tag.header_line.replace("task_id=t1", "task_id=t2"),
            task_id=parse_task_id("t1"),
            split="train",
            payload_sha256=_SHA,
        )
    )
    assert int(changed_header.exit_code) == 5
    held_out = _err(
        port.verify_provenance(
            key,
            header_line=tag.header_line,
            task_id=parse_task_id("t1"),
            split="test",
            payload_sha256=_SHA,
        )
    )
    assert held_out.reason_code == "holdout_rejected"


@pytest.mark.property
@given(body=st.binary(max_size=128))
def test_canonical_signature_is_deterministic_and_rejects_other_tags(body: bytes) -> None:
    with tempfile.TemporaryDirectory() as raw:
        port = _ledger_port(_real(Path(raw)))
        key = _value(port.mint_campaign_key(parse_campaign_id("camp-1")))
        first = _value(port.sign_canonical_payload(key, body))
        second = _value(port.sign_canonical_payload(key, body))
        assert first == second
        _ = _value(port.verify_canonical_payload(key, body, first))
        wrong = ("1" if first[0] == "0" else "0") + first[1:]
        rejected = _err(port.verify_canonical_payload(key, body, wrong))
    assert int(rejected.exit_code) == 5


def test_default_custody_dir_prefers_xdg_state_home() -> None:
    assert _value(default_custody_dir({"XDG_STATE_HOME": "/x"})) == Path("/x/artagon/harness-eval")


def test_default_custody_dir_rejects_relative_or_empty_locations() -> None:
    for env in ({"XDG_STATE_HOME": "relative/state"}, {"HOME": "relative-home"}, {}):
        err = _err(default_custody_dir(env))
        assert err.reason_code == "custody_dir_unresolved"


# ---------------------------------------------------------------- keyring


def _fake_security() -> FakeSubprocessPort:
    runner = FakeSubprocessPort()
    runner.executables["security"] = Path("/usr/bin/security")
    return runner


def _darwin_keyring(
    runner: FakeSubprocessPort, env: Mapping[str, str] | None = None
) -> PosixKeyringPort:
    return PosixKeyringPort(
        runner,
        _services(),
        env=env if env is not None else {"PATH": "/usr/bin", "USER": "tester"},
        system_name="Darwin",
    )


def _scripted(stdout: str) -> SubprocessResult:
    return SubprocessResult(
        returncode=0, stdout=stdout, stderr="", timed_out=False, duration_ms=1.0
    )


@pytest.mark.property
@given(env_name=st.text(min_size=1, max_size=24))
def test_service_candidates_never_repeat_a_name(env_name: str) -> None:
    candidates = service_candidates_for_env(_services(), env_name)
    assert candidates
    assert len(set(candidates)) == len(candidates)


def test_service_candidates_include_unmapped_env_name() -> None:
    candidates = service_candidates_for_env(_services(), "SOME_UNKNOWN_ENV")
    assert "SOME_UNKNOWN_ENV" in candidates
    assert len(set(candidates)) == len(candidates)


def test_missing_api_key_fails_with_exit_3_and_read_only_verbs() -> None:
    runner = _fake_security()
    err = _err(_darwin_keyring(runner).resolve_api_key("OPENAI_API_KEY"))
    assert err.reason_code == "credential_missing"
    assert int(err.exit_code) == 3
    assert runner.requests
    for request in runner.requests:
        assert request.argv[0] == "/usr/bin/security"
        assert request.argv[1] == "find-generic-password"
        assert "add-generic-password" not in request.argv
        assert "delete-generic-password" not in request.argv


def test_ambient_env_value_wins_over_keyring() -> None:
    env = {"PATH": "/usr/bin", "USER": "tester", "OPENAI_API_KEY": _DUMMY}
    value = _value(_darwin_keyring(_fake_security(), env).resolve_api_key("OPENAI_API_KEY"))
    assert value == _DUMMY


def test_scripted_keychain_hit_returns_secret_without_newline() -> None:
    runner = _fake_security()
    service = service_candidates_for_env(_services(), "OPENAI_API_KEY")[0]
    argv = ("/usr/bin/security", "find-generic-password", "-a", "tester", "-s", service, "-w")
    runner.results[argv] = _scripted(f"{_DUMMY}\n")
    assert _value(_darwin_keyring(runner).resolve_api_key("OPENAI_API_KEY")) == _DUMMY


def test_keychain_disabled_reports_backend_unavailable() -> None:
    env = {"PATH": "/usr/bin", "USER": "tester", "KEYCHAIN_DISABLE": "1"}
    err = _err(_darwin_keyring(_fake_security(), env).resolve_api_key("OPENAI_API_KEY"))
    assert err.reason_code == "keyring_backend_unavailable"


def test_store_separation_is_separated_when_nothing_is_readable() -> None:
    state = _value(_darwin_keyring(_fake_security()).check_subscription_store_separation("claude"))
    assert state == "separated"


def test_store_separation_is_env_only_when_metered_lookup_succeeds() -> None:
    runner = _fake_security()
    service = _services().metered_harness_services[0]
    argv = ("/usr/bin/security", "find-generic-password", "-s", service, "-w")
    runner.results[argv] = _scripted(f"{_DUMMY}\n")
    state = _value(_darwin_keyring(runner).check_subscription_store_separation("claude"))
    assert state == "env_only"


def test_api_key_trial_projects_keychain_disabled_env() -> None:
    port = _darwin_keyring(_fake_security())
    spec = KeyringProjectionSpec(
        auth_mode="api_key",
        harness="claude",
        require_dbus_proxy=False,
        api_key_ref=Some("OPENAI_API_KEY"),
    )
    with port.project_trial_keyring(spec) as lease:
        projected = _value(lease).projected_env
    assert projected["KEYCHAIN_DISABLE"] == "1"


# ------------------------------------------------------- D-Bus proxy argv


def test_dbus_proxy_argv_grants_only_read_rules() -> None:
    argv = build_dbus_proxy_argv("xdg-dbus-proxy", "unix:path=/run/bus", Path("/tmp/x/bus"))  # noqa: S108
    assert argv[:3] == ("xdg-dbus-proxy", "unix:path=/run/bus", "/tmp/x/bus")  # noqa: S108
    filter_at = argv.index("--filter")
    rules = argv[filter_at + 1 :]
    assert rules == READONLY_SECRET_SERVICE_CALL_RULES
    assert all(rule.startswith("--call=org.freedesktop.secrets=") for rule in rules)
    for arg in argv:
        for banned in ("--talk", "Unlock", "CreateItem", "Delete", "SetSecret", "Lock"):
            assert banned not in arg


def test_dbus_lease_without_session_bus_fails_with_exit_3(tmp_path: Path) -> None:
    with dbus_proxy_lease(
        env={}, which=FakeSubprocessPort().which, tmp_root=_real(tmp_path)
    ) as lease:
        err = _err(lease)
    assert err.reason_code == "missing_dbus_session_address"
    assert int(err.exit_code) == 3


def test_dbus_lease_without_proxy_binary_fails_with_exit_5(tmp_path: Path) -> None:
    env = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1/bus"}
    with dbus_proxy_lease(
        env=env, which=FakeSubprocessPort().which, tmp_root=_real(tmp_path)
    ) as lease:
        err = _err(lease)
    assert int(err.exit_code) == 5


# ------------------------------------------------------------ materializer


def _layout(tmp_path: Path) -> TrialLayout:
    fs = PosixFilesystemPort()
    base = _value(
        resolve_eval_base_dir(fs, preferred=_real(tmp_path) / "base", verify_ancestors=False)
    )
    return _value(create_trial_layout(fs, base, "trial-1"))


def _plan(env: Mapping[str, str], *, harness: CatalogHarnessName = "claude") -> TrialPlan:
    return TrialPlan(
        trial_id=parse_trial_id("trial-1"),
        harness=harness,
        binary=PinnedBinaryIdentity(
            real_binary="/bin/echo",
            sha256=_SHA,
            size=1,
            mtime_ns=1,
            effective_pin_mode="none",
        ),
        argv=("/bin/echo",),
        cwd="/unused-cwd",
        env=HashTrieMap(env),
        secret_env_keys=(),
        scrubbed_env_keys=(),
    )


def _home_env(layout: TrialLayout) -> dict[str, str]:
    return {"HOME": str(layout.home), "PATH": "/usr/bin:/bin"}


@pytest.mark.property
@given(
    name=st.sampled_from(METERED_BILLING_ENV_VARS),
    value=st.text(min_size=1, max_size=8),
)
def test_billing_canary_rejects_any_metered_variable(name: str, value: str) -> None:
    plan = _plan({"HOME": "/unused-home", "PATH": "/usr/bin:/bin", name: value})
    err = _err(billing_canary(plan, SubscriptionAuth()))
    assert isinstance(err, BillingGuardError)
    assert int(err.exit_code) == 4
    assert err.reason_code == "canary_subscription_metered_env"
    assert name in err.offending_vars


def test_billing_canary_accepts_clean_subscription_env() -> None:
    _value(billing_canary(_plan({"HOME": "/unused-home", "PATH": "/usr/bin"}), SubscriptionAuth()))


def test_home_isolation_rejects_missing_home(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    err = _err(home_isolation_canary(_plan({"PATH": "/usr/bin"}), layout))
    assert int(err.exit_code) == 5


def test_home_isolation_rejects_home_outside_trial_root(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    operator_home = _real(tmp_path) / "operator-home"
    operator_home.mkdir()
    err = _err(home_isolation_canary(_plan({"HOME": str(operator_home)}), layout))
    assert int(err.exit_code) == 5
    _value(home_isolation_canary(_plan(_home_env(layout)), layout))


def test_prepare_isolated_home_creates_owner_only_xdg_tree(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _value(prepare_isolated_home(PosixFilesystemPort(), layout))
    for rel in ISOLATED_HOME_SUBDIRS:
        assert _mode(layout.home / rel) == 0o700


def test_operator_skill_canary_accepts_clean_home(tmp_path: Path) -> None:
    _value(operator_skill_canary(_layout(tmp_path)))


def test_operator_skill_canary_rejects_symlink_to_operator_skills(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    outside = _real(tmp_path) / "operator-skills"
    outside.mkdir()
    os.symlink(outside, layout.home / ".claude")
    err = _err(operator_skill_canary(layout))
    assert err.reason_code == "operator_skill_leaked"
    assert int(err.exit_code) == 5


def test_materialize_fails_closed_without_subscription_credential(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    deps = MaterializerDeps(
        fs=PosixFilesystemPort(),
        probe=_probe({}, _real(tmp_path) / "empty-home", read_token=_no_token),
        resolve_api_key=_no_api_key,
    )
    (_real(tmp_path) / "empty-home").mkdir()
    err = _err(materialize_trial(deps, _plan(_home_env(layout)), SubscriptionAuth(), layout))
    assert int(err.exit_code) == 3


def test_materialize_projects_copilot_env_token_without_repr_leak(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    operator_home = _real(tmp_path) / "empty-home"
    operator_home.mkdir()
    deps = MaterializerDeps(
        fs=PosixFilesystemPort(),
        probe=_probe(
            {"COPILOT_GITHUB_TOKEN": _DUMMY},
            operator_home,
            read_token=_no_token,
        ),
        resolve_api_key=_no_api_key,
    )
    plan = _plan(_home_env(layout), harness="copilot")
    trial = _value(materialize_trial(deps, plan, SubscriptionAuth(), layout))
    assert trial.secret_env["COPILOT_GITHUB_TOKEN"] == _DUMMY
    assert _DUMMY not in repr(trial)


# ----------------------------------------------------------------- catalog


def test_all_capabilities_load_for_every_catalog_harness() -> None:
    capabilities = _value(load_all_capabilities())
    assert set(capabilities.keys()) == {"agy", "claude", "codex", "copilot", "grok"}


def test_unknown_harness_capability_is_a_usage_error() -> None:
    err = _err(load_capability("nope"))
    assert int(err.exit_code) == 2
    assert err.reason_code == "unknown_harness"


def test_providers_seed_has_no_kimi_entry() -> None:
    assert "kimi" not in _seed().providers


def test_named_schema_loads() -> None:
    _ = _value(load_schema("cassette"))


def test_schema_name_with_traversal_is_rejected() -> None:
    err = _err(load_schema("../x"))
    assert err.reason_code == "invalid_schema_name"
    assert int(err.exit_code) == 2


# ----------------------------------------------------------- model resolver


@pytest.mark.property
@given(
    sentinel=st.sampled_from(("", "default", "auto", " AUTO ")),
    harness=st.sampled_from(("grok", "claude", "codex", "agy", "copilot")),
)
def test_sentinel_explicit_model_never_counts_as_explicit(
    sentinel: str, harness: CatalogHarnessName
) -> None:
    resolved = _value(
        resolve_model_effort(
            harness,
            seed=_seed(),
            sources=HostModelSources(env={}),
            fs=PosixFilesystemPort(),
            explicit_model=sentinel,
        )
    )
    assert resolved.model_source not in ("explicit", "explicit_alias")


def test_invalid_explicit_effort_fails() -> None:
    err = _err(
        resolve_model_effort(
            "claude",
            seed=_seed(),
            sources=HostModelSources(env={}),
            fs=PosixFilesystemPort(),
            explicit_effort="bogus",
        )
    )
    assert err.reason_code == "invalid_effort"


def test_env_model_override_sets_env_source() -> None:
    sources = HostModelSources(env={"HARNESS_EVAL_MODEL_CLAUDE": "some-model-x"})
    resolved = _value(
        resolve_model_effort("claude", seed=_seed(), sources=sources, fs=PosixFilesystemPort())
    )
    assert resolved.model_source == "env"
    assert resolved.model == Some("some-model-x")


def test_unresolved_model_fails_when_cli_default_is_disallowed() -> None:
    seed = ProvidersSeed(providers=HashTrieMap({"claude": ProviderSeed()}))
    err = _err(
        resolve_model_effort(
            "claude",
            seed=seed,
            sources=HostModelSources(env={}),
            fs=PosixFilesystemPort(),
            allow_cli_default=False,
        )
    )
    assert err.reason_code == "unresolved_model"


def test_cli_default_is_used_when_allowed() -> None:
    seed = ProvidersSeed(providers=HashTrieMap({"claude": ProviderSeed()}))
    resolved = _value(
        resolve_model_effort(
            "claude",
            seed=seed,
            sources=HostModelSources(env={}),
            fs=PosixFilesystemPort(),
            allow_cli_default=True,
        )
    )
    assert resolved.model == NOTHING
    assert resolved.model_source == "cli_default"
