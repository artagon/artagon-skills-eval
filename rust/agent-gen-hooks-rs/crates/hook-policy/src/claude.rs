#![deny(clippy::wildcard_enum_match_arm)]

use std::fmt;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

use crate::error::{DomainError, ReasonCode};
use crate::terminal::to_terminal_safe_json_string;

/// Active hook projection target harnesses (`domain/hooks/events.py`).
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HookTargetId {
    Claude,
    Codex,
    Copilot,
    Antigravity,
    Kimi,
    Grok,
}

impl HookTargetId {
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Claude => "claude",
            Self::Codex => "codex",
            Self::Copilot => "copilot",
            Self::Antigravity => "antigravity",
            Self::Kimi => "kimi",
            Self::Grok => "grok",
        }
    }
}

impl fmt::Display for HookTargetId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Canonical 16 cross-harness lifecycle hook events (`domain/hooks/events.py::CoreHookEvent`).
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CoreHookEvent {
    SessionStart,
    SessionEnd,
    UserPromptSubmit,
    PreToolUse,
    PermissionRequest,
    PermissionDenied,
    PostToolUse,
    PostToolUseFailure,
    SubagentStart,
    SubagentStop,
    PreCompact,
    PostCompact,
    Stop,
    Notification,
    PreInvocation,
    PostInvocation,
}

/// Remaining 16 Claude Code native hook events (`domain/hooks/events.py::ClaudeNativeHookEvent`).
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ClaudeNativeHookEvent {
    Setup,
    UserPromptExpansion,
    PostToolBatch,
    MessageDisplay,
    TaskCreated,
    TaskCompleted,
    StopFailure,
    TeammateIdle,
    InstructionsLoaded,
    ConfigChange,
    CwdChanged,
    FileChanged,
    WorktreeCreate,
    WorktreeRemove,
    Elicitation,
    ElicitationResult,
}

/// Copilot-specific 2 native lifecycle hook events (`domain/hooks/events.py::CopilotNativeHookEvent`).
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CopilotNativeHookEvent {
    AgentStop,
    ErrorOccurred,
}

/// Complete 34-event discriminated union matching `domain/hooks/events.py::HookEventRef`.
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum HookEventRef {
    Canonical { event: CoreHookEvent },
    Claude { event: ClaudeNativeHookEvent },
    Copilot { event: CopilotNativeHookEvent },
}

