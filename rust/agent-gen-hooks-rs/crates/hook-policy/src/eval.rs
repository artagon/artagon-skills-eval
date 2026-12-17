use std::collections::BTreeMap;

use regex::{RegexSet, RegexSetBuilder};
use serde::Deserialize;

use crate::MAX_PAYLOAD_BYTES;
use crate::claude::{ClaudeHookEvent, HookEventRef, HookTargetId, verify_event_matches};
use crate::error::{DomainError, ReasonCode};
use crate::glob::{PathGlob, fnmatchcase_segment};
use crate::ir::{PolicyAction, PolicyIr, PolicyRuleIr, validate_linear_time_regex};
use crate::scanner::{
    HiddenUnicodeSeverity, REGEX_SIZE_LIMIT_BYTES, scan_credentials, scan_hidden_unicode,
    warm_credential_scanner,
};
use crate::types::{BundleName, RuleId};

/// Linear-time policy evaluation decision (`Allow`, `Block`, or `Ask`).
///
/// `Allow` allocates zero heap memory. `Block` and `Ask` carry owned `Box<str>` static/author-defined
/// reasons and never echo matched secret substrings.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum HookVerdict {
    Allow,
    Block { reason: Box<str> },
    Ask { reason: Box<str> },
}

impl HookVerdict {
    #[must_use]
    pub const fn is_allow(&self) -> bool {
        matches!(self, Self::Allow)
    }

    #[must_use]
    pub const fn is_block(&self) -> bool {
        matches!(self, Self::Block { .. })
    }

    #[must_use]
    pub const fn is_ask(&self) -> bool {
        matches!(self, Self::Ask { .. })
    }

    #[must_use]
    pub fn reason(&self) -> Option<&str> {
        match self {
            Self::Allow => None,
            Self::Block { reason } | Self::Ask { reason } => Some(reason),
        }
    }
}

/// Pre-compiled zero-allocation tool matcher supporting exact (`"Bash"`), pipe-delimited
/// (`"Bash|Edit|Write"`), and `fnmatchcase` glob (`"mcp__github__*"`, `"*"`) filters.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CompiledMatcher {
    Any,
    Exact(Box<str>),
    Branches(Box<[MatcherBranch]>),
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum MatcherBranch {
    Exact(Box<str>),
    Glob(Box<str>),
}

impl CompiledMatcher {
    /// Compile a single rule `matcher` expression (which may be `"*"`, exact, glob, or `|`-delimited).
    pub fn from_expression(expr: &str) -> Result<Self, DomainError> {
        let trimmed = expr.trim();
        if trimmed.is_empty() {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Tool matcher expression must not be empty",
            ));
        }
        if trimmed == "*" {
            return Ok(Self::Any);
        }
        let parts: Vec<&str> = trimmed.split('|').collect();
        Self::from_patterns(&parts)
    }

    /// Compile a slice of tool filter strings (`policy.tools`), where each entry may also contain `|` or globs.
    pub fn from_patterns<S: AsRef<str>>(patterns: &[S]) -> Result<Self, DomainError> {
        let mut branches = Vec::new();
        for raw in patterns {
            for part in raw.as_ref().split('|') {
                let item = part.trim();
                if item.is_empty() {
                    return Err(DomainError::validation(
                        ReasonCode::ValidationFailed,
                        "Tool matcher branch must not be empty",
                    ));
                }
                if item == "*" {
                    return Ok(Self::Any);
                }
                if has_glob_meta(item) {
                    branches.push(MatcherBranch::Glob(item.into()));
                } else {
                    branches.push(MatcherBranch::Exact(item.into()));
                }
            }
        }
        if branches.len() == 1
            && let MatcherBranch::Exact(only) = &branches[0]
        {
            return Ok(Self::Exact(only.clone()));
        }
        Ok(Self::Branches(branches.into_boxed_slice()))
    }

    /// Match `tool_name` with zero heap allocations.
    #[must_use]
    pub fn is_match(&self, tool_name: &str) -> bool {
        match self {
            Self::Any => true,
            Self::Exact(expected) => tool_name == expected.as_ref(),
            Self::Branches(branches) => branches.iter().any(|branch| match branch {
                MatcherBranch::Exact(expected) => tool_name == expected.as_ref(),
                MatcherBranch::Glob(pat) => fnmatchcase_segment(tool_name, pat),
            }),
        }
    }
}

fn has_glob_meta(s: &str) -> bool {
    s.bytes().any(|b| matches!(b, b'*' | b'?' | b'['))
}

