"""Property and example tests for billing guard, split, auth, and capability domain modules."""

from __future__ import annotations

import importlib.resources
import json
import string

import pytest
import yaml
from expression import NOTHING, Error, Ok, Result, Some
from hypothesis import given, strategies as st
from pydantic import TypeAdapter, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.auth import (
    ApiKeyAuth,
    AuthConfig,
    CassetteReplayMcpServer,
    FiniteBudget,
    HttpMcpServer,
    McpServerSpec,
    StdioMcpServer,
    SubscriptionAuth,
    mcp_server_metered_env,
    subscription_config_clean,
)
from artagon_eval_core.domain.billing import (
    CORE_SUBSCRIPTION_SCRUB_VARS,
    METERED_BILLING_ENV_VARS,
    detect_metered_billing_env,
    enforce_subscription_no_metered_env,
    find_forbidden_subscription_setting,
    is_forbidden_subscription_arg,
)
from artagon_eval_core.domain.capability import HarnessCapability
from artagon_eval_core.domain.errors import BillingGuardError, EvalError, SplitDataError
from artagon_eval_core.domain.primitives import SPLIT_ALIASES
from artagon_eval_core.domain.splits import (
    QuarantinedSuiteSplit,
    SplitPartition,
    TestEvalCase,
    TrainEvalCase,
    ValEvalCase,
    holdout_split_digest,
    normalize_task_split,
    partition_cases,
    quarantine_split,
)

_SHA = "a" * 64
_ENV_NAME_ALPHABET = string.ascii_uppercase + "_"
_HARNESS_NAMES = ("agy", "claude", "codex", "copilot", "grok")


def _error_of(res: Result[object, EvalError]) -> EvalError:
    match res:
        case Error(err):
            return err
        case _:
            pytest.fail("expected Error result")


def _train(task_id: str) -> TrainEvalCase:
    return TrainEvalCase(task_id=task_id, prompt="p", content_sha256=_SHA)


def _val(task_id: str) -> ValEvalCase:
    return ValEvalCase(task_id=task_id, prompt="p", content_sha256=_SHA)


def _test_case(task_id: str) -> TestEvalCase:
    return TestEvalCase(task_id=task_id, prompt="p", content_sha256=_SHA)


def _tupleize(node: object) -> object:
    """Convert YAML lists to tuples recursively; keep dicts as dicts (strict model input)."""
    if isinstance(node, list):
        return tuple(_tupleize(item) for item in node)
    if isinstance(node, dict):
        return {key: _tupleize(value) for key, value in node.items()}
    return node


def _contains_token(node: object, needle: str) -> bool:
    """Return True when `needle` appears in any dict key or string value of a JSON tree."""
    if isinstance(node, str):
        return needle in node
    if isinstance(node, dict):
        return any(needle in key or _contains_token(value, needle) for key, value in node.items())
    if isinstance(node, list):
        return any(_contains_token(item, needle) for item in node)
    return False


# ---------------------------------------------------------------- billing


def test_metered_env_catalog_shape() -> None:
    assert len(METERED_BILLING_ENV_VARS) == 31
    assert len(set(METERED_BILLING_ENV_VARS)) == len(METERED_BILLING_ENV_VARS)
    assert "COPILOT_TOKEN" in METERED_BILLING_ENV_VARS
    assert "EVOSKILL_CC_TOKEN_FILE" in METERED_BILLING_ENV_VARS
    assert "KIMI_API_KEY" in METERED_BILLING_ENV_VARS
    assert len(CORE_SUBSCRIPTION_SCRUB_VARS) == 19
    assert set(CORE_SUBSCRIPTION_SCRUB_VARS) <= set(METERED_BILLING_ENV_VARS)


