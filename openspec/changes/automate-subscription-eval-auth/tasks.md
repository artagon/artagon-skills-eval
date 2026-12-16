## 1. Establish the installed launch and auth contract

- [ ] 1.1 Reproduce the v0.2.0 wheel launch on an inert executable. Stage the packaged trampoline wrapper and private ADR-0012 descriptor with a trusted interpreter and explicit native-argv delimiter. Reuse this builder for campaign and live auth paths.
  - Depends on: none. Unblocks: 2.3, 3.1.
  - Proof: Independently run inert launch fixtures from clean hash-locked wheel and Nix host installs on native Linux and macOS. Assert the exact forwarded argv, launcher receipt, binary pin, billing guard, and rejection of missing or tampered descriptor. Keep offline builds network-free.
  - Status: not run.
- [ ] 1.2 Implement the typed profile state and `auth prepare` / `auth check --live` entry points. Write the companion roster/profile binding at freeze time and enforce its expected digest at launch. Keep the v0.2.0 manifest and legacy behavior compatible.
  - Depends on: none. Unblocks: 2.1–2.3, 3.1.
  - Proof: CLI/property tests for idempotent prepare, expiry, denied or missing selected sources, binding tampering, account re-enrollment, and zero model calls during offline checks. Read, verify, inspect and analyze a saved v0.2.0 manifest with its original digest.
  - Status: not run.
- [ ] 1.3 Implement and test native Linux and macOS host adapters behind the shared launch contract. Establish the task, hook, and MCP isolation boundary on each. Qualify the exact route observable or documented route construction for each CLI pin. Gate unqualified pairs.
  - Depends on: 1.1 and 1.2. Unblocks: 2.3, 4.1, and Antigravity enablement.
  - Proof: Run inert marker tests on native Linux and macOS for process, filesystem, environment, and IPC exposure. Verify worker or session unavailability fails before task launch. Establish positive first-party route and failure classification for each pin with separately authorized checks.
  - Status: not run.

## 2. Transfer host credentials and qualify native subscription paths

- [ ] 2.1 Implement `materializer_auth.py` source selection for one-shot host environment input and explicit import to the eval-owned store. Add Claude and Copilot eval names and test explicit native aliases. Preserve existing API-key/BYOK policy and scope every transfer to its chosen provider and profile.
  - Depends on: 1.2. Unblocks: 2.3.
  - Proof: Synthetic selected credentials reach only the intended client. Exercise both Copilot aliases with competing `GH_TOKEN`, `GITHUB_TOKEN`, and GitHub CLI state, plus missing or conflicting selectors, wrong store ownership, metered overrides, cancellation, zero persistent writes on one-shot use, and isolated helper environments.
  - Status: not run.
- [ ] 2.2 Implement the dedicated Codex native ChatGPT profile lifecycle. Hold the exclusive lease from native writer startup until quiescent teardown. Keep temporary state unlinkable from retained workspaces and recover safely after interrupted native refresh. Reject API-key auth and unsafe profile targets.
  - Depends on: 1.2. Unblocks: 2.3.
  - Proof: Verify the home-isolation check admits only the exact protected lease root for the selected profile, with owner, containment and symlink guards. Reject other external roots. Prove refresh and reuse, concurrency, hard-kill recovery, and cleanup with workspace retention enabled.
  - Status: not run.
- [ ] 2.3 Wire Codex, Claude, and Copilot into the same isolated launch and live auth check path. Use a provider-specific first-party subscription predicate. Keep metered credentials and task-controlled processes outside the provider credential boundary.
  - Depends on: 1.1, 1.2, 1.3, 2.1, and 2.2. Unblocks: 3.1 and 4.1.
  - Proof: Pinned fixture CLIs cover known route, ambiguous route, revoked credentials, quota failure, and provider override. Run a benign process/environment/file canary from commands, hooks, MCP, and concurrent sibling trials for each proposed boundary. Require a blocked tool-enabled lane if the canary finds credential access.
  - Status: not run.

## 3. Connect campaign control and evidence

