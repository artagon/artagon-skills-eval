use core::net::{IpAddr, SocketAddr};
use std::borrow::Borrow;
use std::fmt;
use std::path::Path;
use std::str::FromStr;

use serde::{Deserialize, Deserializer, Serialize, Serializer};
use sha2::{Digest as _, Sha256};
use subtle::ConstantTimeEq as _;

use crate::error::{DomainError, ReasonCode};

/// Maximum `KebabSlug` length matching `domain/primitives.py` (`1..=64` ASCII chars).
pub const MAX_KEBAB_SLUG_LEN: usize = 64;

/// Portable Darwin `sockaddr_un.sun_path` ceiling (`104` bytes minus NUL terminator = `103` UTF-8 bytes).
pub const MAX_UNIX_SOCKET_PATH_BYTES: usize = 103;

/// Validated `^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$` identifier (`1..=64` chars).
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct KebabSlug(Box<str>);

impl KebabSlug {
    pub fn new(value: &str) -> Result<Self, DomainError> {
        let bytes = value.as_bytes();
        if bytes.is_empty() || bytes.len() > MAX_KEBAB_SLUG_LEN {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "KebabSlug length must be within 1..=64 characters",
            ));
        }
        if !bytes[0].is_ascii_lowercase()
            || bytes[bytes.len() - 1] == b'-'
            || value.contains("--")
            || !bytes
                .iter()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'-')
        {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "KebabSlug must match ^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$",
            ));
        }
        Ok(Self(value.into()))
    }

    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for KebabSlug {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl AsRef<str> for KebabSlug {
    fn as_ref(&self) -> &str {
        &self.0
    }
}

impl Borrow<str> for KebabSlug {
    fn borrow(&self) -> &str {
        &self.0
    }
}

impl TryFrom<&str> for KebabSlug {
    type Error = DomainError;

    fn try_from(value: &str) -> Result<Self, Self::Error> {
        Self::new(value)
    }
}

impl TryFrom<String> for KebabSlug {
    type Error = DomainError;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        let _ = Self::new(&value)?;
        Ok(Self(value.into_boxed_str()))
    }
}

impl FromStr for KebabSlug {
    type Err = DomainError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::new(s)
    }
}

impl Serialize for KebabSlug {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.0)
    }
}

impl<'de> Deserialize<'de> for KebabSlug {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let raw = String::deserialize(deserializer)?;
        Self::try_from(raw).map_err(|e| serde::de::Error::custom(e.message()))
    }
}

/// Nominal rule identifier (`KebabSlug`) preventing accidental swap with `BundleName`.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct RuleId(KebabSlug);

impl RuleId {
    pub fn new(value: &str) -> Result<Self, DomainError> {
        KebabSlug::new(value).map(Self)
    }

    /// Derive deterministic `<bundle_name>-r<index>` fallback rule identifier.
    pub fn derive_default(bundle: &BundleName, index: usize) -> Result<Self, DomainError> {
        let candidate = format!("{bundle}-r{index}");
        Self::try_from(candidate)
    }

    #[must_use]
    pub fn as_str(&self) -> &str {
        self.0.as_str()
    }

    #[must_use]
    pub const fn as_slug(&self) -> &KebabSlug {
        &self.0
    }
}

impl fmt::Display for RuleId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl AsRef<str> for RuleId {
    fn as_ref(&self) -> &str {
        self.as_str()
    }
}

impl Borrow<str> for RuleId {
    fn borrow(&self) -> &str {
        self.as_str()
    }
}

impl TryFrom<&str> for RuleId {
    type Error = DomainError;

    fn try_from(value: &str) -> Result<Self, Self::Error> {
        Self::new(value)
    }
}

impl TryFrom<String> for RuleId {
    type Error = DomainError;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        KebabSlug::try_from(value).map(Self)
    }
}

impl FromStr for RuleId {
    type Err = DomainError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::new(s)
    }
}

/// Nominal hook bundle name (`KebabSlug`) preventing accidental swap with `RuleId`.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct BundleName(KebabSlug);

impl BundleName {
    pub fn new(value: &str) -> Result<Self, DomainError> {
        KebabSlug::new(value).map(Self)
    }

    #[must_use]
    pub fn as_str(&self) -> &str {
        self.0.as_str()
    }

    #[must_use]
    pub const fn as_slug(&self) -> &KebabSlug {
        &self.0
    }
}

