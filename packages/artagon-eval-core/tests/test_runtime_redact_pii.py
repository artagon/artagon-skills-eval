"""Reference-key parity, forced redaction, collision handling, and descriptor compatibility."""

from __future__ import annotations

import copy
import inspect
import json
import re
import time

import pytest
from hypothesis import given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core import shims
from artagon_eval_core.domain.primitives import RedactedStr
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shims import _hot_io, wire
from artagon_eval_core.shims.scrub import (
    REDACTED_PII_PLACEHOLDER as PII,
    REDACTED_PLACEHOLDER as SECRET,
    SECRET_PATTERNS,
    StdlibSecretScrubber,
    is_pii_field_name,
)
from artagon_eval_core.shims.wire import (
    HotPathShimDescriptor,
    decode_descriptor_bytes,
    encode_json_bytes,
)

REFERENCE_KEYS = [
    "user.email",
    "user.account_id",
    "user.account_uuid",
    "user.id",
    "user.name",
    "user.full_name",
    "user.hash",
    "user.roles",
    "user.scope",
    "enduser.id",
    "enduser.email",
    "enduser.name",
    "enduser.role",
    "enduser.scope",
    "organization.id",
    "organization.name",
    "organization.uuid",
    "org.id",
    "org.uuid",
    "account.id",
    "account.uuid",
    "account.email",
    "account.name",
    "customer.id",
    "customer.email",
    "tenant.id",
    "github.user",
    "github.login",
    "github.email",
    "copilot.user",
    "anthropic.user_id",
    "openai.organization",
    "openai.org_id",
    "user_email",
    "useremail",
    "email",
    "email_address",
    "emailaddress",
    "operator_email",
    "account_email",
    "account_id",
    "accountid",
    "account_uuid",
    "accountuuid",
    "user_account_id",
    "useraccountid",
    "user_account_uuid",
    "useraccountuuid",
    "user_id",
    "userid",
    "enduser_id",
    "enduserid",
    "user_name",
    "username",
    "full_name",
    "fullname",
    "organization_id",
    "organizationid",
    "organization_uuid",
    "organizationuuid",
    "org_id",
    "orgid",
    "org_uuid",
    "orguuid",
    "customer_id",
    "customerid",
    "customer_email",
    "customeremail",
    "tenant_id",
    "tenantid",
]


@pytest.mark.parametrize(
    "key", [*REFERENCE_KEYS, "enduser.custom", "customer.custom", "account.custom"]
)
def test_every_reference_key_forces_redaction(key: str) -> None:
    assert is_pii_field_name(key.upper())
    vault = SecretVault(enable_detect_secrets=False)
    result = vault.scrub_json(HashTrieMap({key.upper(): "opaque value"}))
    assert isinstance(result, HashTrieMap)
    assert isinstance(result[key.upper()], RedactedStr)
    assert result[key.upper()] == PII
    assert vault.scrub_mapping_strings({key: "opaque value"}) == {key: PII}


@pytest.mark.property
@given(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=35))
def test_email_and_git_remote_scrubbing(local: str) -> None:
    scrubber = StdlibSecretScrubber(("REDACTED",))
    remote = "git@git.example.org:project/repo"
    result = scrubber.scrub_text(f"{local}@example.org {remote} {SECRET}")
    assert result == f"{PII} {remote} {SECRET}"
    assert scrubber.scrub_text(result) == result
    assert scrubber.redacted_count == 1


@pytest.mark.parametrize("detect", [False, True])
def test_nested_pii_scalar_types_and_placeholders(detect: bool) -> None:
    vault = SecretVault(("REDACTED",), enable_detect_secrets=detect)
    result = vault.scrub_json(
        HashTrieMap(
            {"user.id": (0, 1.2, True, None, "", SECRET, PII, HashTrieMap({"nested": "private"}))}
        )
    )
    assert isinstance(result, HashTrieMap)
    # A bool is a non-null scalar: under a forced PII key it is redacted like int and float.
    assert result["user.id"] == (
        PII,
        PII,
        PII,
        None,
        "",
        SECRET,
        PII,
        HashTrieMap({"nested": PII}),
    )
    assert result == vault.scrub_json(result)


