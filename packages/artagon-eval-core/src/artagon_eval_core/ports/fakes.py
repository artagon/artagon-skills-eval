"""Instance-local test ports with deterministic time, custody, and filesystem state."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import (
    HarnessName,
    RedactedJsonValue,
    RedactedStr,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.ports.custody import FakeHmacCustodyPort as FakeHmacCustodyPort
from artagon_eval_core.ports.effects import (
    ClockPort,
    CompactionReceipt,
    KeyringPort,
    KeyringProjectionLease,
    KeyringProjectionSpec,
    SecretScrubberPort,
    SqlQueryResult,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
    TelemetrySinkPort,
    TrialTraceSummary,
)
from artagon_eval_core.ports.filesystem import FakeFilesystemPort as FakeFilesystemPort


def _failure[T](reason: str) -> EvalResult[T]:
    return Error(
        IsolationTamperError(
            reason_code=reason, message=static_redacted_literal("Test port rejected operation")
        )
    )


class FakeSubprocessPort(SubprocessPort):
    def __init__(self) -> None:
        self.results: dict[tuple[str, ...], SubprocessResult] = {}
        self.requests: list[SubprocessRequest] = []
        self.executables: dict[str, Path] = {}
        self.active_groups = 0

    def run(self, request: SubprocessRequest) -> EvalResult[SubprocessResult]:
        self.requests.append(request)
        result = self.results.get(request.argv)
        return Ok(result) if result is not None else _failure("unscripted_subprocess")

    def which(self, executable: str, *, path_env: str | None = None) -> EvalResult[Path]:
        path = self.executables.get(executable)
        if path is None or (path_env is not None and str(path.parent) not in path_env.split(":")):
            return _failure("executable_missing")
        return Ok(path)

    def terminate_active_groups(self) -> int:
        count, self.active_groups = self.active_groups, 0
        return count


class FakeKeyringPort(KeyringPort):
    def __init__(self) -> None:
        self.keys: dict[str, str] = {}
        self.leases: dict[KeyringProjectionSpec, KeyringProjectionLease] = {}
        self.separation: dict[HarnessName, Literal["separated", "env_only"]] = {}

    def check_subscription_store_separation(
        self, harness: HarnessName
    ) -> EvalResult[Literal["separated", "env_only"]]:
        state = self.separation.get(harness)
        return Ok(state) if state else _failure("unconfigured_store")

    def resolve_api_key(self, api_key_ref: str) -> EvalResult[str]:
        key = self.keys.get(api_key_ref)
        return Ok(key) if key else _failure("unknown_key")

    def project_trial_keyring(
        self, spec: KeyringProjectionSpec
    ) -> AbstractContextManager[EvalResult[KeyringProjectionLease]]:
        lease = self.leases.get(spec)
        result: EvalResult[KeyringProjectionLease] = (
            Ok(lease) if lease else _failure("unconfigured_lease")
        )
        return nullcontext(result)


class FakeClockPort(ClockPort):
    def __init__(self, nanoseconds: int = 0) -> None:
        self.nanoseconds = nanoseconds

    def wall_ns(self) -> int:
        return self.nanoseconds

    def mono_ns(self) -> int:
        return self.nanoseconds

    def utc_now(self) -> datetime:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=self.nanoseconds // 1000)


class FakeTelemetrySinkPort(TelemetrySinkPort):
    def __init__(self) -> None:
        self.traces: dict[Path, TrialTraceSummary] = {}
        self.queries: dict[tuple[Path, str], SqlQueryResult] = {}

    def write_trial_trace(self, campaign_dir: Path, trace: TrialTraceSummary) -> EvalResult[Path]:
        path = campaign_dir / f"{trace.trial_id}.json"
        self.traces[path] = trace
        return Ok(path)

    def compact_campaign(
        self, campaign_dir: Path, traces: tuple[TrialTraceSummary, ...]
    ) -> EvalResult[CompactionReceipt]:
        return Ok(
            CompactionReceipt(
                tables_dir=campaign_dir / "tables",
                row_counts=HashTrieMap({"traces": len(traces)}),
                parquet_written=False,
                duckdb_written=False,
                sqlite_fallback_written=False,
            )
        )

    def query_readonly_sql(self, campaign_dir: Path, sql: str) -> EvalResult[SqlQueryResult]:
        result = self.queries.get((campaign_dir, sql))
        return Ok(result) if result else _failure("unscripted_query")


class FakeSecretScrubberPort(SecretScrubberPort):
    """Fail closed for arbitrary test data without importing the production vault."""

    def __init__(self) -> None:
        self._count = 0

    @property
    def redacted_count(self) -> int:
        return self._count

    def register_exact_secrets(self, secrets: tuple[str, ...]) -> None:
        del secrets  # Every nonempty input is masked, including registered secrets.

    def scrub(self, raw: str) -> RedactedStr:
        if not raw:
            return static_redacted_literal("")
        self._count += 1
        return static_redacted_literal("[REDACTED_SECRET]")

    def scrub_json(self, raw: JsonValue) -> RedactedJsonValue:
        if isinstance(raw, HashTrieMap):
            return HashTrieMap(
                {f"field_{i}": self.scrub_json(raw[k]) for i, k in enumerate(sorted(raw))}
            )
        if isinstance(raw, tuple):
            return tuple(self.scrub_json(v) for v in raw)
        return self.scrub(raw) if isinstance(raw, str) else raw

    def scrub_excerpt(
        self,
        *,
        stdout_text: str | bytes | None = None,
        stderr_text: str | bytes | None = None,
        max_chars: int = 400,
    ) -> RedactedStr:
        if max_chars < len("[REDACTED_SECRET]") or not (stdout_text or stderr_text):
            return static_redacted_literal("")
        return self.scrub("excerpt")


@dataclass(frozen=True, slots=True)
class FakePortsBundle:
    subprocess: FakeSubprocessPort = field(default_factory=FakeSubprocessPort)
    fs: FakeFilesystemPort = field(default_factory=FakeFilesystemPort)
    custody: FakeHmacCustodyPort = field(default_factory=FakeHmacCustodyPort)
    keyring: FakeKeyringPort = field(default_factory=FakeKeyringPort)
    clock: FakeClockPort = field(default_factory=FakeClockPort)
    telemetry: FakeTelemetrySinkPort = field(default_factory=FakeTelemetrySinkPort)
    scrubber: FakeSecretScrubberPort = field(default_factory=FakeSecretScrubberPort)


def make_fake_runtime_deps() -> FakePortsBundle:
    return FakePortsBundle()
