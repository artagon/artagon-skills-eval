"""Frozen harness hook contributions and Pluggy specifications."""

from __future__ import annotations

from typing import Final

import pluggy
from expression import NOTHING
from pydantic import Field

from artagon_eval_core.domain.capability import HookTargetRouting
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import HarnessName, NonEmptyStr, PositiveInt
from artagon_eval_core.domain.types import (
    FrozenModel,
    JsonValue,
    PersistentMap,
    empty_persistent_map,
)
from artagon_eval_core.plugins.contracts import (
    EP_BENCHMARKS as EP_BENCHMARKS,
    EP_OPTIMIZERS as EP_OPTIMIZERS,
    EP_SINKS as EP_SINKS,
    bench_hookimpl as bench_hookimpl,
    bench_hookspec as bench_hookspec,
    opt_hookimpl as opt_hookimpl,
    opt_hookspec as opt_hookspec,
    sink_hookimpl as sink_hookimpl,
    sink_hookspec as sink_hookspec,
)

HOOKSPEC_NAMESPACE: Final[str] = "harness_core"
hookspec: Final[pluggy.HookspecMarker] = pluggy.HookspecMarker(HOOKSPEC_NAMESPACE)
hookimpl: Final[pluggy.HookimplMarker] = pluggy.HookimplMarker(HOOKSPEC_NAMESPACE)


def _empty_options() -> PersistentMap[str, JsonValue]:
    return empty_persistent_map()


class HookBuildContext(FrozenModel):
    """Inputs shared with contributors for one harness."""

    harness: HarnessName
    shim_python_executable: NonEmptyStr
    pythonpath_src: NonEmptyStr
    routing: NullableOption[HookTargetRouting] = NOTHING
    descriptor_path: str | None = None
    workspace_dir: str | None = None
    managed_by: NonEmptyStr = "artagon-harness-eval"
    extra_options: PersistentMap[str, JsonValue] = Field(default_factory=_empty_options)


class HookContribution(FrozenModel):
    """One vendor-independent lifecycle or tool hook."""

    plugin_id: NonEmptyStr
    event_name: NonEmptyStr
    command: NonEmptyStr
    managed_by: NonEmptyStr = "artagon-harness-eval"
    matcher: str | None = None
    timeout_seconds: PositiveInt = 5
    name: str | None = None
    description: str | None = None
    namespace_key: str | None = None


class HarnessHookSpec:
    """Pluggy specification for harness hook contributors."""

    @hookspec
    def collect_hook_contributions(self, ctx: HookBuildContext) -> tuple[HookContribution, ...]:
        """Return contributions for the requested harness."""
        _ = ctx
        return ()