impl HookEventRef {
    /// Project a `HookEventRef` to its exact per-harness wire event name, if supported.
    #[must_use]
    pub const fn project_wire_name(self, target: HookTargetId) -> Option<&'static str> {
        match (self, target) {
            (Self::Canonical { event }, HookTargetId::Claude) => match event {
                CoreHookEvent::SessionStart => Some("SessionStart"),
                CoreHookEvent::SessionEnd => Some("SessionEnd"),
                CoreHookEvent::UserPromptSubmit => Some("UserPromptSubmit"),
                CoreHookEvent::PreToolUse => Some("PreToolUse"),
                CoreHookEvent::PermissionRequest => Some("PermissionRequest"),
                CoreHookEvent::PermissionDenied => Some("PermissionDenied"),
                CoreHookEvent::PostToolUse => Some("PostToolUse"),
                CoreHookEvent::PostToolUseFailure => Some("PostToolUseFailure"),
                CoreHookEvent::SubagentStart => Some("SubagentStart"),
                CoreHookEvent::SubagentStop => Some("SubagentStop"),
                CoreHookEvent::PreCompact => Some("PreCompact"),
                CoreHookEvent::PostCompact => Some("PostCompact"),
                CoreHookEvent::Stop => Some("Stop"),
                CoreHookEvent::Notification => Some("Notification"),
                CoreHookEvent::PreInvocation | CoreHookEvent::PostInvocation => None,
            },
            (Self::Claude { event }, HookTargetId::Claude) => Some(match event {
                ClaudeNativeHookEvent::Setup => "Setup",
                ClaudeNativeHookEvent::UserPromptExpansion => "UserPromptExpansion",
                ClaudeNativeHookEvent::PostToolBatch => "PostToolBatch",
                ClaudeNativeHookEvent::MessageDisplay => "MessageDisplay",
                ClaudeNativeHookEvent::TaskCreated => "TaskCreated",
                ClaudeNativeHookEvent::TaskCompleted => "TaskCompleted",
                ClaudeNativeHookEvent::StopFailure => "StopFailure",
                ClaudeNativeHookEvent::TeammateIdle => "TeammateIdle",
                ClaudeNativeHookEvent::InstructionsLoaded => "InstructionsLoaded",
                ClaudeNativeHookEvent::ConfigChange => "ConfigChange",
                ClaudeNativeHookEvent::CwdChanged => "CwdChanged",
                ClaudeNativeHookEvent::FileChanged => "FileChanged",
                ClaudeNativeHookEvent::WorktreeCreate => "WorktreeCreate",
                ClaudeNativeHookEvent::WorktreeRemove => "WorktreeRemove",
                ClaudeNativeHookEvent::Elicitation => "Elicitation",
                ClaudeNativeHookEvent::ElicitationResult => "ElicitationResult",
            }),
            (Self::Copilot { .. }, HookTargetId::Claude) => None,

            (Self::Canonical { event }, HookTargetId::Codex) => match event {
                CoreHookEvent::SessionStart => Some("SessionStart"),
                CoreHookEvent::UserPromptSubmit => Some("UserPromptSubmit"),
                CoreHookEvent::PreToolUse => Some("PreToolUse"),
                CoreHookEvent::PermissionRequest => Some("PermissionRequest"),
                CoreHookEvent::PostToolUse => Some("PostToolUse"),
                CoreHookEvent::SubagentStart => Some("SubagentStart"),
                CoreHookEvent::SubagentStop => Some("SubagentStop"),
                CoreHookEvent::PreCompact => Some("PreCompact"),
                CoreHookEvent::PostCompact => Some("PostCompact"),
                CoreHookEvent::Stop => Some("Stop"),
                CoreHookEvent::SessionEnd
                | CoreHookEvent::PermissionDenied
                | CoreHookEvent::PostToolUseFailure
                | CoreHookEvent::Notification
                | CoreHookEvent::PreInvocation
                | CoreHookEvent::PostInvocation => None,
            },
            (Self::Claude { .. } | Self::Copilot { .. }, HookTargetId::Codex) => None,

            (Self::Canonical { event }, HookTargetId::Copilot) => match event {
                CoreHookEvent::SessionStart => Some("sessionStart"),
                CoreHookEvent::SessionEnd => Some("sessionEnd"),
                CoreHookEvent::UserPromptSubmit => Some("userPromptSubmitted"),
                CoreHookEvent::PreToolUse => Some("preToolUse"),
                CoreHookEvent::PermissionRequest => Some("permissionRequest"),
                CoreHookEvent::PostToolUse => Some("postToolUse"),
                CoreHookEvent::PostToolUseFailure => Some("postToolUseFailure"),
                CoreHookEvent::SubagentStart => Some("subagentStart"),
                CoreHookEvent::SubagentStop => Some("subagentStop"),
                CoreHookEvent::PreCompact => Some("preCompact"),
                CoreHookEvent::Notification => Some("notification"),
                CoreHookEvent::PermissionDenied
                | CoreHookEvent::PostCompact
                | CoreHookEvent::Stop
                | CoreHookEvent::PreInvocation
                | CoreHookEvent::PostInvocation => None,
            },
            (Self::Copilot { event }, HookTargetId::Copilot) => Some(match event {
                CopilotNativeHookEvent::AgentStop => "agentStop",
                CopilotNativeHookEvent::ErrorOccurred => "errorOccurred",
            }),
            (Self::Claude { .. }, HookTargetId::Copilot) => None,

            (Self::Canonical { event }, HookTargetId::Antigravity) => match event {
                CoreHookEvent::SessionStart => Some("SessionStart"),
                CoreHookEvent::PreInvocation => Some("PreInvocation"),
                CoreHookEvent::PostInvocation => Some("PostInvocation"),
                CoreHookEvent::PreToolUse => Some("PreToolUse"),
                CoreHookEvent::PostToolUse => Some("PostToolUse"),
                CoreHookEvent::Stop => Some("Stop"),
                CoreHookEvent::SessionEnd
                | CoreHookEvent::UserPromptSubmit
                | CoreHookEvent::PermissionRequest
                | CoreHookEvent::PermissionDenied
                | CoreHookEvent::PostToolUseFailure
                | CoreHookEvent::SubagentStart
                | CoreHookEvent::SubagentStop
                | CoreHookEvent::PreCompact
                | CoreHookEvent::PostCompact
                | CoreHookEvent::Notification => None,
            },
            (Self::Claude { .. } | Self::Copilot { .. }, HookTargetId::Antigravity) => None,

            (Self::Canonical { event }, HookTargetId::Kimi) => match event {
                CoreHookEvent::SessionStart => Some("SessionStart"),
                CoreHookEvent::UserPromptSubmit => Some("UserPromptSubmit"),
                CoreHookEvent::PreToolUse => Some("PreToolUse"),
                CoreHookEvent::PermissionRequest => Some("PermissionRequest"),
                CoreHookEvent::PostToolUse => Some("PostToolUse"),
                CoreHookEvent::Stop => Some("Stop"),
                CoreHookEvent::SessionEnd
                | CoreHookEvent::PermissionDenied
                | CoreHookEvent::PostToolUseFailure
                | CoreHookEvent::SubagentStart
                | CoreHookEvent::SubagentStop
                | CoreHookEvent::PreCompact
                | CoreHookEvent::PostCompact
                | CoreHookEvent::Notification
                | CoreHookEvent::PreInvocation
                | CoreHookEvent::PostInvocation => None,
            },
            (Self::Claude { .. } | Self::Copilot { .. }, HookTargetId::Kimi) => None,

            (Self::Canonical { event }, HookTargetId::Grok) => match event {
                CoreHookEvent::SessionStart => Some("SessionStart"),
                CoreHookEvent::UserPromptSubmit => Some("UserPromptSubmit"),
                CoreHookEvent::PreToolUse => Some("PreToolUse"),
                CoreHookEvent::PostToolUse => Some("PostToolUse"),
                CoreHookEvent::Stop => Some("Stop"),
                CoreHookEvent::SessionEnd
                | CoreHookEvent::PermissionRequest
                | CoreHookEvent::PermissionDenied
                | CoreHookEvent::PostToolUseFailure
                | CoreHookEvent::SubagentStart
                | CoreHookEvent::SubagentStop
                | CoreHookEvent::PreCompact
                | CoreHookEvent::PostCompact
                | CoreHookEvent::Notification
                | CoreHookEvent::PreInvocation
                | CoreHookEvent::PostInvocation => None,
            },
            (Self::Claude { .. } | Self::Copilot { .. }, HookTargetId::Grok) => None,
        }
    }

    /// Convert to `ClaudeHookEvent` if supported by Claude Code (`30` of `34` events).
    #[must_use]
    pub const fn to_claude_event(self) -> Option<ClaudeHookEvent> {
        match self {
            Self::Canonical { event } => match event {
                CoreHookEvent::SessionStart => Some(ClaudeHookEvent::SessionStart),
                CoreHookEvent::SessionEnd => Some(ClaudeHookEvent::SessionEnd),
                CoreHookEvent::UserPromptSubmit => Some(ClaudeHookEvent::UserPromptSubmit),
                CoreHookEvent::PreToolUse => Some(ClaudeHookEvent::PreToolUse),
                CoreHookEvent::PermissionRequest => Some(ClaudeHookEvent::PermissionRequest),
                CoreHookEvent::PermissionDenied => Some(ClaudeHookEvent::PermissionDenied),
                CoreHookEvent::PostToolUse => Some(ClaudeHookEvent::PostToolUse),
                CoreHookEvent::PostToolUseFailure => Some(ClaudeHookEvent::PostToolUseFailure),
                CoreHookEvent::SubagentStart => Some(ClaudeHookEvent::SubagentStart),
                CoreHookEvent::SubagentStop => Some(ClaudeHookEvent::SubagentStop),
                CoreHookEvent::PreCompact => Some(ClaudeHookEvent::PreCompact),
                CoreHookEvent::PostCompact => Some(ClaudeHookEvent::PostCompact),
                CoreHookEvent::Stop => Some(ClaudeHookEvent::Stop),
                CoreHookEvent::Notification => Some(ClaudeHookEvent::Notification),
                CoreHookEvent::PreInvocation | CoreHookEvent::PostInvocation => None,
            },
            Self::Claude { event } => Some(match event {
                ClaudeNativeHookEvent::Setup => ClaudeHookEvent::Setup,
                ClaudeNativeHookEvent::UserPromptExpansion => ClaudeHookEvent::UserPromptExpansion,
                ClaudeNativeHookEvent::PostToolBatch => ClaudeHookEvent::PostToolBatch,
                ClaudeNativeHookEvent::MessageDisplay => ClaudeHookEvent::MessageDisplay,
                ClaudeNativeHookEvent::TaskCreated => ClaudeHookEvent::TaskCreated,
                ClaudeNativeHookEvent::TaskCompleted => ClaudeHookEvent::TaskCompleted,
                ClaudeNativeHookEvent::StopFailure => ClaudeHookEvent::StopFailure,
                ClaudeNativeHookEvent::TeammateIdle => ClaudeHookEvent::TeammateIdle,
                ClaudeNativeHookEvent::InstructionsLoaded => ClaudeHookEvent::InstructionsLoaded,
                ClaudeNativeHookEvent::ConfigChange => ClaudeHookEvent::ConfigChange,
                ClaudeNativeHookEvent::CwdChanged => ClaudeHookEvent::CwdChanged,
                ClaudeNativeHookEvent::FileChanged => ClaudeHookEvent::FileChanged,
                ClaudeNativeHookEvent::WorktreeCreate => ClaudeHookEvent::WorktreeCreate,
                ClaudeNativeHookEvent::WorktreeRemove => ClaudeHookEvent::WorktreeRemove,
                ClaudeNativeHookEvent::Elicitation => ClaudeHookEvent::Elicitation,
                ClaudeNativeHookEvent::ElicitationResult => ClaudeHookEvent::ElicitationResult,
            }),
            Self::Copilot { .. } => None,
        }
    }
}

