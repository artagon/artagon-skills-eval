#![forbid(unsafe_code)]

use std::collections::BTreeSet;

use hook_policy::{
    ClaudeHookEvent, CompiledMatcher, CredentialKind, HiddenUnicodeSeverity, HookEvalInput,
    HookEventRef, HookPolicyEvaluator, HookTargetId, HookVerdict, MAX_PAYLOAD_BYTES,
    ParsedHookPayload, PathGlob, PolicyIr, RuleId, classify_hidden_codepoint, fnmatchcase_segment,
    is_critical_hidden_codepoint, is_warning_hidden_codepoint, match_glob, scan_credentials,
    scan_hidden_unicode,
};
use proptest::prelude::*;

/// Direct line-by-line reference port of Python `shims/glob.py` (`set`-stepping algorithm)
/// used as a `proptest` differential oracle against our zero-allocation two-pointer `PathGlob`.
fn python_reference_match_glob(path: &str, pattern: &str) -> bool {
    if path.is_empty() || pattern.is_empty() {
        return false;
    }
    if path.starts_with('/') != pattern.starts_with('/') {
        return false;
    }
    let path_segs: Vec<&str> = path.split('/').collect();
    let mut pat_segs: Vec<&str> = Vec::new();
    for seg in pattern.split('/') {
        if seg == "**" && pat_segs.last() == Some(&"**") {
            continue;
        }
        pat_segs.push(seg);
    }
    let mut active: BTreeSet<usize> = BTreeSet::from([0]);
    for pat in pat_segs {
        let mut next_active = BTreeSet::new();
        if pat == "**" {
            for &idx in &active {
                for pos in idx..=path_segs.len() {
                    next_active.insert(pos);
                }
            }
        } else {
            for &idx in &active {
                if idx < path_segs.len() && fnmatchcase_segment(path_segs[idx], pat) {
                    next_active.insert(idx + 1);
                }
            }
        }
        if next_active.is_empty() {
            return false;
        }
        active = next_active;
    }
    active.contains(&path_segs.len())
}

#[test]
fn path_glob_exact_shims_glob_py_parity() {
    // Contract 1: `a/**` matches "a" and "a/b", NEVER "ab".
    let g = PathGlob::new("a/**").unwrap();
    assert!(g.is_match("a"));
    assert!(g.is_match("a/b"));
    assert!(g.is_match("a/b/c/d.txt"));
    assert!(!g.is_match("ab"));
    assert!(!g.is_match("b/a"));

    // Contract 2: `**/*.pem` matches root "secret.pem" and nested "a/b/key.pem".
    let pem = PathGlob::new("**/*.pem").unwrap();
    assert!(pem.is_match("secret.pem"));
    assert!(pem.is_match("a/b/key.pem"));
    assert!(!pem.is_match("/secret.pem"));

    // Contract 3: literal `{a,b}` preserved (zero brace expansion).
    let braces = PathGlob::new("configs/{a,b}.json").unwrap();
    assert!(braces.is_match("configs/{a,b}.json"));
    assert!(!braces.is_match("configs/a.json"));
    assert!(!braces.is_match("configs/b.json"));

    // Contract 4: `*` and `?` never cross `/` boundaries, Python `[!...]` vs `[^...]` parity.
    assert!(!match_glob("a/b.txt", "*.txt"));
    assert!(!match_glob("a/b", "a?b"));
    assert!(fnmatchcase_segment("^", "[^a]"));
    assert!(!fnmatchcase_segment("b", "[^a]"));
    assert!(fnmatchcase_segment("b", "[!a]"));
    assert!(!fnmatchcase_segment("a", "[!a]"));
    assert!(fnmatchcase_segment("]", "[]a]"));
    assert!(fnmatchcase_segment("\\", "[\\]"));
    assert!(!fnmatchcase_segment("[", "[abc"));
    assert!(fnmatchcase_segment("[abc", "[abc"));
}

