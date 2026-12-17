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
use std::sync::mpsc;
use std::time::Duration;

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

/// Run a contender closure under a bounded timeout; drops the held lock if the contender
/// unexpectedly blocks or fails to open, preventing test deadlocks on regressions (D2-09).
fn run_bounded_contender<F, G>(
    timeout: Duration,
    contender_fn: F,
    release_held_lock: G,
) -> Result<Result<(), ReasonCode>, String>
where
    F: FnOnce() -> Result<(), ReasonCode> + Send + 'static,
    G: FnOnce(),
{
    let (tx, rx) = mpsc::channel();
    let handle = std::thread::spawn(move || {
        let outcome = contender_fn();
        let _ = tx.send(outcome);
    });
    match rx.recv_timeout(timeout) {
        Ok(outcome) => {
            handle
                .join()
                .map_err(|_| "contender thread panicked".to_owned())?;
            Ok(outcome)
        }
        Err(_) => {
            // Release held lock first so a regressed blocking contender can unblock and exit cleanly.
            // Skip unconditional join if the second timeout also expires (D3-09).
            release_held_lock();
            if rx.recv_timeout(Duration::from_secs(2)).is_ok() {
                let _ = handle.join();
            }
            Err(format!("contender exceeded {timeout:?} deadline"))
        }
    }
}

#[test]
fn confined_private_files_and_never_unlink_lock_with_synchronized_contender() {
    let root = Temp::new();
    let dir = WriteRoot::open(&root.0).unwrap();
    let lock_name = OsStr::new("gate.lock");
    let mut lock_opt = Some(dir.lock(lock_name).unwrap());
    let lock_path = root.0.join("gate.lock");
    let lock_meta_before = fs::symlink_metadata(&lock_path).unwrap();
    let before_dev_ino = (lock_meta_before.dev(), lock_meta_before.ino());

    // Bounded contender verifies non-blocking flock rejection with explicit CasConflict reason code.
    let contender_root = root.0.clone();
    let outcome = run_bounded_contender(
        Duration::from_secs(5),
        move || {
            let other = WriteRoot::open(&contender_root).map_err(|e| e.reason_code())?;
            other
                .lock(OsStr::new("gate.lock"))
                .map(|_| ())
                .map_err(|e| e.reason_code())
        },
        || {
            let _ = lock_opt.take();
        },
    )
    .expect("contender must not block on held non-blocking lock");
    assert_eq!(outcome, Err(ReasonCode::CasConflict));

    let lock = lock_opt
        .as_ref()
        .expect("parent lock must still be held after contender returns");
    let name = OsStr::new("secret");
    dir.atomic_write(name, b"first", lock).unwrap();
    dir.atomic_write(name, b"second", lock).unwrap();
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
        dir.atomic_write(OsStr::new("link"), b"no", lock)
            .unwrap_err()
            .reason_code(),
        ReasonCode::SymlinkRejected
    );
    fs::hard_link(root.0.join("secret"), root.0.join("hardlink")).unwrap();
    assert_eq!(
        dir.reader().read(name, 6, true).unwrap_err().reason_code(),
        ReasonCode::HardlinkRejected
    );

    drop(lock_opt);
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

#[test]
fn bounded_contender_reports_open_failure_and_timeout_without_deadlocking() {
    // 1. Contender open failure returns cleanly instead of hanging a barrier.
    let missing = Temp::new();
    let missing_child = missing.0.join("does-not-exist");
    let open_res = run_bounded_contender(
        Duration::from_secs(2),
        move || {
            WriteRoot::open(&missing_child)
                .map(|_| ())
                .map_err(|e| e.reason_code())
        },
        || {},
    )
    .expect("open failure must return immediately");
    assert!(open_res.is_err());
    assert_ne!(open_res, Err(ReasonCode::CasConflict));

    // 2. An unexpectedly blocking contender triggers the timeout AND proves release_held_lock ran (D3-09).
    let (unblock_tx, unblock_rx) = mpsc::channel::<()>();
    let (ack_tx, ack_rx) = mpsc::channel::<bool>();
    let blocked_res = run_bounded_contender(
        Duration::from_millis(80),
        move || {
            let received = unblock_rx.recv_timeout(Duration::from_secs(2)).is_ok();
            let _ = ack_tx.send(received);
            Ok(())
        },
        move || {
            let _ = unblock_tx.send(());
        },
    );
    assert!(
        blocked_res.is_err(),
        "blocked contender must hit deadline instead of deadlocking"
    );
    assert_eq!(
        ack_rx.recv_timeout(Duration::from_secs(2)),
        Ok(true),
        "release_held_lock must actually wake the blocked contender"
    );
}