/// Pre-compiled linear-time policy rule (`rust-hooks-architecture.md` §3.1).
#[derive(Debug)]
pub struct CompiledPolicyRule {
    pub rule_id: RuleId,
    pub event: HookEventRef,
    pub wire_events: BTreeMap<HookTargetId, Box<str>>,
    pub fail_closed: bool,
    pub timeout_ms: u32,
    pub rule_matcher: Option<CompiledMatcher>,
    pub tool_matcher: Option<CompiledMatcher>,
    pub command_set: Option<RegexSet>,
    pub path_globs: Box<[PathGlob]>,
    pub prompt_set: Option<RegexSet>,
    pub scan_secrets: bool,
    pub scan_hidden_unicode: Option<HiddenUnicodeSeverity>,
    pub action: PolicyAction,
    pub reason: Box<str>,
    has_content_predicate: bool,
}

impl CompiledPolicyRule {
    pub fn compile(ir: &PolicyRuleIr) -> Result<Self, DomainError> {
        let rule_matcher = match &ir.matcher {
            Some(m) => Some(CompiledMatcher::from_expression(m)?),
            None => None,
        };
        let tool_matcher = if ir.policy.tools.is_empty() {
            None
        } else {
            Some(CompiledMatcher::from_patterns(&ir.policy.tools)?)
        };

        let command_set = compile_optional_regex_set(
            &ir.policy.command_regex,
            &ir.rule_id,
            "policy.command_regex",
        )?;
        let prompt_set = compile_optional_regex_set(
            &ir.policy.prompt_regex,
            &ir.rule_id,
            "policy.prompt_regex",
        )?;

        let mut globs = Vec::with_capacity(ir.policy.path_globs.len());
        for pat in &ir.policy.path_globs {
            globs.push(PathGlob::new_hook_pattern(pat)?);
        }

        let scan_hidden_unicode = if ir.policy.scan_hidden_unicode {
            Some(ir.policy.hidden_unicode_severity)
        } else {
            None
        };

        let has_content_predicate = command_set.is_some()
            || !globs.is_empty()
            || prompt_set.is_some()
            || ir.policy.scan_secrets
            || scan_hidden_unicode.is_some();

        if ir.policy.scan_secrets {
            warm_credential_scanner();
        }

        Ok(Self {
            rule_id: ir.rule_id.clone(),
            event: ir.event,
            wire_events: ir.wire_events.clone(),
            fail_closed: ir.fail_closed,
            timeout_ms: ir.timeout_ms,
            rule_matcher,
            tool_matcher,
            command_set,
            path_globs: globs.into_boxed_slice(),
            prompt_set,
            scan_secrets: ir.policy.scan_secrets,
            scan_hidden_unicode,
            action: ir.policy.action,
            reason: ir.policy.reason.clone(),
            has_content_predicate,
        })
    }

    /// Evaluate this single compiled rule against `input`, returning a validation error when a
    /// `path_globs` predicate cannot be evaluated safely due to a missing absolute `cwd`.
    pub fn try_evaluate(&self, input: &HookEvalInput<'_>) -> Result<HookVerdict, DomainError> {
        if !self.matches_tool_scope(input.tool_name) {
            return Ok(HookVerdict::Allow);
        }
        if self.has_content_predicate && !self.matches_any_content_predicate(input)? {
            return Ok(HookVerdict::Allow);
        }
        Ok(match self.action {
            PolicyAction::Allow => HookVerdict::Allow,
            PolicyAction::Block => HookVerdict::Block {
                reason: self.reason.clone(),
            },
            PolicyAction::Ask => HookVerdict::Ask {
                reason: self.reason.clone(),
            },
        })
    }

    /// Evaluate this single compiled rule against `input`; converts indeterminate `path_globs`
    /// evaluation errors into a fail-closed `Block` when `self.fail_closed` is enabled.
    #[must_use]
    pub fn evaluate(&self, input: &HookEvalInput<'_>) -> HookVerdict {
        match self.try_evaluate(input) {
            Ok(verdict) => verdict,
            Err(_) if self.fail_closed => HookVerdict::Block {
                reason: self.reason.clone(),
            },
            Err(_) => HookVerdict::Allow,
        }
    }

