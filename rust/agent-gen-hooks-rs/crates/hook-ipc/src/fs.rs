use std::ffi::{OsStr, OsString};
use std::fs::{File, TryLockError};
use std::io::{Read, Write};
use std::os::fd::OwnedFd;
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use hook_policy::{DomainError, ReasonCode, Sha256Digest};
use rustix::fs::{self, AtFlags, FileType, Mode, OFlags, Stat};
use rustix::io::Errno;
use rustix::process::geteuid;

const DIRECTORY: OFlags = OFlags::DIRECTORY
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);
const PRIVATE_FILE: Mode = Mode::RUSR.union(Mode::WUSR);
const PRIVATE_DIR: Mode = PRIVATE_FILE.union(Mode::XUSR);
static TEMP_SEQUENCE: AtomicU64 = AtomicU64::new(0);

pub(crate) fn path_error(message: &'static str) -> DomainError {
    DomainError::path_safety(ReasonCode::PathSafetyViolation, message)
}

pub(crate) fn io_error(message: &'static str) -> DomainError {
    DomainError::io_config(ReasonCode::IoConfigError, message)
}

pub(crate) fn server_error(message: &'static str) -> DomainError {
    DomainError::io_config(ReasonCode::HookServerError, message)
}

fn symlink_error() -> DomainError {
    DomainError::path_safety(ReasonCode::SymlinkRejected, "Symlink rejected")
}

pub(crate) fn absolute(path: &Path) -> Result<PathBuf, DomainError> {
    if path.as_os_str().is_empty() || path.components().any(|part| part == Component::ParentDir) {
        return Err(path_error("Path is empty or contains parent traversal"));
    }
    let path = if path.is_absolute() {
        path.to_owned()
    } else {
        std::env::current_dir()
            .map_err(|_| io_error("Cannot resolve current directory"))?
            .join(path)
    };
    Ok(path.components().collect())
}

fn component(name: &OsStr) -> Result<&OsStr, DomainError> {
    let mut components = Path::new(name).components();
    match (components.next(), components.next()) {
        (Some(Component::Normal(part)), None) if part == name => Ok(part),
        _ => Err(path_error("Expected a single confined path component")),
    }
}

pub(crate) fn identity(stat: &Stat) -> (u64, u64) {
    #[cfg(target_os = "macos")]
    let device = u64::from(stat.st_dev as u32);
    #[cfg(target_os = "linux")]
    let device = stat.st_dev;
    (device, stat.st_ino)
}

fn stat_fd(fd: &OwnedFd) -> Result<Stat, DomainError> {
    fs::fstat(fd).map_err(|_| io_error("Cannot inspect confined file descriptor"))
}

fn stat_name(fd: &OwnedFd, name: &OsStr) -> Result<Option<Stat>, DomainError> {
    match fs::statat(fd, name, AtFlags::SYMLINK_NOFOLLOW) {
        Ok(stat) if FileType::from_raw_mode(stat.st_mode) == FileType::Symlink => {
            Err(symlink_error())
        }
        Ok(stat) => Ok(Some(stat)),
        Err(Errno::NOENT) => Ok(None),
        Err(_) => Err(io_error("Cannot inspect confined path")),
    }
}

#[cfg(target_os = "macos")]
fn darwin_alias(path: PathBuf, root: &OwnedFd) -> Result<PathBuf, DomainError> {
    let mut parts = path.iter();
    let _ = parts.next(); // leading slash
    if let Some(name) = parts.next()
        && matches!(name.to_str(), Some("tmp" | "var" | "etc"))
    {
        match fs::readlinkat(root, name, Vec::new()) {
            Ok(target) => {
                use std::os::unix::ffi::OsStrExt;
                let target = Path::new(OsStr::from_bytes(target.as_bytes()));
                let expected = Path::new("private").join(name);
                if target != expected && target != Path::new("/").join(&expected) {
                    return Err(symlink_error());
                }
                return Ok(Path::new("/")
                    .join(expected)
                    .join(parts.collect::<PathBuf>()));
            }
            Err(Errno::INVAL | Errno::NOENT) => {}
            Err(_) => return Err(io_error("Cannot inspect Darwin root alias")),
        }
    }
    Ok(path)
}

