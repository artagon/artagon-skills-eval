"""WP2 D5/D6: data-driven catalog fleet policy, `--tool-groups`, and `mcp schema --format`."""

from __future__ import annotations

import importlib.resources
import json
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from artagon_agent_gen.cli.commands.mcp import mcp_app
from artagon_agent_gen.domain.config.scope import UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.mcp.catalog import McpToolGroupsCatalog
from artagon_agent_gen.domain.mcp.fleet import (
    DEFAULT_MCP_FLEET_POLICY,
    McpFleetPolicy,
    McpWorkspaceMarker,
)
from artagon_agent_gen.domain.mcp.policy import (
    DISABLED_RESEARCH_MCP_SERVERS,
    MCP_CLI_DOCS_SERVERS,
    MCP_PROJECT_ONLY_SERVERS,
    McpPolicySpec,
    expand_server_aliases,
)
from artagon_agent_gen.shell.loaders.mcp import load_tool_groups_catalog
from artagon_agent_gen.shell.mcp._fleet_gates import assert_fleet_scope_gates

_TAVILY_URL = "http://127.0.0.1:8090/servers/tavily/mcp"


def _bundled_catalog_doc() -> dict[str, Any]:
    bundled = importlib.resources.files("artagon_agent_gen.shell.mcp.data").joinpath(
        "mcp-tool-groups.json"
    )
    return cast("dict[str, Any]", json.loads(bundled.read_text(encoding="utf-8")))


def _write_catalog(path: Path, fleet: dict[str, object]) -> Path:
    doc = _bundled_catalog_doc()
    doc["fleet_policy"] = fleet
    path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    return path


def _write_user_spec(path: Path) -> Path:
    doc = {
        "scope": {"kind": "user"},
        "providers": ["claude"],
        "servers": {"tavily": {"transport": "http", "url": _TAVILY_URL}},
    }
    path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    return path


