use hook_policy::{DomainError, HookTargetId, HookVerdict, ReasonCode, RuleId};
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;

const WIRE_VERSION: u8 = 1;

/// One versioned UDS or stdio request. The enclosing NDJSON line is size bounded.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FrameRequest<'a> {
    version: u8,
    pub harness: HookTargetId,
    pub event: &'a str,
    pub rule: RuleId,
    #[serde(borrow)]
    pub payload: &'a RawValue,
}

impl<'a> FrameRequest<'a> {
    pub fn new(harness: HookTargetId, event: &'a str, rule: RuleId, payload: &'a RawValue) -> Self {
        Self {
            version: WIRE_VERSION,
            harness,
            event,
            rule,
            payload,
        }
    }

    pub fn decode(bytes: &'a [u8]) -> Result<Self, DomainError> {
        let request: Self = decode(bytes)?;
        check_version(request.version)?;
        if request.payload.get().len() > crate::MAX_PAYLOAD_BYTES {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Hook payload exceeds size limit",
            ));
        }
        Ok(request)
    }
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "verdict", rename_all = "snake_case", deny_unknown_fields)]
pub enum WireVerdict {
    Allow,
    Ask { reason: Box<str> },
    Block { reason: Box<str> },
    Error { reason_code: ReasonCode },
}

impl From<HookVerdict> for WireVerdict {
    fn from(verdict: HookVerdict) -> Self {
        match verdict {
            HookVerdict::Allow => Self::Allow,
            HookVerdict::Ask { reason } => Self::Ask { reason },
            HookVerdict::Block { reason } => Self::Block { reason },
        }
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FrameResponse {
    version: u8,
    pub result: WireVerdict,
}

impl FrameResponse {
    pub fn new(result: WireVerdict) -> Self {
        Self {
            version: WIRE_VERSION,
            result,
        }
    }

    pub fn decode(bytes: &[u8]) -> Result<Self, DomainError> {
        let response: Self = decode(bytes)?;
        check_version(response.version)?;
        Ok(response)
    }
}

fn decode<'a, T: Deserialize<'a>>(bytes: &'a [u8]) -> Result<T, DomainError> {
    if bytes.len() > crate::MAX_FRAME_BYTES {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Hook frame exceeds size limit",
        ));
    }
    serde_json::from_slice(bytes)
        .map_err(|_| DomainError::validation(ReasonCode::SchemaParseError, "Malformed hook frame"))
}

fn check_version(version: u8) -> Result<(), DomainError> {
    if version == WIRE_VERSION {
        Ok(())
    } else {
        Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Unsupported hook frame version",
        ))
    }
}