#[test]
fn all_eight_credential_patterns_exemptions_and_zero_sentinel_leak() {
    // 1. Anthropic API key
    let ant = "token=sk-ant-api03-SENTINEL_9f3c_1234567890abcdef";
    let f_ant = scan_credentials(ant).unwrap();
    assert_eq!(f_ant.kind, CredentialKind::AnthropicApiKey);
    assert!(!format!("{f_ant:?}").contains("SENTINEL_9f3c"));

    // Short `sk-ant-...` (< 20 chars after `sk-ant-`, >= 20 chars after `sk-`) MUST be exempted
    // from OpenAI `sk-(?!ant-)...` pattern!
    assert!(scan_credentials("sk-ant-short123456789012").is_none());

    // 2. OpenAI-style API key
    let oai = "OPENAI_KEY=sk-proj-SENTINEL_9f3c_1234567890abcdef";
    assert_eq!(
        scan_credentials(oai).unwrap().kind,
        CredentialKind::OpenAiStyleApiKey
    );

    // 3. GitHub classic credential (`ghp_`, `gho_`, `ghs_`, `ghu_`, `ghr_`)
    let ghp = "ghp_SENTINEL9f3c12345678901234567890ab";
    assert_eq!(
        scan_credentials(ghp).unwrap().kind,
        CredentialKind::GitHubClassicCredential
    );

    // 4. GitHub fine-grained credential (`github_pat_`)
    let fg = "github_pat_SENTINEL_9f3c_123456789012345678901234567890";
    assert_eq!(
        scan_credentials(fg).unwrap().kind,
        CredentialKind::GitHubFineGrainedCredential
    );

    // 5. AWS access key (`AKIA[0-9A-Z]{16}`)
    let aws = "aws_access_key_id = AKIAIOSFODNN79F3CKEY";
    assert_eq!(
        scan_credentials(aws).unwrap().kind,
        CredentialKind::AwsAccessKey
    );

    // 6. Slack credential (`xox[abposr]-...`)
    let slack = "xoxb-123456789012-SENTINEL9f3c";
    assert_eq!(
        scan_credentials(slack).unwrap().kind,
        CredentialKind::SlackCredential
    );

    // 7. Google API key (`AIza[0-9A-Za-z_-]{35}`)
    let gcp = "AIzaSySENTINEL_9f3c_1234567890123456789";
    assert_eq!(
        scan_credentials(gcp).unwrap().kind,
        CredentialKind::GoogleApiKey
    );

    // 8. PEM private key
    for header in [
        "-----BEGIN PRIVATE KEY-----",
        "-----BEGIN RSA PRIVATE KEY-----",
        "-----BEGIN EC PRIVATE KEY-----",
        "-----BEGIN DSA PRIVATE KEY-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "-----BEGIN PGP PRIVATE KEY-----",
        "-----BEGIN ENCRYPTED PRIVATE KEY-----",
    ] {
        assert_eq!(
            scan_credentials(header).unwrap().kind,
            CredentialKind::PemPrivateKey
        );
    }

    // Placeholder exemptions (`PLACEHOLDER_EXEMPT_RE`)
    for placeholder in [
        "sk-ant-YOUR_ANTHROPIC_API_KEY_1234567890",
        "sk-proj-EXAMPLE_OPENAI_KEY_123456789012",
        "sk-live-xxxxxxxxxxxxxxxxxxxxxxxx",
        "AKIAEXAMPLESEED12345",
        "xoxb-your-slack-token-12345",
    ] {
        assert!(
            scan_credentials(placeholder).is_none(),
            "expected placeholder exemption for {placeholder}"
        );
    }
}

#[test]
fn glassworm_hidden_unicode_critical_and_warning_ranges() {
    // Critical ranges
    for cp in [
        0xD800, 0xDBFF, 0xDC00, 0xDFFF, // UTF-16 surrogates
        0xE0000, 0xE0001, 0xE007F, // Unicode Tags (Glassworm)
        0x202A, 0x202E, // Bidi embeddings/overrides
        0x2066, 0x2069, // Bidi isolates
        0xE0100, 0xE01EF, // SMP Variation Selectors Supplement
    ] {
        assert!(
            is_critical_hidden_codepoint(cp),
            "expected critical for U+{cp:04X}"
        );
        assert!(!is_warning_hidden_codepoint(cp));
        assert_eq!(
            classify_hidden_codepoint(cp),
            Some(HiddenUnicodeSeverity::Critical)
        );
    }

    // Warning codepoints
    for cp in [
        0x00AD, 0x061C, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0x2061, 0x2062, 0x2063,
        0x2064, 0xFE00, 0xFE0F, 0xFEFF,
    ] {
        assert!(!is_critical_hidden_codepoint(cp));
        assert!(
            is_warning_hidden_codepoint(cp),
            "expected warning for U+{cp:04X}"
        );
        assert_eq!(
            classify_hidden_codepoint(cp),
            Some(HiddenUnicodeSeverity::Warning)
        );
    }

    // Clean text + normal non-ASCII Unicode (emoji/CJK/accents) pass cleanly.
    assert!(scan_hidden_unicode("echo hello world", HiddenUnicodeSeverity::Warning).is_none());
    assert!(scan_hidden_unicode("café 🦀 日本語", HiddenUnicodeSeverity::Warning).is_none());

    // Warning scalar ignored under Critical threshold, detected under Warning threshold.
    let zwsp = "clean\u{200B}text";
    assert!(scan_hidden_unicode(zwsp, HiddenUnicodeSeverity::Critical).is_none());
    let warn_hit = scan_hidden_unicode(zwsp, HiddenUnicodeSeverity::Warning).unwrap();
    assert_eq!(warn_hit.severity, HiddenUnicodeSeverity::Warning);
    assert_eq!(warn_hit.first_codepoint, 0x200B);

    // Critical Glassworm tag detected under both thresholds.
    let tag = "clean\u{E0041}tag";
    let crit_hit = scan_hidden_unicode(tag, HiddenUnicodeSeverity::Critical).unwrap();
    assert_eq!(crit_hit.severity, HiddenUnicodeSeverity::Critical);
    assert_eq!(crit_hit.first_codepoint, 0xE0041);
}

