#![forbid(unsafe_code)]
#![allow(clippy::unwrap_used)]

use std::fs::{self, DirBuilder};
use std::io::{BufRead, BufReader, ErrorKind, Write};
use std::os::unix::fs::{DirBuilderExt, PermissionsExt, symlink};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use hook_ipc::{
    BoundSocket, MAX_FRAME_BYTES, MAX_PAYLOAD_BYTES, PeerCred, ReadRoot, connect_authenticated,
    socket_path,
};
use hook_policy::{ExitCode, ReasonCode};

static SEQUENCE: AtomicU64 = AtomicU64::new(0);

struct Temp(PathBuf);

impl Temp {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "i{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        DirBuilder::new().mode(0o700).create(&path).unwrap();
        Self(path)
    }
}

impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn socket(root: &Temp) -> hook_policy::UnixSocketPath {
    socket_path(&root.0.join("h.sock")).unwrap()
}

fn accept_bounded(
    listener: &UnixListener,
    child: &mut Child,
    timeout: Duration,
) -> Result<UnixStream, String> {
    listener.set_nonblocking(true).unwrap();
    let deadline = Instant::now() + timeout;
    loop {
        match listener.accept() {
            Ok((stream, _)) => {
                stream.set_nonblocking(false).unwrap();
                return Ok(stream);
            }
            Err(err) if err.kind() == ErrorKind::WouldBlock => {
                if let Some(status) = child.try_wait().unwrap() {
                    return Err(format!("child exited before connecting: {status}"));
                }
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(format!(
                        "timed out after {timeout:?} waiting for connection"
                    ));
                }
                std::thread::sleep(Duration::from_millis(10));
            }
            Err(err) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("accept failed: {err}"));
            }
        }
    }
}

#[test]
fn accept_bounded_detects_early_child_exit_without_hanging() {
    let root = Temp::new();
    let path = socket(&root);
    let bound = BoundSocket::bind(&path, false).unwrap();
    let mut early = Command::new(env!("CARGO_BIN_EXE_agent-gen-hook-dispatch"))
        .args(["--unknown-flag"])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let started = Instant::now();
    let err = accept_bounded(bound.listener(), &mut early, Duration::from_secs(5)).unwrap_err();
    assert!(err.contains("child exited before connecting"), "{err}");
    assert!(started.elapsed() < Duration::from_secs(2));
}

#[test]
fn bound_socket_authentication_live_lock_and_stale_socket() {
    let root = Temp::new();
    let path = socket(&root);
    let stale = std::os::unix::net::UnixListener::bind(path.as_path()).unwrap();
    drop(stale);
    let bound = BoundSocket::bind(&path, false).unwrap();
    let contended = BoundSocket::bind(&path, false).err().unwrap();
    assert_eq!(contended.exit_code(), ExitCode::IoConfig);
    assert_eq!(
        fs::metadata(path.as_path()).unwrap().permissions().mode() & 0o777,
        0o600
    );
    let client =
        connect_authenticated(&path, true, Instant::now() + Duration::from_secs(1)).unwrap();
    let (peer, _) = bound.listener().accept().unwrap();
    assert_eq!(
        PeerCred::from_stream(&client).unwrap().pid as u32,
        std::process::id()
    );
    assert_eq!(
        PeerCred::from_stream(&peer).unwrap().uid,
        rustix::process::geteuid().as_raw()
    );
    fs::write(root.0.join("h.meta"), br#"{"pid":1,"start_token":1}"#).unwrap();
    assert_eq!(
        connect_authenticated(&path, true, Instant::now() + Duration::from_secs(1))
            .unwrap_err()
            .exit_code(),
        ExitCode::PathSafety
    );
    drop(bound);
    assert!(!path.as_path().exists());
    assert!(root.0.join("h.lock").is_file());
}

#[test]
fn socket_rejects_symlink_public_parent_and_regular_file() {
    let root = Temp::new();
    let directory = root.0.join("direct");
    DirBuilder::new().mode(0o700).create(&directory).unwrap();
    let alias = root.0.join("alias");
    symlink(&directory, &alias).unwrap();
    assert_eq!(
        ReadRoot::open(&alias, true).unwrap_err().reason_code(),
        ReasonCode::SymlinkRejected
    );
    let path = socket(&root);
    fs::write(path.as_path(), b"keep").unwrap();
    assert_eq!(
        BoundSocket::bind(&path, false).err().unwrap().exit_code(),
        ExitCode::PathSafety
    );
    assert_eq!(fs::read(path.as_path()).unwrap(), b"keep");
    fs::remove_file(path.as_path()).unwrap();
    symlink(&directory, path.as_path()).unwrap();
    assert_eq!(
        BoundSocket::bind(&path, false).err().unwrap().reason_code(),
        ReasonCode::SymlinkRejected
    );
    fs::set_permissions(&directory, fs::Permissions::from_mode(0o755)).unwrap();
    assert_eq!(
        ReadRoot::open(&directory, true).unwrap_err().exit_code(),
        ExitCode::PathSafety
    );
}

fn dispatch(path: &Path, deadline: &str) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_agent-gen-hook-dispatch"));
    command
        .args([
            "--rule",
            "fixture-r0",
            "--event",
            "PreToolUse",
            "--fail-closed",
            "--deadline-ms",
            deadline,
            "--socket",
        ])
        .arg(path);
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    command
}

