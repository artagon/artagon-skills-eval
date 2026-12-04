"""Curated datasets leave custody only after split, signature and scrub checks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest
from expression import Error, Ok
from hypothesis import given, strategies as st
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, SplitDataError, map_error_to_exit_code
from artagon_eval_core.domain.primitives import HmacKeyId, RedactedStr, parse_campaign_id
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps, ExportEndpointPolicy
from artagon_eval_core.ports.fakes import FakePortsBundle, make_fake_runtime_deps
from artagon_eval_core.runtime.curation import CuratedRecord, CurationBatch, sign_curation_record
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_observability import (
    _phoenix_dataset as phoenix_dataset,
    mlflow_sink,
    phoenix_sink,
)


def _setup() -> tuple[FakePortsBundle, AdapterRuntimeDeps, HmacKeyId]:
    ports = make_fake_runtime_deps()
    vault = SecretVault()
    vault.register_exact_secrets(("sample-sensitive-value",))
    deps = AdapterRuntimeDeps(
        ports.subprocess, ports.fs, ports.keyring, ports.custody, ports.clock, vault
    )
    key = deps.custody.mint_campaign_key(parse_campaign_id("campaign"))
    assert isinstance(key, Ok)
    return ports, deps, key.ok


def _record(deps: AdapterRuntimeDeps, key: HmacKeyId, split: str) -> CuratedRecord:
    payload: HashTrieMap[str, JsonValue] = HashTrieMap(
        {"prompt": "sample-sensitive-value", "expected_output": "approved answer"}
    )
    result = sign_curation_record(
        deps.custody,
        key,
        task_id="task",
        split=split,
        payload=payload,
    )
    assert isinstance(result, Ok)
    return result.ok


@pytest.mark.parametrize("sink", [phoenix_sink, mlflow_sink])
def test_curated_artifact_contains_only_verified_scrubbed_rows(
    sink: object, tmp_path: Path
) -> None:
    ports, deps, key = _setup()
    root = ports.fs.confine_scratch_dir(tmp_path, "scratch/skill-eval/campaign")
    assert isinstance(root, Ok)
    export = (
        phoenix_sink.export_curated_dataset
        if sink is phoenix_sink
        else mlflow_sink.export_curated_dataset
    )
    result = export(
        (_record(deps, key, "train"), _record(deps, key, "val")), deps, key_id=key, out_path=root.ok
    )
    assert isinstance(result, Ok)
    assert result.ok.test_executions == 0
    assert result.ok.exported_row_count == 2
    body = ports.fs.files[root.ok.path / "curated-dataset.json"]
    assert b"sample-sensitive-value" not in body
    assert b"approved answer" in body
    assert b'"test_executions":0' in body


class Capture:
    def __init__(self, vault: SecretVault) -> None:
        self.vault = vault
        self.batches: list[CurationBatch] = []

    def __call__(self, batch: CurationBatch, /) -> EvalResult[RedactedStr]:
        self.batches.append(batch)
        return Ok(self.vault.scrub("dataset-transport"))


@pytest.mark.property
@given(st.sampled_from(("train", "val")), st.text(max_size=30))
def test_tampered_provenance_refuses_entire_batch(
    split: Literal["train", "val"], suffix: str
) -> None:
    ports, deps, key = _setup()
    record = _record(deps, key, split)
    malformed = CuratedRecord(
        task_id=record.task_id,
        split=record.split,
        payload=record.payload,
        provenance_header="invalid-" + suffix,
    )
    upload = Capture(SecretVault())
    result = phoenix_sink.export_curated_dataset(
        (record, malformed), deps, key_id=key, upload=upload
    )
    assert isinstance(result, Error)
    assert not upload.batches
    assert not ports.fs.files


def test_test_split_refused_at_parse_and_verify_boundaries() -> None:
    _, deps, key = _setup()
    record = _record(deps, key, "train")
    with pytest.raises(ValidationError, match="Input should be 'train' or 'val'"):
        CuratedRecord.model_validate({**record.model_dump(), "split": "test"})
    forged = CuratedRecord.model_construct(**{**record.model_dump(), "split": "test"})
    upload = Capture(SecretVault())
    result = mlflow_sink.export_curated_dataset((forged,), deps, key_id=key, upload=upload)
    assert isinstance(result, Error)
    assert isinstance(result.error, SplitDataError)
    assert not upload.batches


@dataclass
class FakePhoenix:
    datasets: FakeDatasets


class FakeDatasets:
    def __init__(self) -> None:
        self.uploads: list[tuple[str, tuple[dict[str, object], ...]]] = []

    def create_dataset(self, *, name: str, examples: tuple[dict[str, object], ...]) -> object:
        self.uploads.append((name, examples))
        return object()


class FakeHttp:
    closed = False

    def close(self) -> None:
        self.closed = True


def test_phoenix_dataset_uses_scrubbed_sdk_examples_and_pinned_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, deps, key = _setup()
    http = FakeHttp()
    datasets = FakeDatasets()

    def http_client(**kwargs: object) -> FakeHttp:
        assert kwargs == dict(
            base_url="http://127.0.0.1:6006", trust_env=False, follow_redirects=False, timeout=10
        )
        return http

    def phoenix_client(**kwargs: object) -> FakePhoenix:
        assert kwargs == {"http_client": http}
        return FakePhoenix(datasets)

    def symbol(module: str, attr: str) -> object:
        assert attr == "Client"
        return {"httpx": http_client, "phoenix.client": phoenix_client}[module]

    monkeypatch.setattr(phoenix_dataset, "require_sdk_namespace", lambda: None)
    monkeypatch.setattr(phoenix_dataset, "_http_error", lambda: RuntimeError)
    monkeypatch.setattr(phoenix_dataset, "symbol", symbol)
    result = phoenix_sink.export_curated_dataset(
        (_record(deps, key, "train"),),
        deps,
        key_id=key,
        endpoint=ExportEndpointPolicy(endpoint_url="http://localhost:6006"),
    )
    assert isinstance(result, Ok)
    assert result.ok.test_executions == 0
    assert result.ok.exported_row_count == 1
    assert http.closed
    assert len(datasets.uploads) == 1
    assert "sample-sensitive-value" not in repr(datasets.uploads)
    assert "approved answer" in repr(datasets.uploads)


def test_phoenix_dataset_missing_sdk_maps_to_exit_69(monkeypatch: pytest.MonkeyPatch) -> None:
    _, deps, key = _setup()
    monkeypatch.setattr(phoenix_dataset, "find_spec", lambda _: None)
    result = phoenix_sink.export_curated_dataset(
        (_record(deps, key, "train"),),
        deps,
        key_id=key,
        endpoint=ExportEndpointPolicy(endpoint_url="http://localhost:6006"),
    )
    assert isinstance(result, Error)
    assert map_error_to_exit_code(result.error) == 69
