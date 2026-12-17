## MODIFIED Requirements

### Requirement: Standalone Multi-CLI Plugin, APM Manifests, and `v0.2.0` Release Artifacts
Standalone plugin and APM manifests SHALL stay pointed at `skills/`. `.github/workflows/release.yml` and `scripts/check_release_versions.py` SHALL validate all 3 version groups (`eval` 9 Python packages, `agent-gen` Python package, `agent-gen-hooks-rs` Linux/macOS tarballs), unified `SHA256SUMS`, archive hygiene, and a polyglot consumer matrix before publish.

#### Scenario: Validating standalone skills and plugin manifests in CI
- GIVEN the repository checkout with updated standalone `skills/harness-eval*` and plugin manifests
- WHEN `skill-lint --plugin-dir .` runs
- THEN Tier-0 (`skills-ref`), Tier-1, and Tier-2 manifest parity checks SHALL pass with zero broken links or legacy `plugins/artagon-harness-eval/` references.

#### Scenario: Validating three-group polyglot release inventory and consumer matrix before publish
- GIVEN built dist artifacts for the 10 Python packages, `schemas-v*.tar.gz`, Linux/macOS `agent-gen-hooks-*.tar.gz` tarballs, and unified `SHA256SUMS`
- WHEN `scripts/check_release_versions.py` and the polyglot consumer matrix execute before `publish`
- THEN archive hygiene SHALL reject holdouts, symlinks, and `target/` segments, clean default/`[agent-gen]`/standalone installs SHALL preserve isolation, and both native lanes SHALL run UDS hook dispatch under a mutated `PATH`.
