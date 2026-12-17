"""Unified and standalone plugin CLI contracts and live QMD golden parity."""

from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path
from typing import cast

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from artagon_agent_gen.cli.commands.plugins import plugins_app
from artagon_agent_gen.domain.templates.marketplace import (
    GitHubMarketplaceSource,
    MarketplacePluginEntry,
    MarketplaceSpec,
)
from artagon_agent_gen.domain.templates.plugins import (
    DEFAULT_PLUGIN_MANIFEST_FORMATS,
    MANIFEST_FORMAT_PATHS,
    PluginManifestFormat,
    PluginManifestSpec,
)
from artagon_agent_gen.shell.loaders.agents import load_agent_bundle
from artagon_agent_gen.shell.loaders.skills import load_apm_manifest
from artagon_agent_gen.shell.templates.manifests import build_manifest_payload
from artagon_agent_gen.shell.templates.marketplace import (
    build_claude_marketplace_payload,
    build_codex_marketplace_payload,
)
from artagon_agent_gen.shims.parsing import split_frontmatter

RUN = CliRunner()
QMD = Path(__file__).resolve().parent / "fixtures" / "upstream" / "qmd_plugin"


def _run(*args: str, code: int = 0) -> dict[str, object]:
    res = RUN.invoke(plugins_app, [*args, "-f", "json"])
    assert res.exit_code == code, (res.output, res.exception)
    doc: dict[str, object] = json.loads(res.stdout)
    return doc


def test_qmd_unified_compile_and_live_check(tmp_path: Path) -> None:
    base = json.loads((QMD / "plugin.json").read_text())
    overrides: dict[str, object] = {}
    for fmt in DEFAULT_PLUGIN_MANIFEST_FORMATS:
        native = json.loads((QMD / MANIFEST_FORMAT_PATHS[fmt]).read_text())
        overrides[fmt.value] = {
            k: native.get(k) for k in ("description", "author", "repository", "license", "skills")
        }
    iface = json.loads((QMD / ".codex-plugin/plugin.json").read_text())["interface"]
    manifest = {
        "name": base["name"],
        "version": base["version"],
        "description": base["description"],
        "skills_paths": ["skills"],
        "author": base["author"],
        "repository": base["repository"],
        "license": "MIT",
        "format_overrides": overrides,
        "codex_interface": iface,
    }
    agents = load_agent_bundle(QMD / "agent-gen/agents.yaml")
    spec = tmp_path / "plugin.json"
    spec.write_text(
        json.dumps({"manifest": manifest, "agents": agents.model_dump(mode="json", by_alias=True)})
    )
    out = tmp_path / "out"
    _run("compile", str(spec), "-o", str(out))
    golden = Path(__file__).parent / "fixtures/golden_v1"
    expected = json.loads((golden / "manifest.json").read_text())["suites"]["qmd_agents"]["files"]
    assert len(expected) == 16
    for rel, meta in expected.items():
        assert (out / rel).read_bytes() == (golden / meta["fixture_file"]).read_bytes()
    for fmt in DEFAULT_PLUGIN_MANIFEST_FORMATS:
        rel = MANIFEST_FORMAT_PATHS[fmt]
        assert (out / rel).read_bytes() == (QMD / rel).read_bytes()
    _run("check", str(spec), "-o", str(QMD))


@pytest.mark.parametrize(
    ("family", "target", "output"),
    [("commands", "gemini", ".gemini/commands/demo.toml"), ("rules", "codex", "AGENTS.md")],
)
def test_standalone_cycle(tmp_path: Path, family: str, target: str, output: str) -> None:
    item: dict[str, object] = {
        "slug": "demo",
        "description": "Demonstrate",
        "body": {"kind": "markdown", "markdown": "Work."},
        "targets": [target],
    }
    if family == "rules":
        item["activation"] = {"kind": "always"}
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "name": "demo",
                family: [item],
                "schema_version": ("command-gen/v1" if family == "commands" else "rule-gen/v1"),
            }
        )
    )
    out = tmp_path / "project"
    _run(family, "validate", str(spec))
    args = (str(spec), "-o", str(out))
    assert _run(family, "compile", *args, "--dry-run", "--diff", "--stat")["stat"] == {
        "missing": 2 if family == "rules" else 1
    }
    assert not out.exists()
    _run(family, "compile", *args)
    _run(family, "check", *args)
    (out / output).write_text("drift")
    changed = _run(family, "check", *args, "--stat", "--no-diff", code=10)
    assert changed["stat"] == {"modified": 1}
    assert '"diff": null' in json.dumps(changed["drifts"])


def test_nested_skills_apm_mcp_and_extra_formats(tmp_path: Path) -> None:
    spec = tmp_path / "plugin.json"
    skill = {
        "frontmatter": {"name": "sample", "description": "Use when reviewing examples."},
        "body": {"kind": "markdown", "markdown": "# Sample"},
        "targets": ["agent_skills"],
    }
    spec.write_text(
        json.dumps(
            {
                "manifest": {
                    "name": "sample",
                    "version": "1.0.0",
                    "description": "Sample",
                    "extra_formats": ["gemini_extension"],
                },
                "skills": {"name": "sample", "skills": [skill]},
                "apm": {"name": "sample", "version": "1.0.0"},
                "mcp": {
                    "scope": {"kind": "project"},
                    "providers": ["claude"],
                    "servers": {"docs": {"transport": "http", "url": "https://example.org/mcp"}},
                },
            }
        )
    )
    out = tmp_path / "out"
    _run("compile", str(spec), "-o", str(out))
    _run("check", str(spec), "-o", str(out))
    for rel in (
        "gemini-extension.json",
        "skills/sample/SKILL.md",
        "apm.lock.yaml",
        "apm.exports.json",
        ".mcp.json",
    ):
        assert (out / rel).is_file(), rel