fn send(command: &mut Command, body: &[u8]) -> std::process::Child {
    let mut child = command.spawn().unwrap();
    child.stdin.take().unwrap().write_all(body).unwrap();
    child
}

fn request_bytes(stream: &UnixStream) {
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    let mut request = Vec::new();
    BufReader::new(stream)
        .read_until(b'\n', &mut request)
        .unwrap();
    assert!(request.len() > 2);
}

#[test]
fn dispatch_allow_ask_block_malformed_oversize_and_exact_response() {
    let root = Temp::new();
    let path = socket(&root);
    let bound = BoundSocket::bind(&path, false).unwrap();
    let mut exact = br#"{"version":1,"result":{"verdict":"allow"}}"#.to_vec();
    exact.resize(MAX_FRAME_BYTES, b' ');
    let mut huge = exact.clone();
    huge.push(b' ');
    let responses: Vec<(Vec<u8>, i32, bool)> = vec![
        (exact, 0, false),
        (
            br#"{"version":1,"result":{"verdict":"ask","reason":"Ask first"}}"#.to_vec(),
            0,
            true,
        ),
        (
            br#"{"version":1,"result":{"verdict":"block","reason":"SENTINEL_9f3c"}}"#.to_vec(),
            2,
            false,
        ),
        (b"{".to_vec(), 2, false),
        (huge, 2, false),
    ];
    for (mut reply, code, ask) in responses {
        let mut child = send(
            &mut dispatch(path.as_path(), "2000"),
            br#"{"hook_event_name":"PreToolUse"}"#,
        );
        let mut stream =
            accept_bounded(bound.listener(), &mut child, Duration::from_secs(5)).unwrap();
        request_bytes(&stream);
        reply.push(b'\n');
        stream.write_all(&reply).unwrap();
        let output = child.wait_with_output().unwrap();
        assert_eq!(output.status.code(), Some(code), "{output:?}");
        assert_eq!(!output.stdout.is_empty(), ask);
        if ask {
            let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
            assert_eq!(json["hookSpecificOutput"]["permissionDecision"], "ask");
        }
        assert!(
            !String::from_utf8(output.stderr)
                .unwrap()
                .contains("SENTINEL_9f3c")
        );
    }
}

