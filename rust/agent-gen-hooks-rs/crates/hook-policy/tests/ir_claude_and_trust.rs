#![forbid(unsafe_code)]

use std::collections::BTreeSet;

use hook_policy::{
    BundleName, ClaudeHookEvent, ClaudeNativeHookEvent, CopilotNativeHookEvent, CoreHookEvent,
    ExitCode, HookEventRef, HookTargetId, MAX_POLICY_IR_BYTES, MAX_POLICY_RULES, PolicyIr,
    ReasonCode, Sha256Digest, TRUST_STORE_SCHEMA_VERSION, TrustPinKind, TrustStore,
    encode_claude_ask, encode_claude_deny, is_fail_closed_supported, verify_event_matches,
};
use proptest::prelude::*;

fn full_policy_json(
    tools: serde_json::Value,
    command_regex: serde_json::Value,
    scan_secrets: bool,
) -> serde_json::Value {
    serde_json::json!({
        "action": "block",
        "reason": "Blocked test rule",
        "tools": tools,
        "command_regex": command_regex,
        "path_globs": [],
        "prompt_regex": [],
        "scan_secrets": scan_secrets,
        "scan_hidden_unicode": false,
        "hidden_unicode_severity": "critical"
    })
}

#[test]
fn all_thirty_claude_events_deny_ask_and_fail_closed_matrix() {
    assert_eq!(ClaudeHookEvent::ALL.len(), 30);
    let unique_wires: BTreeSet<&str> = ClaudeHookEvent::ALL.iter().map(|e| e.wire_name()).collect();
    assert_eq!(unique_wires.len(), 30);

    let mut fail_closed_count = 0usize;
    let hostile_reason = "Blocked\u{E0001}tag";

    for event in ClaudeHookEvent::ALL {
        assert_eq!(
            ClaudeHookEvent::from_wire_name(event.wire_name()).unwrap(),
            event
        );
        assert_eq!(event.to_event_ref().to_claude_event(), Some(event));
        assert_eq!(
            event.to_event_ref().project_wire_name(HookTargetId::Claude),
            Some(event.wire_name())
        );

        let deny_json = encode_claude_deny(event, hostile_reason).unwrap();
        let ask_json = encode_claude_ask(event, hostile_reason).unwrap();

        // Surrogate-safe encoding even in Claude HTTP responses!
        assert!(!deny_json.contains('\u{E0001}'));
        assert!(deny_json.contains("\\uDB40\\uDC01"));

        let deny_val: serde_json::Value = serde_json::from_str(&deny_json).unwrap();
        let ask_val: serde_json::Value = serde_json::from_str(&ask_json).unwrap();

        match event {
            ClaudeHookEvent::PreToolUse => {
                assert!(is_fail_closed_supported(event));
                fail_closed_count += 1;
                assert_eq!(
                    deny_val["hookSpecificOutput"]["hookEventName"],
                    "PreToolUse"
                );
                assert_eq!(deny_val["hookSpecificOutput"]["permissionDecision"], "deny");
                assert_eq!(
                    deny_val["hookSpecificOutput"]["permissionDecisionReason"],
                    hostile_reason
                );
                assert_eq!(ask_val["hookSpecificOutput"]["hookEventName"], "PreToolUse");
                assert_eq!(ask_val["hookSpecificOutput"]["permissionDecision"], "ask");
            }
            ClaudeHookEvent::PermissionRequest => {
                assert!(is_fail_closed_supported(event));
                fail_closed_count += 1;
                assert_eq!(
                    deny_val["hookSpecificOutput"]["hookEventName"],
                    "PermissionRequest"
                );
                assert_eq!(
                    deny_val["hookSpecificOutput"]["decision"]["behavior"],
                    "deny"
                );
                assert_eq!(
                    deny_val["hookSpecificOutput"]["decision"]["message"],
                    hostile_reason
                );
                assert_eq!(ask_val, serde_json::json!({}));
            }
            ClaudeHookEvent::UserPromptSubmit
            | ClaudeHookEvent::Stop
            | ClaudeHookEvent::SubagentStop => {
                assert!(is_fail_closed_supported(event));
                fail_closed_count += 1;
                assert_eq!(deny_val["decision"], "block");
                assert_eq!(deny_val["reason"], hostile_reason);
                assert_eq!(ask_val["decision"], "block");
                assert_eq!(ask_val["reason"], hostile_reason);
            }
            _ => {
                assert!(!is_fail_closed_supported(event));
                assert_eq!(deny_val["continue"], false);
                assert_eq!(deny_val["stopReason"], hostile_reason);
                assert_eq!(ask_val, serde_json::json!({}));
            }
        }
    }
    assert_eq!(fail_closed_count, 5);

    // Non-Claude events in the 34-event ADT (2 Antigravity-only core + 2 Copilot-native = 4).
    for non_claude in [
        HookEventRef::Canonical {
            event: CoreHookEvent::PreInvocation,
        },
        HookEventRef::Canonical {
            event: CoreHookEvent::PostInvocation,
        },
        HookEventRef::Copilot {
            event: CopilotNativeHookEvent::AgentStop,
        },
        HookEventRef::Copilot {
            event: CopilotNativeHookEvent::ErrorOccurred,
        },
    ] {
        assert!(non_claude.to_claude_event().is_none());
    }
    assert_eq!(
        HookEventRef::Claude {
            event: ClaudeNativeHookEvent::Elicitation
        }
        .project_wire_name(HookTargetId::Claude),
        Some("Elicitation")
    );

    // verify_event_matches contract
    assert!(verify_event_matches(ClaudeHookEvent::PreToolUse, None).is_ok());
    assert!(verify_event_matches(ClaudeHookEvent::PreToolUse, Some("PreToolUse")).is_ok());
    assert!(verify_event_matches(ClaudeHookEvent::PreToolUse, Some("Stop")).is_err());
    assert!(verify_event_matches(ClaudeHookEvent::PreToolUse, Some("InvalidEvent")).is_err());
}

