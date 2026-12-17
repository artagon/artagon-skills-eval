use std::ffi::OsString;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::{Duration, Instant};

use clap::{Args, Parser, Subcommand, ValueEnum};
use hook_ipc::{
    FrameRequest, connect_authenticated, default_socket, default_trust_path, load_policy, pin,
    read_bounded, socket_path,
};
use hook_policy::{
    BundleName, DomainError, HookPolicyEvaluator, LoopbackBindAddr, ReasonCode, TerminalSafe,
    TrustPinKind, UnixSocketPath, to_terminal_safe_json_string,
};
use serde::Serialize;

use crate::{
    engine::{Engine, io_error},
    http, ndjson,
    telemetry::Telemetry,
    tls,
};

#[derive(Parser)]
#[command(
    name = "agent-gen-hooks",
    version,
    about,
    disable_help_subcommand = true
)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Serve a policy IR over UDS, stdio, or loopback HTTP(S).
    Serve(Serve),
    /// Evaluate one hook through the synchronous transport client.
    Dispatch,
    /// Preview or persist a user-scope trust pin.
    Pin(PinArgs),
    /// Validate and verify a compiled policy IR.
    Verify(PolicyArgs),
    /// Evaluate one NDJSON request from stdin against a policy IR.
    Eval(PolicyArgs),
    /// Check that a user-owned server accepts authenticated connections.
    Status(StatusArgs),
}

#[derive(Args)]
struct PolicyArgs {
    #[arg(long)]
    ir: PathBuf,
    #[arg(long)]
    hook_allowlist: Option<PathBuf>,
    #[arg(long)]
    project_root: Option<PathBuf>,
    #[arg(long)]
    output_root: Option<PathBuf>,
    #[arg(long)]
    allow_unpinned_ir: bool,
    #[arg(long, value_enum, default_value_t = Format::Text)]
    format: Format,
}

impl PolicyArgs {
    fn evaluator(&self) -> Result<HookPolicyEvaluator, DomainError> {
        let roots: Vec<_> = self
            .project_root
            .as_deref()
            .into_iter()
            .chain(self.output_root.as_deref())
            .collect();
        let ir = load_policy(
            &self.ir,
            self.hook_allowlist.as_deref(),
            &roots,
            self.allow_unpinned_ir,
        )?;
        HookPolicyEvaluator::compile(&ir)
    }
}

#[derive(Clone, Copy, ValueEnum)]
enum Format {
    Text,
    Json,
}

#[derive(Clone, Copy, ValueEnum)]
enum Transport {
    Uds,
    Stdio,
    Https,
    Http,
}

#[derive(Args)]
struct Serve {
    #[command(flatten)]
    policy: PolicyArgs,
    #[arg(long, value_enum, default_value_t = Transport::Uds)]
    transport: Transport,
    #[arg(long)]
    socket: Option<PathBuf>,
    #[arg(long)]
    bind: Option<String>,
    #[arg(long)]
    allow_loopback_http: bool,
    #[arg(long)]
    tls_dir: Option<PathBuf>,
    #[arg(long)]
    telemetry_jsonl: Option<PathBuf>,
    #[arg(long)]
    telemetry_otlp: Option<String>,
}

#[derive(Clone, Copy, ValueEnum)]
enum PinKind {
    Bundle,
    PolicyIr,
}

#[derive(Args)]
struct PinArgs {
    #[arg(required = true)]
    paths: Vec<PathBuf>,
    #[arg(long, value_enum, default_value_t = PinKind::PolicyIr)]
    kind: PinKind,
    #[arg(long)]
    name: Option<String>,
    #[arg(long)]
    write: bool,
    #[arg(long)]
    hook_allowlist: Option<PathBuf>,
    #[arg(long)]
    project_root: Option<PathBuf>,
    #[arg(long)]
    output_root: Option<PathBuf>,
    #[arg(long, value_enum, default_value_t = Format::Text)]
    format: Format,
}