#[test]
fn dispatch_fails_closed_on_absence_invalid_input_timeout_and_signals() {
    let root = Temp::new();
    let path = socket(&root);
    for body in [b"{}".as_slice(), b"["] {
        let output = send(&mut dispatch(path.as_path(), "1000"), body)
            .wait_with_output()
            .unwrap();
        assert_eq!(output.status.code(), Some(2));
    }
    let bound = BoundSocket::bind(&path, false).unwrap();
    let mut deadline = send(&mut dispatch(path.as_path(), "250"), b"{}");
    let stream = accept_bounded(bound.listener(), &mut deadline, Duration::from_secs(5)).unwrap();
    request_bytes(&stream);
    assert_eq!(deadline.wait_with_output().unwrap().status.code(), Some(2));
    for signal in [
        rustix::process::Signal::TERM,
        rustix::process::Signal::INT,
        rustix::process::Signal::PIPE,
    ] {
        // Use a long 15s watchdog so an ignored signal cannot pass via watchdog expiry.
        let mut child = send(&mut dispatch(path.as_path(), "15000"), b"{}");
        let stream = accept_bounded(bound.listener(), &mut child, Duration::from_secs(5)).unwrap();
        request_bytes(&stream);
        let signaled_at = Instant::now();
        rustix::process::kill_process(
            rustix::process::Pid::from_raw(child.id() as i32).unwrap(),
            signal,
        )
        .unwrap();
        let output = child.wait_with_output().unwrap();
        assert!(
            signaled_at.elapsed() < Duration::from_secs(3),
            "signal {signal:?} must terminate promptly before watchdog"
        );
        assert_eq!(output.status.code(), Some(2), "{output:?}");
        assert!(
            String::from_utf8(output.stderr)
                .unwrap()
                .contains("dispatch_fail_closed")
        );
    }
}

fn dispatch_for_harness(path: &Path, harness: &str, event: &str, fail_closed: bool) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_agent-gen-hook-dispatch"));
    command.args([
        "--harness",
        harness,
        "--rule",
        "fixture-r0",
        "--event",
        event,
        "--deadline-ms",
        "2000",
        "--socket",
    ]);
    command.arg(path);
    if fail_closed {
        command.arg("--fail-closed");
    }
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    command
}

#[test]
fn dispatch_ask_on_non_claude_harnesses_blocks_conservatively() {
    let root = Temp::new();
    let path = socket(&root);
    let bound = BoundSocket::bind(&path, false).unwrap();

    for (harness, event) in [
        ("codex", "PreToolUse"),
        ("copilot", "preToolUse"),
        ("antigravity", "PreToolUse"),
        ("kimi", "PreToolUse"),
        ("grok", "PreToolUse"),
    ] {
        let mut child = send(
            &mut dispatch_for_harness(path.as_path(), harness, event, false),
            br#"{"toolName":"bash","toolArgs":"{\"command\":\"git push\"}"}"#,
        );
        let mut stream =
            accept_bounded(bound.listener(), &mut child, Duration::from_secs(5)).unwrap();
        request_bytes(&stream);
        stream
            .write_all(
                b"{\"version\":1,\"result\":{\"verdict\":\"ask\",\"reason\":\"SENTINEL_9f3c\"}}\n",
            )
            .unwrap();
        let output = child.wait_with_output().unwrap();
        assert_eq!(
            output.status.code(),
            Some(2),
            "Ask verdict on {harness} must block with exit 2, never fail open: {output:?}"
        );
        assert!(output.stdout.is_empty());
        let stderr = String::from_utf8(output.stderr).unwrap();
        assert!(stderr.contains("policy_block"), "{stderr}");
        assert!(!stderr.contains("SENTINEL_9f3c"), "{stderr}");
    }
}

#[test]
fn dispatch_non_fail_closed_validation_errors_exit_five_while_policy_blocks_exit_two() {
    let root = Temp::new();
    let path = socket(&root);

    // Server absent (IoConfig) -> 5
    let absent = send(
        &mut dispatch_for_harness(path.as_path(), "claude", "PreToolUse", false),
        b"{}",
    )
    .wait_with_output()
    .unwrap();
    assert_eq!(absent.status.code(), Some(5), "{absent:?}");

    // Malformed JSON and non-object JSON (Validation) -> 5 in non-fail-closed mode (never 2!)
    for bad_body in [b"[".as_slice(), b"[]", b"\"not-an-object\""] {
        let out = send(
            &mut dispatch_for_harness(path.as_path(), "claude", "PreToolUse", false),
            bad_body,
        )
        .wait_with_output()
        .unwrap();
        assert_eq!(
            out.status.code(),
            Some(5),
            "Validation error in non-fail-closed mode must not exit 2: {out:?}"
        );
    }

    // Invalid CLI args without --fail-closed -> 5 (never 2!)
    let bad_cli = Command::new(env!("CARGO_BIN_EXE_agent-gen-hook-dispatch"))
        .args(["--unknown-flag"])
        .output()
        .unwrap();
    assert_eq!(bad_cli.status.code(), Some(5), "{bad_cli:?}");

    // Explicit policy Block verdict in non-fail-closed mode STILL exits 2!
    let bound = BoundSocket::bind(&path, false).unwrap();
    let mut child = send(
        &mut dispatch_for_harness(path.as_path(), "codex", "PreToolUse", false),
        br#"{"tool_name":"Bash","tool_input":{"command":"rm -rf /tmp/x"}}"#,
    );
    let mut stream = accept_bounded(bound.listener(), &mut child, Duration::from_secs(5)).unwrap();
    request_bytes(&stream);
    stream
        .write_all(b"{\"version\":1,\"result\":{\"verdict\":\"block\",\"reason\":\"Blocked\"}}\n")
        .unwrap();
    let blocked = child.wait_with_output().unwrap();
    assert_eq!(blocked.status.code(), Some(2), "{blocked:?}");
}

