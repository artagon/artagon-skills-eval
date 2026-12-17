use std::ffi::OsStr;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use arc_swap::ArcSwap;
use hook_ipc::{WriteRoot, reject_worktree};
use hook_policy::{DomainError, ReasonCode, ScopeProof, SecretBytes};
use rcgen::{
    BasicConstraints, CertificateParams, CidrSubnet, DnType, ExtendedKeyUsagePurpose,
    GeneralSubtree, IsCa, Issuer, KeyPair, KeyUsagePurpose, NameConstraints,
};
use rustls::client::{WebPkiServerVerifier, danger::ServerCertVerifier};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, ServerName, UnixTime, pem::PemObject};
use rustls::server::{ClientHello, ResolvesServerCert};
use rustls::sign::CertifiedKey;
use serde::{Deserialize, Serialize};
use time::{Duration, OffsetDateTime};

const CA_CERT: &str = "ca.pem";
const CA_KEY: &str = "ca.key";
const LEAF: &str = "leaf.json";
const TLS_LOCK: &str = "tls.lock";
const MAX_MATERIAL: usize = 32_768;
const LEAF_AGE: Duration = Duration::days(7);
const RENEWAL: Duration = Duration::hours(48);

fn tls_error(message: &'static str) -> DomainError {
    DomainError::io_config(ReasonCode::HookServerError, message)
}

pub(crate) fn default_dir() -> Result<PathBuf, DomainError> {
    if let Some(path) = std::env::var_os("XDG_STATE_HOME").filter(|path| !path.is_empty()) {
        let path = PathBuf::from(path);
        if !path.is_absolute() {
            return Err(tls_error("XDG_STATE_HOME must be absolute"));
        }
        return Ok(path.join("agent-gen/tls"));
    }
    #[cfg(target_os = "macos")]
    return Ok(hook_ipc::runtime_base()?.join("ag/tls"));
    #[cfg(target_os = "linux")]
    {
        if let Some(path) = std::env::var_os("TMPDIR")
            .map(PathBuf::from)
            .filter(|path| path.is_absolute())
        {
            hook_ipc::ReadRoot::open(&path, true)?;
            return Ok(path.join("ag/tls"));
        }
        Ok(hook_ipc::runtime_base()?.join("ag/tls"))
    }
}

fn ca_params() -> CertificateParams {
    let mut params = CertificateParams::default();
    params
        .distinguished_name
        .push(DnType::CommonName, "Agent Gen Loopback CA");
    params.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
    params.key_usages = vec![KeyUsagePurpose::KeyCertSign, KeyUsagePurpose::CrlSign];
    params.not_before = rcgen::date_time_ymd(2020, 1, 1);
    params.not_after = rcgen::date_time_ymd(2050, 1, 1);
    params.name_constraints = Some(NameConstraints {
        permitted_subtrees: vec![
            GeneralSubtree::IpAddress(CidrSubnet::V4([127, 0, 0, 0], [255, 0, 0, 0])),
            GeneralSubtree::IpAddress(CidrSubnet::V6(
                std::net::Ipv6Addr::LOCALHOST.octets(),
                [255; 16],
            )),
        ],
        excluded_subtrees: vec![GeneralSubtree::DnsName(String::new())],
    });
    params
}

struct Authority {
    key: KeyPair,
    verifier: Arc<WebPkiServerVerifier>,
}

fn roots(cert: CertificateDer<'static>) -> Result<rustls::RootCertStore, DomainError> {
    let mut roots = rustls::RootCertStore::empty();
    roots
        .add(cert)
        .map_err(|_| tls_error("Invalid hook CA certificate"))?;
    Ok(roots)
}