#[test]
fn policy_ir_v1_validates_schema_bounds_pcre_unknown_fields_and_fail_closed_misuse() {
    // 0. Canonical §1.4 JSON IR fixture validates verbatim (incl. `matcher: null` & `matcher: "Bash"`).
    let canonical_sec1_4 = r#"{
      "schema_version": "hook-policy/v1",
      "bundle_name": "security-guards",
      "ir_generator_version": "2.2.0",
      "rules": [
        {
          "rule_id": "security-guards-r0",
          "event": { "kind": "canonical", "event": "pre_tool_use" },
          "wire_events": {
            "claude": "PreToolUse",
            "codex": "PreToolUse",
            "copilot": "preToolUse"
          },
          "fail_closed": true,
          "timeout_ms": 2000,
          "matcher": null,
          "policy": {
            "action": "block",
            "reason": "Blocked destructive shell command or leaked credential",
            "tools": ["Bash"],
            "command_regex": [
              "\\brm\\s+-[a-zA-Z]*r[a-zA-Z]*f\\b",
              "\\bgit\\s+push\\s+--force\\b"
            ],
            "path_globs": [],
            "prompt_regex": [],
            "scan_secrets": true,
            "scan_hidden_unicode": true,
            "hidden_unicode_severity": "critical"
          }
        }
      ]
    }"#;
    let parsed_canonical = PolicyIr::from_json_str(canonical_sec1_4).unwrap();
    assert!(parsed_canonical.rules[0].matcher.is_none());

    // 1. Valid 256-rule ceiling passes; 257 rules fails.
    let make_ir_with_count = |count: usize| -> String {
        let rules: Vec<serde_json::Value> = (0..count)
            .map(|i| {
                serde_json::json!({
                    "rule_id": format!("guard-r{i}"),
                    "event": { "kind": "canonical", "event": "pre_tool_use" },
                    "wire_events": { "claude": "PreToolUse" },
                    "fail_closed": true,
                    "timeout_ms": 50,
                    "matcher": "Bash",
                    "policy": full_policy_json(
                        serde_json::json!(["Bash"]),
                        serde_json::json!(["^echo\\s+forbidden$"]),
                        false
                    )
                })
            })
            .collect();
        serde_json::json!({
            "schema_version": "hook-policy/v1",
            "bundle_name": "bulk-guards",
            "ir_generator_version": "2.2.0",
            "rules": rules
        })
        .to_string()
    };

    let valid_256 = PolicyIr::from_json_str(&make_ir_with_count(MAX_POLICY_RULES)).unwrap();
    assert_eq!(valid_256.rules.len(), 256);
    let roundtrip = valid_256.to_deterministic_json().unwrap();
    assert_eq!(PolicyIr::from_json_str(&roundtrip).unwrap(), valid_256);

    let err_257 = PolicyIr::from_json_str(&make_ir_with_count(MAX_POLICY_RULES + 1)).unwrap_err();
    assert_eq!(err_257.exit_code(), ExitCode::Validation);
    assert_eq!(err_257.reason_code(), ReasonCode::ValidationFailed);

    // 2. Unsupported schema_version & invalid SemVer ir_generator_version rejected.
    let bad_ver = r#"{
        "schema_version": "hook-policy/v2",
        "bundle_name": "guards",
        "ir_generator_version": "2.2.0",
        "rules": []
    }"#;
    let err = PolicyIr::from_json_str(bad_ver).unwrap_err();
    assert_eq!(err.exit_code(), ExitCode::Validation);
    assert_eq!(err.reason_code(), ReasonCode::SchemaParseError);

    let bad_gen_ver = r#"{
        "schema_version": "hook-policy/v1",
        "bundle_name": "guards",
        "ir_generator_version": "not-a-semver",
        "rules": []
    }"#;
    assert_eq!(
        PolicyIr::from_json_str(bad_gen_ver)
            .unwrap_err()
            .reason_code(),
        ReasonCode::ValidationFailed
    );

    // 3. Self-attested trust / unknown fields AND missing required `matcher` or `policy` keys rejected!
    let base_policy = full_policy_json(serde_json::json!(["Bash"]), serde_json::json!([]), false);
    for invalid_schema_fixture in [
        // Unknown root field `trusted`
        serde_json::json!({
            "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
            "trusted": true, "rules": []
        })
        .to_string(),
        // Unknown rule field `approved`
        serde_json::json!({
            "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
            "rules": [{"rule_id": "g-r0", "approved": true, "event": {"kind": "canonical", "event": "pre_tool_use"}, "wire_events": {"claude": "PreToolUse"}, "fail_closed": false, "timeout_ms": 100, "matcher": null, "policy": base_policy}]
        })
        .to_string(),
        // Unknown event field `extra`
        serde_json::json!({
            "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
            "rules": [{"rule_id": "g-r0", "event": {"kind": "canonical", "event": "pre_tool_use", "extra": 1}, "wire_events": {"claude": "PreToolUse"}, "fail_closed": false, "timeout_ms": 100, "matcher": null, "policy": base_policy}]
        })
        .to_string(),
        // Missing required `matcher` key (must be present even when null!)
        serde_json::json!({
            "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
            "rules": [{"rule_id": "g-r0", "event": {"kind": "canonical", "event": "pre_tool_use"}, "wire_events": {"claude": "PreToolUse"}, "fail_closed": false, "timeout_ms": 100, "policy": base_policy}]
        })
        .to_string(),
        // Missing required `policy` subfield (`hidden_unicode_severity` omitted)
        serde_json::json!({
            "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
            "rules": [{"rule_id": "g-r0", "event": {"kind": "canonical", "event": "pre_tool_use"}, "wire_events": {"claude": "PreToolUse"}, "fail_closed": false, "timeout_ms": 100, "matcher": null, "policy": {"action": "block", "reason": "r", "tools": ["Bash"], "command_regex": [], "path_globs": [], "prompt_regex": [], "scan_secrets": false, "scan_hidden_unicode": false}}]
        })
        .to_string(),
    ] {
        let err = PolicyIr::from_json_str(&invalid_schema_fixture).unwrap_err();
        assert_eq!(err.exit_code(), ExitCode::Validation);
        assert_eq!(err.reason_code(), ReasonCode::SchemaParseError);
    }

    // 4. Duplicate rule_id, out-of-range timeout_ms (49 and 30_001), empty wire_events, >64 patternList, and empty predicates rejected.
    let dup_ids = serde_json::json!({
        "schema_version": "hook-policy/v1",
        "bundle_name": "g",
        "ir_generator_version": "2.2.0",
        "rules": [
            {"rule_id": "dup", "event": {"kind": "canonical", "event": "pre_tool_use"}, "wire_events": {"claude": "PreToolUse"}, "fail_closed": false, "timeout_ms": 50, "matcher": null, "policy": full_policy_json(serde_json::json!(["Bash"]), serde_json::json!([]), false)},
            {"rule_id": "dup", "event": {"kind": "canonical", "event": "stop"}, "wire_events": {"claude": "Stop"}, "fail_closed": false, "timeout_ms": 30000, "matcher": null, "policy": full_policy_json(serde_json::json!([]), serde_json::json!([]), true)}
        ]
    })
    .to_string();
    assert_eq!(
        PolicyIr::from_json_str(&dup_ids).unwrap_err().reason_code(),
        ReasonCode::ValidationFailed
    );

    for bad_timeout in [0u32, 49, 30_001, 100_000] {
        let doc = serde_json::json!({
            "schema_version": "hook-policy/v1",
            "bundle_name": "g",
            "ir_generator_version": "2.2.0",
            "rules": [{
                "rule_id": "g-r0",
                "event": {"kind": "canonical", "event": "pre_tool_use"},
                "wire_events": {"claude": "PreToolUse"},
                "fail_closed": false,
                "timeout_ms": bad_timeout,
                "matcher": null,
                "policy": full_policy_json(serde_json::json!(["Bash"]), serde_json::json!([]), false)
            }]
        })
        .to_string();
        assert!(PolicyIr::from_json_str(&doc).is_err());
    }

    let empty_pred = serde_json::json!({
        "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
        "rules": [{"rule_id": "g-r0", "event": {"kind": "canonical", "event": "pre_tool_use"}, "wire_events": {"claude": "PreToolUse"}, "fail_closed": false, "timeout_ms": 100, "matcher": null, "policy": full_policy_json(serde_json::json!([]), serde_json::json!([]), false)}]
    })
    .to_string();
    assert!(PolicyIr::from_json_str(&empty_pred).is_err());

    let over_64_tools: Vec<String> = (0..65).map(|i| format!("Tool{i}")).collect();
    let too_many_tools = serde_json::json!({
        "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
        "rules": [{"rule_id": "g-r0", "event": {"kind": "canonical", "event": "pre_tool_use"}, "wire_events": {"claude": "PreToolUse"}, "fail_closed": false, "timeout_ms": 100, "matcher": null, "policy": full_policy_json(serde_json::json!(over_64_tools), serde_json::json!([]), false)}]
    })
    .to_string();
    assert!(PolicyIr::from_json_str(&too_many_tools).is_err());

    // 5. PCRE lookaround & backreferences rejected, while RE2 named groups & escaped backslashes pass.
    for pcre in [
        r"sk-(?!ant-)[a-z]+",
        r"foo(?=bar)",
        r"(?<=foo)bar",
        r"(?<!foo)bar",
        r"([a-z]+)-\1",
        r"(?<word>[a-z]+)-\k<word>",
    ] {
        let doc = serde_json::json!({
            "schema_version": "hook-policy/v1",
            "bundle_name": "g",
            "ir_generator_version": "2.2.0",
            "rules": [{
                "rule_id": "g-r0",
                "event": {"kind": "canonical", "event": "pre_tool_use"},
                "wire_events": {"claude": "PreToolUse"},
                "fail_closed": false,
                "timeout_ms": 100,
                "matcher": null,
                "policy": full_policy_json(serde_json::json!([]), serde_json::json!([pcre]), false)
            }]
        })
        .to_string();
        let err = PolicyIr::from_json_str(&doc).unwrap_err();
        assert_eq!(
            err.exit_code(),
            ExitCode::Validation,
            "expected rejection for {pcre}"
        );
        assert_eq!(err.reason_code(), ReasonCode::ValidationFailed);
    }

    for valid_re2 in [r"(?<cmd>rm)\s+-rf", r"\\1", r"[(?=]"] {
        let doc = serde_json::json!({
            "schema_version": "hook-policy/v1",
            "bundle_name": "g",
            "ir_generator_version": "2.2.0",
            "rules": [{
                "rule_id": "g-r0",
                "event": {"kind": "canonical", "event": "pre_tool_use"},
                "wire_events": {"claude": "PreToolUse"},
                "fail_closed": false,
                "timeout_ms": 100,
                "matcher": null,
                "policy": full_policy_json(serde_json::json!([]), serde_json::json!([valid_re2]), false)
            }]
        })
        .to_string();
        assert!(
            PolicyIr::from_json_str(&doc).is_ok(),
            "expected RE2 valid for {valid_re2}"
        );
    }

    // 6. fail_closed=true rejected on non-Claude-blocking events with exit 3!
    let non_claude_event_fc = serde_json::json!({
        "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
        "rules": [{"rule_id": "g-r0", "event": {"kind": "canonical", "event": "pre_invocation"}, "wire_events": {"antigravity": "PreInvocation"}, "fail_closed": true, "timeout_ms": 100, "matcher": null, "policy": full_policy_json(serde_json::json!(["Bash"]), serde_json::json!([]), false)}]
    })
    .to_string();
    let err_fc1 = PolicyIr::from_json_str(&non_claude_event_fc).unwrap_err();
    assert_eq!(err_fc1.exit_code(), ExitCode::Policy);
    assert_eq!(err_fc1.reason_code(), ReasonCode::FailClosedUnsupported);

    let obs_claude_fc = serde_json::json!({
        "schema_version": "hook-policy/v1", "bundle_name": "g", "ir_generator_version": "2.2.0",
        "rules": [{"rule_id": "g-r0", "event": {"kind": "canonical", "event": "session_start"}, "wire_events": {"claude": "SessionStart"}, "fail_closed": true, "timeout_ms": 100, "matcher": null, "policy": full_policy_json(serde_json::json!([]), serde_json::json!([]), true)}]
    })
    .to_string();
    let err_fc2 = PolicyIr::from_json_str(&obs_claude_fc).unwrap_err();
    assert_eq!(err_fc2.exit_code(), ExitCode::Policy);
    assert_eq!(err_fc2.reason_code(), ReasonCode::FailClosedUnsupported);

    // 7. Malformed JSON carrying SENTINEL_9f3c never leaks SENTINEL_9f3c in DomainError.
    let malformed_secret = r#"{"schema_version": "SENTINEL_9f3c_secret", broken"#;
    let err_mal = PolicyIr::from_json_str(malformed_secret).unwrap_err();
    assert!(!err_mal.to_string().contains("SENTINEL_9f3c"));
    assert!(!format!("{err_mal:?}").contains("SENTINEL_9f3c"));
}