    fn matches_tool_scope(&self, tool_name: Option<&str>) -> bool {
        if let Some(rm) = &self.rule_matcher
            && !matches!(rm, CompiledMatcher::Any)
        {
            let Some(name) = tool_name else {
                return false;
            };
            if !rm.is_match(name) {
                return false;
            }
        }
        if let Some(tm) = &self.tool_matcher
            && !matches!(tm, CompiledMatcher::Any)
        {
            let Some(name) = tool_name else {
                return false;
            };
            if !tm.is_match(name) {
                return false;
            }
        }
        true
    }

    fn matches_any_content_predicate(
        &self,
        input: &HookEvalInput<'_>,
    ) -> Result<bool, DomainError> {
        if let Some(cmd_set) = &self.command_set
            && input.any_command(|cmd| cmd_set.is_match(cmd))
        {
            return Ok(true);
        }
        let mut missing_cwd_for_glob = false;
        if !self.path_globs.is_empty() {
            for p in input.paths {
                for g in &self.path_globs {
                    if g.is_hook_path_match(p, input.cwd) {
                        return Ok(true);
                    }
                    if g.needs_cwd_for_path(p, input.cwd) {
                        missing_cwd_for_glob = true;
                    }
                }
            }
        }
        if let (Some(prompt_set), Some(prompt)) = (&self.prompt_set, input.prompt)
            && prompt_set.is_match(prompt)
        {
            return Ok(true);
        }
        if self.scan_secrets && input.any_text_field(|text| scan_credentials(text).is_some()) {
            return Ok(true);
        }
        if let Some(threshold) = self.scan_hidden_unicode
            && input.any_text_field(|text| scan_hidden_unicode(text, threshold).is_some())
        {
            return Ok(true);
        }
        if missing_cwd_for_glob {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Hook payload requires absolute cwd to evaluate path_globs safely",
            )
            .with_detail("rule_id", self.rule_id.as_str()));
        }
        Ok(false)
    }
}

fn compile_optional_regex_set(
    patterns: &[Box<str>],
    rule_id: &RuleId,
    field_path: &'static str,
) -> Result<Option<RegexSet>, DomainError> {
    if patterns.is_empty() {
        return Ok(None);
    }
    for pat in patterns {
        validate_linear_time_regex(pat, rule_id, field_path)?;
    }
    let set = RegexSetBuilder::new(patterns.iter().map(AsRef::as_ref))
        .size_limit(REGEX_SIZE_LIMIT_BYTES)
        .build()
        .map_err(|_| {
            DomainError::validation(
                ReasonCode::ValidationFailed,
                "Policy regex failed linear-time compilation or exceeded 1 MiB DFA/NFA size limit",
            )
            .with_detail("rule_id", rule_id.as_str())
            .with_detail("field_path", field_path)
        })?;
    Ok(Some(set))
}

/// Borrowed zero-allocation evaluation view over a hook invocation payload.
#[derive(Copy, Clone, Debug, Default)]
pub struct HookEvalInput<'a> {
    pub tool_name: Option<&'a str>,
    pub command: Option<&'a str>,
    pub extra_commands: &'a [&'a str],
    pub paths: &'a [&'a str],
    pub cwd: Option<&'a str>,
    pub prompt: Option<&'a str>,
    pub extra_texts: &'a [&'a str],
}

impl<'a> HookEvalInput<'a> {
    #[must_use]
    pub const fn new() -> Self {
        Self {
            tool_name: None,
            command: None,
            extra_commands: &[],
            paths: &[],
            cwd: None,
            prompt: None,
            extra_texts: &[],
        }
    }

    #[must_use]
    pub const fn with_tool_name(mut self, tool_name: &'a str) -> Self {
        self.tool_name = Some(tool_name);
        self
    }

    #[must_use]
    pub const fn with_command(mut self, command: &'a str) -> Self {
        self.command = Some(command);
        self
    }

    #[must_use]
    pub const fn with_extra_commands(mut self, extra_commands: &'a [&'a str]) -> Self {
        self.extra_commands = extra_commands;
        self
    }

    #[must_use]
    pub const fn with_paths(mut self, paths: &'a [&'a str]) -> Self {
        self.paths = paths;
        self
    }

    #[must_use]
    pub const fn with_cwd(mut self, cwd: &'a str) -> Self {
        self.cwd = Some(cwd);
        self
    }

    #[must_use]
    pub const fn with_prompt(mut self, prompt: &'a str) -> Self {
        self.prompt = Some(prompt);
        self
    }

    #[must_use]
    pub const fn with_extra_texts(mut self, extra_texts: &'a [&'a str]) -> Self {
        self.extra_texts = extra_texts;
        self
    }

    fn any_command(&self, mut pred: impl FnMut(&str) -> bool) -> bool {
        if let Some(cmd) = self.command
            && pred(cmd)
        {
            return true;
        }
        self.extra_commands.iter().any(|cmd| pred(cmd))
    }

    fn any_text_field(&self, mut pred: impl FnMut(&str) -> bool) -> bool {
        if let Some(cmd) = self.command
            && pred(cmd)
        {
            return true;
        }
        if self.extra_commands.iter().any(|cmd| pred(cmd)) {
            return true;
        }
        if let Some(prompt) = self.prompt
            && pred(prompt)
        {
            return true;
        }
        if self.paths.iter().any(|p| pred(p)) {
            return true;
        }
        self.extra_texts.iter().any(|t| pred(t))
    }
}

