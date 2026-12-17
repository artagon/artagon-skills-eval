#![forbid(unsafe_code)]

use std::error::Error as _;
use std::str::FromStr as _;

use hook_policy::{
    BundleName, DomainError, ExitCode, FailureExitCode, KebabSlug, LoopbackBindAddr,
    MAX_UNIX_SOCKET_PATH_BYTES, REDACTED_PLACEHOLDER, ReasonCode, Redacted, RuleId, ScopeProof,
    SecretBytes, SecretText, Sha256Digest, TerminalSafe, UnixSocketPath, is_json_hazardous_scalar,
    to_terminal_safe_json_string, to_terminal_safe_json_string_pretty,
};
use proptest::prelude::*;

#[test]
fn exit_codes_and_domain_error_contract() {
    assert_eq!(ExitCode::Ok.as_u8(), 0);
    assert_eq!(ExitCode::Validation.as_u8(), 2);
    assert_eq!(ExitCode::Policy.as_u8(), 3);
    assert_eq!(ExitCode::PathSafety.as_u8(), 4);
    assert_eq!(ExitCode::IoConfig.as_u8(), 5);
    assert_eq!(ExitCode::TrustDenied.as_u8(), 6);
    assert_eq!(ExitCode::Drift.as_u8(), 10);
    assert_eq!(ExitCode::Internal.as_u8(), 70);
    assert_eq!(ExitCode::Interrupted.as_u8(), 130);

    assert!(FailureExitCode::try_from(ExitCode::Ok).is_err());
    for code in [
        ExitCode::Validation,
        ExitCode::Policy,
        ExitCode::PathSafety,
        ExitCode::IoConfig,
        ExitCode::TrustDenied,
        ExitCode::Drift,
        ExitCode::Internal,
        ExitCode::Interrupted,
    ] {
        let failure = FailureExitCode::try_from(code).unwrap();
        assert_eq!(ExitCode::from(failure), code);
        assert_eq!(failure.as_i32(), code.as_i32());
    }

    let err = DomainError::trust_denied(ReasonCode::HookTrustRequired, "pin missing")
        .with_detail("bundle_name", "security-guards");
    assert_eq!(err.exit_code(), ExitCode::TrustDenied);
    assert_eq!(err.reason_code(), ReasonCode::HookTrustRequired);
    assert_eq!(err.reason_code().as_str(), "hook_trust_required");
    assert!(
        err.source().is_none(),
        "DomainError must never expose foreign Error::source()"
    );

    let env = err.to_error_envelope(Some("hooks serve"));
    assert_eq!(env["ok"], serde_json::json!(false));
    assert_eq!(env["exit_code"], serde_json::json!(6));
    assert_eq!(env["reason_code"], serde_json::json!("hook_trust_required"));
    assert_eq!(env["error"], serde_json::json!("pin missing"));
    assert_eq!(env["command"], serde_json::json!("hooks serve"));
    assert_eq!(
        env["details"]["bundle_name"],
        serde_json::json!("security-guards")
    );
}

#[test]
fn kebab_slug_rule_id_and_bundle_name_validation() {
    assert!(KebabSlug::new("a").is_ok());
    assert!(KebabSlug::new("security-guards-r0").is_ok());
    let max_64 = "a".repeat(64);
    assert!(KebabSlug::new(&max_64).is_ok());

    for invalid in [
        "",
        "1starts-with-digit",
        "-leading-dash",
        "trailing-dash-",
        "double--dash",
        "UpperCase",
        "snake_case",
        "space here",
        &"a".repeat(65),
    ] {
        let err = KebabSlug::new(invalid).unwrap_err();
        assert_eq!(err.exit_code(), ExitCode::Validation);
        assert_eq!(err.reason_code(), ReasonCode::ValidationFailed);
    }

    let bundle = BundleName::new("security-guards").unwrap();
    let derived = RuleId::derive_default(&bundle, 0).unwrap();
    assert_eq!(derived.as_str(), "security-guards-r0");
}

