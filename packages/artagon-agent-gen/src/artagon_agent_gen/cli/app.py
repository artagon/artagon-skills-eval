"""Hardened lazy Typer root CLI with cold-start import isolation and unified exit mapping."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, ClassVar, Final, Protocol, cast, runtime_checkable

import typer
from typer._click.core import Command as ClickCommand, Context as ClickContext
from typer._click.formatting import HelpFormatter as ClickHelpFormatter
from typer.core import TyperGroup
from typer.main import get_command as get_typer_command

CLI_VERSION: Final[str] = "2.2.0"
_EXIT_OK: Final[int] = 0
_EXIT_VALIDATION: Final[int] = 2
_EXIT_INTERRUPTED: Final[int] = 130
_PROG_NAME: Final[str] = "agent-gen"


@runtime_checkable
class _HasTrustFlags(Protocol):
    @property
    def trust_python_dsl(self) -> bool: ...
    @property
    def trust_bundled_hooks(self) -> bool: ...
    @property
    def trust_project_stdio_mcp(self) -> bool: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class LazySubcommandSpec:
    """Static descriptor for a lazily imported CLI subcommand or Typer sub-app."""

    import_path: str
    help_text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RootTrustFlags:
    """Operator-supplied fail-closed root CLI trust flags."""

    trust_python_dsl: bool = False
    trust_bundled_hooks: bool = False
    trust_project_stdio_mcp: bool = False


_ROOT_SPECS: Final[tuple[tuple[str, str, str], ...]] = (
    ("compile", "agents:compile_app", "Compile a v2 agent spec and write artifacts."),
    ("check", "agents:check_app", "Check generated artifacts against disk (exit 10)."),
    ("validate", "inspect:validate_app", "Validate spec schema, policies, and compilation."),
    ("inspect", "inspect:inspect_app", "Inspect agents, policies, tools, and artifacts."),
    ("targets", "targets:targets_app", "List compilation targets and harness matrix."),
    ("schema", "schema:schema_app", "Export deterministic Draft 2020-12 JSON Schema."),
    ("mcp", "mcp:mcp_app", "MCP servers, permissions, and per-provider sync."),
    ("skills", "skills:skills_app", "Validate, compile, check, inspect, and pack skills."),
    ("hooks", "hooks:hooks_app", "Compile, check, validate, and export hook bundles."),
    ("rules", "rules:rules_app", "Compile, check, validate, and export workspace rules."),
    ("plugins", "plugins:plugins_app", "Compile, check, validate, and export plugins."),
    ("lint", "lint:lint_app", "Lint skills, plugins, Markdown trees, and specs."),
)


def _load_lazy_command(spec: LazySubcommandSpec) -> ClickCommand:
    module_name, sep, attr_name = spec.import_path.partition(":")
    if not sep or not module_name or not attr_name:
        raise ValueError(f"Invalid lazy subcommand import path: {spec.import_path!r}")
    module = importlib.import_module(module_name)
    target = cast("object", getattr(module, attr_name))
    if isinstance(target, typer.Typer):
        return get_typer_command(target)
    if isinstance(target, ClickCommand):
        return target
    raise TypeError(f"Lazy subcommand target {spec.import_path!r} is not a Typer or Click command")


def _truncate_help(text: str, limit: int) -> str:
    clean = " ".join(text.split())
    if limit <= 3 or len(clean) <= limit:
        return clean
    return f"{clean[: limit - 3].rstrip()}..."


class LazyTyperGroup(TyperGroup):
    """TyperGroup rendering --help from static metadata without importing lazy subcommands."""

    lazy_subcommands: ClassVar[Mapping[str, LazySubcommandSpec]] = {}

    def list_commands(self, ctx: ClickContext) -> list[str]:
        """Return eager and lazy subcommand names in deterministic registration order."""
        eager = super().list_commands(ctx)
        seen = set(eager)
        combined = list(eager)
        for name in self.lazy_subcommands:
            if name not in seen:
                combined.append(name)
                seen.add(name)
        return combined

    def get_command(self, ctx: ClickContext, cmd_name: str) -> ClickCommand | None:
        """Resolve eager command first, then import lazy subcommand on dispatch only."""
        eager = super().get_command(ctx, cmd_name)
        if eager is not None:
            return eager
        spec = self.lazy_subcommands.get(cmd_name)
        return None if spec is None else _load_lazy_command(spec)

    def _collect_help_entries(self, ctx: ClickContext) -> list[tuple[str, str]]:
        entries: list[tuple[str, str]] = []
        eager_names = set(super().list_commands(ctx))
        for name in self.list_commands(ctx):
            if name in eager_names:
                cmd = super().get_command(ctx, name)
                if cmd is not None and not cmd.hidden:
                    entries.append((name, cmd.short_help or cmd.help or ""))
                continue
            spec = self.lazy_subcommands.get(name)
            if spec is not None:
                entries.append((name, spec.help_text))
        return entries

    def format_commands(self, ctx: ClickContext, formatter: ClickHelpFormatter) -> None:
        """Render command help directly from static lazy_subcommands without importing modules."""
        entries = self._collect_help_entries(ctx)
        if not entries:
            return
        max_name = max(len(name) for name, _ in entries)
        limit = max(20, formatter.width - 6 - max_name)
        rows = [(name, _truncate_help(help_text, limit)) for name, help_text in entries]
        with formatter.section("Commands"):
            formatter.write_dl(rows)


class RootLazyGroup(LazyTyperGroup):
    """Root `agent-gen` command group lazily wiring all v2.1 top-level verbs."""

    lazy_subcommands: ClassVar[Mapping[str, LazySubcommandSpec]] = {
        name: LazySubcommandSpec(
            import_path=f"artagon_agent_gen.cli.commands.{target}",
            help_text=help_text,
        )
        for name, target, help_text in _ROOT_SPECS
    }


def make_hardened_typer(
    *,
    name: str | None = None,
    help_text: str | None = None,
    cls: type[TyperGroup] = LazyTyperGroup,
) -> typer.Typer:
    """Create a hardened Typer app disabling rich tracebacks, locals, markup, and completions."""
    return typer.Typer(
        name=name,
        help=help_text,
        cls=cls,
        pretty_exceptions_enable=False,
        pretty_exceptions_show_locals=False,
        rich_markup_mode=None,
        add_completion=False,
        no_args_is_help=True,
    )


app: Final[typer.Typer] = make_hardened_typer(
    name="agent-gen",
    help_text="Multi-harness agent, skill, hook, plugin, NTM, CAO, and MCP compiler.",
    cls=RootLazyGroup,
)


def _flush_write(stream_is_err: bool, text: str) -> None:
    stream = sys.stderr if stream_is_err else sys.stdout
    _ = stream.write(text)
    _ = stream.flush()


def _version_callback(value: bool) -> None:
    if value:
        _flush_write(False, f"agent-gen {CLI_VERSION}\n")
        raise typer.Exit(code=_EXIT_OK)


_VerOpt = Annotated[
    bool,
    typer.Option(
        "--version", "-V", callback=_version_callback, is_eager=True, help="Show version."
    ),
]
_DslOpt = Annotated[
    bool, typer.Option("--allow-python-dsl", help="Allow executing confined Python DSL specs.")
]
_HooksOpt = Annotated[
    bool, typer.Option("--allow-bundled-hooks", help="Allow emitting executable bundled hooks.")
]
_StdioOpt = Annotated[
    bool, typer.Option("--allow-project-stdio-mcp", help="Allow project stdio MCP commands.")
]


@app.callback()
def root_callback(
    ctx: typer.Context,
    version: _VerOpt = False,
    allow_python_dsl: _DslOpt = False,
    allow_bundled_hooks: _HooksOpt = False,
    allow_project_stdio_mcp: _StdioOpt = False,
) -> None:
    """Configure fail-closed operator trust flags on the root Click context."""
    _ = version
    ctx.obj = RootTrustFlags(
        trust_python_dsl=allow_python_dsl,
        trust_bundled_hooks=allow_bundled_hooks,
        trust_project_stdio_mcp=allow_project_stdio_mcp,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the lazy CLI; failures go to stdout as 6-key JSON (if requested) or stderr text."""
    args = list(sys.argv[1:] if argv is None else argv)
    json_mode = wants_json_output(args)
    try:
        result = cast("Callable[..., object]", app)(
            args=args, prog_name=_PROG_NAME, standalone_mode=False
        )
    except SystemExit as exc:
        return _system_exit_code(exc)
    except KeyboardInterrupt:
        return _EXIT_INTERRUPTED
    except Exception as exc:
        from artagon_agent_gen.cli.failures import handle_cli_exception

        return handle_cli_exception(json_mode, args, exc, RootLazyGroup.lazy_subcommands)
    return _result_exit_code(result)