/// Compiled linear-time `hook-policy/v1` bundle evaluator.
#[derive(Debug)]
pub struct HookPolicyEvaluator {
    bundle_name: BundleName,
    ir_generator_version: Box<str>,
    rules: Box<[CompiledPolicyRule]>,
    rule_index: BTreeMap<RuleId, usize>,
}

impl HookPolicyEvaluator {
    /// Validate and compile a `PolicyIr` bundle into a `HookPolicyEvaluator`.
    pub fn compile(ir: &PolicyIr) -> Result<Self, DomainError> {
        ir.validate()?;
        let mut compiled_rules = Vec::with_capacity(ir.rules.len());
        let mut rule_index = BTreeMap::new();
        for (idx, rule_ir) in ir.rules.iter().enumerate() {
            let compiled = CompiledPolicyRule::compile(rule_ir)?;
            rule_index.insert(rule_ir.rule_id.clone(), idx);
            compiled_rules.push(compiled);
        }
        Ok(Self {
            bundle_name: ir.bundle_name.clone(),
            ir_generator_version: ir.ir_generator_version.clone(),
            rules: compiled_rules.into_boxed_slice(),
            rule_index,
        })
    }

    /// Parse, validate, and compile raw `hook-policy/v1` JSON IR bytes directly.
    pub fn from_ir_json_bytes(bytes: &[u8]) -> Result<Self, DomainError> {
        let ir = PolicyIr::from_json_bytes(bytes)?;
        Self::compile(&ir)
    }

    #[must_use]
    pub const fn bundle_name(&self) -> &BundleName {
        &self.bundle_name
    }

    #[must_use]
    pub fn ir_generator_version(&self) -> &str {
        &self.ir_generator_version
    }

    #[must_use]
    pub fn rules(&self) -> &[CompiledPolicyRule] {
        &self.rules
    }

    #[must_use]
    pub fn get_rule(&self, rule_id: &RuleId) -> Option<&CompiledPolicyRule> {
        let &idx = self.rule_index.get(rule_id)?;
        self.rules.get(idx)
    }

    #[must_use]
    pub fn get_rule_by_str(&self, rule_id: &str) -> Option<&CompiledPolicyRule> {
        let &idx = self.rule_index.get(rule_id)?;
        self.rules.get(idx)
    }

    #[must_use]
    pub fn is_rule_fail_closed(&self, rule_id: &RuleId) -> Option<bool> {
        self.get_rule(rule_id).map(|r| r.fail_closed)
    }

    /// Resolve `POST /v1/claude/<wire_event>/<rule_id>` before reading byte 0 of the HTTP body.
    #[must_use]
    pub fn resolve_claude_route(
        &self,
        url_event: ClaudeHookEvent,
        rule_id: &RuleId,
    ) -> Option<&CompiledPolicyRule> {
        let rule = self.get_rule(rule_id)?;
        if rule.event.to_claude_event() == Some(url_event) {
            Some(rule)
        } else {
            None
        }
    }