#[test]
fn unix_socket_path_enforces_103_byte_ceiling_and_rejects_controls() {
    let valid = "/var/folders/xx/123456789012345678901234567890/T/ag/h.sock";
    let sock = UnixSocketPath::new(valid).unwrap();
    assert_eq!(sock.as_str(), valid);

    // Exact 103-byte boundary succeeds.
    let exact_103 = format!("/{}", "a".repeat(MAX_UNIX_SOCKET_PATH_BYTES - 1));
    assert_eq!(exact_103.len(), 103);
    assert!(UnixSocketPath::new(&exact_103).is_ok());

    // 104 bytes fails with ExitCode::PathSafety (4).
    let over_104 = format!("/{}", "a".repeat(MAX_UNIX_SOCKET_PATH_BYTES));
    assert_eq!(over_104.len(), 104);
    let err = UnixSocketPath::new(&over_104).unwrap_err();
    assert_eq!(err.exit_code(), ExitCode::PathSafety);
    assert_eq!(err.reason_code(), ReasonCode::PathSafetyViolation);

    for bad in [
        "",
        "/tmp/ag/h\0.sock",
        "/tmp/ag/h\n.sock",
        "/tmp/ag/h\x1b.sock",
        "/tmp/ag/\u{009b}h.sock",
        "/tmp/ag/../h.sock",
    ] {
        let err = UnixSocketPath::new(bad).unwrap_err();
        assert_eq!(err.exit_code(), ExitCode::PathSafety);
    }
}

#[test]
fn loopback_bind_addr_rejects_wildcards_and_non_loopback_with_exit_3() {
    let v4 = LoopbackBindAddr::from_str("127.0.0.1:8443").unwrap();
    assert_eq!(v4.port(), 8443);
    assert_eq!(v4.to_string(), "127.0.0.1:8443");

    let v6 = LoopbackBindAddr::from_str("[::1]:0").unwrap();
    assert_eq!(v6.port(), 0);
    assert_eq!(v6.to_string(), "[::1]:0");

    for forbidden in [
        "0.0.0.0:8443",
        "[::]:8443",
        "0.0.0.0",
        "::",
        "[::]",
        "[::ffff:127.0.0.1]:8443",
        "192.168.1.10:8443",
        "10.0.0.1:80",
        "8.8.8.8:443",
    ] {
        let err = LoopbackBindAddr::from_str(forbidden).unwrap_err();
        assert_eq!(
            err.exit_code(),
            ExitCode::Policy,
            "expected exit 3 for {forbidden}, got {err:?}"
        );
        assert_eq!(err.reason_code(), ReasonCode::PolicyViolation);
    }

    // Syntax / missing port on loopback fails with Validation (2).
    for malformed in ["127.0.0.1", "[::1]", "localhost:8443", "not-an-ip"] {
        let err = LoopbackBindAddr::from_str(malformed).unwrap_err();
        assert_eq!(err.exit_code(), ExitCode::Validation);
    }
}

#[test]
fn sha256_digest_lowercase_hex_and_constant_time_equality() {
    let d1 = Sha256Digest::compute(b"hook-policy/v1");
    let hex = d1.to_hex();
    assert_eq!(hex.len(), 64);
    let d2 = Sha256Digest::from_hex(&hex).unwrap();
    assert_eq!(d1, d2);

    let d3 = Sha256Digest::compute(b"hook-policy/v2");
    assert_ne!(d1, d3);

    // Reject uppercase hex, wrong length, and non-hex characters.
    assert!(Sha256Digest::from_hex(&hex.to_uppercase()).is_err());
    assert!(Sha256Digest::from_hex(&hex[..63]).is_err());
    assert!(Sha256Digest::from_hex(&format!("{hex}0")).is_err());
    assert!(Sha256Digest::from_hex(&"g".repeat(64)).is_err());
}

