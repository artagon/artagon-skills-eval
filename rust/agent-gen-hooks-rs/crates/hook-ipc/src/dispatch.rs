use std::ffi::OsString;
use std::io::{self, Write};
use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::mpsc;
use std::time::{Duration, Instant};

use hook_policy::{
    ClaudeHookEvent, DomainError, ExitCode as PolicyExitCode, HookTargetId, ReasonCode, RuleId,
    TerminalSafe, encode_claude_ask, is_fail_closed_supported,
};
use serde_json::value::RawValue;
use signal_hook::consts::{SIGINT, SIGPIPE, SIGTERM};
use signal_hook::iterator::Signals;

use crate::fs::io_error;
#[cfg(feature = "client-http")]
use crate::fs::server_error;
use crate::{
    FrameRequest, FrameResponse, WireVerdict, connect_authenticated, default_socket, read_bounded,
    socket_path,
};

const DEFAULT_DEADLINE_MS: u64 = 2000;
const MAX_DEADLINE_MS: u64 = 29_999;
const DENY: &str = "dispatch_fail_closed: Hook dispatch could not complete safely";

#[derive(Default)]
struct Options {
    socket: Option<PathBuf>,
    rule: Option<RuleId>,
    event: Option<String>,
    harness: Option<HookTargetId>,
    deadline: Option<Duration>,
    verify_pid: bool,
    help: bool,
    version: bool,
    #[cfg(feature = "client-http")]
    https: crate::https::Options,
}

fn invalid() -> DomainError {
    DomainError::validation(
        ReasonCode::ValidationFailed,
        "Invalid hook dispatch arguments",
    )
}

fn parse(args: &[OsString]) -> Result<Options, DomainError> {
    let mut parsed = Options::default();
    let mut args = args.iter();
    while let Some(arg) = args.next() {
        let mut value = || {
            args.next()
                .filter(|next| !next.as_encoded_bytes().starts_with(b"--"))
                .ok_or_else(invalid)
        };
        match arg.to_str() {
            Some("--") => break,
            Some("--socket") if parsed.socket.is_none() => parsed.socket = Some(value()?.into()),
            Some("--rule" | "--rule-id") if parsed.rule.is_none() => {
                parsed.rule = Some(RuleId::new(value()?.to_str().ok_or_else(invalid)?)?)
            }
            Some("--event") if parsed.event.is_none() => {
                parsed.event = Some(value()?.to_str().ok_or_else(invalid)?.to_owned())
            }
            Some("--harness") if parsed.harness.is_none() => {
                let harness = value()?.to_str().ok_or_else(invalid)?;
                parsed.harness = Some(match harness {
                    "claude" => HookTargetId::Claude,
                    "codex" => HookTargetId::Codex,
                    "copilot" => HookTargetId::Copilot,
                    "antigravity" => HookTargetId::Antigravity,
                    "kimi" => HookTargetId::Kimi,
                    "grok" => HookTargetId::Grok,
                    _ => return Err(invalid()),
                });
            }
            Some("--deadline-ms") if parsed.deadline.is_none() => {
                let milliseconds = value()?
                    .to_str()
                    .and_then(|text| text.parse().ok())
                    .filter(|ms| (1..=MAX_DEADLINE_MS).contains(ms))
                    .ok_or_else(invalid)?;
                parsed.deadline = Some(Duration::from_millis(milliseconds));
            }
            Some("--fail-closed") => {}
            Some("--verify-server-pid") => parsed.verify_pid = true,
            Some("--help" | "-h") => parsed.help = true,
            Some("--version" | "-V") => parsed.version = true,
            #[cfg(feature = "client-http")]
            Some("--https") if parsed.https.url.is_none() => {
                parsed.https.url = Some(value()?.to_str().ok_or_else(invalid)?.to_owned())
            }
            #[cfg(feature = "client-http")]
            Some("--ca-cert") if parsed.https.ca_cert.is_none() => {
                parsed.https.ca_cert = Some(value()?.into())
            }
            #[cfg(feature = "client-http")]
            Some("--token-env") if parsed.https.token_env.is_none() => {
                parsed.https.token_env = Some(value()?.to_str().ok_or_else(invalid)?.to_owned())
            }
            _ => return Err(invalid()),
        }
    }
    Ok(parsed)
}

fn diagnostic(message: &str) {
    let _ = writeln!(io::stderr(), "{}", TerminalSafe::new(message));
}

fn abort(fail_closed: bool) -> ! {
    if fail_closed {
        diagnostic(DENY);
        std::process::exit(2);
    }
    diagnostic("hook_server_error: Hook dispatch interrupted or timed out");
    std::process::exit(5);
}

struct Watchdog {
    _stop: mpsc::Sender<()>,
    signals: signal_hook::iterator::Handle,
}

