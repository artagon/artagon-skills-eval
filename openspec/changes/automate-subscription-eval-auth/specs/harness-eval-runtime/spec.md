## ADDED Requirements

### Requirement: Managed Subscription Runs on Linux and macOS

Managed subscription execution SHALL support Claude, Codex, Copilot, and Antigravity on both native Linux and native macOS. Profile preparation, live auth checks, unattended trial launch, and trace retrieval SHALL expose the same CLI contract on both systems. Each provider and OS pair SHALL satisfy its native credential isolation and renewal checks.

#### Scenario: Reuse a provider profile on either host platform
- GIVEN a prepared profile for a supported provider and a usable native credential session on Linux or macOS
- WHEN the operator starts a managed subscription run from a locked install using the same command contract
- THEN the harness runs the selected provider without interactive login, verifies its subscription route, and writes the redacted trace index.

#### Scenario: One host is ready and the other is still unqualified
- GIVEN a provider has qualifying evidence on Linux and lacks qualifying evidence on macOS, or the other way around
- WHEN qualification results are reported for the release
- THEN the unqualified host remains blocked and the provider is not reported as supporting both platforms.

### Requirement: Managed Subscription Profile Lifecycle

The harness SHALL prepare named eval profiles for explicitly selected native providers, report readiness without account changes, and resume after supported provider sign-in or credential import. Authentication, renewal, and cleanup SHALL affect only the selected eval profile. Interactive consent SHALL require operator action.

#### Scenario: Reuse a prepared profile
- GIVEN a prepared profile, a supported pinned CLI, and a usable subscription credential
- WHEN an unattended subscription run selects the profile
- THEN the harness starts the isolated run without interactive login and reports the provider and credential source type.

#### Scenario: Stop for reauthorization
- GIVEN a selected profile whose subscription credential expired or was revoked
- WHEN the harness checks or attempts to use the profile
- THEN it reports a safe reauthorization reason and starts no scored trial until the profile is usable.

#### Scenario: Reject a changed profile binding
- GIVEN a managed run and its frozen manifest and expected profile binding digests
- WHEN the binding changes or a runtime flag attempts to substitute a profile
- THEN the harness blocks before any model request and preserves the original manifest digest.

### Requirement: Allowlisted Host Subscription Credential Transfer

The harness SHALL accept explicitly selected host subscription inputs by provider and source name. It SHALL pass only the selected credential to the intended isolated CLI or its eval-owned store. One-shot use SHALL avoid persistent credential writes. Missing, conflicting, or disallowed inputs SHALL fail before provider launch.

#### Scenario: Transfer a selected host token
- GIVEN `CLAUDE_EVAL_OAUTH_TOKEN` or `COPILOT_EVAL_GITHUB_TOKEN` is present in the host process environment and the matching source is selected
- WHEN the subscription launcher creates the isolated provider process
- THEN the credential reaches only the provider through its supported input, unrelated host variables are excluded, and neither the credential nor its encoded forms reach trace or receipt outputs.

#### Scenario: Reject ambiguous or metered inputs
- GIVEN multiple source selectors are supplied for one role or a metered override is present
- WHEN subscription preflight checks the request
- THEN it reports the existing billing or credential error category and makes zero provider calls.

#### Scenario: Ignore ambient login when the selected source is absent
- GIVEN a selected host token is missing and the native CLI has a separate operator-home login
- WHEN the managed launcher resolves the selected account
- THEN it exits `3` with a safe credential error and makes zero provider calls.

#### Scenario: Inject the selected Copilot subscription token
- GIVEN the host selects `COPILOT_EVAL_GITHUB_TOKEN` and also has unrelated `GH_TOKEN` or GitHub CLI credentials
- WHEN the qualified Copilot launch is prepared for one-shot execution
- THEN the isolated Copilot client receives only the selected subscription value as `COPILOT_GITHUB_TOKEN` and the harness makes no persistent credential write.

### Requirement: Packaged Isolated Subscription Launch

The harness SHALL start the pinned CLI through its packaged trampoline. Before enabling tool use, it SHALL verify that task commands, hooks, MCP processes, other trials, and helpers cannot access unintended credentials through the environment, files, or IPC. Managed launches SHALL exclude ambient account fallback.

#### Scenario: Detect unavailable or porous isolation
- GIVEN a missing launcher, an unqualified platform, or a credential exposure detected by the launch policy
- WHEN the operator requests a live check or scored subscription trial
- THEN the harness fails closed before scored work and reports which boundary requirement failed.

