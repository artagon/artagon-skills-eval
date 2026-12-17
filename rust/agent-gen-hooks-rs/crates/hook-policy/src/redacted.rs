use core::marker::PhantomData;
use std::fmt;

use secrecy::{ExposeSecret as _, SecretBox};
use zeroize::Zeroize as _;

use crate::error::DomainError;
use crate::types::Sha256Digest;

/// Canonical redaction placeholder matching Python `REDACTED_PLACEHOLDER`.
pub const REDACTED_PLACEHOLDER: &str = "<redacted>";

mod private {
    use secrecy::{ExposeSecret as _, SecretBox};

    pub trait Sealed {}

    pub trait SecretStorage: Sealed {
        type Storage;
        fn borrow_secret(storage: &Self::Storage) -> &Self;
    }

    pub(super) struct Seal(pub(super) ());

    impl Sealed for str {}
    impl SecretStorage for str {
        type Storage = SecretBox<str>;

        fn borrow_secret(storage: &Self::Storage) -> &Self {
            storage.expose_secret()
        }
    }

    impl Sealed for [u8] {}
    impl SecretStorage for [u8] {
        type Storage = SecretBox<[u8]>;

        fn borrow_secret(storage: &Self::Storage) -> &Self {
            storage.expose_secret()
        }
    }
}

/// Marker trait for types that can be stored inside `Redacted<T>` (`str` and `[u8]`).
pub trait Redactable: private::SecretStorage {}
impl Redactable for str {}
impl Redactable for [u8] {}

/// Return-type constraint preventing `Redacted::with_exposed` from accidentally returning
/// cloned secret strings or byte buffers.
pub trait NonSecret: private::Sealed {}

impl private::Sealed for () {}
impl NonSecret for () {}

impl private::Sealed for bool {}
impl NonSecret for bool {}

impl private::Sealed for Sha256Digest {}
impl NonSecret for Sha256Digest {}

impl<R: NonSecret> private::Sealed for Result<R, DomainError> {}
impl<R: NonSecret> NonSecret for Result<R, DomainError> {}

/// Witness token authorizing boundary sink exposure of a `Redacted<T>` secret.
pub struct ScopeProof<'a> {
    _seal: private::Seal,
    _lifetime: PhantomData<&'a ()>,
}

impl ScopeProof<'_> {
    /// Mint an explicit sink-scope proof for authorized transport/file emission boundaries
    /// (such as writing a `0o600` Bearer token file or formatting an outbound `Authorization` header).
    #[must_use]
    pub const fn mint_for_authorized_sink() -> Self {
        Self {
            _seal: private::Seal(()),
            _lifetime: PhantomData,
        }
    }
}

/// Zeroize-on-drop opaque secret wrapper backed privately by `secrecy::SecretBox`.
///
/// - `Debug` and `Display` unconditionally render `"<redacted>"`.
/// - Deliberately omits `Clone`, `Serialize`, `Deserialize`, `PartialEq`, `Eq`, `Hash`, `Default`,
///   `Deref`, and `AsRef`.
pub struct Redacted<T: Redactable + ?Sized>(<T as private::SecretStorage>::Storage);

/// Alias for `Redacted<str>`.
pub type SecretText = Redacted<str>;

/// Alias for `Redacted<[u8]>`.
pub type SecretBytes = Redacted<[u8]>;

impl Redacted<str> {
    #[must_use]
    pub fn new_str(secret: Box<str>) -> Self {
        Self(SecretBox::new(secret))
    }

    /// Zeroizes the temporary `String` allocation capacity tail while moving into `SecretBox<str>`.
    #[must_use]
    pub fn from_string(mut secret: String) -> Self {
        let boxed: Box<str> = secret.as_str().into();
        secret.zeroize();
        Self(SecretBox::new(boxed))
    }

    /// Compute a fixed-length SHA-256 digest of the secret UTF-8 bytes without exposing the secret.
    #[must_use]
    pub fn sha256_digest(&self) -> Sha256Digest {
        Sha256Digest::compute(self.0.expose_secret().as_bytes())
    }

    /// Verify a candidate string in constant time via fixed-length SHA-256 + `subtle::ConstantTimeEq`.
    #[must_use]
    pub fn constant_time_eq_str(&self, candidate: &str) -> bool {
        self.sha256_digest() == Sha256Digest::compute(candidate.as_bytes())
    }
}

impl Redacted<[u8]> {
    #[must_use]
    pub fn new_bytes(secret: Box<[u8]>) -> Self {
        Self(SecretBox::new(secret))
    }

    /// Zeroizes the temporary `Vec<u8>` buffer while moving into `SecretBox<[u8]>`.
    #[must_use]
    pub fn from_vec(mut secret: Vec<u8>) -> Self {
        let boxed: Box<[u8]> = secret.as_slice().into();
        secret.zeroize();
        Self(SecretBox::new(boxed))
    }

    /// Compute a fixed-length SHA-256 digest of the secret bytes without exposing the secret.
    #[must_use]
    pub fn sha256_digest(&self) -> Sha256Digest {
        Sha256Digest::compute(self.0.expose_secret())
    }

    /// Verify candidate bytes in constant time via fixed-length SHA-256 + `subtle::ConstantTimeEq`.
    #[must_use]
    pub fn constant_time_eq_bytes(&self, candidate: &[u8]) -> bool {
        self.sha256_digest() == Sha256Digest::compute(candidate)
    }
}

impl<T: Redactable + ?Sized> Redacted<T> {
    /// Leak-hygiene boundary accessor restricting return types to `NonSecret`.
    pub fn with_exposed<R: NonSecret>(
        &self,
        _proof: &ScopeProof<'_>,
        f: impl FnOnce(&T) -> R,
    ) -> R {
        f(<T as private::SecretStorage>::borrow_secret(&self.0))
    }
}

impl<T: Redactable + ?Sized> fmt::Debug for Redacted<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(REDACTED_PLACEHOLDER)
    }
}

impl<T: Redactable + ?Sized> fmt::Display for Redacted<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(REDACTED_PLACEHOLDER)
    }
}

impl From<Box<str>> for Redacted<str> {
    fn from(secret: Box<str>) -> Self {
        Self::new_str(secret)
    }
}

impl From<String> for Redacted<str> {
    fn from(secret: String) -> Self {
        Self::from_string(secret)
    }
}

impl From<Box<[u8]>> for Redacted<[u8]> {
    fn from(secret: Box<[u8]>) -> Self {
        Self::new_bytes(secret)
    }
}

impl From<Vec<u8>> for Redacted<[u8]> {
    fn from(secret: Vec<u8>) -> Self {
        Self::from_vec(secret)
    }
}
