"""Concrete `HmacCustodyPort`: 0600 HMAC keys, provenance tags, and the flock holdout ledger."""

from __future__ import annotations

import hmac
import os
import secrets
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final, Literal

from expression import Error, Ok
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    CampaignId,
    HmacKeyId,
    PositiveInt,
    Sha256Hex,
    SkillId,
    TaskId,
    TaskSplit,
    parse_hmac_key_id,
)
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap
from artagon_eval_core.ports.effects import (
    FilesystemPort,
    HmacCustodyPort,
    HoldoutLedgerUpdate,
    ProvenanceTag,
)
from artagon_eval_core.runtime.jcs import jcs_bytes
from artagon_eval_core.shell.custody_fs import tamper

__all__ = ["HOLDOUT_LEDGER_NAME", "PosixHmacCustodyPort", "default_custody_dir"]

HOLDOUT_LEDGER_NAME: Final[str] = "holdout_ledger.json"
_LEDGER_KEY_ID: Final[HmacKeyId] = HmacKeyId("holdout-ledger")
_KEY_BYTES: Final[int] = 32
_MAX_LEDGER_BYTES: Final[int] = 4_194_304


class _LedgerDoc(FrozenModel):
    schema_version: Literal["harness-eval-holdout-ledger/v1"] = "harness-eval-holdout-ledger/v1"
    entries: PersistentMap[str, PositiveInt]
    tag: Sha256Hex


def default_custody_dir(env: Mapping[str, str]) -> EvalResult[Path]:
    """`$XDG_STATE_HOME/artagon/harness-eval`, else `$HOME/.local/state/artagon/harness-eval`."""
    state, home = env.get("XDG_STATE_HOME", ""), env.get("HOME", "")
    base = Path(state) if state else Path(home) / ".local" / "state"
    if not base.is_absolute():
        return Error(tamper("custody_dir_unresolved"))
    return Ok(base / "artagon" / "harness-eval")


