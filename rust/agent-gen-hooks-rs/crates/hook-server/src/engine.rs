use std::sync::Arc;
use std::time::{Duration, Instant};

use hook_ipc::{FrameRequest, FrameResponse, WireVerdict};
use hook_policy::{
    ClaudeHookEvent, CompiledPolicyRule, DomainError, HookPolicyEvaluator, HookTargetId,
    HookVerdict, ParsedHookPayload, ReasonCode, RuleId, verify_event_matches,
    warm_credential_scanner,
};
use tokio::sync::Semaphore;

use crate::telemetry::Telemetry;

pub(crate) const MAX_ACTIVE_CONNS: usize = 128;
const MAX_EVAL_CONCURRENCY: usize = 64;
pub(crate) const REQUEST_TIMEOUT: Duration = Duration::from_millis(250);
pub(crate) const FAILURE_REASON: &str = "Hook policy could not evaluate the request safely";

pub(crate) struct Engine {
    evaluator: HookPolicyEvaluator,
    permits: Semaphore,
    telemetry: Telemetry,
    #[cfg(test)]
    pub(crate) panic_evaluator: std::sync::atomic::AtomicBool,
}

#[derive(Clone, Copy)]
pub(crate) struct Route<'a> {
    pub(crate) rule: &'a CompiledPolicyRule,
    pub(crate) harness: HookTargetId,
    pub(crate) event: &'a str,
}

impl Engine {
    pub(crate) fn new(evaluator: HookPolicyEvaluator, telemetry: Telemetry) -> Arc<Self> {
        warm_credential_scanner();
        Arc::new(Self {
            evaluator,
            permits: Semaphore::new(MAX_EVAL_CONCURRENCY),
            telemetry,
            #[cfg(test)]
            panic_evaluator: std::sync::atomic::AtomicBool::new(false),
        })
    }

    pub(crate) fn route<'a>(
        &'a self,
        harness: HookTargetId,
        event: &'a str,
        id: &RuleId,
    ) -> Option<Route<'a>> {
        let rule = if harness == HookTargetId::Claude {
            self.evaluator
                .resolve_claude_route(ClaudeHookEvent::from_wire_name(event).ok()?, id)?
        } else {
            self.evaluator.get_rule(id)?
        };
        if rule
            .wire_events
            .get(&harness)
            .is_none_or(|wire| wire.as_ref() != event)
        {
            return None;
        }
        Some(Route {
            rule,
            harness,
            event,
        })
    }

    pub(crate) async fn permit(&self) -> Result<tokio::sync::SemaphorePermit<'_>, DomainError> {
        tokio::time::timeout(REQUEST_TIMEOUT, self.permits.acquire())
            .await
            .ok()
            .and_then(Result::ok)
            .ok_or_else(|| server_error("Hook evaluation capacity exhausted"))
    }

    pub(crate) fn evaluate(
        &self,
        route: Route<'_>,
        bytes: &[u8],
    ) -> Result<HookVerdict, DomainError> {
        #[cfg(test)]
        let force_panic = self
            .panic_evaluator
            .load(std::sync::atomic::Ordering::Relaxed);
        std::panic::catch_unwind(|| {
            #[cfg(test)]
            if force_panic {
                std::panic::resume_unwind(Box::new("synthetic evaluator panic"));
            }
            // Reject a non-string wire event instead of treating it as absent.
            let object: serde_json::Map<String, serde_json::Value> = serde_json::from_slice(bytes)
                .map_err(|_| {
                    DomainError::validation(
                        ReasonCode::SchemaParseError,
                        "Invalid hook payload object",
                    )
                })?;
            if let Some(event) = object.get("hook_event_name")
                && event.as_str().is_none()
            {
                return Err(DomainError::validation(
                    ReasonCode::ValidationFailed,
                    "Invalid hook payload event",
                ));
            }
            if let Some(event) = object.get("hookEventName")
                && !event.is_null()
                && event.as_str().is_none()
            {
                return Err(DomainError::validation(
                    ReasonCode::ValidationFailed,
                    "Invalid hook payload event",
                ));
            }
            let payload = ParsedHookPayload::from_json_bytes_for_harness(route.harness, bytes)?;
            if route.harness == HookTargetId::Claude {
                verify_event_matches(
                    ClaudeHookEvent::from_wire_name(route.event)?,
                    payload.hook_event_name(),
                )?;
            } else if payload
                .hook_event_name()
                .is_some_and(|event| event != route.event)
            {
                return Err(DomainError::validation(
                    ReasonCode::ValidationFailed,
                    "Hook payload event mismatch",
                ));
            }
            payload.with_eval_input(|input| route.rule.try_evaluate(&input))
        })
        .unwrap_or_else(|_| Err(DomainError::internal("Hook evaluator panicked")))
    }

    pub(crate) fn record(
        &self,
        route: Route<'_>,
        started: Instant,
        result: &Result<HookVerdict, DomainError>,
    ) {
        self.telemetry.record(route, started.elapsed(), result);
    }

    pub(crate) async fn frame(&self, bytes: &[u8]) -> FrameResponse {
        let started = Instant::now();
        let request = match FrameRequest::decode(bytes) {
            Ok(request) => request,
            Err(error) => {
                return FrameResponse::new(WireVerdict::Error {
                    reason_code: error.reason_code(),
                });
            }
        };
        let Some(route) = self.route(request.harness, request.event, &request.rule) else {
            return FrameResponse::new(WireVerdict::Error {
                reason_code: ReasonCode::ValidationFailed,
            });
        };
        let result = match self.permit().await {
            Ok(_permit) => self.evaluate(route, request.payload.get().as_bytes()),
            Err(error) => Err(error),
        };
        self.record(route, started, &result);
        let verdict = match result {
            Ok(verdict) => verdict.into(),
            Err(_) if route.rule.fail_closed => WireVerdict::Block {
                reason: FAILURE_REASON.into(),
            },
            Err(error) => WireVerdict::Error {
                reason_code: error.reason_code(),
            },
        };
        FrameResponse::new(verdict)
    }
}

pub(crate) fn server_error(message: &'static str) -> DomainError {
    DomainError::io_config(ReasonCode::HookServerError, message)
}

pub(crate) fn io_error(message: &'static str) -> DomainError {
    DomainError::io_config(ReasonCode::IoConfigError, message)
}

pub(crate) async fn shutdown_signal() -> Result<(), DomainError> {
    use tokio::signal::unix::{SignalKind, signal};
    let mut interrupt =
        signal(SignalKind::interrupt()).map_err(|_| io_error("Cannot watch SIGINT"))?;
    let mut terminate =
        signal(SignalKind::terminate()).map_err(|_| io_error("Cannot watch SIGTERM"))?;
    tokio::select! {
        _ = interrupt.recv() => Err(DomainError::interrupted("Hook server interrupted")),
        _ = terminate.recv() => Ok(()),
    }
}

pub(crate) async fn drain(tasks: &mut tokio::task::JoinSet<()>) {
    if tokio::time::timeout(Duration::from_secs(2), async {
        while tasks.join_next().await.is_some() {}
    })
    .await
    .is_err()
    {
        tasks.shutdown().await;
    }
}
