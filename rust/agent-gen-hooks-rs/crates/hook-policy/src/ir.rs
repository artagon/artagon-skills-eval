use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Deserializer, Serialize};

use crate::claude::{ClaudeHookEvent, HookEventRef, HookTargetId, is_fail_closed_supported};
use crate::error::{DomainError, ReasonCode};
use crate::glob::PathGlob;
use crate::scanner::HiddenUnicodeSeverity;
use crate::terminal::to_terminal_safe_json_string_pretty;
use crate::types::{BundleName, RuleId};

/// Canonical schema version string for `hook-policy/v1` JSON IR.
pub const POLICY_IR_SCHEMA_VERSION: &str = "hook-policy/v1";

/// Maximum number of rules permitted in a single `hook-policy/v1` IR bundle.
pub const MAX_POLICY_RULES: usize = 256;

/// Maximum number of entries in any `patternList` (`tools`, `command_regex`, `path_globs`, `prompt_regex`).
pub const MAX_PATTERN_LIST_ITEMS: usize = 64;

/// Minimum per-rule timeout (`50 ms`).
pub const MIN_RULE_TIMEOUT_MS: u32 = 50;

/// Maximum per-rule timeout (`30,000 ms` = `30 s`).
pub const MAX_RULE_TIMEOUT_MS: u32 = 30_000;

/// Maximum raw `hook-policy/v1` IR byte size (`1 MiB`).
pub const MAX_POLICY_IR_BYTES: usize = 1 << 20;

/// Maximum single-line description character length (`domain/primitives.py::SingleLineDescription`).
pub const MAX_SINGLE_LINE_CHARS: usize = 1024;

/// Policy decision action configured on a declarative `kind: "policy"` hook rule.
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PolicyAction {
    Allow,
    Block,
    Ask,
}

/// Wrapper ensuring `serde` requires the JSON key to be explicitly present on the wire object
/// (rejecting missing fields via `deserialize_any`), while accepting either JSON `null` or a string.
#[derive(Clone, Debug, PartialEq, Eq)]
struct RequiredNullableStr(Option<Box<str>>);

impl<'de> Deserialize<'de> for RequiredNullableStr {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct NullableStrVisitor;

        impl serde::de::Visitor<'_> for NullableStrVisitor {
            type Value = RequiredNullableStr;

            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("a string or explicit null")
            }

            fn visit_unit<E: serde::de::Error>(self) -> Result<Self::Value, E> {
                Ok(RequiredNullableStr(None))
            }

            fn visit_none<E: serde::de::Error>(self) -> Result<Self::Value, E> {
                Ok(RequiredNullableStr(None))
            }

            fn visit_str<E: serde::de::Error>(self, v: &str) -> Result<Self::Value, E> {
                Ok(RequiredNullableStr(Some(v.into())))
            }

            fn visit_string<E: serde::de::Error>(self, v: String) -> Result<Self::Value, E> {
                Ok(RequiredNullableStr(Some(v.into_boxed_str())))
            }
        }

        deserializer.deserialize_any(NullableStrVisitor)
    }
}

/// Declarative policy predicates inside a `hook-policy/v1` rule (`#[serde(deny_unknown_fields)]`).
///
/// Exact parity with `schemas/hook-policy.v1.schema.json`: all 9 fields are required.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PolicyPredicateIr {
    pub action: PolicyAction,
    pub reason: Box<str>,
    pub tools: Vec<Box<str>>,
    pub command_regex: Vec<Box<str>>,
    pub path_globs: Vec<Box<str>>,
    pub prompt_regex: Vec<Box<str>>,
    pub scan_secrets: bool,
    pub scan_hidden_unicode: bool,
    pub hidden_unicode_severity: HiddenUnicodeSeverity,
}

/// Single compiled rule entry inside `hook-policy/v1` (`#[serde(deny_unknown_fields)]`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct PolicyRuleIr {
    pub rule_id: RuleId,
    pub event: HookEventRef,
    pub wire_events: BTreeMap<HookTargetId, Box<str>>,
    pub fail_closed: bool,
    pub timeout_ms: u32,
    pub matcher: Option<Box<str>>,
    pub policy: PolicyPredicateIr,
}