/// Complete 30-event Claude Code wire hook enum (`14` core + `16` Claude-native).
///
/// Exhaustive matches are mechanically enforced via `#![deny(clippy::wildcard_enum_match_arm)]`.
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum ClaudeHookEvent {
    // 14 core events supported by Claude Code
    SessionStart,
    SessionEnd,
    UserPromptSubmit,
    PreToolUse,
    PermissionRequest,
    PermissionDenied,
    PostToolUse,
    PostToolUseFailure,
    SubagentStart,
    SubagentStop,
    PreCompact,
    PostCompact,
    Stop,
    Notification,
    // 16 Claude-native events
    Setup,
    UserPromptExpansion,
    PostToolBatch,
    MessageDisplay,
    TaskCreated,
    TaskCompleted,
    StopFailure,
    TeammateIdle,
    InstructionsLoaded,
    ConfigChange,
    CwdChanged,
    FileChanged,
    WorktreeCreate,
    WorktreeRemove,
    Elicitation,
    ElicitationResult,
}

impl ClaudeHookEvent {
    /// Complete list of all 30 Claude Code hook events in canonical order.
    pub const ALL: [Self; 30] = [
        Self::SessionStart,
        Self::SessionEnd,
        Self::UserPromptSubmit,
        Self::PreToolUse,
        Self::PermissionRequest,
        Self::PermissionDenied,
        Self::PostToolUse,
        Self::PostToolUseFailure,
        Self::SubagentStart,
        Self::SubagentStop,
        Self::PreCompact,
        Self::PostCompact,
        Self::Stop,
        Self::Notification,
        Self::Setup,
        Self::UserPromptExpansion,
        Self::PostToolBatch,
        Self::MessageDisplay,
        Self::TaskCreated,
        Self::TaskCompleted,
        Self::StopFailure,
        Self::TeammateIdle,
        Self::InstructionsLoaded,
        Self::ConfigChange,
        Self::CwdChanged,
        Self::FileChanged,
        Self::WorktreeCreate,
        Self::WorktreeRemove,
        Self::Elicitation,
        Self::ElicitationResult,
    ];

