"""Remove a single validated skill-eval scratch run."""

from __future__ import annotations

from pathlib import Path

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import SafeId
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_skills.workflows.support import confine_run


class PurgeReceipt(FrozenModel):
    run_id: SafeId


def purge(fs: FilesystemPort, repo_root: Path, run_dir: Path) -> EvalResult[PurgeReceipt]:
    return confine_run(fs, repo_root, run_dir).bind(
        lambda run: fs.remove_confined_tree(run.path, boundary=run.path.parent).map(
            lambda _: PurgeReceipt(run_id=run.run_id)
        )
    )