impl fmt::Display for BundleName {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl AsRef<str> for BundleName {
    fn as_ref(&self) -> &str {
        self.as_str()
    }
}

impl Borrow<str> for BundleName {
    fn borrow(&self) -> &str {
        self.as_str()
    }
}

impl TryFrom<&str> for BundleName {
    type Error = DomainError;

    fn try_from(value: &str) -> Result<Self, Self::Error> {
        Self::new(value)
    }
}

impl TryFrom<String> for BundleName {
    type Error = DomainError;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        KebabSlug::try_from(value).map(Self)
    }
}

impl FromStr for BundleName {
    type Err = DomainError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::new(s)
    }
}

/// Validated POSIX Unix Domain Socket path (`1..=103` UTF-8 bytes, zero NUL/control characters,
/// zero `..` traversal segments).
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct UnixSocketPath(Box<str>);

impl UnixSocketPath {
    pub fn new(value: &str) -> Result<Self, DomainError> {
        if value.is_empty() {
            return Err(DomainError::path_safety(
                ReasonCode::PathSafetyViolation,
                "Unix socket path must not be empty",
            ));
        }
        if value.len() > MAX_UNIX_SOCKET_PATH_BYTES {
            return Err(DomainError::path_safety(
                ReasonCode::PathSafetyViolation,
                "Unix socket path exceeds portable 103-byte sun_path ceiling; pass --socket <short-0o700-path>",
            ));
        }
        if value.chars().any(char::is_control) {
            return Err(DomainError::path_safety(
                ReasonCode::PathSafetyViolation,
                "Unix socket path must not contain NUL or control characters",
            ));
        }
        if value.split('/').any(|seg| seg == "..") {
            return Err(DomainError::path_safety(
                ReasonCode::PathSafetyViolation,
                "Unix socket path must not contain '..' traversal segments",
            ));
        }
        Ok(Self(value.into()))
    }

    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }

    #[must_use]
    pub fn as_path(&self) -> &Path {
        Path::new(&*self.0)
    }
}

impl fmt::Display for UnixSocketPath {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl AsRef<str> for UnixSocketPath {
    fn as_ref(&self) -> &str {
        &self.0
    }
}

impl AsRef<Path> for UnixSocketPath {
    fn as_ref(&self) -> &Path {
        self.as_path()
    }
}

impl TryFrom<&str> for UnixSocketPath {
    type Error = DomainError;

    fn try_from(value: &str) -> Result<Self, Self::Error> {
        Self::new(value)
    }
}

impl TryFrom<String> for UnixSocketPath {
    type Error = DomainError;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        let _ = Self::new(&value)?;
        Ok(Self(value.into_boxed_str()))
    }
}

impl FromStr for UnixSocketPath {
    type Err = DomainError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::new(s)
    }
}

impl Serialize for UnixSocketPath {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.0)
    }
}

impl<'de> Deserialize<'de> for UnixSocketPath {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let raw = String::deserialize(deserializer)?;
        Self::try_from(raw).map_err(|e| serde::de::Error::custom(e.message()))
    }
}

/// Strictly loopback socket bind address (`127.0.0.0/8:<port>` or `[::1]:<port>`).
///
/// Unconditionally rejects wildcard (`0.0.0.0`, `::`), IPv4-mapped IPv6 (`[::ffff:127.0.0.1]`),
/// and non-loopback network addresses with `ExitCode::Policy (3)` / `ReasonCode::PolicyViolation`.
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct LoopbackBindAddr(SocketAddr);

impl LoopbackBindAddr {
    pub fn from_socket_addr(addr: SocketAddr) -> Result<Self, DomainError> {
        let is_strict_loopback = match addr.ip() {
            IpAddr::V4(v4) => v4.is_loopback(),
            IpAddr::V6(v6) => v6.is_loopback(),
        };
        if !is_strict_loopback {
            return Err(DomainError::policy(
                ReasonCode::PolicyViolation,
                "Non-loopback or wildcard bind address is forbidden; bind strictly to 127.0.0.1 or [::1]",
            ));
        }
        Ok(Self(addr))
    }

    pub fn from_ip_port(ip: IpAddr, port: u16) -> Result<Self, DomainError> {
        Self::from_socket_addr(SocketAddr::new(ip, port))
    }

