use std::ffi::OsStr;
use std::net::SocketAddr;
use std::path::Path;
use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::task::{Context, Poll};
use std::time::{Duration, Instant};

use axum::http::{HeaderMap, Method, Request, Response, StatusCode, header};
use hook_ipc::{MAX_PAYLOAD_BYTES, WriteRoot, reject_worktree};
use hook_policy::{
    ClaudeHookEvent, DomainError, HookTargetId, HookVerdict, Redacted, RuleId, ScopeProof,
    Sha256Digest, TerminalSafe, encode_claude_ask, encode_claude_deny,
};
use http_body_util::{BodyExt, Full, Limited};
use hyper::body::{Body, Bytes, Incoming};
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper_util::rt::TokioIo;
use ring::rand::{SecureRandom, SystemRandom};
use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};
use tokio::net::TcpSocket;
use tokio::sync::{Semaphore, watch};
use tokio::task::JoinSet;
use tokio::time::Sleep;

use crate::engine::{
    Engine, FAILURE_REASON, MAX_ACTIVE_CONNS, REQUEST_TIMEOUT, drain, server_error, shutdown_signal,
};
use crate::tls::Rotation;

const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(2);
const IDLE_TIMEOUT: Duration = Duration::from_secs(90);
const MAX_HEADER_BYTES: usize = 8192;
const MAX_HEADERS: usize = 32;
const TOKEN_NAME: &str = "hook.token";

type Reply = Response<Full<Bytes>>;

fn bearer(root: &Path) -> Result<Sha256Digest, DomainError> {
    if let Some(value) = std::env::var_os("AGENT_GEN_HOOK_TOKEN") {
        let token = value
            .into_string()
            .map_err(|_| server_error("Invalid hook bearer token"))?;
        if token.is_empty()
            || token.len() > 1024
            || !token.bytes().all(|byte| byte.is_ascii_graphic())
        {
            return Err(server_error("Invalid hook bearer token"));
        }
        return Ok(Redacted::from_string(token).sha256_digest());
    }
    reject_worktree(root)?;
    let root = WriteRoot::create(root)?;
    reject_worktree(root.reader().path())?;
    let lock = root.lock(OsStr::new("token.lock"))?;
    let name = OsStr::new(TOKEN_NAME);
    let token = if let Some(bytes) = root.reader().read_optional(name, 64, true)? {
        let text = String::from_utf8(bytes)
            .map_err(|_| server_error("Invalid stored hook bearer token"))?;
        if text.len() != 64 || !text.bytes().all(|byte| byte.is_ascii_hexdigit()) {
            return Err(server_error("Invalid stored hook bearer token"));
        }
        Redacted::from_string(text)
    } else {
        let mut bytes = [0_u8; 32];
        SystemRandom::new()
            .fill(&mut bytes)
            .map_err(|_| server_error("Cannot generate hook bearer token"))?;
        let token = Redacted::from_string(bytes.iter().fold(
            String::with_capacity(64),
            |mut text, byte| {
                use std::fmt::Write;
                let _ = write!(text, "{byte:02x}");
                text
            },
        ));
        token.with_exposed(&ScopeProof::mint_for_authorized_sink(), |secret| {
            root.atomic_write(name, secret.as_bytes(), &lock)
        })?;
        token
    };
    Ok(token.sha256_digest())
}

struct Application {
    engine: Arc<Engine>,
    host: String,
    bearer: Sha256Digest,
}

fn single(
    headers: &HeaderMap,
    name: header::HeaderName,
) -> Result<Option<&header::HeaderValue>, ()> {
    let all = headers.get_all(name);
    let mut entries = all.iter();
    let first = entries.next();
    if entries.next().is_some() {
        Err(())
    } else {
        Ok(first)
    }
}

fn response(status: StatusCode, json: String, close: bool) -> Reply {
    let mut response = Response::new(Full::new(Bytes::from(json)));
    *response.status_mut() = status;
    response.headers_mut().insert(
        header::CONTENT_TYPE,
        header::HeaderValue::from_static("application/json"),
    );
    if close {
        response.headers_mut().insert(
            header::CONNECTION,
            header::HeaderValue::from_static("close"),
        );
    }
    response
}

