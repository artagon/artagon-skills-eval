# Native worktrees through the swarm front door

`plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh spawn LABEL --worktrees` opts one spawn into native NTM
worktrees. Omitting the flag keeps the shared-checkout behavior. The library
equivalent adds a seventh `WORKTREES` argument (`0` or `1`) to `ntm_swarm::spawn`;
the existing six arguments retain their meanings.

Run from the canonical project, select agents and a mode, and preview first:

```sh
plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh spawn review --agents cod=1 --mode default --worktrees --dry-run
plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh spawn review --agents cod=1 --mode default --worktrees --confirm PLAN
```

Use the returned plan token. Worktree confirmation applies in every mode.
Preview probes native `--worktrees` support and binds the canonical project and
Mail key, common Git directory, full session, expected native key/path/branch
map, HEAD SHA, required resource blobs, native executable, base config, launcher
profile, persona digests and the existing mode/trust/hook inputs. Changed inputs
require a new preview. No preview allocates a checkout or launches a worker.

The native startup barrier has been source-reviewed only at NTM commit
[`53a1a8bbd712520fd29507b6ef24428aec885a51`](https://github.com/Dicklesworthstone/ntm/blob/53a1a8bbd712520fd29507b6ef24428aec885a51/internal/cli/spawn.go)
(1.38.0); other builds are refused.
At that commit, NTM provisions and revalidates the complete worktree set before
creating panes and checks each checkout again at its launch boundary. The
front door holds a common-Git lock and repeats its committed-input checks
immediately before invoking native spawn. This is a cooperating-controller
lock, not a lock against arbitrary Git commands or an OS sandbox. Keep the
source checkout stable during launch. Live provider startup remains untested
by the hermetic fixture suite.

## Optional input manifest and policy

Commit reviewed source. A project can optionally commit an input manifest at
`.ntm/worktree-inputs.json` to pin extra files:

```json
{
  "schema": "ntm-worktree-inputs/v1",
  "required_paths": [
    "plugins/artagon-ntm-swarm/skills/ntm-swarm/SKILL.md",
    "plugins/artagon-ntm-swarm/skills/ntm-swarm/references/operations.md"
  ]
}
```

When supplied, list every required skill and dependency, task input, and policy
resource as individual files. Include at least one `skills/NAME/SKILL.md` path.
The manifest itself and any present `AGENTS.md` or `.ntm/policy.yaml` are also
pinned; none is mandatory. Without a manifest, NTM does not verify that required
skills are available in the child checkout.
The plan also pins whether each of these three optional inputs is present or
absent. Their presence must not change in a lane, even after a worker commit;
lane verification refuses changes with `optional launch input presence changed
in checkout`.
Paths must be project-relative, committed, nonempty, and free of globs; live
bytes must match their pinned Git blobs. A resource's final path component may
be a committed relative symlink, including a chain of such links, when it
resolves inside the repository to a committed nonempty regular file. The plan
pins every link blob and the final target blob and rechecks them in each lane.
Absolute, escaping, cyclic, dangling, untracked, and changed links or targets
are refused. The controller checks the child after the native provider has
started; these point-in-time checks do not stop concurrent changes. Symlinked
parent directories remain unsupported.
Relative targets may use leading `../` components within the repository;
internal `name/..` traversal, trailing slashes, and terminal `/.` components
remain unsupported.
The manifest itself must remain a regular file, with no symlinked parent
components, before it is parsed. External or ignored skill links are not
copied. The manifest is an input list, not a new NTM setting.
Committed-link validation requires `readlink -n` to hash the exact link bytes.

Dirty tracked, staged and untracked source is refused. Ignored source, configuration
and skill links remain refused. The existing `scratch/`, `.ntm/worktrees/`, and
legacy `.ntm/wt/` exclusions remain. Additional **non-input runtime files** are
recognized only by this closed list:

- Beads: `.beads/beads.db` and its exact `-journal`, `-shm`, `-wal`, `-wal-cert`,
  `-wal-cert-head`, `-fsqlite-ns-gate`, `-fsqlite-ns-use` sidecars; `.write.lock`,
  `.sync.lock`, `.bv.lock`, `daemon.lock`, `daemon.log`, `daemon.pid`,
  `last-touched`, `sync-state.json`, and `sync_base.jsonl` directly under `.beads/`.
- Default issue history: `.beads/.br_history/issues.YYYYMMDD_HHMMSS[_fraction][.collision].jsonl`
  and the matching `.jsonl.meta.json` sidecar. Fraction is 1–9 digits; collision
  is numeric. Custom stems, recovery layouts and arbitrary DB filenames remain
  unsupported. The naming follows [Beads history source](https://github.com/Dicklesworthstone/beads_rust/blob/main/src/sync/history.rs).
- Tgrep: `.tgrep/{index.bin,lookup.bin,files.bin,files-extra.bin,filestamps.json,meta.json}`;
  `serve.lock` (observed with installed tgrep 1.2.6);
  `.dirty`, `.index-started`, `.indexing`, `.last_refresh`; and
  `.refresh.lock/owner` or `.refresh.lock.reclaim/owner`. These are the documented
  index files and the repository hook markers, not a `.tgrep/**` exemption.
- CK: `.ck/{manifest.json,embeddings.json,ann_index.bin}`, and
  `.ck/tantivy_index/meta.json` or a segment named with hexadecimal characters/
  hyphens ending in `.seg`, per the [documented index layout](https://github.com/beaconbay/ck/blob/main/docs-site/reference/architecture.md).
  Installed CK 0.8.1 additionally uses `.ck/.lock` and `.ck/SOURCEPATH.ck`.
  A mirror is accepted only when `SOURCEPATH` is a canonical, nonhidden relative
  path without glob or control characters, names a regular blob in the pinned
  base commit, and still has regular live source metadata with no symlink
  ancestry. One committed-file inventory validates all mirrors; cache payloads
  are never read. Unknown mirrors and other layouts remain unsupported.

These directories must contain no symlinks or special files; recognized runtime
paths must be regular files. Unknown ignored `.env`, configuration, redirect,
source and cache names still block launch. The classifier never reads runtime
contents, copies them, hydrates a worker, admits them as required resources, or
adds their bytes to source identity. A required manifest path still needs its
committed resource-chain/blob checks. Runtime filename classification is an input
boundary, not authentication of tool-produced bytes or a sandbox.

Beads stays canonical and lead-owned. Index exclusion does not establish child
index freshness or availability: worktree-local tool/index readiness still needs
separate evidence and separately authorized preparation. Do not commit/delete
runtime data or start indexers to force readiness. This allowlist need not accept
every historical cache/recovery layout in an existing checkout.

Assume-unchanged/skip-worktree index flags and submodules are refused because a
clean status alone does not prove those inputs. A prelaunch allowlisted dirty
snapshot has not been implemented. Never hydrate an already running agent to
work around this refusal.

Policies are optional. The wrapper records policy authority at the parent
checkout, using home-first precedence, and pins the home policy digest when
selected. A present project policy is pinned as a committed resource in each
lane. Every lane verification repeats the parent-authority and home-digest
checks. A change in parent authority can block an unchanged lane; changing only
parent project-policy bytes while authority remains project is not detected by
that comparison. An authority change can block send, workspace guard, recovery,
and cleanup checks. Retain affected lanes and investigate the policy drift
before further operations.

The wrapper's CLI send and workspace guard do not establish how native NTM's
REST guard resolves policies. Source review of NTM 1.38.0 shows that its
[REST guard](https://github.com/Dicklesworthstone/ntm/blob/53a1a8bbd712520fd29507b6ef24428aec885a51/internal/serve/server.go#L4824-L4869)
can use [project resolution](https://github.com/Dicklesworthstone/ntm/blob/53a1a8bbd712520fd29507b6ef24428aec885a51/internal/util/dirs.go#L131-L240)
to load an ancestor project's policy. REST guard policy resolution and provider
hook working directories have not been verified at runtime.
These checks do not establish the effective policy or enforcement of every
native operation. This feature does not validate YAML rules, retained defaults,
command matching or provider enforcement. No policy is created or installed.
Policy is advisory and is not containment.

`.gitignore` keeps runtime contents ignored through `.ntm/*`, with exceptions
for policy, config and the input manifest. Do not commit credentials in config.

## Recorded identity and recovery

NTM-managed lane checkouts are exactly
`<canonical-project>/.ntm/worktrees/<full-session>/<native-agent>` on branches
`ntm/<full-session>/<native-agent>`. Native keys such as `cc_1` and `cod_1` are
separate from slots, model labels and Mail names. Existing `.ntm/wt/` checkouts
are not migrated or cleaned.

Independently managed task worktrees use
`<canonical-project>/.ntm/worktrees/tasks/<task-id>`. They are operator-owned,
not lane checkouts in the swarm front door's ownership record. Their paths are
excluded from the committed-input scan; that exclusion does not establish
their status or preserve their results. The `tasks` segment is reserved by
repository convention, but NTM does not enforce that reservation. A native
session named `tasks` uses the same directory and can collide with task
worktrees; do not use that native session name.

The operator is responsible for task worktree work, integration, and removal.
After confirming writers have stopped and desired changes are preserved,
integrate the task branch by an appropriate fast-forward or merge and verify
its ancestry and clean state. A clean `git status` does not show ignored
files, and `git worktree remove` can delete them, including `scratch/`
evidence. Inventory ignored results without exposing sensitive names and
preserve needed evidence outside the worktree before removing it. Do not use
native session cleanup for an independently managed task worktree.

The versioned companion `ownership.json.workspaces.json` records the immutable
plan, run identity, provisioning observations, pane/native mappings, physical
checkout generation, captured launch digest and recovery phase. The ownership
record pins its plan digest. Missing or changed evidence fails closed. Partial
provisioning is retained even when native spawn never created a tmux session.
Reusing an existing path, branch or native journal is unsupported.

Binding and dispatch verify each pane's actual CWD, native title/key, Git root,
common directory, registered checkout, branch, base ancestry, generation, and
required resource bytes. A pane may move into a descendant for normal work;
recovery requires its exact recorded root because native restart uses current
CWD and the saved launch spec has no CWD field. The recovery preflight validates
the recorded root, saved launch/profile and committed canonical inputs. The
saved-command fallback routes `respawn-pane -c` to that root, verified with
inert fixtures. Native recovery currently refuses before either restart path
because writer/child quiescence cannot be proven. Retained unknown restart
outcomes stay in `recovering` and block blind replay or dispatch.

Mail always uses the canonical project key. Registration records and compares
the server project ID across lanes; missing or divergent IDs block use while
retaining the registration receipt. Reservation, renewal and guard
checks use the same logical relative paths and reject symlink traversal in
both the canonical root and the lane root, including glob prefixes. These
leases remain advisory and share one namespace across worktrees.

## Preserved results and remaining lifecycle limits

The front door has no independent writer/child reconciliation receipt yet.
Native children and detached builds cannot be proven stopped; idle, parent
exit and boolean receipts are insufficient. Consequently native workspace
`recover`, `cleanup` and explicit lease `release` refuse and preserve panes, leases,
branches, checkouts and journals, including dirty/untracked results.
This is an intermediate safety boundary, not completed lifecycle support.
Acceptance remains open until the controller implements attempt/generation-bound
native-child lifecycle evidence and verifies it on the actual host.

No merge or worktree removal command is exposed. Native blanket `worktrees
clean` force-removes all session checkouts and deletes branches with `-D`;
never call it as a completion step or bypass a PATH guard. Native merge targets
the default branch, so it must not be used to integrate this repository's dirty
feature checkout. A future integration interface needs exact session/native
identity, canonical repository, explicit source/target SHAs, positive merge
eligibility, writer and lease reconciliation, and retained unknown outcomes.
Removal additionally needs preserved results, a recorded disposition, clean
ignored/untracked state and an ancestry proof before non-force removal and
safe branch deletion. None of those native mutation paths was exercised here.