#### Scenario: A task descendant can reach a credential channel
- GIVEN a synthetic credential marker is limited to the provider boundary
- WHEN a descendant canary reads the marker through inherited environment, a file, or a socket
- THEN the harness blocks tool-enabled runs for that provider and host.

### Requirement: Subscription Route Verification

The harness SHALL require positive provider-specific route evidence and block managed runs when the route is unknown. It SHALL require explicit live authorization and a declared subscription usage policy before billable checks. A zero-extra-spend policy SHALL additionally require verified account-policy evidence.

#### Scenario: A provider authenticates but the route is unknown
- GIVEN a staged profile and a CLI response that does not establish the intended route
- WHEN the harness evaluates the live result
- THEN it reports route unknown, records the attempted check, and starts no scored trial.

#### Scenario: Zero-extra-spend policy cannot be verified
- GIVEN a managed run requests zero extra spend and the account overage policy is unknown
- WHEN the harness considers a live check or scored trial
- THEN it makes zero model requests and reports the unverified account policy.

#### Scenario: A managed run has no declared subscription usage policy
- GIVEN a prepared profile and a managed run without a declared usage policy
- WHEN the harness attempts to authorize a billable check or trial
- THEN it makes zero model requests and reports the missing policy.

### Requirement: Mid-Run Subscription Failure Stops Comparison

The harness SHALL record a recognized subscription failure or unclassified provider-process failure during scoring as an infrastructure failure. It SHALL abort remaining scored work and withhold the comparison. The failing attempt and evidence from completed attempts SHALL remain inspectable.

#### Scenario: Credential is revoked after preflight
- GIVEN a managed campaign with a verified route and some completed trials
- WHEN a later provider invocation reports a qualified auth failure signature
- THEN the harness retains the failure receipt, stops subsequent slots, and emits no comparison result.

### Requirement: Scoped Antigravity Subscription Access

The harness SHALL leave Antigravity disabled unless selected on a qualified host. Linux SHALL require a filtered lease to the selected eval-only Secret Service. macOS SHALL use an isolated, enrolled eval-user session. Missing leases, unsupported OS and mode combinations, unqualified isolation, or unavailable renewal SHALL block readiness.

#### Scenario: Linux preflight sees an ambient D-Bus address
- GIVEN the ambient bus is available but the selected `AGY_EVAL_DBUS_ADDRESS` or required filtered lease is unavailable
- WHEN Antigravity is explicitly selected for subscription verification
- THEN the harness reports credential or isolation failure and does not launch the native client.

#### Scenario: Hand off an enrolled Antigravity profile from the host
- GIVEN the trusted host selects a qualified profile with a dedicated Linux Secret Service or macOS Keychain session
- WHEN the supervisor launches the Antigravity client
- THEN the client uses only the selected native session through the qualified lease and the harness exports no raw OAuth token.

### Requirement: Inspectable Subscription Receipts and Traces

The harness SHALL publish redacted launch, auth, terminal, and trace receipts outside the disposable trial layout. Receipts SHALL identify the CLI pin and route verification level. The index SHALL report each channel as present, unavailable, or failed, with retained paths relative to the run root.

#### Scenario: An auth attempt fails before the model responds
- GIVEN a live check that fails after the isolated launcher starts
- WHEN the harness closes the attempt
- THEN the redacted local trace index records the failure, available process output, and the absence of model events, and remains accessible after default workspace cleanup.

## MODIFIED Requirements

### Requirement: macOS Fail-Closed Subscription Auth and PII Redaction

The macOS runtime SHALL refuse missing or unqualified isolated credentials. Legacy preflight SHALL retain its existing credential source policy. Managed runs SHALL use only the selected qualified source and explicitly enabled providers. The runtime SHALL scrub secrets and PII before persisting traces, `hook_events`, or holdout-hashed exports.

#### Scenario: Failing closed on macOS subscription auth gaps and scrubbing hook PII
- GIVEN a macOS host lacking an eligible isolated subscription credential for `claude`, `copilot`, or `agy`, or a hook payload containing PII email/account fields
- WHEN preflight checks run or `SecretVault` scrubs hook payloads prior to JSON serialization
- THEN preflight SHALL return `Error(CredentialUnavailableError)` (`exit 3`) and `SecretVault` SHALL redact PII and secrets idempotently while preserving safe git SSH remotes.

#### Scenario: Select an explicitly qualified macOS Copilot source
- GIVEN a managed macOS profile selects a qualified native Copilot token alias and has no legacy token file
- WHEN the harness resolves its credential source
- THEN it uses the selected alias and does not look up the legacy store.
