#![forbid(unsafe_code)]
#![deny(unreachable_pub)]

//! Synchronous hook dispatch entry point.

#[cfg(not(unix))]
compile_error!("agent-gen-hook-dispatch supports POSIX (Unix) targets only.");

fn main() -> std::process::ExitCode {
    hook_ipc::dispatch_main(std::env::args_os().skip(1))
}