    /// Exact PascalCase wire event name used in Claude Code `hooks.json` and `/v1/claude/<ev>/<id>`.
    #[must_use]
    pub const fn wire_name(self) -> &'static str {
        match self {
            Self::SessionStart => "SessionStart",
            Self::SessionEnd => "SessionEnd",
            Self::UserPromptSubmit => "UserPromptSubmit",
            Self::PreToolUse => "PreToolUse",
            Self::PermissionRequest => "PermissionRequest",
            Self::PermissionDenied => "PermissionDenied",
            Self::PostToolUse => "PostToolUse",
            Self::PostToolUseFailure => "PostToolUseFailure",
            Self::SubagentStart => "SubagentStart",
            Self::SubagentStop => "SubagentStop",
            Self::PreCompact => "PreCompact",
            Self::PostCompact => "PostCompact",
            Self::Stop => "Stop",
            Self::Notification => "Notification",
            Self::Setup => "Setup",
            Self::UserPromptExpansion => "UserPromptExpansion",
            Self::PostToolBatch => "PostToolBatch",
            Self::MessageDisplay => "MessageDisplay",
            Self::TaskCreated => "TaskCreated",
            Self::TaskCompleted => "TaskCompleted",
            Self::StopFailure => "StopFailure",
            Self::TeammateIdle => "TeammateIdle",
            Self::InstructionsLoaded => "InstructionsLoaded",
            Self::ConfigChange => "ConfigChange",
            Self::CwdChanged => "CwdChanged",
            Self::FileChanged => "FileChanged",
            Self::WorktreeCreate => "WorktreeCreate",
            Self::WorktreeRemove => "WorktreeRemove",
            Self::Elicitation => "Elicitation",
            Self::ElicitationResult => "ElicitationResult",
        }
    }

    pub fn from_wire_name(wire: &str) -> Result<Self, DomainError> {
        match wire {
            "SessionStart" => Ok(Self::SessionStart),
            "SessionEnd" => Ok(Self::SessionEnd),
            "UserPromptSubmit" => Ok(Self::UserPromptSubmit),
            "PreToolUse" => Ok(Self::PreToolUse),
            "PermissionRequest" => Ok(Self::PermissionRequest),
            "PermissionDenied" => Ok(Self::PermissionDenied),
            "PostToolUse" => Ok(Self::PostToolUse),
            "PostToolUseFailure" => Ok(Self::PostToolUseFailure),
            "SubagentStart" => Ok(Self::SubagentStart),
            "SubagentStop" => Ok(Self::SubagentStop),
            "PreCompact" => Ok(Self::PreCompact),
            "PostCompact" => Ok(Self::PostCompact),
            "Stop" => Ok(Self::Stop),
            "Notification" => Ok(Self::Notification),
            "Setup" => Ok(Self::Setup),
            "UserPromptExpansion" => Ok(Self::UserPromptExpansion),
            "PostToolBatch" => Ok(Self::PostToolBatch),
            "MessageDisplay" => Ok(Self::MessageDisplay),
            "TaskCreated" => Ok(Self::TaskCreated),
            "TaskCompleted" => Ok(Self::TaskCompleted),
            "StopFailure" => Ok(Self::StopFailure),
            "TeammateIdle" => Ok(Self::TeammateIdle),
            "InstructionsLoaded" => Ok(Self::InstructionsLoaded),
            "ConfigChange" => Ok(Self::ConfigChange),
            "CwdChanged" => Ok(Self::CwdChanged),
            "FileChanged" => Ok(Self::FileChanged),
            "WorktreeCreate" => Ok(Self::WorktreeCreate),
            "WorktreeRemove" => Ok(Self::WorktreeRemove),
            "Elicitation" => Ok(Self::Elicitation),
            "ElicitationResult" => Ok(Self::ElicitationResult),
            _ => Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Unknown Claude Code hook wire event name",
            )),
        }
    }

    #[must_use]
    pub const fn to_event_ref(self) -> HookEventRef {
        match self {
            Self::SessionStart => HookEventRef::Canonical {
                event: CoreHookEvent::SessionStart,
            },
            Self::SessionEnd => HookEventRef::Canonical {
                event: CoreHookEvent::SessionEnd,
            },
            Self::UserPromptSubmit => HookEventRef::Canonical {
                event: CoreHookEvent::UserPromptSubmit,
            },
            Self::PreToolUse => HookEventRef::Canonical {
                event: CoreHookEvent::PreToolUse,
            },
            Self::PermissionRequest => HookEventRef::Canonical {
                event: CoreHookEvent::PermissionRequest,
            },
            Self::PermissionDenied => HookEventRef::Canonical {
                event: CoreHookEvent::PermissionDenied,
            },
            Self::PostToolUse => HookEventRef::Canonical {
                event: CoreHookEvent::PostToolUse,
            },
            Self::PostToolUseFailure => HookEventRef::Canonical {
                event: CoreHookEvent::PostToolUseFailure,
            },
            Self::SubagentStart => HookEventRef::Canonical {
                event: CoreHookEvent::SubagentStart,
            },
            Self::SubagentStop => HookEventRef::Canonical {
                event: CoreHookEvent::SubagentStop,
            },
            Self::PreCompact => HookEventRef::Canonical {
                event: CoreHookEvent::PreCompact,
            },
            Self::PostCompact => HookEventRef::Canonical {
                event: CoreHookEvent::PostCompact,
            },
            Self::Stop => HookEventRef::Canonical {
                event: CoreHookEvent::Stop,
            },
            Self::Notification => HookEventRef::Canonical {
                event: CoreHookEvent::Notification,
            },
            Self::Setup => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::Setup,
            },
            Self::UserPromptExpansion => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::UserPromptExpansion,
            },
            Self::PostToolBatch => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::PostToolBatch,
            },
            Self::MessageDisplay => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::MessageDisplay,
            },
            Self::TaskCreated => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::TaskCreated,
            },
            Self::TaskCompleted => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::TaskCompleted,
            },
            Self::StopFailure => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::StopFailure,
            },
            Self::TeammateIdle => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::TeammateIdle,
            },
            Self::InstructionsLoaded => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::InstructionsLoaded,
            },
            Self::ConfigChange => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::ConfigChange,
            },
            Self::CwdChanged => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::CwdChanged,
            },
            Self::FileChanged => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::FileChanged,
            },
            Self::WorktreeCreate => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::WorktreeCreate,
            },
            Self::WorktreeRemove => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::WorktreeRemove,
            },
            Self::Elicitation => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::Elicitation,
            },
            Self::ElicitationResult => HookEventRef::Claude {
                event: ClaudeNativeHookEvent::ElicitationResult,
            },
        }
    }
}