impl Watchdog {
    fn start(deadline: Instant, fail_closed: bool) -> Result<Self, DomainError> {
        let mut signals = Signals::new([SIGINT, SIGTERM, SIGPIPE])
            .map_err(|_| io_error("Cannot register hook dispatch signal handlers"))?;
        let handle = signals.handle();
        std::thread::Builder::new()
            .name("hook-signal".into())
            .spawn(move || {
                if signals.forever().next().is_some() {
                    abort(fail_closed);
                }
            })
            .map_err(|_| io_error("Cannot start hook dispatch signal handler"))?;
        let (stop, receive) = mpsc::channel();
        if std::thread::Builder::new()
            .name("hook-deadline".into())
            .spawn(move || {
                if receive.recv_timeout(deadline.saturating_duration_since(Instant::now()))
                    == Err(mpsc::RecvTimeoutError::Timeout)
                {
                    abort(fail_closed);
                }
            })
            .is_err()
        {
            handle.close();
            return Err(io_error("Cannot start hook dispatch deadline"));
        }
        Ok(Self {
            _stop: stop,
            signals: handle,
        })
    }
}

impl Drop for Watchdog {
    fn drop(&mut self) {
        self.signals.close();
    }
}

fn run(args: &[OsString], fail_closed: bool, started: Instant) -> Result<u8, DomainError> {
    let options = parse(args)?;
    if options.help {
        const USAGE: &str = "Usage: agent-gen-hook-dispatch --rule-id ID --event EVENT [--harness claude] [--socket PATH] [--fail-closed] [--deadline-ms N] [--verify-server-pid]";
        output(USAGE.as_bytes())?;
        #[cfg(feature = "client-http")]
        output(b"HTTPS alternative: --https URL --ca-cert PATH [--token-env NAME]")?;
        return Ok(0);
    }
    if options.version {
        output(concat!("agent-gen-hook-dispatch ", env!("CARGO_PKG_VERSION")).as_bytes())?;
        return Ok(0);
    }
    let rule = options.rule.ok_or_else(invalid)?;
    let event = options
        .event
        .as_deref()
        .filter(|text| {
            !text.is_empty()
                && text.len() <= 64
                && text.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
        })
        .ok_or_else(invalid)?;
    let harness = options.harness.unwrap_or(HookTargetId::Claude);
    let claude = if harness == HookTargetId::Claude {
        Some(ClaudeHookEvent::from_wire_name(event)?)
    } else {
        None
    };
    if fail_closed && !claude.is_some_and(is_fail_closed_supported) {
        return Err(DomainError::policy(
            ReasonCode::FailClosedUnsupported,
            "Fail-closed requires a supported Claude event",
        ));
    }
    let deadline = started
        + options
            .deadline
            .unwrap_or(Duration::from_millis(DEFAULT_DEADLINE_MS));
    let _watchdog = Watchdog::start(deadline, fail_closed)?;
    #[cfg(feature = "client-http")]
    if options.https.enabled() {
        if options.socket.is_some() || options.verify_pid {
            return Err(invalid());
        }
        let event = claude.ok_or_else(invalid)?;
        let bytes = read_bounded(io::stdin().lock(), crate::MAX_PAYLOAD_BYTES)?;
        return crate::https::dispatch(&options.https, &rule, event, &bytes, deadline);
    }
    let path = match options.socket.as_deref() {
        Some(path) => socket_path(path)?,
        None => default_socket()?,
    };
    let bytes = read_bounded(io::stdin().lock(), crate::MAX_PAYLOAD_BYTES)?;
    let bytes = encode_uds_frame(harness, event, rule, &bytes)?;
    let stream = connect_authenticated(&path, options.verify_pid, deadline)?;
    let response = crate::socket::exchange(stream, &bytes, deadline)?;
    match FrameResponse::decode(&response)?.result {
        WireVerdict::Allow => Ok(0),
        WireVerdict::Ask { reason } => {
            if let Some(event) = claude {
                output(encode_claude_ask(event, &reason)?.as_bytes())?;
                Ok(0)
            } else {
                diagnostic(
                    "policy_block: Hook policy requires confirmation; blocking conservatively",
                );
                Ok(2)
            }
        }
        WireVerdict::Block { reason: _ } => {
            diagnostic("policy_block: Hook policy blocked the request");
            Ok(2)
        }
        WireVerdict::Error { reason_code } => Err(DomainError::io_config(
            reason_code,
            "Hook server could not evaluate the request",
        )),
    }
}

