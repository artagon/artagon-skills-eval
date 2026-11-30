# Effect Protocols, Structural Fakes, `ContextVar` Scopes, and `pluggy` Ports

Strict-typed recipes (`mypy --strict` + `basedpyright strict`, zero `Any`) for narrow
PEP 695 Effect `Protocol` composition, structural (non-inheriting) fakes, KISS
`MappingProxyType` dispatch tables, `ContextVar` `try/finally` scopes (plus Python `3.14+`
`with var.set(v):`), and lazy Tier-3 `pluggy` ports. Canonical dual-checker module:
`assets/fcis_core_ports.py`.

## Contents

- [1. Composing Orthogonal Effects Without Inheritance](#1-composing-orthogonal-effects-without-inheritance)
- [2. Structural (Non-Inheriting) Deterministic Fakes](#2-structural-non-inheriting-deterministic-fakes)
- [3. `ContextVar` Telemetry Scopes (`3.12+` `try/finally` and `3.14+` `with`)](#3-contextvar-telemetry-scopes-312-tryfinally-and-314-with)
- [4. Tier-3 `pluggy` Hookspecs and Lazy `entry_points()` Ports](#4-tier-3-pluggy-hookspecs-and-lazy-entry_points-ports)

## 1. Composing Orthogonal Effects Without Inheritance

Deep inheritance chains (`Notifier -> EmailNotifier -> AuditedEmailNotifier`) explode
combinatorially when cross-cutting concerns combine. Define narrow PEP 695 `Protocol`
ports and compose small frozen slotted decorator wrappers structurally, while replacing
stateless factory hierarchies with `Final` `MappingProxyType` dispatch tables:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Protocol


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertMessage:
    recipient: str
    subject: str
    body: str


class AlertSinkPort(Protocol):
    async def send(self, alert: AlertMessage) -> None: ...


class AuditLogPort(Protocol):
    def record(self, event: str, *, recipient: str) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditedAlertSink:
    """Structural wrapper; does not inherit from AlertSinkPort."""

    inner: AlertSinkPort
    audit: AuditLogPort

    async def send(self, alert: AlertMessage) -> None:
        await self.inner.send(alert)
        self.audit.record("alert_dispatched", recipient=alert.recipient)


type FormatterFn = Callable[[AlertMessage], str]

ALERT_FORMATTERS: Final[Mapping[str, FormatterFn]] = MappingProxyType(
    {
        "plain": lambda msg: f"{msg.subject}: {msg.body}",
        "markdown": lambda msg: f"**{msg.subject}**\n\n{msg.body}",
    }
)


def render_alerts(messages: Sequence[AlertMessage], fmt: str) -> tuple[str, ...]:
    formatter = ALERT_FORMATTERS.get(fmt)
    if formatter is None:
        raise ValueError("unsupported_alert_format")
    return tuple(formatter(m) for m in messages)
```

## 2. Structural (Non-Inheriting) Deterministic Fakes

Never subclass a `Protocol` when implementing a real adapter or an in-memory fake
(`class FakeAlertSink(AlertSinkPort):` masks missing methods via MRO defaults and couples
fakes to nominal inheritance). Instead, keep fakes structurally independent, expose
immutable `.snapshot()` projections for test assertions, and prove conformance statically
through a typed binding (`sink: AlertSinkPort = FakeAlertSink()`). Verify fake-vs-real
behavioral parity via shared Port Contract Suites in `py-testing`:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True, slots=True, kw_only=True)
class DispatchRecord:
    recipient: str
    subject: str


class DispatchSinkPort(Protocol):
    async def send(self, record: DispatchRecord) -> None: ...


@dataclass(slots=True)
class FakeDispatchSink:
    _sent: list[DispatchRecord] = field(default_factory=list)

    async def send(self, record: DispatchRecord) -> None:
        self._sent.append(record)

    def snapshot(self) -> tuple[DispatchRecord, ...]:
        return tuple(self._sent)


def verify_structural_conformance() -> DispatchSinkPort:
    fake: DispatchSinkPort = FakeDispatchSink()
    return fake
```

## 3. `ContextVar` Telemetry Scopes (`3.12+` `try/finally` and `3.14+` `with`)

Restrict `ContextVar` strictly to ambient observability correlation (`correlation_id`,
`request_id`, `trace_id` — see `py-observability` for `structlog.contextvars.bound_contextvars`).
Never hide `AppContext`, database sessions, or `Settings` inside a `ContextVar`:

- **Python `3.12+` universal pattern:** Always pair `token = _VAR.set(value)` with `try / finally: _VAR.reset(token)` inside a `@contextmanager` annotated `-> Generator[str, None, None]` (3-arg `Generator` preserves `3.12` compatibility).
- **Python `3.14+` native `Token` context manager:** Python `3.14` made `ContextVar.Token` a native context manager (`with _CORRELATION_ID.set(cid): ...`), automatically resetting the token on normal exit or exception without boilerplate.

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final

_CORRELATION_ID: Final[ContextVar[str]] = ContextVar("correlation_id", default="")


def current_correlation_id() -> str:
    return _CORRELATION_ID.get()


@contextmanager
def bind_correlation_id(cid: str) -> Generator[str, None, None]:
    token = _CORRELATION_ID.set(cid)
    try:
        yield cid
    finally:
        _CORRELATION_ID.reset(token)
```

```python fragment requires=3.14
# Python 3.14+: ContextVar.Token supports `with` directly:
with _CORRELATION_ID.set("req-42"):
    process_request()
```

## 4. Tier-3 `pluggy` Hookspecs and Lazy `entry_points()` Ports

Keep `domain/` completely ignorant of `pluggy` and `importlib.metadata`:
1. Place `pluggy.HookspecMarker` specifications in `ports/plugin_spec.py` using typed `...` stub bodies (never `raise NotImplementedError`, which signals an unimplemented method instead of a hook signature).
2. Store discovered adapters inside a frozen slotted registry backed by `MappingProxyType` (never a mutable `dict` field on a `frozen=True` dataclass).
3. Call `importlib.metadata.entry_points(group=...)` **lazily** inside an explicit `load_exporter_registry()` factory in `shell/plugin_loader.py` — never at package import time (preserving `<100 ms` CLI `--help` startup in `py-cli`). Fail closed when a named adapter is missing or duplicated:

```python recipe tier=3 requires=3.12
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from types import MappingProxyType
from typing import Final, Protocol, cast

import pluggy

HOOK_NAMESPACE: Final[str] = "my_pkg_exporter"
hookspec = pluggy.HookspecMarker(HOOK_NAMESPACE)
hookimpl = pluggy.HookimplMarker(HOOK_NAMESPACE)


class ExporterPort(Protocol):
    def export_bytes(self, payload: Mapping[str, object]) -> bytes: ...


class ExporterSpec:
    """Hook specification in ports/plugin_spec.py using typed ellipsis stubs."""

    @hookspec
    def register_exporters(self) -> Mapping[str, ExporterPort]: ...


class UnknownExporterError(LookupError):
    """Fail-closed lookup failure mapped to exit 69 at the CLI shell."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PluginExporterRegistry:
    _exporters: Mapping[str, ExporterPort]

    def resolve(self, name: str) -> ExporterPort:
        exporter = self._exporters.get(name)
        if exporter is None:
            available = ", ".join(sorted(self._exporters)) or "none"
            raise UnknownExporterError(
                f"Exporter {name!r} unavailable (installed: {available})"
            )
        return exporter


def load_exporter_registry(group: str = "my_pkg.exporters") -> PluginExporterRegistry:
    """Discover third-party entry points lazily when an export command runs."""
    pm = pluggy.PluginManager(HOOK_NAMESPACE)
    pm.add_hookspecs(ExporterSpec)
    for ep in entry_points(group=group):
        pm.register(ep.load(), name=ep.name)
    merged: dict[str, ExporterPort] = {}
    batches = cast(list[Mapping[str, ExporterPort]], pm.hook.register_exporters())
    for mapping in batches:
        for key, adapter in mapping.items():
            if key in merged:
                raise ValueError(f"Duplicate exporter key registered: {key!r}")
            merged[key] = adapter
    return PluginExporterRegistry(_exporters=MappingProxyType(merged))
```