impl fmt::Display for ClaudeHookEvent {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.wire_name())
    }
}

impl FromStr for ClaudeHookEvent {
    type Err = DomainError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::from_wire_name(s)
    }
}

/// Returns `true` strictly for the 5 Claude Code events with verified blocking semantics
/// (`PreToolUse`, `PermissionRequest`, `UserPromptSubmit`, `Stop`, `SubagentStop`).
///
/// Observation-only events return `false` (`3/fail_closed_unsupported`).
#[must_use]
pub const fn is_fail_closed_supported(event: ClaudeHookEvent) -> bool {
    match event {
        ClaudeHookEvent::PreToolUse
        | ClaudeHookEvent::PermissionRequest
        | ClaudeHookEvent::UserPromptSubmit
        | ClaudeHookEvent::Stop
        | ClaudeHookEvent::SubagentStop => true,

        ClaudeHookEvent::SessionStart
        | ClaudeHookEvent::SessionEnd
        | ClaudeHookEvent::PermissionDenied
        | ClaudeHookEvent::PostToolUse
        | ClaudeHookEvent::PostToolUseFailure
        | ClaudeHookEvent::SubagentStart
        | ClaudeHookEvent::PreCompact
        | ClaudeHookEvent::PostCompact
        | ClaudeHookEvent::Notification
        | ClaudeHookEvent::Setup
        | ClaudeHookEvent::UserPromptExpansion
        | ClaudeHookEvent::PostToolBatch
        | ClaudeHookEvent::MessageDisplay
        | ClaudeHookEvent::TaskCreated
        | ClaudeHookEvent::TaskCompleted
        | ClaudeHookEvent::StopFailure
        | ClaudeHookEvent::TeammateIdle
        | ClaudeHookEvent::InstructionsLoaded
        | ClaudeHookEvent::ConfigChange
        | ClaudeHookEvent::CwdChanged
        | ClaudeHookEvent::FileChanged
        | ClaudeHookEvent::WorktreeCreate
        | ClaudeHookEvent::WorktreeRemove
        | ClaudeHookEvent::Elicitation
        | ClaudeHookEvent::ElicitationResult => false,
    }
}

