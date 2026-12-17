# Authoring a portable skill

Contents: 1 frontmatter · 2 description and triggers · 3 harness-only
controls · 4 body · 5 template · 6 audit checklist.

## 1. Frontmatter (Agent Skills spec)

The spec defines exactly six keys. Hosts that enforce the spec reject other
keys. For example, the OpenAI hosted Skills API validates frontmatter
against the spec.

| Key | Rule |
| --- | --- |
| `name` | Required. 1–64 chars of `[a-z0-9-]`. No hyphen at the start or end, and no `--`. Must equal the parent directory name. |
| `description` | Required. 1–1,024 chars. Says what the skill does and when to use it. |
| `license` | Optional. An SPDX identifier is recommended. |
| `compatibility` | Optional, 1–500 chars. States required binaries, MCP servers, network access, and the target harness. |
| `metadata` | Optional. A map of strings to strings. Quote versions: `"1.2.0"`. |
| `allowed-tools` | Optional. A space-separated string. **Experimental** in the spec. |

Claude surfaces add these rules:

- `name` cannot contain `claude` or `anthropic`.
- `name` and `description` cannot contain XML tags.
- Claude Code makes every field optional and ignores unknown keys. That
  does not make a non-spec key portable.

Validate with `skills-ref validate <dir>` when it is installed, and always
with `scripts/lint_skill.py`.

## 2. Description and triggers

The description is the only text that a harness sees before it loads the
skill. Treat it as a router, not as documentation.

- Use this shape: `[action] + [artifacts and domain terms] + [when to use] + [one exclusion]`.
- Write it in the third person. Anthropic injects the description into the
  system prompt, and first person ("I can…") or second person ("you
  can…") reads wrong there.
- Front-load it. Treat the first ~200 chars as the trigger payload and the
  rest as best effort:
  - Claude Code cuts `description` + `when_to_use` at 1,536 chars for each
    skill.
  - Codex limits the initial skills list to 2% of the context window, or
    to 8,000 chars when the window is unknown. It shortens descriptions
    first, then drops skills with a warning. `skills.max_context_tokens`
    raises the limit to at most 10,000 tokens.
  - Copilot and Antigravity publish no number.
- Avoid overlap and absolutes. OpenAI warns that contradictory or
  over-emphatic descriptions load the wrong skill. "Only when adding or
  changing migrations" is better than "always for DB work".
- Name one adjacent skill or task in the exclusion. In this repository the
  pattern is `Use when … Do not use for …`.
- The spec has no locale field. Write in the main working language. Add
  foreign-language synonyms only when evals show a routing gap.

Good:

```yaml
description: Rotates JSON Web Key Sets for OIDC/OAuth issuers - generates EC/RSA keys, publishes overlapping JWKS, retires old kids after cache TTL. Use when rotating signing keys, updating jwks.json, or responding to key compromise. Do not use for TLS certificates.
```

Weak: `description: Helps with keys and security.` It has no artifacts, no
context, and no boundary.

## 3. Harness-only controls

No portable invocation-policy field exists. Keep `SKILL.md` spec-clean, and
put these controls where each harness reads them:

| Harness | Explicit-only control | Where |
| --- | --- | --- |
| Claude Code | `disable-model-invocation: true` (also removes the description from context) | Frontmatter. Ship it only in the Claude-target build, or accept that strict validators may reject it. |
| Codex | `policy.allow_implicit_invocation: false` | `agents/openai.yaml` sidecar in the skill directory |
| Copilot CLI | `/skills` disable | Per user. A repository cannot enforce it. |
| Antigravity / Gemini | `/skills disable` | Per user. A repository cannot enforce it. |

Other Claude Code keys are `when_to_use`, `argument-hint`, `arguments`,
`user-invocable`, `context: fork`, `agent`, `background`, `paths`, `model`
and `hooks`. Codex `agents/openai.yaml` also holds `interface.*` and
`dependencies.tools[]`, which declare the skill's MCP servers.

## 4. Body

- Keep it under 500 lines and about 5,000 tokens. Claude Code keeps a
  loaded skill in context across turns, so each line costs tokens every
  turn.
- **Router, not recipe.** For a skill with several workflows, make the root
  a short router into `references/*.md`. OpenAI's GPT-6 Astra post warns
  against elaborate itineraries.
- **Match freedom to fragility.** A fragile or deterministic step becomes a
  script that the agent runs, not a file that it reads. A judgment step
  gets principles, not a checklist.
- **Omit what the model already knows.** Keep only what is specific to the
  domain, the repository, or the failure mode.
- **Keep references one level deep.** `SKILL.md` links to
  `references/x.md`, and `x.md` does not link to `references/y.md`. Give a
  reference over 300 lines a table of contents.
- **Name the activity.** Gerund names (`rotating-jwks`) are Anthropic's
  soft preference, and noun phrases are acceptable. Do not use `helper` or
  `utils`.
- **Make errors actionable.** A script prints the failed operation, the
  cause, and the recovery step. It does not print only an exit code or a
  traceback.
- **Make state explicit.** Keep durable state in a backend, a session or a
  declared artifact, never in process memory. Make scripts idempotent.
- In this repository, start the body with a skill marker
  (`<plugin>/<skill>/v1`) and end it with "Harmless invocation" and "Output
  contract" sections.

## 5. Template

`assets/skill-template.md` holds the scaffold. Copy it to
`<skills-dir>/<name>/SKILL.md`, then replace every `<…>`.

## 6. Audit checklist

- [ ] `lint_skill.py` shows no `ERROR`.
- [ ] `name` equals the directory, and the description is front-loaded and
      has an exclusion.
- [ ] The frontmatter has only the six spec keys, or the skill has
      per-target builds.
- [ ] The body is under 500 lines, and the references are one level deep.
- [ ] Fragile steps are scripts with actionable errors.
- [ ] `compatibility` names each binary, MCP server and network
      requirement.
- [ ] A skill with side effects is explicit-only (§3).
- [ ] No secret appears, and no hidden Unicode is present.
- [ ] Trigger and behavior evals exist (evals.md).