fn reject(status: StatusCode) -> Reply {
    response(status, "{}".into(), true)
}

fn authorize(app: &Application, request: &Request<impl Sized>) -> Result<(), StatusCode> {
    let headers = request.headers();
    let host = single(headers, header::HOST).ok().flatten();
    if host.is_none_or(|host| host.as_bytes() != app.host.as_bytes())
        || request
            .uri()
            .authority()
            .is_some_and(|authority| authority.as_str() != app.host)
        || (headers.contains_key(header::CONTENT_LENGTH)
            && headers.contains_key(header::TRANSFER_ENCODING))
    {
        return Err(StatusCode::FORBIDDEN);
    }
    let fetch_site = single(headers, header::HeaderName::from_static("sec-fetch-site"));
    if headers.contains_key(header::ORIGIN)
        || !fetch_site.is_ok_and(|site| site.is_none_or(|site| site.as_bytes() == b"none"))
    {
        return Err(StatusCode::FORBIDDEN);
    }
    let supplied = single(headers, header::AUTHORIZATION)
        .ok()
        .flatten()
        .and_then(|value| value.as_bytes().strip_prefix(b"Bearer "))
        .filter(|token| !token.is_empty());
    if !supplied.is_some_and(|token| Sha256Digest::compute(token) == app.bearer) {
        return Err(StatusCode::UNAUTHORIZED);
    }
    Ok(())
}

async fn handle<B>(app: &Application, request: Request<B>) -> Reply
where
    B: Body<Data = Bytes>,
    B::Error: Into<Box<dyn std::error::Error + Send + Sync>>,
{
    if let Err(status) = authorize(app, &request) {
        return reject(status);
    }
    let uri = request.uri();
    if request.method() != Method::POST || uri.query().is_some() {
        return reject(StatusCode::NOT_FOUND);
    }
    let Some((wire_event, id)) = uri
        .path()
        .strip_prefix("/v1/claude/")
        .and_then(|path| path.split_once('/'))
    else {
        return reject(StatusCode::NOT_FOUND);
    };
    let Ok(event) = ClaudeHookEvent::from_wire_name(wire_event) else {
        return reject(StatusCode::NOT_FOUND);
    };
    let Ok(id) = RuleId::new(id) else {
        return reject(StatusCode::NOT_FOUND);
    };
    let Some(route) = app
        .engine
        .route(HookTargetId::Claude, event.wire_name(), &id)
    else {
        return reject(StatusCode::NOT_FOUND);
    };
    let start = Instant::now();
    let (result, status) = match app.engine.permit().await {
        Ok(_permit) => {
            let body = Limited::new(request.into_body(), MAX_PAYLOAD_BYTES).collect();
            match tokio::time::timeout(REQUEST_TIMEOUT, body).await {
                Ok(Ok(body)) => (
                    app.engine.evaluate(route, &body.to_bytes()),
                    StatusCode::BAD_REQUEST,
                ),
                Ok(Err(error)) if error.is::<http_body_util::LengthLimitError>() => (
                    Err(server_error("Hook body exceeds size limit")),
                    StatusCode::PAYLOAD_TOO_LARGE,
                ),
                Ok(Err(_)) => (
                    Err(server_error("Cannot read hook request body")),
                    StatusCode::BAD_REQUEST,
                ),
                Err(_) => (
                    Err(server_error("Hook body read deadline exceeded")),
                    StatusCode::REQUEST_TIMEOUT,
                ),
            }
        }
        Err(error) => (Err(error), StatusCode::SERVICE_UNAVAILABLE),
    };
    app.engine.record(route, start, &result);
    let (json, close) = match result {
        Ok(HookVerdict::Allow) => (Ok("{}".to_owned()), false),
        Ok(HookVerdict::Ask { reason }) => (encode_claude_ask(event, &reason), false),
        Ok(HookVerdict::Block { reason }) => (encode_claude_deny(event, &reason), false),
        Err(_) if route.rule.fail_closed => (encode_claude_deny(event, FAILURE_REASON), true),
        Err(_) => return reject(status),
    };
    match json {
        Ok(json) => response(StatusCode::OK, json, close),
        Err(_) if route.rule.fail_closed => match encode_claude_deny(event, FAILURE_REASON) {
            Ok(json) => response(StatusCode::OK, json, true),
            Err(_) => reject(StatusCode::INTERNAL_SERVER_ERROR),
        },
        Err(_) => reject(StatusCode::INTERNAL_SERVER_ERROR),
    }
}

