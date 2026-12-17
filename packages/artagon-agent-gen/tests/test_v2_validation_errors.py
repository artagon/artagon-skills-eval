"""Exhaustive canary leak tests for public_validation_errors and secret redaction."""

from __future__ import annotations

import json
from typing import Annotated

import pytest
from pydantic import AfterValidator, AliasChoices, Field, ValidationError

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import McpHeaderName
from artagon_agent_gen.domain.security.redaction import (
    REDACTED_PLACEHOLDER,
    is_sensitive_key,
    redact_args,
    redact_header_value,
    redact_mcp_payload,
    redact_url,
    unified_redacted_diff,
    unified_redacted_payload_diff,
)
from artagon_agent_gen.domain.security.secrets import McpSecretOrRef
from artagon_agent_gen.domain.validation_errors import (
    public_validation_errors,
    validation_error_details,
)


def _leaky_synthetic_validator(value: str) -> str:
    if value != "ok":
        # Deliberately embeds raw input to prove public_validation_errors NEVER echoes err["msg"]!
        raise ValueError(f"Rejected raw secret value={value!r}")
    return value


type _LeakyCustomStr = Annotated[str, AfterValidator(_leaky_synthetic_validator)]


class _AuditPayload(FrozenBase):
    url: str = Field(min_length=5)
    command: str = Field(min_length=2)
    secret: McpSecretOrRef
    headers: PersistentMap[McpHeaderName, McpSecretOrRef] = Field(default_factory=pmap_empty)
    raw_dict: PersistentMap[str, _LeakyCustomStr] = Field(default_factory=pmap_empty)
    int_map: PersistentMap[int, str] = Field(default_factory=pmap_empty)
    items: tuple[McpSecretOrRef, ...] = ()
    pair: tuple[int, str] = (1, "ok")
    aliased_code: int = Field(default=1, validation_alias=AliasChoices("aliasedCode", "altCode"))
    untagged: int | str = 1
    custom_note: _LeakyCustomStr = "ok"


def _assert_clean_projection(
    exc: ValidationError,
    canaries: tuple[str, ...],
) -> list[dict[str, object]]:
    projected = public_validation_errors(exc, _AuditPayload)
    for item in projected:
        assert set(item.keys()) == {"loc", "type", "reason"}
    rendered = json.dumps(projected, sort_keys=True)
    for canary in canaries:
        assert canary not in rendered

    # Also verify DomainError.to_dict() serialization never leaks any canary
    domain_err = DomainError(
        "Validation failed",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
        details=validation_error_details(exc, _AuditPayload),
    )
    domain_json = json.dumps(domain_err.to_dict(), sort_keys=True)
    for canary in canaries:
        assert canary not in domain_json
    return projected


def test_union_tag_invalid_and_not_found_never_leak_canary() -> None:
    tag_canary = "CANARY_SECRET_TAG_998877"
    with pytest.raises(ValidationError) as exc_invalid:
        _AuditPayload.model_validate(
            {
                "url": "https://example.com",
                "command": "uvx",
                "secret": {"kind": tag_canary},
            }
        )
    projected = _assert_clean_projection(exc_invalid.value, (tag_canary,))
    assert projected == [
        {"loc": ["secret"], "type": "union_tag_invalid", "reason": "invalid_variant_tag"}
    ]

    with pytest.raises(ValidationError) as exc_missing:
        _AuditPayload.model_validate(
            {
                "url": "https://example.com",
                "command": "uvx",
                "secret": {"env_var": "MY_SECRET_ENV"},
            }
        )
    projected_missing = _assert_clean_projection(exc_missing.value, ("MY_SECRET_ENV",))
    assert projected_missing == [
        {"loc": ["secret"], "type": "union_tag_not_found", "reason": "missing_variant_tag"}
    ]


def test_map_keys_always_masked_even_when_named_url_or_command() -> None:
    secret_key = "CANARY_MAP_KEY_SECRET"
    val_canary = "CANARY_MAP_VAL_SECRET"
    int_key_canary = 987654321012345

    with pytest.raises(ValidationError) as exc_info:
        _AuditPayload.model_validate(
            {
                "url": "https://example.com",
                "command": "uvx",
                "secret": {"kind": "env_ref", "env_var": "GOOD_ENV"},
                "headers": {
                    # Keys matching model field names MUST still mask as "<key>" [OPUS-7]!
                    "url": {"kind": "env_ref", "env_var": "123_INVALID"},
                    "command": {"kind": "literal_secret", "value": ""},
                    # Invalid header key (contains space) MUST mask as "<key>" without leaking!
                    f"bad {secret_key}": {"kind": "env_ref", "env_var": "GOOD_ENV"},
                },
                "raw_dict": {
                    "url": val_canary,
                    "command": val_canary,
                },
                "int_map": {int_key_canary: 12345},
            }
        )
    projected = _assert_clean_projection(
        exc_info.value,
        (secret_key, val_canary, str(int_key_canary), "123_INVALID"),
    )
    locs = [item["loc"] for item in projected]
    assert ["headers", "<key>", "env_ref", "env_var"] in locs
    assert ["headers", "<key>", "literal_secret", "value"] in locs
    assert ["headers", "<key>"] in locs
    assert ["raw_dict", "<key>"] in locs
    assert ["int_map", "<key>"] in locs
    # Confirm neither "url" nor "command" leaked after "headers" or "raw_dict"!
    for loc in locs:
        if isinstance(loc, list) and loc and loc[0] in ("headers", "raw_dict"):
            assert "url" not in loc[1:]
            assert "command" not in loc[1:]