    /// Evaluate a single rule by `RuleId` with zero heap allocations on `HookVerdict::Allow`.
    pub fn evaluate_rule(
        &self,
        rule_id: &RuleId,
        input: &HookEvalInput<'_>,
    ) -> Result<HookVerdict, DomainError> {
        let Some(rule) = self.get_rule(rule_id) else {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Unknown policy rule_id",
            )
            .with_detail("rule_id", rule_id.as_str()));
        };
        rule.try_evaluate(input)
    }

    /// Evaluate all rules matching `event` in declaration order (`Block` short-circuits and
    /// dominates `Ask`, which dominates `Allow`). Zero heap allocations on `Allow`.
    #[must_use]
    pub fn evaluate_for_event(
        &self,
        event: HookEventRef,
        input: &HookEvalInput<'_>,
    ) -> HookVerdict {
        let mut pending_ask: Option<Box<str>> = None;
        for rule in &self.rules {
            if rule.event != event {
                continue;
            }
            match rule.evaluate(input) {
                HookVerdict::Allow => {}
                block @ HookVerdict::Block { .. } => return block,
                HookVerdict::Ask { reason } => {
                    if pending_ask.is_none() {
                        pending_ask = Some(reason);
                    }
                }
            }
        }
        match pending_ask {
            Some(reason) => HookVerdict::Ask { reason },
            None => HookVerdict::Allow,
        }
    }

    /// Evaluate all rules projected to `(target, wire_event)` in declaration order.
    #[must_use]
    pub fn evaluate_for_wire_event(
        &self,
        target: HookTargetId,
        wire_event: &str,
        input: &HookEvalInput<'_>,
    ) -> HookVerdict {
        let mut pending_ask: Option<Box<str>> = None;
        for rule in &self.rules {
            let matches_wire = rule
                .wire_events
                .get(&target)
                .is_some_and(|w| w.as_ref() == wire_event);
            if !matches_wire {
                continue;
            }
            match rule.evaluate(input) {
                HookVerdict::Allow => {}
                block @ HookVerdict::Block { .. } => return block,
                HookVerdict::Ask { reason } => {
                    if pending_ask.is_none() {
                        pending_ask = Some(reason);
                    }
                }
            }
        }
        match pending_ask {
            Some(reason) => HookVerdict::Ask { reason },
            None => HookVerdict::Allow,
        }
    }

    /// Parse and evaluate a native Claude Code HTTP JSON payload (`<= 262,144` bytes) for
    /// `POST /v1/claude/<url_event>/<rule_id>`, verifying `hook_event_name` consistency.
    pub fn evaluate_claude_http_payload(
        &self,
        url_event: ClaudeHookEvent,
        rule_id: &RuleId,
        body_bytes: &[u8],
    ) -> Result<HookVerdict, DomainError> {
        let Some(rule) = self.resolve_claude_route(url_event, rule_id) else {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Unknown Claude route (wire_event, rule_id) pair",
            ));
        };
        let payload =
            ParsedHookPayload::from_json_bytes_for_harness(HookTargetId::Claude, body_bytes)?;
        verify_event_matches(url_event, payload.hook_event_name())?;
        payload.with_eval_input(|input| rule.try_evaluate(&input))
    }
}

/// Bounded (`<= 256 KiB`) native harness hook JSON payload extractor supporting Claude, Codex,
/// Copilot, Antigravity, Kimi, and Grok payload shapes without echoing raw secret errors.
#[derive(Clone, Debug, Default)]
pub struct ParsedHookPayload {
    hook_event_name: Option<Box<str>>,
    tool_name: Option<Box<str>>,
    command: Option<Box<str>>,
    extra_commands: Vec<Box<str>>,
    paths: Vec<Box<str>>,
    cwd: Option<Box<str>>,
    prompt: Option<Box<str>>,
    extra_texts: Vec<Box<str>>,
}

#[derive(Deserialize)]
struct RawWirePayload {
    #[serde(default)]
    hook_event_name: Option<Box<str>>,
    #[serde(default, rename = "hookEventName")]
    hook_event_name_camel: Option<Box<str>>,
    #[serde(default)]
    tool_name: Option<Box<str>>,
    #[serde(default, rename = "toolName")]
    tool_name_camel: Option<Box<str>>,
    #[serde(default)]
    tool_input: Option<serde_json::Value>,
    #[serde(default, rename = "toolArgs")]
    tool_args: Option<serde_json::Value>,
    #[serde(default, rename = "toolCall")]
    tool_call: Option<serde_json::Value>,
    #[serde(default)]
    cwd: Option<Box<str>>,
    #[serde(default)]
    working_directory: Option<Box<str>>,
    #[serde(default, rename = "workingDirectory")]
    working_directory_camel: Option<Box<str>>,
    #[serde(default)]
    prompt: Option<Box<str>>,
    #[serde(default)]
    user_prompt: Option<Box<str>>,
    #[serde(default, rename = "userPrompt")]
    user_prompt_camel: Option<Box<str>>,
}

impl ParsedHookPayload {
    pub fn from_json_bytes(bytes: &[u8]) -> Result<Self, DomainError> {
        Self::parse_json_bytes(bytes, None)
    }