- [ ] 3.1 Add the typed managed execution roster and route every subject and judge through the shared launcher. Wire `LiveCampaignService.run`, `skill-eval lanes-run`, and `skill-eval gate` before scored dispatch or holdout ledger mutation. Keep legacy opaque runner use separate. Abort and withhold comparison on mid-run auth-route failure.
  - Depends on: 1.1, 1.2, and 2.3. Unblocks: 4.1.
  - Proof: Run the real entry points with inert subject/judge doubles. A blocked judge leaves the holdout ledger and gate receipt untouched. Reject undeclared judges. Missing authorization or usage policy and unknown overage under zero extra spend each make zero billable checks. A revoked credential or unclassified provider-process failure produces a receipt and no comparison. Verify legacy runner compatibility.
  - Status: not run.
- [ ] 3.2 Publish the redacted auth receipt and trace index to a confined durable attempt root before disposable workspace cleanup. Register input and refreshed credentials and supported encodings before capture publication. Update `README.md`, `ABOUT.md`, and the exported harness-eval skill and auth reference with the local/live check distinction, host injection, reauthorization, and trace inspection.
  - Depends on: 1.2 and 2.3. Unblocks: 4.1 and 5.1.
  - Proof: Golden traces for success, staging and keyring failures, spawn errors, billing rejection, timeout, refreshed and encoded token redaction, and withheld capture when unsafe. Verify surviving artifacts with default cleanup, owner-only access, and correct relative links. Verify operator docs against both packaged CLIs.
  - Status: not run.

## 4. Qualify Codex, Claude, and Copilot on both hosts

- [ ] 4.1 Run the documented offline gates and qualify the six Codex, Claude, and Copilot pairs across native Linux and macOS. Use one bounded explicit auth smoke per approved provider/profile, then a controlled canary trial for the tool-enabled path. Record results for each native host.
  - Depends on: 2.3, 3.1, and 3.2. Unblocks: the six corresponding matrix entries in 6.1.
  - Proof: Redacted evidence ties the CLI pin, launcher, subscription check, isolation canary, refresh followed by reuse, and trace index to each actual pair. Unknown account policy or route remains visible, and only qualified pairs are enabled.
  - Status: not run.

## 5. Qualify Antigravity on both hosts

- [ ] 5.1 Wire Linux subscription `TrialSpec` to a mandatory typed lease for the selected `AGY_EVAL_DBUS_ADDRESS` via `keyring_dbus.py`. Verify the dedicated store scope from nonsecret metadata, use an allowlisted helper environment, and serialize native renewal outside read-only trial leases.
  - Depends on: 1.1, 1.2, 1.3, 3.1, and 3.2. Unblocks: the Linux Antigravity matrix entry in 6.1 after separately authorized smoke evidence.
  - Proof: The selected host reference resolves only to the approved local bus. Reject wrong owner, nonlocal endpoint, unqualified store, and missing lease even when an ambient bus exists. Verify clean helper env, proxy cleanup, renewal/trial exclusion, and inaccessible descendant IPC. Prove native route and renewal in a separately authorized managed run.
  - Status: not run.
- [ ] 5.2 Implement and qualify a macOS worker in the dedicated eval user's enrolled native login session. Bind the scheduler to that worker/profile reference. Qualify session lifecycle, sandboxed launch, renewal, and isolation from other Keychains and trial descendants before enabling unattended operation.
  - Depends on: 1.1, 1.2, 1.3, 3.1, and 3.2. Unblocks: the macOS Antigravity matrix entry in 6.1 after separately authorized smoke evidence.
  - Proof: A native macOS run passes the task 1.3 canary and proves subscription route and renewal. Validate worker restart, lock and unlock, unavailable session, and unattended execution after enrollment. Qualification remains blocked while the native boundary is unproven.
  - Status: not run.

## 6. Verify Linux and macOS release acceptance

- [ ] 6.1 Verify all eight provider and OS pairs through the normal managed `harness-eval` and `skill-eval` entry points. Publish the matrix with host OS version, architecture, CLI pin, package integrity, readiness, renewal, isolation, and redacted trace evidence.
  - Depends on: 4.1, 5.1, and 5.2. Unblocks: closing this change and updating the consumer pin through the normal release flow.
  - Proof: Linux and macOS evidence includes a repeat run with an enrolled profile, tool isolation, a successful native route, a simulated loss of credential access with zero scored slots, and inspectable traces after cleanup. Every matrix row links its observed results. A missing row blocks completion.
  - Status: not run.
