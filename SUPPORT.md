# Support

Use this guide to find documentation, report bugs, propose enhancements, or escalate security issues for `artagon-skills-eval`.

## Where to Go

| Need | Destination |
| --- | --- |
| Bug, regression, or quality-gate failure | Open a [Bug Report](https://github.com/artagon/artagon-skills-eval/issues/new?template=bug_report.yml). |
| New feature, adapter, verifier, or OpenSpec proposal | Open a [Feature Request](https://github.com/artagon/artagon-skills-eval/issues/new?template=feature_request.yml). |
| Security vulnerability or invariant bypass | Submit a private [GitHub Security Advisory](https://github.com/artagon/artagon-skills-eval/security/advisories/new). Never open a public issue. |
| Code of Conduct report | Follow the private enforcement steps in [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). |

## Documentation

Check these repository guides first:

- [README.md](README.md) — Installation, CLI entrypoints, 4-layer tracing, Nix shells, and verification quickstart.
- [ABOUT.md](ABOUT.md) — Executive overview, design guarantees, architecture, and mechanical gates.
- [CONTRIBUTING.md](CONTRIBUTING.md) — Development setup, OpenSpec `spec-driven-evidence` workflow, PR gates, and DCO sign-off.
- [AGENTS.md](AGENTS.md) — Coding contracts, strict typing rules, and Hypothesis property-testing standards.
- [SECURITY.md](SECURITY.md) — Supported versions, disclosure timeline, and security boundaries.
- [CHANGELOG.md](CHANGELOG.md) — Release history and Phase-0 bootstrap provenance.
- [docs/adr/](docs/adr/) — Architecture Decision Records (`0005`–`0007`, `0009`–`0012`, `0015`–`0016`).
- [docs/PROVENANCE.md](docs/PROVENANCE.md) — Origin lineage from `artagon/artagon-scripts` and vendored skill notices ([NOTICE](NOTICE)).
- [schemas/README.md](schemas/README.md) — Canonical Draft 2020-12 JSON schemas.

## Before You Open an Issue

Include the details below so maintainers can reproduce the problem quickly:

1. Exact command run (for example, `uv run --frozen harness-eval ...` or `nix develop ...`).
2. Observed normative exit code and redacted `stderr` output.
3. Operating system, Python version, `uv` version, and whether Nix mode is active.
4. Minimal reproduction fixture with all API keys, OAuth tokens, `.env` values, and private transcripts removed.
