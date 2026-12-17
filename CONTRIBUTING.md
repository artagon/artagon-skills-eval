# Contributing to `artagon-skills-eval`

Follow this guide to set up your environment, propose changes through OpenSpec, pass all quality gates, and sign off commits.
Read [AGENTS.md](AGENTS.md) for the full coding contract and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) before you contribute.

## Prerequisites

Install these tools before you make changes:

- Python `3.12` or `3.13`
- [`uv`](https://docs.astral.sh/uv/) (`0.11.7` or newer)
- Rust toolchain (`rustc` / `cargo` `>= 1.89`, plus `cargo-deny` for `rust/agent-gen-hooks-rs/`)
- [`ast-grep`](https://ast-grep.github.io/) for structural Python rule checks
- Node.js `22` (for local `openspec` `2.4.0` validation via `.github/ci/openspec`)
- Nix with flakes enabled (optional for local edits; required for hermetic Nix checks)

## Development Setup

### Option A: `uv` Workspace (Recommended for Daily Development)

1. Fork and clone the repository.
2. Sync all workspace packages and development tools from the lockfile:

   ```bash
   uv sync --frozen --group dev
   ```

3. Verify the CLI entrypoints run cleanly:

   ```bash
   uv run --frozen harness-eval --help
   uv run --frozen skill-eval --help
   uv run --frozen skill-lint --help
   uv run --frozen agent-gen --help
   ```

4. Optionally install pre-commit hooks defined in [.pre-commit-config.yaml](.pre-commit-config.yaml):

   ```bash
   pre-commit install
   ```

### Option B: Hermetic Nix `devShells`

[flake.nix](flake.nix) pins `nixos-26.05` ([flake.lock](flake.lock) and [nix/locked-versions.json](nix/locked-versions.json)) and scrubs metered API-key environment variables on entry.

| Shell | Command | Contents |
| --- | --- | --- |
| `default` | `nix develop` | Isolated runtime Python environment, `harness-eval`, `skill-eval`, `skill-lint`, `harness-eval-nix-check`, and base system tools. |
| `dev` | `nix develop .#dev` | Runtime tools plus `agent-gen`, `agent-gen-hooks`, `ruff`, `mypy`, `basedpyright`, `radon`, `ast-grep`, `uv`, `rustc`, `cargo`, `cargo-deny`, `pytest-cov`, and `pytest-xdist`. |
| `skillopt` | `nix develop .#skillopt` | Isolated runtime plus the pinned `skillopt 0.2.0` closure and `skillopt-runner`. |

Run the offline Nix verification check under an empty `$HOME` before changing `flake.nix`, `flake.lock`, or `nix/`:

```bash
nix-instantiate --parse flake.nix >/dev/null
nix flake metadata --no-write-lock-file --no-update-lock-file
uv run --frozen harness-eval-nix-check --offline
nix build .#checks.<system>.offline --no-link
```

Replace `<system>` with your host platform (`aarch64-darwin`, `x86_64-darwin`, `x86_64-linux`, or `aarch64-linux`).

## OpenSpec Workflow (`spec-driven-evidence`)

Behavioral, architectural, and adapter changes use OpenSpec `2.4.0` with the local [spec-driven-evidence](openspec/schemas/spec-driven-evidence/schema.yaml) schema configured in [openspec/config.yaml](openspec/config.yaml).
Read [openspec/project.md](openspec/project.md) and [openspec/AGENTS.md](openspec/AGENTS.md) before you edit any specification.

1. Inspect active changes before you plan work:

   ```bash
   openspec list
   openspec status --change <change-id>
   ```

2. Create or update the change artifacts under `openspec/changes/<change-id>/` (`proposal.md`, `specs/`, `design.md`, `tasks.md`).
3. Write normative requirements with `SHALL` or `MUST`, keep each body under 450 characters, and include at least one `GIVEN`/`WHEN`/`THEN` scenario.
4. Pair pure domain and boundary requirements with Hypothesis `@pytest.mark.property` tests.
5. Validate all OpenSpec files before you commit:

   ```bash
   openspec validate --all --strict
   ```

## Core Engineering Invariants

Every pull request must uphold the contracts documented in [AGENTS.md](AGENTS.md) and [docs/python-architecture-rules.md](docs/python-architecture-rules.md):

- **FCIS and strict models:** Inherit `FrozenModel` for domain records, evolve instances only with `_evolve()`, and use `tuple`, `frozenset`, `PersistentMap`, or `PersistentSet`.
- **FP algebra and typing:** Use `Expression 6.0.1` (`Option`, `Result`, `Either`, `NullableOption`), ban `Any` and `cast` in `domain/`, and keep zero `# type: ignore` comments in `src/`.
- **Adapter & sibling isolation:** Keep `artagon-eval-core` and `artagon-eval-skills` free of direct adapter imports, keep all six adapters mutually independent, and keep `artagon_agent_gen` decoupled from `artagon_eval_*` across all 13 `import-linter` contracts.
- **Security and billing guards:** Preserve subscription-first billing checks, `SecretVault`/`RedactedStr` scrubbing, holdout split quarantine (`test_executions == 0`), and ADR-0006 Nix clean-source filtering.
- **Permissive SPDX policy:** Add only reviewed permissive identifiers (`MIT`, `MIT-0`, `CC0-1.0`, `Apache-2.0`, `BSD-2-Clause`, `BSD-3-Clause`, `BSD-2-Clause-Views`, `0BSD`, `ISC`, `PSF-2.0`, `Python-2.0`, `CNRI-Python`, `MPL-2.0`, `Zlib`, `Unlicense`). Never pull `Elastic-2.0` packages such as `arize-phoenix`.
- **Public repository hygiene:** Use repository-relative markdown links only. Never commit secrets, `.env` files, holdout runs, machine-local home paths, or local file-scheme URIs.

## Pull Request Quality Gates

Run the complete local verification suite via the root [Makefile](Makefile) before you open or update a pull request.
All checks must pass with zero warnings and zero skipped tests.

```bash
# Single command for full polyglot pre-PR parity (static, security, Rust checks/tests/E2E,
# typing contracts, pure >= 85% branch coverage, hotpath, and full workspace --cov):
make gate REQUIRE_CODEX=1

# Fast inner-loop targets during development:
make check-fast          # ruff, exit-safe radon, 300-LOC, ast-grep, native rules
make check-diff          # checks scoped to git-changed files (Python + Rust)
make typecheck           # mypy --strict + basedpyright --strict
make rust-check          # cargo fmt, clippy -D warnings, offline 4-graph cargo-deny
make rust-test           # locked Rust workspace + client-http + otlp tests
make test-rust-e2e       # release build + prebuilt-only Python-to-Rust E2E tests
make agent-gen-test      # agent-gen tests + fresh-JSON >= 85% pure branch ratio
make security            # Bandit static security scan on packages/artagon-agent-gen/src
make test-prop           # deterministic Hypothesis suite (ci profile, --fail-on-skip)
```

For pre-release or deep property testing, run the `thorough` profile (`1000` examples, configured in [conftest.py](conftest.py)):

```bash
make test-prop HYPOTHESIS_PROFILE=thorough
```

## Commit Sign-Off (DCO)

This repository requires Developer Certificate of Origin (DCO) sign-off on every commit (`web_commit_signoff_required: true`).
Sign off every commit with `git commit -s`:

```bash
git commit -s -m "feat(core): add deterministic cassette match check"
```

This adds a `Signed-off-by: Your Name <your.email@example.com>` trailer confirming you have the right to submit the contribution under the [MIT License](LICENSE).

## Submitting a Pull Request

1. Create a focused branch from `main`.
2. Update documentation ([README.md](README.md), [ABOUT.md](ABOUT.md), [CHANGELOG.md](CHANGELOG.md)) in the same pull request when you change CLIs, packages, schemas, or workflows.
3. Fill out every section of `.github/PULL_REQUEST_TEMPLATE.md`, including verification commands and observed results.
4. Keep commits signed off (`git commit -s`) and wait for all CI checks to pass.

## Need Help?

See [SUPPORT.md](SUPPORT.md) for issue routing and documentation links, and [SECURITY.md](SECURITY.md) for private vulnerability reporting.