def wants_json_output(argv: Sequence[str]) -> bool:
    """Return True if raw argv picks ``--format json``/``=json``/``-f json``/``-fjson`` pre-``--``."""
    wanted = False
    expect_value = False
    for arg in argv:
        if expect_value:
            wanted, expect_value = arg == "json", False
        elif arg == "--":
            break
        elif arg in {"--format", "-f"}:
            expect_value = True
        elif arg.startswith("--format="):
            wanted = arg.removeprefix("--format=") == "json"
        elif arg.startswith("-f") and not arg.startswith("--"):
            wanted = arg.removeprefix("-f") == "json"
    return wanted


def _system_exit_code(exc: SystemExit) -> int:
    if exc.code is None:
        return _EXIT_OK
    return int(exc.code) if isinstance(exc.code, int) else _EXIT_VALIDATION


def _result_exit_code(result: object) -> int:
    """Map non-standalone Click results (Exit code int or command return) to an exit code."""
    if isinstance(result, int) and not isinstance(result, bool):
        return result
    return _EXIT_OK


v2_main = main


def extract_root_trust_flags(ctx: typer.Context) -> RootTrustFlags:
    """Read operator trust flags from a Typer context, failing closed to all-False defaults."""
    obj = cast("object", ctx.obj)
    if isinstance(obj, RootTrustFlags):
        return obj
    if isinstance(obj, _HasTrustFlags):
        return RootTrustFlags(
            trust_python_dsl=bool(obj.trust_python_dsl),
            trust_bundled_hooks=bool(obj.trust_bundled_hooks),
            trust_project_stdio_mcp=bool(obj.trust_project_stdio_mcp),
        )
    return RootTrustFlags()


__all__ = [
    "CLI_VERSION",
    "LazySubcommandSpec",
    "LazyTyperGroup",
    "RootLazyGroup",
    "RootTrustFlags",
    "app",
    "extract_root_trust_flags",
    "main",
    "make_hardened_typer",
    "v2_main",
    "wants_json_output",
]
