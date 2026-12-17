#![forbid(unsafe_code)]
#![allow(clippy::unwrap_used)]

use std::fs::{self, DirBuilder};
use std::io::{BufRead, BufReader, Read, Write};
#[cfg(feature = "otlp")]
use std::net::TcpListener;
use std::net::{SocketAddr, TcpStream};
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use hook_ipc::{MAX_FRAME_BYTES, MAX_PAYLOAD_BYTES};
use rustls::pki_types::{CertificateDer, ServerName, pem::PemObject};
use serde_json::{Value, json};

const TOKEN: &str = "test-only-SENTINEL_9f3c";
const EVENTS: [(&str, &str); 4] = [
    ("PreToolUse", "pre_tool_use"),
    ("PermissionRequest", "permission_request"),
    ("Stop", "stop"),
    ("UserPromptSubmit", "user_prompt_submit"),
];
static SEQUENCE: AtomicU64 = AtomicU64::new(0);

struct Layout {
    root: PathBuf,
    work: PathBuf,
    ir: PathBuf,
}

impl Layout {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "s{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        DirBuilder::new().mode(0o700).create(&root).unwrap();
        let work = root.join("work");
        fs::create_dir(&work).unwrap();
        let ir = work.join("policy.json");
        let rules = EVENTS
            .into_iter()
            .enumerate()
            .map(|(index, (wire, event))| {
                fixture_rule(&format!("fixture-r{index}"), event, wire, "block")
            })
            .chain(std::iter::once(fixture_rule(
                "fixture-ask",
                "pre_tool_use",
                "PreToolUse",
                "ask",
            )))
            .collect::<Vec<_>>();
        fs::write(
            &ir,
            serde_json::to_vec(&json!({
                "schema_version": "hook-policy/v1", "bundle_name": "fixture",
            "ir_generator_version": "1.0.0", "rules": rules,
            }))
            .unwrap(),
        )
        .unwrap();
        Self { root, work, ir }
    }

    fn socket(&self) -> PathBuf {
        self.root.join("h.sock")
    }

    fn command(&self) -> Command {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_agent-gen-hooks"));
        cmd.current_dir(&self.work)
            .env("TMPDIR", &self.root)
            .env("XDG_RUNTIME_DIR", &self.root);
        cmd
    }

    fn serve(&self, transport: &str) -> Command {
        let mut cmd = self.command();
        cmd.args([
            "serve",
            "--allow-unpinned-ir",
            "--transport",
            transport,
            "--ir",
        ])
        .arg(&self.ir);
        cmd
    }

    fn uds(&self) -> Server {
        let socket = self.socket();
        let server = Server::spawn(self.serve("uds").arg("--socket").arg(&socket));
        ready(|| UnixStream::connect(&socket).is_ok());
        server
    }

    fn tcp(&self, tls: bool) -> (Server, SocketAddr) {
        let mut command = self.serve(if tls { "https" } else { "http" });
        command
            .arg("--bind")
            .arg("127.0.0.1:0")
            .arg("--tls-dir")
            .arg(self.root.join("tls"))
            .env("AGENT_GEN_HOOK_TOKEN", TOKEN);
        if !tls {
            command.arg("--allow-loopback-http");
        }
        let mut server = Server::spawn(&mut command);
        let address = server.read_bound_addr();
        ready(|| TcpStream::connect(address).is_ok());
        (server, address)
    }
}

impl Drop for Layout {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn fixture_rule(id: &str, event: &str, wire: &str, action: &str) -> Value {
    json!({
        "rule_id": id, "event": {"kind": "canonical", "event": event},
        "wire_events": {"claude": wire}, "fail_closed": true, "timeout_ms": 1000, "matcher": null,
        "policy": {
            "action": action, "reason": "Fixture policy", "tools": [],
            "command_regex": [], "path_globs": [], "prompt_regex": ["deny-fixture"],
            "scan_secrets": false, "scan_hidden_unicode": false, "hidden_unicode_severity": "critical"
        }
    })
}

struct Server(Child);

impl Server {
    fn spawn(cmd: &mut Command) -> Self {
        Self(
            cmd.stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap(),
        )
    }

    fn read_bound_addr(&mut self) -> SocketAddr {
        self.try_read_bound_addr(Duration::from_secs(5)).unwrap()
    }