fn encode_uds_frame(
    harness: HookTargetId,
    event: &str,
    rule: RuleId,
    raw_payload: &[u8],
) -> Result<Vec<u8>, DomainError> {
    if raw_payload.len() > crate::MAX_PAYLOAD_BYTES {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Hook payload exceeds size limit",
        ));
    }
    let value: serde_json::Value = serde_json::from_slice(raw_payload).map_err(|_| {
        DomainError::validation(ReasonCode::SchemaParseError, "Malformed hook payload")
    })?;
    if !value.is_object() {
        return Err(invalid());
    }
    let compact = value.to_string();
    if compact.len() > crate::MAX_PAYLOAD_BYTES {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Hook payload exceeds size limit",
        ));
    }
    let payload = RawValue::from_string(compact)
        .map_err(|_| DomainError::internal("Cannot encode hook payload"))?;
    let frame = FrameRequest::new(harness, event, rule, &payload);
    let mut bytes = serde_json::to_vec(&frame)
        .map_err(|_| DomainError::internal("Cannot encode hook request"))?;
    if bytes.len() > crate::MAX_FRAME_BYTES {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Hook request exceeds frame limit",
        ));
    }
    bytes.push(b'\n');
    Ok(bytes)
}

pub(crate) fn output(bytes: &[u8]) -> Result<(), DomainError> {
    let mut out = io::stdout().lock();
    out.write_all(bytes)
        .and_then(|()| out.write_all(b"\n"))
        .and_then(|()| out.flush())
        .map_err(|_| io_error("Cannot write hook verdict"))
}

#[cfg(feature = "client-http")]
pub(crate) fn http_verdict(event: ClaudeHookEvent, bytes: &[u8]) -> Result<u8, DomainError> {
    let value: serde_json::Value =
        serde_json::from_slice(bytes).map_err(|_| server_error("Invalid HTTPS hook verdict"))?;
    let object = value
        .as_object()
        .ok_or_else(|| server_error("Invalid HTTPS hook verdict"))?;
    if object.is_empty() {
        return Ok(0);
    }
    let detail = &value["hookSpecificOutput"];
    let decision = match event {
        ClaudeHookEvent::PreToolUse if detail["hookEventName"] == event.wire_name() => {
            detail["permissionDecision"].as_str()
        }
        ClaudeHookEvent::PermissionRequest if detail["hookEventName"] == event.wire_name() => {
            detail["decision"]["behavior"].as_str()
        }
        ClaudeHookEvent::Stop
        | ClaudeHookEvent::SubagentStop
        | ClaudeHookEvent::UserPromptSubmit => value["decision"].as_str(),
        _ if value["continue"] == false => Some("block"),
        _ => None,
    };
    match decision {
        Some("deny" | "block") => {
            diagnostic("policy_block: Hook policy blocked the request");
            Ok(2)
        }
        Some("ask") => {
            let reason = detail["permissionDecisionReason"]
                .as_str()
                .ok_or_else(|| server_error("Invalid HTTPS hook verdict"))?;
            let message: serde_json::Value =
                serde_json::from_str(&encode_claude_ask(event, reason)?)
                    .map_err(|_| server_error("Cannot encode hook verdict"))?;
            output(&hook_policy::to_terminal_safe_json_vec(&message)?)?;
            Ok(0)
        }
        _ => Err(server_error("Invalid HTTPS hook verdict")),
    }
}

/// CLI boundary shared by the micro-binary and the management binary's raw-argv fast path.
pub fn dispatch_main(args: impl IntoIterator<Item = OsString>) -> ExitCode {
    let started = Instant::now();
    let args: Vec<_> = args.into_iter().collect();
    let fail_closed = args
        .iter()
        .take_while(|arg| *arg != "--")
        .any(|arg| arg == "--fail-closed");
    std::panic::set_hook(Box::new(|_| {}));
    guarded(fail_closed, || run(&args, fail_closed, started))
}

