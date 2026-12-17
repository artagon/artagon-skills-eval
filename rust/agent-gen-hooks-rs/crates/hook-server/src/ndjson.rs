use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use hook_ipc::{BoundSocket, FrameResponse, MAX_FRAME_BYTES, WireVerdict};
use hook_policy::{DomainError, ReasonCode, UnixSocketPath, to_terminal_safe_json_vec};
use rustix::process::geteuid;
use tokio::io::{AsyncBufRead, AsyncBufReadExt, AsyncWrite, AsyncWriteExt, BufReader};
use tokio::net::UnixListener;
use tokio::sync::{Semaphore, watch};
use tokio::task::JoinSet;
use tokio_util::bytes::BytesMut;
use tokio_util::codec::{Decoder, LinesCodec};

use crate::engine::{
    Engine, MAX_ACTIVE_CONNS, REQUEST_TIMEOUT, drain, server_error, shutdown_signal,
};

const PER_PEER_LIMIT: usize = 16;

async fn read_frame<R: AsyncBufRead + Unpin>(
    reader: &mut R,
) -> Result<Option<String>, DomainError> {
    let mut frame = BytesMut::new();
    let mut codec = LinesCodec::new_with_max_length(MAX_FRAME_BYTES);
    loop {
        let available = reader
            .fill_buf()
            .await
            .map_err(|_| server_error("Cannot read hook frame"))?;
        if available.is_empty() {
            if frame.is_empty() {
                return Ok(None);
            }
            return Err(server_error("Hook frame missing newline"));
        }
        let end = available.iter().position(|byte| *byte == b'\n');
        let count = end.map_or(available.len(), |index| index + 1);
        if frame.len() + count > MAX_FRAME_BYTES + usize::from(end.is_some()) {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Hook frame exceeds size limit",
            ));
        }
        frame.extend_from_slice(&available[..count]);
        reader.consume(count);
        if end.is_some() {
            return codec.decode(&mut frame).map_err(|_| {
                DomainError::validation(ReasonCode::SchemaParseError, "Invalid NDJSON hook frame")
            });
        }
    }
}

async fn write_frame<W: AsyncWrite + Unpin>(
    writer: &mut W,
    response: &FrameResponse,
) -> Result<(), DomainError> {
    let mut bytes = to_terminal_safe_json_vec(response)?;
    if bytes.len() > MAX_FRAME_BYTES {
        return Err(DomainError::internal("Hook verdict exceeds frame limit"));
    }
    bytes.push(b'\n');
    tokio::time::timeout(REQUEST_TIMEOUT, async {
        writer.write_all(&bytes).await?;
        writer.flush().await
    })
    .await
    .ok()
    .and_then(Result::ok)
    .ok_or_else(|| server_error("Cannot send hook verdict"))
}

async fn connection<R, W>(
    mut reader: R,
    mut writer: W,
    engine: Arc<Engine>,
    mut stop: watch::Receiver<bool>,
    uds: bool,
) -> Result<(), DomainError>
where
    R: AsyncBufRead + Unpin,
    W: AsyncWrite + Unpin,
{
    loop {
        let input = async {
            if uds {
                return tokio::time::timeout(REQUEST_TIMEOUT, read_frame(&mut reader))
                    .await
                    .map_err(|_| server_error("Hook frame read deadline exceeded"))?;
            }
            read_frame(&mut reader).await
        };
        let frame = tokio::select! {
            biased;
            _ = stop.wait_for(|stopped| *stopped) => return Ok(()),
            frame = input => frame,
        };
        match frame {
            Ok(Some(frame)) => {
                write_frame(&mut writer, &engine.frame(frame.as_bytes()).await).await?
            }
            Ok(None) => return Ok(()),
            Err(error) => {
                let response = FrameResponse::new(WireVerdict::Error {
                    reason_code: error.reason_code(),
                });
                write_frame(&mut writer, &response).await?;
                return Ok(());
            }
        }
    }
}

pub(crate) async fn stdio(engine: Arc<Engine>) -> Result<(), DomainError> {
    let (_sender, stop) = watch::channel(false);
    tokio::select! {
        result = shutdown_signal() => result,
        result = connection(BufReader::new(tokio::io::stdin()), tokio::io::stdout(), engine, stop, false) => result,
    }
}

#[derive(Clone, Copy, Hash, PartialEq, Eq)]
enum PeerKey {
    Process(i32),
    User(u32),
}

type Peers = Arc<Mutex<HashMap<PeerKey, usize>>>;

struct PeerPermit {
    key: PeerKey,
    peers: Peers,
}

impl PeerPermit {
    fn acquire(peers: &Peers, key: PeerKey) -> Option<Self> {
        let mut counts = peers.lock().ok()?;
        let count = counts.entry(key).or_default();
        if *count >= PER_PEER_LIMIT {
            return None;
        }
        *count += 1;
        Some(Self {
            key,
            peers: Arc::clone(peers),
        })
    }
}

impl Drop for PeerPermit {
    fn drop(&mut self) {
        if let Ok(mut counts) = self.peers.lock()
            && let Some(count) = counts.get_mut(&self.key)
        {
            *count -= 1;
            if *count == 0 {
                counts.remove(&self.key);
            }
        }
    }
}

pub(crate) async fn uds(
    path: &UnixSocketPath,
    create_parent: bool,
    engine: Arc<Engine>,
) -> Result<(), DomainError> {
    let bound = BoundSocket::bind(path, create_parent)?;
    let socket = bound
        .listener()
        .try_clone()
        .map_err(|_| server_error("Cannot retain hook listener"))?;
    socket
        .set_nonblocking(true)
        .map_err(|_| server_error("Cannot configure hook listener"))?;
    let listener =
        UnixListener::from_std(socket).map_err(|_| server_error("Cannot start hook listener"))?;
    let capacity = Arc::new(Semaphore::new(MAX_ACTIVE_CONNS));
    let peers = Peers::default();
    let (sender, receiver) = watch::channel(false);
    let mut tasks = JoinSet::new();
    let mut shutdown = std::pin::pin!(shutdown_signal());
    let result = loop {
        let permit = tokio::select! {
            result = &mut shutdown => break result,
            _ = tasks.join_next(), if !tasks.is_empty() => continue,
            permit = Arc::clone(&capacity).acquire_owned() => permit.map_err(|_| server_error("Hook listener closed"))?,
        };
        let (stream, _) = tokio::select! {
            result = &mut shutdown => break result,
            result = listener.accept() => result.map_err(|_| server_error("Cannot accept hook connection"))?,
        };
        let Ok(cred) = stream.peer_cred() else {
            continue;
        };
        if cred.uid() != geteuid().as_raw() {
            continue;
        }
        let key = cred
            .pid()
            .filter(|pid| *pid > 0)
            .map_or(PeerKey::User(cred.uid()), PeerKey::Process);
        let Some(peer) = PeerPermit::acquire(&peers, key) else {
            continue;
        };
        let engine = Arc::clone(&engine);
        let stop = receiver.clone();
        tasks.spawn(async move {
            let (_permit, _peer) = (permit, peer);
            let (rx, tx) = stream.into_split();
            let _ = connection(BufReader::new(rx), tx, engine, stop, true).await;
        });
    };
    drop(listener);
    let _ = sender.send(true);
    drain(&mut tasks).await;
    result
}
