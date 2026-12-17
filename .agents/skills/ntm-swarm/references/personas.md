# Lane personas

Guide marker: `artagon-ntm/personas/v1`.

A persona is reusable role guidance for a lane: scope, read/write posture, and
review or implementation style. Round scope and temporary focus belong in the
task. Transport and permission rules never belong in a persona; the lead's
`brief --events` carries the protocol, and `--mode` sets permissions. Choosing
a persona never grants a tool permission.

## Host guidance

Keep host capabilities in `assets/prompts/hosts/<cli>-worker.md`, with `cli`
set to `claude`, `codex`, or `agy`. The [host index](hosts/README.md) links each
CLI's guide and worker block. This keeps each role reusable across CLIs and
gives host instructions one place to maintain; do not copy them into
`assets/personas/*.md`.

`brief --events` prints the identity, optional role, and event brief, then
appends the matching host block when its file is present. A missing host file
is skipped. Host guidance does not grant tool permissions or change the
lane's assigned scope.

## Available now

- Spawn spec: `--agents 'KEY=N[:MODEL][#ROLE],...'`, for example
  `--agents 'cc=1:opus#reviewer,cod=1:gpt-6.2-sol@xhigh#implementer'`.
  ROLE names `assets/personas/ROLE.md` of this plugin: `implementer`,
  `test-engineer`, `adversarial-reviewer`, `reviewer`, `researcher`, `planner`.
  A role file is plain Markdown, role text only, at most 4096 bytes, a regular
  file (no symlink). An unknown role exits 64 before any pane starts.
- Without `#ROLE` a lane keeps its CLI's default role label and gets no role
  text, as before.
- Pick a role that allows the lane's deliverable. `researcher` (and the review
  roles) forbid file edits, and that launch-time text outranks a later round
  task on Claude and Codex: a researcher lane asked to write a guide returns
  drafts or inline text instead of editing the worktree. A lane that must
  research *and* write files gets `#implementer` with a research brief in its
  task. Agy has no launch persona, so the brief alone sets its role.
- Delivery: Claude gets the file with `--append-system-prompt-file`, Codex
  with `-c developer_instructions=...` (additive, process-scoped); Agy has no
  launch-time system prompt, so it gets the role only in `brief --events`
  (`## Your role: ROLE`), which every lane with an explicit role also gets.
- The spawn `--dry-run` plan lists each role and its SHA-256; the plan hash
  covers them, so editing a persona file needs a new dry run.
- `recover` replays the lane's role (the pane env `NTM_AGENT_PERSONA`), and
  `bind` gives a relaunched pane its slot's role. After `context clear` or
  `recover`, send `brief --events` again: only the brief puts the role text
  back into the lane's context.
- `#planner` lanes default to `plan` mode; other lanes default to `yolo`
  (see the ntm-swarm skill, step 1).
- Limits today: one role per entry; two entries of one key and base model
  (`gpt-6-luna` and `gpt-6-luna@xhigh` count as one) are refused; a role
  change for a Claude or Codex lane needs a new spawn, because the launch
  persona stays for the life of the pane.

## Designed, not yet built: templates, stacking, and manifests

Design specification only (not yet implemented in the front door). Do not pass these forms until support lands in `scripts/ntm-swarm.sh` and `spawn --help`.

**References.** `REF := [plugin:|user:|project:]ROLE`. A bare `ROLE` means
`plugin:ROLE`. `user:` reads `~/.config/agents/personas/ROLE.md`, `project:`
reads `.ntm/personas/ROLE.md`. There is no search order and no fallback: a
qualified ref that is missing or invalid fails. Project input (project roles,
a manifest in the repository, its text and files) needs
`--allow-project-personas` on the invocation; it is bound to the plan for that
root and digest and is not stored as trust. A repository cannot approve
itself.

**Shorthand.** `--agents 'cod=1:gpt-6.2-astra#reviewer+project:security'`
stacks roles left to right (at most 8 parts).

**Manifest.** `--lanes-file FILE` (instead of `--agents`), strict JSON:

```json
{"schema": "ntm-personas/v1",
 "defaults": {"roles": ["plugin:reviewer"], "append": [{"text": "Cite file:line."}],
              "vars": {"focus": "input validation"}, "cli_append": {"cod": [{"file": "codex-notes.md"}]}},
 "lanes": [{"id": "audit", "key": "cod", "model": "gpt-6.2-astra",
            "roles": ["plugin:reviewer", "project:security"],
            "append": [{"text": "Explain {{vars.focus}} findings."}],
            "vars": {"focus": "authorization"}}]}
```

A lane without `roles` inherits `defaults.roles`; a lane's `roles` replaces
them; `[]` gives no persona. Parts are exactly `{"text": ...}` or
`{"file": PATH}` (paths relative to the manifest). Unknown keys fail. No YAML,
front matter, `extends`, or includes.

**Order.** Roles left to right, `defaults.append`, `defaults.cli_append[KEY]`,
`lane.append`, `lane.cli_append[KEY]`. `cli_append.agy` also applies to
`agyx` lanes.

**Templates.** One literal pass over every part: `{{lane}}`, `{{model}}`,
`{{effort}}`, `{{swarm}}`, `{{project}}`, `{{role}}` (the first role),
`{{vars.NAME}}` (lane vars override defaults; names `^[a-z][a-z0-9_]{0,31}$`).
`\{{` is a literal `{{`. Unknown or missing variables fail. No environment
expansion, evaluation, or recursion. Pane, mail, round, and nonce values are
not available: they come from the brief.

**Limits and checks.** Strict UTF-8 with LF; only newline and tab controls;
4096 bytes per source and rendered part, 8 parts, 16384 bytes per rendered
lane. Every part is checked for protocol text (`fetch_inbox`, ACK rules, and
so on). The check is lint, not a security boundary.

**Preview and snapshot.** `spawn ... --dry-run --show-personas` prints, per
lane, the refs and their source paths and digests, the variables, the final
rendered text, its size and digest, and the delivery (`launch+brief` or
`brief`), and writes nothing. The confirmed spawn rechecks every input,
then writes one immutable, content-addressed snapshot,
`<ownership-dir>/personas/<sha>/{manifest.json,lanes/ID.md}` (0700/0400), and
records each lane's snapshot path and digest. Launch, brief, and `recover`
read only that snapshot; a missing or changed snapshot fails closed.

**Lanes that NTM cannot tell apart.** NTM binds panes by key and model, so
lanes of one key and base model must render byte-identical personas;
otherwise the spawn is refused (this includes `{{lane}}` making them differ).

**Stage 2 (later).** `--persona-text`, `--persona-append FILE`, and
`--lane-persona-text ID TEXT` as shortcuts into the same manifest;
`persona update SESSION --lanes-file FILE --dry-run`/`--confirm PLAN` to change
roles at a round boundary; per-pane binding for different roles on the same
key and model.