def test_marketplace_source_variants() -> None:
    ok = GitHubMarketplaceSource.model_validate(
        {"kind": "github", "repo": "Mixed.Case_1", "owner": "Org_1"}
    )
    assert ok.repo == "Mixed.Case_1"
    for invalid in (".", "..", "invalid\n"):
        with pytest.raises(ValidationError):
            GitHubMarketplaceSource.model_validate(
                {"kind": "github", "owner": invalid, "repo": "A"}
            )
    market = MarketplaceSpec.model_validate(
        {
            "name": "gallery",
            "owner": {"name": "Org"},
            "plugins": [
                {
                    "name": "sample",
                    "source": {"kind": "https_url", "url": "https://example.org/repo"},
                }
            ],
        }
    )
    for build in (build_claude_marketplace_payload, build_codex_marketplace_payload):
        assert "https://example.org/repo" in json.dumps(build(market))
    with pytest.raises(ValidationError):
        MarketplacePluginEntry.model_validate(
            {"name": "sample", "source": {"kind": "https_url", "url": "http://example.org/repo"}}
        )


def _qmd_skill(path: Path) -> dict[str, object]:
    meta, body = split_frontmatter((path / "SKILL.md").read_text())
    frontmatter = cast("dict[str, object]", yaml.safe_load(meta))
    frontmatter["license"] = {"kind": "spdx", "spdx_id": frontmatter["license"]}
    sidecar = path / "agents/openai.yaml"
    resources: list[dict[str, object]] = []
    for resource in sorted(path.rglob("*")):
        if not resource.is_file() or resource == sidecar or resource == path / "SKILL.md":
            continue
        rel = resource.relative_to(path).as_posix()
        resources.append(
            {
                "rel_path": rel,
                "content": resource.read_text(),
                "category": "script" if rel.startswith("scripts/") else "reference",
                "executable": bool(resource.stat().st_mode & stat.S_IXUSR),
            }
        )
    return {
        "frontmatter": frontmatter,
        "body": {"kind": "markdown", "markdown": body},
        "resources": resources,
        "sidecar": yaml.safe_load(sidecar.read_text()),
        "targets": ["agent_skills"],
    }


def test_all_qmd_skill_files_and_apm_inventory(tmp_path: Path) -> None:
    apm = load_apm_manifest(QMD / "apm.yml")
    spec = tmp_path / "plugin.json"
    spec.write_text(
        json.dumps(
            {
                "manifest": {
                    "name": str(apm.name),
                    "version": apm.version,
                    "description": apm.description,
                },
                "agents": load_agent_bundle(QMD / "agent-gen/agents.yaml").model_dump(
                    mode="json", by_alias=True
                ),
                "skills": {
                    "name": str(apm.name),
                    "skills": [_qmd_skill(path) for path in sorted((QMD / "skills").iterdir())],
                },
                "apm": apm.model_dump(mode="json", by_alias=True),
            }
        )
    )
    out = tmp_path / "out"
    _run("compile", str(spec), "-o", str(out))
    _run("check", str(spec), "-o", str(out))
    inventory = json.loads((out / "apm.exports.json").read_text())["package_files"]
    canonical = {str(p.relative_to(QMD)) for p in (QMD / "skills").rglob("*") if p.is_file()}
    assert {record["path"] for record in inventory} == canonical
    for record in inventory:
        path = record["path"]
        artifact = (out / path).read_bytes()
        assert hashlib.sha256(artifact).hexdigest() == record["sha256"]
        original = (QMD / path).read_bytes()
        if path.endswith("/SKILL.md"):
            expected_meta, expected_body = split_frontmatter(original.decode())
            meta, body = split_frontmatter(artifact.decode())
            assert yaml.safe_load(meta) == yaml.safe_load(expected_meta)
            assert body.strip() == expected_body.strip()
        elif path.endswith("/agents/openai.yaml"):
            assert yaml.safe_load(artifact) == yaml.safe_load(original)
        else:
            assert artifact == original


def test_partial_override_round_trip_preserves_shared_metadata() -> None:
    spec = PluginManifestSpec.model_validate(
        {
            "name": "demo",
            "version": "1.0.0",
            "description": "Default",
            "author": {"name": "Owner"},
            "format_overrides": {"claude": {"description": "Claude"}, "codex": {"author": None}},
        }
    )
    reloaded = PluginManifestSpec.model_validate_json(spec.model_dump_json())
    assert build_manifest_payload(reloaded, PluginManifestFormat.CLAUDE)["author"] == {
        "name": "Owner"
    }
    assert build_manifest_payload(reloaded, PluginManifestFormat.CLAUDE)["description"] == "Claude"
    assert "author" not in build_manifest_payload(reloaded, PluginManifestFormat.CODEX)
