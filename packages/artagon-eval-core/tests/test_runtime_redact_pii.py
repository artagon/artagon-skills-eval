"""Reference-key parity, forced redaction, collision handling, and descriptor compatibility."""

from __future__ import annotations

from dataclasses import fields

import pytest
from hypothesis import given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.domain.primitives import RedactedStr
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shims.scrub import (
    REDACTED_PII_PLACEHOLDER as PII,
    REDACTED_PLACEHOLDER as SECRET,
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
    assert result["user.id"] == (
        PII,
        PII,
        True,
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


@pytest.mark.parametrize("force_stdlib", [True, False])
def test_effort_wire_round_trip(force_stdlib: bool) -> None:
    from dataclasses import MISSING

    payload: dict[str, object] = {
        f.name: "fixture"
        for f in fields(HotPathShimDescriptor)
        if f.default is MISSING and f.default_factory is MISSING
    }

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