#[test]
fn trust_toml_comment_preserving_roundtrip_and_constant_time_verification() {
    let raw = r#"# Operator user-scope hook trust pins ($XDG_CONFIG_HOME/agent-gen/trust.toml)
schema_version = "hook-trust/v1"

# Raw HookBundle YAML/JSON SHA-256 pins
[bundle_pins]
security-guards = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef" # pinned v1

# Compiled hook-policy/v1 JSON IR SHA-256 pins
[policy_ir_pins]
security-guards = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210" # ir pin
"#;

    let mut store = TrustStore::parse(raw).unwrap();
    let sg = BundleName::new("security-guards").unwrap();
    let ir_bytes = b"{\"schema_version\":\"hook-policy/v1\"}";
    let ir_digest = Sha256Digest::compute(ir_bytes);

    // Mismatched pin -> ExitCode::TrustDenied (6) / ReasonCode::HookTrustRequired
    let mismatch_err = store.verify_policy_ir_bytes(&sg, ir_bytes).unwrap_err();
    assert_eq!(mismatch_err.exit_code(), ExitCode::TrustDenied);
    assert_eq!(mismatch_err.reason_code(), ReasonCode::HookTrustRequired);

    // Missing bundle -> ExitCode::TrustDenied (6)
    let other = BundleName::new("other-bundle").unwrap();
    assert_eq!(
        store
            .verify_policy_ir_digest(&other, &ir_digest)
            .unwrap_err()
            .exit_code(),
        ExitCode::TrustDenied
    );

    // Update existing pin + insert new pin, preserving all header & inline comments!
    store.set_policy_ir_pin(sg.clone(), ir_digest);
    let other_digest = Sha256Digest::compute(b"other-bundle-yaml");
    store.set_pin(TrustPinKind::Bundle, other.clone(), other_digest);

    assert_eq!(
        store.verify_policy_ir_bytes(&sg, ir_bytes).unwrap(),
        ir_digest
    );
    assert_eq!(
        store
            .verify_bundle_bytes(&other, b"other-bundle-yaml")
            .unwrap(),
        other_digest
    );

    let rendered = store.to_toml_string();
    assert!(rendered.contains("# Operator user-scope hook trust pins"));
    assert!(rendered.contains("# Raw HookBundle YAML/JSON SHA-256 pins"));
    assert!(rendered.contains("# pinned v1"));
    assert!(rendered.contains("# ir pin"));
    assert!(rendered.contains(TRUST_STORE_SCHEMA_VERSION));

    // Re-parse rendered TOML and verify removal roundtrip.
    let mut reparsed = TrustStore::parse(&rendered).unwrap();
    assert_eq!(
        reparsed.get_pin(TrustPinKind::PolicyIr, &sg),
        Some(&ir_digest)
    );
    assert!(reparsed.remove_bundle_pin(&other));
    assert!(reparsed.get_pin(TrustPinKind::Bundle, &other).is_none());

    // Reject CRLF, unknown top-level keys, and bad schema_version.
    assert!(TrustStore::parse("schema_version = \"hook-trust/v1\"\r\n").is_err());
    assert!(TrustStore::parse("unknown_table = true\n").is_err());
    assert!(TrustStore::parse("schema_version = \"hook-trust/v2\"\n").is_err());
}

