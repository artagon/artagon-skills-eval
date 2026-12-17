use std::borrow::Cow;
use std::collections::BTreeMap;
use std::fmt;

use serde::{Deserialize, Serialize};

/// Unified normative CLI exit codes separating validation, policy, safety, trust, and drift.
///
/// Note: For `hooks dispatch --fail-closed`, exit code `2` doubles as the Claude Code
/// native hook block signal (`R2-MED-02`). In non-fail-closed `agent-gen-hook-dispatch`
/// mode, `ExitCode::Validation` (`2`) is remapped to `ExitCode::IoConfig` (`5`) at the
/// dispatch boundary so internal/validation errors never accidentally hard-block.
#[repr(u8)]
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum ExitCode {
    Ok = 0,
    Validation = 2,
    Policy = 3,
    PathSafety = 4,
    IoConfig = 5,
    TrustDenied = 6,
    Drift = 10,
    Internal = 70,
    Interrupted = 130,
}

impl ExitCode {
    #[must_use]
    pub const fn as_u8(self) -> u8 {
        self as u8
    }

    #[must_use]
    pub const fn as_i32(self) -> i32 {
        self as i32
    }
}

/// Non-zero failure exit codes guaranteed never to represent `ExitCode::Ok`.
#[repr(u8)]
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum FailureExitCode {
    Validation = 2,
    Policy = 3,
    PathSafety = 4,
    IoConfig = 5,
    TrustDenied = 6,
    Drift = 10,
    Internal = 70,
    Interrupted = 130,
}

impl FailureExitCode {
    #[must_use]
    pub const fn as_exit_code(self) -> ExitCode {
        match self {
            Self::Validation => ExitCode::Validation,
            Self::Policy => ExitCode::Policy,
            Self::PathSafety => ExitCode::PathSafety,
            Self::IoConfig => ExitCode::IoConfig,
            Self::TrustDenied => ExitCode::TrustDenied,
            Self::Drift => ExitCode::Drift,
            Self::Internal => ExitCode::Internal,
            Self::Interrupted => ExitCode::Interrupted,
        }
    }

    #[must_use]
    pub const fn as_u8(self) -> u8 {
        self as u8
    }

    #[must_use]
    pub const fn as_i32(self) -> i32 {
        self as i32
    }
}

impl From<FailureExitCode> for ExitCode {
    fn from(code: FailureExitCode) -> Self {
        code.as_exit_code()
    }
}

impl TryFrom<ExitCode> for FailureExitCode {
    type Error = &'static str;

    fn try_from(code: ExitCode) -> Result<Self, Self::Error> {
        match code {
            ExitCode::Ok => Err("ExitCode::Ok is not a failure exit code"),
            ExitCode::Validation => Ok(Self::Validation),
            ExitCode::Policy => Ok(Self::Policy),
            ExitCode::PathSafety => Ok(Self::PathSafety),
            ExitCode::IoConfig => Ok(Self::IoConfig),
            ExitCode::TrustDenied => Ok(Self::TrustDenied),
            ExitCode::Drift => Ok(Self::Drift),
            ExitCode::Internal => Ok(Self::Internal),
            ExitCode::Interrupted => Ok(Self::Interrupted),
        }
    }
}

/// Machine-stable reason codes for `DomainError` envelopes (exact Python `v2.1.0` + hook runtime parity).
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReasonCode {
    ValidationFailed,
    SchemaParseError,
    TemplateRenderError,
    UnknownTarget,
    PolicyViolation,
    PortableHooksForbidden,
    FailClosedUnsupported,
    LossyToolFilter,
    LiteralSecretForbidden,
    HomePathLeak,
    PathSafetyViolation,
    SymlinkRejected,
    SpecialFileRejected,
    HardlinkRejected,
    PathCollision,
    IoConfigError,
    JsoncMergeUnsupported,
    TomlOwnershipError,
    CasConflict,
    OverwriteRefused,
    TrustDenied,
    DslTrustRequired,
    DslUnsupported,
    HookTrustRequired,
    StdioMcpTrustRequired,
    DriftDetected,
    HookServerError,
    PolicyBlock,
    DispatchFailClosed,
    InternalError,
    Interrupted,
}