def _invoke_json(*args: str, env: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(mcp_app, [*args, "--format", "json"], env=env)
    return result.exit_code, cast("dict[str, Any]", json.loads(result.stdout))


def test_bundled_catalog_fleet_policy_reproduces_legacy_constants() -> None:
    assert "fleet_policy" not in _bundled_catalog_doc()
    catalog = load_tool_groups_catalog()
    assert isinstance(catalog, McpToolGroupsCatalog)
    fleet = catalog.fleet_policy
    assert fleet == DEFAULT_MCP_FLEET_POLICY
    assert fleet.disabled_names() == {"google-devknowledge", "gemini-search"}
    assert fleet.project_only_names() == {"serena", "idea", "ast-grep"}
    assert set(DISABLED_RESEARCH_MCP_SERVERS) == fleet.disabled_names()
    assert set(MCP_PROJECT_ONLY_SERVERS) == fleet.project_only_names()
    assert [str(marker.server) for marker in fleet.workspace_markers] == [
        "serena",
        "ast-grep",
        "idea",
        "context7",
    ]
    expanded = expand_server_aliases(("cli-docs", "context7", "openai-docs"))
    assert expanded == (*MCP_CLI_DOCS_SERVERS, "context7")
    assert expanded == ("claude-code-docs", "openai-docs", "github-docs", "context7")


def test_fleet_policy_data_extends_but_never_relaxes_the_baseline(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        _ = McpFleetPolicy.model_validate({"disabled_servers": ["tavily"]})
    with pytest.raises(ValidationError):
        _ = McpFleetPolicy.model_validate({"project_only_servers": ["serena"]})
    with pytest.raises(ValidationError):
        _ = McpWorkspaceMarker.model_validate({"server": "github"})
    with pytest.raises(ValidationError):
        _ = McpFleetPolicy.model_validate({"allow_everything": True})

    relaxed = _write_catalog(tmp_path / "relaxed.json", {"disabled_servers": []})
    with pytest.raises(DomainError) as exc_info:
        _ = load_tool_groups_catalog(relaxed)
    assert exc_info.value.exit_code is ExitCode.VALIDATION

    custom = McpFleetPolicy.model_validate(
        {
            "disabled_servers": ["google-devknowledge", "gemini-search", "tavily"],
            "project_only_servers": ["serena", "idea", "ast-grep", "github"],
            "server_aliases": {"search": ["tavily", "exa"]},
        }
    )
    assert custom.expand_aliases(("search", "exa", "cli-docs")) == ("tavily", "exa", "cli-docs")
    policy = McpPolicySpec.model_validate({"include": ["search"], "exclude": ["exa"]})
    assert policy.expanded_include(custom) == ("tavily", "exa")
    assert policy.expanded_include() == ("search",)
    assert policy.expanded_exclude(custom) == ("exa",)

    assert_fleet_scope_gates(UserScope(kind="user"), ("context7",), custom)
    for names in (("tavily",), ("github",)):
        with pytest.raises(DomainError) as denied:
            assert_fleet_scope_gates(UserScope(kind="user"), names, custom)
        assert denied.value.reason_code is ReasonCode.POLICY_VIOLATION
    assert_fleet_scope_gates(None, ("github",), custom)
    assert_fleet_scope_gates(UserScope(kind="user"), ("tavily", "github"), DEFAULT_MCP_FLEET_POLICY)


def test_tool_groups_flag_and_env_path_drive_sync_fleet_gates(tmp_path: Path) -> None:
    spec = _write_user_spec(tmp_path / "spec.json")
    root = tmp_path / "missing-root"
    catalog = _write_catalog(
        tmp_path / "groups.json",
        {"disabled_servers": ["google-devknowledge", "gemini-search", "tavily"]},
    )
    base = ("sync", "--spec", str(spec), "-o", str(root), "--dry-run")

    code, payload = _invoke_json(*base)
    assert code == int(ExitCode.OK), payload

    code, payload = _invoke_json(*base, "--tool-groups", str(catalog))
    assert code == int(ExitCode.POLICY)
    assert payload["reason_code"] == ReasonCode.POLICY_VIOLATION.value
    assert "disabled by fleet policy" in json.dumps(payload)

    code, payload = _invoke_json(*base, env={"MCP_TOOL_GROUPS_PATH": str(catalog)})
    assert code == int(ExitCode.POLICY)
    assert payload["reason_code"] == ReasonCode.POLICY_VIOLATION.value

    code, payload = _invoke_json(
        "check", "--spec", str(spec), "-o", str(tmp_path), "--tool-groups", str(catalog)
    )
    assert code == int(ExitCode.POLICY)
    assert not root.exists()


def test_tool_groups_workspace_markers_drive_init_detection(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "WP2-MARKER").write_text("marker\n", encoding="utf-8")
    (proj / "pom.xml").write_text("<project/>\n", encoding="utf-8")
    catalog = _write_catalog(
        tmp_path / "groups.json",
        {"workspace_markers": [{"server": "github", "any_files": ["WP2-MARKER"]}]},
    )
    base = ("init", "--project", str(proj), "--detect", "--dry-run")

    code, payload = _invoke_json(*base)
    assert code == int(ExitCode.OK), payload
    assert "idea" in payload["policy"]["include"]
    assert "github" not in payload["policy"]["include"]

    baseline = set(payload["policy"]["include"]) - {"idea"}

    code, payload = _invoke_json(*base, "--tool-groups", str(catalog))
    assert code == int(ExitCode.OK), payload
    assert set(payload["policy"]["include"]) == baseline | {"github"}

    code, payload = _invoke_json(*base, env={"MCP_TOOL_GROUPS_PATH": str(catalog)})
    assert code == int(ExitCode.OK), payload
    assert set(payload["policy"]["include"]) == baseline | {"github"}
    assert not (proj / ".mcp-policy.json").exists()


def test_mcp_schema_format_json_envelope_and_text_parity(tmp_path: Path) -> None:
    runner = CliRunner()
    for scope in ("bundle", "policy", "tool-groups"):
        text = runner.invoke(mcp_app, ["schema", "--scope", scope])
        assert text.exit_code == int(ExitCode.OK), text.output
        raw_schema = json.loads(text.stdout)
        assert raw_schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"

        for flag in ("--format", "-f"):
            enveloped = runner.invoke(mcp_app, ["schema", "--scope", scope, flag, "json"])
            assert enveloped.exit_code == int(ExitCode.OK), enveloped.output
            payload = json.loads(enveloped.stdout)
            assert payload == {
                "ok": True,
                "command": "mcp schema",
                "exit_code": 0,
                "scope": scope,
                "schema": raw_schema,
            }
            assert enveloped.stdout == json.dumps(payload, indent=2, sort_keys=True) + "\n"

    tool_groups_schema = json.loads(
        runner.invoke(mcp_app, ["schema", "--scope", "tool-groups"]).stdout
    )
    assert "fleet_policy" in tool_groups_schema["properties"]
    assert "fleet_policy" not in tool_groups_schema.get("required", [])

    out_path = tmp_path / "schema.json"
    written = runner.invoke(
        mcp_app, ["schema", "--scope", "policy", "-o", str(out_path), "-f", "json"]
    )
    assert written.exit_code == int(ExitCode.OK), written.output
    payload = json.loads(written.stdout)
    assert payload["output"] == str(out_path)
    assert "schema" not in payload
    assert json.loads(out_path.read_text(encoding="utf-8"))["$schema"].endswith("2020-12/schema")

    bad = runner.invoke(mcp_app, ["schema", "--scope", "nope", "-f", "json"])
    assert bad.exit_code != int(ExitCode.OK)
