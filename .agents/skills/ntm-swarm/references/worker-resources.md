# Committed worker resource inventories

`worker-resources` compiles the declared workflow, role and code-intelligence
resources before a controller can build a task-bound bootstrap. It reads Git
and files. It never calls a provider, changes authentication, installs a skill,
builds an index, starts an MCP service, sends Mail or dispatches work.

```bash
(
  umask 077
  bash plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh worker-resources \
    "$PWD" plugins/artagon-ntm-swarm/assets/worker-resources.json parent reviewer \
    >scratch/worker-resources.json
)
```

Use the physical Git root. The profile path is relative to that root, and the
profile and every selected resource must already be committed. The command
emits one JSON object on success; failure emits no partial inventory. Keep
inventories private because physical roots can identify the local account.

Compilation accepts at most 2,048 unique resource paths, including the profile,
instructions and provenance. The other bounds remain: a 128 KiB profile, 512
authored paths per skill, 256 directories per skill, 4 MiB per resource and
32 MiB of unique resource bytes. Exceeding a bound refuses the full inventory.

The profile selects an audience (`parent` or `leaf`), one maintained role and
optional domains. Every selected dependency must exist. Core code intelligence
includes `ntm-swarm`, Ripwire orientation/navigation, tgrep, ck and FFF skills.
Each role includes its own
persona. `ck-search` explicitly includes its setup doctor and probe dependency.
The generated CK probe also binds its runtime-map entry and generated manifest
to the canonical `scripts/lib/ck.sh` bytes and mode.
The profile is a declaration of required resources, not permission to run them.

For selected skills, compilation compares the complete supporting-file set with
authored declarations and generated bundle manifests. It verifies canonical
source bytes, executable modes and upstream pins, and checks that the discovery
path resolves to the declared physical skill root. Only the final discovery
component may be a link; supporting-resource symlinks are refused. Top-level
skill `evals/` is excluded from the runtime closure.

The shell domain uses the project-contained `plugins/artagon-shell` selector and
workflow skills; each standalone skill carries its full runtime closure,
including export-local license and adoption records and the executable quality gate. Discovery links resolve to
those local skill roots. `scripts/sync-shell-skills.py` generates the exact sorted
inventories and the current companion closure; eval files stay outside the NTM
runtime inventory. The package records immutable imported identities, separately
reconstructable historical guidance, and versioned current local hashes in
`plugins/artagon-shell/source-provenance.json`. Companion snapshots are a
mechanical standalone-packaging exception to guidance link-depth warnings;
canonical skill entrypoints retain direct, one-hop references. Closed-link and
byte-equality checks still apply to every projected copy.
Compilation still requires committed, unchanged resources and preserves
`readiness_proven: false`. Do not omit a required domain or copy external files
silently to obtain a successful result.

Inventories contain the current commit, ordered resource and dependency sets,
resource hashes/modes, the profile itself and a digest of the resource closure.
`closure_sha256` hashes the UTF-8 bytes produced by `jq -cjS '.resources'`:
compact recursively sorted object keys, with no trailing newline. It covers the
resource array, not the inventory's root, commit or selection fields. A future
attempt binding must identify the complete inventory and those fields as well.
They always say `authority: resource-inventory-only` and
`readiness_proven: false`. Native discovery, retrieval, tool availability, model
selection, served roots, index freshness and behavior require separate evidence.
The declared FFF tool name does not establish an actual MCP connection.

The bounded filesystem snapshots detect ordinary drift. They do not prevent a
concurrent writer from changing and restoring bytes between reads or provide
OS-level isolation. The controller must bind a current inventory to an active
attempt, assignment and context/workspace generation, then collect native
bootstrap evidence before task dispatch. That controller integration remains
unimplemented; neither this command nor an inventory can set readiness or
authorize a worker assignment. Existing `send` and legacy briefs keep their
current behavior.

The schemas live in `assets/schemas/ntm-worker-resources.schema.json` and
`assets/schemas/ntm-worker-resource-inventory.schema.json`. Their objects are
separate from the closed assignment and event v1 contracts.