    fn try_read_bound_addr(&mut self, timeout: Duration) -> Result<SocketAddr, String> {
        use std::io::ErrorKind;

        let mut stderr = self
            .0
            .stderr
            .take()
            .ok_or_else(|| "hook server stderr missing".to_owned())?;
        let orig_flags = rustix::fs::fcntl_getfl(&stderr)
            .map_err(|e| format!("fcntl_getfl(stderr) failed: {e}"))?;
        rustix::fs::fcntl_setfl(&stderr, orig_flags | rustix::fs::OFlags::NONBLOCK)
            .map_err(|e| format!("fcntl_setfl(NONBLOCK) failed: {e}"))?;
        let mut line = Vec::new();
        let mut buf = [0u8; 1];
        const MAX_LINE_BYTES: usize = 8192;
        let deadline = Instant::now() + timeout;
        let outcome = 'poll: loop {
            if Instant::now() >= deadline {
                let _ = self.0.kill();
                let _ = self.0.wait();
                break 'poll Err(format!(
                    "timed out after {timeout:?} waiting for listening address"
                ));
            }
            match stderr.read(&mut buf) {
                Ok(0) => {
                    break 'poll Err(
                        "hook server exited before emitting listening address".to_owned()
                    );
                }
                Ok(_) => {
                    if buf[0] == b'\n' {
                        let text = match String::from_utf8(std::mem::take(&mut line)) {
                            Ok(t) => t,
                            Err(e) => break 'poll Err(format!("non-utf8 stderr: {e}")),
                        };
                        if text.contains("SENTINEL_9f3c") {
                            break 'poll Err("secret sentinel leaked on stderr".to_owned());
                        }
                        if let Some(addr_str) =
                            text.trim().strip_prefix("agent-gen-hooks listening on ")
                        {
                            break 'poll addr_str
                                .parse::<SocketAddr>()
                                .map_err(|e| format!("invalid bound addr: {e}"));
                        }
                    } else {
                        if line.len() >= MAX_LINE_BYTES {
                            let _ = self.0.kill();
                            let _ = self.0.wait();
                            break 'poll Err(
                                "stderr line exceeded 8192 byte cap before newline".to_owned()
                            );
                        }
                        line.push(buf[0]);
                    }
                }
                Err(err) if err.kind() == ErrorKind::WouldBlock => {
                    if let Ok(Some(status)) = self.0.try_wait() {
                        break 'poll Err(format!(
                            "hook server exited early with {status} before emitting listening address"
                        ));
                    }
                    std::thread::sleep(Duration::from_millis(10));
                }
                Err(err) => break 'poll Err(format!("stderr read error: {err}")),
            }
        };
        let _ = rustix::fs::fcntl_setfl(&stderr, orig_flags);
        self.0.stderr = Some(stderr);
        outcome
    }

    fn stop(mut self) {
        let pid = rustix::process::Pid::from_raw(self.0.id() as i32).unwrap();
        rustix::process::kill_process(pid, rustix::process::Signal::TERM).unwrap();
        let status = self.0.wait().unwrap();
        assert!(status.success());
        let mut stderr = String::new();
        self.0
            .stderr
            .take()
            .unwrap()
            .read_to_string(&mut stderr)
            .unwrap();
        assert!(!stderr.contains("SENTINEL_9f3c"));
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        if self.0.try_wait().ok().flatten().is_none() {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
}

fn ready(mut check: impl FnMut() -> bool) {
    let start = Instant::now();
    while !check() {
        assert!(
            start.elapsed() < Duration::from_secs(5),
            "listener did not start"
        );
        std::thread::sleep(Duration::from_millis(5));
    }
}

fn frame(event: &str, rule: &str, prompt: &str) -> Vec<u8> {
    serde_json::to_vec(&json!({
        "version":1, "harness":"claude", "event":event, "rule":rule,
        "payload":{"hook_event_name":event, "prompt":prompt}
    }))
    .unwrap()
}

fn write_frame(writer: &mut impl Write, input: &[u8]) {
    writer.write_all(input).unwrap();
    writer.write_all(b"\n").unwrap();
    writer.flush().unwrap();
}

fn read_frame(reader: &mut impl BufRead) -> Value {
    let mut text = String::new();
    reader.read_line(&mut text).unwrap();
    serde_json::from_str(&text).unwrap()
}

#[test]
fn stdio_verdicts_boundaries_clean_eof_and_no_telemetry() {
    let layout = Layout::new();
    let mut server = Server::spawn(&mut layout.serve("stdio"));
    let mut stdin = server.0.stdin.take().unwrap();
    let mut stdout = BufReader::new(server.0.stdout.take().unwrap());
    for (rule, payload, verdict) in [
        ("fixture-r0", "SENTINEL_9f3c", "allow"),
        ("fixture-r0", "deny-fixture", "block"),
        ("fixture-ask", "deny-fixture", "ask"),
    ] {
        write_frame(&mut stdin, &frame("PreToolUse", rule, payload));
        let reply = read_frame(&mut stdout);
        assert_eq!(reply["result"]["verdict"], verdict);
        assert!(!reply.to_string().contains("SENTINEL_9f3c"));
    }
    let mut exact = frame("PreToolUse", "fixture-r0", "");
    exact.resize(MAX_FRAME_BYTES, b' ');
    write_frame(&mut stdin, &exact);
    assert_eq!(read_frame(&mut stdout)["result"]["verdict"], "allow");
    exact.push(b' ');
    write_frame(&mut stdin, &exact);
    assert_eq!(read_frame(&mut stdout)["result"]["verdict"], "error");
    drop(stdin);
    assert!(server.0.wait().unwrap().success());
    assert_eq!(fs::read_dir(&layout.root).unwrap().count(), 1);
}

#[test]
fn stdio_evaluates_antigravity_copilot_and_all_six_harnesses_end_to_end() {
    let layout = Layout::new();
    let ir_path = layout.work.join("multi-harness.json");
    fs::write(
        &ir_path,
        serde_json::to_vec(&json!({
            "schema_version": "hook-policy/v1",
            "bundle_name": "multi-harness",
            "ir_generator_version": "2.2.0",
            "rules": [{
                "rule_id": "multi-harness-r0",
                "event": {"kind": "canonical", "event": "pre_tool_use"},
                "wire_events": {
                    "claude": "PreToolUse",
                    "codex": "PreToolUse",
                    "copilot": "preToolUse",
                    "antigravity": "PreToolUse",
                    "kimi": "PreToolUse",
                    "grok": "PreToolUse"
                },
                "fail_closed": false,
                "timeout_ms": 1000,
                "matcher": "Bash|bash|run_command",
                "policy": {
                    "action": "block",
                    "reason": "Blocked destructive command",
                    "tools": ["Bash", "bash", "run_command"],
                    "command_regex": ["\\brm\\s+-rf\\b"],
                    "path_globs": [],
                    "prompt_regex": [],
                    "scan_secrets": true,
                    "scan_hidden_unicode": false,
                    "hidden_unicode_severity": "critical"
                }
            }]
        }))
        .unwrap(),
    )
    .unwrap();
    let mut cmd = layout.command();
    cmd.args([
        "serve",
        "--allow-unpinned-ir",
        "--transport",
        "stdio",
        "--ir",
    ])
    .arg(&ir_path);
    let mut server = Server::spawn(&mut cmd);
    let mut stdin = server.0.stdin.take().unwrap();
    let mut stdout = BufReader::new(server.0.stdout.take().unwrap());

    let cases = [
        (
            "claude",
            "PreToolUse",
            json!({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/x"}}),
            "block",
        ),
        (
            "codex",
            "PreToolUse",
            json!({"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/x"}}),
            "block",
        ),
        (
            "kimi",
            "PreToolUse",
            json!({"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/x"}}),
            "block",
        ),
        (
            "grok",
            "PreToolUse",
            json!({"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/x"}}),
            "block",
        ),
        (
            "antigravity",
            "PreToolUse",
            json!({"conversationId": "c1", "toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /tmp/agy"}}}),
            "block",
        ),
        (
            "antigravity",
            "PreToolUse",
            json!({"conversationId": "c1", "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}}),
            "allow",
        ),
        (
            "copilot",
            "preToolUse",
            json!({"toolName": "bash", "toolArgs": {"command": "rm -rf /tmp/cop-obj"}}),
            "block",
        ),
        (
            "copilot",
            "preToolUse",
            json!({"toolName": "bash", "toolArgs": "{\"command\":\"rm -rf /tmp/cop-str\"}"}),
            "block",
        ),
        (
            "copilot",
            "preToolUse",
            json!({"toolName": "bash", "toolArgs": "{\"command\":\"git status\"}"}),
            "allow",
        ),
    ];

    for (harness, event, payload, expected) in cases {
        let req = serde_json::to_vec(&json!({
            "version": 1,
            "harness": harness,
            "event": event,
            "rule": "multi-harness-r0",
            "payload": payload,
        }))
        .unwrap();
        write_frame(&mut stdin, &req);
        let reply = read_frame(&mut stdout);
        assert_eq!(
            reply["result"]["verdict"], expected,
            "unexpected verdict for {harness}: {reply:?}"
        );
    }
    drop(stdin);
    assert!(server.0.wait().unwrap().success());
}

