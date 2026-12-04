"""Conservative lexer for a single analytical SELECT or WITH statement."""

from __future__ import annotations

import re
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import NonEmptyStr, static_redacted_literal

_DENIED: Final = frozenset(
    [
        "drop",
        "delete",
        "insert",
        "update",
        "alter",
        "create",
        "attach",
        "detach",
        "copy",
        "export",
        "import",
        "pragma",
        "call",
        "load",
        "install",
        "set",
        "vacuum",
        "truncate",
        "merge",
        "replace",
        "describe",
        "explain",
        "show",
        "reset",
        "use",
        "checkpoint",
        "force_checkpoint",
        "prepare",
        "execute",
        "unpivot",
        "pivot",
        "into",
        "from_json",
        "glob",
        "getenv",
        "current_setting",
        "query",
        "query_table",
        "sqlite_master",
        "sqlite_schema",
        "information_schema",
    ]
)
_FUNCTIONS: Final = frozenset(
    [
        "abs",
        "avg",
        "min",
        "max",
        "sum",
        "count",
        "round",
        "coalesce",
        "ifnull",
        "nullif",
        "cast",
        "try_cast",
        "lower",
        "upper",
        "length",
        "substr",
        "substring",
        "concat",
        "floor",
        "ceil",
        "median",
        "stddev",
        "stddev_pop",
        "stddev_samp",
        "variance",
        "quantile_cont",
        "row_number",
        "rank",
        "dense_rank",
        "lag",
        "lead",
        "over",
        "in",
        "exists",
        "as",
        "from",
        "join",
        "where",
        "select",
        "and",
        "or",
        "not",
        "filter",
        "values",
    ]
)
_TOKEN: Final = re.compile(
    r"""\s+|'(?:[^']|'')*'|"(?:""|[^"])*"|[A-Za-z_][A-Za-z_0-9]*|\d+(?:\.\d+)?|<>|<=|>=|!=|[-+*/%=<>,.()]"""
)


def _tokens(sql: str) -> tuple[str, ...]:
    result: list[str] = []
    offset = 0
    while offset < len(sql):
        match = _TOKEN.match(sql, offset)
        if match is None:
            return ()
        offset = match.end()
        token = match.group()
        if not token.isspace():
            result.append(token.lower())
    return tuple(result)


def _unsafe(token: str, following: str) -> bool:
    if token in ("from", "join") and following.startswith(("'", '"')):
        return True
    identifier = token.strip('"')
    if identifier in _DENIED or identifier.startswith(
        ("read_", "duckdb_", "pragma_", "sqlite_", "pg_")
    ):
        return True
    if following == "(" and (token[:1].isalpha() or token.startswith(("_", '"'))):
        return identifier not in _FUNCTIONS
    return False


def validate_readonly_sql(sql: str) -> EvalResult[NonEmptyStr]:
    statement = sql.strip()
    if not statement:
        return Error(
            SchemaUsageError(
                reason_code="empty_sql", message=static_redacted_literal("SQL is empty")
            )
        )
    tokens = _tokens(statement)
    unsafe = any(marker in statement for marker in (";", "--", "/*", "*/", "$", "\\"))
    if (
        unsafe
        or not tokens
        or tokens[0] not in ("select", "with")
        or any(
            _unsafe(t, following) for t, following in zip(tokens, (*tokens[1:], ""), strict=True)
        )
    ):
        return Error(
            IsolationTamperError(
                reason_code="sql_not_readonly",
                message=static_redacted_literal("SQL is outside the read-only query contract"),
            )
        )
    return Ok(statement)
