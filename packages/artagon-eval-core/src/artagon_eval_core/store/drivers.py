"""Narrow interfaces for the native analytical drivers."""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import closing, contextmanager
from importlib import import_module
from pathlib import Path
from typing import Protocol, TypeGuard

from artagon_eval_core.domain.types import JsonScalar


class Connection(Protocol):
    def execute(self, sql: str, parameters: Sequence[object] = ..., /) -> Connection: ...
    def executemany(self, sql: str, parameters: Sequence[Sequence[object]], /) -> Connection: ...
    def fetchall(self) -> list[tuple[object, ...]]: ...
    @property
    def description(self) -> Sequence[Sequence[object]]: ...
    def close(self) -> None: ...


def _callable(value: object) -> TypeGuard[Callable[..., object]]:
    return callable(value)


def symbol(
    module: str, attr: str, reader: Callable[[object, str], object] = getattr
) -> Callable[..., object]:
    value = reader(import_module(module), attr)
    if _callable(value):
        return value
    msg = "Driver symbol unavailable"
    raise ImportError(msg)


def _connection(value: object) -> TypeGuard[Connection]:
    return all(hasattr(value, name) for name in ("execute", "executemany", "fetchall", "close"))


def connect(path: Path, *, readonly: bool) -> Connection:
    db = symbol("duckdb", "connect")(
        str(path),
        read_only=readonly,
        config={
            "enable_external_access": "false",
            "autoload_known_extensions": "false",
            "autoinstall_known_extensions": "false",
            "threads": "1",
            "python_enable_replacements": "false",
        },
    )
    if not _connection(db):
        msg = "Invalid database driver"
        raise TypeError(msg)
    return db


@contextmanager
def open_duckdb(path: Path, *, readonly: bool) -> Generator[Connection, None, None]:
    from duckdb import Error as DuckError

    try:
        with closing(connect(path, readonly=readonly)) as conn:
            yield conn
    except DuckError as exc:
        msg = "Analytical database operation failed"
        raise ValueError(msg) from exc


def write_parquet(
    path: Path, schema: tuple[tuple[str, str], ...], rows: list[dict[str, JsonScalar]]
) -> None:
    names = {"BIGINT": "int64", "DOUBLE": "float64", "BOOLEAN": "bool_", "VARCHAR": "string"}
    arrays = {
        name: symbol("pyarrow", "array")(
            [row.get(name) for row in rows], type=symbol("pyarrow", names[kind])()
        )
        for name, kind in schema
    }
    table = symbol("pyarrow", "table")(arrays)
    _ = symbol("pyarrow.parquet", "write_table")(table, str(path))
