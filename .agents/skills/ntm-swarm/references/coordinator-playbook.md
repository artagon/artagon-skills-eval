# NTM Swarm Coordinator Playbook

Guide marker: `artagon-ntm/coordinator-playbook/v1`.

Contents: 1 Preflight & Baseline · 2 Spawn, High Effort & Shell/Mode Nuances · 3 Economy Leaf Sub-Agents (`@high`) & Round Dispatch · 4 Dual Live Monitoring (`<lane>%#` + `effort`) · 5 `ntm-swarm.sh`-Only Dialogs & Mid-Round Recovery · 6 Multi-Round Adversarial Convergence · 7 Clean Teardown.

## 1. Preflight & Cryptographic Tree Baseline

1. Use `FRONT_DOOR` (`scripts/ntm-swarm.sh`, backed by `scripts/lib/ntm_swarm.sh` and sourced `scripts/lib/ntm_coordinator.sh`) as the **single unified CLI entry point** (`U-10`, `U-11`) for every lifecycle, status, tail, dialog, and coordinator subcommand — never calling raw `tmux` or the low-level `ntm` binary directly.
2. Run `FRONT_DOOR doctor` to verify `ntm`, `tmux`, `jq`, `am` (`>= 0.3.29`), provider CLIs, folder trust, and Agent Mail `/healthz` (never call the slow MCP `health_check` tool).
3. Register the Coordinator in Agent Mail via MCP `macro_start_session` (`project_key` = physical repo root, `reaper_exempt: true`). Record only the assigned `mail_name` (e.g., `SunnyRabbit`); never log `registration_token`.
4. Capture a pre-round SHA-256 manifest of `HEAD` and all dirty/untracked files outside git-ignored `scratch/` (verifies `git status`, `readlink`, and `shasum` exit statuses):
   ```bash
   FRONT_DOOR tree-capture scratch/ntm-swarm/<swarm>/baseline/tree-manifest.txt
   ```

## 2. Multi-Model Spawn, Always-High Effort, Shell Init & Permission Modes

- **Single `--agents` flag at `@high` effort:** Combine all lanes in one comma-separated string with `@high` effort (`cc=1:claude-opus-5-5@high#adversarial-reviewer,cc=1:claude-fable-5-2@high#planner,cod=1:gpt-6.2-sol@high#reviewer,cod=1:gpt-6.2-astra@high#researcher`). Repeating `--agents` overwrites earlier values.
- **Canonical `<lane>%#` naming:** Every active pane binds to canonical display/log/event name `<lane>%<idx>` (e.g., `claude-opus%0`, `claude-fable%1`, `codex-sol%2`, `codex-astra%3`) while keeping its server-assigned `AdjectiveNoun` Agent Mail `mail_name` (`JadeElk`, etc.) for wire transport.
- **Login shell / `tmux.conf` trap:** If the user's login `SHELL` is `fish`/`nu` and `tmux.conf` sets `set -g default-command "${SHELL}"`, async prompt jobs on large dirty repos cause `ntm spawn` pre-launch checks to fail (`is a shell that is running something`). Ensure the tmux server uses a clean POSIX shell (`/bin/bash` or `/bin/zsh`) via `ntm_config.sh repair-tmux-shell` before cold spawn.
- **Permission mode selection:**
  - `--mode yolo` (requires `--dry-run` then `--confirm <PLAN>`): passes `--dangerously-skip-permissions` to Claude/Agy, `--dangerously-bypass-approvals-and-sandbox` to Codex, `--yolo` to Copilot, and `--auto` (Never Ask) to Kimi so user `Ask` rules never stall unattended lanes. Pair with `tree-capture` / `tree-verify` on read-only rounds.
  - `--mode auto`: milder non-interactive mode where user-level `Ask` rules still pause panes unless auto-answered or avoided in prompts.

## 3. Economy Leaf Sub-Agents (`effort = high` Always) & Deterministic Round Dispatch

Every round prompt composed by `FRONT_DOOR dispatch-round` enforces `effort=high`, writes `lanes.txt` (`# effort=high`) + `lanes-meta.tsv` (`<lane>%#`), serializes JSON envelopes via `jq -nc`, and enforces the **Provider Economy Leaf Sub-Agent Matrix**:

