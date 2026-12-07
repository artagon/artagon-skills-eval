from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path
from threading import Barrier

import pytest
from expression import Error, Ok

from artagon_eval_evoskill.loader import scoped_evoskill_loader


def test_scope_preserves_import_paths_and_nested_aliases(wheel: Path) -> None:
    before = list(sys.path), list(sys.meta_path)
    with scoped_evoskill_loader() as loaded:
        assert isinstance(loaded, Ok)
        name = loaded.ok.__name__
        assert list(sys.path) == before[0]
        assert list(sys.meta_path) == before[1]
        with scoped_evoskill_loader() as nested:
            assert isinstance(nested, Ok)
            alias = nested.ok.__name__
            assert alias != name
        assert name in sys.modules
        assert alias not in sys.modules
    assert name not in sys.modules
    assert (list(sys.path), list(sys.meta_path)) == before


def test_concurrent_scopes_private(wheel: Path) -> None:
    barrier = Barrier(2)

    def load() -> str:
        with scoped_evoskill_loader() as result:
            assert isinstance(result, Ok)
            barrier.wait(timeout=5)
            assert sys.modules[result.ok.__name__] is result.ok
            return result.ok.__name__

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.submit(load), pool.submit(load)
        names = {first.result(), second.result()}
    assert len(names) == 2
    assert names.isdisjoint(sys.modules)


def test_exception_cleanup(wheel: Path) -> None:
    def consume() -> None:
        with scoped_evoskill_loader() as result:
            assert isinstance(result, Ok)
            raise ValueError("consumer stopped")

    with pytest.raises(ValueError, match="consumer stopped"):
        consume()
    assert not any(key.startswith("_artagon_evoskill_api_") for key in sys.modules)


def test_dist_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "distribution", missing)
    with scoped_evoskill_loader() as result:
        assert isinstance(result, Error)
        assert (result.error.exit_code, result.error.install_extra) == (69, "evoskill")


@pytest.mark.parametrize("fault", ["version", "unlisted", "symlink", "bad_import", "digest"])
def test_distribution_drift_fails_closed(fault: str, wheel: Path) -> None:
    api = wheel / "src/orchestrator/plugin_api.py"
    info = wheel / "evoskill-2.0.0.dist-info"
    if fault == "version":
        (info / "METADATA").write_text("Name: evoskill\nVersion: 2.0.1\n")
    elif fault == "unlisted":
        (info / "RECORD").write_text("")
    elif fault == "symlink":
        moved = api.rename(wheel / "moved.py")
        api.symlink_to(moved)
    elif fault == "bad_import":
        api.write_text("raise ValueError('unprintable')\n")
    else:
        api.write_text(api.read_text(encoding="utf-8") + "# modified after review\n")
    with scoped_evoskill_loader() as result:
        assert isinstance(result, Error)
        assert result.error.exit_code == 5
        assert "unprintable" not in str(result.error)
    assert not any(key.startswith("_artagon_evoskill_api_") for key in sys.modules)
