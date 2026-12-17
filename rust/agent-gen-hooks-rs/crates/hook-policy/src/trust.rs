use std::collections::BTreeMap;
use std::fmt;

use toml_edit::{DocumentMut, Item, Table, value};

use crate::error::{DomainError, ReasonCode};
use crate::types::{BundleName, Sha256Digest};

/// Canonical schema version string for `$XDG_CONFIG_HOME/agent-gen/trust.toml`.
pub const TRUST_STORE_SCHEMA_VERSION: &str = "hook-trust/v1";

const SCHEMA_VERSION_KEY: &str = "schema_version";
const BUNDLE_PINS_TABLE: &str = "bundle_pins";
const POLICY_IR_PINS_TABLE: &str = "policy_ir_pins";

/// Which pin table inside `trust.toml` (`hook-trust/v1`) an entry belongs to.
#[derive(Copy, Clone, Debug, PartialEq, Eq, Hash)]
pub enum TrustPinKind {
    Bundle,
    PolicyIr,
}

/// Comment-preserving `trust.toml` (`hook-trust/v1`) parser, verifier, and editor backed by
/// strict TOML 1.0 `toml_edit 0.22.27` (`DocumentMut`).
///
/// Preserves existing comments, blank lines, and untouched entries across `set_*_pin` /
/// `remove_*_pin` round-trips, and performs all SHA-256 comparisons in constant time via
/// `Sha256Digest` (`subtle::ConstantTimeEq`).
#[derive(Clone, Debug)]
pub struct TrustStore {
    doc: DocumentMut,
    bundle_pins: BTreeMap<BundleName, Sha256Digest>,
    policy_ir_pins: BTreeMap<BundleName, Sha256Digest>,
}

impl Default for TrustStore {
    fn default() -> Self {
        Self::new()
    }
}

impl TrustStore {
    /// Construct an empty `hook-trust/v1` store with `[bundle_pins]` and `[policy_ir_pins]` tables.
    #[must_use]
    pub fn new() -> Self {
        let mut doc = DocumentMut::new();
        doc[SCHEMA_VERSION_KEY] = value(TRUST_STORE_SCHEMA_VERSION);
        let mut bundle_tbl = Table::new();
        bundle_tbl.set_implicit(false);
        doc[BUNDLE_PINS_TABLE] = Item::Table(bundle_tbl);
        let mut ir_tbl = Table::new();
        ir_tbl.set_implicit(false);
        doc[POLICY_IR_PINS_TABLE] = Item::Table(ir_tbl);
        Self {
            doc,
            bundle_pins: BTreeMap::new(),
            policy_ir_pins: BTreeMap::new(),
        }
    }

    /// Parse and validate a `hook-trust/v1` TOML 1.0 document while retaining formatting/comments.
    pub fn parse(raw_toml: &str) -> Result<Self, DomainError> {
        if raw_toml.contains('\r') {
            return Err(DomainError::validation(
                ReasonCode::SchemaParseError,
                "CR/CRLF line endings are forbidden in trust.toml; use LF-only UTF-8",
            ));
        }
        let doc: DocumentMut = raw_toml.parse().map_err(|_| {
            // Never echo raw TOML parse snippets that could contain sensitive values.
            DomainError::validation(
                ReasonCode::SchemaParseError,
                "Invalid TOML 1.0 syntax in trust.toml",
            )
        })?;

        for (key, _item) in doc.iter() {
            if !matches!(
                key,
                SCHEMA_VERSION_KEY | BUNDLE_PINS_TABLE | POLICY_IR_PINS_TABLE
            ) {
                return Err(DomainError::validation(
                    ReasonCode::SchemaParseError,
                    "Unknown top-level key in trust.toml; allowed keys are schema_version, bundle_pins, policy_ir_pins",
                ));
            }
        }

        if let Some(ver_item) = doc.get(SCHEMA_VERSION_KEY) {
            let Some(ver_str) = ver_item.as_str() else {
                return Err(DomainError::validation(
                    ReasonCode::SchemaParseError,
                    "trust.toml schema_version must be a string",
                ));
            };
            if ver_str != TRUST_STORE_SCHEMA_VERSION {
                return Err(DomainError::validation(
                    ReasonCode::SchemaParseError,
                    "Unsupported trust.toml schema_version; expected hook-trust/v1",
                ));
            }
        }

        let bundle_pins = parse_pin_table(doc.get(BUNDLE_PINS_TABLE), BUNDLE_PINS_TABLE)?;
        let policy_ir_pins = parse_pin_table(doc.get(POLICY_IR_PINS_TABLE), POLICY_IR_PINS_TABLE)?;

        Ok(Self {
            doc,
            bundle_pins,
            policy_ir_pins,
        })
    }

