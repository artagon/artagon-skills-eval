#![forbid(unsafe_code)]
#![allow(clippy::unwrap_used)]

//! Spawn-free confined filesystem and `flock` integration tests.
//!
//! Kept in its own integration test binary so parallel child-process tests cannot
//! transiently hold inherited `flock` descriptors across `fork()` before `exec()`.

use std::ffi::OsStr;
use std::fs::{self, DirBuilder};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt, symlink};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Barrier};

use hook_ipc::WriteRoot;
use hook_policy::ReasonCode;

static SEQUENCE: AtomicU64 = AtomicU64::new(0);

struct Temp(PathBuf);

impl Temp {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "cf{}-{}",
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

#[test]
fn confined_private_files_and_never_unlink_lock_with_synchronized_contender() {
    let root = Temp::new();
    let dir = WriteRoot::open(&root.0).unwrap();
    let lock_name = OsStr::new("gate.lock");
    let lock = dir.lock(lock_name).unwrap();
    let lock_path = root.0.join("gate.lock");
    let lock_meta_before = fs::symlink_metadata(&lock_path).unwrap();
    let before_dev_ino = (lock_meta_before.dev(), lock_meta_before.ino());

    // Synchronized contender thread verifies exclusive non-blocking flock rejection.
    let barrier = Arc::new(Barrier::new(2));
    let contender_root = root.0.clone();
    let contender_barrier = Arc::clone(&barrier);
    let contender = std::thread::spawn(move || {
        let other = WriteRoot::open(&contender_root).unwrap();
        contender_barrier.wait();
        let err = other.lock(OsStr::new("gate.lock")).err().unwrap();
        assert_eq!(err.reason_code(), ReasonCode::HookServerError);
    });
    barrier.wait();
    contender.join().unwrap();

    let name = OsStr::new("secret");
    dir.atomic_write(name, b"first", &lock).unwrap();
    dir.atomic_write(name, b"second", &lock).unwrap();
    assert_eq!(dir.reader().read(name, 6, true).unwrap(), b"second");
    assert!(dir.reader().read(name, 5, true).is_err());
    assert_eq!(
        fs::metadata(root.0.join("secret"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777,
        0o600
    );
    assert!(
        dir.reader()
            .read(OsStr::new("../secret"), 100, true)
            .is_err()
    );
    assert!(dir.reader().read(OsStr::new("secret/"), 100, true).is_err());
    symlink(root.0.join("secret"), root.0.join("link")).unwrap();
    assert_eq!(
        dir.atomic_write(OsStr::new("link"), b"no", &lock)
            .unwrap_err()
            .reason_code(),
        ReasonCode::SymlinkRejected
    );
    fs::hard_link(root.0.join("secret"), root.0.join("hardlink")).unwrap();
    assert_eq!(
        dir.reader().read(name, 6, true).unwrap_err().reason_code(),
        ReasonCode::HardlinkRejected
    );

    drop(lock);
    let lock_meta_after = fs::symlink_metadata(&lock_path).unwrap();
    assert!(lock_meta_after.is_file());
    assert_eq!(
        (lock_meta_after.dev(), lock_meta_after.ino()),
        before_dev_ino,
        "lockfile must never be unlinked or replaced across drop/reacquire"
    );
    let reacquired = dir.lock(lock_name).expect("reacquire lock after release");
    drop(reacquired);
}