/// Top-level `hook-policy/v1` JSON IR bundle (`#[serde(deny_unknown_fields)]`, zero self-attested trust flags).
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct PolicyIr {
    pub schema_version: Box<str>,
    pub bundle_name: BundleName,
    pub ir_generator_version: Box<str>,
    pub rules: Vec<PolicyRuleIr>,
}

/// Private raw wire DTO separating JSON structural parsing (`SchemaParseError`) from domain
/// invariant checks (`ValidationFailed` / `FailClosedUnsupported`) without calling
/// `serde_json::Error::to_string()`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RawPolicyIr {
    schema_version: Box<str>,
    bundle_name: Box<str>,
    ir_generator_version: Box<str>,
    rules: Vec<RawPolicyRuleIr>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RawPolicyRuleIr {
    rule_id: Box<str>,
    event: HookEventRef,
    wire_events: BTreeMap<HookTargetId, Box<str>>,
    fail_closed: bool,
    timeout_ms: u32,
    matcher: RequiredNullableStr,
    policy: PolicyPredicateIr,
}

impl<'de> Deserialize<'de> for PolicyRuleIr {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let raw = RawPolicyRuleIr::deserialize(deserializer)?;
        let rule_id =
            RuleId::new(&raw.rule_id).map_err(|e| serde::de::Error::custom(e.message()))?;
        let rule = Self {
            rule_id,
            event: raw.event,
            wire_events: raw.wire_events,
            fail_closed: raw.fail_closed,
            timeout_ms: raw.timeout_ms,
            matcher: raw.matcher.0,
            policy: raw.policy,
        };
        validate_rule(&rule).map_err(|e| serde::de::Error::custom(e.message()))?;
        Ok(rule)
    }
}