    pub fn from_json_bytes_for_harness(
        harness: HookTargetId,
        bytes: &[u8],
    ) -> Result<Self, DomainError> {
        Self::parse_json_bytes(bytes, Some(harness))
    }

    fn parse_json_bytes(bytes: &[u8], harness: Option<HookTargetId>) -> Result<Self, DomainError> {
        if bytes.len() > MAX_PAYLOAD_BYTES {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Hook wire payload exceeds 256 KiB MAX_PAYLOAD_BYTES limit",
            ));
        }
        let raw: RawWirePayload = serde_json::from_slice(bytes).map_err(|err| {
            DomainError::validation(
                ReasonCode::SchemaParseError,
                "Malformed hook wire JSON payload",
            )
            .with_detail("line", err.line())
            .with_detail("column", err.column())
        })?;

        let mut commands: Vec<Box<str>> = Vec::new();
        let mut paths: Vec<Box<str>> = Vec::new();
        let mut extra_texts: Vec<Box<str>> = Vec::new();

        let (antigravity_tool_name, antigravity_args) =
            extract_antigravity_tool_call(raw.tool_call, &mut extra_texts)?;
        let copilot_args = parse_tool_args_container(raw.tool_args, "toolArgs")?;
        let snake_input = raw.tool_input;

        match harness {
            Some(HookTargetId::Antigravity) => {
                apply_parsed_args(
                    antigravity_args,
                    &mut commands,
                    &mut paths,
                    &mut extra_texts,
                )?;
                apply_tool_input_value(snake_input, &mut commands, &mut paths, &mut extra_texts)?;
                apply_parsed_args(copilot_args, &mut commands, &mut paths, &mut extra_texts)?;
            }
            Some(HookTargetId::Copilot) => {
                apply_parsed_args(copilot_args, &mut commands, &mut paths, &mut extra_texts)?;
                apply_tool_input_value(snake_input, &mut commands, &mut paths, &mut extra_texts)?;
                apply_parsed_args(
                    antigravity_args,
                    &mut commands,
                    &mut paths,
                    &mut extra_texts,
                )?;
            }
            Some(
                HookTargetId::Claude
                | HookTargetId::Codex
                | HookTargetId::Kimi
                | HookTargetId::Grok,
            )
            | None => {
                apply_tool_input_value(snake_input, &mut commands, &mut paths, &mut extra_texts)?;
                apply_parsed_args(copilot_args, &mut commands, &mut paths, &mut extra_texts)?;
                apply_parsed_args(
                    antigravity_args,
                    &mut commands,
                    &mut paths,
                    &mut extra_texts,
                )?;
            }
        }

        let mut cmd_iter = commands.into_iter();
        let command = cmd_iter.next();
        let extra_commands: Vec<Box<str>> = cmd_iter.collect();
        let cwd = first_non_empty([raw.cwd, raw.working_directory, raw.working_directory_camel]);

        let tool_name = match harness {
            Some(HookTargetId::Antigravity) => {
                first_non_empty([antigravity_tool_name, raw.tool_name, raw.tool_name_camel])
            }
            Some(HookTargetId::Copilot) => {
                first_non_empty([raw.tool_name_camel, raw.tool_name, antigravity_tool_name])
            }
            Some(
                HookTargetId::Claude
                | HookTargetId::Codex
                | HookTargetId::Kimi
                | HookTargetId::Grok,
            )
            | None => first_non_empty([raw.tool_name, raw.tool_name_camel, antigravity_tool_name]),
        };

        let mut prompt: Option<Box<str>> = None;
        for candidate in [raw.prompt, raw.user_prompt, raw.user_prompt_camel]
            .into_iter()
            .flatten()
        {
            if prompt.is_none() {
                prompt = Some(candidate);
            } else if !candidate.is_empty() {
                extra_texts.push(candidate);
            }
        }

        let hook_event_name = raw.hook_event_name.or(raw.hook_event_name_camel);

        Ok(Self {
            hook_event_name,
            tool_name,
            command,
            extra_commands,
            paths,
            cwd,
            prompt,
            extra_texts,
        })
    }

    #[must_use]
    pub fn hook_event_name(&self) -> Option<&str> {
        self.hook_event_name.as_deref()
    }

    #[must_use]
    pub fn tool_name(&self) -> Option<&str> {
        self.tool_name.as_deref()
    }

    #[must_use]
    pub fn command(&self) -> Option<&str> {
        self.command.as_deref()
    }

    #[must_use]
    pub fn extra_commands(&self) -> &[Box<str>] {
        &self.extra_commands
    }

    #[must_use]
    pub fn paths(&self) -> &[Box<str>] {
        &self.paths
    }

    #[must_use]
    pub fn cwd(&self) -> Option<&str> {
        self.cwd.as_deref()
    }

    #[must_use]
    pub fn prompt(&self) -> Option<&str> {
        self.prompt.as_deref()
    }

    /// Borrow all extracted fields into a `HookEvalInput` and execute `f`.
    pub fn with_eval_input<R>(&self, f: impl FnOnce(HookEvalInput<'_>) -> R) -> R {
        let extra_cmd_refs: Vec<&str> = self.extra_commands.iter().map(AsRef::as_ref).collect();
        let path_refs: Vec<&str> = self.paths.iter().map(AsRef::as_ref).collect();
        let text_refs: Vec<&str> = self.extra_texts.iter().map(AsRef::as_ref).collect();
        let input = HookEvalInput {
            tool_name: self.tool_name.as_deref(),
            command: self.command.as_deref(),
            extra_commands: &extra_cmd_refs,
            paths: &path_refs,
            cwd: self.cwd.as_deref(),
            prompt: self.prompt.as_deref(),
            extra_texts: &text_refs,
        };
        f(input)
    }
}