@pytest.mark.property
@given(
    env=st.dictionaries(
        keys=st.text(alphabet=_ENV_NAME_ALPHABET, min_size=1),
        values=st.text(),
    )
)
def test_detect_metered_env_hits_are_sorted_unique_and_non_empty(env: dict[str, str]) -> None:
    hits = detect_metered_billing_env(env)
    assert list(hits) == sorted(hits)
    assert len(set(hits)) == len(hits)
    for name in hits:
        assert name in METERED_BILLING_ENV_VARS or name.startswith(
            ("ANTHROPIC_BEDROCK_", "ANTHROPIC_VERTEX_", "COPILOT_PROVIDER_")
        )
        assert env[name] != ""


@pytest.mark.property
@given(
    env=st.dictionaries(
        keys=st.text(alphabet=_ENV_NAME_ALPHABET, min_size=1),
        values=st.text(),
    )
)
def test_detect_metered_env_is_idempotent_on_its_own_hits(env: dict[str, str]) -> None:
    hits = detect_metered_billing_env(env)
    sub_env = {name: env[name] for name in hits}
    assert detect_metered_billing_env(sub_env) == hits


@pytest.mark.property
@given(
    env=st.dictionaries(
        keys=st.text(alphabet=_ENV_NAME_ALPHABET, min_size=1),
        values=st.just(""),
    )
)
def test_empty_values_never_count_as_metered(env: dict[str, str]) -> None:
    assert detect_metered_billing_env(env) == ()


def test_enforce_subscription_rejects_metered_env_without_leaking_value() -> None:
    marker_value = "sk-marker-9f3"
    res = enforce_subscription_no_metered_env(
        {"OPENAI_API_KEY": marker_value, "COPILOT_PROVIDER_FOO": "y", "HOME": "/h"}
    )
    err = _error_of(res)
    assert isinstance(err, BillingGuardError)
    assert err.exit_code == 4
    assert err.offending_vars == ("COPILOT_PROVIDER_FOO", "OPENAI_API_KEY")
    assert marker_value not in str(err.message)


def test_enforce_subscription_accepts_clean_env() -> None:
    match enforce_subscription_no_metered_env({"HOME": "/h", "PATH": "/bin"}):
        case Ok(value):
            assert value is None
        case _:
            pytest.fail("expected Ok(None)")


@pytest.mark.parametrize(
    "arg",
    [
        "--settings",
        "--api-key=abc",
        "--bare",
        "apiKeyHelper=1",
        "-c forced_login_method=api",
        "ANTHROPIC_API_KEY=1",
    ],
)
def test_forbidden_subscription_args_detected(arg: str) -> None:
    assert is_forbidden_subscription_arg(arg) is True


@pytest.mark.parametrize("arg", ["--verbose", "--model"])
def test_benign_subscription_args_allowed(arg: str) -> None:
    assert is_forbidden_subscription_arg(arg) is False


def test_forbidden_setting_api_key_helper_key() -> None:
    assert find_forbidden_subscription_setting(HashTrieMap({"apiKeyHelper": "x"})) == Some(
        "apiKeyHelper"
    )


def test_forbidden_setting_selected_auth_type() -> None:
    node = HashTrieMap({"selectedAuthType": "gemini-api-key"})
    assert find_forbidden_subscription_setting(node) == Some("selectedAuthType")


def test_forbidden_setting_found_in_nested_tuple() -> None:
    nested = (HashTrieMap({"outer": HashTrieMap({"apiKeyHelper": "x"})}),)
    assert find_forbidden_subscription_setting(nested) == Some("apiKeyHelper")


def test_forbidden_setting_ignores_empty_value_and_none() -> None:
    assert find_forbidden_subscription_setting({"OPENAI_API_KEY": ""}) == NOTHING
    assert find_forbidden_subscription_setting(None) == NOTHING


# ---------------------------------------------------------------- splits


