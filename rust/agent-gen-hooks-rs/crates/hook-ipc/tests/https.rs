#![forbid(unsafe_code)]
#![allow(clippy::unwrap_used)]
#![cfg(feature = "client-http")]

use std::fs::{self, DirBuilder};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::os::unix::fs::DirBuilderExt;
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::time::Duration;

use rcgen::{BasicConstraints, CertificateParams, IsCa, Issuer, KeyPair, KeyUsagePurpose};
use rustls::pki_types::{PrivateKeyDer, PrivatePkcs8KeyDer};

#[test]
fn client_https_pins_ca_and_ignores_proxy_and_redirect() {
    let root = std::env::temp_dir().join(format!("ipc-tls-{}", std::process::id()));
    DirBuilder::new().mode(0o700).create(&root).unwrap();
    struct Temp(std::path::PathBuf);
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    let root = Temp(root);
    let mut ca = CertificateParams::default();
    ca.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
    ca.key_usages = vec![KeyUsagePurpose::KeyCertSign];
    let ca_key = KeyPair::generate().unwrap();
    let ca_cert = ca.self_signed(&ca_key).unwrap();
    let ca_path = root.0.join("ca.pem");
    fs::write(&ca_path, ca_cert.pem()).unwrap();
    let leaf_key = KeyPair::generate().unwrap();
    let leaf = CertificateParams::new(vec!["127.0.0.1".into()])
        .unwrap()
        .signed_by(&leaf_key, &Issuer::new(ca, ca_key))
        .unwrap();
    let key = PrivateKeyDer::Pkcs8(PrivatePkcs8KeyDer::from(leaf_key.serialize_der()));
    let config = rustls::ServerConfig::builder_with_provider(Arc::new(
        rustls::crypto::ring::default_provider(),
    ))
    .with_protocol_versions(&[&rustls::version::TLS13])
    .unwrap()
    .with_no_client_auth()
    .with_single_cert(vec![leaf.der().clone()], key)
    .unwrap();
    let config = Arc::new(config);
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    listener.set_nonblocking(true).unwrap();
    let address = listener.local_addr().unwrap();
    let decoy = TcpListener::bind("127.0.0.1:0").unwrap();
    decoy.set_nonblocking(true).unwrap();
    let decoy_address = decoy.local_addr().unwrap();
    let server = std::thread::spawn(move || {
        for response in [
            "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}".to_owned(),
            format!(
                "HTTP/1.1 307 Temporary Redirect\r\nLocation: https://{decoy_address}/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            ),
        ] {
            let deadline = std::time::Instant::now() + Duration::from_secs(10);
            let socket = loop {
                match listener.accept() {
                    Ok((sock, _)) => {
                        sock.set_nonblocking(false).unwrap();
                        break sock;
                    }
                    Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => {
                        assert!(
                            std::time::Instant::now() < deadline,
                            "timed out waiting for HTTPS client connection"
                        );
                        std::thread::sleep(Duration::from_millis(10));
                    }
                    Err(err) => panic!("HTTPS test accept failed: {err}"),
                }
            };
            socket
                .set_read_timeout(Some(Duration::from_secs(2)))
                .unwrap();
            let session = rustls::ServerConnection::new(Arc::clone(&config)).unwrap();
            let mut stream = BufReader::new(rustls::StreamOwned::new(session, socket));
            let mut length = None;
            let mut authorized = false;
            loop {
                let mut line = String::new();
                assert!(stream.read_line(&mut line).unwrap() > 0);
                if line == "\r\n" {
                    break;
                }
                if let Some((name, value)) = line.split_once(':') {
                    if name.eq_ignore_ascii_case("content-length") {
                        length = Some(value.trim().parse::<usize>().unwrap());
                    }
                    if name.eq_ignore_ascii_case("authorization") {
                        authorized = value.trim() == "Bearer fixture-token";
                    }
                }
            }
            assert!(authorized);
            let mut request = vec![0; length.unwrap()];
            stream.read_exact(&mut request).unwrap();
            assert_eq!(request, b"{}");
            assert_eq!(
                stream.get_ref().conn.protocol_version(),
                Some(rustls::ProtocolVersion::TLSv1_3)
            );
            stream.get_mut().write_all(response.as_bytes()).unwrap();
            stream.get_mut().conn.send_close_notify();
            stream.get_mut().flush().unwrap();
        }
    });
    for expected in [0, 2] {
        let mut client = Command::new(env!("CARGO_BIN_EXE_agent-gen-hook-dispatch"))
            .args([
                "--rule",
                "fixture-r0",
                "--event",
                "PreToolUse",
                "--fail-closed",
                "--https",
            ])
            .arg(format!("https://{address}/v1/claude/PreToolUse/fixture-r0"))
            .arg("--ca-cert")
            .arg(&ca_path)
            .args(["--token-env", "FIXTURE_HOOK_TOKEN"])
            .env("FIXTURE_HOOK_TOKEN", "fixture-token")
            .env("HTTPS_PROXY", format!("http://{decoy_address}"))
            .env("https_proxy", format!("http://{decoy_address}"))
            .env_remove("NO_PROXY")
            .env_remove("no_proxy")
            .stdin(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        client.stdin.take().unwrap().write_all(b"{}").unwrap();
        let output = client.wait_with_output().unwrap();
        assert_eq!(output.status.code(), Some(expected), "{output:?}");
    }
    server.join().unwrap();
    assert_eq!(
        decoy.accept().unwrap_err().kind(),
        std::io::ErrorKind::WouldBlock
    );
}
