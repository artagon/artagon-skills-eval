#![forbid(unsafe_code)]
#![deny(unreachable_pub)]

//! `agent-gen-hooks` CLI entry point.

#[cfg(not(unix))]
compile_error!("agent-gen-hooks supports POSIX (Unix) targets only.");

fn main() -> std::process::ExitCode {
    let mut args = std::env::args_os();
    let _ = args.next();
    match args.next() {
        Some(command) if command == "dispatch" => hook_ipc::dispatch_main(args),
        command => hook_server::main_cli(command.into_iter().chain(args)),
    }
}