#[test]
fn uds_live_lock_exact_limit_slow_frame_per_pid_and_fast_path() {
    let layout = Layout::new();
    let server = layout.uds();
    let socket = layout.socket();
    let contested = layout
        .serve("uds")
        .arg("--socket")
        .arg(&socket)
        .output()
        .unwrap();
    assert_eq!(contested.status.code(), Some(5));
    let mut stream = UnixStream::connect(&socket).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    let mut exact = frame("PreToolUse", "fixture-r0", "");
    exact.resize(MAX_FRAME_BYTES, b' ');
    write_frame(&mut stream, &exact);
    let mut stream = BufReader::new(stream);
    assert_eq!(read_frame(&mut stream)["result"]["verdict"], "allow");
    exact.push(b' ');
    write_frame(stream.get_mut(), &exact);
    assert_eq!(read_frame(&mut stream)["result"]["verdict"], "error");
    drop(stream);
    let mut slow = UnixStream::connect(&socket).unwrap();
    slow.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
    slow.write_all(b"{").unwrap();
    assert_eq!(
        read_frame(&mut BufReader::new(slow))["result"]["reason_code"],
        "hook_server_error"
    );
    let mut live = Vec::new();
    for _ in 0..16 {
        let stream = UnixStream::connect(&socket).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(1)))
            .unwrap();
        let mut stream = BufReader::new(stream);
        write_frame(stream.get_mut(), &frame("PreToolUse", "fixture-r0", ""));
        assert_eq!(read_frame(&mut stream)["result"]["verdict"], "allow");
        live.push(stream);
    }
    let overflow = UnixStream::connect(&socket).unwrap();
    overflow
        .set_read_timeout(Some(Duration::from_millis(200)))
        .unwrap();
    let mut first = [0];
    let read = (&overflow).read(&mut first);
    assert!(
        matches!(read, Ok(0))
            || read.is_err_and(|err| err.kind() == std::io::ErrorKind::ConnectionReset)
    );
    drop(live);
    let output = run_input(
        layout
            .command()
            .args([
                "dispatch",
                "--fail-closed",
                "--rule",
                "fixture-r0",
                "--event",
                "PreToolUse",
                "--verify-server-pid",
                "--socket",
            ])
            .arg(&socket),
        br#"{"prompt":"deny-fixture"}"#,
    );
    assert_eq!(output.status.code(), Some(2));
    assert!(
        String::from_utf8(output.stderr)
            .unwrap()
            .contains("policy_block")
    );
    server.stop();
    assert!(!socket.exists());
    assert!(layout.root.join("h.lock").is_file());
}

fn run_input(command: &mut Command, input: &[u8]) -> Output {
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(input).unwrap();
    child.wait_with_output().unwrap()
}