#[derive(Debug)]
pub(crate) struct Walk {
    pub(crate) entries: Vec<OwnedFd>,
    pub(crate) complete: bool,
    path: PathBuf,
}

pub(crate) fn walk(path: &Path, create: bool) -> Result<Walk, DomainError> {
    walk_inner(path, create, false)
}

pub(crate) fn walk_existing_prefix(path: &Path) -> Result<Walk, DomainError> {
    walk_inner(path, false, true)
}

fn walk_inner(path: &Path, create: bool, allow_missing: bool) -> Result<Walk, DomainError> {
    let path = absolute(path)?;
    let root = fs::open("/", DIRECTORY, Mode::empty())
        .map_err(|_| io_error("Cannot open filesystem root"))?;
    #[cfg(target_os = "macos")]
    let path = darwin_alias(path, &root)?;

    let mut entries = vec![root];
    let mut complete = true;
    for name in path.iter().skip(1) {
        let parent = entries
            .last()
            .ok_or_else(|| DomainError::internal("Missing root"))?;
        let mut observed = stat_name(parent, name)?;
        if observed.is_none() && create {
            check_directory(&stat_fd(parent)?, false)?;
            match fs::mkdirat(parent, name, PRIVATE_DIR) {
                Ok(()) => fs::fsync(parent).map_err(|_| io_error("Cannot sync directory"))?,
                Err(Errno::EXIST) => {}
                Err(_) => return Err(io_error("Cannot create private directory")),
            }
            observed = stat_name(parent, name)?;
        }
        let Some(before) = observed else {
            if allow_missing {
                complete = false;
                break;
            }
            return Err(io_error("Confined directory does not exist"));
        };
        if FileType::from_raw_mode(before.st_mode) != FileType::Directory {
            return Err(path_error("Confined ancestor is not a directory"));
        }
        let child = fs::openat(parent, name, DIRECTORY, Mode::empty()).map_err(|error| {
            if error == Errno::LOOP || error == Errno::NOTDIR {
                symlink_error()
            } else {
                io_error("Cannot open confined directory")
            }
        })?;
        if identity(&before) != identity(&stat_fd(&child)?) {
            return Err(path_error("Confined directory changed while opening"));
        }
        entries.push(child);
    }
    Ok(Walk {
        entries,
        path,
        complete,
    })
}

pub(crate) fn fd_identity(fd: &OwnedFd) -> Result<(u64, u64), DomainError> {
    stat_fd(fd).map(|stat| identity(&stat))
}

pub(crate) fn has_git_marker(fd: &OwnedFd) -> Result<bool, DomainError> {
    Ok(stat_name(fd, OsStr::new(".git"))?.is_some())
}

pub fn check_root_ancestors(path: &Path) -> Result<(), DomainError> {
    walk(path, false).map(|_| ())
}

fn check_directory(stat: &Stat, private: bool) -> Result<(), DomainError> {
    if stat.st_uid != geteuid().as_raw() || (private && stat.st_mode & 0o077 != 0) {
        return Err(path_error(
            "Confined directory has unsafe owner or permissions",
        ));
    }
    Ok(())
}

fn check_file(stat: &Stat, private: bool) -> Result<(), DomainError> {
    if FileType::from_raw_mode(stat.st_mode) != FileType::RegularFile {
        return Err(DomainError::path_safety(
            ReasonCode::SpecialFileRejected,
            "Confined file must be regular",
        ));
    }
    if stat.st_nlink != 1 {
        return Err(DomainError::path_safety(
            ReasonCode::HardlinkRejected,
            "Hard-linked file rejected",
        ));
    }
    if stat.st_uid != geteuid().as_raw() || (private && stat.st_mode & 0o777 != 0o600) {
        return Err(path_error("Confined file has unsafe owner or permissions"));
    }
    Ok(())
}

