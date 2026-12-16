# NTM host guides

Guide marker: `artagon-ntm/hosts/v1`.

Choose the guide for the CLI running the lead or worker. Each guide covers
watching a round, background work, notifications, sub-agents, Agent Mail,
permissions, internal commands, and known limits. Check its version and
sources before relying on a host capability.

| Host CLI | Lead and worker guide | Worker block appended by `brief --events` |
| --- | --- | --- |
| Claude Code (`claude-code`) | [Claude Code](claude.md) | [Claude worker](../../assets/prompts/hosts/claude-worker.md) |
| Codex CLI (`codex-cli`) | [Codex](codex.md) | [Codex worker](../../assets/prompts/hosts/codex-worker.md) |
| Antigravity (`antigravity`) | [Agy](agy.md) | [Agy worker](../../assets/prompts/hosts/agy-worker.md) |
| GitHub Copilot CLI (`copilot-cli`) | [Copilot](copilot.md) | [Copilot worker](../../assets/prompts/hosts/copilot-worker.md) |

Leads read their host guide alongside the [event receipt guide](../event-receipt.md).
Workers receive their host block after the existing identity, role, and event
brief. A missing host block adds nothing and does not make the brief fail.
Role behavior stays in [personas](../personas.md); host instructions are shared
across roles rather than copied into each persona.
