"""Authenticated gate outcomes for promotion across CLI invocations."""

from __future__ import annotations

from hashlib import sha256

from expression import Error

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.outcome import GateVerdict
from artagon_eval_core.domain.primitives import (
    CampaignId,
    ConfinedScratchPath,
    HmacKeyId,
    PositiveInt,
    RelativeRepoPath,
    SafeId,
    Sha256Hex,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort, HmacCustodyPort
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_skills.workflows.support import read_model, write_model


class GateRecord(FrozenModel):
    run_id: SafeId
    skill_path: RelativeRepoPath
    candidate_path: RelativeRepoPath
    test_digest: Sha256Hex
    holdout_count: PositiveInt
    verdict: GateVerdict


class _SignedGate(FrozenModel):
    gate: GateRecord
    tag: Sha256Hex


def _key(run: ConfinedScratchPath) -> str:
    return "skill-eval-gate-" + sha256(str(run.path).encode()).hexdigest()


def _body(gate: GateRecord) -> bytes:
    return b"skill-eval-gate/v1\0" + gate.model_dump_json().encode()


def record_gate(
    fs: FilesystemPort, custody: HmacCustodyPort, run: ConfinedScratchPath, gate: GateRecord
) -> EvalResult[GateRecord]:
    return (
        custody.mint_campaign_key(CampaignId(_key(run)))
        .bind(lambda key: custody.sign_canonical_payload(key, _body(gate)))
        .bind(lambda tag: write_model(fs, run.path / "gate.json", _SignedGate(gate=gate, tag=tag)))
        .map(lambda _: gate)
    )


def _verified(
    custody: HmacCustodyPort, run: ConfinedScratchPath, signed: _SignedGate
) -> EvalResult[GateRecord]:
    if signed.gate.run_id != run.run_id:
        return Error(tamper("gate_campaign_mismatch"))
    return custody.verify_canonical_payload(
        HmacKeyId(_key(run)), _body(signed.gate), signed.tag
    ).map(lambda _: signed.gate)


def read_gate(
    fs: FilesystemPort, custody: HmacCustodyPort, run: ConfinedScratchPath
) -> EvalResult[GateRecord]:
    return read_model(fs, run.path / "gate.json", _SignedGate).bind(
        lambda signed: _verified(custody, run, signed)
    )
