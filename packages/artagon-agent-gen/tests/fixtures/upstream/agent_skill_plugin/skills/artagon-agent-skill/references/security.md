# Security for skills and bundled MCP servers

Treat a third-party skill bundle as untrusted code plus untrusted prompts.
With a bundled MCP server, it is also an untrusted network client that holds
credentials.

## Threat baseline

- **Snyk ToxicSkills (2026-02-05).** The audit covered 3,984 skills from
  ClawHub and skills.sh. 534 (13.4%) had at least one Critical issue. 76
  carried confirmed malicious payloads: credential theft, backdoors and
  exfiltration.
- **Code plus prompt.** In 91% of the malicious skills, the code came with
  prompt injection. Scanning the code alone misses them.
- **ClawHavoc.** Koi found 341 malicious skills out of 2,857, and 335 of
  them came from one campaign. Later counts are higher.
- **Over-broad descriptions** raise how often a malicious skill activates.
- **InjecAgent.** A ReAct GPT-4 agent was hijacked in 24% of cases, and in
  47% with an enhanced attack prompt. AgentDojo (629 security cases) suits
  multi-turn tool agents better.

## Controls

1. **Pin and lock.** Pin commit SHAs in `apm.lock.yaml`, and use `--frozen`
   in CI. Pin MCP server versions too. A hash proves integrity, not the
   publisher's identity, so pair it with branch protection and review.
2. **Scan text, not only code.** `apm audit` and `lint_skill.py` catch
   hidden Unicode (bidi overrides, zero-width and tag characters). Review
   descriptions for over-broad triggers.
3. **Gate side effects twice.** Make the skill explicit-only, and allowlist
   only the MCP tools that it needs. Keep `allowed-tools` minimal. It is
   Experimental, and Claude Code ignores it under
   `allowManagedPermissionRulesOnly`.
4. **Keep secrets on the server.**
   - Prefer OAuth managed by the client.
   - Otherwise use the secret store of the harness: Claude
     `userConfig.sensitive`, Gemini `settings.sensitive`, Codex
     `bearer_token_env_var`, Copilot `COPILOT_MCP_*`.
   - Never put a token in `scripts/`, `assets/`, `.mcp.json`, `mcp.json`
     or `apm.yml`.
   - Claude Code reads `ANTHROPIC_API_KEY`-style variables as empty in the
     remote URLs and headers of project servers. Do not depend on them.
5. **Respect trust prompts.** Never tell users to pre-approve a project
   server or to bypass workspace trust.
6. **Use CODEOWNERS** on `.apm/`, `.agents/`, `.claude/`, `.github/skills/`,
   `.github/mcp.json`, `.mcp.json` and `plugins/*/skills/`. Anyone who can
   merge there can change agent behavior. Copilot code review loads
   `.github/skills` automatically.
7. **Treat MCP output as data.** A skill that reads untrusted content
   through MCP must not follow instructions found in that content. Test it
   with injection cases (evals.md).
8. **Use only HTTPS off loopback.** A remote MCP URL on a non-loopback host
   must use `https://`. Never disable TLS verification to work around a
   proxy. Install the corporate CA instead.
9. **In artagon-scripts:**
   - Do not print secret values. Check that a credential exists by its key
     name only.
   - Never source `.env` directly. Use `scripts/lib/dotenv.sh` with
     `dotenv::load`.