fn authority(root: &WriteRoot, lock: &hook_ipc::FileLock) -> Result<Authority, DomainError> {
    let cert = root
        .reader()
        .read_optional(OsStr::new(CA_CERT), MAX_MATERIAL, true)?;
    let stored_key = root
        .reader()
        .read_optional(OsStr::new(CA_KEY), MAX_MATERIAL, true)?;
    let key = match stored_key {
        Some(bytes) => {
            let proof = ScopeProof::mint_for_authorized_sink();
            let secret = SecretBytes::from_vec(bytes);
            let mut key = None;
            secret.with_exposed(&proof, |bytes| {
                key = std::str::from_utf8(bytes)
                    .ok()
                    .and_then(|value| KeyPair::from_pem(value).ok());
            });
            key.ok_or_else(|| tls_error("Invalid hook CA private key"))?
        }
        None if cert.is_none() => {
            let key = KeyPair::generate().map_err(|_| tls_error("Cannot generate hook CA key"))?;
            let secret = SecretBytes::from_vec(key.serialize_pem().into_bytes());
            secret.with_exposed(&ScopeProof::mint_for_authorized_sink(), |bytes| {
                root.atomic_write(OsStr::new(CA_KEY), bytes, lock)
            })?;
            key
        }
        None => return Err(tls_error("Hook CA certificate has no private key")),
    };
    let expected = ca_params()
        .self_signed(&key)
        .map_err(|_| tls_error("Cannot create loopback CA"))?;
    let expected_roots = roots(expected.der().clone())?;
    let roots = match cert {
        Some(cert) => {
            let cert = CertificateDer::from_pem_slice(&cert)
                .map_err(|_| tls_error("Invalid hook CA PEM"))?;
            let actual = roots(cert)?;
            if actual.roots != expected_roots.roots {
                return Err(tls_error(
                    "Hook CA identity or loopback constraints changed",
                ));
            }
            actual
        }
        None => {
            root.atomic_write(OsStr::new(CA_CERT), expected.pem().as_bytes(), lock)?;
            expected_roots
        }
    };
    let verifier = WebPkiServerVerifier::builder_with_provider(
        Arc::new(roots),
        Arc::new(rustls::crypto::ring::default_provider()),
    )
    .build()
    .map_err(|_| tls_error("Cannot build hook CA verifier"))?;
    Ok(Authority { key, verifier })
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct LeafMaterial {
    expires: i64,
    cert_pem: String,
    key_pem: String,
}

impl LeafMaterial {
    fn generate(authority: &Authority, now: OffsetDateTime) -> Result<Self, DomainError> {
        let mut params = CertificateParams::new(vec!["127.0.0.1".into(), "::1".into()])
            .map_err(|_| tls_error("Cannot set loopback IP SANs"))?;
        params
            .distinguished_name
            .push(DnType::CommonName, "Agent Gen Hook Server");
        params.is_ca = IsCa::ExplicitNoCa;
        params.key_usages = vec![KeyUsagePurpose::DigitalSignature];
        params.extended_key_usages = vec![ExtendedKeyUsagePurpose::ServerAuth];
        // RFC 5280 §4.2.1.1: CA-issued certs MUST carry AKI; strict X.509 clients
        // (OpenSSL X509_V_FLAG_X509_STRICT, Python >= 3.13 defaults) reject leaves without it.
        params.use_authority_key_identifier_extension = true;
        params.not_before = now - Duration::minutes(5);
        params.not_after = now + LEAF_AGE;
        let expires = params.not_after.unix_timestamp();
        let key = KeyPair::generate().map_err(|_| tls_error("Cannot generate hook TLS key"))?;
        let issuer = Issuer::new(ca_params(), &authority.key);
        let cert = params
            .signed_by(&key, &issuer)
            .map_err(|_| tls_error("Cannot sign hook leaf"))?;
        Ok(Self {
            expires,
            cert_pem: cert.pem(),
            key_pem: key.serialize_pem(),
        })
    }

    fn certified(self, authority: &Authority) -> Result<CertifiedKey, DomainError> {
        let cert = CertificateDer::from_pem_slice(self.cert_pem.as_bytes())
            .map_err(|_| tls_error("Invalid hook TLS certificate"))?;
        let verify_until = self
            .expires
            .checked_sub(1)
            .and_then(|epoch| u64::try_from(epoch).ok())
            .ok_or_else(|| tls_error("Invalid hook TLS expiry"))?;
        for host in ["127.0.0.1", "::1"] {
            let name = ServerName::try_from(host).map_err(|_| tls_error("Invalid TLS IP name"))?;
            for time in [
                UnixTime::now(),
                UnixTime::since_unix_epoch(std::time::Duration::from_secs(verify_until)),
            ] {
                authority
                    .verifier
                    .verify_server_cert(&cert, &[], &name, &[], time)
                    .map_err(|_| tls_error("Hook TLS leaf failed CA verification"))?;
            }
        }
        let secret = SecretBytes::from_vec(self.key_pem.into_bytes());
        let mut key = None;
        secret.with_exposed(&ScopeProof::mint_for_authorized_sink(), |bytes| {
            key = PrivateKeyDer::from_pem_slice(bytes).ok();
        });
        let key = key.ok_or_else(|| tls_error("Invalid hook TLS leaf key"))?;
        let provider = rustls::crypto::ring::default_provider();
        CertifiedKey::from_der(vec![cert], key, &provider)
            .map_err(|_| tls_error("Hook TLS leaf does not match its key"))
    }
}

pub(crate) struct Rotation {
    root: WriteRoot,
    key: ArcSwap<CertifiedKey>,
    expires: Mutex<i64>,
}

impl std::fmt::Debug for Rotation {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str("LoopbackTlsResolver")
    }
}

