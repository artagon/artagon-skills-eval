"""Offline package checks for artagon-qmd; no live CLI/daemon execution or host mutations."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
SKILLS = {
    "qmd-search",
    "qmd-setup",
    "qmd-troubleshoot",
}
AGENTS = (
    "qmd-researcher",
    "qmd-troubleshooter",
)
FORBIDDEN_LOCAL_PREFIXES = ("/Users/", "/home/", "/opt/homebrew/", "file://")
PORTABLE_MIRRORS = (
    ("docs/install-harnesses.md", "skills/qmd-setup/references/install-harnesses.md"),
)
FENCE_RE = re.compile(r"^( {0,3})(```+|~~~+)")
INLINE_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def _parse_scalar(raw: str) -> object:
    val = raw.strip()
    if val == "true":
        return True
    if val == "false":
        return False
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if val.startswith('"') and val.endswith('"'):
        return json.loads(val)
    if val.startswith("'") and val.endswith("'"):
        return val[1:-1].replace("''", "'")
    return val


NTM_PROTOCOL_LINT_RE = re.compile(
    r"fetch_inbox|macro_start_session|register_agent|send_message|acknowledge|"
    r"Agent Mail|\bACK\b|\binbox\b|ntm-swarm-event",
    re.IGNORECASE,
)
CAO_V254_ALLOWED_KEYS = frozenset(
    {
        "name",
        "description",
        "provider",
        "model",
        "role",
        "permissionMode",
        "allowedTools",
        "delegateTools",
        "skills",
        "capabilities",
        "tags",
        "mcpServers",
        "claudeConfig",
        "native_agent",
        "codexProfile",
        "codexConfig",
        "engine",
        "kiroConfig",
        "kimiSwarm",
        "kimiSwarmMaxConcurrency",
        "hermesProfile",
        "grokNativeWorkflows",
        "provider_init_timeout",
        "container",
        "prompt",
        "tools",
        "toolAliases",
        "toolsSettings",
        "resources",
        "hooks",
        "useLegacyMcpJson",
        "x-cao-source-stem",
    }
)


def parse_agent_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise AssertionError(f"{path}: missing opening YAML frontmatter delimiter")
    parts = text.split("\n---\n", 1)
    if len(parts) != 2:
        raise AssertionError(f"{path}: missing closing YAML frontmatter delimiter")
    fm_lines = parts[0].splitlines()[1:]
    body = parts[1]
    data: dict[str, object] = {}
    current_parent_key: str | None = None
    for idx, line in enumerate(fm_lines, start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("  - ") or line.startswith("- "):
            if current_parent_key is None:
                raise AssertionError(f"{path}:{idx}: list item without parent key")
            item_raw = line[4:] if line.startswith("  - ") else line[2:]
            if data[current_parent_key] is None:
                data[current_parent_key] = []
            target = data[current_parent_key]
            assert isinstance(target, list), (
                f"{path}:{idx}: mixed block container for {current_parent_key!r}"
            )
            target.append(_parse_scalar(item_raw))
            continue
        if line.startswith("  "):
            if current_parent_key is None:
                raise AssertionError(f"{path}:{idx}: nested mapping without parent key: {line!r}")
            nested_match = re.fullmatch(r"  ([A-Za-z0-9_-]+):\s+(.*)", line)
            if not nested_match:
                raise AssertionError(f"{path}:{idx}: unsupported nested YAML line: {line!r}")
            nkey, nval = nested_match.groups()
            if data[current_parent_key] is None:
                data[current_parent_key] = {}
            target_map = data[current_parent_key]
            assert isinstance(target_map, dict), (
                f"{path}:{idx}: mixed block container for {current_parent_key!r}"
            )
            if nkey in target_map:
                raise AssertionError(f"{path}:{idx}: duplicate nested key {nkey!r}")
            target_map[nkey] = _parse_scalar(nval)
            continue
        if line.startswith(" "):
            raise AssertionError(f"{path}:{idx}: unexpected indentation in frontmatter: {line!r}")
        current_parent_key = None
        match = re.fullmatch(r"([A-Za-z0-9_-]+):(?:\s+(.*))?", line)
        if not match:
            raise AssertionError(f"{path}:{idx}: unsupported YAML frontmatter line: {line!r}")
        key, raw_val = match.groups()
        if key in data:
            raise AssertionError(f"{path}:{idx}: duplicate frontmatter key {key!r}")
        if raw_val is None or raw_val == "":
            data[key] = None
            current_parent_key = key
        else:
            data[key] = _parse_scalar(raw_val)
    return data, body


def _strip_fenced_blocks(markdown: str) -> str:
    kept: list[str] = []
    fence_marker: str | None = None
    for line in markdown.splitlines():
        match = FENCE_RE.match(line)
        if fence_marker is None:
            if match:
                fence_marker = match.group(2)
                continue
            kept.append(line)
        elif (
            match
            and match.group(2)[0] == fence_marker[0]
            and len(match.group(2)) >= len(fence_marker)
        ):
            fence_marker = None
    return "\n".join(kept)


def check_local_links(directory: Path, *, check_one_level_refs: bool = False) -> None:
    resolved_dir = directory.resolve()
    refs_dir = (directory / "references").resolve()
    for path in directory.rglob("*.md"):
        prose = re.sub(r"`[^`\n]+`", "", _strip_fenced_blocks(path.read_text(encoding="utf-8")))
        for raw_link in INLINE_LINK_RE.findall(prose):
            link = raw_link.strip().split()[0] if raw_link.strip() else ""
            if not link or "://" in link or link.startswith(("#", "mailto:")):
                continue
            clean = link.split("#", 1)[0]
            if not clean:
                continue
            raw_target = path.parent / clean
            target = raw_target.resolve()
            if (
                raw_target.is_symlink()
                or not target.is_relative_to(resolved_dir)
                or not target.exists()
            ):
                raise ValueError(f"Unclosed resource link in {path.name}: {link}")
            if check_one_level_refs and path.resolve().is_relative_to(refs_dir):
                raise ValueError(
                    f"Reference file links to another local file ({path.name} -> {link})"
                )


class QmdPackageTests(unittest.TestCase):
    def test_manifests_declare_skills_without_mcp_servers_or_hooks(self) -> None:
        self.assertEqual({p.name for p in (ROOT / "skills").iterdir() if p.is_dir()}, SKILLS)
        manifests: dict[str, dict[str, object]] = {}
        for filename in (
            "plugin.json",
            ".plugin/plugin.json",
            ".claude-plugin/plugin.json",
            ".codex-plugin/plugin.json",
            ".copilot-plugin/plugin.json",
            ".kimi-plugin/plugin.json",
            "kimi.plugin.json",
        ):
            manifest = json.loads((ROOT / filename).read_text(encoding="utf-8"))
            manifests[filename] = manifest
            self.assertEqual(manifest["name"], "artagon-qmd")
            self.assertEqual(manifest["version"], "0.1.0")
            self.assertEqual(manifest["skills"], "./skills/")
            self.assertNotIn("mcpServers", manifest)
            self.assertNotIn("hooks", manifest)
        # Zero-collision manifest agent wiring.
        self.assertNotIn("$schema", manifests["plugin.json"])
        self.assertNotIn("$schema", manifests[".plugin/plugin.json"])
        self.assertNotIn("agents", manifests["plugin.json"])
        self.assertNotIn("agents", manifests[".codex-plugin/plugin.json"])
        self.assertNotIn("agents", manifests[".kimi-plugin/plugin.json"])
        self.assertNotIn("agents", manifests["kimi.plugin.json"])
        self.assertEqual(
            manifests[".claude-plugin/plugin.json"].get("agents"),
            [f"./claude/agents/{role}.md" for role in AGENTS],
        )
        self.assertEqual(
            manifests[".plugin/plugin.json"].get("agents"), "./com.github.copilot/agents/"
        )
        self.assertEqual(
            manifests[".copilot-plugin/plugin.json"].get("agents"), "./com.github.copilot/agents/"
        )
        self.assertFalse((ROOT / ".mcp.json").exists())
        self.assertFalse((ROOT / "mcp.json").exists())
        self.assertFalse((ROOT / "hooks.json").exists())
        self.assertFalse((ROOT / "bin").exists())
        self.assertFalse(any(p.is_symlink() for p in ROOT.rglob("*")))
        self.assertTrue((ROOT / "LICENSE").is_file())
        self.assertTrue((ROOT / "NOTICE").is_file())
        self.assertTrue((ROOT / "README.md").is_file())
        self.assertTrue((ROOT / "EXTENSION.md").is_file())

    def _assert_role_body_contract(self, role: str, text: str) -> None:
        for forbidden in FORBIDDEN_LOCAL_PREFIXES:
            self.assertNotIn(forbidden, text)
        self.assertNotIn("mcpServers", text)
        self.assertNotIn("[mcp_servers", text)
        self.assertIn("mutations=none", text)
        if role == "qmd-researcher":
            for needle in (
                "collections",
                "intent:",
                "lex:",
                "vec:",
                "hyde:",
                "SUPPORTED",
                "PARTIAL",
                "env -u CI qmd",
                "qmd-setup",
                "multi_get",
            ):
                self.assertIn(needle, text)
        else:
            for needle in (
                "qmd-doctor.sh",
                "env -u CI qmd doctor",
                "127.0.0.1:8181/health",
                "lsof -nP -iTCP:8181",
                "launchctl print",
                "QMD_EMBED_PARALLELISM",
                "~/Documents",
                "--dry-run",
            ):
                self.assertIn(needle, text)

    def test_multi_harness_agent_definitions_strict_and_zero_collision(self) -> None:
        # 1. Antigravity (root agents/*.md): minimal strict frontmatter {name, description, model: inherit}.
        agy_dir = ROOT / "agents"
        self.assertEqual(
            {p.name for p in agy_dir.iterdir() if p.is_file()}, {f"{r}.md" for r in AGENTS}
        )
        for role in AGENTS:
            path = agy_dir / f"{role}.md"
            fm, body = parse_agent_frontmatter(path)
            self.assertEqual(set(fm.keys()), {"name", "description", "model"})
            self.assertEqual(fm["name"], role)
            self.assertIsInstance(fm["description"], str)
            self.assertTrue(str(fm["description"]).strip())
            self.assertEqual(fm["model"], "inherit")
            self._assert_role_body_contract(role, body)

        # 2. Claude Code + Kimi Code (claude/agents/*.md): YAML lists, read-only tools, no ignored plugin fields.
        claude_dir = ROOT / "claude" / "agents"
        self.assertEqual(
            {p.name for p in claude_dir.iterdir() if p.is_file()}, {f"{r}.md" for r in AGENTS}
        )
        expected_claude_tools = {
            "qmd-researcher": [
                "Read",
                "Grep",
                "Glob",
                "Bash",
                "mcp__qmd__query",
                "mcp__qmd__get",
                "mcp__qmd__multi_get",
                "mcp__qmd__status",
                "mcp__qmd__metadata",
            ],
            "qmd-troubleshooter": [
                "Read",
                "Grep",
                "Glob",
                "Bash",
                "mcp__qmd__status",
                "mcp__qmd__metadata",
            ],
        }
        expected_claude_skills = {
            "qmd-researcher": ["qmd-search"],
            "qmd-troubleshooter": ["qmd-troubleshoot"],
        }
        for role in AGENTS:
            path = claude_dir / f"{role}.md"
            fm, body = parse_agent_frontmatter(path)
            self.assertEqual(fm["name"], role)
            self.assertEqual(fm["tools"], expected_claude_tools[role])
            self.assertEqual(fm["disallowedTools"], ["Write", "Edit", "NotebookEdit"])
            self.assertEqual(fm["model"], "inherit")
            self.assertEqual(fm["effort"], "medium")
            self.assertEqual(fm["maxTurns"], 12)
            self.assertEqual(fm["skills"], expected_claude_skills[role])
            for forbidden_key in ("permissionMode", "mcpServers", "hooks"):
                self.assertNotIn(forbidden_key, fm)
            self._assert_role_body_contract(role, body)

        # 3. GitHub Copilot CLI & VS Code (com.github.copilot/agents/*.agent.md).
        copilot_dir = ROOT / "com.github.copilot" / "agents"
        self.assertEqual(
            {p.name for p in copilot_dir.iterdir() if p.is_file()},
            {f"{r}.agent.md" for r in AGENTS},
        )
        expected_copilot_tools = {
            "qmd-researcher": [
                "read",
                "search",
                "execute",
                "qmd/query",
                "qmd/get",
                "qmd/multi_get",
                "qmd/status",
                "qmd/metadata",
            ],
            "qmd-troubleshooter": ["read", "search", "execute", "qmd/status", "qmd/metadata"],
        }
        expected_copilot_disable_model = {
            "qmd-researcher": False,
            "qmd-troubleshooter": True,
        }
        for role in AGENTS:
            path = copilot_dir / f"{role}.agent.md"
            raw = path.read_text(encoding="utf-8")
            self.assertLessEqual(len(raw), 30_000)
            fm, body = parse_agent_frontmatter(path)
            self.assertEqual(fm["name"], role)
            self.assertEqual(fm["tools"], expected_copilot_tools[role])
            self.assertIs(fm["disable-model-invocation"], expected_copilot_disable_model[role])
            self.assertIs(fm["user-invocable"], True)
            self.assertNotIn("target", fm)
            self.assertNotIn("mcp-servers", fm)
            self._assert_role_body_contract(role, body)

        # 4. OpenAI Codex standalone TOMLs (codex/agents/*.toml).
        codex_dir = ROOT / "codex" / "agents"
        self.assertEqual(
            {p.name for p in codex_dir.iterdir() if p.is_file()}, {f"{r}.toml" for r in AGENTS}
        )
        for role in AGENTS:
            path = codex_dir / f"{role}.toml"
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["name"], role)
            self.assertIsInstance(data["description"], str)
            self.assertTrue(data["description"].strip())
            self.assertEqual(data["model_reasoning_effort"], "medium")
            self.assertEqual(data["sandbox_mode"], "read-only")
            self.assertIsInstance(data["nickname_candidates"], list)
            self.assertTrue(
                all(isinstance(item, str) and item for item in data["nickname_candidates"])
            )
            self.assertNotIn("model", data)
            self.assertNotIn("mcp_servers", data)
            instructions = data["developer_instructions"]
            self.assertIsInstance(instructions, str)
            self._assert_role_body_contract(role, instructions)

    def test_canonical_agent_gen_check_and_ntm_cao_outputs(self) -> None:
        spec_path = ROOT / "agent-gen" / "agents.yaml"
        self.assertTrue(spec_path.is_file())
        launcher = REPO_ROOT / "tools" / "agent-gen" / "scripts" / "agent-gen.py"
        self.assertTrue(launcher.is_file())

        # 1. Zero-drift check from canonical template across all targets + manifest sync.
        check_proc = subprocess.run(
            [
                os.environ.get("PYTHON", "python3"),
                "-B",
                str(launcher),
                "check",
                str(spec_path),
                "-o",
                str(ROOT),
                "--sync-manifests",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            check_proc.returncode,
            0,
            f"agent-gen check failed:\nSTDOUT:\n{check_proc.stdout}\nSTDERR:\n{check_proc.stderr}",
        )

        # 2. NTM Stage-1 composable persona parts (assets/personas/*.md).
        personas_dir = ROOT / "assets" / "personas"
        self.assertEqual(
            {p.name for p in personas_dir.iterdir() if p.is_file()}, {f"{r}.md" for r in AGENTS}
        )
        for role in AGENTS:
            part_path = personas_dir / f"{role}.md"
            raw_bytes = part_path.read_bytes()
            self.assertLessEqual(
                len(raw_bytes), 4096, f"{part_path} exceeds 4096 B NTM Stage-1 cap"
            )
            text = raw_bytes.decode("utf-8")
            self.assertNotIn("\r", text)
            self.assertFalse(
                text.startswith("---\n"), f"{part_path} must not contain YAML frontmatter"
            )
            self.assertIsNone(
                NTM_PROTOCOL_LINT_RE.search(text),
                f"{part_path} contains forbidden NTM transport token",
            )
            self._assert_role_body_contract(role, text)

        # Validate generated Stage-1 persona parts through the real repo scripts/lib/ntm_personas.py oracle.
        ntm_oracle_path = REPO_ROOT / "scripts" / "lib" / "ntm_personas.py"
        self.assertTrue(ntm_oracle_path.is_file())
        ntm_spec = importlib.util.spec_from_file_location(
            "ntm_personas_qmd_oracle", ntm_oracle_path
        )
        self.assertIsNotNone(ntm_spec)
        assert ntm_spec is not None and ntm_spec.loader is not None
        ntm_mod = importlib.util.module_from_spec(ntm_spec)
        ntm_spec.loader.exec_module(ntm_mod)
        with tempfile.TemporaryDirectory(prefix="qmd-ntm-oracle-") as tmp:
            fake_repo = Path(tmp) / "repo"
            snap_base = Path(tmp) / "snaps"
            fake_repo.mkdir()
            snap_base.mkdir()
            compiled = ntm_mod.compile_personas(
                spec="cc=1#qmd-researcher,cod=1#qmd-troubleshooter",
                lanes_file="",
                plugin_personas_dir=str(personas_dir),
                user_personas_dir="",
                repo_root=str(fake_repo),
                session="qmd--r1",
                project_name="qmd",
                allow_project_personas=False,
                snapshot_base=str(snap_base),
            )
            self.assertEqual(compiled["schema"], "ntm-personas-compiled/v1")
            lanes_by_role = {lane["role"]: lane for lane in compiled["show_personas"]["lanes"]}
            self.assertEqual(set(lanes_by_role.keys()), set(AGENTS))
            for role in AGENTS:
                self.assertGreater(lanes_by_role[role]["bytes"], 0)
                self.assertLessEqual(lanes_by_role[role]["bytes"], 4096)

        # 3. Native NTM personas.toml.
        ntm_toml_path = ROOT / "ntm" / "personas.toml"
        ntm_toml_text = ntm_toml_path.read_text(encoding="utf-8")
        self.assertNotIn("\r", ntm_toml_text)
        self.assertIsNone(NTM_PROTOCOL_LINT_RE.search(ntm_toml_text))
        parsed_ntm = tomllib.loads(ntm_toml_text)
        persona_names = [entry["name"] for entry in parsed_ntm["personas"]]
        self.assertEqual(
            persona_names,
            ["swarm-member", "swarm-qmd-researcher", "swarm-qmd-troubleshooter"],
        )
        self.assertEqual(parsed_ntm["persona_sets"][0]["name"], "qmd-team")
        self.assertEqual(
            parsed_ntm["persona_sets"][0]["personas"],
            ["swarm-qmd-researcher", "swarm-qmd-troubleshooter"],
        )

        # 4. CAO v2.5.4 profiles (cao-profiles/*.md) with isolated transport_appendix.
        cao_dir = ROOT / "cao-profiles"
        self.assertEqual(
            {p.name for p in cao_dir.iterdir() if p.is_file()}, {f"{r}.md" for r in AGENTS}
        )
        expected_cao_tools = {
            "qmd-researcher": [
                "fs_read",
                "fs_list",
                "execute_bash",
                "@qmd/query",
                "@qmd/get",
                "@qmd/multi_get",
                "@qmd/status",
                "@qmd/metadata",
            ],
            "qmd-troubleshooter": [
                "fs_read",
                "fs_list",
                "execute_bash",
                "@qmd/status",
                "@qmd/metadata",
            ],
        }
        expected_cao_skills = {
            "qmd-researcher": ["qmd-search"],
            "qmd-troubleshooter": ["qmd-troubleshoot"],
        }
        for role in AGENTS:
            profile_path = cao_dir / f"{role}.md"
            raw_text = profile_path.read_text(encoding="utf-8")
            self.assertNotIn("\r", raw_text)
            fm, body = parse_agent_frontmatter(profile_path)
            self.assertTrue(set(fm.keys()) <= CAO_V254_ALLOWED_KEYS)
            self.assertNotIn("autoApproveTools", fm)
            self.assertNotIn("x-cao-source-stem", fm)
            self.assertNotIn("mcpServers", fm)
            self.assertEqual(fm["name"], role)
            self.assertEqual(fm["provider"], "claude_code")
            self.assertEqual(fm["role"], "reviewer")
            self.assertEqual(fm["permissionMode"], "plan")
            self.assertEqual(fm["allowedTools"], expected_cao_tools[role])
            self.assertEqual(fm["skills"], expected_cao_skills[role])
            self.assertEqual(fm["claudeConfig"], {"effort": "medium"})
            self.assertIn("## CAO Coordination Appendix", body)
            self.assertIn("send_message", body.split("## CAO Coordination Appendix", 1)[1])
            core_body = body.split("## CAO Coordination Appendix", 1)[0]
            self.assertIsNone(NTM_PROTOCOL_LINT_RE.search(core_body))
            self._assert_role_body_contract(role, core_body)
            if importlib.util.find_spec("cli_agent_orchestrator") is not None:
                from cli_agent_orchestrator.utils.profile_validator import validate_profile_text

                issues = validate_profile_text(raw_text)
                errors = [item for item in issues if getattr(item, "level", "") == "error"]
                self.assertEqual(errors, [], f"CAO validator errors for {profile_path}: {errors}")

    def test_entrypoints_descriptions_markers_and_one_level_references(self) -> None:
        for name in SKILLS:
            with self.subTest(skill=name):
                skill_dir = ROOT / "skills" / name
                body = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
                self.assertLess(len(body.splitlines()), 200)
                self.assertIn(f"name: {name}\n", body)
                self.assertIn(f"Skill marker: `artagon-qmd/{name}/v1`.", body)
                self.assertIn("## Harmless invocation", body)
                self.assertIn("## Output contract", body)
                for forbidden in ("/Users/", "/home/", "/opt/homebrew/", "file://"):
                    self.assertNotIn(forbidden, body)
                desc_match = re.search(r'^description:\s*"([^"]+)"', body, re.MULTILINE)
                self.assertIsNotNone(desc_match)
                desc = desc_match.group(1) if desc_match else ""
                self.assertLess(len(desc), 400)
                self.assertIn("Use when", desc)
                self.assertLess(desc.index("Use when"), 200)
                self.assertIn("Do not use for", desc)
                sidecar = (skill_dir / "agents/openai.yaml").read_text(encoding="utf-8")
                if name == "qmd-setup":
                    self.assertIn("allow_implicit_invocation: false", sidecar)
                    self.assertNotIn("allow_implicit_invocation: true", sidecar)
                else:
                    self.assertIn("allow_implicit_invocation: true", sidecar)
                check_local_links(skill_dir, check_one_level_refs=True)
                nested_skills = [p for p in skill_dir.rglob("SKILL.md") if p.parent != skill_dir]
                self.assertEqual(nested_skills, [])

    def test_gap1_explicit_only_policy_and_spec_clean_frontmatter(self) -> None:
        setup_sidecar = (ROOT / "skills/qmd-setup/agents/openai.yaml").read_text(encoding="utf-8")
        self.assertIn("allow_implicit_invocation: false", setup_sidecar)
        self.assertIn("$qmd-setup", setup_sidecar)
        for name in ("qmd-search", "qmd-troubleshoot"):
            sidecar = (ROOT / "skills" / name / "agents/openai.yaml").read_text(encoding="utf-8")
            self.assertIn("allow_implicit_invocation: true", sidecar)
        # Portable SKILL.md frontmatter must stay free of harness-only keys.
        for name in SKILLS:
            body = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            fm = body.split("---", 2)[1]
            self.assertNotIn("disable-model-invocation", fm)
            self.assertNotIn("allow_implicit_invocation", fm)

    def test_gap2_codex_mcp_dependency_and_missing_server_fallback(self) -> None:
        search_sidecar = (ROOT / "skills/qmd-search/agents/openai.yaml").read_text(encoding="utf-8")
        for needle in (
            "dependencies:",
            "tools:",
            "type: mcp",
            "value: qmd",
            "transport: streamable_http",
            "url: http://127.0.0.1:8181/mcp",
        ):
            self.assertIn(needle, search_sidecar)
        search_doc = (ROOT / "skills/qmd-search/SKILL.md").read_text(encoding="utf-8")
        for needle in (
            "http://127.0.0.1:8181/mcp",
            "Missing-Server Fallback",
            "env -u CI qmd",
            "qmd-setup",
            "Never invent tool output",
        ):
            self.assertIn(needle, search_doc)

    def test_gap3_per_harness_install_docs_trust_gates_and_mirrors(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("docs/install-harnesses.md", readme)
        self.assertIn("qmd-doctor.sh", readme)
        self.assertIn(
            "allow_implicit_invocation",
            (ROOT / "skills/qmd-setup/agents/openai.yaml").read_text(encoding="utf-8"),
        )
        guide_path = ROOT / "docs/install-harnesses.md"
        self.assertTrue(guide_path.is_file())
        guide = guide_path.read_text(encoding="utf-8")
        # 5-question section order from packaging.md §6
        headings = [
            "## 1. Install",
            "## 2. Configure MCP",
            "## 3. Verify",
            "## 4. Limits",
            "## 5. Security",
        ]
        positions = [guide.index(h) for h in headings]
        self.assertEqual(positions, sorted(positions))
        for needle in (
            "Claude Code",
            "OpenAI Codex",
            "Antigravity (`agy`)",
            "linked Git worktrees need their own separate folder approval",
            "serverUrl",
            "GitHub Copilot CLI",
            "GitHub Copilot cloud agent",
            "NOT_SUPPORTED",
            "127.0.0.1:8181",
            "copilot-cloud-agent.json",
            "Kimi Code",
            "allow_implicit_invocation: false",
            "disable-model-invocation: true",
            "qmd-doctor.sh",
            "qmd-researcher",
            "qmd-troubleshooter",
            "com.github.copilot/agents/",
            ".plugin/plugin.json",
            "codex/agents/",
            "kimi --agent-file",
            "agent-gen/agents.yaml",
            "assets/personas/",
            "ntm/personas.toml",
            "cao-profiles/",
        ):
            self.assertIn(needle, guide)
        self.assertIn("## Agents", readme)
        self.assertIn("agent-gen/agents.yaml", readme)
        self.assertIn("ntm/personas.toml", readme)
        self.assertIn("cao-profiles/", readme)
        self.assertIn("qmd-researcher", readme)
        self.assertIn("qmd-troubleshooter", readme)
        for root_rel, skill_rel in PORTABLE_MIRRORS:
            self.assertEqual((ROOT / root_rel).read_bytes(), (ROOT / skill_rel).read_bytes())

    def test_gap4_qmd_doctor_executable_wired_and_bats_present(self) -> None:
        doctor = ROOT / "skills/qmd-setup/scripts/qmd-doctor.sh"
        self.assertTrue(doctor.is_file())
        self.assertFalse(doctor.is_symlink())
        self.assertEqual(stat.S_IMODE(doctor.stat().st_mode), 0o755)
        self.assertTrue((ROOT / "tests/qmd_doctor.bats").is_file())
        self.assertIn(
            "qmd-doctor.sh", (ROOT / "skills/qmd-setup/SKILL.md").read_text(encoding="utf-8")
        )
        self.assertIn(
            "qmd-doctor.sh", (ROOT / "skills/qmd-troubleshoot/SKILL.md").read_text(encoding="utf-8")
        )
        self.assertIn("qmd-doctor.sh", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_critical_qmd_v290_contracts_preserved(self) -> None:
        search_doc = (ROOT / "skills/qmd-search/SKILL.md").read_text(encoding="utf-8")
        for needle in (
            "intent:",
            "lex:",
            "vec:",
            "hyde:",
            "qmd.metadata",
            "--filter",
            "qmd collection metadata",
            "collections",
            "silently ignored",
            "qmd://{+path}",
        ):
            self.assertIn(needle, search_doc)

        setup_doc = (ROOT / "skills/qmd-setup/SKILL.md").read_text(encoding="utf-8")
        for needle in (
            "HOMEBREW_VERIFY_ATTESTATIONS=1 brew install artagon/aitools/qmd",
            "qmd-setup --model-profile qwen3",
            "--shared",
            "ExitTimeOut=15",
            "QMD_EMBED_PARALLELISM",
            "GGML_METAL_NO_RESIDENCY=1",
            "QMD_METAL_KEEP_RESIDENCY=1",
            "sysctl iogpu",
            "~/Documents",
            "--chunk-strategy auto",
            "127.0.0.1:8181",
            "mcp-extra-servers.json",
            "scripts/sync-mcp.sh",
            "verify-mcp-configs.sh",
        ):
            self.assertIn(needle, setup_doc)
        self.assertNotIn("`qmd-setup --dry-run`", setup_doc)

        setup_ref = (ROOT / "skills/qmd-setup/references/setup-and-tuning.md").read_text(
            encoding="utf-8"
        )
        for needle in (
            "--shared",
            "-h, --help",
            '"/usr/bin/env"',
            "ExitTimeOut",
            '"-euo", "pipefail"',
        ):
            self.assertIn(needle, setup_ref)
        self.assertNotIn('exec "<BREW_PREFIX>/opt/qmd/bin/qmd" update &&', setup_ref)

        ts_doc = (ROOT / "skills/qmd-troubleshoot/SKILL.md").read_text(encoding="utf-8")
        for needle in (
            "UntrustedTapError",
            "LLM operations are disabled in CI",
            "~/Documents",
            "SIGABRT 134",
            "GGML_METAL_NO_RESIDENCY=1",
            "no such module: vec0",
            "QMD_EMBED_PARALLELISM",
            "403",
            "collections",
            "qmd embed -f",
            "qmd trust",
            "qmd.metadata",
            "qmd cleanup",
            "qmd doctor",
        ):
            self.assertIn(needle, ts_doc)

    def test_v2_eval_suites_splits_families_and_sibling_exclusivity(self) -> None:
        seen_prompts: set[str] = set()
        family_splits: dict[str, str] = {}
        query_groups: dict[str, list[tuple[str, bool, str, str]]] = {}
        intent_only_positives: list[tuple[str, str]] = []
        for name in SKILLS:
            eval_dir = ROOT / "skills" / name / "evals"
            behavior = json.loads((eval_dir / "evals.json").read_text(encoding="utf-8"))
            self.assertEqual(behavior["skill_name"], name)
            self.assertEqual(behavior["contract_version"], "artagon/skill-evals/v2")
            cases = behavior["evals"]
            self.assertGreaterEqual(len(cases), 4)
            self.assertEqual(len({c["id"] for c in cases}), len(cases))
            self.assertEqual({c["split"] for c in cases}, {"train", "val", "test"})
            self.assertTrue(any(c.get("critical") is True for c in cases))
            for case in cases:
                self.assertNotIn(case["prompt"], seen_prompts)
                seen_prompts.add(case["prompt"])
                self.assertEqual(case["files"], [])
                self.assertGreaterEqual(len(case["expectations"]), 3)
                fam = case["task_family"]
                if fam in family_splits:
                    self.assertEqual(family_splits[fam], case["split"])
                family_splits[fam] = case["split"]

            triggers = json.loads((eval_dir / "trigger-evals.json").read_text(encoding="utf-8"))
            self.assertEqual(len({c["query"] for c in triggers}), len(triggers))
            positives = [c for c in triggers if c["should_trigger"]]
            negatives = [c for c in triggers if not c["should_trigger"]]
            self.assertGreaterEqual(len(positives), 8)
            self.assertGreaterEqual(len(negatives), 8)
            self.assertEqual({c["split"] for c in positives}, {"train", "val", "test"})
            self.assertEqual({c["split"] for c in negatives}, {"train", "val", "test"})
            unnamed_pos = [c for c in positives if name not in c["query"].lower()]
            self.assertGreaterEqual(len(unnamed_pos), 4)
            for item in unnamed_pos:
                intent_only_positives.append((name, item["query"]))
            for item in triggers:
                fam = item["task_family"]
                if fam in family_splits:
                    self.assertEqual(family_splits[fam], item["split"])
                family_splits[fam] = item["split"]
                query_groups.setdefault(item["query"], []).append(
                    (name, bool(item["should_trigger"]), item["split"], fam)
                )

        for query_text, rows in query_groups.items():
            winners = [skill for skill, should, _, _ in rows if should]
            self.assertLessEqual(
                len(winners), 1, f"Query triggers multiple skills ({winners}): {query_text}"
            )
            self.assertEqual(
                len({split for _, _, split, _ in rows}),
                1,
                f"Split mismatch for query: {query_text}",
            )
            self.assertEqual(
                len({fam for _, _, _, fam in rows}), 1, f"Family mismatch for query: {query_text}"
            )

        for owner_skill, query_text in intent_only_positives:
            rows = query_groups[query_text]
            rejecting_siblings = [
                skill for skill, should, _, _ in rows if not should and skill != owner_skill
            ]
            self.assertGreaterEqual(
                len(rejecting_siblings),
                1,
                f"Intent-only positive in {owner_skill} lacks sibling negative mirror: {query_text}",
            )

    def test_apm_exports_inventory_matches_all_skill_files(self) -> None:
        exports = json.loads((ROOT / "apm.exports.json").read_text(encoding="utf-8"))
        self.assertEqual(exports["package"], {"name": "artagon-qmd", "version": "0.1.0"})
        self.assertEqual(exports["skills"], sorted(SKILLS))
        by_path = {entry["path"]: entry for entry in exports["package_files"]}
        for name in SKILLS:
            self.assertIn(f"plugins/artagon-qmd/skills/{name}/SKILL.md", by_path)
            self.assertIn(f"plugins/artagon-qmd/skills/{name}/evals/eval.yaml", by_path)
            self.assertIn(f"plugins/artagon-qmd/skills/{name}/evals/tasks.skillopt.json", by_path)
        doctor_rel = "plugins/artagon-qmd/skills/qmd-setup/scripts/qmd-doctor.sh"
        self.assertIn(doctor_rel, by_path)
        self.assertEqual(by_path[doctor_rel]["mode"], "0755")
        self.assertIn(
            "plugins/artagon-qmd/skills/qmd-setup/references/install-harnesses.md", by_path
        )
        self.assertNotIn("plugins/artagon-qmd/docs/install-harnesses.md", by_path)
        for excluded_prefix in (
            "plugins/artagon-qmd/agent-gen/",
            "plugins/artagon-qmd/agents/",
            "plugins/artagon-qmd/assets/",
            "plugins/artagon-qmd/cao-profiles/",
            "plugins/artagon-qmd/claude/",
            "plugins/artagon-qmd/codex/",
            "plugins/artagon-qmd/com.github.copilot/",
            "plugins/artagon-qmd/ntm/",
            "plugins/artagon-qmd/.plugin/",
            "plugins/artagon-qmd/docs/",
        ):
            self.assertFalse(
                any(p.startswith(excluded_prefix) for p in by_path),
                f"unexpected exported path under {excluded_prefix}",
            )
        native_paths = {entry["path"] for entry in exports["native_references"]}
        self.assertIn("plugins/artagon-qmd/.plugin/plugin.json", native_paths)

        # Verify apm.exports.json matches generate-apm-exports.py::package_inventory() byte-exact.
        gen_path = REPO_ROOT / "scripts/generate-apm-exports.py"
        spec = importlib.util.spec_from_file_location("generate_apm_exports_check", gen_path)
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        adapter_path = REPO_ROOT / "configs/apm-plugin-adapters.json"
        mapping = json.loads(adapter_path.read_text(encoding="utf-8"))
        _, inventory = mod.package_inventory(
            REPO_ROOT.resolve(),
            adapter_path.resolve(),
            "artagon-qmd",
            mapping["packages"]["artagon-qmd"],
            mapping["apm_version"],
        )
        expected_bytes = (json.dumps(inventory.to_wire(), indent=2, sort_keys=True) + "\n").encode(
            "utf-8"
        )
        self.assertEqual((ROOT / "apm.exports.json").read_bytes(), expected_bytes)

    def test_standalone_relocation_closes_all_skill_links(self) -> None:
        with tempfile.TemporaryDirectory(prefix="qmd-skill-reloc-") as tmp:
            deployed_root = Path(tmp) / "exported skills"
            for name in SKILLS:
                relocated = deployed_root / name
                shutil.copytree(ROOT / "skills" / name, relocated)
                check_local_links(relocated, check_one_level_refs=True)
                self.assertTrue((relocated / "SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