#[derive(Args)]
struct StatusArgs {
    #[arg(long)]
    socket: Option<PathBuf>,
    #[arg(long)]
    verify_server_pid: bool,
    #[arg(long, value_enum, default_value_t = Format::Text)]
    format: Format,
}

fn resolve_socket(path: Option<&Path>) -> Result<UnixSocketPath, DomainError> {
    path.map_or_else(default_socket, socket_path)
}

fn invoke_runtime<T>(
    future: impl Future<Output = Result<T, DomainError>>,
) -> Result<T, DomainError> {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .map_err(|_| DomainError::internal("Cannot start hook server runtime"))?;
    let result = runtime.block_on(future);
    // A stdio server can receive a shutdown signal while its blocking stdin is still open.
    runtime.shutdown_background();
    result
}

fn raise_nofile() {
    use rustix::process::{Resource, Rlimit, getrlimit, setrlimit};
    let limit = getrlimit(Resource::Nofile);
    let requested = limit.maximum.unwrap_or(1024).min(1024);
    if limit.current.is_some_and(|current| current < requested) {
        let _ = setrlimit(
            Resource::Nofile,
            Rlimit {
                current: Some(requested),
                maximum: limit.maximum,
            },
        );
    }
}

fn policy_error(message: &'static str) -> DomainError {
    DomainError::policy(ReasonCode::PolicyViolation, message)
}

async fn serve(args: Serve) -> Result<(), DomainError> {
    raise_nofile();
    let bind = match args.transport {
        Transport::Http | Transport::Https => {
            if matches!(args.transport, Transport::Http) && !args.allow_loopback_http {
                return Err(policy_error(
                    "Plain loopback HTTP requires --allow-loopback-http",
                ));
            }
            if args.socket.is_some() {
                return Err(policy_error("--socket requires UDS transport"));
            }
            let bind = LoopbackBindAddr::parse(args.bind.as_deref().unwrap_or("127.0.0.1:8735"))?;
            if !matches!(bind.ip().to_string().as_str(), "127.0.0.1" | "::1") {
                return Err(policy_error(
                    "Hook HTTP transport requires 127.0.0.1 or ::1",
                ));
            }
            Some(bind.as_socket_addr())
        }
        Transport::Uds | Transport::Stdio => {
            if args.bind.is_some() || args.allow_loopback_http || args.tls_dir.is_some() {
                return Err(policy_error(
                    "Network transport flags require HTTP or HTTPS",
                ));
            }
            if matches!(args.transport, Transport::Stdio) && args.socket.is_some() {
                return Err(policy_error("--socket requires UDS transport"));
            }
            None
        }
    };
    let evaluator = args.policy.evaluator()?;
    let engine = Engine::new(
        evaluator,
        Telemetry::new(
            args.telemetry_jsonl.as_deref(),
            args.telemetry_otlp.as_deref(),
        )?,
    );
    match args.transport {
        Transport::Uds => {
            ndjson::uds(
                &resolve_socket(args.socket.as_deref())?,
                args.socket.is_none(),
                engine,
            )
            .await
        }
        Transport::Stdio => ndjson::stdio(engine).await,
        Transport::Https | Transport::Http => {
            let material = args.tls_dir.map_or_else(tls::default_dir, Ok)?;
            let bind = bind.ok_or_else(|| DomainError::internal("Missing loopback address"))?;
            http::serve(
                bind,
                matches!(args.transport, Transport::Http),
                &material,
                engine,
            )
            .await
        }
    }
}

fn stdout(text: &str) -> Result<(), DomainError> {
    writeln!(anstream::AutoStream::never(io::stdout().lock()), "{text}")
        .map_err(|_| io_error("Cannot write hook command output"))
}

fn color_choice() -> anstream::ColorChoice {
    if std::env::var_os("NO_COLOR").is_some_and(|value| !value.is_empty()) {
        anstream::ColorChoice::Never
    } else if std::env::var_os("FORCE_COLOR").is_some_and(|value| !value.is_empty() && value != "0")
    {
        anstream::ColorChoice::Always
    } else {
        anstream::ColorChoice::Auto
    }
}

