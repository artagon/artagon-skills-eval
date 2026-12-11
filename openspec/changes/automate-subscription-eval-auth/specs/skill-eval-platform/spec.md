## ADDED Requirements

### Requirement: Subscription Profile Reuse in Managed Skill Runs

Managed subscription-only skill runs on Linux and macOS SHALL enumerate and qualify every subject and live judge before launching any scored work or mutating the holdout ledger. Each invocation SHALL use the shared harness auth, launcher and receipt contract and reject undeclared provider routes.

#### Scenario: One live judge cannot use its subscription
- GIVEN a ready subject profile and a live judge with a missing, expired, or unverified subscription
- WHEN a managed subscription-only skill campaign starts
- THEN the campaign reports the blocked judge, starts zero scored slots, and leaves the holdout ledger and gate receipt unchanged.