#[test]
fn evaluator_verdicts_precedence_and_zero_sentinel_leak() {
    let ir_json = r#"{
      "schema_version": "hook-policy/v1",
      "bundle_name": "security-guards",
      "ir_generator_version": "2.2.0",
      "rules": [
        {
          "rule_id": "ask-git-push",
          "event": { "kind": "canonical", "event": "pre_tool_use" },
          "wire_events": { "claude": "PreToolUse" },
          "fail_closed": false,
          "timeout_ms": 1500,
          "matcher": "Bash|mcp__git__*",
          "policy": {
            "action": "ask",
            "reason": "Confirm git push before proceeding",
            "tools": ["Bash", "mcp__git__*"],
            "command_regex": ["\\bgit\\s+push\\b"],
            "path_globs": [],
            "prompt_regex": [],
            "scan_secrets": false,
            "scan_hidden_unicode": false,
            "hidden_unicode_severity": "critical"
          }
        },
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
          "matcher": "Bash|Write|Edit",
          "policy": {
            "action": "block",
            "reason": "Blocked destructive command, sensitive path, or leaked credential",
            "tools": ["Bash", "Write", "Edit"],
            "command_regex": [
              "\\brm\\s+-[a-zA-Z]*r[a-zA-Z]*f\\b",
              "\\bgit\\s+push\\s+--force\\b"
            ],
            "path_globs": ["**/.env*", "secrets/**"],
            "prompt_regex": [],
            "scan_secrets": true,
            "scan_hidden_unicode": true,
            "hidden_unicode_severity": "critical"
          }
        }
      ]
    }"#;

    let ir = PolicyIr::from_json_str(ir_json).unwrap();
    let evaluator = HookPolicyEvaluator::compile(&ir).unwrap();
    assert_eq!(evaluator.bundle_name().as_str(), "security-guards");
    assert_eq!(evaluator.rules().len(), 2);

    let r0 = RuleId::new("security-guards-r0").unwrap();
    assert_eq!(evaluator.is_rule_fail_closed(&r0), Some(true));
    assert!(
        evaluator
            .resolve_claude_route(ClaudeHookEvent::PreToolUse, &r0)
            .is_some()
    );
    assert!(
        evaluator
            .resolve_claude_route(ClaudeHookEvent::Stop, &r0)
            .is_none()
    );

    // Clean command -> Allow
    let clean = HookEvalInput::new()
        .with_tool_name("Bash")
        .with_command("cargo test --workspace --locked");
    assert_eq!(
        evaluator.evaluate_for_wire_event(HookTargetId::Claude, "PreToolUse", &clean),
        HookVerdict::Allow
    );

    // Non-force `git push` -> Ask (Rule 0 matches Ask, Rule 1 does not match Block)
    let normal_push = HookEvalInput::new()
        .with_tool_name("Bash")
        .with_command("git push origin feat/branch");
    assert_eq!(
        evaluator.evaluate_for_wire_event(HookTargetId::Claude, "PreToolUse", &normal_push),
        HookVerdict::Ask {
            reason: "Confirm git push before proceeding".into(),
        }
    );

    // `git push --force` -> Block dominates earlier Ask!
    let force_push = HookEvalInput::new()
        .with_tool_name("Bash")
        .with_command("git push --force origin main");
    assert!(
        evaluator
            .evaluate_for_wire_event(HookTargetId::Claude, "PreToolUse", &force_push)
            .is_block()
    );

    // PathGlob match on `secrets/**` (`"secrets"` itself and `"secrets/prod.key"`)
    let secret_dir = ["secrets"];
    let write_input = HookEvalInput::new()
        .with_tool_name("Write")
        .with_paths(&secret_dir);
    assert!(
        evaluator
            .evaluate_rule(&r0, &write_input)
            .unwrap()
            .is_block()
    );

    // Embedded secret with `SENTINEL_9f3c` -> Block with ZERO echo of `SENTINEL_9f3c`!
    let body = br#"{
      "hook_event_name": "PreToolUse",
      "tool_name": "Write",
      "tool_input": {
        "file_path": "docs/notes.md",
        "content": "token: sk-ant-api03-SENTINEL_9f3c_abcdefghijklmnopqrstuv"
      }
    }"#;
    let verdict = evaluator
        .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, body)
        .unwrap();
    assert!(verdict.is_block());
    assert!(!verdict.reason().unwrap().contains("SENTINEL_9f3c"));
    assert!(!format!("{verdict:?}").contains("SENTINEL_9f3c"));

    // Oversize payload (> 262,144 bytes) rejected cleanly.
    let huge = vec![b' '; MAX_PAYLOAD_BYTES + 1];
    assert!(ParsedHookPayload::from_json_bytes(&huge).is_err());

    // CompiledMatcher glob + pipe check
    let matcher = CompiledMatcher::from_expression("Bash|mcp__github__*").unwrap();
    assert!(matcher.is_match("Bash"));
    assert!(matcher.is_match("mcp__github__get_issue"));
    assert!(!matcher.is_match("Edit"));

    let pre_tool_ref = ClaudeHookEvent::PreToolUse.to_event_ref();
    assert_eq!(
        evaluator.evaluate_for_event(pre_tool_ref, &clean),
        HookVerdict::Allow
    );
    assert_eq!(
        pre_tool_ref,
        HookEventRef::Canonical {
            event: hook_policy::CoreHookEvent::PreToolUse
        }
    );
}

