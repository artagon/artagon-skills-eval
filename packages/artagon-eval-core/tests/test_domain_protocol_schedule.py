"""Unit and Hypothesis property tests for model_spec, protocol typestates, and schedule."""

from __future__ import annotations

import json
import random
from importlib import resources
from pathlib import Path

import jsonschema
import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given, strategies as st
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.auth import (
    ApiKeyAuth,
    CampaignBudget,
    FiniteBudget,
    StdioMcpServer,
    SubscriptionAuth,
)
from artagon_eval_core.domain.errors import NormativeExitCode
from artagon_eval_core.domain.model_spec import (
    SUPPORTED_EFFORTS,
    JudgeMemberSpec,
    JudgeSpec,
    ResolvedModelEffort,
    fold_effort_into_model,
    is_model_sentinel,
    normalize_effort,
    parse_harness_spec,
    parse_optional_model_id,
)
from artagon_eval_core.domain.primitives import ArmId
from artagon_eval_core.domain.protocol import (
    ArmSpec,
    DraftProtocol,
    FrozenManifest,
    ProtocolTaskSpec,
    ResolvedProtocol,
    is_confounded_billing_campaign,
)
from artagon_eval_core.domain.schedule import (
    CampaignSchedule,
    build_abba_schedule,
    detect_quota_censoring,
)

SHA = "a" * 64
SUB = SubscriptionAuth()
API = ApiKeyAuth(api_key_ref="vault:ref", budget=FiniteBudget(max_calls=5))


def _exit(result: object) -> int:
    match result:
        case Error(err):
            return int(err.exit_code)
        case _:
            pytest.fail(f"expected Error, got {result!r}")


def _arm(arm_id: str, harness: str = "claude", **kw: object) -> ArmSpec:
    return ArmSpec.model_validate(
        {"arm_id": arm_id, "harness": harness, "auth": SUB, "model": "m-" + arm_id, **kw}
    )


def _draft(
    arms: tuple[ArmSpec, ...] | None = None, n_tasks: int = 3, **kw: object
) -> DraftProtocol:
    tasks = tuple(ProtocolTaskSpec(task_id=f"t{i}", prompt=f"do {i}") for i in range(n_tasks))
    return DraftProtocol.model_validate(
        {
            "campaign_id": "camp-1",
            "seed": 7,
            "budget": CampaignBudget(max_wall_seconds=60),
            "tasks": tasks,
            "arms": arms if arms is not None else (_arm("a"), _arm("b", "codex")),
            **kw,
        }
    )


def _resolved(draft: DraftProtocol) -> ResolvedProtocol:
    match draft.resolve():
        case Ok(value):
            return value
        case other:
            pytest.fail(f"resolve failed: {other!r}")


# --------------------------------------------------------------------------- model_spec


@pytest.mark.parametrize("raw", [None, "", "  ", "default", " AUTO ", "Default"])
def test_model_sentinels_map_to_nothing(raw: str | None) -> None:
    assert is_model_sentinel(raw)
    assert parse_optional_model_id(raw) == Ok(NOTHING)


@pytest.mark.property
@given(st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._/\[\]-]{0,40}", fullmatch=True))
def test_concrete_model_ids_round_trip(model: str) -> None:
    if is_model_sentinel(model):
        assert parse_optional_model_id(model) == Ok(NOTHING)
    else:
        assert parse_optional_model_id(f"  {model} ") == Ok(Some(model))


@pytest.mark.parametrize("bad", ["gpt 5", "gpt\t5", "x\x00y"])
def test_model_ids_reject_whitespace_and_controls(bad: str) -> None:
    assert _exit(parse_optional_model_id(bad)) == NormativeExitCode.SCHEMA_USAGE


@pytest.mark.property
@given(st.sampled_from(SUPPORTED_EFFORTS), st.booleans(), st.sampled_from(["", " ", "\t"]))
def test_normalize_effort_is_case_and_space_insensitive(effort: str, upper: bool, pad: str) -> None:
    raw = (effort.upper() if upper else effort).join((pad, pad))
    assert normalize_effort(raw) == Ok(Some(effort))
    assert normalize_effort(None) == Ok(NOTHING)
    assert _exit(normalize_effort("bogus")) == NormativeExitCode.SCHEMA_USAGE