@pytest.mark.parametrize("outer", ["ordinary", "password", "email"])
def test_key_collisions_preserve_literal_keys_and_values(outer: str) -> None:
    vault = SecretVault(enable_detect_secrets=False)
    raw = {"a@example.org": "a", "b@example.org": "b", PII: "literal", f"{PII}_2": "reserved"}
    for values in (raw, dict(reversed(tuple(raw.items())))):
        result = vault.scrub_mapping_strings(values)
        assert result == {PII: "literal", f"{PII}_2": "reserved", f"{PII}_3": "a", f"{PII}_4": "b"}
        assert vault.scrub_mapping_strings(result) == result
    nested = vault.scrub_json(HashTrieMap({outer: HashTrieMap(raw)}))
    assert isinstance(nested, HashTrieMap)
    assert len(nested[outer]) == len(raw)
    assert vault.scrub_json(nested) == nested


def _required_descriptor_fields() -> list[str]:
    """Required fields are the `__slots__` names whose `__init__` parameter has no default."""
    parameters = inspect.signature(HotPathShimDescriptor).parameters
    assert tuple(parameters) == HotPathShimDescriptor.__slots__
    return [name for name, param in parameters.items() if param.default is param.empty]


@pytest.mark.parametrize("force_stdlib", [True, False])
def test_effort_wire_round_trip(force_stdlib: bool) -> None:
    payload: dict[str, object] = dict.fromkeys(_required_descriptor_fields(), "fixture")

    def decode(data: dict[str, object]) -> HotPathShimDescriptor:
        return decode_descriptor_bytes(
            encode_json_bytes(data, force_stdlib=force_stdlib), force_stdlib=force_stdlib
        )

    assert decode(payload).effort is None
    assert decode({**payload, "effort": None}).effort is None
    assert decode({**payload, "effort": "high"}).effort == "high"
    with pytest.raises(ValueError, match="Expected string or None"):
        _ = decode({**payload, "effort": 2})


@pytest.mark.parametrize(
    "clean_text",
    [
        "### Phase 1: Basic Inspection with inspect_history",
        "Basic configuration and basic search/fetch mode",
        "name: exec-basic\ndescription: Run execution task",
        "Basic TypeScript and Basic JavaScript",
        '("orders")\\n\\n@app.task(bind=True)\\ndef run(): pass',
        "import celery as c\\n\\n@c.task(max_retries=None)",
        'import pytest\\n\\n@pytest.fixture(scope="session")',
        "@app.task\ndef handler(): pass",
        "n@app.task(bind=True)",
    ],
)
def test_scrubber_avoids_prose_and_decorator_false_positives(clean_text: str) -> None:
    scrubber = StdlibSecretScrubber()
    assert scrubber.scrub_text(clean_text) == clean_text
    assert scrubber.redacted_count == 0
    vault = SecretVault(enable_detect_secrets=True)
    assert vault.scrub(clean_text) == clean_text
    assert vault.redacted_count == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Authorization: Basic dXNlcjpwYXNz", f"Authorization: Basic {SECRET}"),
        ("Proxy-Authorization: Basic dXNlcjpwYXNz", f"Proxy-Authorization: Basic {SECRET}"),
        ('{"Authorization": "Basic dXNlcjpwYXNz"}', f'{{"Authorization": "Basic {SECRET}"}}'),
        ("Basic dXNlcjpwdw==", f"Basic {SECRET}"),
        ("Basic YWRtaW46c2VjcmV0", f"Basic {SECRET}"),
        ("Authorization: Bearer abcdefghijklmnop", f"Authorization: Bearer {SECRET}"),
        ("Bearer super_secret_token_value_12345", f"Bearer {SECRET}"),
        ('\\"john@example.com\\"', f'\\"{PII}\\"'),
        ("Contact (alice@example.org) for help.", f"Contact ({PII}) for help."),
    ],
)
def test_scrubber_redacts_real_auth_headers_and_emails(raw: str, expected: str) -> None:
    scrubber = StdlibSecretScrubber()
    assert scrubber.scrub_text(raw) == expected
    assert scrubber.redacted_count == 1
    assert scrubber.scrub_text(expected) == expected