#[test]
fn pin_dry_run_write_verify_and_scope_rejections() {
    let layout = Layout::new();
    let store = layout.root.join("private/trust.toml");
    let pin = |store: &Path, write| {
        let mut cmd = layout.command();
        cmd.arg("pin")
            .arg(&layout.ir)
            .arg("--hook-allowlist")
            .arg(store);
        if write {
            cmd.arg("--write");
        }
        cmd.output().unwrap()
    };
    assert!(pin(&store, false).status.success());
    assert!(!store.exists());
    let written = pin(&store, true);
    assert!(written.status.success(), "{written:?}");
    assert_eq!(
        fs::metadata(&store).unwrap().permissions().mode() & 0o777,
        0o600
    );
    let verify = || {
        layout
            .command()
            .args(["verify", "--ir"])
            .arg(&layout.ir)
            .arg("--hook-allowlist")
            .arg(&store)
            .output()
            .unwrap()
    };
    assert!(verify().status.success());
    let mut bytes = fs::read(&layout.ir).unwrap();
    bytes.push(b'\n');
    fs::write(&layout.ir, bytes).unwrap();
    assert_eq!(verify().status.code(), Some(6));
    assert_eq!(
        pin(&layout.work.join("bad.toml"), true).status.code(),
        Some(6)
    );
    for marker in ["dir", "file"] {
        let project = layout.root.join(marker);
        let child = project.join("nested");
        fs::create_dir_all(&child).unwrap();
        if marker == "dir" {
            fs::create_dir(project.join(".git")).unwrap();
        } else {
            fs::write(project.join(".git"), "gitdir: fixture").unwrap();
        }
        assert_eq!(pin(&child.join("trust.toml"), true).status.code(), Some(6));
    }
    let outside = layout.root.join("out");
    fs::create_dir(&outside).unwrap();
    let status = layout
        .command()
        .arg("pin")
        .arg(&layout.ir)
        .arg("--output-root")
        .arg(&outside)
        .arg("--hook-allowlist")
        .arg(outside.join("trust.toml"))
        .output()
        .unwrap();
    assert_eq!(status.status.code(), Some(6));
}

fn tcp(address: SocketAddr) -> TcpStream {
    let stream = TcpStream::connect(address).unwrap();
    stream.set_nodelay(true).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(3)))
        .unwrap();
    stream
        .set_write_timeout(Some(Duration::from_secs(3)))
        .unwrap();
    stream
}

fn https(
    address: SocketAddr,
    ca: &Path,
) -> rustls::StreamOwned<rustls::ClientConnection, TcpStream> {
    let mut roots = rustls::RootCertStore::empty();
    roots
        .add(CertificateDer::from_pem_file(ca).unwrap())
        .unwrap();
    let config = rustls::ClientConfig::builder_with_provider(Arc::new(
        rustls::crypto::ring::default_provider(),
    ))
    .with_protocol_versions(&[&rustls::version::TLS13])
    .unwrap()
    .with_root_certificates(roots)
    .with_no_client_auth();
    let connection =
        rustls::ClientConnection::new(Arc::new(config), ServerName::IpAddress(address.ip().into()))
            .unwrap();
    rustls::StreamOwned::new(connection, tcp(address))
}

fn headers(
    writer: &mut impl Write,
    host: &str,
    uri: &str,
    additional: &str,
    length: usize,
    auth: &str,
) {
    writer
        .write_all(header_bytes(host, uri, additional, length, auth).as_bytes())
        .unwrap();
    writer.flush().unwrap();
}

fn header_bytes(host: &str, uri: &str, additional: &str, length: usize, auth: &str) -> String {
    format!(
        "POST {uri} HTTP/1.1\r\nHost: {host}\r\n{auth}{additional}Content-Length: {length}\r\n\r\n"
    )
}

fn response(reader: &mut impl BufRead) -> (u16, Value) {
    let mut status = String::new();
    reader.read_line(&mut status).unwrap();
    let code = status
        .split_ascii_whitespace()
        .nth(1)
        .unwrap()
        .parse()
        .unwrap();
    let mut length = None;
    loop {
        let mut header = String::new();
        reader.read_line(&mut header).unwrap();
        assert!(!header.is_empty());
        if header == "\r\n" {
            break;
        }
        if let Some((name, value)) = header.split_once(':')
            && name.eq_ignore_ascii_case("content-length")
        {
            length = Some(value.trim().parse::<usize>().unwrap());
        }
    }
    let mut body = vec![0; length.unwrap()];
    reader.read_exact(&mut body).unwrap();
    assert!(!String::from_utf8_lossy(&body).contains("SENTINEL_9f3c"));
    (code, serde_json::from_slice(&body).unwrap())
}

fn authorized() -> String {
    format!("Authorization: Bearer {TOKEN}\r\n")
}

fn request<S: Read + Write>(
    client: &mut BufReader<S>,
    host: &str,
    uri: &str,
    extra: &str,
    auth: &str,
    body: &[u8],
) -> (u16, Value) {
    let mut request = header_bytes(host, uri, extra, body.len(), auth).into_bytes();
    request.extend_from_slice(body);
    client.get_mut().write_all(&request).unwrap();
    client.get_mut().flush().unwrap();
    response(client)
}

fn assert_deny(event: &str, (status, reply): (u16, Value)) {
    assert_eq!(status, 200);
    match event {
        "PreToolUse" => assert_eq!(reply["hookSpecificOutput"]["permissionDecision"], "deny"),
        "PermissionRequest" => {
            assert_eq!(reply["hookSpecificOutput"]["decision"]["behavior"], "deny")
        }
        _ => assert_eq!(reply["decision"], "block"),
    }
}