// Keep pipelined bytes in the staging buffer until Hyper completes the current
// request. Its parser still validates every header and all body framing.
#[derive(Default)]
struct ReadPhase {
    generation: AtomicU64,
    body_bytes: AtomicU64,
}

struct HeaderIo<S> {
    io: S,
    phase: Arc<ReadPhase>,
    generation: u64,
    timer: Pin<Box<Sleep>>,
    reading_head: bool,
    head_complete: bool,
    head_window: u32,
    body_remaining: u64,
    staging: Box<[u8; MAX_HEADER_BYTES]>,
    start: usize,
    end: usize,
}

impl<S: AsyncRead + Unpin> AsyncRead for HeaderIo<S> {
    fn poll_read(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<std::io::Result<()>> {
        let this = self.get_mut();
        let generation = this.phase.generation.load(Ordering::Relaxed);
        let header_phase = generation.is_multiple_of(2);
        if generation != this.generation {
            this.generation = generation;
            if header_phase {
                this.head_complete = false;
                this.head_window = 0;
                this.reading_head = false;
                this.timer
                    .as_mut()
                    .reset(tokio::time::Instant::now() + IDLE_TIMEOUT);
            } else {
                this.body_remaining = this.phase.body_bytes.load(Ordering::Relaxed);
            }
        }
        if header_phase && this.timer.as_mut().poll(cx).is_ready() {
            return Poll::Ready(Err(std::io::ErrorKind::TimedOut.into()));
        }
        if (header_phase && this.head_complete) || (!header_phase && this.body_remaining == 0) {
            return Poll::Pending;
        }
        if this.start == this.end {
            let mut input = ReadBuf::new(this.staging.as_mut());
            std::task::ready!(Pin::new(&mut this.io).poll_read(cx, &mut input))?;
            this.start = 0;
            this.end = input.filled().len();
            if this.end == 0 {
                return Poll::Ready(Ok(()));
            }
        }
        let bytes = &this.staging[this.start..this.end];
        let mut count = bytes.len().min(buf.remaining());
        if header_phase {
            if !this.reading_head {
                this.reading_head = true;
                this.timer
                    .as_mut()
                    .reset(tokio::time::Instant::now() + REQUEST_TIMEOUT);
            }
            for (index, byte) in bytes[..count].iter().enumerate() {
                if *byte == b'\n' && this.head_window as u8 != b'\r' {
                    return Poll::Ready(Err(std::io::ErrorKind::InvalidData.into()));
                }
                this.head_window = (this.head_window << 8) | u32::from(*byte);
                if this.head_window == u32::from_be_bytes(*b"\r\n\r\n") {
                    this.head_complete = true;
                    count = index + 1;
                    break;
                }
            }
        } else if this.body_remaining != u64::MAX {
            count = count.min(usize::try_from(this.body_remaining).unwrap_or(usize::MAX));
            this.body_remaining -= count as u64;
        }
        buf.put_slice(&bytes[..count]);
        this.start += count;
        Poll::Ready(Ok(()))
    }
}

impl<S: AsyncWrite + Unpin> AsyncWrite for HeaderIo<S> {
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        bytes: &[u8],
    ) -> Poll<std::io::Result<usize>> {
        Pin::new(&mut self.io).poll_write(cx, bytes)
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.io).poll_flush(cx)
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.io).poll_shutdown(cx)
    }
}

