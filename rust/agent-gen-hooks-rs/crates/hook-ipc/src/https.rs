use std::io::{Read, Write};
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Instant;

use hook_policy::{
    ClaudeHookEvent, DomainError, LoopbackBindAddr, ReasonCode, Redacted, RuleId, ScopeProof,
};
use rustls::pki_types::{CertificateDer, ServerName, pem::PemObject};
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};
use ureq::http::Uri;
use ureq::unversioned::resolver::{ResolvedSocketAddrs, Resolver};
use ureq::unversioned::transport::{
    Buffers, ConnectionDetails, Connector, LazyBuffers, NextTimeout, TcpConnector, Transport,
    TransportAdapter,
};

use crate::fs::{io_error, server_error};
use crate::{read_bounded, read_file};

#[derive(Default)]
pub(crate) struct Options {
    pub(crate) url: Option<String>,
    pub(crate) ca_cert: Option<PathBuf>,
    pub(crate) token_env: Option<String>,
}

impl Options {
    pub(crate) fn enabled(&self) -> bool {
        self.url.is_some() || self.ca_cert.is_some() || self.token_env.is_some()
    }
}

pub(crate) fn dispatch(
    options: &Options,
    rule: &RuleId,
    event: ClaudeHookEvent,
    bytes: &[u8],
    deadline: Instant,
) -> Result<u8, DomainError> {
    let invalid = || {
        DomainError::policy(
            ReasonCode::PolicyViolation,
            "HTTPS needs an exact loopback hook URL and CA certificate",
        )
    };
    let url: Uri = options
        .url
        .as_deref()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    let authority = url.authority().ok_or_else(invalid)?;
    let address = LoopbackBindAddr::parse(authority.as_str()).map_err(|_| invalid())?;
    if url.scheme_str() != Some("https")
        || !matches!(address.ip().to_string().as_str(), "127.0.0.1" | "::1")
        || authority.as_str() != address.as_socket_addr().to_string()
        || address.port() == 0
        || url.query().is_some()
        || url.path() != format!("/v1/claude/{}/{}", event.wire_name(), rule.as_str())
    {
        return Err(invalid());
    }
    let parsed: serde_json::Value = serde_json::from_slice(bytes).map_err(|_| {
        DomainError::validation(ReasonCode::SchemaParseError, "Malformed hook payload")
    })?;
    if !parsed.is_object() {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Hook payload must be an object",
        ));
    }
    let ca = read_file(
        options.ca_cert.as_deref().ok_or_else(invalid)?,
        16_384,
        false,
    )?;
    let ca =
        CertificateDer::from_pem_slice(&ca).map_err(|_| io_error("Invalid hook CA certificate"))?;
    let mut roots = RootCertStore::empty();
    roots
        .add(ca)
        .map_err(|_| io_error("Invalid hook CA trust anchor"))?;
    let tls =
        ClientConfig::builder_with_provider(Arc::new(rustls::crypto::ring::default_provider()))
            .with_protocol_versions(&[&rustls::version::TLS13])
            .map_err(|_| io_error("Cannot enable TLS 1.3"))?
            .with_root_certificates(roots)
            .with_no_client_auth();
    let timeout = deadline
        .checked_duration_since(Instant::now())
        .filter(|time| !time.is_zero())
        .ok_or_else(|| server_error("Hook dispatch deadline exceeded"))?;
    let config = ureq::Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .https_only(true)
        .timeout_global(Some(timeout))
        .build();
    let connector = ().chain(TcpConnector::default()).chain(TlsConnector {
        tls: Arc::new(tls),
        address: address.as_socket_addr(),
    });
    let agent = ureq::Agent::with_parts(config, connector, FixedAddress(address.as_socket_addr()));
    let variable = options
        .token_env
        .as_deref()
        .unwrap_or("AGENT_GEN_HOOK_TOKEN");
    if variable.is_empty()
        || !variable
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
    {
        return Err(io_error("Invalid hook token environment variable name"));
    }
    let token = Redacted::from_string(
        std::env::var(variable).map_err(|_| io_error("Hook bearer token is unavailable"))?,
    );
    let proof = ScopeProof::mint_for_authorized_sink();
    let mut response = None;
    token.with_exposed(&proof, |secret| {
        if !secret.is_empty()
            && secret.len() <= 1024
            && secret.bytes().all(|byte| byte.is_ascii_graphic())
        {
            response = Some(
                agent
                    .post(url.to_string())
                    .header("Authorization", format!("Bearer {secret}"))
                    .header("Content-Type", "application/json")
                    .send(bytes),
            );
        }
    });
    let mut response = response
        .ok_or_else(|| io_error("Invalid hook bearer token"))?
        .map_err(|_| server_error("HTTPS hook dispatch failed"))?;
    if response.status() != 200 {
        return Err(server_error(
            "HTTPS hook server returned an unexpected status",
        ));
    }
    let bytes = read_bounded(response.body_mut().as_reader(), crate::MAX_PAYLOAD_BYTES)?;
    crate::dispatch::http_verdict(event, &bytes)
}