#[test]
fn http_bind_guard_request_order_undici_and_fail_closed_matrix() {
    let layout = Layout::new();
    for address in ["0.0.0.0:1", "[::]:1", "[::ffff:127.0.0.1]:1", "192.0.2.1:1"] {
        let output = layout
            .serve("https")
            .args(["--bind", address])
            .output()
            .unwrap();
        assert_eq!(output.status.code(), Some(3));
    }
    assert_eq!(
        layout.serve("http").output().unwrap().status.code(),
        Some(3)
    );
    let (server, address) = layout.tcp(false);
    let host = address.to_string();
    let uri = "/v1/claude/PreToolUse/fixture-r0";
    let bearer = authorized();
    let mut connection = BufReader::new(tcp(address));
    assert_eq!(
        request(
            &mut connection,
            &host,
            uri,
            "Sec-Fetch-Mode: cors\r\nSec-Fetch-Dest: empty\r\n",
            &bearer,
            b"{}"
        ),
        (200, json!({}))
    );
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(
        request(
            &mut connection,
            &host,
            uri,
            "Sec-Fetch-Site: none\r\n",
            &bearer,
            b"{}"
        ),
        (200, json!({}))
    );
    for (request_host, extra, auth, expected) in [
        ("localhost", "", bearer.as_str(), 403),
        (host.as_str(), "Host: localhost\r\n", bearer.as_str(), 403),
        (host.as_str(), "Origin: null\r\n", "", 403),
        (host.as_str(), "Sec-Fetch-Site: cross-site\r\n", "", 403),
        (host.as_str(), "Sec-Fetch-Site: same-site\r\n", "", 403),
        (host.as_str(), "Sec-Fetch-Site: same-origin\r\n", "", 403),
        (host.as_str(), "", "", 401),
        (host.as_str(), "", "Authorization: Bearer wrong\r\n", 401),
    ] {
        assert_eq!(
            request(
                &mut BufReader::new(tcp(address)),
                request_host,
                uri,
                extra,
                auth,
                b""
            )
            .0,
            expected
        );
    }
    let absolute = format!("http://127.0.0.1:1{uri}");
    assert_eq!(
        request(
            &mut BufReader::new(tcp(address)),
            &host,
            &absolute,
            "",
            &bearer,
            b""
        )
        .0,
        403
    );
    assert_eq!(
        request(
            &mut BufReader::new(tcp(address)),
            &host,
            "/unknown",
            "",
            &bearer,
            b""
        )
        .0,
        404
    );
    let mut valid = b"{}".to_vec();
    valid.resize(MAX_PAYLOAD_BYTES, b' ');
    assert_eq!(
        request(&mut connection, &host, uri, "", &bearer, &valid),
        (200, json!({}))
    );
    headers(connection.get_mut(), &host, uri, "", 2, &bearer);
    std::thread::sleep(Duration::from_millis(10));
    connection.get_mut().write_all(b"{}").unwrap();
    assert_eq!(response(&mut connection), (200, json!({})));
    let mut over = valid;
    over.push(b' ');
    for (index, (event, _)) in EVENTS.into_iter().enumerate() {
        let uri = format!("/v1/claude/{event}/fixture-r{index}");
        for input in [
            over.as_slice(),
            b"{",
            br#"{"hook_event_name":1}"#,
            br#"{"hook_event_name":"SessionStart"}"#,
        ] {
            assert_deny(
                event,
                request(
                    &mut BufReader::new(tcp(address)),
                    &host,
                    &uri,
                    "",
                    &bearer,
                    input,
                ),
            );
        }
        let mut slow = BufReader::new(tcp(address));
        headers(slow.get_mut(), &host, &uri, "", 10, &bearer);
        assert_deny(event, response(&mut slow));
    }
    server.stop();
}

#[test]
fn https_tls13_and_persisted_private_material() {
    let layout = Layout::new();
    let (server, address) = layout.tcp(true);
    let ca = layout.root.join("tls/ca.pem");
    let mut connection = BufReader::new(https(address, &ca));
    let result = request(
        &mut connection,
        &address.to_string(),
        "/v1/claude/PreToolUse/fixture-r0",
        "Sec-Fetch-Mode: cors\r\n",
        &authorized(),
        br#"{"prompt":"deny-fixture","secret":"SENTINEL_9f3c"}"#,
    );
    assert_eq!(
        result.1["hookSpecificOutput"]["permissionDecisionReason"],
        "Fixture policy"
    );
    assert_deny("PreToolUse", result);
    assert_eq!(
        connection.get_ref().conn.protocol_version(),
        Some(rustls::ProtocolVersion::TLSv1_3)
    );
    for file in ["ca.pem", "ca.key", "leaf.json"] {
        assert_eq!(
            fs::metadata(layout.root.join("tls").join(file))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o600
        );
    }
    let first_cert = fs::read(&ca).unwrap();
    drop(connection);
    server.stop();
    let (server, address) = layout.tcp(true);
    let mut connection = BufReader::new(https(address, &ca));
    assert_eq!(
        request(
            &mut connection,
            &address.to_string(),
            "/v1/claude/PreToolUse/fixture-r0",
            "",
            &authorized(),
            b"{}"
        ),
        (200, json!({}))
    );
    assert_eq!(first_cert, fs::read(ca).unwrap());
    drop(connection);
    server.stop();
}