impl PolicyIr {
    /// Parse and validate a `hook-policy/v1` JSON IR document from raw UTF-8 bytes.
    pub fn from_json_bytes(bytes: &[u8]) -> Result<Self, DomainError> {
        if bytes.len() > MAX_POLICY_IR_BYTES {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "hook-policy/v1 JSON IR exceeds 1 MiB size cap",
            ));
        }
        let text = std::str::from_utf8(bytes).map_err(|_| {
            DomainError::validation(
                ReasonCode::SchemaParseError,
                "hook-policy/v1 JSON IR is not valid UTF-8",
            )
        })?;
        Self::from_json_str(text)
    }

    /// Parse and validate a `hook-policy/v1` JSON IR document from a JSON string.
    pub fn from_json_str(json: &str) -> Result<Self, DomainError> {
        if json.len() > MAX_POLICY_IR_BYTES {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "hook-policy/v1 JSON IR exceeds 1 MiB size cap",
            ));
        }
        let raw: RawPolicyIr = serde_json::from_str(json).map_err(|err| {
            // Never call serde_json::Error::to_string() so malformed inputs cannot echo secrets.
            DomainError::validation(
                ReasonCode::SchemaParseError,
                "Invalid hook-policy/v1 JSON syntax, missing required field, or unknown schema field",
            )
            .with_detail("line", err.line())
            .with_detail("column", err.column())
        })?;

        if raw.schema_version.as_ref() != POLICY_IR_SCHEMA_VERSION {
            return Err(DomainError::validation(
                ReasonCode::SchemaParseError,
                "Unsupported hook-policy schema_version; expected hook-policy/v1",
            ));
        }

        let bundle_name = BundleName::new(&raw.bundle_name)
            .map_err(|e| e.with_detail("field_path", "bundle_name"))?;

        validate_semver_generator_version(&raw.ir_generator_version)?;

        if raw.rules.len() > MAX_POLICY_RULES {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "hook-policy/v1 rules count exceeds maximum of 256 rules",
            )
            .with_detail("field_path", "rules"));
        }

        let mut rules = Vec::with_capacity(raw.rules.len());
        for (idx, raw_rule) in raw.rules.into_iter().enumerate() {
            let rule_id = RuleId::new(&raw_rule.rule_id)
                .map_err(|e| e.with_detail("field_path", format!("rules[{idx}].rule_id")))?;
            rules.push(PolicyRuleIr {
                rule_id,
                event: raw_rule.event,
                wire_events: raw_rule.wire_events,
                fail_closed: raw_rule.fail_closed,
                timeout_ms: raw_rule.timeout_ms,
                matcher: raw_rule.matcher.0,
                policy: raw_rule.policy,
            });
        }

        let ir = Self {
            schema_version: raw.schema_version,
            bundle_name,
            ir_generator_version: raw.ir_generator_version,
            rules,
        };
        ir.validate()?;
        Ok(ir)
    }

    /// Re-validate all semantic invariants on an already-constructed `PolicyIr`.
    pub fn validate(&self) -> Result<(), DomainError> {
        if self.schema_version.as_ref() != POLICY_IR_SCHEMA_VERSION {
            return Err(DomainError::validation(
                ReasonCode::SchemaParseError,
                "Unsupported hook-policy schema_version; expected hook-policy/v1",
            ));
        }
        validate_semver_generator_version(&self.ir_generator_version)?;
        if self.rules.len() > MAX_POLICY_RULES {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "hook-policy/v1 rules count exceeds maximum of 256 rules",
            ));
        }

        let mut seen_ids: BTreeSet<&RuleId> = BTreeSet::new();
        for rule in &self.rules {
            if !seen_ids.insert(&rule.rule_id) {
                return Err(DomainError::validation(
                    ReasonCode::ValidationFailed,
                    "Duplicate rule_id in hook-policy/v1 bundle",
                )
                .with_detail("rule_id", rule.rule_id.as_str()));
            }
            validate_rule(rule)?;
        }
        Ok(())
    }

    /// Deterministically serialize `PolicyIr` to LF-terminated pretty JSON.
    pub fn to_deterministic_json(&self) -> Result<String, DomainError> {
        self.validate()?;
        let mut out = to_terminal_safe_json_string_pretty(self)?;
        out.push('\n');
        Ok(out)
    }
}

impl<'de> Deserialize<'de> for PolicyIr {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let raw = RawPolicyIr::deserialize(deserializer)?;
        if raw.schema_version.as_ref() != POLICY_IR_SCHEMA_VERSION {
            return Err(serde::de::Error::custom(
                "Unsupported hook-policy schema_version; expected hook-policy/v1",
            ));
        }
        let bundle_name =
            BundleName::new(&raw.bundle_name).map_err(|e| serde::de::Error::custom(e.message()))?;
        let mut rules = Vec::with_capacity(raw.rules.len());
        for raw_rule in raw.rules {
            let rule_id = RuleId::new(&raw_rule.rule_id)
                .map_err(|e| serde::de::Error::custom(e.message()))?;
            rules.push(PolicyRuleIr {
                rule_id,
                event: raw_rule.event,
                wire_events: raw_rule.wire_events,
                fail_closed: raw_rule.fail_closed,
                timeout_ms: raw_rule.timeout_ms,
                matcher: raw_rule.matcher.0,
                policy: raw_rule.policy,
            });
        }
        let ir = Self {
            schema_version: raw.schema_version,
            bundle_name,
            ir_generator_version: raw.ir_generator_version,
            rules,
        };
        ir.validate()
            .map_err(|e| serde::de::Error::custom(e.message()))?;
        Ok(ir)
    }
}