    #[must_use]
    pub const fn bundle_pins(&self) -> &BTreeMap<BundleName, Sha256Digest> {
        &self.bundle_pins
    }

    #[must_use]
    pub const fn policy_ir_pins(&self) -> &BTreeMap<BundleName, Sha256Digest> {
        &self.policy_ir_pins
    }

    #[must_use]
    pub fn get_pin(&self, kind: TrustPinKind, bundle: &BundleName) -> Option<&Sha256Digest> {
        match kind {
            TrustPinKind::Bundle => self.bundle_pins.get(bundle),
            TrustPinKind::PolicyIr => self.policy_ir_pins.get(bundle),
        }
    }

    /// Insert or update a `[bundle_pins]` entry while preserving all surrounding comments.
    pub fn set_bundle_pin(&mut self, bundle: BundleName, digest: Sha256Digest) {
        upsert_table_pin(&mut self.doc, BUNDLE_PINS_TABLE, bundle.as_str(), &digest);
        self.bundle_pins.insert(bundle, digest);
    }

    /// Insert or update a `[policy_ir_pins]` entry while preserving all surrounding comments.
    pub fn set_policy_ir_pin(&mut self, bundle: BundleName, digest: Sha256Digest) {
        upsert_table_pin(
            &mut self.doc,
            POLICY_IR_PINS_TABLE,
            bundle.as_str(),
            &digest,
        );
        self.policy_ir_pins.insert(bundle, digest);
    }

    /// Insert or update a pin of `kind`.
    pub fn set_pin(&mut self, kind: TrustPinKind, bundle: BundleName, digest: Sha256Digest) {
        match kind {
            TrustPinKind::Bundle => self.set_bundle_pin(bundle, digest),
            TrustPinKind::PolicyIr => self.set_policy_ir_pin(bundle, digest),
        }
    }

    /// Remove a `[bundle_pins]` entry if present, preserving comments on remaining items.
    pub fn remove_bundle_pin(&mut self, bundle: &BundleName) -> bool {
        let removed = self.bundle_pins.remove(bundle).is_some();
        if removed
            && let Some(tbl) = self
                .doc
                .get_mut(BUNDLE_PINS_TABLE)
                .and_then(Item::as_table_mut)
        {
            let _ = tbl.remove(bundle.as_str());
        }
        removed
    }

    /// Remove a `[policy_ir_pins]` entry if present, preserving comments on remaining items.
    pub fn remove_policy_ir_pin(&mut self, bundle: &BundleName) -> bool {
        let removed = self.policy_ir_pins.remove(bundle).is_some();
        if removed
            && let Some(tbl) = self
                .doc
                .get_mut(POLICY_IR_PINS_TABLE)
                .and_then(Item::as_table_mut)
        {
            let _ = tbl.remove(bundle.as_str());
        }
        removed
    }

    /// Verify a candidate `Sha256Digest` against `[policy_ir_pins]` in constant time.
    ///
    /// Fails closed with `ExitCode::TrustDenied (6)` / `ReasonCode::HookTrustRequired` if unpinned
    /// or mismatched.
    pub fn verify_policy_ir_digest(
        &self,
        bundle: &BundleName,
        actual: &Sha256Digest,
    ) -> Result<(), DomainError> {
        let Some(pinned) = self.policy_ir_pins.get(bundle) else {
            return Err(DomainError::trust_denied(
                ReasonCode::HookTrustRequired,
                "Policy IR bundle is not pinned in trust.toml [policy_ir_pins]; run agent-gen-hooks pin --kind policy-ir --write",
            )
            .with_detail("bundle_name", bundle.as_str()));
        };
        if pinned != actual {
            return Err(DomainError::trust_denied(
                ReasonCode::HookTrustRequired,
                "Policy IR SHA-256 digest does not match pinned trust.toml [policy_ir_pins] entry",
            )
            .with_detail("bundle_name", bundle.as_str()));
        }
        Ok(())
    }

