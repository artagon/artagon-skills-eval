# Review

| Finding | Source | Disposition | Status |
| --- | --- | --- | --- |
| Local preflight can succeed without proving the CLI launches and uses the intended subscription. | [Preflight and campaign observations](evidence/README.md) | Add a positive route check in the production launcher. | Pending implementation |
| Host environment tokens may become visible to task descendants. | [Host credential transfer design](design.md#transfer-selected-host-inputs-through-an-explicit-boundary) | Require a fail-closed isolation qualification for tool-enabled runs. | Pending implementation |
| The Linux Antigravity proxy is unwired in the campaign and method filtering alone does not limit items. | [Proxy observations](evidence/README.md) | Gate a dedicated upstream store and qualify per platform. | Pending implementation |

## Review scope

Round 1 used Codex Sol and Claude Opus in NTM plan mode. Both returned `NEEDS_FIX`. The lead verified the source tree was unchanged before applying the dispositions below. These dispositions address the proposal. Implementation and live qualification remain pending.

## Round 1 dispositions

| Finding IDs | Severity | Disposition |
| --- | --- | --- |
| SOL-001 | High | Require the trusted interpreter, private descriptor, explicit native argv boundary, and installed-entry-point proof in task 1.1. |
| SOL-002, SOL-005, F10 | High and medium | Require a typed provider roster in the harness, skill-run and gate entry points. Check it before dispatch and holdout ledger mutation. |
| SOL-003, F9 | High and medium | Add a pin-specific route feasibility gate and label native versus construction evidence. An unqualified pair stays disabled. |
| SOL-004, F7 | High and medium | Finalize redacted evidence outside transient layout before default cleanup on success and failure. |
| SOL-006, F12 | High and low | Use a versioned validated companion binding and preserve legacy manifest digests. |
| SOL-007, F4 | High | Require a protected canonical store, exclusive native writer lease, refresh and reuse proof, and crash cleanup. |
| F1, F2, F3, F5 | High | Qualify process and IPC isolation, allowlist helper environments, admit only the selected source, and specify refresh/encoding redaction and channel withholding. |
| F6 | High | Abort and withhold comparisons on a recognized mid-run auth failure. Retain evidence. |
| SOL-008, F11 | Medium | Bind Linux to the dedicated bus, test descendant socket access, and require the common managed gate on both platforms. |
| SOL-009 | Medium | Modify the promoted macOS requirement to specify managed and legacy behavior while preserving fail-closed semantics. |
| SOL-010, F8 | Medium | Make a selected zero-extra-spend policy block before the first billable call if evidence is unavailable. Keep it distinct from the subscription-route guarantee. |
| SOL-011 | Low | Update the shipped operator documentation and auth skill as an implementation task. |

Round 1 report artifacts are retained in ignored `scratch/ntm-swarm/` directories. The original Claude mail prompt paused for approval. A terminal-only Claude lane returned the review without a permission change.

## Focused closure check

Claude Opus found zero remaining critical or high planning gaps after the Round 1 revisions. The lead added explicit usage-policy selection, clarified source conflicts, defined handling of unclassified provider failures, added descendant and helper isolation to the normative spec, and limited the home-isolation exception to the verified Codex profile lease. The focused closure check covered the revised plan. Runtime qualification remains pending.

## Antigravity and Copilot follow-up

Antigravity Gemini 4 Neon reviewed the handoff in NTM plan mode and returned `NEEDS_FIX`. The lead incorporated the five findings in the proposal artifacts. Linux now has an explicit `AGY_EVAL_DBUS_ADDRESS` input, a required typed lease, store checks based on nonsecret metadata, and mutually exclusive renewal and trial leases. macOS must qualify a worker in the enrolled eval user's native session before supporting unattended execution. Tool-enabled admission requires an actual descendant isolation test on both OSes.

The Copilot NTM review did not return a verdict. The initial model selector was rejected. The native model ID reached GitHub on retry and the CLI reported an exhausted monthly quota. The Copilot handoff remains covered by the documented host token inputs, precedence, and BYOK constraints in the design and scenarios. Both provider lanes were asked only to review the plan.

## Cross-platform acceptance

The requested support now requires every provider to qualify on both native Linux and native macOS. The host adapters and the eight-pair release gate are planning changes made after the swarm reviews. Platform qualification is pending.
