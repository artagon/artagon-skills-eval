"""PYTHONOPTIMIZE=1-safe wheel metadata, PEP 639 license, and PEP 561 py.typed verifier."""

from __future__ import annotations

import glob
import sys
import zipfile
from collections.abc import Sequence
from email.parser import Parser
from pathlib import PurePosixPath


def is_package_py_typed(member: str) -> bool:
    """Return True iff member is a package-root py.typed in wheel root or purelib/platlib."""
    if member.endswith("/"):
        return False
    parts = PurePosixPath(member).parts
    if len(parts) == 2:
        pkg, leaf = parts
        return (
            leaf == "py.typed"
            and pkg not in ("", ".", "..")
            and not pkg.endswith((".dist-info", ".data"))
        )
    if len(parts) == 4:
        data_dir, scheme, pkg, leaf = parts
        return (
            data_dir.endswith(".data")
            and scheme in ("purelib", "platlib")
            and pkg not in ("", ".", "..")
            and not pkg.endswith((".dist-info", ".data"))
            and leaf == "py.typed"
        )
    return False


def _find_metadata_path(names: set[str], wheel_path: str) -> str:
    meta_paths = [
        n
        for n in names
        if not n.endswith("/")
        and len(PurePosixPath(n).parts) == 2
        and PurePosixPath(n).parts[0].endswith(".dist-info")
        and PurePosixPath(n).parts[1] == "METADATA"
    ]
    if len(meta_paths) != 1:
        raise SystemExit(f"Expected 1 .dist-info/METADATA in {wheel_path}, found {meta_paths}")
    return meta_paths[0]


def _verify_license_files(
    zf: zipfile.ZipFile, names: set[str], dist_info: str, license_files: list[str]
) -> None:
    for rel in license_files:
        rel_path = PurePosixPath(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise SystemExit(f"Invalid License-File header path: {rel!r}")
        member = f"{dist_info}/licenses/{rel_path.as_posix()}"
        if member not in names or zf.getinfo(member).is_dir() or zf.getinfo(member).file_size <= 0:
            raise SystemExit(f"Missing or empty PEP 639 license file: {member}")


def verify_wheel(wheel_path: str) -> str:
    """Validate PEP 639 metadata and PEP 561 py.typed inside wheel_path without assert."""
    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
        meta_path = _find_metadata_path(names, wheel_path)
        dist_info = PurePosixPath(meta_path).parts[0]
        msg = Parser().parsestr(zf.read(meta_path).decode("utf-8"))
        license_expr = (msg.get("License-Expression") or "").strip()
        if not license_expr:
            raise SystemExit(f"Missing PEP 639 License-Expression in {meta_path}")
        raw_files = msg.get_all("License-File") or []
        license_files = [item.strip() for item in raw_files if item.strip()]
        if not license_files:
            raise SystemExit(f"Missing PEP 639 License-File headers in {meta_path}")
        _verify_license_files(zf, names, dist_info, license_files)
        if not any(is_package_py_typed(n) and not zf.getinfo(n).is_dir() for n in names):
            raise SystemExit(f"Missing package py.typed marker in {wheel_path}")
    return (
        f"Verified {wheel_path}: {license_expr}; "
        f"license files={license_files}; {len(names)} entries"
    )


def main(argv: Sequence[str] | None = None) -> int:
    targets = list(sys.argv[1:] if argv is None else argv)
    wheels = sorted(targets) if targets else sorted(glob.glob("dist/*.whl"))
    if len(wheels) != 1:
        raise SystemExit(f"Expected 1 wheel to verify, found {wheels}")
    sys.stdout.write(verify_wheel(wheels[0]) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
