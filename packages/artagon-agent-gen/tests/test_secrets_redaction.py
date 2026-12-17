"""RedactedStr capability seal, SecretVault scrubbing, redaction processor, and stderr leak tests."""

from __future__ import annotations

import json
from collections.abc import Iterator
from itertools import zip_longest
from typing import Final

import pytest
import structlog
from hypothesis import given, strategies as st
from pydantic import BaseModel, ValidationError

from artagon_agent_gen.cli.output import configure_stderr_logging, get_stderr_logger
from artagon_agent_gen.domain.collections import JsonValue, pmap_from, thaw_json_value
from artagon_agent_gen.domain.security.redaction import REDACTED_PLACEHOLDER
from artagon_agent_gen.domain.vault import (
    RedactedStr,
    SecretVault,
    make_redaction_processor,
    static_redacted_literal,
)

SENTINEL: Final[str] = "SENTINEL_9f3c_supersecretvalue"
OPENAI_TOKEN: Final[str] = "sk-proj-abcdefghijklmnop1234"
GITHUB_TOKEN: Final[str] = "ghp_abcdefghijklmnopqrstuvwx"
AWS_KEY: Final[str] = "AKIAABCDEFGHIJKLMNOP"
KEY_ONLY: Final[str] = "KEYONLY_7d1e_hidden"


class _Message(BaseModel):
    text: RedactedStr


class _LeakyObject:
    def __str__(self) -> str:
        return f"leaky {SENTINEL}"


@pytest.fixture
def reset_structlog() -> Iterator[None]:
    yield
    structlog.reset_defaults()


def _vault() -> SecretVault:
    return SecretVault().register(SENTINEL).register(KEY_ONLY)


def test_redacted_str_constructor_rejects_missing_capability() -> None:
    with pytest.raises(TypeError, match="capability-sealed"):
        _ = RedactedStr("plain", _cap=object())
    with pytest.raises(TypeError, match="capability-sealed"):
        _ = RedactedStr("plain", _cap=None)


def test_pydantic_field_rejects_raw_str_and_accepts_minted_value() -> None:
    with pytest.raises(ValidationError):
        _ = _Message.model_validate({"text": "raw string"})
    message = _Message(text=_vault().scrub(f"hello {SENTINEL}"))
    dumped = message.model_dump()
    assert dumped == {"text": f"hello {REDACTED_PLACEHOLDER}"}
    assert type(dumped["text"]) is str
    assert json.loads(message.model_dump_json()) == {"text": f"hello {REDACTED_PLACEHOLDER}"}
    assert message.model_copy(deep=True).text == message.text


def test_static_redacted_literal_mints_constant_message() -> None:
    literal = static_redacted_literal("operation completed")
    assert isinstance(literal, RedactedStr)
    assert literal == "operation completed"
    assert _Message(text=literal).text == "operation completed"


def test_vault_scrubs_registered_secrets_and_known_token_patterns() -> None:
    vault = SecretVault().register(SENTINEL).register("abc")
    text = f"x {SENTINEL} {OPENAI_TOKEN} {GITHUB_TOKEN} {AWS_KEY} abc"
    out = vault.scrub(text)
    assert isinstance(out, RedactedStr)
    for leaked in (SENTINEL, OPENAI_TOKEN, GITHUB_TOKEN, AWS_KEY):
        assert leaked not in out
    assert out.endswith(" abc")
    assert vault.secret_count == 1


def test_vault_replaces_longest_secret_first() -> None:
    vault = SecretVault().register("secretvalue").register("secretvalue_long_extension")
    assert vault.scrub("a secretvalue_long_extension b") == f"a {REDACTED_PLACEHOLDER} b"


def test_vault_is_immutable_and_repr_hides_secrets() -> None:
    empty = SecretVault()
    vault = empty.register(SENTINEL)
    assert empty.secret_count == 0
    assert SENTINEL not in repr(vault)
    assert "1 secret" in repr(vault)
    with pytest.raises(AttributeError, match="immutable"):
        vault.__setattr__("_secrets", ())
    assert SecretVault().register("dact").secret_count == 0


def test_scrub_json_scrubs_keys_tuples_maps_and_sensitive_keys() -> None:
    value: JsonValue = pmap_from(
        {
            SENTINEL: ("secret-named key masks value",),
            "nested": pmap_from({KEY_ONLY: ("x", SENTINEL, 1, True, None), "k": f"a {SENTINEL}"}),
            "api_token": "plainvalue",
        }
    )
    assert thaw_json_value(_vault().scrub_json(value)) == {
        REDACTED_PLACEHOLDER: REDACTED_PLACEHOLDER,
        "api_token": REDACTED_PLACEHOLDER,
        "nested": {
            REDACTED_PLACEHOLDER: ["x", REDACTED_PLACEHOLDER, 1, True, None],
            "k": f"a {REDACTED_PLACEHOLDER}",
        },
    }


def test_processor_scrubs_nested_dicts_lists_tuples_keys_and_objects() -> None:
    processor = make_redaction_processor(_vault())
    out = processor(
        None,
        "info",
        {
            "event": f"login {SENTINEL}",
            KEY_ONLY: "key-leak",
            "items": [SENTINEL, (SENTINEL, 2)],
            "meta": {"inner": {SENTINEL: [f"x{SENTINEL}", OPENAI_TOKEN]}},
            "password": "hunter2-value",
            "obj": _LeakyObject(),
            "count": 3,
        },
    )
    assert SENTINEL not in repr(out)
    assert OPENAI_TOKEN not in repr(out)
    assert out["event"] == f"login {REDACTED_PLACEHOLDER}"
    assert out[REDACTED_PLACEHOLDER] == "key-leak"
    assert out["items"] == [REDACTED_PLACEHOLDER, (REDACTED_PLACEHOLDER, 2)]
    assert out["password"] == REDACTED_PLACEHOLDER
    assert out["obj"] == f"leaky {REDACTED_PLACEHOLDER}"
    assert out["count"] == 3


@pytest.mark.usefixtures("reset_structlog")
def test_configure_stderr_logging_never_leaks_sentinel(capsys: pytest.CaptureFixture[str]) -> None:
    configure_stderr_logging(_vault())
    logger = structlog.get_logger("secrets-test")
    logger.info(
        f"auth with {SENTINEL}",
        detail=SENTINEL,
        nested={"k": [SENTINEL, (SENTINEL,)]},
        **{SENTINEL: "as-key"},
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert SENTINEL not in captured.err
    assert REDACTED_PLACEHOLDER in captured.err
    assert json.loads(captured.err)["detail"] == REDACTED_PLACEHOLDER


@pytest.mark.usefixtures("reset_structlog")
def test_default_stderr_logger_still_scrubs_known_patterns(
    capsys: pytest.CaptureFixture[str],
) -> None:
    get_stderr_logger().info("calling api", header=f"Bearer {OPENAI_TOKEN}")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert OPENAI_TOKEN not in captured.err
    assert json.loads(captured.err)["event"] == "calling api"


_SECRET_ST = st.text(min_size=4, max_size=24).filter(lambda s: s not in REDACTED_PLACEHOLDER)


@given(
    secrets=st.lists(_SECRET_ST, min_size=1, max_size=4),
    filler=st.lists(st.text(max_size=12), max_size=6),
)
def test_scrub_output_never_contains_registered_secret(
    secrets: list[str],
    filler: list[str],
) -> None:
    vault = SecretVault()
    for secret in secrets:
        vault = vault.register(secret)
    text = "".join(a + b for a, b in zip_longest(filler, secrets, fillvalue=""))
    out = vault.scrub(text)
    assert not [secret for secret in secrets if secret in out]
