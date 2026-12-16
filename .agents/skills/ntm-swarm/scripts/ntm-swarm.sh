#!/usr/bin/env bash
# scripts/ntm-swarm.sh: front door for owned NTM swarms and two-plane messaging.
# Bash 3.2+ compatible. See scripts/lib/ntm_swarm.sh for the library contract.

set -euo pipefail

# Follow a PATH link (for example ~/.local/bin/ntm-swarm) to the real script,
# so lib/ resolves next to it. Bash 3.2 has no `readlink -f`.
script_path="${BASH_SOURCE[0]}"
while [[ -L "${script_path}" ]]; do
  link_target="$(readlink "${script_path}")"
  case "${link_target}" in
    /*) script_path="${link_target}" ;;
    *) script_path="$(dirname "${script_path}")/${link_target}" ;;
  esac
done
script_dir="$(cd "$(dirname "${script_path}")" && pwd -P)"
unset script_path link_target
# Keep optional protocol prerequisites outside legacy lifecycle initialization.
if [[ "${1:-}" == protocol ]]; then
  shift
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_protocol.sh
  source "${script_dir}/lib/ntm_protocol.sh"
  ntm_protocol::main "$@"
  exit $?
fi
if [[ "${1:-}" == tree-capture || "${1:-}" == tree-verify || "${1:-}" == hashline-anchor ]]; then
  coord_lib="${NTM_COORDINATOR_LIB_PATH:-${script_dir}/lib/ntm_coordinator.sh}"
  if [[ ! -r "${coord_lib}" ]]; then
    printf 'ntm-swarm: error: coordinator module unavailable: %s\n' "${coord_lib}" >&2
    exit 69
  fi
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_coordinator.sh
  source "${coord_lib}"
  ntm_coord::dispatch "$@"
  exit $?
fi
# shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_swarm.sh
source "${script_dir}/lib/ntm_swarm.sh"

trap 'ntm_swarm::cleanup_handler' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

usage() {
  cat <<EOF
Usage:
  ntm-swarm.sh [--session NAME] <command> [args]

  protocol <prepare|compose|handoff|validate> --request FILE|- [--output DIR]
                                        generate and validate retained task artifacts; never sends

  provenance capture --assignment FILE --source-root DIR --phase start|finish
  compose-event --assignment FILE --report FILE --seq N --coordinator NAME
  compose-event --assignment FILE --event EVENT --payload FILE --seq N --coordinator NAME
                                        pure owned-assignment composer: substantive report fields in,
                                        exact native send_message arguments out; never sends, calls
                                        Beads, or writes persistent helper state. Retain its exact
                                        output for one identical uncertain-delivery retry. --report
                                        preserves DONE; --event/--payload accepts all seven events
                                        through the existing Bash composer without retained state

Lifecycle (SESSION may be LABEL or ${NTM_SWARM_PROJECT_SLUG}--LABEL):
  doctor [SESSION] [--lead NAME] [--fix]
                                        tools, providers, Agent Mail (/healthz, store size, allow rules,
                                        Agy MCP config), and skill front matter; with SESSION also each
                                        lane: mail name, contact link to the lead, open dialogs, Claude
                                        settings newer than the pane, plan-mode Claude. Each finding names
                                        its fix as safe or approval; --fix applies only the safe ones
                                        (register-agents --lead). Exit 1 while a finding remains
  spawn [SESSION] [--agents SPEC | --lanes-file FILE] [--allow-project-personas] [--mode MODE] [--worktrees] [--dry-run [--show-personas] | --confirm PLAN]
                                        SPEC is KEY=N[:MODEL][#REF(+REF)*],... with keys cc, cod, agy, agyx, cop
                                        (REF is [plugin:|user:|project:]ROLE; bare ROLE means plugin:ROLE;
                                        qa-reviewer, reviewer, adversarial-reviewer, test-engineer, implementer,
                                        researcher, planner); or pass --lanes-file FILE (schema ntm-personas/v1).
                                        --allow-project-personas opts into project: roles or in-repo manifests/files
                                        and requires --dry-run (showing rendered persona_lanes) + --confirm PLAN.
                                        --show-personas (with --dry-run) prints resolved sources, digests, and
                                        rendered text with mutations=none.
                                        MODE default|plan|edits|auto|yolo, or a map such as
                                        cc:plan+cod:edits+all:auto (see ntm-agent-mode.sh --help). Without
                                        --mode, NTM_SWARM_MODE, or a server mode, lanes start in yolo (keys
                                        whose lanes all have #planner start in plan), behind the yolo
                                        gate below; a partial --mode map gives other keys the default
                                        (NTM_SWARM_DEFAULT_MODE changes it, e.g. auto; none = no mode flags);
                                        pane env (and fail-closed recover) only with a mode or an
                                        NTM_AGENT_MODE the tmux server inherited. --confirm PLAN is accepted in
                                        all modes and required for yolo, --worktrees, or project personas;
                                        exit 9 on a changed plan, exit 3 when the session already exists,
                                        exit 4 when a Codex model/effort is absent from models_cache.json.
                                        See docs/native-worktrees.md; dirty snapshots are unsupported
  eval-run --eval-manifest PATH --eval-manifest-sha256 SHA --run-dir DIR
                                        one fresh frozen scientific attempt through the same owner;
                                        machine readiness, exclusive start gate and terminal receipts;
                                        spent or uncertain attempts never recover or replay
  status [SESSION]                      the record plus each pane's mode, NTM working state, and
                                        the last event sent with event (STATUS summary), cli_running and
                                        pane_alive, and warnings cli_not_running, pane_gone, and
                                        spawn_interrupted (a spawn whose launcher died); a session
                                        without a record (a native session) shows NTM's
                                        status plus each pane's working state and dialog class
  watch ROUND_DIR... --lead NAME [--format lines|table] [--swarm S] [--interval 30] [--timeout 7200]
        [--only KIND[:LANE],...] [--until KIND[:LANE],...]   (KIND * with a LANE: every line of that lane)
                                        several ROUND_DIRs run one watcher each in one stream (each line
                                        starts with its round folder); --only keeps the matching lines
                                        (KIND is a line kind such as REPORT, DIALOG, ACK-TIMEOUT, INVALID,
                                        or an event such as NACK, BLOCKED, ISSUE, CONTRACT, DONE;
                                        WATCH-END, WATCH-TIMEOUT, and WATCH-BLOCKED always print); --until stops at the
                                        first matching line, prints WATCH-UNTIL, stops the watchers, exit 0
        [--once] [--from-start] [--bead ID] [--report-dir DIR] [--report-prefix P] [--mail-after ID]
        [--heartbeat 300]
                                        watch one round. lines (default; for CLI monitors, one line per
                                        change): EVENT, REPORT, REPORT-STARTED, PANE <lane> <state> <pane>, DIALOG
                                        (class approval cli=claude|codex|agy|copilot, trust_screen, ...),
                                        DIALOG-CLEARED, ACK-TIMEOUT,
                                        WATCH-END ... from agent_mail.sh watch; it reads lane events from
                                        a cursor, checks swarm/round/nonce/seq, and writes Pattern B
                                        reports. Name the swarm in the lanes.txt header (# swarm=S) or
                                        with --swarm. table (implied by --bead, --report-*, --heartbeat;
                                        --mail-after applies to both formats): the human lane table and
                                        each new message. Rows of ROUND_DIR/lanes.txt name their session
                                        and mail name, then optional report=PATH (a .md report: first line
                                        the nonce, last "END <nonce>"), sidecar=PATH (required JSON sidecar),
                                        and mail=none (no Agent Mail; done on the report or a pane line
                                        "DONE <nonce>"). One watcher per round (a second exits 75). Exit 0 at
                                        WATCH-END, 6 at WATCH-TIMEOUT or WATCH-BLOCKED, 64 on bad usage
  send <SESSION> <PANE> <PROMPT_FILE> [--nonce HEX32] [--dry-run]
                                        prints nonce=<32 hex>; --nonce reuses the lane's round
                                        nonce (lanes.txt, DONE) so all three match
  context <SESSION> <PANE> compact|clear
                                        reuse a lane between rounds: send its CLI's own /compact or
                                        /clear (Codex: /new) to the idle pane with send's guards
                                        (Claude, Codex, Copilot);
                                        exit 64 for a CLI with no known command; shared sessions may respawn;
                                        native workspaces retain state (see references/native-worktrees.md)
  answer <SESSION> <PANE> --choice option-K|approve|decline|dismiss (--dry-run | --confirm PLAN) [--expect-label LABEL]
                                        answers an NTM-classified folder-trust or consented single-step
                                        approval dialog through ntm --robot-answer-dialog; --dry-run prints
                                        the plan token; exit 3 ownership, or the dialog names no recognizable
                                        folder or another folder; 4 refused; 1 NTM refused; 6 unknown (pane
                                        held); 9 stale plan; 75 locked. Screen-only modals (Agy/Claude
                                        feedback survey with --choice dismiss -> 0, Codex Update available
                                        with --choice dismiss -> Escape, or consented single-step approval
                                        with --choice approve) use the same --dry-run and --confirm PLAN lock
  approval inspect <SESSION> <PANE>      read-only owned-pane approval cue; returns sanitized JSON
                                        with state possible|none|unknown and request_verified=false.
                                        It never answers a dialog or verifies the request; exit 64 usage,
                                        3 ownership/config/identity, 1 observation or diagnostic failure
  passthrough [status | (on|all|off) [--persist] (--dry-run | --confirm PLAN)]
                                        tmux allow-passthrough, so terminal notifications from a lane or
                                        lead inside tmux reach the outer terminal (on: visible panes; all:
                                        invisible panes too; off: none). status is read-only (live value,
                                        config file, persisted line); --dry-run prints the change and the
                                        plan token; --confirm PLAN sets the live global option and, with
                                        --persist, appends an allow-passthrough override to the tmux config
                                        (NTM_SWARM_TMUX_CONFIG, else ~/.tmux.conf or
                                        ~/.config/tmux/tmux.conf) after a .bak-ntm-swarm-<UTC> backup;
                                        exit 4 no tmux server or a symlinked config; 9 stale plan
  trust [claude|codex|agy|copilot...] (--dry-run | --confirm PLAN)
                                        record folder trust for this project in each CLI's own store
                                        (Claude and Codex: the main checkout; Agy and Copilot: this folder;
                                        none named means claude, codex, and agy), so a pane never stops at a trust screen
                                        (NTM does not classify Agy's); --dry-run prints each entry, the
                                        hook sources the trust enables, and the plan token; exit 3 root
                                        refused; 4 store refused or records untrusted; 9 stale plan;
                                        75 a store kept changing
  wait <SESSION> <PANE> [TIMEOUT]       TIMEOUT is seconds or N(s|m|h), default NTM_SWARM_LANE_TIMEOUT
                                        (300s); a bare number means seconds (120 = 120s). NTM is asked in
                                        slices of NTM_SWARM_WAIT_SLICE seconds (default 30); a %N pane NTM
                                        still calls working counts as complete when its screen is unchanged
                                        at the input prompt with no dialog or working cue
  tail <SESSION> <PANE> [LINES]         the last LINES lines (default 80) of the pane
  recover [SESSION] --pane=%N           also: recover [SESSION] %N
  cleanup [SESSION]                     exit 3 when ownership cannot be proven
                                        native workspace recover, cleanup and lease release refuse;
                                        retain state pending independent writer/child reconciliation

Identity (session from --session, NTM_SWARM_SESSION, or the default):
  pane <AGENT>
  identity <AGENT>
  identities
  urn <AGENT>
  slug <AGENT>

Committed worker resources (read-only; no native readiness or dispatch):
  worker-resources ROOT PROFILE parent|leaf ROLE [DOMAIN...]
                                        compile declared skill/support resources from committed bytes;
                                        PROFILE is project-root-relative. Outputs a deterministic inventory,
                                        never installs resources, starts tools, or grants task readiness

Agent Mail (session-scoped; AGENT is a slot, type, pane id, or mail name):
  register-agents [--lead NAME]         prints each lane's mail name; --lead also gives every lane an
                                        approved 7-day contact link to the lead, so a new or relaunched
                                        lane's first send is not held for a handshake (run it each round)
  reserve <AGENT> <PATH...>             exclusive, TTL 900 s; exit 7 on persistent conflict
  renew <AGENT> [SECONDS]               non-zero when a recorded lease lapsed
  release <AGENT> [PATH...]
  mail <FROM> <TO> <SUBJECT> <BODY> [--notify @hcom-name]...
  notify <FROM> <MSG_ID> <@hcom-name...>  resend the pointer only
  ack <AGENT> <MSG_ID>
  inbox <AGENT>
  brief <AGENT> --coordinator NAME [--thread ID] [--events] [--assignment FILE]
                                        print the Agent Mail protocol for a registered agent
                                        (ACK on start, ISSUE/BLOCKER, DONE); prepend it to a prompt;
                                        --events appends the ntm-swarm-event/v1 protocol;
                                        --assignment validates a scoped Beads snapshot and emits
                                        task-bound Mail request/report scaffolds (implies --events)
  event <AGENT> <EVENT> --swarm S --round N --lane L --nonce HEX --to NAME[,NAME]
        [--seq N] [--thread ID] [--field k=v]... [--report PATH]
                                        send an ntm-swarm-event/v1 packet as AGENT (am fallback;
                                        composed by plugins/artagon-ntm-swarm/scripts/agent_mail.sh)
  guard-check <AGENT> <REL_PATH>
  guard-install
  hcom-status
  hcom-hooks-status

Coordinator (effort=high mandatory; lazy-sources lib/ntm_coordinator.sh):
  dispatch-round --session FULL --swarm S --round N --lead NAME --round-dir DIR --lanes SLUG:LANE:%N[@high],...
  watch-round --round-dir DIR --lead NAME --swarm S [--lanes ...] [--interval SEC] [--heartbeat SEC] [--timeout SEC]
  status-monitor --session SESSION --swarm-dir DIR [--lanes ...] [--interval SEC] [--auto-answer-dialogs] [--once] [--board] [--plan FILE]
  answer-dialogs --session SESSION [--approve-permissions] [%N ...]
  tree-capture <MANIFEST_FILE>
  tree-verify <MANIFEST_FILE>
  hashline-anchor <FILE> <START_LINE> <END_LINE>

Environment:
  NTM_SWARM_SESSION, NTM_SWARM_AGENTS, NTM_SWARM_MODE, NTM_SWARM_DEFAULT_MODE (default yolo),
  NTM_SWARM_SCRATCH_DIR, NTM_SWARM_SNAPSHOT_BASE, NTM_SWARM_MAX_RETRIES,
  NTM_SWARM_LANE_TIMEOUT (default 300s), NTM_SWARM_TIMEOUT_CAPTURE_LINES (default 80),
  NTM_SWARM_WAIT_SLICE (seconds per NTM wait call, default 30),
  NTM_SWARM_PANE_INIT_DELAY_MS (default 15000; raise it when spawn refuses a busy pane),
  NTM_SWARM_CODEX_MODEL_CHECK (default 1; set 0 to skip Codex models_cache.json preflight),
  NTM_SWARM_HCOM_TIMEOUT (seconds per HCOM notify, default 30),
  NTM_SWARM_AM_TRANSPORT (auto|http|cli), NTM_SWARM_AM_URL (loopback only),
  AGENT_MAIL_BEARER_TOKEN (read by the helper; never passed on argv).

Options:
  -h, --help    Show this help message.
EOF
}

require_args() {
  local count="$1"
  local needed="$2"
  local message="$3"
  if ((count < needed)); then
    printf 'ntm-swarm: error: %s\n' "${message}" >&2
    return 64
  fi
}

main() {
  # NTM_SWARM_SESSION is read by ntm_swarm::canonical_session in this shell.
  # shellcheck disable=SC2034
  while (($# > 0)); do
    case "$1" in
      --session)
        [[ -n "${2:-}" ]] || {
          printf 'ntm-swarm: error: --session requires NAME\n' >&2
          return 64
        }
        NTM_SWARM_SESSION="$2"
        shift 2
        ;;
      --session=*)
        NTM_SWARM_SESSION="${1#--session=}"
        shift
        ;;
      *) break ;;
    esac
  done

  local command="${1:-}"
  shift || true

  case "${command}" in
    protocol)
      ntm_swarm::_err 'protocol takes its session from request/context; global --session is unsupported. Invoke ntm-swarm protocol directly'
      return 64
      ;;
    eval-run)
      local eval_manifest="" eval_sha="" eval_run_dir=""
      while (($# > 0)); do
        require_args $# 2 'eval-run options require values' || return
        case "$1" in
          --eval-manifest) eval_manifest="$2" ;;
          --eval-manifest-sha256 | --sha256) eval_sha="$2" ;;
          --run-dir) eval_run_dir="$2" ;;
          *)
            printf 'ntm-swarm: unknown eval-run option\n' >&2
            return 64
            ;;
        esac
        shift 2
      done
      [[ -n "${eval_manifest}" && -n "${eval_run_dir}" && "${eval_sha}" =~ ^[a-f0-9]{64}$ ]] || return 64
      ntm_swarm::eval_run "${eval_manifest}" "${eval_sha}" "${eval_run_dir}"
      ;;
    doctor)
      local doctor_session="" doctor_lead="" doctor_fix=0 doctor_rc=0
      while (($# > 0)); do
        case "$1" in
          --lead)
            require_args $# 2 'doctor --lead requires the lead mail name'
            doctor_lead="$2"
            shift 2
            ;;
          --lead=*)
            doctor_lead="${1#--lead=}"
            shift
            ;;
          --fix)
            doctor_fix=1
            shift
            ;;
          -*)
            printf 'ntm-swarm: error: doctor takes [SESSION] [--lead NAME] [--fix]\n' >&2
            return 64
            ;;
          *)
            [[ -z "${doctor_session}" ]] || {
              printf 'ntm-swarm: error: doctor takes one SESSION\n' >&2
              return 64
            }
            doctor_session="$1"
            shift
            ;;
        esac
      done
      if ((doctor_fix)) && [[ -z "${doctor_session}" || -z "${doctor_lead}" ]]; then
        printf 'ntm-swarm: error: --fix needs a SESSION and --lead NAME\n' >&2
        return 64
      fi
      ntm_swarm::doctor || doctor_rc=$?
      if [[ -n "${doctor_session}" || -n "${doctor_lead}" ]]; then
        doctor_session="$(ntm_swarm::canonical_session "${doctor_session}")"
        ntm_swarm::doctor_session "${doctor_session}" "${doctor_lead}" "${doctor_fix}" || doctor_rc=1
      elif ((doctor_fix)); then
        printf 'ntm-swarm: error: --fix needs a SESSION and --lead NAME\n' >&2
        return 64
      fi
      if ((doctor_rc == 0)); then
        printf 'ntm_swarm: doctor check passed\n'
      fi
      return "${doctor_rc}"
      ;;
    spawn)
      # mode_source records where the mode came from: only argv may select yolo.
      local session="" agents="" lanes_file="" mode="${NTM_SWARM_MODE:-}" mode_source=env
      local spawn_dry_run=0 spawn_confirm="" spawn_worktrees=0 spawn_allow_proj=0 spawn_show_personas=0
      local agents_given=0 lanes_given=0
      while (($# > 0)); do
        case "$1" in
          --agents | --lanes-file | --mode | --confirm)
            [[ -n "${2:-}" ]] || {
              printf 'ntm-swarm: error: %s requires a value\n' "$1" >&2
              return 64
            }
            case "$1" in
              --agents)
                agents="$2"
                agents_given=1
                ;;
              --lanes-file)
                lanes_file="$2"
                lanes_given=1
                ;;
              --mode) mode="$2" mode_source=argv ;;
              *) spawn_confirm="$2" ;;
            esac
            shift 2
            ;;
          --agents=*)
            agents="${1#--agents=}"
            agents_given=1
            shift
            ;;
          --lanes-file=*)
            lanes_file="${1#--lanes-file=}"
            [[ -n "${lanes_file}" ]] || {
              printf 'ntm-swarm: error: --lanes-file requires a value\n' >&2
              return 64
            }
            lanes_given=1
            shift
            ;;
          --mode=*)
            mode="${1#--mode=}"
            mode_source=argv
            shift
            ;;
          --confirm=*)
            spawn_confirm="${1#--confirm=}"
            shift
            ;;
          --dry-run)
            spawn_dry_run=1
            shift
            ;;
          --show-personas)
            spawn_show_personas=1
            shift
            ;;
          --allow-project-personas)
            spawn_allow_proj=1
            shift
            ;;
          --worktrees)
            spawn_worktrees=1
            shift
            ;;
          -*)
            printf 'ntm-swarm: error: unknown spawn option: %s\n' "$1" >&2
            return 64
            ;;
          *)
            session="$1"
            shift
            ;;
        esac
      done
      if ((agents_given == 1 && lanes_given == 1)); then
        printf 'ntm-swarm: error: spawn takes --agents or --lanes-file, not both\n' >&2
        return 64
      fi
      if ((spawn_show_personas == 1 && spawn_dry_run == 0)); then
        printf 'ntm-swarm: error: --show-personas requires --dry-run\n' >&2
        return 64
      fi
      ntm_swarm::spawn "${session}" "${agents}" "${mode}" "${mode_source}" "${spawn_dry_run}" "${spawn_confirm}" "${spawn_worktrees}" "" "" "" "${lanes_file}" "${spawn_allow_proj}" "${spawn_show_personas}"
      ;;
    status)
      local session file
      session="$(ntm_swarm::canonical_session "${1:-}")"
      file="$(ntm_swarm::ownership_file "${session}")"
      if [[ -f "${file}" ]]; then
        ntm_swarm::status_view "${session}" "${file}"
      else
        local config
        config="$(ntm_swarm::ensure_config)"
        ntm_swarm::status_native "${session}" "${config}"
      fi
      ;;
    watch)
      ntm_swarm::watch "$@"
      ;;
    provenance)
      [[ "${1:-}" == capture ]] || return 64
      shift
      local capture_assignment="" capture_root="" capture_phase=""
      while (($# > 0)); do
        case "$1" in
          --assignment | --source-root | --phase)
            require_args $# 2 "provenance capture option requires a value" || return
            [[ -n "$2" ]] || return 64
            case "$1" in
              --assignment)
                [[ -z "${capture_assignment}" ]] || return 64
                capture_assignment="$2"
                ;;
              --source-root)
                [[ -z "${capture_root}" ]] || return 64
                capture_root="$2"
                ;;
              --phase)
                [[ -z "${capture_phase}" ]] || return 64
                capture_phase="$2"
                ;;
            esac
            shift 2
            ;;
          *) return 64 ;;
        esac
      done
      [[ -n "${capture_assignment}" && -n "${capture_root}" && -n "${capture_phase}" ]] || return 64
      # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_provenance.sh
      source "${script_dir}/lib/ntm_provenance.sh" || return 1
      ntm_provenance::capture "${capture_assignment}" "${capture_root}" "${capture_phase}"
      ;;
    compose-event)
      local compose_start="" compose_finish="" compose_root=""
      local compose_assignment="" compose_report="" compose_payload="" compose_seq="" compose_coordinator="" compose_event=""
      while (($# > 0)); do
        case "$1" in
          --assignment | --report | --payload | --event | --seq | --coordinator | --provenance-start | --provenance-finish | --source-root)
            require_args $# 2 'compose-event options require a value' || return
            [[ -n "$2" ]] || return 64
            case "$1" in
              --provenance-start)
                [[ -z "${compose_start}" ]] || return 64
                compose_start="$2"
                ;;
              --provenance-finish)
                [[ -z "${compose_finish}" ]] || return 64
                compose_finish="$2"
                ;;
              --source-root)
                [[ -z "${compose_root}" ]] || return 64
                compose_root="$2"
                ;;
              --assignment)
                [[ -z "${compose_assignment}" ]] || return 64
                compose_assignment="$2"
                ;;
              --report)
                [[ -z "${compose_report}" ]] || return 64
                compose_report="$2"
                ;;
              --payload)
                [[ -z "${compose_payload}" ]] || return 64
                compose_payload="$2"
                ;;
              --event)
                [[ -z "${compose_event}" ]] || return 64
                compose_event="$2"
                ;;
              --seq)
                [[ -z "${compose_seq}" ]] || return 64
                compose_seq="$2"
                ;;
              --coordinator)
                [[ -z "${compose_coordinator}" ]] || return 64
                compose_coordinator="$2"
                ;;
            esac
            shift 2
            ;;
          *)
            ntm_swarm::_err 'compose-event takes assignment, seq, coordinator and either --report FILE or --event EVENT --payload FILE'
            return 64
            ;;
        esac
      done
      if [[ -z "${compose_assignment}" || -z "${compose_seq}" || -z "${compose_coordinator}" ]]; then
        ntm_swarm::_err 'compose-event requires assignment, seq, and coordinator'
        return 64
      fi
      if [[ -n "${compose_report}" ]]; then
        if [[ -n "${compose_payload}" || ( -n "${compose_event}" && "${compose_event}" != DONE ) ]]; then
          ntm_swarm::_err '--report applies to DONE only and cannot be combined with --payload'
          return 64
        fi
        ntm_swarm::compose_event "${compose_assignment}" "${compose_report}" "${compose_seq}" "${compose_coordinator}" DONE "${compose_start}" "${compose_finish}" "${compose_root}"
      elif [[ -n "${compose_payload}" && -n "${compose_event}" ]]; then
        ntm_swarm::compose_event "${compose_assignment}" "${compose_payload}" "${compose_seq}" "${compose_coordinator}" "${compose_event}" "${compose_start}" "${compose_finish}" "${compose_root}"
      else
        ntm_swarm::_err 'compose-event requires either --report FILE or --event EVENT --payload FILE'
        return 64
      fi
      ;;
    worker-resources)
      require_args $# 4 'worker-resources requires ROOT PROFILE parent|leaf ROLE [DOMAIN...]'
      # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_worker_resources.sh
      source "${script_dir}/lib/ntm_worker_resources.sh" || return 1
      ntm_worker_resources::compile "$@"
      ;;
    pane)
      require_args $# 1 'pane requires AGENT'
      ntm_swarm::get_pane_id "$1"
      ;;
    identity)
      require_args $# 1 'identity requires AGENT'
      ntm_swarm::get_identity "$1"
      ;;
    identities)
      ntm_swarm::get_identities
      ;;
    urn)
      require_args $# 1 'urn requires AGENT'
      ntm_swarm::get_urn "$1"
      ;;
    slug)
      require_args $# 1 'slug requires AGENT'
      ntm_swarm::get_slug "$1"
      ;;
    send)
      # Grammar: send <SESSION> <PANE> <PROMPT_FILE> [--nonce HEX32] [--dry-run]
      local send_nonce="" send_args=() send_dry_run=0
      while (($# > 0)); do
        case "$1" in
          --nonce)
            [[ -n "${2:-}" ]] || {
              usage >&2
              return 64
            }
            send_nonce="$2"
            shift 2
            ;;
          --dry-run)
            send_dry_run=1
            shift
            ;;
          *)
            send_args+=("$1")
            shift
            ;;
        esac
      done
      ((${#send_args[@]} == 3)) || {
        ntm_swarm::_err 'send requires SESSION PANE PROMPT_FILE [--nonce HEX32] [--dry-run]'
        return 64
      }
      ntm_swarm::send "${send_args[0]}" "${send_args[1]}" "${send_args[2]}" "${send_nonce}" 0 "${send_dry_run}"
      ;;
    context)
      # Exactly three arguments: a trailing --dry-run or --help must not run a live clear.
      if (($# != 3)); then
        ntm_swarm::_err 'context takes exactly SESSION PANE compact|clear (no options)'
        return 64
      fi
      ntm_swarm::context "$1" "$2" "$3"
      ;;
    approval)
      if (($# != 3)) || [[ "${1:-}" != inspect ]]; then
        ntm_swarm::_err 'approval requires exactly: inspect SESSION PANE'
        return 64
      fi
      ntm_swarm::approval_inspect "$2" "$3"
      ;;
    answer)
      # Grammar: answer <SESSION> <PANE> --choice CHOICE (--dry-run | --confirm PLAN) [--expect-label LABEL]
      local answer_session="" answer_pane="" choice="" expect_label="" confirm="" dry_run=0 positionals=0
      while (($# > 0)); do
        case "$1" in
          --choice | --expect-label | --confirm)
            [[ -n "${2:-}" ]] || {
              printf 'ntm-swarm: error: %s requires a value\n' "$1" >&2
              return 64
            }
            case "$1" in
              --choice) choice="$2" ;;
              --expect-label) expect_label="$2" ;;
              *) confirm="$2" ;;
            esac
            shift 2
            ;;
          --choice=*)
            choice="${1#--choice=}"
            shift
            ;;
          --expect-label=*)
            expect_label="${1#--expect-label=}"
            shift
            ;;
          --confirm=*)
            confirm="${1#--confirm=}"
            shift
            ;;
          --dry-run)
            dry_run=1
            shift
            ;;
          -*)
            printf 'ntm-swarm: error: unknown answer option: %s\n' "$1" >&2
            return 64
            ;;
          *)
            positionals=$((positionals + 1))
            if ((positionals == 1)); then
              answer_session="$1"
            elif ((positionals == 2)); then
              answer_pane="$1"
            else
              printf 'ntm-swarm: error: answer accepts SESSION and PANE only\n' >&2
              return 64
            fi
            shift
            ;;
        esac
      done
      if ((positionals != 2)) || [[ -z "${choice}" ]]; then
        printf 'ntm-swarm: error: answer requires SESSION PANE --choice CHOICE and --dry-run or --confirm PLAN\n' >&2
        return 64
      fi
      ntm_swarm::answer_dialog "${answer_session}" "${answer_pane}" "${choice}" "${expect_label}" "${dry_run}" \
        "${confirm}"
      ;;
    passthrough)
      # Grammar: passthrough [status | (on|all|off) [--persist] (--dry-run | --confirm PLAN)]
      local pt_action="" pt_dry_run=0 pt_confirm="" pt_persist=0
      while (($# > 0)); do
        case "$1" in
          --dry-run)
            pt_dry_run=1
            shift
            ;;
          --persist)
            pt_persist=1
            shift
            ;;
          --confirm)
            [[ -n "${2:-}" ]] || {
              printf 'ntm-swarm: error: --confirm requires a value\n' >&2
              return 64
            }
            pt_confirm="$2"
            shift 2
            ;;
          --confirm=*)
            pt_confirm="${1#--confirm=}"
            shift
            ;;
          -*)
            printf 'ntm-swarm: error: unknown passthrough option: %s\n' "$1" >&2
            return 64
            ;;
          *)
            [[ -z "${pt_action}" ]] || {
              printf 'ntm-swarm: error: passthrough takes one of status, on, all, off\n' >&2
              return 64
            }
            pt_action="$1"
            shift
            ;;
        esac
      done
      ntm_swarm::passthrough "${pt_action:-status}" "${pt_dry_run}" "${pt_confirm}" "${pt_persist}"
      ;;
    trust)
      # Grammar: trust [PROVIDER...] (--dry-run | --confirm PLAN)
      local trust_dry_run=0 trust_confirm=""
      local -a trust_providers=()
      while (($# > 0)); do
        case "$1" in
          --dry-run)
            trust_dry_run=1
            shift
            ;;
          --confirm)
            [[ -n "${2:-}" ]] || {
              printf 'ntm-swarm: error: --confirm requires a value\n' >&2
              return 64
            }
            trust_confirm="$2"
            shift 2
            ;;
          --confirm=*)
            trust_confirm="${1#--confirm=}"
            shift
            ;;
          -*)
            printf 'ntm-swarm: error: unknown trust option: %s\n' "$1" >&2
            return 64
            ;;
          *)
            trust_providers+=("$1")
            shift
            ;;
        esac
      done
      ntm_swarm::trust "${trust_dry_run}" "${trust_confirm}" ${trust_providers[@]+"${trust_providers[@]}"}
      ;;
    wait)
      require_args $# 2 'wait requires SESSION PANE [TIMEOUT]'
      ntm_swarm::wait_pane "$1" "$2" "${3:-${NTM_SWARM_LANE_TIMEOUT:-300s}}"
      ;;
    tail)
      require_args $# 2 'tail requires SESSION PANE [LINES]'
      ntm_swarm::tail_pane "$1" "$2" "${3:-80}"
      ;;
    recover)
      # Grammar: recover [SESSION] (--pane %N | --pane=%N | %N); one of each at most.
      local session="" pane="" value=""
      while (($# > 0)); do
        case "$1" in
          --pane | --pane=*)
            if [[ "$1" == --pane ]]; then
              value="${2:-}"
              shift $(($# > 1 ? 2 : 1))
            else
              value="${1#--pane=}"
              shift
            fi
            ;;
          %*)
            value="$1"
            shift
            ;;
          -*)
            printf 'ntm-swarm: error: unknown recover option: %s\n' "$1" >&2
            return 64
            ;;
          *)
            if [[ -n "${session}" ]]; then
              printf 'ntm-swarm: error: recover accepts one SESSION\n' >&2
              return 64
            fi
            session="$1"
            shift
            continue
            ;;
        esac
        if [[ -n "${pane}" || -z "${value}" ]]; then
          printf 'ntm-swarm: error: recover requires exactly one pane (%%N)\n' >&2
          return 64
        fi
        pane="${value}"
      done
      if [[ -z "${pane}" ]]; then
        printf 'ntm-swarm: error: recover requires --pane=%%N\n' >&2
        return 64
      fi
      ntm_swarm::recover_pane "${session}" "${pane}"
      ;;
    register-agents)
      local lead=""
      while (($# > 0)); do
        case "$1" in
          --lead)
            require_args $# 2 'register-agents --lead requires the lead mail name'
            lead="$2"
            shift 2
            ;;
          --lead=*)
            lead="${1#--lead=}"
            shift
            ;;
          *)
            printf 'ntm-swarm: error: register-agents takes only --lead NAME\n' >&2
            return 64
            ;;
        esac
      done
      ntm_swarm::register_swarm_agents "" "${lead}"
      ;;
    reserve)
      require_args $# 2 'reserve requires AGENT PATH...'
      ntm_swarm::reserve_files "$@"
      ;;
    release)
      require_args $# 1 'release requires AGENT [PATH...]'
      ntm_swarm::release_files "$@"
      ;;
    renew)
      require_args $# 1 'renew requires AGENT [SECONDS]'
      ntm_swarm::renew_files "$1" "${2:-}"
      ;;
    mail)
      require_args $# 4 'mail requires FROM TO SUBJECT BODY'
      ntm_swarm::send_mail "$@"
      ;;
    notify)
      require_args $# 3 'notify requires FROM MSG_ID @name...'
      ntm_swarm::notify "$@"
      ;;
    ack)
      require_args $# 2 'ack requires AGENT MSG_ID'
      ntm_swarm::ack_mail "$1" "$2"
      ;;
    inbox)
      require_args $# 1 'inbox requires AGENT'
      ntm_swarm::inbox "$1"
      ;;
    event)
      require_args $# 2 'event requires AGENT EVENT and options'
      ntm_swarm::event "$@"
      ;;
    brief)
      local brief_agent="" coordinator="" thread="" brief_events=0 brief_assignment=""
      while (($# > 0)); do
        case "$1" in
          --events)
            brief_events=1
            shift
            ;;
          --coordinator | --thread | --assignment)
            [[ -n "${2:-}" ]] || {
              printf 'ntm-swarm: error: %s requires a value\n' "$1" >&2
              return 64
            }
            case "$1" in
              --coordinator) coordinator="$2" ;;
              --thread) thread="$2" ;;
              *) brief_assignment="$2" ;;
            esac
            shift 2
            ;;
          --coordinator=*)
            coordinator="${1#--coordinator=}"
            shift
            ;;
          --thread=*)
            thread="${1#--thread=}"
            shift
            ;;
          --assignment=*)
            brief_assignment="${1#--assignment=}"
            [[ -n "${brief_assignment}" ]] || {
              printf 'ntm-swarm: error: --assignment requires FILE\n' >&2
              return 64
            }
            shift
            ;;
          -*)
            printf 'ntm-swarm: error: unknown brief option: %s\n' "$1" >&2
            return 64
            ;;
          *)
            if [[ -n "${brief_agent}" ]]; then
              printf 'ntm-swarm: error: brief accepts one AGENT\n' >&2
              return 64
            fi
            brief_agent="$1"
            shift
            ;;
        esac
      done
      if [[ -z "${brief_agent}" || -z "${coordinator}" ]]; then
        printf 'ntm-swarm: error: brief requires AGENT --coordinator NAME\n' >&2
        return 64
      fi
      ntm_swarm::brief "${brief_agent}" "${coordinator}" "${thread}" "${brief_events}" "${brief_assignment}"
      ;;
    guard-check)
      require_args $# 2 'guard-check requires AGENT REL_PATH'
      ntm_swarm::guard_check "$1" "$2"
      ;;
    guard-install)
      ntm_swarm::install_guard
      ;;
    hcom-status)
      ntm_swarm::hcom_status
      ;;
    hcom-hooks-status)
      ntm_swarm::hcom_hooks_status
      ;;
    cleanup)
      ntm_swarm::cleanup "${1:-}"
      ;;
    dispatch-round | watch-round | status-monitor | answer-dialogs | tree-capture | tree-verify | hashline-anchor)
      local coord_lib="${NTM_COORDINATOR_LIB_PATH:-${script_dir}/lib/ntm_coordinator.sh}"
      if [[ ! -r "${coord_lib}" ]]; then
        printf 'ntm-swarm: error: coordinator module unavailable: %s\n' "${coord_lib}" >&2
        return 69
      fi
      # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_coordinator.sh
      source "${coord_lib}" || return 1
      ntm_coord::dispatch "${command}" "$@"
      ;;
    -h | --help | help | "")
      usage
      ;;
    *)
      printf 'ntm-swarm: unknown command: %s\n' "${command}" >&2
      usage >&2
      return 64
      ;;
  esac
}

main "$@"