def test_fold_effort_into_model_rules() -> None:
    low = Some("low")
    assert fold_effort_into_model("agy", Some("g-3-pro-high"), low) == (Some("g-3-pro-low"), low)
    folded = fold_effort_into_model("agy", Some("g-3"), low, known_models=("G-3-LOW",))
    assert folded == (Some("G-3-LOW"), low)
    assert fold_effort_into_model("agy", Some("g-3"), low) == (Some("g-3"), low)
    assert fold_effort_into_model("claude", Some("opus-high"), low) == (Some("opus-high"), low)
    assert fold_effort_into_model("agy", NOTHING, low) == (NOTHING, low)


@pytest.mark.parametrize(
    ("spec", "harness", "model", "effort", "alias"),
    [
        ("claude:opus@HIGH", "claude", Some("opus"), Some("high"), NOTHING),
        ("codex/gpt-5", "codex", Some("gpt-5"), NOTHING, NOTHING),
        ("Claude", "claude", NOTHING, NOTHING, NOTHING),
        ("claude:default", "claude", NOTHING, NOTHING, NOTHING),
        ("claude-sonnet@low", "claude", NOTHING, Some("low"), Some("sonnet")),
        ("agy:g-3@ultra", "agy", Some("g-3"), Some("ultra"), NOTHING),
    ],
)
def test_parse_harness_spec_valid(
    spec: str, harness: str, model: object, effort: object, alias: object
) -> None:
    match parse_harness_spec(spec):
        case Ok(parsed):
            assert (parsed.harness, parsed.model, parsed.effort, parsed.alias) == (
                harness,
                model,
                effort,
                alias,
            )
        case other:
            pytest.fail(f"unexpected {other!r}")


@pytest.mark.parametrize("spec", ["", "bogus", "claude@", "claude:", "claude:x@nope", "zz-alias"])
def test_parse_harness_spec_invalid(spec: str) -> None:
    assert _exit(parse_harness_spec(spec)) == NormativeExitCode.SCHEMA_USAGE


# --------------------------------------------------------------------------- protocol


def test_for_skill_eval_surface_rejects_api_key_arm_without_mutation() -> None:
    draft = _draft(arms=(_arm("a", auth=API),), allow_mixed_auth_modes=False)
    snapshot = draft.model_dump_json()
    assert _exit(draft.for_skill_eval_surface()) == NormativeExitCode.BILLING_GUARD
    assert draft.surface == "general"
    assert draft.model_dump_json() == snapshot


def test_for_skill_eval_surface_rejects_api_key_judge() -> None:
    judge = JudgeSpec(enabled=True, member=JudgeMemberSpec(harness="codex", auth=API))
    assert _exit(_draft(judge=judge).for_skill_eval_surface()) == NormativeExitCode.BILLING_GUARD


def test_for_skill_eval_surface_accepts_subscription_draft() -> None:
    draft = _draft()
    match draft.for_skill_eval_surface():
        case Ok(pinned):
            assert pinned.surface == "skill_eval"
            assert draft.surface == "general"
        case other:
            pytest.fail(f"unexpected {other!r}")


def test_frozen_manifest_has_no_override_surface() -> None:
    resolved = _resolved(_draft())
    match resolved.freeze(SHA, "2026-12-02T00:00:00Z"):
        case Ok(manifest):
            assert isinstance(manifest, FrozenManifest)
            assert not hasattr(manifest, "with_arm_override")
            assert not hasattr(resolved, "with_arm_override")
            with pytest.raises(ValidationError):
                manifest.seed = 9  # type: ignore[misc]
            assert manifest.arms == resolved.arms
        case other:
            pytest.fail(f"unexpected {other!r}")
    assert _exit(resolved.freeze("not-a-sha", "now")) == NormativeExitCode.SCHEMA_USAGE


def test_with_arm_override_returns_new_validated_draft() -> None:
    draft = _draft()
    match draft.with_arm_override(ArmId("a"), model="m-new", effort="high"):
        case Ok(updated):
            assert updated.arms[0].model == Some("m-new")
            assert updated.arms[0].effort == Some("high")
            assert draft.arms[0].model == Some("m-a")
        case other:
            pytest.fail(f"unexpected {other!r}")
    assert _exit(draft.with_arm_override(ArmId("zz"), model="x")) == 2
    assert _exit(draft.with_arm_override(ArmId("a"), effort="bogus")) == 2