#[test]
fn redacted_secret_wrappers_never_echo_sentinel() {
    let sentinel = "SENTINEL_9f3c_bearer_secret";
    let secret_str: SecretText = Redacted::from(sentinel.to_owned());
    let secret_bytes: SecretBytes = Redacted::from(sentinel.as_bytes().to_vec());

    assert_eq!(format!("{secret_str}"), REDACTED_PLACEHOLDER);
    assert_eq!(format!("{secret_str:?}"), REDACTED_PLACEHOLDER);
    assert_eq!(format!("{secret_bytes}"), REDACTED_PLACEHOLDER);
    assert_eq!(format!("{secret_bytes:?}"), REDACTED_PLACEHOLDER);
    assert!(!format!("{secret_str:?}").contains("SENTINEL_9f3c"));

    assert!(secret_str.constant_time_eq_str(sentinel));
    assert!(!secret_str.constant_time_eq_str("wrong"));
    assert!(secret_bytes.constant_time_eq_bytes(sentinel.as_bytes()));
    assert!(!secret_bytes.constant_time_eq_bytes(b"wrong"));

    let proof = ScopeProof::mint_for_authorized_sink();
    let matched = secret_str.with_exposed(&proof, |raw| raw.len() == sentinel.len());
    assert!(matched);
}

#[test]
fn terminal_safe_and_utf16_surrogate_json_escape_all_hazardous_payloads() {
    let hostile = "pre\x1b]52;c;U0VOVElORUw=\x07mid\u{009b}31mred\u{202e}rtl\u{200d}zwj\u{e0001}tag\u{e0100}vs\u{2028}ls\u{2029}ps\\slash\nnext\ttab\rcr";

    let multi = TerminalSafe::new(hostile);
    let multi_str = multi.as_str();
    assert!(multi_str.contains("\\\\slash"));
    assert!(multi_str.contains('\n'));
    assert!(multi_str.contains('\t'));
    assert!(multi_str.contains("\\r"));
    for ch in multi_str.chars() {
        let cp = ch as u32;
        assert!(
            ch == '\n' || ch == '\t' || (cp >= 0x20 && !is_json_hazardous_scalar(ch)),
            "unexpected raw hazardous char U+{cp:04X} in TerminalSafe::new output"
        );
    }

    let single = TerminalSafe::single_line(hostile);
    assert!(!single.as_str().contains('\n'));
    assert!(!single.as_str().contains('\t'));

    let payload = serde_json::json!({ "msg": hostile });
    let encoded = to_terminal_safe_json_string(&payload).unwrap();
    let encoded_pretty = to_terminal_safe_json_string_pretty(&payload).unwrap();

    // RFC 8259 §7 UTF-16 surrogate pairs for astral Glassworm Tag U+E0001 and VS17 U+E0100.
    assert!(
        encoded.contains("\\uDB40\\uDC01"),
        "expected \\uDB40\\uDC01 surrogate pair in {encoded}"
    );
    assert!(
        encoded.contains("\\uDB40\\uDD00"),
        "expected \\uDB40\\uDD00 surrogate pair in {encoded}"
    );
    assert!(!encoded.contains("\\uE0001"));
    assert!(encoded.contains("\\u009B"));
    assert!(encoded.contains("\\u202E"));
    assert!(encoded.contains("\\u200D"));
    assert!(encoded.contains("\\u2028"));
    assert!(encoded.contains("\\u2029"));

    for ch in encoded.chars() {
        let cp = ch as u32;
        assert!(cp >= 0x20 && !is_json_hazardous_scalar(ch));
    }

    // Lossless round-trip via standard serde_json::from_str!
    let decoded: serde_json::Value = serde_json::from_str(&encoded).unwrap();
    assert_eq!(decoded["msg"].as_str().unwrap(), hostile);

    let decoded_pretty: serde_json::Value = serde_json::from_str(&encoded_pretty).unwrap();
    assert_eq!(decoded_pretty["msg"].as_str().unwrap(), hostile);
}

proptest! {
    #[test]
    fn prop_utf16_surrogate_json_roundtrips_arbitrary_unicode(
        text in proptest::collection::vec(any::<char>(), 0..96)
            .prop_map(|chars| chars.into_iter().collect::<String>())
    ) {
        let val = serde_json::json!({ "text": text });
        let json = to_terminal_safe_json_string(&val).unwrap();
        for ch in json.chars() {
            let cp = ch as u32;
            prop_assert!(cp >= 0x20, "raw C0 control U+{cp:04X} leaked into JSON");
            prop_assert!(!is_json_hazardous_scalar(ch), "raw hazardous scalar U+{cp:04X} leaked into JSON");
        }
        let parsed: serde_json::Value = serde_json::from_str(&json).unwrap();
        prop_assert_eq!(parsed["text"].as_str().unwrap(), text.as_str());
    }
}