| CLI Host | Flagship Parent Lanes (`@high`) | Economy Sub-Agent / Auxiliary Selector (`@high`) | Mandatory Delegation Contract |
| --- | --- | --- | --- |
| **Claude Code (`cc`)** | `claude-opus-5-5@high`, `claude-fable-5-2@high`, `claude-sonnet-5-5@high` | **Haiku 5.5 (`high`)** (`claude-haiku-5-5@high`) | Native `Agent` tool with `model: "haiku"` under `--effort high` (no parent-model forks, no `isolation: "worktree"`); auxiliary NTM lane `cc=1:claude-haiku-5-5@high` |
| **Codex (`cod`)** | `gpt-6.2-astra@high`, `gpt-6.2-sol@high` | **Terra 6.1 (`high`)** (`gpt-6.1-terra@high`) or **Luna 6 (`high`)** (`gpt-6-luna@high`) | Native child spawn with `fork_turns=none` and `reasoning_effort="high"`; auxiliary NTM lane `cod=1:gpt-6.1-terra@high` |
| **Antigravity (`agy` / `agyx`)** | `gemini-4-neon-high`, `gemini-4-carbon-high`, `gemini-4-argon-high` | **Agy Hydrogen (`high`)** (`gemini-4-hydrogen-high`); **Flash (`high`)** (`gemini-3.8-flash-high`) | Auxiliary NTM lane `agyx=1:gemini-4-hydrogen-high` (or `agy --model gemini-4-hydrogen-high --effort high`); inside a lane: `invoke_subagent(TypeName="research", Model="flash", Workspace="inherit")` (never `flash_lite`, `low`, or `medium`) |
| **Copilot (`cop`)** | `claude-opus-5.5@high`, `claude-sonnet-5.5@high`, `gpt-6.1-sol@high`, `gpt-6-astra@high` | `claude-haiku-5.5@high`, `gpt-6-luna@high`, `gemini-3.8-flash@high` | `cop=1:claude-haiku-5.5@high` (`--reasoning-effort high --no-auto-update`, dotted IDs); depth-1 read-only leaf `task` delegation |

Additional worker rules injected into every round brief:
- **Leaf boundaries (depth 1, max 4 leaves):** Leaf sub-agents never call Agent Mail, never touch `.beads/`, and never spawn grandchildren; top-level models reconcile and verify claims before `DONE`.
- **Hashline edit pointers:** Extract exact `git_blob_oid` + `LINE#HASH` ranges via `FRONT_DOOR hashline-anchor <file> <start> <end>`.
- **Targeted-only tests:** Workers run `bash -n <file>`, `shellcheck --shell=bash -x <file>`, `bats <suite> --filter '<pattern>'` (verified with `bats --count`), and single-file `bats <owned_suite>` only.

## 4. Dual Live Monitoring Architecture (`<lane>%#` + `effort`)

Always keep **two** complementary background tasks active during rounds so real-time protocol events, `<lane>%#` names, and `effort` are visible simultaneously:

1. **Round Events & Heartbeat Stream (`FRONT_DOOR watch-round`):**
   - Wraps `FRONT_DOOR watch <ROUND_DIR> --lead <LEAD> --swarm <swarm> --format lines` and decorates every `EVENT`, `REPORT`, `PANE`, and `DIALOG` line with `name=<lane>%# pane=%# effort=high` plus a 25-second `STATUS-HEARTBEAT` (`claude-opus%0(effort=high):ack=yes,done=1,...`) to stdout and `<ROUND_DIR>/events.log`.
   - Reconciles both `EVENT DONE -> REPORT` and `REPORT -> EVENT DONE` arrival orders (`rep_ok` tracked independently of `done_seq`), and reaps both watcher and heartbeat process trees on `INT`/`TERM`/`EXIT`.
   - Enforces the managed-round integrity contract from `dispatch-round`: coordinator-private `policy.env` pins the SHA-256 digests and authoritative copies of `lanes.txt` and `lanes-meta.tsv` (`0700`/`0600` state). `watch-round` fails closed with exit `6` (`TREE-VERIFY-FAILED`) on `coord_policy_missing`, `coord_policy_invalid`, `coord_policy_lanes_invalid`, `lanes_tampered`, or `lanes_meta_tampered`; pass `--allow-unmanaged-round` only for explicit manual/unmanaged rounds that were not created by `dispatch-round`.
2. **Persistent Swarm Status Dashboard (`FRONT_DOOR status-monitor`):**
   - Polls read-only `FRONT_DOOR --session <swarm> status`, `<ROUND_DIR>/events.log` (numerically highest `r<N>`), and deliverable byte sizes, printing `PANE | NAME (<lane>%#) | EFFORT | MAIL | PANE_STATE | ACK | DONE | FILES`.
   - When `--auto-answer-dialogs` is explicitly passed after user authorization, runs NTM-CLI-verified `FRONT_DOOR answer-dialogs --session <swarm> --approve-permissions` on a 3-second sub-loop between dashboard renders.

