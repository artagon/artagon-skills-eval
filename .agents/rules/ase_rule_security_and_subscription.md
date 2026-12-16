---
trigger: always_on
description: "Mandatory artagon-skills-eval security, subscription-only billing, holdout quarantine, O_NOFOLLOW confinement, and secret non-exposure invariants."
---

# Project Rule (`artagon-skills-eval`): Security, Confinement, and Subscription-Only Invariants

Apply to every edit, review, and command executed in `artagon-skills-eval`.

## Security and Subscription-Only Guarantees

- Never weaken metered-billing environment or config guards (`SubscriptionAuth` billing checks and `METERED_BILLING_ENV_VARS` scrubbing).
- Never weaken holdout split quarantine (`TrainEvalCase` / `ValEvalCase` / `TestEvalCase` separation and optimizer `test_executions == 0` enforcement).
- Never weaken `O_NOFOLLOW` filesystem confinement, `ConfinedScratchPath` / `RelativeRepoPath` traversal rejection, or ADR-0006 `lib.fileset` clean-source staging and eval-time forbidden-file guards in `flake.nix`.
- Never weaken read-only method-only keyring isolation or `SecretVault` / `RedactedStr` scrubbing on logs, errors, traces, or verdicts.

## Zero Secret Exposure and Forbidden Commits

- Never print, log, or commit secret values, tokens, private keys, or credential blobs; verify credentials strictly by key name or exit status.
- Never commit `.env`, credentials, tokens, scratch runs, evaluation-campaign holdout fixtures, machine-local home paths, or local `file://` URIs.
- Preserve read-only mirrored holdout projections under `.agents/skills/py-*/evals/{eval,trigger_tests}.holdout.yaml` as excluded from the ADR-0006 Nix public source allowlist; never add them to public source slices.