proptest! {
    #[test]
    fn prop_trust_store_roundtrips_arbitrary_pins(
        entries in proptest::collection::btree_map(
            "[a-z][a-z0-9]{0,12}(-[a-z0-9]{1,8}){0,2}",
            any::<[u8; 32]>(),
            0..16
        )
    ) {
        let mut store = TrustStore::new();
        for (slug, raw_digest) in &entries {
            let bundle = BundleName::new(slug).unwrap();
            let digest = Sha256Digest::from_bytes(*raw_digest);
            store.set_policy_ir_pin(bundle.clone(), digest);
            store.set_bundle_pin(bundle, digest);
        }
        let serialized = store.to_toml_string();
        let reparsed = TrustStore::parse(&serialized).unwrap();
        prop_assert_eq!(reparsed.policy_ir_pins().len(), entries.len());
        prop_assert_eq!(reparsed.bundle_pins().len(), entries.len());
        for (slug, raw_digest) in &entries {
            let bundle = BundleName::new(slug).unwrap();
            let expected = Sha256Digest::from_bytes(*raw_digest);
            prop_assert!(reparsed.verify_policy_ir_digest(&bundle, &expected).is_ok());
            prop_assert!(reparsed.verify_bundle_digest(&bundle, &expected).is_ok());
        }
    }
}

#[test]
fn policy_ir_enforces_exact_max_bytes_limit_and_rejects_plus_one() {
    let base = serde_json::json!({
        "schema_version": "hook-policy/v1",
        "bundle_name": "limit-check",
        "ir_generator_version": "2.1.0",
        "rules": []
    })
    .to_string();
    assert!(base.len() < MAX_POLICY_IR_BYTES);
    let pad_len = MAX_POLICY_IR_BYTES - base.len();

    let mut exact = base.clone();
    exact.extend(std::iter::repeat_n(' ', pad_len));
    assert_eq!(exact.len(), MAX_POLICY_IR_BYTES);
    let parsed = PolicyIr::from_json_bytes(exact.as_bytes()).expect("exact 1 MiB must succeed");
    assert_eq!(parsed.bundle_name.as_str(), "limit-check");

    let mut over = exact;
    over.push(' ');
    assert_eq!(over.len(), MAX_POLICY_IR_BYTES + 1);
    let err = PolicyIr::from_json_bytes(over.as_bytes()).expect_err("1 MiB + 1 must fail closed");
    assert_eq!(err.exit_code(), ExitCode::Validation);
    assert_eq!(err.reason_code(), ReasonCode::ValidationFailed);
}