/// Verify that an optional `hook_event_name` in a Claude Code HTTP JSON body matches the
/// `<wire_event>` segment bound in `/v1/claude/<wire_event>/<rule_id>`.
///
/// - Absent `body_event` (`None`) succeeds.
/// - Disagreement or unknown `body_event` fails closed with `ExitCode::Validation (2)`.
pub fn verify_event_matches(
    url_event: ClaudeHookEvent,
    body_event: Option<&str>,
) -> Result<(), DomainError> {
    let Some(raw_body_event) = body_event else {
        return Ok(());
    };
    let parsed = ClaudeHookEvent::from_wire_name(raw_body_event)?;
    if parsed != url_event {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Claude hook payload hook_event_name disagrees with URL route event",
        ));
    }
    Ok(())
}

#[derive(Serialize)]
struct PreToolUseEnvelope<'a> {
    #[serde(rename = "hookSpecificOutput")]
    hook_specific_output: PreToolUseSpecificOutput<'a>,
}

#[derive(Serialize)]
struct PreToolUseSpecificOutput<'a> {
    #[serde(rename = "hookEventName")]
    hook_event_name: &'static str,
    #[serde(rename = "permissionDecision")]
    permission_decision: &'static str,
    #[serde(rename = "permissionDecisionReason")]
    permission_decision_reason: &'a str,
}

