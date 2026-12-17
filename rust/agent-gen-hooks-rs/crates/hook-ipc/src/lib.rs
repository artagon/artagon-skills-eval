#![forbid(unsafe_code)]
#![deny(unreachable_pub)]

//! Synchronous POSIX IPC, confined filesystem primitives, peer-credential verification,
//! and `agent-gen-hook-dispatch` support.

#[cfg(not(any(target_os = "linux", target_os = "macos")))]
compile_error!("hook-ipc supports Linux and macOS.");

mod dispatch;
mod fs;
#[cfg(feature = "client-http")]
mod https;
mod socket;
mod trust;
mod wire;

pub use dispatch::dispatch_main;
pub use fs::{FileLock, ReadRoot, WriteRoot, check_root_ancestors, read_bounded, read_file};
pub use hook_policy;
pub use socket::{BoundSocket, PeerCred, connect_authenticated, default_socket, socket_path};
pub use trust::{
    Pin, check_trust_scope, default_trust_path, load_policy, load_trust, pin, reject_worktree,
};
pub use wire::{FrameRequest, FrameResponse, WireVerdict};

pub fn runtime_base() -> Result<std::path::PathBuf, hook_policy::DomainError> {
    #[cfg(target_os = "linux")]
    const KEY: &str = "XDG_RUNTIME_DIR";
    #[cfg(target_os = "macos")]
    const KEY: &str = "TMPDIR";
    let base = std::env::var_os(KEY)
        .map(std::path::PathBuf::from)
        .filter(|path| path.is_absolute())
        .ok_or_else(|| fs::io_error("Set an absolute platform runtime directory"))?;
    Ok(base)
}

/// Maximum wire payload size accepted on UDS / stdio / HTTP hook transports (`256 KiB`).
pub const MAX_PAYLOAD_BYTES: usize = hook_policy::MAX_PAYLOAD_BYTES;

/// Overhead reserved for the versioned NDJSON `FrameRequest`/`FrameResponse` envelope
/// around a full `MAX_PAYLOAD_BYTES` hook payload (`1 KiB`).
pub const MAX_FRAME_OVERHEAD_BYTES: usize = 1024;

/// Maximum NDJSON line size (excluding trailing `\n`) on UDS / stdio hook transports
/// (`MAX_PAYLOAD_BYTES + MAX_FRAME_OVERHEAD_BYTES` = `263,168` bytes).
pub const MAX_FRAME_BYTES: usize = MAX_PAYLOAD_BYTES + MAX_FRAME_OVERHEAD_BYTES;
