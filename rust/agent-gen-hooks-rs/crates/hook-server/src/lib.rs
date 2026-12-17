#![forbid(unsafe_code)]
#![deny(unreachable_pub)]

//! Multi-transport async hook policy daemon and management library.

#[cfg(not(unix))]
compile_error!("hook-server supports POSIX (Unix) targets only.");

pub use hook_ipc;
pub use hook_policy;

mod cli;
mod engine;
mod http;
mod ndjson;
mod telemetry;
mod tls;

pub use cli::main_cli;