    /// Compute `sha256(raw_ir_bytes)` and verify in constant time against `[policy_ir_pins]`.
    pub fn verify_policy_ir_bytes(
        &self,
        bundle: &BundleName,
        raw_ir_bytes: &[u8],
    ) -> Result<Sha256Digest, DomainError> {
        let actual = Sha256Digest::compute(raw_ir_bytes);
        self.verify_policy_ir_digest(bundle, &actual)?;
        Ok(actual)
    }

    /// Verify a candidate `Sha256Digest` against `[bundle_pins]` in constant time.
    pub fn verify_bundle_digest(
        &self,
        bundle: &BundleName,
        actual: &Sha256Digest,
    ) -> Result<(), DomainError> {
        let Some(pinned) = self.bundle_pins.get(bundle) else {
            return Err(DomainError::trust_denied(
                ReasonCode::HookTrustRequired,
                "Hook bundle is not pinned in trust.toml [bundle_pins]; run agent-gen-hooks pin --kind bundle --write",
            )
            .with_detail("bundle_name", bundle.as_str()));
        };
        if pinned != actual {
            return Err(DomainError::trust_denied(
                ReasonCode::HookTrustRequired,
                "Hook bundle SHA-256 digest does not match pinned trust.toml [bundle_pins] entry",
            )
            .with_detail("bundle_name", bundle.as_str()));
        }
        Ok(())
    }

    /// Compute `sha256(raw_bundle_bytes)` and verify in constant time against `[bundle_pins]`.
    pub fn verify_bundle_bytes(
        &self,
        bundle: &BundleName,
        raw_bundle_bytes: &[u8],
    ) -> Result<Sha256Digest, DomainError> {
        let actual = Sha256Digest::compute(raw_bundle_bytes);
        self.verify_bundle_digest(bundle, &actual)?;
        Ok(actual)
    }

    /// Render the comment-preserving TOML document as LF-terminated UTF-8 text.
    #[must_use]
    pub fn to_toml_string(&self) -> String {
        let mut out = self.doc.to_string();
        if !out.ends_with('\n') {
            out.push('\n');
        }
        out
    }
}

impl fmt::Display for TrustStore {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.to_toml_string())
    }
}

fn parse_pin_table(
    maybe_item: Option<&Item>,
    table_name: &'static str,
) -> Result<BTreeMap<BundleName, Sha256Digest>, DomainError> {
    let mut pins = BTreeMap::new();
    let Some(item) = maybe_item else {
        return Ok(pins);
    };
    let Some(table) = item.as_table() else {
        return Err(DomainError::validation(
            ReasonCode::SchemaParseError,
            "trust.toml pin section must be a TOML table",
        )
        .with_detail("field_path", table_name));
    };
    for (raw_key, val_item) in table {
        let bundle = BundleName::new(raw_key)
            .map_err(|e| e.with_detail("field_path", format!("{table_name}.{raw_key}")))?;
        let Some(raw_hex) = val_item.as_str() else {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "trust.toml pin digest value must be a 64-character lowercase hex string",
            )
            .with_detail("field_path", format!("{table_name}.{raw_key}")));
        };
        let digest = Sha256Digest::from_hex(raw_hex)
            .map_err(|e| e.with_detail("field_path", format!("{table_name}.{raw_key}")))?;
        pins.insert(bundle, digest);
    }
    Ok(pins)
}

fn upsert_table_pin(doc: &mut DocumentMut, table_name: &str, key: &str, digest: &Sha256Digest) {
    if !doc.contains_key(table_name) {
        let mut tbl = Table::new();
        tbl.set_implicit(false);
        doc[table_name] = Item::Table(tbl);
    }
    if let Some(tbl) = doc.get_mut(table_name).and_then(Item::as_table_mut) {
        if let Some(existing_val) = tbl.get_mut(key).and_then(Item::as_value_mut) {
            // Preserve inline prefix/suffix comment decor when updating an existing pin!
            let decor = existing_val.decor().clone();
            let mut replacement = toml_edit::Value::from(digest.to_hex());
            *replacement.decor_mut() = decor;
            *existing_val = replacement;
        } else {
            tbl[key] = value(digest.to_hex());
        }
    }
}