async fn connection<S: AsyncRead + AsyncWrite + Unpin>(
    io: S,
    app: Arc<Application>,
    mut stop: watch::Receiver<bool>,
) {
    let phase = Arc::new(ReadPhase::default());
    let stream = HeaderIo {
        io,
        phase: Arc::clone(&phase),
        generation: 0,
        timer: Box::pin(tokio::time::sleep(REQUEST_TIMEOUT)),
        reading_head: true,
        head_complete: false,
        head_window: 0,
        body_remaining: 0,
        staging: Box::new([0; MAX_HEADER_BYTES]),
        start: 0,
        end: 0,
    };
    let service = service_fn(move |request: Request<Incoming>| {
        let app = Arc::clone(&app);
        let phase = Arc::clone(&phase);
        // Hyper can poll the connection for body bytes before polling the
        // service future. Publish the body extent as part of Service::call.
        let bytes = request.body().size_hint().exact();
        phase
            .body_bytes
            .store(bytes.unwrap_or(u64::MAX), Ordering::Relaxed);
        phase.generation.fetch_add(1, Ordering::Relaxed);
        async move {
            let mut output = handle(&app, request).await;
            if bytes.is_none() {
                // Chunked bodies can contain read-ahead bytes. Close after the
                // response because the next head is not a fresh idle read.
                output.headers_mut().insert(
                    header::CONNECTION,
                    header::HeaderValue::from_static("close"),
                );
            }
            phase.generation.fetch_add(1, Ordering::Relaxed);
            Ok::<_, std::convert::Infallible>(output)
        }
    });
    let mut builder = http1::Builder::new();
    builder
        .keep_alive(true)
        .max_headers(MAX_HEADERS)
        .max_buf_size(MAX_HEADER_BYTES)
        .max_header_size(MAX_HEADER_BYTES)
        .header_read_timeout(None);
    let mut connection = std::pin::pin!(builder.serve_connection(TokioIo::new(stream), service));
    tokio::select! {
        _ = &mut connection => {}
        _ = stop.changed() => {
            connection.as_mut().graceful_shutdown();
            let _ = connection.await;
        }
    }
}

fn log_rotation_warning(error: &DomainError) {
    let reason = error.reason_code().as_str();
    let message = TerminalSafe::new(error.message());
    tracing::warn!(
        reason_code = reason,
        error = %message,
        "TLS certificate rotation failed; retaining active certificate"
    );
    let _ = std::io::Write::write_fmt(
        &mut std::io::stderr().lock(),
        format_args!(
            "warning: TLS certificate rotation failed ({reason}: {message}); retaining active certificate\n"
        ),
    );
}

fn try_rotate_tls(rotation: &Rotation) {
    if let Err(error) = rotation.rotate(false) {
        log_rotation_warning(&error);
    }
}

async fn accept_loop(
    listener: tokio::net::TcpListener,
    app: Arc<Application>,
    rotation: Option<Arc<Rotation>>,
    rotation_interval: Duration,
    shutdown: impl std::future::Future<Output = Result<(), DomainError>>,
) -> Result<(), DomainError> {
    let acceptor = rotation
        .as_ref()
        .map(|rotation| rotation.acceptor())
        .transpose()?;
    let capacity = Arc::new(Semaphore::new(MAX_ACTIVE_CONNS));
    let (sender, receiver) = watch::channel(false);
    let mut tasks = JoinSet::new();
    let mut shutdown = std::pin::pin!(shutdown);
    let mut rotation_timer = tokio::time::interval(rotation_interval);
    rotation_timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    let result = loop {
        let permit = tokio::select! {
            result = &mut shutdown => break result,
            _ = tasks.join_next(), if !tasks.is_empty() => continue,
            _ = rotation_timer.tick(), if rotation.is_some() => {
                if let Some(rotation) = &rotation {
                    try_rotate_tls(rotation);
                }
                continue;
            }
            permit = Arc::clone(&capacity).acquire_owned() => permit.map_err(|_| server_error("Hook listener closed"))?,
        };
        let (stream, _) = tokio::select! {
            result = &mut shutdown => break result,
            _ = rotation_timer.tick(), if rotation.is_some() => {
                if let Some(rotation) = &rotation {
                    try_rotate_tls(rotation);
                }
                continue;
            }
            incoming = listener.accept() => incoming.map_err(|_| server_error("Cannot accept loopback hook connection"))?,
        };
        if stream.set_nodelay(true).is_err() {
            continue;
        }
        let acceptor = acceptor.clone();
        let app = Arc::clone(&app);
        let stop = receiver.clone();
        tasks.spawn(async move {
            let _permit = permit;
            if let Some(acceptor) = acceptor {
                if let Ok(Ok(stream)) =
                    tokio::time::timeout(HANDSHAKE_TIMEOUT, acceptor.accept(stream)).await
                {
                    connection(stream, app, stop).await;
                }
            } else {
                connection(stream, app, stop).await;
            }
        });
    };
    drop(listener);
    let _ = sender.send(true);
    drain(&mut tasks).await;
    result
}