#[derive(Serialize)]
struct PermissionRequestEnvelope<'a> {
    #[serde(rename = "hookSpecificOutput")]
    hook_specific_output: PermissionRequestSpecificOutput<'a>,
}

#[derive(Serialize)]
struct PermissionRequestSpecificOutput<'a> {
    #[serde(rename = "hookEventName")]
    hook_event_name: &'static str,
    decision: PermissionRequestDecision<'a>,
}

#[derive(Serialize)]
struct PermissionRequestDecision<'a> {
    behavior: &'static str,
    message: &'a str,
}

#[derive(Serialize)]
struct TopLevelBlockEnvelope<'a> {
    decision: &'static str,
    reason: &'a str,
}

#[derive(Serialize)]
struct FallbackStopEnvelope<'a> {
    #[serde(rename = "continue")]
    continue_execution: bool,
    #[serde(rename = "stopReason")]
    stop_reason: &'a str,
}

/// Encode a `HookVerdict::Block` response for any of the 30 Claude Code events using the exact
/// per-event wire schema (`rust-hooks-architecture.md` §3.2) and UTF-16 surrogate-safe JSON.
pub fn encode_claude_deny(event: ClaudeHookEvent, reason: &str) -> Result<String, DomainError> {
    match event {
        ClaudeHookEvent::PreToolUse => to_terminal_safe_json_string(&PreToolUseEnvelope {
            hook_specific_output: PreToolUseSpecificOutput {
                hook_event_name: "PreToolUse",
                permission_decision: "deny",
                permission_decision_reason: reason,
            },
        }),
        ClaudeHookEvent::PermissionRequest => {
            to_terminal_safe_json_string(&PermissionRequestEnvelope {
                hook_specific_output: PermissionRequestSpecificOutput {
                    hook_event_name: "PermissionRequest",
                    decision: PermissionRequestDecision {
                        behavior: "deny",
                        message: reason,
                    },
                },
            })
        }
        ClaudeHookEvent::UserPromptSubmit
        | ClaudeHookEvent::Stop
        | ClaudeHookEvent::SubagentStop => to_terminal_safe_json_string(&TopLevelBlockEnvelope {
            decision: "block",
            reason,
        }),
        ClaudeHookEvent::SessionStart
        | ClaudeHookEvent::SessionEnd
        | ClaudeHookEvent::PermissionDenied
        | ClaudeHookEvent::PostToolUse
        | ClaudeHookEvent::PostToolUseFailure
        | ClaudeHookEvent::SubagentStart
        | ClaudeHookEvent::PreCompact
        | ClaudeHookEvent::PostCompact
        | ClaudeHookEvent::Notification
        | ClaudeHookEvent::Setup
        | ClaudeHookEvent::UserPromptExpansion
        | ClaudeHookEvent::PostToolBatch
        | ClaudeHookEvent::MessageDisplay
        | ClaudeHookEvent::TaskCreated
        | ClaudeHookEvent::TaskCompleted
        | ClaudeHookEvent::StopFailure
        | ClaudeHookEvent::TeammateIdle
        | ClaudeHookEvent::InstructionsLoaded
        | ClaudeHookEvent::ConfigChange
        | ClaudeHookEvent::CwdChanged
        | ClaudeHookEvent::FileChanged
        | ClaudeHookEvent::WorktreeCreate
        | ClaudeHookEvent::WorktreeRemove
        | ClaudeHookEvent::Elicitation
        | ClaudeHookEvent::ElicitationResult => {
            to_terminal_safe_json_string(&FallbackStopEnvelope {
                continue_execution: false,
                stop_reason: reason,
            })
        }
    }
}

