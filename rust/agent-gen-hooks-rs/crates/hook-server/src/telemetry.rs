use std::ffi::OsStr;
use std::fs::File;
use std::io::{self, Write};
use std::path::Path;
use std::time::Duration;

use hook_ipc::WriteRoot;
use hook_policy::{DomainError, HookVerdict, to_terminal_safe_json_vec};
use serde::Serialize;
use tracing_appender::non_blocking::{NonBlocking, WorkerGuard};

use crate::engine::Route;

#[cfg(feature = "otlp")]
#[path = "telemetry_otlp.rs"]
mod otlp;

const MAX_LOG_SIZE: u64 = 10 * 1024 * 1024;
const CURRENT: &str = "hooks.jsonl";
const PREVIOUS: &str = "hooks.1.jsonl";
const OLDEST: &str = "hooks.2.jsonl";

struct Rotating {
    root: WriteRoot,
    _lock: hook_ipc::FileLock,
    file: File,
    size: u64,
}

impl Rotating {
    fn open(path: &Path) -> Result<Self, DomainError> {
        let root = WriteRoot::create(path)?;
        let lock = root.lock(OsStr::new("telemetry.lock"))?;
        let file = root.open_append(OsStr::new(CURRENT))?;
        let size = file
            .metadata()
            .map_err(|_| crate::engine::io_error("Cannot inspect telemetry file"))?
            .len();
        Ok(Self {
            root,
            _lock: lock,
            file,
            size,
        })
    }

    fn rotate(&mut self) -> io::Result<()> {
        self.file.sync_all()?;
        self.root
            .rename_private(OsStr::new(PREVIOUS), OsStr::new(OLDEST), &self._lock)
            .map_err(io::Error::other)?;
        self.root
            .rename_private(OsStr::new(CURRENT), OsStr::new(PREVIOUS), &self._lock)
            .map_err(io::Error::other)?;
        self.file = self
            .root
            .open_append(OsStr::new(CURRENT))
            .map_err(io::Error::other)?;
        self.size = 0;
        Ok(())
    }
}

impl Write for Rotating {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        if self.size.saturating_add(data.len() as u64) > MAX_LOG_SIZE {
            self.rotate()?;
        }
        let size = self.file.write(data)?;
        self.size += size as u64;
        Ok(size)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.file.flush()
    }
}

#[derive(Default)]
pub(crate) struct Telemetry {
    jsonl: Option<Jsonl>,
    #[cfg(feature = "otlp")]
    otlp: Option<otlp::Export>,
}

struct Jsonl {
    writer: NonBlocking,
    _guard: WorkerGuard,
}

#[derive(Serialize)]
struct Event<'a> {
    ts: i64,
    harness: &'a str,
    wire_event: &'a str,
    rule_id: &'a str,
    verdict: &'static str,
    duration_us: u64,
    reason_code: &'a str,
}

impl Telemetry {
    pub(crate) fn new(jsonl: Option<&Path>, otlp_url: Option<&str>) -> Result<Self, DomainError> {
        #[cfg(feature = "otlp")]
        let otlp = otlp_url.map(otlp::Export::open).transpose()?;
        #[cfg(not(feature = "otlp"))]
        if otlp_url.is_some() {
            return Err(crate::engine::io_error(
                "OTLP requires a binary built with the otlp feature",
            ));
        }
        let jsonl = if let Some(path) = jsonl {
            let (writer, guard) = tracing_appender::non_blocking::NonBlockingBuilder::default()
                .buffered_lines_limit(1024)
                .lossy(true)
                .finish(Rotating::open(path)?);
            Some(Jsonl {
                writer,
                _guard: guard,
            })
        } else {
            None
        };
        Ok(Self {
            jsonl,
            #[cfg(feature = "otlp")]
            otlp,
        })
    }

    pub(crate) fn record(
        &self,
        route: Route<'_>,
        duration: Duration,
        result: &Result<HookVerdict, DomainError>,
    ) {
        #[cfg(feature = "otlp")]
        let exporting = self.otlp.is_some();
        #[cfg(not(feature = "otlp"))]
        let exporting = false;
        if self.jsonl.is_none() && !exporting {
            return;
        }
        let (verdict, reason_code) = match result {
            Ok(HookVerdict::Allow) => ("allow", "ok"),
            Ok(HookVerdict::Ask { .. }) => ("ask", "ok"),
            Ok(HookVerdict::Block { .. }) => ("block", "policy_block"),
            Err(error) if route.rule.fail_closed => ("block", error.reason_code().as_str()),
            Err(error) => ("error", error.reason_code().as_str()),
        };
        let event = Event {
            ts: time::OffsetDateTime::now_utc().unix_timestamp(),
            harness: route.harness.as_str(),
            wire_event: route.event,
            rule_id: route.rule.rule_id.as_str(),
            verdict,
            duration_us: u64::try_from(duration.as_micros()).unwrap_or(u64::MAX),
            reason_code,
        };
        if let Some(jsonl) = &self.jsonl
            && let Ok(mut bytes) = to_terminal_safe_json_vec(&event)
        {
            bytes.push(b'\n');
            let _ = jsonl.writer.clone().write_all(&bytes);
        }
        #[cfg(feature = "otlp")]
        if let Some(otlp) = &self.otlp {
            otlp.record(&event);
        }
    }
}