const MAX_NESTED_STRING_DEPTH: usize = 16;

enum ParsedArgsContainer {
    None,
    Object(serde_json::Map<String, serde_json::Value>),
    Other(serde_json::Value),
}

fn first_non_empty<const N: usize>(candidates: [Option<Box<str>>; N]) -> Option<Box<str>> {
    candidates.into_iter().flatten().find(|s| !s.is_empty())
}

fn parse_tool_args_container(
    value: Option<serde_json::Value>,
    field_name: &'static str,
) -> Result<ParsedArgsContainer, DomainError> {
    match value {
        None | Some(serde_json::Value::Null) => Ok(ParsedArgsContainer::None),
        Some(serde_json::Value::Object(map)) => Ok(ParsedArgsContainer::Object(map)),
        Some(serde_json::Value::String(raw_json)) => {
            if raw_json.trim().is_empty() {
                return Ok(ParsedArgsContainer::None);
            }
            let parsed: serde_json::Value = serde_json::from_str(&raw_json).map_err(|_| {
                DomainError::validation(
                    ReasonCode::SchemaParseError,
                    "Malformed JSON string in hook tool arguments",
                )
                .with_detail("field", field_name)
            })?;
            match parsed {
                serde_json::Value::Null => Ok(ParsedArgsContainer::None),
                serde_json::Value::Object(map) => Ok(ParsedArgsContainer::Object(map)),
                other => Ok(ParsedArgsContainer::Other(other)),
            }
        }
        Some(_) => Err(DomainError::validation(
            ReasonCode::SchemaParseError,
            "Invalid tool arguments value in hook wire JSON payload",
        )
        .with_detail("field", field_name)),
    }
}

fn extract_antigravity_tool_call(
    value: Option<serde_json::Value>,
    extra_texts: &mut Vec<Box<str>>,
) -> Result<(Option<Box<str>>, ParsedArgsContainer), DomainError> {
    match value {
        None | Some(serde_json::Value::Null) => Ok((None, ParsedArgsContainer::None)),
        Some(serde_json::Value::Object(mut map)) => {
            let name = match map.remove("name") {
                None | Some(serde_json::Value::Null) => None,
                Some(serde_json::Value::String(s)) => Some(s.into_boxed_str()),
                Some(_) => {
                    return Err(DomainError::validation(
                        ReasonCode::SchemaParseError,
                        "Invalid toolCall.name in hook wire JSON payload",
                    ));
                }
            };
            let args = parse_tool_args_container(map.remove("args"), "toolCall.args")?;
            for (k, remaining) in map {
                if !k.is_empty() {
                    extra_texts.push(k.into_boxed_str());
                }
                collect_nested_strings(&remaining, extra_texts, 1)?;
            }
            Ok((name, args))
        }
        Some(_) => Err(DomainError::validation(
            ReasonCode::SchemaParseError,
            "Invalid toolCall object in hook wire JSON payload",
        )),
    }
}

fn depth_exceeded_error() -> DomainError {
    DomainError::validation(
        ReasonCode::ValidationFailed,
        "Hook wire JSON payload exceeds maximum nesting depth",
    )
}