def test_duplicate_arms_and_tasks_fail_validation() -> None:
    with pytest.raises(ValidationError):
        _draft(arms=(_arm("a"), _arm("a")))
    with pytest.raises(ValidationError):
        DraftProtocol.model_validate(
            {
                "campaign_id": "c",
                "seed": 0,
                "budget": CampaignBudget(max_wall_seconds=1),
                "arms": (_arm("a"),),
                "tasks": (ProtocolTaskSpec(task_id="t", prompt="p"),) * 2,
            }
        )


def test_resolve_binds_models_with_provenance_and_folds_agy_effort() -> None:
    arms = (
        _arm("a"),
        ArmSpec(arm_id=ArmId("g"), harness="agy", auth=SUB, effort=Some("low")),
    )
    draft = _draft(arms=arms)
    assert _exit(draft.resolve()) == NormativeExitCode.SCHEMA_USAGE
    fallback = ResolvedModelEffort(
        harness="agy",
        model=Some("g-3-pro-high"),
        model_source="providers_seed",
        effort_source="cli_default",
    )
    match draft.resolve(fallbacks={"g": fallback}):
        case Ok(resolved):
            assert resolved.arms[0].model == "m-a"
            assert resolved.arms[0].model_source == "explicit"
            assert resolved.arms[1].model == "g-3-pro-low"
            assert resolved.arms[1].model_source == "providers_seed"
        case other:
            pytest.fail(f"unexpected {other!r}")


def test_resolve_gates_fail_closed() -> None:
    mixed = _draft(arms=(_arm("a"), _arm("b", auth=API)))
    assert _exit(mixed.resolve()) == NormativeExitCode.BILLING_GUARD
    assert _exit(mixed.resolve(allow_api_keys=True)) == NormativeExitCode.SCHEMA_USAGE
    allowed = _draft(arms=mixed.arms, allow_mixed_auth_modes=True)
    assert allowed.resolve(allow_api_keys=True).is_ok()
    assert is_confounded_billing_campaign(allowed)
    assert not is_confounded_billing_campaign(_draft())

    v2 = _draft(contract_version="artagon/skill-evals/v2")
    assert _exit(v2.resolve()) == NormativeExitCode.ISOLATION_TAMPER

    argv = _draft(arms=(_arm("a", extra_argv=("--api-key=sk-x",)),))
    assert _exit(argv.resolve()) == NormativeExitCode.BILLING_GUARD

    server = StdioMcpServer(name="s1", command="srv", env={"OPENAI_API_KEY": "k"})
    mcp = _draft(arms=(_arm("a", mcp_servers={"s1": server}),))
    assert _exit(mcp.resolve()) == NormativeExitCode.BILLING_GUARD

    settings = _draft(arms=(_arm("a", harness_config={"settings": {"apiKeyHelper": "x"}}),))
    assert _exit(settings.resolve()) == NormativeExitCode.BILLING_GUARD

    host = _draft(pin_mode="host")
    assert _exit(host.resolve()) == NormativeExitCode.SCHEMA_USAGE
    assert host.resolve(allow_host_pin=True).is_ok()


def test_mcp_server_key_must_match_name() -> None:
    server = StdioMcpServer(name="s1", mode="mock")
    with pytest.raises(ValidationError):
        _arm("a", mcp_servers={"other": server})


def test_judge_spec_modes() -> None:
    member = JudgeMemberSpec(harness="codex")
    with pytest.raises(ValidationError):
        JudgeSpec(enabled=True)
    with pytest.raises(ValidationError):
        JudgeSpec(enabled=True, panel=(member, member))
    with pytest.raises(ValidationError):
        JudgeSpec(enabled=True, member=member, panel=(member,) * 3)
    assert JudgeSpec(enabled=True, panel=(member,) * 3).members() == (member,) * 3
    assert JudgeSpec(enabled=True, member=member).members() == (member,)


# --------------------------------------------------------------------------- schedule


def _schedule(resolved: ResolvedProtocol, seed: int = 0) -> CampaignSchedule:
    match build_abba_schedule(resolved, seed=seed):
        case Ok(value):
            return value
        case other:
            pytest.fail(f"schedule failed: {other!r}")