#[test]
fn max_payload_bytes_boundary_matches_across_uds_and_https() {
    let layout = Layout::new();
    let prefix = br#"{"hook_event_name":"PreToolUse","prompt":""#;
    let suffix = br#""}"#;
    let fill_len = MAX_PAYLOAD_BYTES - prefix.len() - suffix.len();
    let mut exact_payload = Vec::with_capacity(MAX_PAYLOAD_BYTES);
    exact_payload.extend_from_slice(prefix);
    exact_payload.resize(prefix.len() + fill_len, b'a');
    exact_payload.extend_from_slice(suffix);
    assert_eq!(exact_payload.len(), MAX_PAYLOAD_BYTES);

    let mut over_payload = Vec::with_capacity(MAX_PAYLOAD_BYTES + 1);
    over_payload.extend_from_slice(prefix);
    over_payload.resize(prefix.len() + fill_len + 1, b'a');
    over_payload.extend_from_slice(suffix);
    assert_eq!(over_payload.len(), MAX_PAYLOAD_BYTES + 1);

    // UDS: exact 262,144-byte raw stdin payload succeeds; 262,145 bytes is rejected.
    let uds_server = layout.uds();
    let socket = layout.socket();
    let uds_ok = run_input(
        layout
            .command()
            .args([
                "dispatch",
                "--rule",
                "fixture-r0",
                "--event",
                "PreToolUse",
                "--socket",
            ])
            .arg(&socket),
        &exact_payload,
    );
    assert_eq!(uds_ok.status.code(), Some(0), "{uds_ok:?}");

    let uds_over = run_input(
        layout
            .command()
            .args([
                "dispatch",
                "--rule",
                "fixture-r0",
                "--event",
                "PreToolUse",
                "--socket",
            ])
            .arg(&socket),
        &over_payload,
    );
    assert_eq!(uds_over.status.code(), Some(5), "{uds_over:?}");

    // Raw UDS frame whose inner payload is 262,145 bytes (even though outer frame <= MAX_FRAME_BYTES)
    // must also be rejected by FrameRequest::decode.
    let raw_over_frame = serde_json::to_vec(&json!({
        "version": 1,
        "harness": "claude",
        "event": "PreToolUse",
        "rule": "fixture-r0",
        "payload": serde_json::from_slice::<Value>(&over_payload).unwrap(),
    }))
    .unwrap();
    assert!(raw_over_frame.len() <= MAX_FRAME_BYTES);
    let mut stream = BufReader::new(UnixStream::connect(&socket).unwrap());
    stream
        .get_mut()
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    write_frame(stream.get_mut(), &raw_over_frame);
    let raw_reply = read_frame(&mut stream);
    assert_eq!(raw_reply["result"]["verdict"], "error");
    assert_eq!(raw_reply["result"]["reason_code"], "validation_failed");
    drop(stream);
    uds_server.stop();

    // HTTPS: exact 262,144-byte raw body succeeds; 262,145 bytes is denied (fail_closed rule).
    let (https_server, address) = layout.tcp(true);
    let ca = layout.root.join("tls/ca.pem");
    let host = address.to_string();
    let uri = "/v1/claude/PreToolUse/fixture-r0";
    let bearer = authorized();
    let mut conn = BufReader::new(https(address, &ca));
    assert_eq!(
        request(&mut conn, &host, uri, "", &bearer, &exact_payload),
        (200, json!({}))
    );
    assert_deny(
        "PreToolUse",
        request(
            &mut BufReader::new(https(address, &ca)),
            &host,
            uri,
            "",
            &bearer,
            &over_payload,
        ),
    );
    drop(conn);
    https_server.stop();
}

#[test]
fn pipelined_partial_header_has_request_deadline() {
    let layout = Layout::new();
    let (server, address) = layout.tcp(false);
    let host = address.to_string();
    let token = authorized();
    let uri = "/v1/claude/PreToolUse/fixture-r0";
    let mut stream = BufReader::new(tcp(address));
    write!(stream.get_mut(),
        "POST {uri} HTTP/1.1\r\nHost: {host}\r\n{token}Content-Length: 2\r\n\r\n{{}}POST {uri} HTTP/1.1\r\nHost:"
    ).unwrap();
    assert_eq!(response(&mut stream).0, 200);
    let start = Instant::now();
    let mut byte = [0];
    let read = stream.read(&mut byte);
    assert!(
        matches!(read, Ok(0))
            || read.is_err_and(|error| error.kind() == std::io::ErrorKind::ConnectionReset)
    );
    assert!(start.elapsed() < Duration::from_secs(1));
    server.stop();
}

#[test]
fn telemetry_jsonl_is_private_metadata_only() {
    let layout = Layout::new();
    let dir = layout.root.join("telemetry");
    let input = frame("PreToolUse", "fixture-r0", "SENTINEL_9f3c");
    let output = run_input(
        layout.serve("stdio").arg("--telemetry-jsonl").arg(&dir),
        &[input.as_slice(), b"\n"].concat(),
    );
    assert!(output.status.success(), "{output:?}");
    for bytes in [&output.stdout, &output.stderr] {
        assert!(!String::from_utf8_lossy(bytes).contains("SENTINEL_9f3c"));
    }
    let file = dir.join("hooks.jsonl");
    assert_eq!(
        fs::metadata(&file).unwrap().permissions().mode() & 0o777,
        0o600
    );
    let raw = fs::read(&file).unwrap();
    assert!(!String::from_utf8_lossy(&raw).contains("SENTINEL_9f3c"));
    let event: Value = serde_json::from_slice(&raw).unwrap();
    assert_eq!(event.as_object().unwrap().len(), 7);
    assert_eq!(event["verdict"], "allow");
}

#[test]
fn telemetry_rotates_three_private_files_by_size() {
    let layout = Layout::new();
    let directory = layout.root.join("telemetry");
    DirBuilder::new().mode(0o700).create(&directory).unwrap();
    for name in ["hooks.jsonl", "hooks.1.jsonl", "hooks.2.jsonl"] {
        let path = directory.join(name);
        let file = fs::File::create(&path).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        file.set_len(10 * 1024 * 1024).unwrap();
    }
    let input = frame("PreToolUse", "fixture-r0", "");
    let output = run_input(
        layout
            .serve("stdio")
            .arg("--telemetry-jsonl")
            .arg(&directory),
        &[input.as_slice(), b"\n"].concat(),
    );
    assert!(output.status.success(), "{output:?}");
    for (name, previous) in [
        ("hooks.jsonl", false),
        ("hooks.1.jsonl", true),
        ("hooks.2.jsonl", true),
    ] {
        let meta = fs::metadata(directory.join(name)).unwrap();
        assert_eq!(meta.len() == 10 * 1024 * 1024, previous);
        assert_eq!(meta.permissions().mode() & 0o777, 0o600);
    }
    assert_eq!(fs::read_dir(&directory).unwrap().count(), 4); // Three logs and their lock.
}