fn apply_parsed_args(
    args: ParsedArgsContainer,
    commands: &mut Vec<Box<str>>,
    paths: &mut Vec<Box<str>>,
    extra_texts: &mut Vec<Box<str>>,
) -> Result<(), DomainError> {
    match args {
        ParsedArgsContainer::None => Ok(()),
        ParsedArgsContainer::Object(map) => {
            extract_tool_args_map(map, commands, paths, extra_texts, 0)
        }
        ParsedArgsContainer::Other(other) => collect_nested_strings(&other, extra_texts, 0),
    }
}

fn apply_tool_input_value(
    value: Option<serde_json::Value>,
    commands: &mut Vec<Box<str>>,
    paths: &mut Vec<Box<str>>,
    extra_texts: &mut Vec<Box<str>>,
) -> Result<(), DomainError> {
    match value {
        None | Some(serde_json::Value::Null) => Ok(()),
        Some(serde_json::Value::Object(map)) => {
            extract_tool_args_map(map, commands, paths, extra_texts, 0)
        }
        Some(other) => collect_nested_strings(&other, extra_texts, 0),
    }
}

fn extract_command_array(
    items: Vec<serde_json::Value>,
    commands: &mut Vec<Box<str>>,
    extra_texts: &mut Vec<Box<str>>,
    depth: usize,
) -> Result<(), DomainError> {
    if depth > MAX_NESTED_STRING_DEPTH {
        return Err(depth_exceeded_error());
    }
    let mut parts: Vec<String> = Vec::new();
    for item in items {
        match item {
            serde_json::Value::String(s) if !s.is_empty() => {
                parts.push(s.clone());
                commands.push(s.into_boxed_str());
            }
            other => collect_nested_strings(&other, extra_texts, depth + 1)?,
        }
    }
    if parts.len() > 1 {
        commands.push(parts.join(" ").into_boxed_str());
    }
    Ok(())
}

fn extract_tool_args_map(
    map: serde_json::Map<String, serde_json::Value>,
    commands: &mut Vec<Box<str>>,
    paths: &mut Vec<Box<str>>,
    extra_texts: &mut Vec<Box<str>>,
    depth: usize,
) -> Result<(), DomainError> {
    if depth > MAX_NESTED_STRING_DEPTH {
        return Err(depth_exceeded_error());
    }
    for (key, val) in map {
        if !key.is_empty() {
            extra_texts.push(key.as_str().into());
        }
        match (key.as_str(), val) {
            (
                "command" | "cmd" | "CommandLine" | "commandLine" | "command_line",
                serde_json::Value::String(s),
            ) => {
                if !s.is_empty() {
                    commands.push(s.into_boxed_str());
                }
            }
            (
                "command" | "cmd" | "CommandLine" | "commandLine" | "command_line",
                serde_json::Value::Array(items),
            ) => {
                extract_command_array(items, commands, extra_texts, depth + 1)?;
            }
            (
                "file_path" | "path" | "target_file" | "filePath" | "TargetFile" | "AbsolutePath"
                | "Path" | "notebook_path" | "DirectoryPath" | "SearchPath",
                serde_json::Value::String(s),
            ) => {
                if !s.is_empty() {
                    paths.push(s.into_boxed_str());
                }
            }
            ("paths" | "files" | "TargetFiles", serde_json::Value::Array(items)) => {
                for item in items {
                    match item {
                        serde_json::Value::String(s) if !s.is_empty() => {
                            paths.push(s.into_boxed_str());
                        }
                        serde_json::Value::Object(obj) => {
                            extract_tool_args_map(obj, commands, paths, extra_texts, depth + 1)?;
                        }
                        other => collect_nested_strings(&other, extra_texts, depth + 1)?,
                    }
                }
            }
            (_, other) => collect_nested_strings(&other, extra_texts, depth + 1)?,
        }
    }
    Ok(())
}

fn collect_nested_strings(
    val: &serde_json::Value,
    out: &mut Vec<Box<str>>,
    depth: usize,
) -> Result<(), DomainError> {
    if depth > MAX_NESTED_STRING_DEPTH {
        return Err(depth_exceeded_error());
    }
    match val {
        serde_json::Value::String(s) if !s.is_empty() => out.push(s.as_str().into()),
        serde_json::Value::Array(items) => {
            for item in items {
                collect_nested_strings(item, out, depth + 1)?;
            }
        }
        serde_json::Value::Object(map) => {
            for (k, v) in map {
                if !k.is_empty() {
                    out.push(k.as_str().into());
                }
                collect_nested_strings(v, out, depth + 1)?;
            }
        }
        _ => {}
    }
    Ok(())
}