@pytest.mark.property
@given(
    seed=st.integers(0, 2**64 - 1),
    n_tasks=st.integers(1, 6),
    reps=st.integers(1, 3),
)
def test_abba_schedule_is_deterministic_and_balanced(seed: int, n_tasks: int, reps: int) -> None:
    resolved = _resolved(_draft(n_tasks=n_tasks, seed=seed, repetitions=reps))
    first, second = _schedule(resolved), _schedule(resolved)
    assert first == second
    assert len(first.blocks) == n_tasks * reps
    for block in first.blocks:
        assert sorted(slot.arm_id for slot in block.slots) == ["a", "b"]
    units: dict[str, list[tuple[str, ...]]] = {}
    for block in first.blocks:
        units.setdefault(block.randomization_unit_id, []).append(
            tuple(s.arm_id for s in block.slots)
        )
    for orders in units.values():
        if len(orders) == 2:
            assert orders[1] == orders[0][::-1]


@pytest.mark.property
@given(seed=st.integers(0, 2**64 - 1))
def test_two_arm_patterns_match_reference_rng_draws(seed: int) -> None:
    resolved = _resolved(_draft(n_tasks=5, seed=seed))
    rng = random.Random(seed)  # noqa: S311 - mirrors reference scheduler draws
    expected: list[str] = []
    for _ in range(3):
        pat = rng.choice(("ABBA", "BAAB"))
        expected += [f"{pat}:AB", f"{pat}:BA"] if pat == "ABBA" else [f"{pat}:BA", f"{pat}:AB"]
    assert [b.abba_pattern for b in _schedule(resolved).blocks] == expected[:5]


def test_single_and_rcb_patterns_and_seed_salt() -> None:
    single = _schedule(_resolved(_draft(arms=(_arm("a"),), n_tasks=2)))
    assert [b.abba_pattern for b in single.blocks] == ["SINGLE", "SINGLE"]
    three = _resolved(_draft(arms=(_arm("a"), _arm("b"), _arm("c")), n_tasks=4))
    rcb = _schedule(three)
    assert [b.abba_pattern for b in rcb.blocks] == ["RCB", "RCB_REV"] * 2
    assert [s.arm_id for s in rcb.blocks[1].slots] == [s.arm_id for s in rcb.blocks[0].slots][::-1]
    assert rcb.seed == three.seed
    assert _schedule(three, seed=5).seed == three.seed ^ 5
    assert len({s.trial_id for s in rcb.slots()}) == len(rcb.slots())


def test_schedule_accepts_frozen_manifest() -> None:
    resolved = _resolved(_draft())
    match resolved.freeze(SHA, "2026-12-02T00:00:00Z"):
        case Ok(manifest):
            assert build_abba_schedule(manifest) == build_abba_schedule(resolved)
        case other:
            pytest.fail(f"unexpected {other!r}")


@pytest.mark.parametrize(
    ("code", "out", "err", "reason"),
    [
        (1, "", "Error: rate limit hit", "quota_phrase"),
        (1, "", "HTTP 429 Too Many Requests", "anchored_429"),
        (1, '{"type":"error","error":{"status":429}}', "", "structured_429"),
        (1, '{"is_error":true,"message":"usage_limit_reached"}', "", "quota_phrase"),
    ],
)
def test_quota_censoring_detected(code: int, out: str, err: str, reason: str) -> None:
    verdict = detect_quota_censoring(code, out, err)
    assert verdict.censored
    assert verdict.reason == reason
    assert _exit(verdict.as_eval_result()) == NormativeExitCode.QUOTA_CENSORED


@pytest.mark.parametrize(
    ("code", "out", "err"),
    [
        (0, "", "rate limit exceeded"),
        (1, "", "trial 4f429a1c-0429-4429 failed"),
        (1, '{"type":"assistant","text":"discussing rate limit design"}', ""),
        (1, "", ""),
    ],
)
def test_quota_censoring_false_positives_rejected(code: int, out: str, err: str) -> None:
    verdict = detect_quota_censoring(code, out, err)
    assert not verdict.censored
    assert verdict.as_eval_result() == Ok(None)


def test_quota_censoring_payload_and_zero_exit_override() -> None:
    payload = Some(HashTrieMap({"status_code": 429}))
    assert detect_quota_censoring(1, "", "", payload=payload).reason == "structured_429"
    zero = detect_quota_censoring(0, "", "quota exceeded", allow_zero_exit_explicit_error=True)
    assert zero.censored
    assert not zero.nonzero_exit


@pytest.mark.property
@given(st.text(alphabet="0123456789abcdef-", max_size=80), st.integers(1, 255))
def test_hex_ids_never_trigger_quota_censoring(noise: str, code: int) -> None:
    assert not detect_quota_censoring(code, noise, noise).censored


