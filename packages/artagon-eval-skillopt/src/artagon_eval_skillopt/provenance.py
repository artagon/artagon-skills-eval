"""Body-bound `[ahe_provenance ...]` HMAC headers for fenced trajectory blocks.

The HMAC binds the task id, the split, and the SHA-256 of the exact fenced block bytes.
A reflection prompt is accepted only when every fenced block carries a valid header.
"""

from __future__ import annotations

import re
from typing import Final, Literal

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    SAFE_ID_PATTERN,
    HmacKeyId,
    PositiveInt,
    TaskSplit,
    parse_task_id,
    static_redacted_literal,
)
from artagon_eval_core.ports.effects import HmacCustodyPort, ProvenanceTag
from artagon_eval_skillopt._common import sha256_text, tamper, traverse
from artagon_eval_skillopt.asi import (
    CLOSE_TAG,
    MAX_TRAJECTORY_BYTES,
    OPEN_TAG,
    has_structural_token,
)

_SIGNED_BLOCK_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?P<header>\[ahe_provenance task_id=(?P<task_id>[^\s=\]]+) split=(?P<split>[^\s=\]]+)"
    r" tag=[0-9a-f]{64}\])\n(?P<block>"
    + re.escape(OPEN_TAG)
    + r"\n.*?\n"
    + re.escape(CLOSE_TAG)
    + r")$",
    re.DOTALL | re.MULTILINE,
)


def _rejected[T](reason_code: str) -> EvalResult[T]:
    return Error(
        tamper(
            reason_code,
            static_redacted_literal("Trajectory provenance header was refused"),
        )
    )


def sign_block(
    custody: HmacCustodyPort,
    key_id: HmacKeyId,
    *,
    task_id: str,
    split: Literal["train", "val"],
    block: str,
) -> EvalResult[ProvenanceTag]:
    """Sign one fenced block. The split type makes a holdout signature unrepresentable."""
    return custody.sign_provenance(
        key_id, task_id=parse_task_id(task_id), split=split, payload_sha256=sha256_text(block)
    )


def _header_split(raw: str) -> EvalResult[TaskSplit]:
    match raw:
        case "train":
            return Ok("train")
        case "val":
            return Ok("val")
        case "test":
            return Ok("test")
        case _:
            return _rejected("provenance_malformed")


def _verify_match(
    custody: HmacCustodyPort, key_id: HmacKeyId, found: re.Match[str]
) -> EvalResult[ProvenanceTag]:
    task_id = found.group("task_id")
    block = found.group("block")
    if re.fullmatch(SAFE_ID_PATTERN, task_id) is None or not _valid_block(block):
        return _rejected("provenance_malformed")
    refused: EvalResult[ProvenanceTag] = _rejected("provenance_rejected")
    return _header_split(found.group("split")).bind(
        lambda split: custody.verify_provenance(
            key_id,
            header_line=found.group("header"),
            task_id=parse_task_id(task_id),
            split=split,
            payload_sha256=sha256_text(block),
            allow_test=False,
        ).or_else(refused)
    )


def _valid_block(block: str) -> bool:
    try:
        size = len(block.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    body = block[len(OPEN_TAG) : -len(CLOSE_TAG)]
    return size <= MAX_TRAJECTORY_BYTES and "\0" not in body and not has_structural_token(body)


def verify_prompt_provenance(
    custody: HmacCustodyPort, key_id: HmacKeyId, text: str
) -> EvalResult[PositiveInt]:
    """Verify every signed block in a prompt and return how many blocks were verified.

    A prompt with no block, an unsigned or malformed block, a tampered body, or a
    `test` split header fails closed with `IsolationTamperError` (exit 5).
    """
    matches = tuple(_SIGNED_BLOCK_RE.finditer(text))
    if not matches:
        return _rejected("provenance_missing")
    residue = _SIGNED_BLOCK_RE.sub("", text)
    if has_structural_token(residue):
        return _rejected("provenance_malformed")
    return traverse(matches, lambda found: _verify_match(custody, key_id, found)).map(len)