def _decode_key(raw: bytes) -> EvalResult[bytes]:
    try:
        key = bytes.fromhex(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return Error(tamper("invalid_hmac_key"))
    return Ok(key) if len(key) == _KEY_BYTES else Error(tamper("invalid_hmac_key"))


def _private_regular(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    owner_only = stat.S_IMODE(info.st_mode) & 0o177 == 0
    return stat.S_ISREG(info.st_mode) and owner_only and info.st_uid == os.geteuid()


type _Entries = HashTrieMap[str, int]
type _ReceiptFactory = Callable[[int, bool], HoldoutLedgerUpdate]


def _ledger_body(entries: _Entries) -> EvalResult[bytes]:
    payload: HashTrieMap[str, JsonValue] = HashTrieMap(
        {name: count for name, count in entries.items()}
    )
    return jcs_bytes(payload)


def _provenance_body(task_id: TaskId, split: TaskSplit, payload_sha256: str) -> bytes:
    return f"ahe-provenance/v1\0{task_id}\0{split}\0{payload_sha256}".encode()


class PosixHmacCustodyPort(HmacCustodyPort):
    """Custody state under one private 0700 directory; every write is atomic and 0600."""

    def __init__(self, fs: FilesystemPort, *, state_dir: Path) -> None:
        self._fs = fs
        self._dir = state_dir
        self._keys_dir = state_dir / "hmac-keys"
        self._ledger = state_dir / HOLDOUT_LEDGER_NAME
        self._lock = state_dir / "custody.lock"

    def _key_path(self, key_id: str) -> EvalResult[Path]:
        try:
            return Ok(self._keys_dir / f"{parse_hmac_key_id(key_id)}.key")
        except ValueError:
            return Error(tamper("invalid_hmac_key_id"))

    def _prepare(self) -> EvalResult[Path]:
        return self._fs.create_private_dir_0700(self._dir).bind(
            lambda _: self._fs.create_private_dir_0700(self._keys_dir)
        )

    def _ensure_key(self, key_id: HmacKeyId) -> EvalResult[HmacKeyId]:
        """Create the key once; an existing key is kept so earlier tags stay verifiable."""

        def create(path: Path) -> EvalResult[HmacKeyId]:
            if os.path.lexists(path):
                return Ok(key_id)
            material = secrets.token_hex(_KEY_BYTES).encode("ascii")
            return self._fs.atomic_write_0600(path, material).map(lambda _: key_id)

        return self._key_path(key_id).bind(create)

    def _load_key(self, key_id: HmacKeyId) -> EvalResult[bytes]:
        def read(path: Path) -> EvalResult[bytes]:
            if not os.path.lexists(path):
                return Error(tamper("unknown_hmac_key"))
            if not _private_regular(path):
                return Error(tamper("hmac_key_permissions"))
            return self._fs.read_regular_bytes(path, max_bytes=256).bind(_decode_key)

        return self._key_path(key_id).bind(read)

    def mint_campaign_key(self, campaign_id: CampaignId) -> EvalResult[HmacKeyId]:
        prepared = self._prepare()
        if isinstance(prepared, Error):
            return Error(prepared.error)
        with self._fs.exclusive_lock(self._lock) as locked:
            return locked.bind(lambda _: self._ensure_key(HmacKeyId(campaign_id)))

    def sign_canonical_payload(
        self, key_id: HmacKeyId, canonical_bytes: bytes
    ) -> EvalResult[Sha256Hex]:
        return self._load_key(key_id).map(
            lambda key: hmac.digest(key, canonical_bytes, "sha256").hex()
        )

    def verify_canonical_payload(
        self, key_id: HmacKeyId, canonical_bytes: bytes, expected_tag: Sha256Hex
    ) -> EvalResult[None]:
        def compare(tag: str) -> EvalResult[None]:
            if hmac.compare_digest(tag.encode(), expected_tag.encode()):
                return Ok(None)
            return Error(tamper("invalid_hmac_tag"))

        return self.sign_canonical_payload(key_id, canonical_bytes).bind(compare)

    def sign_provenance(
        self, key_id: HmacKeyId, *, task_id: TaskId, split: TaskSplit, payload_sha256: Sha256Hex
    ) -> EvalResult[ProvenanceTag]:
        body = _provenance_body(task_id, split, payload_sha256)
        return self.sign_canonical_payload(key_id, body).map(
            lambda tag: ProvenanceTag(
                task_id=task_id,
                split=split,
                payload_sha256=payload_sha256,
                hmac_tag=tag,
                header_line=f"[ahe_provenance task_id={task_id} split={split} tag={tag}]",
            )
        )

    def verify_provenance(
        self,
        key_id: HmacKeyId,
        *,
        header_line: str,
        task_id: TaskId,
        split: TaskSplit,
        payload_sha256: Sha256Hex,
        allow_test: bool = False,
    ) -> EvalResult[ProvenanceTag]:
        if split == "test" and not allow_test:
            return Error(tamper("holdout_rejected"))

        def compare(expected: ProvenanceTag) -> EvalResult[ProvenanceTag]:
            if hmac.compare_digest(expected.header_line.encode(), header_line.encode()):
                return Ok(expected)
            return Error(tamper("invalid_provenance_header"))

        signed = self.sign_provenance(
            key_id, task_id=task_id, split=split, payload_sha256=payload_sha256
        )
        return signed.bind(compare)

    def _ledger_tag(self, entries: _Entries) -> EvalResult[Sha256Hex]:
        return _ledger_body(entries).bind(
            lambda body: self.sign_canonical_payload(_LEDGER_KEY_ID, body)
        )

    def _parse_ledger(self, text: str) -> EvalResult[_Entries]:
        try:
            doc = _LedgerDoc.model_validate_json(text)
        except ValidationError:
            return Error(tamper("holdout_ledger_invalid"))
        entries: _Entries = doc.entries
        return (
            _ledger_body(entries)
            .bind(lambda body: self.verify_canonical_payload(_LEDGER_KEY_ID, body, doc.tag))
            .map(lambda _: entries)
        )

    def _read_ledger(self) -> EvalResult[_Entries]:
        """A ledger key without a ledger file means the ledger was removed: fail closed."""
        if not os.path.lexists(self._ledger):
            key_path = self._key_path(_LEDGER_KEY_ID)
            key_exists = key_path.map(lambda path: os.path.lexists(path)).default_value(True)
            empty: _Entries = HashTrieMap()
            return Error(tamper("holdout_ledger_missing")) if key_exists else Ok(empty)
        return self._fs.read_regular_utf8(self._ledger, max_bytes=_MAX_LEDGER_BYTES).bind(
            self._parse_ledger
        )

    def _write_ledger(self, entries: _Entries) -> EvalResult[None]:
        def write(tag: Sha256Hex) -> EvalResult[None]:
            doc = _LedgerDoc(entries=entries, tag=tag)
            return self._fs.atomic_write_0600(self._ledger, doc.model_dump_json().encode())

        return (
            self._ensure_key(_LEDGER_KEY_ID).bind(lambda _: self._ledger_tag(entries)).bind(write)
        )

    def _advance(
        self, pair: str, receipt_of: _ReceiptFactory, *, allow_reuse: bool, cap: int
    ) -> EvalResult[HoldoutLedgerUpdate]:
        def step(entries: _Entries) -> EvalResult[HoldoutLedgerUpdate]:
            count = entries.get(pair, 0)
            reset = count >= cap
            if reset and not allow_reuse:
                return Error(tamper("holdout_limit"))
            receipt = receipt_of(1 if reset else count + 1, reset)
            updated = entries.insert(pair, receipt.new_eval_count)
            return self._write_ledger(updated).map(lambda _: receipt)

        return self._read_ledger().bind(step)

    def increment_holdout_ledger(
        self,
        *,
        skill_id: SkillId,
        test_digest: Sha256Hex,
        allow_holdout_reuse: bool,
        max_calls_before_reuse: PositiveInt = 3,
    ) -> EvalResult[HoldoutLedgerUpdate]:
        """Count one holdout evaluation; the call past the cap fails closed (exit 5)."""
        if max_calls_before_reuse < 1:
            return Error(tamper("invalid_holdout_cap"))

        def receipt_of(count: int, reset: bool) -> HoldoutLedgerUpdate:
            return HoldoutLedgerUpdate(
                skill_id=skill_id,
                test_digest=test_digest,
                new_eval_count=count,
                ledger_reset_by_operator=reset,
            )

        prepared = self._prepare()
        if isinstance(prepared, Error):
            return Error(prepared.error)
        with self._fs.exclusive_lock(self._lock) as locked:
            return locked.bind(
                lambda _: self._advance(
                    f"{skill_id}:{test_digest}",
                    receipt_of,
                    allow_reuse=allow_holdout_reuse,
                    cap=max_calls_before_reuse,
                )
            )