impl ResolvesServerCert for Rotation {
    fn resolve(&self, _: ClientHello<'_>) -> Option<Arc<CertifiedKey>> {
        Some(self.key.load_full())
    }
}

impl Rotation {
    pub(crate) fn open(path: &Path) -> Result<Arc<Self>, DomainError> {
        reject_worktree(path)?;
        let root = WriteRoot::create(path)?;
        reject_worktree(path)?;
        let (key, expires) = Self::load(&root, false)?;
        Ok(Arc::new(Self {
            root,
            key: ArcSwap::from_pointee(key),
            expires: Mutex::new(expires),
        }))
    }

    fn load(root: &WriteRoot, force: bool) -> Result<(CertifiedKey, i64), DomainError> {
        let lock = root.lock(OsStr::new(TLS_LOCK))?;
        let authority = authority(root, &lock)?;
        let now = OffsetDateTime::now_utc();
        if !force
            && let Some(bytes) =
                root.reader()
                    .read_optional(OsStr::new(LEAF), MAX_MATERIAL, true)?
        {
            let secret = SecretBytes::from_vec(bytes);
            let mut material: Option<LeafMaterial> = None;
            secret.with_exposed(&ScopeProof::mint_for_authorized_sink(), |bytes| {
                material = serde_json::from_slice(bytes).ok();
            });
            let material = material.ok_or_else(|| tls_error("Invalid hook TLS leaf record"))?;
            let expires = material.expires;
            if expires > (now + RENEWAL).unix_timestamp() {
                return Ok((material.certified(&authority)?, expires));
            }
        }
        let material = LeafMaterial::generate(&authority, now)?;
        let expires = material.expires;
        let bytes =
            serde_json::to_vec(&material).map_err(|_| tls_error("Cannot encode TLS leaf"))?;
        let secret = SecretBytes::from_vec(bytes);
        let key = material.certified(&authority)?;
        secret.with_exposed(&ScopeProof::mint_for_authorized_sink(), |bytes| {
            root.atomic_write(OsStr::new(LEAF), bytes, &lock)
        })?;
        Ok((key, expires))
    }