# --------------------------------------------------------------------------- canonical data


@pytest.mark.parametrize("name", ["descriptor", "protocol"])
def test_synced_schemas_are_valid_draft_2020_12(name: str) -> None:
    text = resources.files("artagon_eval_core.data.schemas").joinpath(f"{name}.schema.json")
    schema = json.loads(text.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)


_REPO_ROOT = Path(__file__).resolve().parents[3]
_MINIMAL_PROTOCOL: dict[str, object] = {
    "schema_version": "harness-eval-protocol/v1",
    "campaign_id": "c1",
    "seed": 1,
    "budget": {"max_wall_seconds": 10},
    "arms": [
        {
            "arm_id": "a",
            "harness": "claude",
            "effort": "ultra",
            "auth": {"auth_mode": "subscription"},
        }
    ],
    "tasks": [{"task_id": "t", "prompt": "p"}],
}


def _protocol_validator() -> jsonschema.Draft202012Validator:
    text = resources.files("artagon_eval_core.data.schemas").joinpath("protocol.schema.json")
    return jsonschema.Draft202012Validator(json.loads(text.read_text(encoding="utf-8")))


def _schema_errors(instance: object) -> list[str]:
    return [error.message for error in _protocol_validator().iter_errors(instance)]


def _domain_accepts(instance: object) -> bool:
    try:
        _ = DraftProtocol.model_validate_json(json.dumps(instance))
    except ValidationError:
        return False
    return True


def test_protocol_schema_model_optional_and_effort_enum() -> None:
    text = resources.files("artagon_eval_core.data.schemas").joinpath("protocol.schema.json")
    defs = json.loads(text.read_text(encoding="utf-8"))["$defs"]
    assert defs["effort"]["enum"] == ["low", "medium", "high", "xhigh", "max", "ultra", None]
    for key in ("arm", "judge_member"):
        assert "model" not in defs[key].get("required", [])
        assert defs[key]["properties"]["effort"] == {"$ref": "#/$defs/effort"}
    assert "auth" in defs["arm"]["required"]
    assert set(defs["judge"]["properties"]) == {"enabled", "member", "panel", "rubric"}
    assert not _schema_errors(_MINIMAL_PROTOCOL)
    assert _domain_accepts(_MINIMAL_PROTOCOL)


@pytest.mark.parametrize(
    "relative",
    ["skills/harness-eval-author/references/paired-protocol.json", "examples/four-cli-canary.json"],
)
def test_reference_protocols_are_schema_and_domain_valid_and_round_trip(relative: str) -> None:
    raw_text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
    assert not _schema_errors(json.loads(raw_text))
    draft = DraftProtocol.model_validate_json(raw_text)
    dumped = json.loads(draft.model_dump_json())
    assert not _schema_errors(dumped)
    assert DraftProtocol.model_validate_json(draft.model_dump_json()) == draft


def test_fully_populated_protocol_dump_is_schema_valid() -> None:
    member = JudgeMemberSpec(harness="codex", model="gpt-x", effort="high", member_id="j1")
    task = ProtocolTaskSpec(
        task_id="t1",
        prompt="do it",
        family="fam",
        split="val",
        fixture_path="fixtures/a",
        fixture_sha256=SHA,
        verifier_cmd=("python3", "-c", "pass"),
        verifier_path="verifiers/v.py",
        verifier_sha256=SHA,
        rubric="be good",
    )
    servers = {
        "s1": {"transport": "stdio", "name": "s1", "mode": "mock"},
        "s2": {"transport": "stdio", "name": "s2", "command": "srv", "args": ("-x",)},
        "s3": {"transport": "http", "name": "s3", "url": "https://example.invalid/mcp"},
        "s4": {"transport": "cassette_replay", "name": "s4", "cassette_path": "c/a.json"},
        "s5": {
            "transport": "cassette_record",
            "name": "s5",
            "cassette_path": "c/b.json",
            "command": "srv",
        },
    }
    arms = (
        _arm("a", mcp_servers=servers, extra_argv=("--verbose",), harness_config={"k": 1}),
        _arm("b", "codex", auth=API, model=None, effort="max", pin_mode="nix"),
    )
    budget = CampaignBudget(
        max_wall_seconds=60,
        max_calls=10,
        max_tokens=100,
        max_cost_usd=1.5,
        max_ai_credits=3,
        max_output_bytes=4096,
    )
    for judge in (
        JudgeSpec(),
        JudgeSpec(enabled=True, member=member, rubric="r"),
        JudgeSpec(enabled=True, panel=(member,) * 3),
    ):
        draft = _draft(
            arms=arms,
            budget=budget,
            judge=judge,
            tasks=(task,),
            contract_version="artagon/skill-evals/v1",
            description="d",
            allow_mixed_auth_modes=True,
        )
        dumped = json.loads(draft.model_dump_json())
        assert not _schema_errors(dumped), _schema_errors(dumped)
        assert DraftProtocol.model_validate_json(draft.model_dump_json()) == draft