    pub fn parse(value: &str) -> Result<Self, DomainError> {
        if let Ok(addr) = value.parse::<SocketAddr>() {
            return Self::from_socket_addr(addr);
        }
        let trimmed = value
            .strip_prefix('[')
            .and_then(|s| s.strip_suffix(']'))
            .unwrap_or(value);
        if let Ok(ip) = trimmed.parse::<IpAddr>() {
            let is_strict_loopback = match ip {
                IpAddr::V4(v4) => v4.is_loopback(),
                IpAddr::V6(v6) => v6.is_loopback(),
            };
            if !is_strict_loopback {
                return Err(DomainError::policy(
                    ReasonCode::PolicyViolation,
                    "Non-loopback or wildcard bind address is forbidden; bind strictly to 127.0.0.1 or [::1]",
                ));
            }
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Loopback bind address must include an explicit :port",
            ));
        }
        Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Invalid loopback socket address syntax; expected 127.0.0.1:<port> or [::1]:<port>",
        ))
    }

    #[must_use]
    pub const fn as_socket_addr(self) -> SocketAddr {
        self.0
    }

    #[must_use]
    pub const fn ip(self) -> IpAddr {
        self.0.ip()
    }

    #[must_use]
    pub const fn port(self) -> u16 {
        self.0.port()
    }
}

impl fmt::Display for LoopbackBindAddr {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(&self.0, f)
    }
}

impl TryFrom<SocketAddr> for LoopbackBindAddr {
    type Error = DomainError;

    fn try_from(addr: SocketAddr) -> Result<Self, Self::Error> {
        Self::from_socket_addr(addr)
    }
}

impl TryFrom<&str> for LoopbackBindAddr {
    type Error = DomainError;

    fn try_from(value: &str) -> Result<Self, Self::Error> {
        Self::parse(value)
    }
}

impl FromStr for LoopbackBindAddr {
    type Err = DomainError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::parse(s)
    }
}

impl Serialize for LoopbackBindAddr {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.collect_str(&self.0)
    }
}

impl<'de> Deserialize<'de> for LoopbackBindAddr {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let raw = String::deserialize(deserializer)?;
        Self::parse(&raw).map_err(|e| serde::de::Error::custom(e.message()))
    }
}

/// Lowercase 64-hex SHA-256 digest with constant-time equality via `subtle::ConstantTimeEq`.
#[derive(Copy, Clone)]
pub struct Sha256Digest([u8; 32]);

impl Sha256Digest {
    #[must_use]
    pub const fn from_bytes(bytes: [u8; 32]) -> Self {
        Self(bytes)
    }

    #[must_use]
    pub fn compute(data: &[u8]) -> Self {
        let digest = Sha256::digest(data);
        let mut out = [0u8; 32];
        out.copy_from_slice(&digest);
        Self(out)
    }

    pub fn from_hex(hex_str: &str) -> Result<Self, DomainError> {
        if hex_str.len() != 64
            || !hex_str
                .bytes()
                .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
        {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "SHA-256 digest must be an exact 64-character lowercase hexadecimal string",
            ));
        }
        let mut out = [0u8; 32];
        hex::decode_to_slice(hex_str, &mut out).map_err(|_| {
            DomainError::validation(
                ReasonCode::ValidationFailed,
                "Invalid lowercase hexadecimal SHA-256 digest",
            )
        })?;
        Ok(Self(out))
    }

    #[must_use]
    pub const fn as_bytes(&self) -> &[u8; 32] {
        &self.0
    }

    #[must_use]
    pub fn to_hex(&self) -> String {
        hex::encode(self.0)
    }
}

impl PartialEq for Sha256Digest {
    fn eq(&self, other: &Self) -> bool {
        bool::from(self.0.ct_eq(&other.0))
    }
}

impl Eq for Sha256Digest {}

impl fmt::Display for Sha256Digest {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.to_hex())
    }
}

impl fmt::Debug for Sha256Digest {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Sha256Digest({})", self.to_hex())
    }
}

impl TryFrom<&str> for Sha256Digest {
    type Error = DomainError;

    fn try_from(value: &str) -> Result<Self, Self::Error> {
        Self::from_hex(value)
    }
}

impl FromStr for Sha256Digest {
    type Err = DomainError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::from_hex(s)
    }
}

impl Serialize for Sha256Digest {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.to_hex())
    }
}

impl<'de> Deserialize<'de> for Sha256Digest {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let raw = String::deserialize(deserializer)?;
        Self::from_hex(&raw).map_err(|e| serde::de::Error::custom(e.message()))
    }
}
