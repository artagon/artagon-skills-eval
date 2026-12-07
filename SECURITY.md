# Security Policy

Report security vulnerabilities privately through GitHub Security Advisories.
Do not open a public GitHub issue, pull request, or comment for any suspected vulnerability.

## Supported Versions

Security fixes apply to the current minor release line only.

| Version | Supported |
| --- | --- |
| `0.2.x` | Yes |
| `< 0.2.0` (Phase-0 bootstrap snapshots) | No |

## Reporting a Vulnerability

1. Open a private advisory at [GitHub Security Advisories](https://github.com/artagon/artagon-skills-eval/security/advisories/new).
2. Include the affected package, command, minimal reproduction steps, observed exit code, and security impact.
3. Redact all credentials, API keys, OAuth tokens, `.env` values, and private transcripts before you submit the report.

### Disclosure Timeline

| Milestone | Target |
| --- | --- |
| Initial acknowledgement | Within 3 business days |
| Triage and severity assessment | Within 7 business days |
| Coordinated fix and public disclosure | Within 90 days (or sooner once a fix ships) |

Maintainers coordinate release notes and advisory publication with the reporter once a verified fix is available.

## Security Boundaries

`artagon-skills-eval` enforces strict fail-closed security boundaries across billing, redaction, holdouts, Nix packaging, and third-party dependencies.
Bypassing any boundary below is in scope for a security report.

### 1. Subscription-First Billing Guard

- Defined in [ADR-0009](docs/adr/0009-harness-eval-dual-auth-and-keychain-separation.md) and narrowed for skill evaluation by [ADR-0016](docs/adr/0016-unified-subscription-skill-eval-and-adapter-architecture.md).
- `subscription` is the default authentication mode across all harnesses (`claude`, `codex`, `agy`, `copilot`).
- `surface: "skill_eval"` unconditionally rejects `api_key` mode and `--allow-api-keys` with `exit 4` (`BillingGuardError`).
- Supervisor processes, Nix shells, and pre-exec trampolines scrub all `METERED_BILLING_ENV_VARS` and metered provider prefixes (`ANTHROPIC_BEDROCK_*`, `ANTHROPIC_VERTEX_*`, `COPILOT_PROVIDER_*`).
- Opt-in `api_key` mode is valid only on `surface: "general"` with an explicit manifest declaration, `--allow-api-keys`, and a positive `FiniteBudget` (`max_cost_usd` or `max_tokens > 0`). API keys stage in `0400` per-trial files, unlink before trial completion, and run with keyring IPC disabled.
- On Linux, subscription keyring access routes through a per-trial read-only, method-only `xdg-dbus-proxy` that omits broad `org.freedesktop.secrets` talk permissions and `Service.Unlock`.

### 2. Capability-Sealed Secret Redaction (`SecretVault` and `RedactedStr`)

- `RedactedStr` is a capability-sealed `str` subclass that rejects direct construction from raw `str`.
- Only `SecretVault.scrub()` (`detect-secrets` plus structured scrubbing) or compile-time `static_redacted_literal()` (enforced by `ast-grep`) can mint a `RedactedStr`.
- Every `EvalError`, trace table, and `structlog` stderr diagnostic scrubs data pre-write.
- Post-run trace exporters fail closed (`exit 5`, `unredacted_trace_export`) if `redaction_applied` is missing or `False`.

### 3. Holdout Quarantine and Custody

- `TrainEvalCase`, `ValEvalCase`, and `TestEvalCase` are separate domain types. Optimizers accept only `QuarantinedOptimizerCorpus` (`train` + `val`) and record `test_executions: Literal[0] = 0`.
- Per-campaign 32-byte CSPRNG HMAC keys and `ledger.key` reside strictly in `0600` files inside `0700` `$XDG_STATE_HOME/artagon-harness-eval/hmac/`, outside OS keyrings and trial `/var/tmp` roots.
- `holdout_ledger.json` updates under `flock(LOCK_EX)` and atomic `os.replace`, blocking gate evaluation after 3 runs per `(skill_id, test_digest)` (`exit 5`).
- Exporting raw `test`/`holdout` traces fails closed across all exporter formats (`exit 5`, `holdout_split_contaminated`) unless `--hash-holdout-payloads` replaces text fields with supervisor `hmac-sha256:<hex>` digests.
- `PromotionPatch` constructs only from a `GateAccepted` proof token and writes a confined `100644` regular file under `0700` `scratch/skill-eval/<run_id>/` outside `plugins/`.

### 4. Hermetic Nix Clean-Source and Path Confinement

- Defined in [ADR-0006](docs/adr/0006-staged-locked-nix-environment.md).
- [flake.nix](flake.nix) applies `lib.fileset.toSource` clean-source filtering and an eval-time forbidden-file guard blocking `.env`, `.venv`, `.beads`, `.ntm`, `scratch`, `logs`, `candidates`, `results`, `holdouts`, `private`, and `auth` from entering `/nix/store/`.
- Host staging uses `O_NOFOLLOW` inside `0700` roots. Trials run inside private `0700` directories under `/var/tmp/art-eval-<uid>/` with ancestor scanning to `/` to prevent ambient dotfile contamination.
- ADR-0012 hot-path shims execute under `python -P -s -m` to prevent `cwd` `sys.path[0]` hijacking.

### 5. Apache-2.0-Only Phoenix and Permissive SPDX Policy

- All runtime and adapter dependencies must satisfy the repository permissive SPDX allowlist (`MIT`, `MIT-0`, `CC0-1.0`, `Apache-2.0`, `BSD-2-Clause`, `BSD-3-Clause`, `BSD-2-Clause-Views`, `0BSD`, `ISC`, `PSF-2.0`, `Python-2.0`, `CNRI-Python`, `MPL-2.0`, `Zlib`, `Unlicense`).
- `artagon-eval-observability` uses strictly Apache-2.0 Phoenix packages (`arize-phoenix-otel`, `arize-phoenix-client`, `openinference-semantic-conventions`).
- The non-OSI `Elastic-2.0` `arize-phoenix` server package and `arize-phoenix-evals` are explicitly banned and blocked by automated license guard tests.

### 6. Execution, Query, and Export Defenses

- `trace-query` opens DuckDB with `access_mode='READ_ONLY'` and `enable_external_access=false`, allowing only a single `SELECT` or `WITH` statement (`exit 2` on DDL, DML, `COPY`, `ATTACH`, `PRAGMA`, or file-reading table functions).
- Post-run trace exporters default to loopback-only endpoints (`127.0.0.1`, `localhost`, `[::1]`) unless remote export is explicitly authorized.
- Waza code graders require explicit `--trust-suite-code` opt-in.
- `EvoSkill` sandboxed candidates run without network access or ambient OAuth credentials. If the OS sandbox is unavailable, candidates require the explicit `--allow-unsandboxed-candidates` opt-in and the tool-free `reflect_no_tools` profile. This fallback records `os_sandbox_active=False` and its integrity downgrade.

## Out of Scope

- Vulnerabilities inside third-party vendor CLI binaries or hosted AI services (`claude`, `codex`, `agy`, `copilot`): report those directly to the upstream vendor.
- Credentials leaked outside `artagon-skills-eval` or committed by an operator to an unrelated repository.