def test_extra_forbidden_sequence_indices_untagged_union_and_custom_value_error() -> None:
    extra_root = "CANARY_EXTRA_ROOT_KEY"
    extra_nested = "CANARY_EXTRA_NESTED_KEY"
    custom_canary = "CANARY_CUSTOM_VALIDATOR_SECRET"
    short_secret = ""

    with pytest.raises(ValidationError) as exc_info:
        _AuditPayload.model_validate(
            {
                "url": "https://example.com",
                "command": "uvx",
                "secret": {
                    "kind": "env_ref",
                    "env_var": "OK_VAR",
                    extra_nested: "boom",
                },
                "items": [{"kind": "literal_secret", "value": short_secret}],
                "pair": (1, 999),
                "altCode": "not-an-int",
                "untagged": ["not-int-or-str"],
                "custom_note": custom_canary,
                extra_root: 1,
            }
        )
    projected = _assert_clean_projection(
        exc_info.value,
        (extra_root, extra_nested, custom_canary),
    )
    locs = [item["loc"] for item in projected]
    assert ["<extra>"] in locs
    assert ["secret", "env_ref", "<extra>"] in locs
    assert ["items", 0, "literal_secret", "value"] in locs
    assert ["pair", 1] in locs
    assert ["aliased_code"] in locs
    assert ["untagged", "<variant>"] in locs
    assert ["custom_note"] in locs


def test_redaction_covers_env_headers_args_urls_and_unified_diffs() -> None:
    assert is_sensitive_key("env") is True
    assert is_sensitive_key("headers") is True
    assert is_sensitive_key("http_headers") is True
    assert is_sensitive_key("bearerTokenEnvVar") is True
    assert is_sensitive_key("command") is False
    assert redact_header_value("Authorization", "Bearer tok_123") == REDACTED_PLACEHOLDER

    assert (
        redact_url("https://alice:CANARY_PASS@api.example.com/mcp?api_key=CANARY_Q&mode=1#CANARY_F")
        == "https://<redacted>@api.example.com/mcp?api_key=<redacted>&mode=<redacted>#<redacted>"
    )

    redacted_args = redact_args(
        [
            "serve",
            "--token=CANARY_TOK_EQ",
            "--api-key",
            "CANARY_API_NEXT",
            "--header",
            "Authorization: Bearer CANARY_HDR_TOK",
            "-H=X-Api-Key: CANARY_SHORT_H",
            "Authorization: Basic CANARY_INLINE_HDR",
            "--endpoint=https://u:CANARY_URL_P@host.example.com/v1?secret=CANARY_URL_Q",
            "--verbose",
        ]
    )
    joined_args = " ".join(redacted_args)
    for canary in (
        "CANARY_TOK_EQ",
        "CANARY_API_NEXT",
        "CANARY_HDR_TOK",
        "CANARY_SHORT_H",
        "CANARY_INLINE_HDR",
        "CANARY_URL_P",
        "CANARY_URL_Q",
    ):
        assert canary not in joined_args
    assert redacted_args[0] == "serve"
    assert redacted_args[-1] == "--verbose"
    assert redacted_args[1] == "--token=<redacted>"
    assert redacted_args[2:4] == ("--api-key", "<redacted>")
    assert redacted_args[5] == "Authorization: <redacted>"
    assert redact_args(["--header=raw-secret-without-colon"]) == ("--header=<redacted>",)
    assert redact_mcp_payload({"args": [123, "Bearer CANARY_MIXED"], "count": 3}) == {
        "args": [123, "<redacted>"],
        "count": 3,
    }

    existing_payload: dict[str, object] = {
        "mcpServers": {
            "demo": {
                "command": "uvx",
                "args": ["--token=CANARY_OLD_ARG", "--api-key", "CANARY_OLD_KEY"],
                "env": {"OPENAI_API_KEY": "CANARY_OLD_ENV"},
                "http_headers": {"Authorization": "Bearer CANARY_OLD_HDR"},
                "headers": [{"name": "X-Api-Key", "value": "CANARY_OLD_LIST_HDR"}],
                "url": "https://user:CANARY_OLD_PASS@example.com/mcp?key=CANARY_OLD_Q",
                "token_obj": {"kind": "literal_secret", "value": "CANARY_LITERAL_OBJ"},
            }
        }
    }
    expected_payload: dict[str, object] = {
        "mcpServers": {
            "demo": {
                "command": "uvx",
                "args": ["--token=CANARY_NEW_ARG", "--api-key", "CANARY_NEW_KEY", "--fast"],
                "env": {"OPENAI_API_KEY": "CANARY_NEW_ENV"},
                "http_headers": {"Authorization": "Bearer CANARY_NEW_HDR"},
                "headers": [{"name": "X-Api-Key", "value": "CANARY_NEW_LIST_HDR"}],
                "url": "https://user:CANARY_NEW_PASS@example.com/mcp?key=CANARY_NEW_Q",
                "token_obj": {"kind": "literal_secret", "value": "CANARY_NEW_LITERAL"},
            }
        }
    }
    redacted_obj = redact_mcp_payload(existing_payload)
    redacted_json = json.dumps(redacted_obj, sort_keys=True)
    assert "CANARY_" not in redacted_json

    payload_diff = unified_redacted_payload_diff(existing_payload, expected_payload)
    assert "CANARY_" not in payload_diff
    assert '+        "--fast"' in payload_diff

    text_diff = unified_redacted_diff(
        "url = https://u:CANARY_T1@example.com?token=CANARY_T2\nAuthorization: Bearer CANARY_T3\n",
        "url = https://u:CANARY_T4@example.com?token=CANARY_T5\nAuthorization: Bearer CANARY_T6\nextra = 1\n",
        is_secret_bearing=True,
    )
    assert "CANARY_" not in text_diff
    assert "+extra = 1" in text_diff