/// Encode a `HookVerdict::Ask` response for any of the 30 Claude Code events using the exact
/// per-event wire schema (`rust-hooks-architecture.md` §3.2) and UTF-16 surrogate-safe JSON.
pub fn encode_claude_ask(event: ClaudeHookEvent, reason: &str) -> Result<String, DomainError> {
    match event {
        ClaudeHookEvent::PreToolUse => to_terminal_safe_json_string(&PreToolUseEnvelope {
            hook_specific_output: PreToolUseSpecificOutput {
                hook_event_name: "PreToolUse",
                permission_decision: "ask",
                permission_decision_reason: reason,
            },
        }),
        ClaudeHookEvent::PermissionRequest => Ok("{}".to_owned()),
        ClaudeHookEvent::UserPromptSubmit
        | ClaudeHookEvent::Stop
        | ClaudeHookEvent::SubagentStop => to_terminal_safe_json_string(&TopLevelBlockEnvelope {
            decision: "block",
            reason,
        }),
        ClaudeHookEvent::SessionStart
        | ClaudeHookEvent::SessionEnd
        | ClaudeHookEvent::PermissionDenied
        | ClaudeHookEvent::PostToolUse
        | ClaudeHookEvent::PostToolUseFailure
        | ClaudeHookEvent::SubagentStart
        | ClaudeHookEvent::PreCompact
        | ClaudeHookEvent::PostCompact
        | ClaudeHookEvent::Notification
        | ClaudeHookEvent::Setup
        | ClaudeHookEvent::UserPromptExpansion
        | ClaudeHookEvent::PostToolBatch
        | ClaudeHookEvent::MessageDisplay
        | ClaudeHookEvent::TaskCreated
        | ClaudeHookEvent::TaskCompleted
        | ClaudeHookEvent::StopFailure
        | ClaudeHookEvent::TeammateIdle
        | ClaudeHookEvent::InstructionsLoaded
        | ClaudeHookEvent::ConfigChange
        | ClaudeHookEvent::CwdChanged
        | ClaudeHookEvent::FileChanged
        | ClaudeHookEvent::WorktreeCreate
        | ClaudeHookEvent::WorktreeRemove
        | ClaudeHookEvent::Elicitation
        | ClaudeHookEvent::ElicitationResult => Ok("{}".to_owned()),
    }
}