fn validate_semver_generator_version(ver: &str) -> Result<(), DomainError> {
    if ver.is_empty() || ver.len() > 64 {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "ir_generator_version must be 1..=64 ASCII characters matching SemVer",
        )
        .with_detail("field_path", "ir_generator_version"));
    }
    let core_part = match ver.find(['-', '+']) {
        Some(idx) => {
            let suffix = &ver[idx + 1..];
            if suffix.is_empty()
                || !suffix
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'+'))
            {
                return Err(DomainError::validation(
                    ReasonCode::ValidationFailed,
                    "ir_generator_version has invalid pre-release or build metadata suffix",
                )
                .with_detail("field_path", "ir_generator_version"));
            }
            &ver[..idx]
        }
        None => ver,
    };
    let mut parts = core_part.split('.');
    let valid_core = parts
        .next()
        .is_some_and(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
        && parts
            .next()
            .is_some_and(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
        && parts
            .next()
            .is_some_and(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
        && parts.next().is_none();
    if !valid_core {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "ir_generator_version must match ^[0-9]+\\.[0-9]+\\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$",
        )
        .with_detail("field_path", "ir_generator_version"));
    }
    Ok(())
}

fn validate_rule(rule: &PolicyRuleIr) -> Result<(), DomainError> {
    if !(MIN_RULE_TIMEOUT_MS..=MAX_RULE_TIMEOUT_MS).contains(&rule.timeout_ms) {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Rule timeout_ms must be within 50..=30_000",
        )
        .with_detail("rule_id", rule.rule_id.as_str()));
    }

    if let Some(matcher) = &rule.matcher {
        validate_single_line_field(matcher, "matcher")?;
    }

    if rule.wire_events.is_empty() {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Rule wire_events must contain at least one projected target harness",
        )
        .with_detail("rule_id", rule.rule_id.as_str()));
    }

    for (&target, wire_name) in &rule.wire_events {
        let Some(expected) = rule.event.project_wire_name(target) else {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Rule wire_events entry references a target harness that does not support rule.event",
            )
            .with_detail("rule_id", rule.rule_id.as_str())
            .with_detail("target", target.as_str()));
        };
        if wire_name.as_ref() != expected {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Rule wire_events entry disagrees with canonical harness wire projection",
            )
            .with_detail("rule_id", rule.rule_id.as_str())
            .with_detail("target", target.as_str()));
        }
    }

    if rule.fail_closed {
        let claude_supported = rule
            .event
            .to_claude_event()
            .is_some_and(is_fail_closed_supported);
        if !claude_supported {
            return Err(DomainError::policy(
                ReasonCode::FailClosedUnsupported,
                "fail_closed=true is supported exclusively on verified Claude blocking hook events",
            )
            .with_detail("rule_id", rule.rule_id.as_str()));
        }
    }

    validate_policy_predicates(&rule.rule_id, rule.event.to_claude_event(), &rule.policy)
}

fn validate_policy_predicates(
    rule_id: &RuleId,
    claude_event: Option<ClaudeHookEvent>,
    policy: &PolicyPredicateIr,
) -> Result<(), DomainError> {
    validate_single_line_field(&policy.reason, "policy.reason")?;

    if policy.action == PolicyAction::Ask
        && let Some(ev) = claude_event
        && !is_fail_closed_supported(ev)
    {
        return Err(DomainError::policy(
            ReasonCode::PolicyViolation,
            "Policy action 'ask' is not supported on non-interactive observation hook events",
        )
        .with_detail("rule_id", rule_id.as_str()));
    }

    for (list, field_path) in [
        (&policy.tools, "policy.tools"),
        (&policy.command_regex, "policy.command_regex"),
        (&policy.path_globs, "policy.path_globs"),
        (&policy.prompt_regex, "policy.prompt_regex"),
    ] {
        if list.len() > MAX_PATTERN_LIST_ITEMS {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Policy patternList exceeds maximum of 64 items",
            )
            .with_detail("rule_id", rule_id.as_str())
            .with_detail("field_path", field_path));
        }
    }

    let has_any_predicate = !policy.tools.is_empty()
        || !policy.command_regex.is_empty()
        || !policy.path_globs.is_empty()
        || !policy.prompt_regex.is_empty()
        || policy.scan_secrets
        || policy.scan_hidden_unicode;
    if !has_any_predicate {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Policy rule must declare at least one predicate (tools, command_regex, path_globs, prompt_regex, scan_secrets, or scan_hidden_unicode)",
        )
        .with_detail("rule_id", rule_id.as_str()));
    }

    for tool in &policy.tools {
        validate_single_line_field(tool, "policy.tools")?;
    }
    for pattern in &policy.command_regex {
        validate_linear_time_regex(pattern, rule_id, "policy.command_regex")?;
    }
    for glob in &policy.path_globs {
        validate_single_line_field(glob, "policy.path_globs")?;
        let _ = PathGlob::new_hook_pattern(glob)
            .map_err(|e| e.with_detail("rule_id", rule_id.as_str()))?;
    }
    for pattern in &policy.prompt_regex {
        validate_linear_time_regex(pattern, rule_id, "policy.prompt_regex")?;
    }
    Ok(())
}