def test_secret_vault_prefilter_preserves_detect_secrets_findings_and_filters() -> None:
    vault = SecretVault(enable_detect_secrets=True)
    aws_key = "AKIA" + "Q7XJ2LMNP4RSTUVW"
    multiline = f"line 1\naws_access_key_id = {aws_key}\nline 3\n"
    scrubbed = vault.scrub(multiline)
    assert aws_key not in scrubbed
    assert SECRET in scrubbed
    templated = "https://user:${PASSWORD}@example.com/api"
    assert vault.scrub(templated) == templated


# --- PEM private-key blocks (R2-F01, R2-F02) -------------------------------------------------

_PEM_BODY = (
    "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7\n"
    "VJTUt9Us8cKjMzEfYyjiWA4R4/M2bS1GB4t7NXp98C3SC6dVMvDuictGeurT8jNb\n"
)
_PEM_ALPHABET = "ABCDEFabcdef0123456789+/=\n"
# No letter that can spell `bearer` or `basic`, and no `-`, `@`, `.` or `/`: plain context.
_CONTEXT_ALPHABET = "xyz0123456789 \n:{}#"


def test_every_secret_pattern_compiles_alone_and_inside_the_union() -> None:
    for _name, pattern in SECRET_PATTERNS:
        assert re.compile(pattern)
    # The scrubber applies the two auth patterns one by one and joins every other pattern.
    unioned = [
        pattern
        for name, pattern in SECRET_PATTERNS
        if name not in {"auth_header", "basic_auth_b64"}
    ]
    assert len(unioned) == len(SECRET_PATTERNS) - 2
    assert re.compile("|".join(f"(?:{pattern})" for pattern in unioned))
    clean = "plain text of sixteen chars or more"
    assert StdlibSecretScrubber().scrub_text(clean) == clean


@pytest.mark.parametrize(
    ("label", "suffix", "headers"),
    [
        ("", "", ""),
        ("RSA ", "", "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B2C3D\n\n"),
        ("EC ", "", ""),
        ("OPENSSH ", "", ""),
        ("ENCRYPTED ", "", ""),
        ("PGP ", " BLOCK", "Version: GnuPG v2\n\n"),
    ],
)
def test_pem_private_key_block_is_redacted_whole(label: str, suffix: str, headers: str) -> None:
    block = (
        f"-----BEGIN {label}PRIVATE KEY{suffix}-----\n{headers}{_PEM_BODY}"
        f"-----END {label}PRIVATE KEY{suffix}-----"
    )
    scrubber = StdlibSecretScrubber()
    assert scrubber.scrub_text(f"before\n{block}\nafter") == f"before\n{SECRET}\nafter"
    assert scrubber.redacted_count == 1
    assert SecretVault(enable_detect_secrets=False).scrub(f"a\n{block}\nb") == f"a\n{SECRET}\nb"


def test_unterminated_pem_header_redacts_the_body_but_keeps_later_evidence() -> None:
    text = f"-----BEGIN PRIVATE KEY-----\n{_PEM_BODY}# evidence line 1\nresult: ok\n"
    assert StdlibSecretScrubber().scrub_text(text) == f"{SECRET}# evidence line 1\nresult: ok\n"


def test_unterminated_pem_header_does_not_swallow_text_up_to_a_later_block() -> None:
    block = f"-----BEGIN PRIVATE KEY-----\n{_PEM_BODY}-----END PRIVATE KEY-----"
    text = f'x -----BEGIN PRIVATE KEY-----\n{_PEM_BODY}{{"evidence": 1}}\n{block} tail'
    assert StdlibSecretScrubber().scrub_text(text) == f'x {SECRET}{{"evidence": 1}}\n{SECRET} tail'