pub(crate) async fn serve(
    bind: SocketAddr,
    plain: bool,
    material: &Path,
    engine: Arc<Engine>,
) -> Result<(), DomainError> {
    let socket = if bind.is_ipv4() {
        TcpSocket::new_v4()
    } else {
        TcpSocket::new_v6()
    }
    .map_err(|_| server_error("Cannot create loopback hook listener"))?;
    socket
        .bind(bind)
        .map_err(|_| server_error("Cannot bind loopback hook listener"))?;
    let address = socket
        .local_addr()
        .map_err(|_| server_error("Cannot inspect loopback hook listener"))?;
    let token = bearer(material)?;
    let rotation = if plain {
        None
    } else {
        Some(Rotation::open(material)?)
    };
    let listener = socket
        .listen(MAX_ACTIVE_CONNS as u32)
        .map_err(|_| server_error("Cannot listen for loopback hooks"))?;
    eprintln!("agent-gen-hooks listening on {address}");
    let app = Arc::new(Application {
        engine,
        host: address.to_string(),
        bearer: token,
    });
    accept_loop(
        listener,
        app,
        rotation,
        Duration::from_secs(3600),
        shutdown_signal(),
    )
    .await
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]

    use super::*;

    fn app() -> Application {
        let rules = [
            ("PreToolUse", "pre_tool_use"),
            ("PermissionRequest", "permission_request"),
            ("Stop", "stop"),
            ("UserPromptSubmit", "user_prompt_submit"),
        ]
        .into_iter()
        .enumerate()
        .map(|(index, (wire, event))| {
            serde_json::json!({
                "rule_id": format!("case-r{index}"),
                "event": {"kind":"canonical", "event":event},
                "wire_events":{"claude":wire}, "fail_closed":true, "timeout_ms":500, "matcher":null,
                "policy":{"action":"block", "reason":"Test rule", "tools":[], "command_regex":[],
                    "path_globs":[], "prompt_regex":["fixture"], "scan_secrets":false,
                    "scan_hidden_unicode":false, "hidden_unicode_severity":"critical"}
            })
        })
        .collect::<Vec<_>>();
        let ir = serde_json::json!({
            "schema_version":"hook-policy/v1", "bundle_name":"case", "ir_generator_version":"1.0.0", "rules":rules,
        });
        let evaluator =
            hook_policy::HookPolicyEvaluator::from_ir_json_bytes(&serde_json::to_vec(&ir).unwrap())
                .unwrap();
        Application {
            engine: Engine::new(evaluator, crate::telemetry::Telemetry::default()),
            host: "127.0.0.1:4000".to_owned(),
            bearer: Sha256Digest::compute(b"test-only"),
        }
    }

    async fn check_deny(app: &Application, event: ClaudeHookEvent, index: usize) {
        let input = Request::post(format!("/v1/claude/{}/case-r{index}", event.wire_name()))
            .header(header::HOST, &app.host)
            .header(header::AUTHORIZATION, "Bearer test-only")
            .body(Full::from(Bytes::from_static(b"{}")))
            .unwrap();
        let reply = handle(app, input).await;
        assert_eq!(reply.status(), StatusCode::OK);
        let json = reply.into_body().collect().await.unwrap().to_bytes();
        assert_eq!(json, encode_claude_deny(event, FAILURE_REASON).unwrap());
    }

    #[tokio::test]
    async fn overload_and_panic_use_all_fail_closed_event_shapes() {
        let app = app();
        let events = [
            ClaudeHookEvent::PreToolUse,
            ClaudeHookEvent::PermissionRequest,
            ClaudeHookEvent::Stop,
            ClaudeHookEvent::UserPromptSubmit,
        ];
        let mut load = Vec::new();
        for _ in 0..64 {
            load.push(app.engine.permit().await.unwrap());
        }
        for (index, event) in events.into_iter().enumerate() {
            check_deny(&app, event, index).await;
        }
        drop(load);
        app.engine.panic_evaluator.store(true, Ordering::Relaxed);
        for (index, event) in events.into_iter().enumerate() {
            check_deny(&app, event, index).await;
        }
    }

    #[tokio::test]
    async fn cert_rotation_failure_retains_active_cert_and_keeps_accepting() {
        use rustls::pki_types::{CertificateDer, ServerName, pem::PemObject};
        use std::os::unix::fs::DirBuilderExt;
        use tokio::io::{AsyncReadExt, AsyncWriteExt};

        struct TempDir(std::path::PathBuf);
        impl Drop for TempDir {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(&self.0);
            }
        }

        let dir = std::env::temp_dir().join(format!(
            "hook-http-rot-err-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
        let dir = TempDir(dir);

        let rotation = Rotation::open(&dir.0).unwrap();
        let initial_cert = rotation.current_cert_der();

        let socket = TcpSocket::new_v4().unwrap();
        socket.bind("127.0.0.1:0".parse().unwrap()).unwrap();
        let address = socket.local_addr().unwrap();
        let listener = socket.listen(16).unwrap();

        let mut test_app = app();
        test_app.host = address.to_string();
        let test_app = Arc::new(test_app);

        let (stop_tx, stop_rx) = tokio::sync::oneshot::channel::<()>();
        let server_task = tokio::spawn(accept_loop(
            listener,
            test_app,
            Some(Arc::clone(&rotation)),
            Duration::from_millis(20),
            async move {
                let _ = stop_rx.await;
                Ok(())
            },
        ));

        let ca = CertificateDer::from_pem_file(dir.0.join("ca.pem")).unwrap();
        let mut roots = rustls::RootCertStore::empty();
        roots.add(ca).unwrap();
        let client_cfg = rustls::ClientConfig::builder_with_provider(Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_protocol_versions(&[&rustls::version::TLS13])
        .unwrap()
        .with_root_certificates(roots)
        .with_no_client_auth();
        let connector = tokio_rustls::TlsConnector::from(Arc::new(client_cfg));

        let probe = || {
            let connector = connector.clone();
            async move {
                let tcp = tokio::net::TcpStream::connect(address).await.unwrap();
                let mut tls = connector
                    .connect(ServerName::IpAddress(address.ip().into()), tcp)
                    .await
                    .unwrap();
                let peer_cert = tls.get_ref().1.peer_certificates().unwrap()[0].clone();
                let req = format!(
                    "POST /v1/claude/PreToolUse/case-r0 HTTP/1.1\r\nHost: {address}\r\nAuthorization: Bearer test-only\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
                );
                tls.write_all(req.as_bytes()).await.unwrap();
                tls.flush().await.unwrap();
                let mut buf = Vec::new();
                tls.read_to_end(&mut buf).await.unwrap();
                let text = String::from_utf8(buf).unwrap();
                assert!(text.starts_with("HTTP/1.1 200 OK"), "{text}");
                peer_cert
            }
        };

        assert_eq!(probe().await, initial_cert);

        // Corrupt CA key so rotation.rotate(false) fails on subsequent timer ticks.
        std::fs::write(dir.0.join("ca.key"), b"corrupt-pem-key").unwrap();
        rotation.force_due_for_test();
        assert!(rotation.rotate(false).is_err());

        // Allow multiple rotation timer ticks to execute and fail non-fatally.
        tokio::time::sleep(Duration::from_millis(80)).await;
        assert!(
            !server_task.is_finished(),
            "accept loop must survive TLS rotation failure"
        );
        assert_eq!(rotation.current_cert_der(), initial_cert);

        // New TLS connections must still succeed using the retained active certificate.
        assert_eq!(probe().await, initial_cert);

        let _ = stop_tx.send(());
        server_task.await.unwrap().unwrap();
    }
}
