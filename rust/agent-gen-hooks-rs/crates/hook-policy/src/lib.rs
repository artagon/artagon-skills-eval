#![forbid(unsafe_code)]
#![deny(unreachable_pub)]

//! Pure zero-I/O L1 hook policy core (`rust/agent-gen-hooks-rs/crates/hook-policy/`).
//!
//! Enforces strict zero-I/O purity (`clippy.toml` bans `std::fs`, `std::net` sockets/DNS,
//! `std::env`, `std::process`, and `std::time::SystemTime`) across:
//! - Validated domain newtypes (`KebabSlug`, `RuleId`, `BundleName`, `UnixSocketPath`,
//!   `LoopbackBindAddr`, constant-time `Sha256Digest`, `Redacted<str>`, `Redacted<[u8]>`,
//!   `TerminalSafe`, and UTF-16 surrogate-safe `TerminalSafeJsonFormatter`)
//! - Structured `DomainError`, `ExitCode`, `FailureExitCode`, and `ReasonCode`
//! - `hook-policy/v1` JSON IR parser/validator (`deny_unknown_fields`)
//! - Linear-time `HookPolicyEvaluator` (`RegexSet`, `PathGlob`, 8-pattern credential scanner,
//!   and Glassworm hidden-Unicode classifier; zero heap allocations on `HookVerdict::Allow`)
//! - Exhaustive 30-event `ClaudeHookEvent` `encode_claude_deny` / `encode_claude_ask` codec
//! - Comment-preserving `trust.toml` (`hook-trust/v1`) parser/editor (`toml_edit 0.22.27`)

#[cfg(not(unix))]
compile_error!("hook-policy supports POSIX (Unix) targets only.");

pub mod claude;
pub mod error;
pub mod eval;
pub mod glob;
pub mod ir;
pub mod redacted;
pub mod scanner;
pub mod terminal;
pub mod trust;
pub mod types;

/// Maximum wire payload size accepted across UDS, stdio, and HTTP hook transports (`256 KiB`).
pub const MAX_PAYLOAD_BYTES: usize = 262_144;

pub use crate::claude::{
    ClaudeHookEvent, ClaudeNativeHookEvent, CopilotNativeHookEvent, CoreHookEvent, HookEventRef,
    HookTargetId, encode_claude_ask, encode_claude_deny, is_fail_closed_supported,
    verify_event_matches,
};
pub use crate::error::{DomainError, ExitCode, FailureExitCode, ReasonCode};
pub use crate::eval::{
    CompiledMatcher, CompiledPolicyRule, HookEvalInput, HookPolicyEvaluator, HookVerdict,
    MatcherBranch, ParsedHookPayload,
};
pub use crate::glob::{
    PathGlob, fnmatchcase_segment, match_glob, match_hook_path, normalize_posix_path,
};
pub use crate::ir::{
    MAX_PATTERN_LIST_ITEMS, MAX_POLICY_IR_BYTES, MAX_POLICY_RULES, MAX_RULE_TIMEOUT_MS,
    MAX_SINGLE_LINE_CHARS, MIN_RULE_TIMEOUT_MS, POLICY_IR_SCHEMA_VERSION, PolicyAction, PolicyIr,
    PolicyPredicateIr, PolicyRuleIr, validate_linear_time_regex,
};
pub use crate::redacted::{
    NonSecret, REDACTED_PLACEHOLDER, Redactable, Redacted, ScopeProof, SecretBytes, SecretText,
};
pub use crate::scanner::{
    CredentialFinding, CredentialKind, HiddenUnicodeFinding, HiddenUnicodeSeverity,
    REGEX_SIZE_LIMIT_BYTES, classify_hidden_codepoint, is_critical_hidden_codepoint,
    is_warning_hidden_codepoint, scan_credentials, scan_hidden_unicode, warm_credential_scanner,
};
pub use crate::terminal::{
    TerminalSafe, TerminalSafeJsonFormatter, is_json_hazardous_scalar,
    to_terminal_safe_json_string, to_terminal_safe_json_string_pretty, to_terminal_safe_json_vec,
};
pub use crate::trust::{TRUST_STORE_SCHEMA_VERSION, TrustPinKind, TrustStore};
pub use crate::types::{
    BundleName, KebabSlug, LoopbackBindAddr, MAX_KEBAB_SLUG_LEN, MAX_UNIX_SOCKET_PATH_BYTES,
    RuleId, Sha256Digest, UnixSocketPath,
};