impl ReasonCode {
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::ValidationFailed => "validation_failed",
            Self::SchemaParseError => "schema_parse_error",
            Self::TemplateRenderError => "template_render_error",
            Self::UnknownTarget => "unknown_target",
            Self::PolicyViolation => "policy_violation",
            Self::PortableHooksForbidden => "portable_hooks_forbidden",
            Self::FailClosedUnsupported => "fail_closed_unsupported",
            Self::LossyToolFilter => "lossy_tool_filter",
            Self::LiteralSecretForbidden => "literal_secret_forbidden",
            Self::HomePathLeak => "home_path_leak",
            Self::PathSafetyViolation => "path_safety_violation",
            Self::SymlinkRejected => "symlink_rejected",
            Self::SpecialFileRejected => "special_file_rejected",
            Self::HardlinkRejected => "hardlink_rejected",
            Self::PathCollision => "path_collision",
            Self::IoConfigError => "io_config_error",
            Self::JsoncMergeUnsupported => "jsonc_merge_unsupported",
            Self::TomlOwnershipError => "toml_ownership_error",
            Self::CasConflict => "cas_conflict",
            Self::OverwriteRefused => "overwrite_refused",
            Self::TrustDenied => "trust_denied",
            Self::DslTrustRequired => "dsl_trust_required",
            Self::DslUnsupported => "dsl_unsupported",
            Self::HookTrustRequired => "hook_trust_required",
            Self::StdioMcpTrustRequired => "stdio_mcp_trust_required",
            Self::DriftDetected => "drift_detected",
            Self::HookServerError => "hook_server_error",
            Self::PolicyBlock => "policy_block",
            Self::DispatchFailClosed => "dispatch_fail_closed",
            Self::InternalError => "internal_error",
            Self::Interrupted => "interrupted",
        }
    }
}

impl fmt::Display for ReasonCode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Structured opaque domain error carrying `FailureExitCode`, `ReasonCode`, static/sanitized
/// message, and deterministic non-secret structural details.
///
/// Security contract: zero `#[from]`, zero `#[source]`, and zero `source` field so foreign
/// parser/transport errors can never leak secret scalar payloads through `Error::source()`.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
#[error("{message}")]
pub struct DomainError {
    exit: FailureExitCode,
    reason: ReasonCode,
    message: Cow<'static, str>,
    details: BTreeMap<Box<str>, serde_json::Value>,
}

impl DomainError {
    #[must_use]
    pub fn new(
        exit: FailureExitCode,
        reason: ReasonCode,
        message: impl Into<Cow<'static, str>>,
    ) -> Self {
        Self {
            exit,
            reason,
            message: message.into(),
            details: BTreeMap::new(),
        }
    }

    #[must_use]
    pub fn validation(reason: ReasonCode, message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(FailureExitCode::Validation, reason, message)
    }

    #[must_use]
    pub fn policy(reason: ReasonCode, message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(FailureExitCode::Policy, reason, message)
    }

    #[must_use]
    pub fn path_safety(reason: ReasonCode, message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(FailureExitCode::PathSafety, reason, message)
    }

    #[must_use]
    pub fn io_config(reason: ReasonCode, message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(FailureExitCode::IoConfig, reason, message)
    }

    #[must_use]
    pub fn trust_denied(reason: ReasonCode, message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(FailureExitCode::TrustDenied, reason, message)
    }

    #[must_use]
    pub fn internal(message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(
            FailureExitCode::Internal,
            ReasonCode::InternalError,
            message,
        )
    }

    #[must_use]
    pub fn interrupted(message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(
            FailureExitCode::Interrupted,
            ReasonCode::Interrupted,
            message,
        )
    }

    #[must_use]
    pub fn with_detail(
        mut self,
        key: impl Into<Box<str>>,
        value: impl Into<serde_json::Value>,
    ) -> Self {
        self.details.insert(key.into(), value.into());
        self
    }

    #[must_use]
    pub const fn failure_exit_code(&self) -> FailureExitCode {
        self.exit
    }

    #[must_use]
    pub const fn exit_code(&self) -> ExitCode {
        self.exit.as_exit_code()
    }

    #[must_use]
    pub const fn reason_code(&self) -> ReasonCode {
        self.reason
    }

    #[must_use]
    pub fn message(&self) -> &str {
        &self.message
    }

    #[must_use]
    pub const fn details(&self) -> &BTreeMap<Box<str>, serde_json::Value> {
        &self.details
    }

    /// Build the closed JSON error envelope matching `DomainError.to_dict()` (plus optional `command`).
    #[must_use]
    pub fn to_error_envelope(&self, command: Option<&str>) -> serde_json::Value {
        let mut details_obj = serde_json::Map::with_capacity(self.details.len());
        for (k, v) in &self.details {
            details_obj.insert(k.to_string(), v.clone());
        }
        let mut root = serde_json::Map::with_capacity(6);
        if let Some(cmd) = command {
            root.insert(
                "command".to_owned(),
                serde_json::Value::String(cmd.to_owned()),
            );
        }
        root.insert("details".to_owned(), serde_json::Value::Object(details_obj));
        root.insert(
            "error".to_owned(),
            serde_json::Value::String(self.message.to_string()),
        );
        root.insert(
            "exit_code".to_owned(),
            serde_json::Value::Number(serde_json::Number::from(self.exit.as_u8())),
        );
        root.insert("ok".to_owned(), serde_json::Value::Bool(false));
        root.insert(
            "reason_code".to_owned(),
            serde_json::Value::String(self.reason.as_str().to_owned()),
        );
        serde_json::Value::Object(root)
    }
}
