"""Static guards for trusted Waza `code` expressions and `program` grader commands."""

from __future__ import annotations

import ast
import re
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_waza._errors import schema_error, tamper_error

_ALLOWED_NODES: Final[tuple[type[ast.AST], ...]] = (
    ast.Expression,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.BinOp,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.Mod,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.Compare,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
    ast.IfExp,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.Attribute,
    ast.Subscript,
    ast.Call,
    ast.Tuple,
    ast.List,
)
_ALLOWED_CALLS: Final[frozenset[str]] = frozenset(
    {"len", "any", "all", "min", "max", "sum", "str", "int", "float", "bool", "abs", "round"}
)
_ALLOWED_METHODS: Final[frozenset[str]] = frozenset(
    {"startswith", "endswith", "lower", "upper", "strip", "count", "find", "split", "get"}
)
_FORBIDDEN_ATTR_PREFIXES: Final[tuple[str, ...]] = ("_", "gi_", "cr_", "ag_", "f_", "tb_")
_FORBIDDEN_ATTRS: Final[frozenset[str]] = frozenset(
    {"mro", "subclasses", "func_globals", "func_code"}
)
_INTERPRETERS: Final[frozenset[str]] = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "dash",
        "ksh",
        "fish",
        "csh",
        "tcsh",
        "env",
        "python",
        "pwsh",
        "powershell",
        "cmd",
        "node",
        "perl",
        "ruby",
        "pypy",
        "awk",
        "gawk",
        "xargs",
        "find",
        "uv",
        "npx",
        "deno",
        "bun",
        "osascript",
        "lua",
        "php",
    }
)
_PYTHON_RE: Final[re.Pattern[str]] = re.compile(r"^python\d+(?:\.\d+)?t?$")
_PYPY_RE: Final[re.Pattern[str]] = re.compile(r"^pypy\d*(?:\.\d+)*$")
_EXEC_SUFFIXES: Final[tuple[str, ...]] = (".exe", ".bat", ".cmd", ".com", ".ps1")
MAX_CODE_EXPRESSION_CHARS: Final[int] = 4096


def _attr_ok(attr: str) -> bool:
    return not attr.startswith(_FORBIDDEN_ATTR_PREFIXES) and attr not in _FORBIDDEN_ATTRS


def _call_ok(node: ast.Call) -> bool:
    if node.keywords:
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in _ALLOWED_CALLS
    if isinstance(func, ast.Attribute):
        return func.attr in _ALLOWED_METHODS
    return False


def _node_ok(node: ast.AST) -> bool:
    if not isinstance(node, _ALLOWED_NODES):
        return False
    if isinstance(node, ast.Name):
        return not node.id.startswith("_")
    if isinstance(node, ast.Attribute):
        return _attr_ok(node.attr)
    if isinstance(node, ast.Call):
        return _call_ok(node)
    return True


def validate_code_expression(source: str) -> EvalResult[str]:
    """Allow only side-effect-free comparison expressions over allowlisted calls."""
    if not source.strip() or len(source) > MAX_CODE_EXPRESSION_CHARS:
        return Error(schema_error("invalid_waza_task"))
    try:
        tree = ast.parse(source, mode="eval")
    except (SyntaxError, ValueError, RecursionError):
        return Error(schema_error("invalid_waza_task"))
    if all(_node_ok(node) for node in ast.walk(tree)):
        return Ok(source)
    return Error(tamper_error("unsafe_waza_code_expression"))


def validate_program_command(argv: tuple[str, ...]) -> EvalResult[tuple[str, ...]]:
    """Reject empty, NUL-bearing, shell-wrapped, or interpreter-launched program graders."""
    if not argv or not argv[0].strip() or "\0" in argv[0]:
        return Error(schema_error("invalid_waza_task"))
    if _is_interpreter(argv[0]):
        return Error(tamper_error("unsafe_shell_python_grader"))
    if any(not arg or "\0" in arg for arg in argv[1:]):
        return Error(schema_error("invalid_waza_task"))
    return Ok(argv)


def _is_interpreter(raw: str) -> bool:
    exe = raw.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in _EXEC_SUFFIXES:
        if exe.endswith(suffix):
            exe = exe[: -len(suffix)]
            break
    return (
        exe in _INTERPRETERS
        or _PYTHON_RE.fullmatch(exe) is not None
        or _PYPY_RE.fullmatch(exe) is not None
    )