    pub(crate) fn rotate(&self, force: bool) -> Result<(), DomainError> {
        let mut expires = self
            .expires
            .lock()
            .map_err(|_| tls_error("TLS rotation lock poisoned"))?;
        if force || *expires <= (OffsetDateTime::now_utc() + RENEWAL).unix_timestamp() {
            let (key, next) = Self::load(&self.root, force)?;
            self.key.store(Arc::new(key));
            *expires = next;
        }
        Ok(())
    }

    pub(crate) fn acceptor(self: &Arc<Self>) -> Result<tokio_rustls::TlsAcceptor, DomainError> {
        let mut config = rustls::ServerConfig::builder_with_provider(Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_protocol_versions(&[&rustls::version::TLS13])
        .map_err(|_| tls_error("Cannot enable TLS 1.3"))?
        .with_no_client_auth()
        .with_cert_resolver(Arc::clone(self) as Arc<dyn ResolvesServerCert>);
        config.alpn_protocols = vec![b"http/1.1".to_vec()];
        config.send_tls13_tickets = 0;
        Ok(tokio_rustls::TlsAcceptor::from(Arc::new(config)))
    }

    #[cfg(test)]
    pub(crate) fn force_due_for_test(&self) {
        let mut expires = self
            .expires
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        *expires = 0;
    }

    #[cfg(test)]
    pub(crate) fn current_cert_der(&self) -> CertificateDer<'static> {
        self.key.load_full().cert[0].clone()
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]

    use super::*;
    use std::fs;
    use std::os::unix::fs::DirBuilderExt;

    struct Temp(PathBuf);

    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[tokio::test]
    async fn live_rotation_and_ca_name_constraints() {
        let path = std::env::temp_dir().join(format!("hook-rotation-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
        let path = Temp(path);
        let rotation = Rotation::open(&path.0).unwrap();
        let acceptor = rotation.acceptor().unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let cert = CertificateDer::from_pem_file(path.0.join(CA_CERT)).unwrap();
        let config = rustls::ClientConfig::builder_with_provider(Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_protocol_versions(&[&rustls::version::TLS13])
        .unwrap()
        .with_root_certificates(roots(cert).unwrap())
        .with_no_client_auth();
        let connector = tokio_rustls::TlsConnector::from(Arc::new(config));
        let connect = || async {
            let server = async {
                let (stream, _) = listener.accept().await.unwrap();
                acceptor.accept(stream).await.unwrap()
            };
            let client = async {
                let stream = tokio::net::TcpStream::connect(address).await.unwrap();
                connector
                    .connect(ServerName::IpAddress(address.ip().into()), stream)
                    .await
                    .unwrap()
            };
            let (server, client) = tokio::join!(server, client);
            let cert = client.get_ref().1.peer_certificates().unwrap()[0].clone();
            (server, client, cert)
        };
        let (mut old_server, mut old_client, first) = connect().await;
        rotation.rotate(true).unwrap();
        let (_, _, second) = connect().await;
        assert_ne!(first, second);
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let (written, read) = tokio::join!(old_server.write_u8(7), old_client.read_u8());
        written.unwrap();
        assert_eq!(read.unwrap(), 7);

        let root = WriteRoot::open(&path.0).unwrap();
        let lock = root.lock(OsStr::new(TLS_LOCK)).unwrap();
        let authority = authority(&root, &lock).unwrap();
        for subject in ["fixture.invalid", "192.0.2.1"] {
            let mut params = CertificateParams::new(vec![subject.into()]).unwrap();
            let now = OffsetDateTime::now_utc();
            params.not_before = now - Duration::minutes(5);
            params.not_after = now + Duration::days(1);
            let key = KeyPair::generate().unwrap();
            let leaf = params
                .signed_by(&key, &Issuer::new(ca_params(), &authority.key))
                .unwrap();
            let subject = ServerName::try_from(subject).unwrap();
            let error = authority
                .verifier
                .verify_server_cert(leaf.der(), &[], &subject, &[], UnixTime::now())
                .unwrap_err();
            assert!(
                format!("{error:?}").contains("NameConstraintViolation"),
                "{error:?}"
            );
        }
    }
}
