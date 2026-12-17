use std::ffi::OsStr;
use std::io::{Read, Write};
use std::os::fd::AsFd;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::Path;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use hook_policy::{DomainError, ReasonCode, UnixSocketPath};
use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::fs::{FileType, Stat};
use rustix::io::Errno;
use rustix::net::{self, AddressFamily, SocketAddrUnix, SocketType};
use rustix::process::geteuid;
use serde::{Deserialize, Serialize};

use crate::fs::{
    FileLock, ReadRoot, WriteRoot, absolute, identity, parent_and_name, path_error, server_error,
};

const META_NAME: &str = "h.meta";
const LOCK_NAME: &str = "h.lock";

pub fn socket_path(path: &Path) -> Result<UnixSocketPath, DomainError> {
    let path = absolute(path)?;
    let text = path
        .to_str()
        .ok_or_else(|| path_error("Socket path must be UTF-8"))?;
    UnixSocketPath::new(text)
}

pub fn default_socket() -> Result<UnixSocketPath, DomainError> {
    socket_path(&crate::runtime_base()?.join("ag/h.sock"))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PeerCred {
    pub uid: u32,
    pub gid: u32,
    pub pid: i32,
}

impl PeerCred {
    pub fn from_stream(stream: &UnixStream) -> Result<Self, DomainError> {
        #[cfg(target_os = "linux")]
        {
            let cred = net::sockopt::socket_peercred(stream)
                .map_err(|_| server_error("Cannot authenticate hook server peer"))?;
            Ok(Self {
                uid: cred.uid.as_raw(),
                gid: cred.gid.as_raw(),
                pid: cred.pid.as_raw_nonzero().get(),
            })
        }
        #[cfg(target_os = "macos")]
        {
            use nix::sys::socket::{getsockopt, sockopt};
            let cred = getsockopt(stream, sockopt::LocalPeerCred)
                .map_err(|_| server_error("Cannot authenticate hook server peer"))?;
            let pid = getsockopt(stream, sockopt::LocalPeerPid)
                .map_err(|_| server_error("Cannot authenticate hook server PID"))?;
            let gid = *cred
                .groups()
                .first()
                .ok_or_else(|| server_error("Hook server peer has no group"))?;
            Ok(Self {
                uid: cred.uid(),
                gid,
                pid,
            })
        }
    }
}

pub(crate) fn check_socket(stat: &Stat) -> Result<(), DomainError> {
    if stat.st_uid != geteuid().as_raw()
        || FileType::from_raw_mode(stat.st_mode) != FileType::Socket
    {
        return Err(path_error("Hook endpoint must be a user-owned socket"));
    }
    Ok(())
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct SocketMeta {
    pid: u32,
    start_token: u64,
}

pub struct BoundSocket {
    listener: UnixListener,
    root: WriteRoot,
    name: std::ffi::OsString,
    id: (u64, u64),
    _lock: FileLock,
}

impl BoundSocket {
    pub fn bind(path: &UnixSocketPath, create_parent: bool) -> Result<Self, DomainError> {
        let (parent, name) = parent_and_name(path.as_path())?;
        let root = if create_parent {
            let base = crate::runtime_base()?;
            ReadRoot::open(&base, true)?;
            WriteRoot::create(parent)?
        } else {
            WriteRoot::open(parent)?
        };
        if name == OsStr::new(LOCK_NAME) || name == OsStr::new(META_NAME) {
            return Err(path_error("Socket path collides with server metadata"));
        }
        let lock = root.lock(OsStr::new(LOCK_NAME))?;
        root.reader().verify_path()?;
        root.unlink_socket(name)?;
        let listener = UnixListener::bind(path.as_path())
            .map_err(|_| server_error("Cannot bind hook socket"))?;
        let stat = root
            .reader()
            .stat(name)?
            .ok_or_else(|| server_error("Hook socket disappeared"))?;
        check_socket(&stat)?;
        let bound = Self {
            listener,
            root,
            name: name.to_owned(),
            id: identity(&stat),
            _lock: lock,
        };
        bound.root.set_socket_mode(name)?;
        bound.root.reader().verify_path()?;
        let meta = SocketMeta {
            pid: std::process::id(),
            start_token: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_err(|_| server_error("Cannot determine server start time"))?
                .as_secs(),
        };
        let bytes = serde_json::to_vec(&meta)
            .map_err(|_| DomainError::internal("Cannot encode server metadata"))?;
        bound
            .root
            .atomic_write(OsStr::new(META_NAME), &bytes, &bound._lock)?;
        Ok(bound)
    }

    pub fn listener(&self) -> &UnixListener {
        &self.listener
    }
}

impl Drop for BoundSocket {
    fn drop(&mut self) {
        if self
            .root
            .reader()
            .stat(&self.name)
            .ok()
            .flatten()
            .is_some_and(|stat| identity(&stat) == self.id)
        {
            let _ = self.root.unlink_socket(&self.name);
        }
    }
}

pub fn connect_authenticated(
    path: &UnixSocketPath,
    verify_pid: bool,
    deadline: Instant,
) -> Result<UnixStream, DomainError> {
    let (parent, name) = parent_and_name(path.as_path())?;
    let root = ReadRoot::open(parent, true)?;
    let stat = root
        .stat(name)?
        .ok_or_else(|| server_error("Hook socket does not exist"))?;
    check_socket(&stat)?;
    let address =
        SocketAddrUnix::new(path.as_path()).map_err(|_| path_error("Invalid socket address"))?;
    let fd = net::socket(AddressFamily::UNIX, SocketType::STREAM, None)
        .map_err(|_| server_error("Cannot open hook connection"))?;
    rustix::io::fcntl_setfd(&fd, rustix::io::FdFlags::CLOEXEC)
        .and_then(|()| rustix::fs::fcntl_setfl(&fd, rustix::fs::OFlags::NONBLOCK))
        .map_err(|_| server_error("Cannot configure hook connection"))?;
    remaining(deadline)?;
    match net::connect(&fd, &address) {
        Ok(()) => {}
        Err(Errno::INPROGRESS) => {
            wait(&fd, PollFlags::OUT, deadline)?;
            net::sockopt::socket_error(&fd)
                .and_then(|result| result)
                .map_err(|_| server_error("Cannot connect to hook server"))?;
        }
        Err(_) => return Err(server_error("Cannot connect to hook server")),
    }
    let stream = UnixStream::from(fd);
    let peer = PeerCred::from_stream(&stream)?;
    if peer.uid != geteuid().as_raw() {
        return Err(path_error("Hook server peer UID differs from current UID"));
    }
    if verify_pid {
        let bytes = root.read(OsStr::new(META_NAME), 1024, true)?;
        let meta: SocketMeta = serde_json::from_slice(&bytes)
            .map_err(|_| server_error("Invalid hook server metadata"))?;
        if peer.pid <= 0 || u32::try_from(peer.pid).ok() != Some(meta.pid) {
            return Err(path_error("Hook server peer PID differs from metadata"));
        }
    }
    root.verify_path()?;
    if root
        .stat(name)?
        .is_none_or(|after| identity(&stat) != identity(&after))
    {
        return Err(path_error("Hook socket changed during authentication"));
    }
    remaining(deadline)?;
    Ok(stream)
}

fn remaining(deadline: Instant) -> Result<Duration, DomainError> {
    deadline
        .checked_duration_since(Instant::now())
        .filter(|time| !time.is_zero())
        .ok_or_else(|| server_error("Hook dispatch deadline exceeded"))
}

fn wait(fd: &impl AsFd, flags: PollFlags, deadline: Instant) -> Result<(), DomainError> {
    loop {
        let duration = remaining(deadline)?;
        let timeout =
            Timespec::try_from(duration).map_err(|_| server_error("Invalid hook deadline"))?;
        match poll(&mut [PollFd::new(fd, flags)], Some(&timeout)) {
            Ok(0) => return Err(server_error("Hook dispatch deadline exceeded")),
            Ok(_) => return Ok(()),
            Err(Errno::INTR) => {}
            Err(_) => return Err(server_error("Cannot wait on hook socket")),
        }
    }
}

pub(crate) fn exchange(
    mut stream: UnixStream,
    request: &[u8],
    deadline: Instant,
) -> Result<Vec<u8>, DomainError> {
    let mut rest = request;
    while !rest.is_empty() {
        wait(&stream, PollFlags::OUT, deadline)?;
        match stream.write(rest) {
            Ok(n) if n > 0 => rest = &rest[n..],
            Err(error)
                if matches!(
                    error.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
                ) => {}
            _ => return Err(server_error("Cannot write hook request")),
        }
    }
    let mut bytes = Vec::new();
    let mut buffer = [0; 8192];
    loop {
        wait(&stream, PollFlags::IN, deadline)?;
        match stream.read(&mut buffer) {
            Ok(0) => return Err(server_error("Hook response ended without a frame")),
            Ok(count) => {
                let chunk = &buffer[..count];
                let newline = chunk.iter().position(|byte| *byte == b'\n');
                let end = newline.unwrap_or(count);
                if bytes.len() + end > crate::MAX_FRAME_BYTES {
                    return Err(DomainError::validation(
                        ReasonCode::ValidationFailed,
                        "Hook response exceeds size limit",
                    ));
                }
                bytes.extend_from_slice(&chunk[..end]);
                if newline.is_some() {
                    return Ok(bytes);
                }
            }
            Err(error)
                if matches!(
                    error.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
                ) => {}
            Err(_) => return Err(server_error("Cannot read hook response")),
        }
    }
}