#[cfg(feature = "otlp")]
#[test]
fn otlp_exports_both_signals_to_explicit_loopback_without_ambient_headers() {
    let layout = Layout::new();
    let outside = layout
        .serve("stdio")
        .args(["--telemetry-otlp", "http://192.0.2.1:4318"])
        .output()
        .unwrap();
    assert_eq!(outside.status.code(), Some(3));
    let collector = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = collector.local_addr().unwrap();
    collector.set_nonblocking(true).unwrap();
    let decoy = TcpListener::bind("127.0.0.1:0").unwrap();
    decoy.set_nonblocking(true).unwrap();
    let decoy_url = format!("http://{}", decoy.local_addr().unwrap());
    let reception = std::thread::spawn(move || {
        let started = Instant::now();
        let mut routes = Vec::new();
        while routes.len() < 2 && started.elapsed() < Duration::from_secs(8) {
            let stream = match collector.accept() {
                Ok((stream, _)) => stream,
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    std::thread::sleep(Duration::from_millis(5));
                    continue;
                }
                Err(error) => std::panic::resume_unwind(Box::new(error)),
            };
            stream.set_nonblocking(false).unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(2)))
                .unwrap();
            let mut stream = BufReader::new(stream);
            let mut request = String::new();
            stream.read_line(&mut request).unwrap();
            let route = request.split_ascii_whitespace().nth(1).unwrap().to_owned();
            assert!(matches!(route.as_str(), "/v1/traces" | "/v1/metrics"));
            let mut length = None;
            loop {
                let mut line = String::new();
                assert!(stream.read_line(&mut line).unwrap() > 0);
                if line == "\r\n" {
                    break;
                }
                assert!(!line.to_ascii_lowercase().starts_with("authorization:"));
                assert!(!line.contains("SENTINEL_9f3c"));
                if let Some((key, value)) = line.split_once(':')
                    && key.eq_ignore_ascii_case("content-length")
                {
                    length = Some(value.trim().parse::<usize>().unwrap());
                }
            }
            let mut payload = vec![0; length.unwrap()];
            stream.read_exact(&mut payload).unwrap();
            assert!(!String::from_utf8_lossy(&payload).contains("SENTINEL_9f3c"));
            stream
                .get_mut()
                .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                .unwrap();
            routes.push(route);
        }
        routes.sort();
        routes
    });
    let input = frame("PreToolUse", "fixture-r0", "SENTINEL_9f3c");
    let mut cmd = layout.serve("stdio");
    cmd.arg("--telemetry-otlp").arg(format!("http://{address}"));
    for key in [
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "https_proxy",
        "http_proxy",
    ] {
        cmd.env(key, &decoy_url);
    }
    for key in [
        "OTEL_EXPORTER_OTLP_HEADERS",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
        "OTEL_EXPORTER_OTLP_METRICS_HEADERS",
    ] {
        cmd.env(key, "authorization=SENTINEL_9f3c");
    }
    let output = run_input(&mut cmd, &[input.as_slice(), b"\n"].concat());
    assert!(output.status.success(), "{output:?}");
    assert!(!String::from_utf8_lossy(&output.stderr).contains("SENTINEL_9f3c"));
    assert_eq!(reception.join().unwrap(), ["/v1/metrics", "/v1/traces"]);
    assert_eq!(
        decoy.accept().unwrap_err().kind(),
        std::io::ErrorKind::WouldBlock
    );
}

fn sample(
    label: &str,
    warm: usize,
    measured: usize,
    iterations: usize,
    mut exchange: impl FnMut(),
) {
    for run in 1..=iterations {
        for _ in 0..warm {
            exchange();
        }
        let mut samples = Vec::with_capacity(measured);
        for _ in 0..measured {
            let start = Instant::now();
            exchange();
            samples.push(start.elapsed().as_secs_f64() * 1000.0);
        }
        samples.sort_by(f64::total_cmp);
        let percentile = |percent: usize| samples[(measured * percent).div_ceil(100) - 1];
        println!(
            "{label} run={run} warmup={warm} samples={measured} p50_ms={:.6} p95_ms={:.6} p99_ms={:.6}",
            percentile(50),
            percentile(95),
            percentile(99)
        );
    }
}

