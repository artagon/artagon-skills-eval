## Why

`artagon-skills-eval` v0.2.0 can find subscription credentials, but operators still have to discover, provision, and verify them manually. A successful preflight only establishes that the harness sees a candidate credential and, with `--run-canaries`, that the environment passes the billing guard. It cannot establish that the isolated CLI launched or used the intended subscription. The macOS Antigravity path fails closed, and the Linux campaign path leaves the Secret Service proxy disabled.

## What Changes

- Add a managed eval profile workflow that automates setup, renewal checks, and launch. Keep provider consent, MFA, and account or spending decisions with the operator.
- Allow explicitly selected subscription credentials from the host environment to cross into the isolated runner. Limit the transfer to the provider's allowlisted credential input and keep its value out of manifests, traces, and evaluation tools.
- Require managed subscription runs for Codex, Claude, Copilot, and Antigravity on both native Linux and native macOS. Keep provider selection explicit. Qualify the Linux and macOS Antigravity credential paths separately.
- Use the packaged trial launcher for both the live auth check and the scored run. Share auth and billing checks across subjects and live judges, including `skill-eval`.
- Produce inspectable, redacted auth receipts and trial traces, including explicit reasons for missing telemetry. Keep live checks separate from offline CI and from scores.
- Modify `harness-eval-runtime` and `skill-eval-platform`. Retain the v0.2.0 baseline and hash-locked packaging. General harness API-key benchmarking remains governed by the existing ADR-0009 opt-in.

## Success criteria

- Following supported operator sign-in or credential import, the same managed commands run unattended on Linux and macOS while the enrolled host session and credentials remain usable. When operator action is needed, the command reports the reason before scored work starts.
- A host can inject a named Claude or Copilot subscription credential into a one-shot run or explicitly import it into an eval-owned credential store. A qualified Antigravity host can hand off access to an enrolled OAuth profile through a dedicated Linux Secret Service lease or an isolated macOS Keychain session. Codex uses a qualified native profile path.
- Absent or mismatched credentials, metered overrides, and unavailable isolation fail in the normal entry point without metered fallback. A live check proves the provider route inside the trial boundary and publishes a redacted receipt.
- Completion requires live evidence for eight provider and OS pairs. Each pair must exercise the normal `harness-eval` and `skill-eval` paths from a clean hash-locked install, retain redacted traces, and pass a credential isolation check. Offline packaging results establish only offline behavior.