@pytest.mark.property
@given(
    alias=st.sampled_from(sorted(SPLIT_ALIASES)),
    flips=st.lists(st.booleans(), min_size=12, max_size=12),
    pad=st.text(alphabet=" \t", max_size=3),
)
def test_split_alias_variants_normalize(alias: str, flips: list[bool], pad: str) -> None:
    variant = "".join(ch.upper() if flip else ch for ch, flip in zip(alias, flips, strict=False))
    match normalize_task_split(f"{pad}{variant}{pad}"):
        case Ok(split):
            assert split == SPLIT_ALIASES[alias]
        case _:
            pytest.fail("expected Ok split")


@pytest.mark.property
@given(raw=st.text().filter(lambda s: s.strip().lower() not in SPLIT_ALIASES))
def test_unknown_split_strings_map_to_exit_65(raw: str) -> None:
    err = _error_of(normalize_task_split(raw))
    assert isinstance(err, SplitDataError)
    assert err.exit_code == 65


@pytest.mark.property
@given(raw=st.integers())
def test_non_string_split_is_rejected(raw: int) -> None:
    assert _error_of(normalize_task_split(raw)).exit_code == 65


def test_quarantine_keeps_only_count_and_digest_for_holdout() -> None:
    partition = SplitPartition(train=(_train("t1"),), val=(_val("t2"),), test=(_test_case("t3"),))
    match quarantine_split(partition):
        case Ok(quarantined):
            assert quarantined.test_quarantined_count == 1
            assert quarantined.test_executions == 0
            assert quarantined.test_digest_sha256 == holdout_split_digest(partition.test)
            assert set(QuarantinedSuiteSplit.model_fields) == {
                "train_cases",
                "val_cases",
                "test_quarantined_count",
                "test_digest_sha256",
                "test_executions",
            }
        case _:
            pytest.fail("expected Ok quarantined split")


def test_partition_cases_partitions_by_split() -> None:
    cases = (_train("t1"), _val("t2"), _test_case("t3"))
    match partition_cases(cases):
        case Ok(partition):
            assert [c.task_id for c in partition.train] == ["t1"]
            assert [c.task_id for c in partition.val] == ["t2"]
            assert [c.task_id for c in partition.test] == ["t3"]
        case _:
            pytest.fail("expected Ok partition")


def test_duplicate_ids_across_splits_rejected_by_partition_cases() -> None:
    err = _error_of(partition_cases((_train("t1"), _test_case("t1"))))
    assert isinstance(err, SplitDataError)
    assert err.exit_code == 65


def test_split_partition_rejects_duplicate_ids_at_construction() -> None:
    with pytest.raises(ValidationError):
        _ = SplitPartition(train=(_train("t1"),), test=(_test_case("t1"),))


@pytest.mark.property
@given(
    ids=st.lists(
        st.from_regex(r"[a-z][a-z0-9]{0,8}", fullmatch=True),
        unique=True,
        min_size=1,
        max_size=6,
    ),
    data=st.data(),
)
def test_holdout_digest_is_order_independent(ids: list[str], data: st.DataObject) -> None:
    cases = tuple(_test_case(task_id) for task_id in ids)
    shuffled = tuple(data.draw(st.permutations(cases)))
    assert holdout_split_digest(shuffled) == holdout_split_digest(cases)


def test_quarantined_split_rejects_nonzero_test_executions() -> None:
    with pytest.raises(ValidationError):
        _ = QuarantinedSuiteSplit(
            train_cases=(),
            val_cases=(),
            test_quarantined_count=0,
            test_digest_sha256=_SHA,
            test_executions=1,
        )


# ---------------------------------------------------------------- auth


def test_finite_budget_requires_one_bound() -> None:
    with pytest.raises(ValidationError):
        _ = FiniteBudget()


def test_finite_budget_accepts_token_bound() -> None:
    budget = FiniteBudget(max_tokens=5)
    assert budget.max_tokens == Some(5)


def test_finite_budget_rejects_bool_as_int() -> None:
    with pytest.raises(ValidationError):
        _ = FiniteBudget(max_tokens=True)


def test_finite_budget_rejects_zero_cost() -> None:
    with pytest.raises(ValidationError):
        _ = FiniteBudget(max_cost_usd=0.0)


