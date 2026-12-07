"""Load only the pinned wheel's standalone benchmark API under a private module name."""

from __future__ import annotations

import hashlib
import hmac
import sys
from collections.abc import Generator
from contextlib import contextmanager
from importlib import metadata, util
from pathlib import Path
from types import ModuleType
from uuid import uuid4

from expression import Error, Ok

from artagon_eval_core.domain.errors import AdapterUnavailableError, EvalResult
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_evoskill._common import tamper

_API_FILE = "src/orchestrator/plugin_api.py"
_API_SHA256 = "9772295184e0d32ff70fb528aa2549104b0c885ebb54d4fe5bfe27a223e744d7"


def _lists_api(dist: metadata.Distribution) -> bool:
    return any(str(item) == _API_FILE for item in dist.files or ())


def _source() -> EvalResult[Path]:
    try:
        dist = metadata.distribution("evoskill")
        if dist.version != "2.0.0":
            return Error(tamper("evoskill_version_mismatch"))
        if not _lists_api(dist):
            return Error(tamper("evoskill_api_missing"))
        root = Path(str(dist.locate_file(""))).resolve(strict=True)
        source = root / _API_FILE
        if source.resolve(strict=True) != source or not source.is_file():
            return Error(tamper("evoskill_api_path_invalid"))
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if not hmac.compare_digest(digest, _API_SHA256):
            return Error(tamper("evoskill_api_digest_mismatch"))
    except metadata.PackageNotFoundError:
        return Error(
            AdapterUnavailableError(
                adapter_name="evoskill",
                install_extra="evoskill",
                reason_code="evoskill_missing",
                message=static_redacted_literal("Install the evoskill optional dependency"),
            )
        )
    except (OSError, ValueError, RuntimeError):
        return Error(tamper("evoskill_metadata_invalid"))
    return Ok(source)


def _execute(name: str, path: Path) -> EvalResult[ModuleType]:
    spec = util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return Error(tamper("evoskill_loader_missing"))
    module = util.module_from_spec(spec)
    # Dataclasses with postponed annotations consult sys.modules while executing.
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:  # noqa: BLE001 -- the optional distribution is an external execution boundary.
        return Error(tamper("evoskill_api_load_failed"))
    return Ok(module)


@contextmanager
def scoped_evoskill_loader() -> Generator[EvalResult[ModuleType]]:
    name = f"_artagon_evoskill_api_{uuid4().hex}"
    try:
        yield _source().bind(lambda path: _execute(name, path))
    finally:
        _ = sys.modules.pop(name, None)