### Round board and task progress

For one snapshot, run the following from the project directory. Use the session
and swarm directory for the same run. Omit `--once` to refresh on changes.

```sh
ntm-swarm status-monitor --session "$session" --swarm-dir "$swarm_dir" \
  --once --plan openspec/changes/my-change/tasks.md
```

Use `--board` alone for session attention and the lane table. The board lists
panes that disappeared, changed generation, stopped their CLI, or show a
workspace trust prompt. For native sessions it shows the dialog class that
NTM reported. Missing pane observations appear as unavailable or unknown.

`--plan FILE` also reads a Markdown checklist on each refresh. Use a
`## Phase` heading and one task per flush-left bullet. Mark completed tasks
with `[x]`, pending tasks with `[ ]`, active tasks with `[~]`, and blocked
tasks with `[!]`. The board shows the first line of each active or blocked
task and the first pending task in file order. Fenced examples are skipped.
The counts reflect the marks in the selected file. Use the lane table and
`watch-round` receipts to check worker progress and round completion.

## 5. `ntm-swarm.sh`-Only Dialog Handling & Mid-Round Pane Recovery

- **`ntm-swarm.sh`-only boundary (`FRONT_DOOR answer-dialogs --session <swarm>`, `U-05`, `U-10`, `U-11`):**
  1. Never invokes raw `tmux` (`list-panes`, `capture-pane`, `send-keys`) OR the low-level `ntm` binary (`ntm status`, `ntm --robot-dialogs`, `ntm --robot-answer-dialog`) directly; low-level `ntm` calls remain strictly confined inside `scripts/lib/ntm_swarm.sh` (`ntm_swarm::_ntm`).
  2. Verifies **both** recorded ownership and live pane generation (`cli_running == true`, `pane_started_at`, `generation_matches_record == true`) via `FRONT_DOOR --session <swarm> status` immediately before and after acting — failing closed (`rc=3`) if a pane process was replaced in-place.
  3. Captures live screens through `FRONT_DOOR tail <full-session> <pane> 28` using the recorded window `pane_index` (normalizing both object maps and array replies so global pane IDs like `%31` at index `0` resolve cleanly) and resolves all 5 dialog classes (`update_modal`, `feedback_survey`, `folder_trust`, `claude_permission`, `codex_approval` + numbered single-step `1. Yes` / `Approve` options, refusing `trust all`/`allow all`/`always allow`) exclusively via `FRONT_DOOR answer` (`--dry-run` -> `--confirm`).
- **Mid-run Cask/binary invalidation:** Upgrading a CLI (e.g., `brew upgrade --cask codex`) while panes run deletes versioned helpers (`ENOENT` / `AGENT_MAIL_UNAVAILABLE`). Recover cleanly:
  1. `FRONT_DOOR recover <full-session> --pane=%K`
  2. `FRONT_DOOR --session <swarm> register-agents --lead <LEAD>`
  3. Do **not** hand-edit `lanes.txt` or `lanes-meta.tsv` mid-round on a managed round: `dispatch-round` integrity-pins both files in coordinator-private `policy.env`, so hand edits fail closed in `watch-round` with exit `6` (`lanes_tampered` / `lanes_meta_tampered`). Re-run `FRONT_DOOR dispatch-round` to republish fresh authoritative tables and `policy.env`. Only for manual/unmanaged rounds without `policy.env` may an operator update `%K` in `lanes.txt` / `lanes-meta.tsv`, regenerate `prompt-<slug>.md`, re-send `%K` via `FRONT_DOOR send`, and explicitly pass `--allow-unmanaged-round` to `watch-round`.

## 6. Multi-Round Convergence Gate

After `watch-round` emits `WATCH-END`:
1. Verify JSON sidecars (`jq -e .`) and sentinel report nonces.
2. Verify `FRONT_DOOR tree-verify` matches the pre-round manifest on read-only rounds.
3. Synthesize updates and record accepted/rejected findings in `r<N>/LEDGER.json`.
4. Compact each idle lane (`FRONT_DOOR context <full-session> %K compact`), refresh contact links (`register-agents --lead <LEAD>`), and dispatch `r<N+1>` until `0` Critical and `0` High findings remain across all lanes.

## 7. Clean Teardown

1. `touch "${SWARM_DIR}/STOP_STATUS_MONITOR"` so `status-monitor` exits `0`.
2. `FRONT_DOOR cleanup <full-session>` to terminate owned panes and release Agent Mail file leases.
3. Confirm `FRONT_DOOR --session <swarm> status` reports `cleaned_up` and run a final `FRONT_DOOR tree-verify` check.