#[derive(Debug)]
pub struct ReadRoot {
    fd: OwnedFd,
    path: PathBuf,
}

impl ReadRoot {
    pub fn open(path: &Path, private: bool) -> Result<Self, DomainError> {
        Self::from_walk(walk(path, false)?, private)
    }

    fn from_walk(mut walk: Walk, private: bool) -> Result<Self, DomainError> {
        let fd = walk
            .entries
            .pop()
            .ok_or_else(|| DomainError::internal("Missing root"))?;
        check_directory(&stat_fd(&fd)?, private)?;
        Ok(Self {
            fd,
            path: walk.path,
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn verify_path(&self) -> Result<(), DomainError> {
        let current = Self::open(&self.path, true)?;
        if fd_identity(&current.fd)? != fd_identity(&self.fd)? {
            return Err(path_error("Confined directory changed"));
        }
        Ok(())
    }

    pub fn stat(&self, name: &OsStr) -> Result<Option<Stat>, DomainError> {
        stat_name(&self.fd, component(name)?)
    }

    pub fn read_optional(
        &self,
        name: &OsStr,
        maximum: usize,
        private: bool,
    ) -> Result<Option<Vec<u8>>, DomainError> {
        let name = component(name)?;
        let Some(before) = self.stat(name)? else {
            return Ok(None);
        };
        check_file(&before, private)?;
        let fd = fs::openat(
            &self.fd,
            name,
            OFlags::RDONLY | OFlags::NONBLOCK | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .map_err(|error| {
            if error == Errno::LOOP {
                symlink_error()
            } else {
                io_error("Cannot open confined input")
            }
        })?;
        let after = stat_fd(&fd)?;
        check_file(&after, private)?;
        if identity(&before) != identity(&after) {
            return Err(path_error("Confined input changed while opening"));
        }
        read_bounded(File::from(fd), maximum).map(Some)
    }

    pub fn read(
        &self,
        name: &OsStr,
        maximum: usize,
        private: bool,
    ) -> Result<Vec<u8>, DomainError> {
        self.read_optional(name, maximum, private)?
            .ok_or_else(|| io_error("Confined input does not exist"))
    }
}

pub fn read_bounded(input: impl Read, maximum: usize) -> Result<Vec<u8>, DomainError> {
    let mut bytes = Vec::new();
    input
        .take((maximum as u64).saturating_add(1))
        .read_to_end(&mut bytes)
        .map_err(|_| io_error("Cannot read bounded input"))?;
    if bytes.len() > maximum {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Input exceeds size limit",
        ));
    }
    Ok(bytes)
}

pub fn read_file(path: &Path, maximum: usize, private: bool) -> Result<Vec<u8>, DomainError> {
    let path = absolute(path)?;
    let (parent, name) = parent_and_name(&path)?;
    ReadRoot::open(parent, private)?.read(name, maximum, private)
}

pub(crate) fn parent_and_name(path: &Path) -> Result<(&Path, &OsStr), DomainError> {
    let parent = path
        .parent()
        .ok_or_else(|| path_error("Path requires a parent"))?;
    let name = path
        .file_name()
        .ok_or_else(|| path_error("Path requires a file name"))?;
    Ok((parent, component(name)?))
}

#[derive(Debug)]
pub struct WriteRoot(ReadRoot);

impl WriteRoot {
    pub fn open(path: &Path) -> Result<Self, DomainError> {
        ReadRoot::open(path, true).map(Self)
    }

    pub fn create(path: &Path) -> Result<Self, DomainError> {
        ReadRoot::from_walk(walk(path, true)?, true).map(Self)
    }

    pub fn reader(&self) -> &ReadRoot {
        &self.0
    }

    fn private_file(&self, name: &OsStr, flags: OFlags) -> Result<OwnedFd, DomainError> {
        let name = component(name)?;
        let before = self.0.stat(name)?;
        if let Some(stat) = &before {
            check_file(stat, true)?;
        }
        let fd = fs::openat(
            &self.0.fd,
            name,
            flags | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK,
            PRIVATE_FILE,
        )
        .map_err(|error| {
            if error == Errno::LOOP {
                symlink_error()
            } else {
                io_error("Cannot open confined private file")
            }
        })?;
        let current = stat_fd(&fd)?;
        check_file(&current, true)?;
        if before
            .as_ref()
            .is_some_and(|stat| identity(stat) != identity(&current))
        {
            return Err(path_error("Private file changed while opening"));
        }
        Ok(fd)
    }

    pub fn open_append(&self, name: &OsStr) -> Result<File, DomainError> {
        self.private_file(name, OFlags::WRONLY | OFlags::CREATE | OFlags::APPEND)
            .map(File::from)
    }

    /// The caller holds the returned handle for the entire critical section.
    pub fn lock(&self, name: &OsStr) -> Result<FileLock, DomainError> {
        for _ in 0..2 {
            let fd = self.private_file(name, OFlags::RDWR | OFlags::CREATE)?;
            let id = fd_identity(&fd)?;
            let file = File::from(fd);
            match file.try_lock() {
                Ok(()) => {}
                Err(TryLockError::WouldBlock) => {
                    return Err(DomainError::io_config(
                        ReasonCode::CasConflict,
                        "Private lock is held",
                    ));
                }
                Err(TryLockError::Error(_)) => {
                    return Err(server_error("Cannot lock private file"));
                }
            }
            if self.0.stat(name)?.is_some_and(|stat| identity(&stat) == id) {
                return Ok(FileLock {
                    _file: file,
                    id,
                    name: name.to_owned(),
                    root: self
                        .0
                        .fd
                        .try_clone()
                        .map_err(|_| io_error("Cannot retain lock root"))?,
                    scope: fd_identity(&self.0.fd)?,
                    target: None,
                });
            }
        }
        Err(server_error("Private lock inode changed"))
    }

    pub fn off_worktree_lock(&self, name: &OsStr) -> Result<FileLock, DomainError> {
        let name = component(name)?;
        let (device, inode) = fd_identity(&self.0.fd)?;
        let mut key = format!("{device}:{inode}:").into_bytes();
        key.extend_from_slice(name.as_encoded_bytes());
        let lock_name = format!("{}.lock", Sha256Digest::compute(&key).to_hex());
        let path = crate::runtime_base()?.join("ag/locks");
        crate::trust::reject_worktree(&path)?;
        let mut lock = Self::create(&path)?.lock(OsStr::new(&lock_name))?;
        lock.scope = (device, inode);
        lock.target = Some(name.to_owned());
        Ok(lock)
    }

    /// Create or replace a mode-0600 regular file while holding the appropriate lock.
    pub fn atomic_write(
        &self,
        name: &OsStr,
        bytes: &[u8],
        lock: &FileLock,
    ) -> Result<(), DomainError> {
        let name = component(name)?;
        lock.verify_scope(&self.0.fd, name)?;
        let before = self.0.stat(name)?;
        if let Some(stat) = &before {
            check_file(stat, true)?;
        }
        let serial = TEMP_SEQUENCE.fetch_add(1, Ordering::Relaxed);
        let temporary = format!(".stage-{}-{serial}", std::process::id());
        let fd = fs::openat(
            &self.0.fd,
            temporary.as_str(),
            OFlags::CREATE | OFlags::EXCL | OFlags::WRONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            PRIVATE_FILE,
        )
        .map_err(|_| io_error("Cannot stage private file"))?;
        let result = (|| {
            fs::fchmod(&fd, PRIVATE_FILE)
                .map_err(|_| io_error("Cannot set private permissions"))?;
            let mut file = File::from(fd);
            file.write_all(bytes)
                .and_then(|()| file.sync_all())
                .map_err(|_| io_error("Cannot sync staged private file"))?;
            let current = self.0.stat(name)?;
            if before.as_ref().map(identity) != current.as_ref().map(identity) {
                return Err(server_error("Private target changed before publication"));
            }
            lock.verify()?;
            let published = if before.is_some() {
                fs::renameat(&self.0.fd, temporary.as_str(), &self.0.fd, name)
            } else {
                fs::renameat_with(
                    &self.0.fd,
                    temporary.as_str(),
                    &self.0.fd,
                    name,
                    fs::RenameFlags::NOREPLACE,
                )
            };
            published.map_err(|_| io_error("Cannot publish staged private file"))?;
            fs::fsync(&self.0.fd).map_err(|_| io_error("Cannot sync private parent directory"))
        })();
        if result.is_err() {
            let _ = fs::unlinkat(&self.0.fd, temporary.as_str(), AtFlags::empty());
        }
        result
    }

    pub fn rename_private(
        &self,
        from: &OsStr,
        to: &OsStr,
        lock: &FileLock,
    ) -> Result<(), DomainError> {
        let from = component(from)?;
        let to = component(to)?;
        lock.verify_scope(&self.0.fd, from)?;
        lock.verify_scope(&self.0.fd, to)?;
        let Some(stat) = self.0.stat(from)? else {
            return Ok(());
        };
        check_file(&stat, true)?;
        if let Some(stat) = self.0.stat(to)? {
            check_file(&stat, true)?;
        }
        lock.verify()?;
        fs::renameat(&self.0.fd, from, &self.0.fd, to)
            .and_then(|()| fs::fsync(&self.0.fd))
            .map_err(|_| io_error("Cannot rotate private file"))
    }

    pub(crate) fn unlink_socket(&self, name: &OsStr) -> Result<(), DomainError> {
        if let Some(stat) = self.0.stat(name)? {
            super::socket::check_socket(&stat)?;
            fs::unlinkat(&self.0.fd, name, AtFlags::empty())
                .map_err(|_| server_error("Cannot remove stale hook socket"))?;
        }
        Ok(())
    }

    pub(crate) fn set_socket_mode(&self, name: &OsStr) -> Result<(), DomainError> {
        let name = component(name)?;
        let stat = self
            .0
            .stat(name)?
            .ok_or_else(|| server_error("Hook socket disappeared"))?;
        super::socket::check_socket(&stat)?;
        #[cfg(target_os = "linux")]
        {
            let fd = fs::openat(
                &self.0.fd,
                name,
                OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            )
            .map_err(|_| server_error("Cannot open hook socket inode"))?;
            if identity(&stat_fd(&fd)?) != identity(&stat) {
                return Err(path_error("Hook socket changed before chmod"));
            }
            // An O_PATH descriptor pins the inode. procfs supplies a path to that inode
            // on kernels which do not support fchmodat2(AT_EMPTY_PATH).
            use std::os::fd::AsRawFd;
            let proc_link = format!("/proc/self/fd/{}", fd.as_raw_fd());
            return fs::chmod(proc_link.as_str(), PRIVATE_FILE)
                .map_err(|_| server_error("Cannot set hook socket permissions"));
        }
        #[cfg(not(target_os = "linux"))]
        fs::chmodat(&self.0.fd, name, PRIVATE_FILE, AtFlags::SYMLINK_NOFOLLOW)
            .map_err(|_| server_error("Cannot set hook socket permissions"))
    }
}

pub struct FileLock {
    _file: File,
    id: (u64, u64),
    name: OsString,
    root: OwnedFd,
    scope: (u64, u64),
    target: Option<OsString>,
}

impl FileLock {
    fn verify_scope(&self, root: &OwnedFd, target: &OsStr) -> Result<(), DomainError> {
        let matches_target = self
            .target
            .as_deref()
            .map_or(target != self.name, |name| name == target);
        if self.scope != fd_identity(root)? || !matches_target {
            return Err(server_error("Private lock does not cover the target"));
        }
        Ok(())
    }

    fn verify(&self) -> Result<(), DomainError> {
        if stat_name(&self.root, &self.name)?.is_some_and(|stat| identity(&stat) == self.id) {
            return Ok(());
        }
        Err(server_error("Private lock inode changed"))
    }
}
