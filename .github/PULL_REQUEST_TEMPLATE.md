## Summary

<!-- Describe what changed and why. Lead with the outcome. -->

## Linked Issue / OpenSpec Change

- Issue: <!-- e.g. Fixes #123 or N/A -->
- OpenSpec change: <!-- e.g. `openspec/changes/<change-id>/` or N/A -->

## Affected Packages and Surfaces

- [ ] Root umbrella (`artagon-skills-eval`, `pyproject.toml`, `uv.lock`)
- [ ] `packages/artagon-eval-core`
- [ ] `packages/artagon-eval-skills`
- [ ] `packages/artagon-eval-waza`
- [ ] `packages/artagon-eval-dspy`
- [ ] `packages/artagon-eval-skillopt`
- [ ] `packages/artagon-eval-evoskill`
- [ ] `packages/artagon-eval-skillspec`
- [ ] `packages/artagon-eval-observability`
- [ ] `packages/artagon-agent-gen`
- [ ] `rust/agent-gen-hooks-rs`
- [ ] Nix packaging (`flake.nix`, `flake.lock`, `nix/`)
- [ ] Portable Agent Skills and plugin/APM manifests (`skills/`, `apm.yml`, `.*-plugin/`)
- [ ] CI workflows, rules, OpenSpec, or documentation (`.github/`, `rules/`, `openspec/`, `docs/`, root `*.md`)

## Invariant Checklist

- [ ] **FCIS and strict typing:** Domain records inherit `FrozenModel` (`_evolve()`, zero `model_copy(update=...)`), use `Expression` FP types and persistent containers, keep zero `Any`/`cast`/`list`/`dict`/`set` in `domain/`, and add zero `# type: ignore` in `src/`.
- [ ] **Zero silent failures and redaction:** Pure/port paths return `EvalResult[T]`, diagnostics scrub through `SecretVault` / `RedactedStr`, and CLI failures log redacted `structlog` diagnostics to `stderr`.
- [ ] **Subscription-first billing and holdout quarantine:** Metered billing env guards, `skill_eval` subscription-only enforcement, and `QuarantinedOptimizerCorpus` (`test_executions == 0`) remain intact.
- [ ] **Permissive SPDX and Apache-2.0-only Phoenix policy:** All dependencies satisfy the permissive SPDX allowlist; zero `Elastic-2.0` (`arize-phoenix` / `arize-phoenix-evals`) pulls.
- [ ] **Hermetic Nix and architecture boundaries:** ADR-0006 clean-source guards, `lint-imports` (13 contracts), `ast-grep` rules, and Rust `fmt`/`clippy`/`cargo-deny` pass.
- [ ] **Quality gates verified locally:** Ran `make gate` (covering `ruff`, `mypy`, `basedpyright`, exit-safe `radon cc -n C`, 300-LOC, `lint-imports`, `ast-grep`, native agent rules & policy checks, `openspec validate --all --strict`, `skill-lint`, `harness-eval-nix-check --offline`, hot-path tests, and full `pytest --cov --fail-on-skip` under `HYPOTHESIS_PROFILE=ci`).
- [ ] **Docs and public hygiene:** Updated `README.md`, `ABOUT.md`, or `CHANGELOG.md` as needed; all markdown links are repository-relative with zero secrets, `.env` data, or machine-local paths.
- [ ] **DCO sign-off:** Every commit carries a `Signed-off-by:` trailer (`git commit -s`).

## Verification Evidence

<!-- Paste the exact commands executed and observed results (redacted; no secrets or private transcripts). State anything not verified. -->

```text
```