#[test]
fn dispatch_fail_closed_with_non_claude_harness_exits_three_instead_of_two() {
    let root = Temp::new();
    let path = socket(&root);
    for (harness, event) in [
        ("codex", "PreToolUse"),
        ("copilot", "preToolUse"),
        ("antigravity", "PreToolUse"),
        ("kimi", "PreToolUse"),
        ("grok", "PreToolUse"),
        ("claude", "SessionStart"),
    ] {
        let output = send(
            &mut dispatch_for_harness(path.as_path(), harness, event, true),
            b"{}",
        )
        .wait_with_output()
        .unwrap();
        assert_eq!(
            output.status.code(),
            Some(3),
            "--fail-closed on {harness}/{event} must exit 3 (FailClosedUnsupported): {output:?}"
        );
        let stderr = String::from_utf8(output.stderr).unwrap();
        assert!(stderr.contains("fail_closed_unsupported"), "{stderr}");
        assert!(!stderr.contains("dispatch_fail_closed"), "{stderr}");
    }
}

#[test]
fn dispatch_accepts_exact_max_payload_bytes_and_rejects_plus_one() {
    let root = Temp::new();
    let path = socket(&root);
    let bound = BoundSocket::bind(&path, false).unwrap();

    let prefix = br#"{"prompt":""#;
    let suffix = br#""}"#;
    let fill_len = MAX_PAYLOAD_BYTES - prefix.len() - suffix.len();
    let mut exact = Vec::with_capacity(MAX_PAYLOAD_BYTES);
    exact.extend_from_slice(prefix);
    exact.resize(prefix.len() + fill_len, b'a');
    exact.extend_from_slice(suffix);
    assert_eq!(exact.len(), MAX_PAYLOAD_BYTES);

    let mut child = send(&mut dispatch(path.as_path(), "2000"), &exact);
    let mut stream = accept_bounded(bound.listener(), &mut child, Duration::from_secs(5)).unwrap();
    request_bytes(&stream);
    stream
        .write_all(b"{\"version\":1,\"result\":{\"verdict\":\"allow\"}}\n")
        .unwrap();
    let ok_out = child.wait_with_output().unwrap();
    assert_eq!(ok_out.status.code(), Some(0), "{ok_out:?}");

    let mut oversize = Vec::with_capacity(MAX_PAYLOAD_BYTES + 1);
    oversize.extend_from_slice(prefix);
    oversize.resize(prefix.len() + fill_len + 1, b'a');
    oversize.extend_from_slice(suffix);
    assert_eq!(oversize.len(), MAX_PAYLOAD_BYTES + 1);

    bound.listener().set_nonblocking(true).unwrap();
    let err_out = send(
        &mut dispatch_for_harness(path.as_path(), "claude", "PreToolUse", false),
        &oversize,
    )
    .wait_with_output()
    .unwrap();
    assert_eq!(err_out.status.code(), Some(5), "{err_out:?}");
    let stderr = String::from_utf8(err_out.stderr).unwrap();
    assert!(
        stderr.contains("validation_failed")
            || stderr.contains("payload")
            || stderr.contains("size"),
        "oversized payload must emit explicit validation diagnostic, got: {stderr}"
    );
    assert_eq!(
        bound.listener().accept().unwrap_err().kind(),
        ErrorKind::WouldBlock,
        "oversized payload must be rejected before connecting to the UDS socket"
    );
}