fn emit(format: Format, text: &str, json: &impl Serialize) -> Result<(), DomainError> {
    match format {
        Format::Text => stdout(TerminalSafe::new(text).as_str()),
        Format::Json => stdout(&to_terminal_safe_json_string(json)?),
    }
}

fn run(command: Command) -> Result<(), DomainError> {
    match command {
        Command::Serve(args) => invoke_runtime(serve(args)),
        Command::Dispatch => Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Use dispatch as the first command",
        )),
        Command::Pin(args) => {
            let store = args.hook_allowlist.map_or_else(default_trust_path, Ok)?;
            let name = args.name.as_deref().map(BundleName::new).transpose()?;
            let kind = match args.kind {
                PinKind::Bundle => TrustPinKind::Bundle,
                PinKind::PolicyIr => TrustPinKind::PolicyIr,
            };
            let roots: Vec<_> = args
                .project_root
                .as_deref()
                .into_iter()
                .chain(args.output_root.as_deref())
                .collect();
            let pins = pin(&args.paths, kind, name, &store, &roots, args.write)?;
            let summary = if args.write {
                "Trust pins saved"
            } else {
                "Trust pin preview"
            };
            match args.format {
                Format::Text => {
                    stdout(summary)?;
                    for pin in pins {
                        emit(
                            Format::Text,
                            &format!("{} {}", pin.bundle.as_str(), pin.sha256.to_hex()),
                            &(),
                        )?;
                    }
                    Ok(())
                }
                Format::Json => emit(
                    args.format,
                    summary,
                    &serde_json::json!({"written": args.write, "pins": pins}),
                ),
            }
        }
        Command::Verify(args) => {
            let evaluator = args.evaluator()?;
            let message = if args.allow_unpinned_ir {
                "Policy IR valid (pin check bypassed)"
            } else {
                "Policy IR verified"
            };
            emit(
                args.format,
                message,
                &serde_json::json!({"ok": true, "pinned": !args.allow_unpinned_ir, "bundle": evaluator.bundle_name()}),
            )
        }
        Command::Eval(args) => {
            let evaluator = args.evaluator()?;
            let payload = read_bounded(io::stdin().lock(), hook_ipc::MAX_FRAME_BYTES)?;
            FrameRequest::decode(&payload)?;
            let engine = Engine::new(evaluator, Telemetry::default());
            let result = invoke_runtime(async { Ok(engine.frame(&payload).await) })?;
            stdout(&to_terminal_safe_json_string(&result)?)
        }
        Command::Status(args) => {
            let deadline = Instant::now() + Duration::from_millis(250);
            let path = resolve_socket(args.socket.as_deref())?;
            connect_authenticated(&path, args.verify_server_pid, deadline)?;
            emit(
                args.format,
                "Hook server active",
                &serde_json::json!({"active": true}),
            )
        }
    }
}

pub fn main_cli(args: impl IntoIterator<Item = OsString>) -> ExitCode {
    std::panic::set_hook(Box::new(|_| {}));
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let args = std::iter::once(OsString::from("agent-gen-hooks")).chain(args);
        let cli = match Cli::try_parse_from(args) {
            Ok(cli) => cli,
            Err(error)
                if matches!(
                    error.kind(),
                    clap::error::ErrorKind::DisplayHelp | clap::error::ErrorKind::DisplayVersion
                ) =>
            {
                return stdout(&error.to_string());
            }
            Err(_) => {
                return Err(DomainError::validation(
                    ReasonCode::ValidationFailed,
                    "Invalid hook command arguments. Run --help for syntax.",
                ));
            }
        };
        run(cli.command)
    }))
    .unwrap_or_else(|_| Err(DomainError::internal("Hook command panicked")));
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            let _ = writeln!(
                anstream::AutoStream::new(io::stderr().lock(), color_choice()),
                "\x1b[31m{}\x1b[0m: {}",
                error.reason_code(),
                TerminalSafe::new(error.message())
            );
            ExitCode::from(error.exit_code().as_u8())
        }
    }
}