#[test]
#[ignore = "release-only latency benchmark"]
fn release_transport_latency() {
    let layout = Layout::new();
    let request_frame = frame("PreToolUse", "fixture-r0", "");
    let mut stdio = Server::spawn(&mut layout.serve("stdio"));
    let mut stdin = stdio.0.stdin.take().unwrap();
    let mut stdout = BufReader::new(stdio.0.stdout.take().unwrap());
    sample("A1", 2000, 20_000, 3, || {
        write_frame(&mut stdin, &request_frame);
        assert_eq!(read_frame(&mut stdout)["result"]["verdict"], "allow");
    });
    drop(stdin);
    assert!(stdio.0.wait().unwrap().success());

    let uds = layout.uds();
    let socket = layout.socket();
    let mut connection = BufReader::new(UnixStream::connect(&socket).unwrap());
    sample("A2", 2000, 20_000, 3, || {
        write_frame(connection.get_mut(), &request_frame);
        assert_eq!(read_frame(&mut connection)["result"]["verdict"], "allow");
    });
    drop(connection);

    let dispatch = PathBuf::from(env!("CARGO_BIN_EXE_agent-gen-hooks"))
        .with_file_name("agent-gen-hook-dispatch");
    let label = if cfg!(target_os = "macos") {
        "B2"
    } else {
        "B1"
    };
    sample(label, 100, 500, 3, || {
        let output = run_input(
            Command::new(&dispatch)
                .args([
                    "--rule",
                    "fixture-r0",
                    "--event",
                    "PreToolUse",
                    "--fail-closed",
                    "--socket",
                ])
                .arg(&socket),
            b"{}",
        );
        assert!(output.status.success(), "{output:?}");
    });
    uds.stop();

    let uri = "/v1/claude/PreToolUse/fixture-r0";
    let token = authorized();
    let (http, address) = layout.tcp(false);
    let host = address.to_string();
    let mut plain = BufReader::new(tcp(address));
    sample("A3", 2000, 20_000, 3, || {
        assert_eq!(
            request(&mut plain, &host, uri, "", &token, b"{}"),
            (200, json!({}))
        );
    });
    drop(plain);
    http.stop();
    let (https_server, address) = layout.tcp(true);
    let host = address.to_string();
    let mut encrypted = BufReader::new(https(address, &layout.root.join("tls/ca.pem")));
    sample("A4", 2000, 20_000, 3, || {
        assert_eq!(
            request(&mut encrypted, &host, uri, "", &token, b"{}"),
            (200, json!({}))
        );
    });
    drop(encrypted);
    https_server.stop();
}

#[test]
fn read_bound_addr_times_out_and_reaps_silent_live_child() {
    // 1. Direct silent child (`sleep 30`) hits deadline and is killed & reaped without hanging (D3-01).
    let mut cmd = Command::new("/bin/sleep");
    cmd.arg("30");
    let mut server = Server::spawn(&mut cmd);
    let started = Instant::now();
    let err = server
        .try_read_bound_addr(Duration::from_millis(120))
        .unwrap_err();
    assert!(
        err.contains("timed out"),
        "expected timeout error, got: {err}"
    );
    assert!(
        started.elapsed() < Duration::from_secs(3),
        "bounded readiness read took too long: {:?}",
        started.elapsed()
    );
    assert!(
        server.0.try_wait().unwrap().is_some(),
        "silent live child must be killed and reaped on readiness timeout"
    );

    // 2. Inherited-stderr grandchild keeping pipe open after direct child exits does NOT block (D3-01).
    let mut gc_cmd = Command::new("/bin/sh");
    gc_cmd.args(["-c", "(/bin/sleep 10 >/dev/null) & echo $!; exit 0"]);
    let mut gc_server = Server::spawn(&mut gc_cmd);
    let gc_started = Instant::now();
    let gc_err = gc_server
        .try_read_bound_addr(Duration::from_millis(120))
        .unwrap_err();
    assert!(
        gc_started.elapsed() < Duration::from_secs(2),
        "inherited stderr writer must not block readiness check: {:?}",
        gc_started.elapsed()
    );
    assert!(
        gc_err.contains("exited early") || gc_err.contains("timed out"),
        "unexpected error: {gc_err}"
    );
    if let Some(mut out) = gc_server.0.stdout.take() {
        let mut pid_str = String::new();
        let _ = out.read_to_string(&mut pid_str);
        if let Ok(raw_pid) = pid_str.trim().parse::<i32>()
            && let Some(pid) = rustix::process::Pid::from_raw(raw_pid)
        {
            let _ = rustix::process::kill_process(pid, rustix::process::Signal::KILL);
        }
    }

    // 3. Continuously writing stderr child still hits the top-of-loop deadline and is reaped (SOL-16 / D4-02).
    let mut noisy_cmd = Command::new("/bin/sh");
    noisy_cmd.args(["-c", "while true; do printf 'noise\\n' >&2; done"]);
    let mut noisy = Server::spawn(&mut noisy_cmd);
    let noisy_started = Instant::now();
    let noisy_err = noisy
        .try_read_bound_addr(Duration::from_millis(120))
        .unwrap_err();
    assert!(
        noisy_err.contains("timed out"),
        "expected timeout on continuously writing child, got: {noisy_err}"
    );
    assert!(
        noisy_started.elapsed() < Duration::from_secs(3),
        "busy stderr writer bypassed deadline: {:?}",
        noisy_started.elapsed()
    );
    assert!(
        noisy.0.try_wait().unwrap().is_some(),
        "noisy child must be killed and reaped"
    );

    // 4. Single-write address + trailing SENTINEL preserves trailing bytes for subsequent stderr check (SOL-17 / D4-01).
    let mut combined_cmd = Command::new("/bin/sh");
    combined_cmd.args([
        "-c",
        "printf 'agent-gen-hooks listening on 127.0.0.1:12345\\nleaked SENTINEL_9f3c\\n' >&2",
    ]);
    let mut combined = Server::spawn(&mut combined_cmd);
    let parsed = combined
        .try_read_bound_addr(Duration::from_secs(2))
        .unwrap();
    assert_eq!(parsed.port(), 12345);
    let mut rest = String::new();
    combined
        .0
        .stderr
        .take()
        .unwrap()
        .read_to_string(&mut rest)
        .unwrap();
    assert!(
        rest.contains("SENTINEL_9f3c"),
        "trailing bytes after listening line must remain intact for stop() check, got: {rest:?}"
    );
}