#[test]
fn parsed_hook_payload_extracts_all_six_harnesses_and_never_fails_open() {
    let ir_json = r#"{
      "schema_version": "hook-policy/v1",
      "bundle_name": "six-harness-guards",
      "ir_generator_version": "2.2.0",
      "rules": [
        {
          "rule_id": "six-harness-guards-r0",
          "event": { "kind": "canonical", "event": "pre_tool_use" },
          "wire_events": {
            "claude": "PreToolUse",
            "codex": "PreToolUse",
            "copilot": "preToolUse",
            "antigravity": "PreToolUse",
            "kimi": "PreToolUse",
            "grok": "PreToolUse"
          },
          "fail_closed": false,
          "timeout_ms": 2000,
          "matcher": "Bash|bash|run_command|Write|write_to_file|edit",
          "policy": {
            "action": "block",
            "reason": "Blocked cross-harness policy violation",
            "tools": ["Bash", "bash", "run_command", "Write", "write_to_file", "edit"],
            "command_regex": ["\\brm\\s+-[a-zA-Z]*r[a-zA-Z]*f\\b"],
            "path_globs": ["**/.env*", "secrets/**"],
            "prompt_regex": [],
            "scan_secrets": true,
            "scan_hidden_unicode": true,
            "hidden_unicode_severity": "critical"
          }
        }
      ]
    }"#;

    let ir = PolicyIr::from_json_str(ir_json).unwrap();
    let evaluator = HookPolicyEvaluator::compile(&ir).unwrap();
    let rule_id = RuleId::new("six-harness-guards-r0").unwrap();

    // 1. Snake-case harnesses (Claude, Codex, Kimi, Grok)
    for harness in [
        HookTargetId::Claude,
        HookTargetId::Codex,
        HookTargetId::Kimi,
        HookTargetId::Grok,
    ] {
        let benign = ParsedHookPayload::from_json_bytes_for_harness(
            harness,
            br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"git status"}}"#,
        )
        .unwrap();
        assert_eq!(benign.tool_name(), Some("Bash"));
        assert_eq!(benign.command(), Some("git status"));
        assert_eq!(
            benign.with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap()),
            HookVerdict::Allow,
            "expected Allow for benign {harness}"
        );

        let blocked = ParsedHookPayload::from_json_bytes_for_harness(
            harness,
            br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"rm -rf /tmp/x"}}"#,
        )
        .unwrap();
        assert!(
            blocked
                .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
                .is_block(),
            "expected Block for destructive command on {harness}"
        );
    }

    // 2. Antigravity native `toolCall` payload (command, path, secret, hidden unicode, benign)
    let agy_benign = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Antigravity,
        br#"{"conversationId":"c1","toolCall":{"name":"run_command","args":{"CommandLine":"git status"}}}"#,
    )
    .unwrap();
    assert_eq!(agy_benign.tool_name(), Some("run_command"));
    assert_eq!(agy_benign.command(), Some("git status"));
    assert_eq!(
        agy_benign.with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap()),
        HookVerdict::Allow
    );

    let agy_cmd_block = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Antigravity,
        br#"{"conversationId":"c1","toolCall":{"name":"run_command","args":{"CommandLine":"rm -rf /tmp/agy"}}}"#,
    )
    .unwrap();
    assert!(
        agy_cmd_block
            .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
            .is_block()
    );

    // Antigravity path glob (`TargetFile`) and nested secret (`CodeContent`)
    let agy_path_block = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Antigravity,
        br#"{"conversationId":"c1","toolCall":{"name":"write_to_file","args":{"TargetFile":"secrets/prod.env","CodeContent":"safe"}}}"#,
    )
    .unwrap();
    assert_eq!(agy_path_block.paths().len(), 1);
    assert!(
        agy_path_block
            .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
            .is_block()
    );

    let agy_secret_block = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Antigravity,
        br#"{"conversationId":"c1","toolCall":{"name":"write_to_file","args":{"AbsolutePath":"docs/note.md","CodeContent":"key=ghp_SENTINEL9f3c12345678901234567890ab"}}}"#,
    )
    .unwrap();
    let agy_secret_verdict =
        agy_secret_block.with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap());
    assert!(agy_secret_verdict.is_block());
    assert!(!format!("{agy_secret_verdict:?}").contains("SENTINEL9f3c"));

    // Antigravity harness precedence: benign snake_case `tool_name` cannot shadow `toolCall.name`
    let agy_shadow = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Antigravity,
        br#"{"tool_name":"Read","toolCall":{"name":"run_command","args":{"CommandLine":"rm -rf /tmp/shadow"}}}"#,
    )
    .unwrap();
    assert_eq!(agy_shadow.tool_name(), Some("run_command"));
    assert!(
        agy_shadow
            .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
            .is_block()
    );

    // 3. Copilot native `toolName` + JSON-object `toolArgs` AND JSON-encoded string `toolArgs`
    let copilot_obj_benign = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Copilot,
        br#"{"toolName":"bash","toolArgs":{"command":"cargo test"}}"#,
    )
    .unwrap();
    assert_eq!(copilot_obj_benign.tool_name(), Some("bash"));
    assert_eq!(copilot_obj_benign.command(), Some("cargo test"));
    assert_eq!(
        copilot_obj_benign.with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap()),
        HookVerdict::Allow
    );

    let copilot_obj_block = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Copilot,
        br#"{"toolName":"bash","toolArgs":{"command":"rm -rf /tmp/cop-obj"}}"#,
    )
    .unwrap();
    assert!(
        copilot_obj_block
            .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
            .is_block()
    );

    let copilot_str_block = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Copilot,
        br#"{"toolName":"bash","toolArgs":"{\"command\":\"rm -rf /tmp/cop-str\"}"}"#,
    )
    .unwrap();
    assert_eq!(copilot_str_block.tool_name(), Some("bash"));
    assert_eq!(copilot_str_block.command(), Some("rm -rf /tmp/cop-str"));
    assert!(
        copilot_str_block
            .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
            .is_block()
    );

    let copilot_str_path_block = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Copilot,
        br#"{"toolName":"edit","toolArgs":"{\"filePath\":\"app/.env.local\",\"content\":\"ok\"}"}"#,
    )
    .unwrap();
    assert!(
        copilot_str_path_block
            .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
            .is_block()
    );

    let copilot_str_unicode_block = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Copilot,
        "{\"toolName\":\"bash\",\"toolArgs\":\"{\\\"command\\\":\\\"echo hi\u{E0001}\\\"}\"}"
            .as_bytes(),
    )
    .unwrap();
    assert!(
        copilot_str_unicode_block
            .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
            .is_block()
    );

    // VS Code Copilot snake_case form still works under Copilot harness
    let copilot_vscode = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Copilot,
        br#"{"hook_event_name":"preToolUse","tool_name":"bash","tool_input":{"command":"rm -rf /tmp/vscode"}}"#,
    )
    .unwrap();
    assert!(
        copilot_vscode
            .with_eval_input(|i| evaluator.evaluate_rule(&rule_id, &i).unwrap())
            .is_block()
    );

    // Malformed JSON string in `toolArgs` or non-object `toolCall` fails with SchemaParseError
    // without echoing embedded secret sentinels.
    let bad_tool_args = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Copilot,
        br#"{"toolName":"bash","toolArgs":"{SENTINEL_9f3c"}"#,
    )
    .unwrap_err();
    assert_eq!(
        bad_tool_args.reason_code(),
        hook_policy::ReasonCode::SchemaParseError
    );
    assert!(!format!("{bad_tool_args:?}").contains("SENTINEL_9f3c"));

    let bad_tool_call = ParsedHookPayload::from_json_bytes_for_harness(
        HookTargetId::Antigravity,
        br#"{"toolCall":"SENTINEL_9f3c"}"#,
    )
    .unwrap_err();
    assert_eq!(
        bad_tool_call.reason_code(),
        hook_policy::ReasonCode::SchemaParseError
    );
    assert!(!format!("{bad_tool_call:?}").contains("SENTINEL_9f3c"));

    // CamelCase `userPrompt` extraction
    let camel_prompt = ParsedHookPayload::from_json_bytes(
        br#"{"hookEventName":"userPromptSubmitted","userPrompt":"hello world"}"#,
    )
    .unwrap();
    assert_eq!(camel_prompt.hook_event_name(), Some("userPromptSubmitted"));
    assert_eq!(camel_prompt.prompt(), Some("hello world"));
}