def test_subscription_auth_rejects_api_key_ref() -> None:
    with pytest.raises(ValidationError):
        _ = SubscriptionAuth(api_key_ref="x")  # type: ignore[call-arg]


def test_subscription_auth_rejects_provider_override() -> None:
    with pytest.raises(ValidationError):
        _ = SubscriptionAuth(provider_override="y")  # type: ignore[call-arg]


def test_api_key_auth_requires_budget() -> None:
    with pytest.raises(ValidationError):
        _ = ApiKeyAuth(api_key_ref="ref")  # type: ignore[call-arg]


def test_auth_config_discriminates_subscription_and_api_key() -> None:
    adapter: TypeAdapter[SubscriptionAuth | ApiKeyAuth] = TypeAdapter(AuthConfig)
    assert isinstance(adapter.validate_python({"auth_mode": "subscription"}), SubscriptionAuth)
    parsed = adapter.validate_python(
        {
            "auth_mode": "api_key",
            "api_key_ref": "ref",
            "budget": {"max_calls": 3},
        }
    )
    assert isinstance(parsed, ApiKeyAuth)
    assert parsed.budget.max_calls == Some(3)


def test_live_stdio_server_requires_command() -> None:
    with pytest.raises(ValidationError):
        _ = StdioMcpServer(name="s1")


def test_mock_stdio_server_needs_no_command() -> None:
    server = StdioMcpServer(name="s1", mode="mock")
    assert server.command == NOTHING


def test_stdio_server_metered_env_reports_injected_key() -> None:
    server = StdioMcpServer(name="s", command="x", env={"OPENAI_API_KEY": "k"})
    assert mcp_server_metered_env(server) == ("OPENAI_API_KEY",)


def test_cassette_replay_server_has_no_metered_env() -> None:
    server = CassetteReplayMcpServer(name="c", cassette_path="cassettes/c.json")
    assert mcp_server_metered_env(server) == ()


def test_mcp_server_spec_discriminator_selects_http() -> None:
    adapter: TypeAdapter[McpServerSpec] = TypeAdapter(McpServerSpec)
    spec = adapter.validate_python({"transport": "http", "name": "h", "url": "https://e"})
    assert isinstance(spec, HttpMcpServer)


def test_subscription_config_clean_flags_argv_and_accepts_clean() -> None:
    assert subscription_config_clean(HashTrieMap(), ("--verbose",), None) is True
    assert subscription_config_clean(HashTrieMap(), ("--api-key=1",), None) is False


@pytest.mark.property
@given(n=st.integers(min_value=1, max_value=10**6))
def test_finite_budget_evolve_is_immutable(n: int) -> None:
    original = FiniteBudget(max_calls=n)
    evolved = original._evolve(max_calls=n + 1)
    assert evolved is not original
    assert original.max_calls == Some(n)
    assert evolved.max_calls == Some(n + 1)
    with pytest.raises(ValidationError):
        original.max_calls = Some(n + 2)  # type: ignore[misc]


# ---------------------------------------------------------------- capability


@pytest.mark.parametrize("name", _HARNESS_NAMES)
def test_harness_yaml_loads_into_capability(name: str) -> None:
    text = (
        importlib.resources.files("artagon_eval_core.data.harnesses")
        .joinpath(f"{name}.yaml")
        .read_text(encoding="utf-8")
    )
    raw: object = yaml.safe_load(text)
    assert isinstance(raw, dict)
    assert "default_model" not in raw["auth"]
    capability = HarnessCapability.model_validate(_tupleize(raw))
    assert capability.harness == name
    assert capability.auth.default_model == NOTHING


def test_keychain_catalog_contains_exa_entry() -> None:
    text = (
        importlib.resources.files("artagon_eval_core.data")
        .joinpath("keychain-services.json")
        .read_text(encoding="utf-8")
    )
    loaded: object = json.loads(text)
    assert _contains_token(loaded, "EXA_API_KEY")