def _with_arm(**fields: object) -> dict[str, object]:
    arm = {"arm_id": "a", "harness": "claude", "auth": {"auth_mode": "subscription"}, **fields}
    return {**_MINIMAL_PROTOCOL, "arms": [arm]}


@pytest.mark.parametrize(
    "instance",
    [
        _with_arm(auth_mode="subscription"),
        _with_arm(api_key_ref="vault:x"),
        _with_arm(budget={"max_wall_seconds": 1}),
        _with_arm(provider_override={"type": "x"}),
        _with_arm(claude_auth_strategy="persisted_eval_config_dir"),
        _with_arm(skills=[]),
        _with_arm(plugins=[]),
        _with_arm(system_prompt={"mode": "append", "text": "x"}),
        _with_arm(mcp_servers=[{"transport": "stdio", "name": "s", "mode": "mock"}]),
        _with_arm(mcp_servers={"s": {"transport": "stdio", "name": "s"}}),
        _with_arm(mcp_servers={"s": {"name": "s", "mode": "mock"}}),
        _with_arm(model="default"),
        _with_arm(model=" Auto "),
        {**_MINIMAL_PROTOCOL, "arms": [{"arm_id": "a", "harness": "claude"}]},
        {**_MINIMAL_PROTOCOL, "tasks": [{"task_id": "t", "prompt": "p", "trace_assertions": []}]},
        {**_MINIMAL_PROTOCOL, "judge": {"enabled": True, "harness": "codex"}},
        {**_MINIMAL_PROTOCOL, "judge": {"enabled": True}},
        {**_MINIMAL_PROTOCOL, "judge": {"enabled": False, "panel": [{"harness": "codex"}] * 2}},
        {
            **_MINIMAL_PROTOCOL,
            "judge": {
                "enabled": True,
                "member": {"harness": "codex"},
                "panel": [{"harness": "codex"}] * 3,
            },
        },
        {**_MINIMAL_PROTOCOL, "budget": {"max_wall_seconds": 10, "max_calls": 100001}},
        {**_MINIMAL_PROTOCOL, "budget": {"max_wall_seconds": 10, "max_output_bytes": 1023}},
        _with_arm(auth={"auth_mode": "api_key", "api_key_ref": "r", "budget": {}}),
        _with_arm(auth={"auth_mode": "subscription", "api_key_ref": "r"}),
    ],
)
def test_protocol_schema_rejects_legacy_and_invalid_shapes(instance: dict[str, object]) -> None:
    assert _schema_errors(instance)
    assert not _domain_accepts(instance)


@pytest.mark.parametrize(
    "instance",
    [
        {**_MINIMAL_PROTOCOL, "judge": {"enabled": False, "member": None, "panel": []}},
        {**_MINIMAL_PROTOCOL, "judge": {"enabled": True, "member": {"harness": "codex"}}},
        {**_MINIMAL_PROTOCOL, "judge": {"enabled": True, "member": None, "panel": []}},
        {**_MINIMAL_PROTOCOL, "contract_version": None, "description": None},
        _with_arm(model=None, effort=None),
    ],
)
def test_protocol_schema_and_domain_agree_on_nullable_judge_shapes(
    instance: dict[str, object],
) -> None:
    assert (not _schema_errors(instance)) == _domain_accepts(instance)


def test_descriptor_schema_model_and_effort_nullable() -> None:
    text = resources.files("artagon_eval_core.data.schemas").joinpath("descriptor.schema.json")
    props = json.loads(text.read_text(encoding="utf-8"))["properties"]
    for key in ("model", "effort"):
        types = {branch.get("type") for branch in props[key]["anyOf"]}
        assert types == {"string", "null"}
