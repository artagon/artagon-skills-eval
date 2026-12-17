use std::env;
use std::ffi::OsStr;
use std::path::{Path, PathBuf};

use hook_policy::{
    BundleName, DomainError, MAX_POLICY_IR_BYTES, PolicyIr, ReasonCode, Sha256Digest, TrustPinKind,
    TrustStore,
};

use crate::fs::{
    ReadRoot, WriteRoot, absolute, fd_identity, has_git_marker, io_error, parent_and_name,
    read_file, walk_existing_prefix,
};

const TRUST_MAXIMUM: usize = MAX_POLICY_IR_BYTES;

pub fn default_trust_path() -> Result<PathBuf, DomainError> {
    let base = env::var_os("XDG_CONFIG_HOME")
        .filter(|path| !path.is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            env::var_os("HOME")
                .filter(|path| !path.is_empty())
                .map(|home| PathBuf::from(home).join(".config"))
        })
        .ok_or_else(|| io_error("Set XDG_CONFIG_HOME or HOME to locate the trust store"))?;
    if !base.is_absolute() {
        return Err(io_error("Trust configuration base must be absolute"));
    }
    Ok(base.join("agent-gen/trust.toml"))
}

fn untrusted() -> DomainError {
    DomainError::trust_denied(
        ReasonCode::HookTrustRequired,
        "Trust store must be outside the project and worktree",
    )
}

pub fn reject_worktree(path: &Path) -> Result<(), DomainError> {
    for ancestor in walk_existing_prefix(path)?.entries {
        if has_git_marker(&ancestor)? {
            return Err(untrusted());
        }
    }
    Ok(())
}

pub fn check_trust_scope(store: &Path, project_dirs: &[&Path]) -> Result<(), DomainError> {
    let store = absolute(store)?;
    let (parent, _) = parent_and_name(&store)?;
    let target = walk_existing_prefix(parent)?;
    let cwd = env::current_dir().map_err(|_| io_error("Cannot resolve current directory"))?;
    let mut forbidden = Vec::with_capacity(project_dirs.len() + 1);
    for directory in std::iter::once(cwd.as_path()).chain(project_dirs.iter().copied()) {
        if store.starts_with(absolute(directory)?) {
            return Err(untrusted());
        }
        let walk = walk_existing_prefix(directory)?;
        if walk.complete
            && let Some(final_dir) = walk.entries.last()
        {
            forbidden.push(fd_identity(final_dir)?);
        }
        for ancestor in &walk.entries {
            if has_git_marker(ancestor)? {
                forbidden.push(fd_identity(ancestor)?);
            }
        }
    }
    for ancestor in &target.entries {
        if forbidden.contains(&fd_identity(ancestor)?) || has_git_marker(ancestor)? {
            return Err(untrusted());
        }
    }
    Ok(())
}

fn parse_store(bytes: Vec<u8>) -> Result<TrustStore, DomainError> {
    let text = std::str::from_utf8(&bytes).map_err(|_| {
        DomainError::validation(ReasonCode::SchemaParseError, "Trust store must be UTF-8")
    })?;
    TrustStore::parse(text)
}

pub fn load_trust(store: &Path, project_dirs: &[&Path]) -> Result<TrustStore, DomainError> {
    check_trust_scope(store, project_dirs)?;
    let path = absolute(store)?;
    let (parent, name) = parent_and_name(&path)?;
    // Detect absence without turning a malformed, symlinked, or public store into absence.
    let prefix = walk_existing_prefix(parent)?;
    if !prefix.complete {
        return Ok(TrustStore::new());
    }
    let root = ReadRoot::open(parent, true)?;
    let bytes = root.read_optional(name, TRUST_MAXIMUM, true)?;
    match bytes {
        Some(bytes) => parse_store(bytes),
        None => Ok(TrustStore::new()),
    }
}

#[derive(serde::Serialize)]
pub struct Pin {
    pub bundle: BundleName,
    pub sha256: Sha256Digest,
}

pub fn pin(
    source_paths: &[PathBuf],
    kind: TrustPinKind,
    name: Option<BundleName>,
    store: &Path,
    project_dirs: &[&Path],
    write: bool,
) -> Result<Vec<Pin>, DomainError> {
    if source_paths.is_empty() || (name.is_some() && source_paths.len() != 1) {
        return Err(DomainError::validation(
            ReasonCode::ValidationFailed,
            "Pin needs input paths and --name selects one input",
        ));
    }
    let sources: Vec<_> = source_paths
        .iter()
        .map(|path| absolute(path))
        .collect::<Result<_, _>>()?;
    let mut scope = project_dirs.to_vec();
    scope.extend(sources.iter().filter_map(|path| path.parent()));
    check_trust_scope(store, &scope)?;
    let mut pins = Vec::with_capacity(sources.len());
    for source in &sources {
        let bytes = read_file(source, MAX_POLICY_IR_BYTES, false)?;
        let bundle = match kind {
            TrustPinKind::PolicyIr => {
                let ir = PolicyIr::from_json_bytes(&bytes)?;
                if name.as_ref().is_some_and(|name| *name != ir.bundle_name) {
                    return Err(DomainError::validation(
                        ReasonCode::ValidationFailed,
                        "Pin name differs from policy IR bundle",
                    ));
                }
                ir.bundle_name
            }
            TrustPinKind::Bundle => {
                if let Some(name) = name.clone() {
                    name
                } else {
                    let stem = source.file_stem().and_then(OsStr::to_str).ok_or_else(|| {
                        DomainError::validation(
                            ReasonCode::ValidationFailed,
                            "Pass --name for bundle",
                        )
                    })?;
                    BundleName::new(stem)?
                }
            }
        };
        let sha256 = Sha256Digest::compute(&bytes);
        if pins
            .iter()
            .any(|pin: &Pin| pin.bundle == bundle && pin.sha256 != sha256)
        {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Multiple input digests for the same bundle",
            ));
        }
        pins.push(Pin { bundle, sha256 });
    }
    if write {
        let store = absolute(store)?;
        let (parent, name) = parent_and_name(&store)?;
        let root = WriteRoot::create(parent)?;
        check_trust_scope(&store, &scope)?;
        root.reader().verify_path()?;
        let lock = root.off_worktree_lock(name)?;
        let mut store = match root.reader().read_optional(name, TRUST_MAXIMUM, true)? {
            Some(bytes) => parse_store(bytes)?,
            None => TrustStore::new(),
        };
        for pin in &pins {
            store.set_pin(kind, pin.bundle.clone(), pin.sha256);
        }
        let contents = store.to_toml_string();
        if contents.len() > TRUST_MAXIMUM {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Trust store exceeds size limit",
            ));
        }
        root.atomic_write(name, contents.as_bytes(), &lock)?;
    }
    Ok(pins)
}

pub fn load_policy(
    source: &Path,
    store: Option<&Path>,
    project_dirs: &[&Path],
    allow_unpinned: bool,
) -> Result<PolicyIr, DomainError> {
    let source = absolute(source)?;
    let (spec_dir, _) = parent_and_name(&source)?;
    let bytes = read_file(&source, MAX_POLICY_IR_BYTES, false)?;
    let ir = PolicyIr::from_json_bytes(&bytes)?;
    if !allow_unpinned {
        let default_path;
        let store = if let Some(store) = store {
            store
        } else {
            default_path = default_trust_path()?;
            &default_path
        };
        let mut scope = project_dirs.to_vec();
        scope.push(spec_dir);
        load_trust(store, &scope)?.verify_policy_ir_bytes(&ir.bundle_name, &bytes)?;
    }
    Ok(ir)
}