def test_many_unterminated_pem_headers_scrub_in_linear_time() -> None:
    started = time.monotonic()
    out = StdlibSecretScrubber().scrub_text("-----BEGIN PRIVATE KEY-----{}" * 20_000)
    assert out == f"{SECRET}{{}}" * 20_000
    assert time.monotonic() - started < 10.0


@pytest.mark.property
@given(
    body=st.text(alphabet=_PEM_ALPHABET, max_size=200),
    tail=st.text(alphabet=_CONTEXT_ALPHABET, max_size=200),
)
def test_property_unterminated_pem_header_never_erases_text_after_the_body(
    body: str, tail: str
) -> None:
    text = f"-----BEGIN PRIVATE KEY-----{body}#{tail}"
    assert StdlibSecretScrubber().scrub_text(text) == f"{SECRET}#{tail}"


@pytest.mark.property
@given(
    before=st.text(alphabet=_CONTEXT_ALPHABET, max_size=100),
    body=st.text(alphabet=_PEM_ALPHABET, max_size=200),
    after=st.text(alphabet=_CONTEXT_ALPHABET, max_size=100),
)
def test_property_terminated_pem_block_is_removed_and_context_is_kept(
    before: str, body: str, after: str
) -> None:
    block = f"-----BEGIN RSA PRIVATE KEY-----{body}-----END RSA PRIVATE KEY-----"
    scrubber = StdlibSecretScrubber()
    scrubbed = scrubber.scrub_text(f"{before}#{block}#{after}")
    assert scrubbed == f"{before}#{SECRET}#{after}"
    assert scrubber.scrub_text(scrubbed) == scrubbed


# --- Hot-path descriptor, redaction floors, and strict-JSON scrubbing (R2-F07/F09/F11) --------


def _descriptor(**overrides: object) -> HotPathShimDescriptor:
    payload: dict[str, object] = dict.fromkeys(_required_descriptor_fields(), "fixture")
    return HotPathShimDescriptor.from_mapping(
        {**payload, "hook_hmac_key_hex": "ab" * 32, **overrides}
    )


def test_descriptor_is_immutable_comparable_and_hides_secrets_in_repr() -> None:
    secrets = {
        "secret_api_key_path": "/staged/api-key-fixture",
        "secret_env_path": "/staged/env-fixture",
        "otlp_bearer_token": "bearer-fixture-value",
    }
    desc = _descriptor(**secrets, injected_env={"A": "b"}, extra_argv=["--flag"])
    assert not hasattr(desc, "__dict__")
    for name in ("trial_id", "not_a_field"):
        with pytest.raises(AttributeError):
            setattr(desc, name, "other")
        with pytest.raises(AttributeError):
            delattr(desc, name)
    assert desc.trial_id == "fixture"
    shown = repr(desc)
    assert "trial_id='fixture'" in shown
    assert "ab" * 32 not in shown
    assert not any(value in shown for value in secrets.values())
    twin = _descriptor(**secrets, injected_env={"A": "b"}, extra_argv=["--flag"])
    assert desc == twin
    assert hash(desc) == hash(twin)
    assert copy.copy(desc) == desc
    assert desc != _descriptor(**secrets, injected_env={"A": "c"}, extra_argv=["--flag"])
    assert desc != object()


def test_every_descriptor_field_round_trips_by_name() -> None:
    wire_fields: dict[str, object] = {
        name: f"value-{name}" for name in HotPathShimDescriptor.__slots__
    }
    wire_fields.update(
        expected_binary_size=7,
        expected_binary_mtime_ns=9,
        extra_argv=["a", "b"],
        scrubbed_env_keys=["K_"],
        injected_env={"E": "1"},
        hook_stdout_acks={"Stop": "{}"},
    )
    desc = decode_descriptor_bytes(encode_json_bytes(wire_fields, force_stdlib=True))
    for name, value in wire_fields.items():
        actual = getattr(desc, name)
        if isinstance(value, list):
            assert actual == tuple(value), name
        elif isinstance(value, dict):
            assert dict(actual) == value, name
        else:
            assert actual == value, name


