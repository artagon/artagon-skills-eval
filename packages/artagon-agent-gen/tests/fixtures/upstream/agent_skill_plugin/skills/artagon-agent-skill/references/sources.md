# Sources and open questions (verified 2026-11-05)

## Not verified against a primary source

Mark these as `unspecified`, or test them before you rely on them:

- The Claude API constraint of no network and no runtime package install.
- The upload limits of claude.ai skills.
- The compatible-client list of Agent Plugins. A secondary source names
  ChatGPT, Codex, Cursor, Copilot, Kiro and VS Code, but not Claude Code.
- Whether APM writes `serverUrl` in Antigravity `.agents/mcp_config.json`.
- The user-scope skills path of Antigravity. It differs between releases.
- How `agy plugin import gemini` converts `httpUrl`.

## Specs

- Agent Skills specification: https://agentskills.io/specification
- Agent Plugins v1.0.0: https://agent-plugins.org/specification
- OpenAPM v0.1: https://microsoft.github.io/apm/specs/openapm-v01/
- APM manifest schema: https://microsoft.github.io/apm/reference/manifest-schema/

## Claude

- Skill authoring best practices: https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices
- Claude Code skills: https://code.claude.com/docs/en/skills
- Claude Code MCP: https://code.claude.com/docs/en/mcp
- Plugin manifest reference: https://code.claude.com/docs/en/plugins-reference
- Claude API skills guide: https://platform.claude.com/docs/en/build-with-claude/skills-guide
- skill-creator: https://github.com/anthropics/skills/blob/main/skills/skill-creator/SKILL.md

## OpenAI and Codex

- Codex skills: https://developers.openai.com/codex/skills
- Codex MCP: https://learn.chatgpt.com/docs/extend/mcp?surface=cli
- Package your plugin: https://developers.openai.com/plugins/build/plugins
- Plugin skills: https://developers.openai.com/plugins/build/skills
- Hosted skills: https://developers.openai.com/api/docs/guides/tools-skills
- Testing agent skills with evals: https://developers.openai.com/blog/eval-skills
- Rethinking skills and prompts for GPT-6 Astra: https://developers.openai.com/blog/rethinking-skills-and-prompts-for-gpt-6-astra

## GitHub Copilot

- Add skills (CLI): https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills
- Add MCP servers (CLI): https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers
- Configure MCP (cloud agent): https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/configure-mcp-servers
- CLI plugin reference: https://docs.github.com/en/copilot/reference/cli-plugin-reference

## Google

- Antigravity MCP: https://antigravity.google/docs/mcp
- Gemini CLI extensions reference: https://geminicli.com/docs/extensions/reference/

## APM

- Targets matrix: https://microsoft.github.io/apm/reference/targets-matrix/
- Install MCP servers: https://microsoft.github.io/apm/consumer/install-mcp-servers/
- MCP as a primitive: https://microsoft.github.io/apm/producer/author-primitives/mcp-as-primitive/
- apm install: https://microsoft.github.io/apm/reference/cli/install
- Governance guide: https://microsoft.github.io/apm/enterprise/governance-guide/

## Security research

- Snyk ToxicSkills: https://research.snyk.io/blog/agent-skills-threat-landscape
- InjecAgent: https://arxiv.org/abs/2403.02691
- AgentDojo: https://arxiv.org/abs/2406.13352

## artagon-scripts documents

These are not part of the portable skill. Read them only in that checkout:

- `docs/apm-operations.md`
- `docs/apm-integration-test-plan.md`
- `docs/ms-apm-research.md`
- `docs/skill-evals.md`
- `docs/skill-eval-lanes.md`
- `docs/multi-skill-flows-research.md`
- `docs/Building Claude Plugins with Interactive UX_ A Builder's Guide to MCP Apps (October 2026).md`