fn validate_single_line_field(value: &str, field_path: &'static str) -> Result<(), DomainError> {
    if value.trim().is_empty() {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Required single-line string field must not be empty or whitespace-only",
        )
        .with_detail("field_path", field_path));
    }
    if value.chars().count() > MAX_SINGLE_LINE_CHARS {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Single-line string field exceeds 1024-character limit",
        )
        .with_detail("field_path", field_path));
    }
    if value.bytes().any(|b| b < 0x20 || b == 0x7F) {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Single-line string field must not contain ASCII control characters or newlines",
        )
        .with_detail("field_path", field_path));
    }
    Ok(())
}

/// Reject PCRE lookaround (`(?=`, `(?!`, `(?<=`, `(?<!`), atomic/conditional groups, and
/// backreferences (`\1`..`\9`, `\k<...>`), ensuring strict RE2 / Rust-`regex` linear-time safety.
pub fn validate_linear_time_regex(
    pattern: &str,
    rule_id: &RuleId,
    field_path: &'static str,
) -> Result<(), DomainError> {
    if pattern.is_empty() {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Policy regex pattern must not be empty",
        )
        .with_detail("rule_id", rule_id.as_str())
        .with_detail("field_path", field_path));
    }
    if pattern.bytes().any(|b| b < 0x20 || b == 0x7F) {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Policy regex pattern must not contain raw ASCII control characters",
        )
        .with_detail("rule_id", rule_id.as_str())
        .with_detail("field_path", field_path));
    }

    let mut chars = pattern.char_indices().peekable();
    let mut in_char_class = false;
    while let Some((_idx, ch)) = chars.next() {
        if ch == '\\' {
            if let Some(&(_, escaped)) = chars.peek() {
                let _ = chars.next();
                if !in_char_class && (matches!(escaped, '1'..='9') || escaped == 'k') {
                    return Err(DomainError::validation(
                        ReasonCode::ValidationFailed,
                        "PCRE backreferences are forbidden in linear-time policy regexes",
                    )
                    .with_detail("rule_id", rule_id.as_str())
                    .with_detail("field_path", field_path));
                }
            }
            continue;
        }
        if ch == '[' && !in_char_class {
            in_char_class = true;
            if let Some(&(_, '!')) | Some(&(_, '^')) = chars.peek() {
                let _ = chars.next();
            }
            if let Some(&(_, ']')) = chars.peek() {
                let _ = chars.next();
            }
            continue;
        }
        if ch == ']' && in_char_class {
            in_char_class = false;
            continue;
        }
        if ch == '('
            && !in_char_class
            && let Some(&(q_idx, '?')) = chars.peek()
        {
            let after_q = &pattern[q_idx + 1..];
            if after_q.starts_with('=')
                || after_q.starts_with('!')
                || after_q.starts_with("<=")
                || after_q.starts_with("<!")
                || after_q.starts_with('>')
                || after_q.starts_with('(')
            {
                return Err(DomainError::validation(
                    ReasonCode::ValidationFailed,
                    "PCRE lookaround and backtracking groups are forbidden in linear-time policy regexes",
                )
                .with_detail("rule_id", rule_id.as_str())
                .with_detail("field_path", field_path));
            }
        }
    }
    Ok(())
}