#[derive(Debug)]
struct FixedAddress(SocketAddr);

impl Resolver for FixedAddress {
    fn resolve(
        &self,
        uri: &Uri,
        _: &ureq::config::Config,
        _: NextTimeout,
    ) -> Result<ResolvedSocketAddrs, ureq::Error> {
        if uri.scheme_str() != Some("https")
            || uri
                .authority()
                .is_none_or(|host| host.as_str() != self.0.to_string())
        {
            return Err(ureq::Error::Tls("Hook HTTPS authority changed"));
        }
        let mut addresses = ResolvedSocketAddrs::from_fn(|_| self.0);
        addresses.push(self.0);
        Ok(addresses)
    }
}

#[derive(Debug)]
struct TlsConnector {
    tls: Arc<ClientConfig>,
    address: SocketAddr,
}

impl<T: Transport> Connector<T> for TlsConnector {
    type Out = TlsTransport<T>;

    fn connect(
        &self,
        details: &ConnectionDetails<'_>,
        tcp: Option<T>,
    ) -> Result<Option<Self::Out>, ureq::Error> {
        let tcp = tcp.ok_or(ureq::Error::Tls("No connection for hook TLS"))?;
        let server = ServerName::IpAddress(self.address.ip().into());
        let mut session = ClientConnection::new(Arc::clone(&self.tls), server)
            .map_err(|_| ureq::Error::Tls("Cannot initialize hook TLS"))?;
        let mut transport = TransportAdapter::new(tcp, Arc::clone(&details.current_time));
        transport.set_timeout(details.timeout);
        session.complete_io(&mut transport)?;
        Ok(Some(TlsTransport {
            stream: StreamOwned::new(session, transport),
            buffers: LazyBuffers::new(
                details.config.input_buffer_size(),
                details.config.output_buffer_size(),
            ),
        }))
    }
}

struct TlsTransport<T: Transport> {
    stream: StreamOwned<ClientConnection, TransportAdapter<T>>,
    buffers: LazyBuffers,
}

impl<T: Transport> std::fmt::Debug for TlsTransport<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("HookTlsTransport")
    }
}

impl<T: Transport> Transport for TlsTransport<T> {
    fn buffers(&mut self) -> &mut dyn Buffers {
        &mut self.buffers
    }

    fn transmit_output(&mut self, amount: usize, timeout: NextTimeout) -> Result<(), ureq::Error> {
        self.stream.get_mut().set_timeout(timeout);
        self.stream.write_all(&self.buffers.output()[..amount])?;
        Ok(())
    }

    fn await_input(&mut self, timeout: NextTimeout) -> Result<bool, ureq::Error> {
        self.stream.get_mut().set_timeout(timeout);
        let count = self.stream.read(self.buffers.input_append_buf())?;
        self.buffers.input_appended(count);
        Ok(count != 0)
    }

    fn is_open(&mut self) -> bool {
        self.stream.get_mut().get_mut().is_open()
    }

    fn is_tls(&self) -> bool {
        true
    }
}
