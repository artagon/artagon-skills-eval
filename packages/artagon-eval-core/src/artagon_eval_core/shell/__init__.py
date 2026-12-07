"""Imperative shell implementations of artagon_eval_core.ports (Phase 2+)."""

from __future__ import annotations

from artagon_eval_core.shell.cassette import CassetteRecorder, CassetteReply, CassetteSession
from artagon_eval_core.shell.catalog_loader import (
    CATALOG_HARNESS_NAMES,
    KeychainServices,
    ProvidersSeed,
    apply_version_overlays,
    load_all_capabilities,
    load_capability,
    load_keychain_services,
    load_providers_seed,
    load_schema,
)
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_core.shell.custody_hmac import (
    HOLDOUT_LEDGER_NAME,
    PosixHmacCustodyPort,
    default_custody_dir,
)
from artagon_eval_core.shell.judge_blind import JudgeCandidate, JudgeRequest
from artagon_eval_core.shell.judge_runner import (
    JudgeMemberVerdict,
    JudgePanelVerdict,
    JudgeSeat,
    run_judge_panel,
)
from artagon_eval_core.shell.keyring import PosixKeyringPort
from artagon_eval_core.shell.materializer import (
    MaterializedTrial,
    MaterializerDeps,
    TrialStaging,
    materialize_trial,
)
from artagon_eval_core.shell.materializer_auth import (
    AuthProbe,
    SubscriptionSource,
    preflight_subscription_auth,
)
from artagon_eval_core.shell.model_resolver import resolve_harness_spec, resolve_model_effort
from artagon_eval_core.shell.multiplexers import (
    CaoPorts,
    HcomTrialRequest,
    MultiplexerPorts,
    MultiplexerRunReceipt,
    MultiplexerRunRequest,
    run_cao_trial,
    run_hcom_trial,
    run_herdr_trial,
    run_ntm_trial,
)
from artagon_eval_core.shell.otlp_sink import OtlpSink, OtlpSinkLimits, start_otlp_sink
from artagon_eval_core.shell.transcript import decode_transcript, fuse_trial_trace
from artagon_eval_core.shell.trial_executor import (
    FusedLayers,
    FusionInput,
    TraceFusion,
    TrialDeps,
    TrialIdentity,
    TrialOutcome,
    TrialSession,
    TrialSpec,
    execute_trial,
    open_trial,
    run_trial,
)
from artagon_eval_core.shell.trial_fusion import fuse_headless_trial
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort, SystemClockPort
from artagon_eval_core.shell.workspace import (
    TrialLayout,
    create_trial_layout,
    diff_snapshots,
    remove_trial_layout,
    resolve_eval_base_dir,
    snapshot_workspace,
    stage_fixture,
)

__all__ = [
    "CATALOG_HARNESS_NAMES",
    "HOLDOUT_LEDGER_NAME",
    "AuthProbe",
    "CaoPorts",
    "CassetteRecorder",
    "CassetteReply",
    "CassetteSession",
    "FusedLayers",
    "FusionInput",
    "HcomTrialRequest",
    "JudgeCandidate",
    "JudgeMemberVerdict",
    "JudgePanelVerdict",
    "JudgeRequest",
    "JudgeSeat",
    "KeychainServices",
    "MaterializedTrial",
    "MaterializerDeps",
    "MultiplexerPorts",
    "MultiplexerRunReceipt",
    "MultiplexerRunRequest",
    "OtlpSink",
    "OtlpSinkLimits",
    "PosixFilesystemPort",
    "PosixHmacCustodyPort",
    "PosixKeyringPort",
    "PosixSubprocessPort",
    "ProvidersSeed",
    "SubscriptionSource",
    "SystemClockPort",
    "TraceFusion",
    "TrialDeps",
    "TrialIdentity",
    "TrialLayout",
    "TrialOutcome",
    "TrialSession",
    "TrialSpec",
    "TrialStaging",
    "apply_version_overlays",
    "create_trial_layout",
    "decode_transcript",
    "default_custody_dir",
    "diff_snapshots",
    "execute_trial",
    "fuse_headless_trial",
    "fuse_trial_trace",
    "load_all_capabilities",
    "load_capability",
    "load_keychain_services",
    "load_providers_seed",
    "load_schema",
    "materialize_trial",
    "open_trial",
    "preflight_subscription_auth",
    "remove_trial_layout",
    "resolve_eval_base_dir",
    "resolve_harness_spec",
    "resolve_model_effort",
    "run_cao_trial",
    "run_hcom_trial",
    "run_herdr_trial",
    "run_judge_panel",
    "run_ntm_trial",
    "run_trial",
    "snapshot_workspace",
    "stage_fixture",
    "start_otlp_sink",
]