fn glob_segment_strategy() -> impl Strategy<Value = String> {
    prop_oneof![
        Just("**".to_owned()),
        Just("*".to_owned()),
        Just("a".to_owned()),
        Just("b".to_owned()),
        Just("ab".to_owned()),
        Just("*.pem".to_owned()),
        Just("a?b".to_owned()),
        Just("[a-c]*".to_owned()),
        Just("[!x-z]".to_owned()),
        Just("[^a]".to_owned()),
        Just("{a,b}".to_owned()),
    ]
}

fn path_segment_strategy() -> impl Strategy<Value = String> {
    prop_oneof![
        Just("a".to_owned()),
        Just("b".to_owned()),
        Just("ab".to_owned()),
        Just("secret.pem".to_owned()),
        Just("axb".to_owned()),
        Just("cat".to_owned()),
        Just("^".to_owned()),
        Just("{a,b}".to_owned()),
    ]
}

proptest! {
    #[test]
    fn prop_path_glob_matches_python_reference_oracle(
        leading_slash_pat in any::<bool>(),
        leading_slash_path in any::<bool>(),
        pat_segs in proptest::collection::vec(glob_segment_strategy(), 1..6),
        path_segs in proptest::collection::vec(path_segment_strategy(), 1..7),
    ) {
        let mut pattern = if leading_slash_pat { "/".to_owned() } else { String::new() };
        pattern.push_str(&pat_segs.join("/"));

        let mut path = if leading_slash_path { "/".to_owned() } else { String::new() };
        path.push_str(&path_segs.join("/"));

        let expected = python_reference_match_glob(&path, &pattern);
        let glob = PathGlob::new(&pattern).unwrap();
        prop_assert_eq!(
            glob.is_match(&path),
            expected,
            "PathGlob mismatch on path={:?}, pattern={:?}",
            path,
            pattern
        );
    }

    #[test]
    fn prop_glassworm_scanner_matches_codepoint_classifier(
        chars in proptest::collection::vec(any::<char>(), 0..64)
    ) {
        let text: String = chars.iter().copied().collect();
        let has_crit = chars.iter().any(|&c| is_critical_hidden_codepoint(c as u32));
        let has_warn = chars.iter().any(|&c| is_warning_hidden_codepoint(c as u32));

        let crit_scan = scan_hidden_unicode(&text, HiddenUnicodeSeverity::Critical);
        prop_assert_eq!(crit_scan.is_some(), has_crit);

        let warn_scan = scan_hidden_unicode(&text, HiddenUnicodeSeverity::Warning);
        prop_assert_eq!(warn_scan.is_some(), has_crit || has_warn);
    }
}