def test_have_msgspec_is_resolved_lazily_and_stays_exported() -> None:
    assert "HAVE_MSGSPEC" in shims.__all__
    assert isinstance(shims.HAVE_MSGSPEC, bool)
    assert shims.HAVE_MSGSPEC is wire.HAVE_MSGSPEC
    assert "HAVE_MSGSPEC" not in vars(shims)
    assert "HAVE_MSGSPEC" not in vars(wire)
    for module, missing in ((shims, "NOT_AN_EXPORT"), (wire, "NOT_AN_EXPORT")):
        with pytest.raises(AttributeError):
            getattr(module, missing)


def test_cleaner_floor_applies_to_ambient_values_only() -> None:
    short_declared = "zq7"
    desc = _descriptor(api_key_env_name="DECLARED_KEY", otlp_bearer_token=short_declared)
    env = {
        "SHORT_TOKEN": "1",
        "SEVEN_API_KEY": "abcdefg",
        "LONG_TOKEN": "ambient-secret-value",
        "DECLARED_KEY": "k9",
        "HOME": "/home/operator-name",
    }
    cleaner = _hot_io.cleaner_for(desc, env, extra=("x5",))
    assert {"zq7", "k9", "x5", "ambient-secret-value", "ab" * 32} == set(cleaner.exact_secrets)
    assert cleaner.scrub_text("trial-1 abcdefg zq7 k9 x5") == (
        f"trial-1 abcdefg {SECRET} {SECRET} {SECRET}"
    )


@pytest.mark.property
@given(
    ambient=st.text(alphabet="mnopqrstuvwxyz0123456789", min_size=1, max_size=40),
    declared=st.text(alphabet="mnopqrstuvwxyz0123456789", min_size=1, max_size=7),
)
def test_property_short_ambient_values_are_ignored_and_declared_secrets_always_redact(
    ambient: str, declared: str
) -> None:
    cleaner = _hot_io.cleaner_for(
        _descriptor(otlp_bearer_token=declared), {"AMBIENT_TOKEN": ambient}
    )
    assert declared in cleaner.exact_secrets
    kept = len(ambient) >= _hot_io.AMBIENT_SECRET_MIN_LEN or ambient == declared
    assert (ambient in cleaner.exact_secrets) is kept
    assert declared not in cleaner.scrub_text(f"<{declared}>")


_SURROGATE_TEXT = st.lists(
    st.one_of(st.characters(), st.sampled_from(["\ud800", "\udfff", "\udcff"])), max_size=12
).map("".join)
_JSON_TREES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | _SURROGATE_TEXT,
    lambda children: (
        st.lists(children, max_size=4) | st.dictionaries(_SURROGATE_TEXT, children, max_size=4)
    ),
    max_leaves=20,
)


@pytest.mark.property
@given(tree=_JSON_TREES)
def test_property_scrub_node_output_is_always_strict_utf8_json(tree: object) -> None:
    out = _hot_io.scrub_node(tree, StdlibSecretScrubber())
    encoded = json.dumps(out, allow_nan=False, ensure_ascii=False).encode("utf-8")
    assert json.loads(encoded) == out
    if isinstance(tree, dict):
        assert isinstance(out, dict)
        assert len(out) == len(tree)


@pytest.mark.property
@given(text=_SURROGATE_TEXT)
def test_property_clean_text_is_encodable_idempotent_and_identity_on_valid_text(
    text: str,
) -> None:
    cleaned = _hot_io.clean_text(text)
    assert cleaned.encode("utf-8").decode("utf-8") == cleaned
    assert _hot_io.clean_text(cleaned) == cleaned
    if not any("\ud800" <= ch <= "\udfff" for ch in text):
        assert cleaned == text


def test_scrub_node_maps_non_finite_floats_to_none_and_keeps_colliding_keys() -> None:
    raw: dict[str, object] = {
        "v": float("inf"),
        "w": [float("-inf"), float("nan"), 1.5],
        "k\ud800": "lone",
        "k\\ud800": "literal",
    }
    out = _hot_io.scrub_node(raw, StdlibSecretScrubber())
    assert out == {"v": None, "w": [None, None, 1.5], "k\\ud800_": "lone", "k\\ud800": "literal"}