fn guarded(
    fail_closed: bool,
    run: impl FnOnce() -> Result<u8, DomainError> + std::panic::UnwindSafe,
) -> ExitCode {
    let outcome = std::panic::catch_unwind(run)
        .unwrap_or_else(|_| Err(DomainError::internal("Hook dispatch panicked")));
    match outcome {
        Ok(code) => ExitCode::from(code),
        Err(error) if error.reason_code() == ReasonCode::FailClosedUnsupported => {
            diagnostic(&format!("{}: {}", error.reason_code(), error.message()));
            ExitCode::from(error.exit_code().as_u8())
        }
        Err(error) if !fail_closed => {
            diagnostic(&format!("{}: {}", error.reason_code(), error.message()));
            // Exit code 2 signals an explicit policy block (or --fail-closed denial)
            // to hook harnesses; remap non-fail-closed Validation errors to IoConfig (5)
            // so parse/input errors never hard-block while server-down/timeout errors allow.
            let code = match error.exit_code() {
                PolicyExitCode::Validation => PolicyExitCode::IoConfig.as_u8(),
                other => other.as_u8(),
            };
            ExitCode::from(code)
        }
        Err(_) => {
            diagnostic(DENY);
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    use std::ffi::OsString;

    fn args(items: &[&str]) -> Vec<OsString> {
        items.iter().map(OsString::from).collect()
    }

    #[test]
    fn accepts_python_fast_server_flags_with_rule_and_rule_id_aliases() {
        for flag in ["--rule", "--rule-id"] {
            let parsed = super::parse(&args(&[
                flag,
                "security-guards-r0",
                "--event",
                "PreToolUse",
                "--deadline-ms",
                "4750",
                "--fail-closed",
                "--harness",
                "codex",
            ]))
            .expect("Python --fast-server argv must parse");
            assert_eq!(
                parsed.rule.as_ref().map(hook_policy::RuleId::as_str),
                Some("security-guards-r0")
            );
            assert_eq!(parsed.event.as_deref(), Some("PreToolUse"));
            assert_eq!(parsed.harness, Some(hook_policy::HookTargetId::Codex));
        }
        assert!(super::parse(&args(&["--rule", "a-r0", "--rule-id", "b-r0"])).is_err());
    }

    #[test]
    fn fail_closed_panic_is_exit_two() {
        assert_eq!(
            super::guarded(true, || std::panic::resume_unwind(Box::new(
                "synthetic panic"
            ))),
            std::process::ExitCode::from(2),
        );
    }

    #[test]
    fn non_fail_closed_validation_error_remaps_to_exit_five() {
        assert_eq!(
            super::guarded(false, || Err(super::invalid())),
            std::process::ExitCode::from(5),
        );
        assert_eq!(
            super::guarded(true, || Err(super::invalid())),
            std::process::ExitCode::from(2),
        );
        // Genuine policy block still exits 2 even when --fail-closed is not set.
        assert_eq!(
            super::guarded(false, || Ok(2)),
            std::process::ExitCode::from(2),
        );
    }

    #[test]
    fn fail_closed_unsupported_preserves_exit_three_for_non_claude_harnesses() {
        for (harness, event) in [
            ("codex", "PreToolUse"),
            ("copilot", "preToolUse"),
            ("antigravity", "PreToolUse"),
            ("kimi", "PreToolUse"),
            ("grok", "PreToolUse"),
            ("claude", "SessionStart"),
        ] {
            let exit = super::dispatch_main(args(&[
                "--harness",
                harness,
                "--rule-id",
                "fixture-r0",
                "--event",
                event,
                "--fail-closed",
            ]));
            assert_eq!(
                exit,
                std::process::ExitCode::from(3),
                "--fail-closed on {harness}/{event} must preserve FailClosedUnsupported exit 3"
            );
        }
    }

    #[test]
    fn uds_frame_encoding_accepts_exact_max_payload_bytes_and_rejects_plus_one() {
        let prefix = br#"{"prompt":""#;
        let suffix = br#""}"#;
        let fill_len = crate::MAX_PAYLOAD_BYTES - prefix.len() - suffix.len();
        let mut exact = Vec::with_capacity(crate::MAX_PAYLOAD_BYTES);
        exact.extend_from_slice(prefix);
        exact.resize(prefix.len() + fill_len, b'a');
        exact.extend_from_slice(suffix);
        assert_eq!(exact.len(), crate::MAX_PAYLOAD_BYTES);

        let rule = hook_policy::RuleId::new("fixture-r0").expect("valid rule id");
        let encoded = super::encode_uds_frame(
            hook_policy::HookTargetId::Claude,
            "PreToolUse",
            rule.clone(),
            &exact,
        )
        .expect("exact MAX_PAYLOAD_BYTES raw payload must encode within MAX_FRAME_BYTES");
        assert!(encoded.ends_with(b"\n"));
        let line = &encoded[..encoded.len() - 1];
        assert!(line.len() > crate::MAX_PAYLOAD_BYTES);
        assert!(line.len() <= crate::MAX_FRAME_BYTES);
        let decoded = crate::FrameRequest::decode(line).expect("encoded frame must decode");
        assert_eq!(decoded.payload.get().len(), crate::MAX_PAYLOAD_BYTES);

        let mut oversize = Vec::with_capacity(crate::MAX_PAYLOAD_BYTES + 1);
        oversize.extend_from_slice(prefix);
        oversize.resize(prefix.len() + fill_len + 1, b'a');
        oversize.extend_from_slice(suffix);
        assert_eq!(oversize.len(), crate::MAX_PAYLOAD_BYTES + 1);
        let err = super::encode_uds_frame(
            hook_policy::HookTargetId::Claude,
            "PreToolUse",
            rule,
            &oversize,
        )
        .expect_err("MAX_PAYLOAD_BYTES + 1 raw payload must be rejected");
        assert_eq!(err.reason_code(), hook_policy::ReasonCode::ValidationFailed);
    }
}