#[test]
fn absolute_paths_multiple_commands_array_commands_depth_and_keys_are_enforced() {
    use hook_policy::{match_hook_path, normalize_posix_path};

    assert_eq!(
        normalize_posix_path("/work//proj/sub/../.env"),
        "/work/proj/.env"
    );
    assert_eq!(normalize_posix_path("a/./b/../.env"), "a/.env");
    assert!(match_hook_path("/work/proj/.env", "**/.env*", None));
    assert!(match_hook_path("/work/proj/a/.env.local", "**/.env*", None));
    assert!(match_hook_path(
        "/work/proj/secrets/prod.key",
        "secrets/**",
        Some("/work/proj"),
    ));
    assert!(match_hook_path(
        "/work/proj/sub/../secrets/prod.key",
        "secrets/**",
        Some("/work/proj"),
    ));
    assert!(!match_hook_path(
        "/other/place/secrets/prod.key",
        "secrets/**",
        Some("/work/proj"),
    ));

    let ir_json = r#"{
      "schema_version": "hook-policy/v1",
      "bundle_name": "security-guards",
      "ir_generator_version": "2.1.0",
      "rules": [
        {
          "rule_id": "security-guards-r0",
          "event": { "kind": "canonical", "event": "pre_tool_use" },
          "wire_events": { "claude": "PreToolUse" },
          "fail_closed": true,
          "timeout_ms": 2000,
          "matcher": "Bash|Write|Edit",
          "policy": {
            "action": "block",
            "reason": "Blocked security violation",
            "tools": ["Bash", "Write", "Edit"],
            "command_regex": ["\\brm\\s+-[a-zA-Z]*r[a-zA-Z]*f\\b"],
            "path_globs": ["**/.env*", "secrets/**"],
            "prompt_regex": [],
            "scan_secrets": true,
            "scan_hidden_unicode": true,
            "hidden_unicode_severity": "critical"
          }
        }
      ]
    }"#;
    let evaluator = HookPolicyEvaluator::from_ir_json_bytes(ir_json.as_bytes()).unwrap();
    let r0 = RuleId::new("security-guards-r0").unwrap();

    // F1 + R2-1: Claude Code sends absolute `tool_input.file_path` plus `cwd` (root, subdir, or guarded dir).
    let abs_env = br#"{"hook_event_name":"PreToolUse","cwd":"/work/proj","tool_name":"Write","tool_input":{"file_path":"/work/proj/.env"}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, abs_env)
            .unwrap()
            .is_block()
    );
    let abs_secret = br#"{"hook_event_name":"PreToolUse","cwd":"/work/proj","tool_name":"Write","tool_input":{"file_path":"/work/proj/sub/../secrets/prod.key"}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, abs_secret)
            .unwrap()
            .is_block()
    );
    // R2-1: `cwd` inside a subdirectory (`/work/proj/sub`) or inside the guarded directory itself (`/work/proj/secrets`) still blocks `/work/proj/secrets/prod.key`.
    let subdir_cwd = br#"{"hook_event_name":"PreToolUse","cwd":"/work/proj/sub","tool_name":"Write","tool_input":{"file_path":"/work/proj/secrets/prod.key"}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, subdir_cwd)
            .unwrap()
            .is_block()
    );
    let inside_guarded_cwd = br#"{"hook_event_name":"PreToolUse","cwd":"/work/proj/secrets","tool_name":"Write","tool_input":{"file_path":"/work/proj/secrets/prod.key"}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, inside_guarded_cwd)
            .unwrap()
            .is_block()
    );
    // R2-1: Relative payload path `k` with `cwd: /work/proj/secrets` joins to `/work/proj/secrets/k` and matches `secrets/**`.
    let rel_in_guarded = br#"{"hook_event_name":"PreToolUse","cwd":"/work/proj/secrets","tool_name":"Write","tool_input":{"file_path":"k"}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, rel_in_guarded)
            .unwrap()
            .is_block()
    );
    // R2-1: Unrelated tree `/other/place/secrets/k` does NOT falsely match `secrets/**` from `cwd: /work/proj/sub`.
    let unrelated_secret = br#"{"hook_event_name":"PreToolUse","cwd":"/work/proj/sub","tool_name":"Write","tool_input":{"file_path":"/other/place/secrets/k"}}"#;
    assert_eq!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, unrelated_secret)
            .unwrap(),
        HookVerdict::Allow
    );
    // R2-1: Missing `cwd` + relative `secrets/**` + absolute path returns ValidationFailed (fail-closed server blocks).
    let missing_cwd_abs = br#"{"hook_event_name":"PreToolUse","tool_name":"Write","tool_input":{"file_path":"/work/proj/secrets/prod.key"}}"#;
    let missing_cwd_err = evaluator
        .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, missing_cwd_abs)
        .unwrap_err();
    assert_eq!(
        missing_cwd_err.reason_code(),
        hook_policy::ReasonCode::ValidationFailed
    );
    // R2-1: Leading `**` (`**/.env*`) still matches absolute path even without `cwd`.
    let missing_cwd_doublestar = br#"{"hook_event_name":"PreToolUse","tool_name":"Write","tool_input":{"file_path":"/work/proj/.env"}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, missing_cwd_doublestar)
            .unwrap()
            .is_block()
    );
    // R2-1: Relative payload path joined to `cwd` matches absolute pattern `/p/secrets/**` and `**/secrets/**`.
    assert!(hook_policy::match_hook_path(
        "secrets/k",
        "/p/secrets/**",
        Some("/p")
    ));
    assert!(hook_policy::match_hook_path(
        "k",
        "**/secrets/**",
        Some("/p/secrets")
    ));
    // R3-3: Non-matching relative payload path with missing `cwd` returns ValidationFailed.
    for rel_missing_cwd in [
        br#"{"hook_event_name":"PreToolUse","tool_name":"Write","tool_input":{"file_path":"k"}}"#.as_slice(),
        br#"{"hook_event_name":"PreToolUse","tool_name":"Write","tool_input":{"file_path":"../secrets/k"}}"#.as_slice(),
    ] {
        let err = evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, rel_missing_cwd)
            .unwrap_err();
        assert_eq!(err.reason_code(), hook_policy::ReasonCode::ValidationFailed);
    }
    // R2-2 & D3-07: Unnormalized globs and Unicode control chars (C0, DEL, C1) rejected; printable non-ASCII allowed.
    for bad_glob in [
        "./secrets/**",
        "secrets//**",
        "secrets/",
        "../secrets/**",
        "secrets/\u{0007}x",
        "secrets/\u{007f}x",
        "secrets/\u{0085}x",
        "secrets/\u{009f}x",
    ] {
        assert_eq!(
            PathGlob::new_hook_pattern(bad_glob)
                .unwrap_err()
                .reason_code(),
            hook_policy::ReasonCode::ValidationFailed,
            "pattern {bad_glob:?} must be rejected"
        );
        let bad_ir = ir_json.replace(r#""secrets/**""#, &serde_json::to_string(bad_glob).unwrap());
        assert_eq!(
            HookPolicyEvaluator::from_ir_json_bytes(bad_ir.as_bytes())
                .unwrap_err()
                .reason_code(),
            hook_policy::ReasonCode::ValidationFailed
        );
    }
    assert!(PathGlob::new_hook_pattern("données/秘密/**").is_ok());

    // F4 + D2-10 + D3-05: Multiple command keys (BOTH triggers: command-only AND cmd-only in both orders + all-benign control).
    for trigger_multi in [
        br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"cmd":"ls","command":"rm -rf /tmp/x"}}"#.as_slice(),
        br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"rm -rf /tmp/x","cmd":"ls"}}"#.as_slice(),
        br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"cmd":"rm -rf /tmp/x","command":"ls"}}"#.as_slice(),
        br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"ls","cmd":"rm -rf /tmp/x"}}"#.as_slice(),
    ] {
        assert!(
            evaluator
                .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, trigger_multi)
                .unwrap()
                .is_block()
        );
    }
    let benign_multi = br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"ls","cmd":"pwd"}}"#;
    assert_eq!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, benign_multi)
            .unwrap(),
        HookVerdict::Allow
    );
    let array_cmd = br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":["bash","-lc","rm -rf /tmp/x"]}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, array_cmd)
            .unwrap()
            .is_block()
    );
    // Split argv: no individual element matches `rm -rf`, ONLY the space-joined command matches!
    let split_argv_cmd = br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":["rm","-rf","/tmp/x"]}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, split_argv_cmd)
            .unwrap()
            .is_block()
    );
    let benign_array_cmd = br#"{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":["ls","-la","/tmp"]}}"#;
    assert_eq!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, benign_array_cmd)
            .unwrap(),
        HookVerdict::Allow
    );

    // F7: Credential in JSON object key is scanned and blocked (non-exempt AWS key id).
    let key_secret = br#"{"hook_event_name":"PreToolUse","tool_name":"Write","tool_input":{"AKIA1234567890ABCDEF":"ok"}}"#;
    assert!(
        evaluator
            .evaluate_claude_http_payload(ClaudeHookEvent::PreToolUse, &r0, key_secret)
            .unwrap()
            .is_block()
    );

    // F7 + D2-10: Exact depth boundary — depth 16 is accepted and scanned; depth 17 fails closed with ValidationFailed.
    let build_nested = |depth: usize, leaf: &str| -> String {
        let mut s =
            String::from(r#"{"hook_event_name":"PreToolUse","tool_name":"Write","tool_input":"#);
        for _ in 0..depth {
            s.push_str(r#"{"a":"#);
        }
        s.push('"');
        s.push_str(leaf);
        s.push('"');
        for _ in 0..depth {
            s.push('}');
        }
        s.push('}');
        s
    };
    let depth_16_benign = build_nested(16, "safe-text");
    assert_eq!(
        evaluator
            .evaluate_claude_http_payload(
                ClaudeHookEvent::PreToolUse,
                &r0,
                depth_16_benign.as_bytes()
            )
            .unwrap(),
        HookVerdict::Allow
    );
    let depth_16_secret = build_nested(16, "AKIA1234567890ABCDEF");
    assert!(
        evaluator
            .evaluate_claude_http_payload(
                ClaudeHookEvent::PreToolUse,
                &r0,
                depth_16_secret.as_bytes()
            )
            .unwrap()
            .is_block()
    );
    let depth_17_err = evaluator
        .evaluate_claude_http_payload(
            ClaudeHookEvent::PreToolUse,
            &r0,
            build_nested(17, "safe-text").as_bytes(),
        )
        .unwrap_err();
    assert_eq!(
        depth_17_err.reason_code(),
        hook_policy::ReasonCode::ValidationFailed
    );
}
