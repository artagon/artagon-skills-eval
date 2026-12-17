use std::sync::LazyLock;

use regex::{Regex, RegexBuilder, RegexSet, RegexSetBuilder};
use serde::{Deserialize, Serialize};

/// Compiled regex NFA/DFA size cap (`1 MiB`) enforced across all static and rule regex sets.
pub const REGEX_SIZE_LIMIT_BYTES: usize = 1 << 20;

/// The 8 credential categories from `domain/skills/_scanner_tables.py::CREDENTIAL_PATTERNS`.
#[derive(Copy, Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum CredentialKind {
    AnthropicApiKey,
    OpenAiStyleApiKey,
    GitHubClassicCredential,
    GitHubFineGrainedCredential,
    AwsAccessKey,
    SlackCredential,
    GoogleApiKey,
    PemPrivateKey,
}

impl CredentialKind {
    #[must_use]
    pub const fn label(self) -> &'static str {
        match self {
            Self::AnthropicApiKey => "Anthropic API key",
            Self::OpenAiStyleApiKey => "OpenAI-style API key",
            Self::GitHubClassicCredential => "GitHub classic credential",
            Self::GitHubFineGrainedCredential => "GitHub fine-grained credential",
            Self::AwsAccessKey => "AWS access key",
            Self::SlackCredential => "Slack credential",
            Self::GoogleApiKey => "Google API key",
            Self::PemPrivateKey => "PEM private key",
        }
    }
}

/// Non-secret credential detection metadata (deliberately carries ZERO matched secret bytes).
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub struct CredentialFinding {
    pub kind: CredentialKind,
    pub byte_offset: usize,
}

const CREDENTIAL_PATTERN_SOURCES: [(&str, CredentialKind); 8] = [
    (
        r"\bsk-ant-[A-Za-z0-9_-]{20,}",
        CredentialKind::AnthropicApiKey,
    ),
    // Replaces Python `(?!ant-)` negative lookahead with linear-time match + `!starts_with("sk-ant-")`.
    (
        r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}",
        CredentialKind::OpenAiStyleApiKey,
    ),
    (
        r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,}",
        CredentialKind::GitHubClassicCredential,
    ),
    (
        r"\bgithub_pat_[A-Za-z0-9_]{40,}",
        CredentialKind::GitHubFineGrainedCredential,
    ),
    (r"\bAKIA[0-9A-Z]{16}\b", CredentialKind::AwsAccessKey),
    (
        r"\bxox[abposr]-[A-Za-z0-9-]{10,}",
        CredentialKind::SlackCredential,
    ),
    (r"\bAIza[0-9A-Za-z_-]{35}\b", CredentialKind::GoogleApiKey),
    (
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----",
        CredentialKind::PemPrivateKey,
    ),
];

/// Case-insensitive placeholder exemption regex matching `_scanner_tables.py::PLACEHOLDER_EXEMPT_RE`.
const PLACEHOLDER_EXEMPT_SOURCE: &str =
    r"(?i)\$\{[^}]+\}|\$[A-Z_][A-Za-z0-9_]*|<[^>]+>|YOUR[_-]|EXAMPLE|xxxx";

struct CompiledCredentialScanner {
    fast_set: RegexSet,
    patterns: [(Regex, CredentialKind); 8],
    placeholder_exempt: Regex,
}

static CREDENTIAL_SCANNER: LazyLock<Option<CompiledCredentialScanner>> = LazyLock::new(|| {
    let raw_patterns = CREDENTIAL_PATTERN_SOURCES.map(|(pat, _)| pat);
    let fast_set = RegexSetBuilder::new(raw_patterns)
        .size_limit(REGEX_SIZE_LIMIT_BYTES)
        .build()
        .ok()?;
    let placeholder_exempt = RegexBuilder::new(PLACEHOLDER_EXEMPT_SOURCE)
        .size_limit(REGEX_SIZE_LIMIT_BYTES)
        .build()
        .ok()?;

    let p0 = compile_static_regex(CREDENTIAL_PATTERN_SOURCES[0].0)?;
    let p1 = compile_static_regex(CREDENTIAL_PATTERN_SOURCES[1].0)?;
    let p2 = compile_static_regex(CREDENTIAL_PATTERN_SOURCES[2].0)?;
    let p3 = compile_static_regex(CREDENTIAL_PATTERN_SOURCES[3].0)?;
    let p4 = compile_static_regex(CREDENTIAL_PATTERN_SOURCES[4].0)?;
    let p5 = compile_static_regex(CREDENTIAL_PATTERN_SOURCES[5].0)?;
    let p6 = compile_static_regex(CREDENTIAL_PATTERN_SOURCES[6].0)?;
    let p7 = compile_static_regex(CREDENTIAL_PATTERN_SOURCES[7].0)?;

    Some(CompiledCredentialScanner {
        fast_set,
        patterns: [
            (p0, CREDENTIAL_PATTERN_SOURCES[0].1),
            (p1, CREDENTIAL_PATTERN_SOURCES[1].1),
            (p2, CREDENTIAL_PATTERN_SOURCES[2].1),
            (p3, CREDENTIAL_PATTERN_SOURCES[3].1),
            (p4, CREDENTIAL_PATTERN_SOURCES[4].1),
            (p5, CREDENTIAL_PATTERN_SOURCES[5].1),
            (p6, CREDENTIAL_PATTERN_SOURCES[6].1),
            (p7, CREDENTIAL_PATTERN_SOURCES[7].1),
        ],
        placeholder_exempt,
    })
});

fn compile_static_regex(pattern: &str) -> Option<Regex> {
    RegexBuilder::new(pattern)
        .size_limit(REGEX_SIZE_LIMIT_BYTES)
        .build()
        .ok()
}

/// Eagerly initialize the static credential `RegexSet` at policy compilation time so runtime
/// `Allow` evaluations incur zero lazy-initialization latency or allocations.
pub fn warm_credential_scanner() {
    let _ = &*CREDENTIAL_SCANNER;
}

/// Scan `text` for any of the 8 credential patterns in linear time with zero heap allocations.
///
/// - Fast-paths clean text in a single `RegexSet::is_match` DFA pass.
/// - Exempts `sk-ant-*` matches from the OpenAI `sk-*` pattern (`(?!ant-)` parity).
/// - Exempts matches containing placeholder tokens (`PLACEHOLDER_EXEMPT_RE`).
/// - Never captures or echoes the matched secret value.
#[must_use]
pub fn scan_credentials(text: &str) -> Option<CredentialFinding> {
    if text.is_empty() {
        return None;
    }
    let Some(scanner) = CREDENTIAL_SCANNER.as_ref() else {
        // Fail-safe: static regex compilation is verified in unit tests; never panic in prod.
        return Some(CredentialFinding {
            kind: CredentialKind::PemPrivateKey,
            byte_offset: 0,
        });
    };
    if !scanner.fast_set.is_match(text) {
        return None;
    }
    for (regex, kind) in &scanner.patterns {
        for mat in regex.find_iter(text) {
            let token = mat.as_str();
            if *kind == CredentialKind::OpenAiStyleApiKey && token.starts_with("sk-ant-") {
                continue;
            }
            if scanner.placeholder_exempt.is_match(token) {
                continue;
            }
            return Some(CredentialFinding {
                kind: *kind,
                byte_offset: mat.start(),
            });
        }
    }
    None
}

/// Minimum severity threshold for Glassworm / hidden-Unicode policy checks.
#[derive(
    Copy, Clone, Debug, Default, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize,
)]
#[serde(rename_all = "snake_case")]
pub enum HiddenUnicodeSeverity {
    /// Critical Glassworm & bidi-spoofing ranges only (`default`).
    #[default]
    Critical,
    /// Both critical ranges AND invisible warning codepoints (`WARNING_UNICODE_CODEPOINTS`).
    Warning,
}

/// Non-secret finding emitted by the Glassworm hidden-Unicode scanner.
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub struct HiddenUnicodeFinding {
    pub severity: HiddenUnicodeSeverity,
    pub first_codepoint: u32,
}

/// Exact parity with `_scanner_tables.py::is_critical_hidden_codepoint(cp: int)`.
///
/// Covers:
/// - `0xD800..=0xDFFF`: unpaired UTF-16 surrogates (checked on raw `u32` codepoints)
/// - `0xE0000..=0xE007F`: Unicode Tags block (Glassworm)
/// - `0x202A..=0x202E`: Bidi overrides and embeddings
/// - `0x2066..=0x2069`: Bidi isolates
/// - `0xE0100..=0xE01EF`: SMP Variation Selectors Supplement
#[must_use]
pub const fn is_critical_hidden_codepoint(cp: u32) -> bool {
    matches!(
        cp,
        0xD800..=0xDFFF
            | 0xE0000..=0xE007F
            | 0x202A..=0x202E
            | 0x2066..=0x2069
            | 0xE0100..=0xE01EF
    )
}

/// Exact parity with `_scanner_tables.py::WARNING_UNICODE_CODEPOINTS`.
#[must_use]
pub const fn is_warning_hidden_codepoint(cp: u32) -> bool {
    matches!(
        cp,
        0x00AD              // Soft hyphen
        | 0x061C            // Arabic Letter Mark
        | 0x200B..=0x200F   // ZWSP, ZWNJ, ZWJ, LRM, RLM
        | 0x2060..=0x2064   // Word Joiner + invisible math operators
        | 0xFE00..=0xFE0F   // BMP Variation Selectors
        | 0xFEFF            // BOM / ZWNBSP
    )
}

/// Classify a single Unicode codepoint into `Some(Critical)`, `Some(Warning)`, or `None`.
#[must_use]
pub const fn classify_hidden_codepoint(cp: u32) -> Option<HiddenUnicodeSeverity> {
    if is_critical_hidden_codepoint(cp) {
        Some(HiddenUnicodeSeverity::Critical)
    } else if is_warning_hidden_codepoint(cp) {
        Some(HiddenUnicodeSeverity::Warning)
    } else {
        None
    }
}

/// Scan `text` for hidden Unicode at or above `threshold` (`Critical` matches critical only;
/// `Warning` matches critical or warning), with an `O(1)` SIMD `is_ascii()` fast path and zero
/// heap allocations.
#[must_use]
pub fn scan_hidden_unicode(
    text: &str,
    threshold: HiddenUnicodeSeverity,
) -> Option<HiddenUnicodeFinding> {
    if text.is_ascii() {
        return None;
    }
    let mut first_warning: Option<u32> = None;
    for ch in text.chars() {
        let cp = ch as u32;
        if is_critical_hidden_codepoint(cp) {
            return Some(HiddenUnicodeFinding {
                severity: HiddenUnicodeSeverity::Critical,
                first_codepoint: cp,
            });
        }
        if threshold == HiddenUnicodeSeverity::Warning
            && first_warning.is_none()
            && is_warning_hidden_codepoint(cp)
        {
            first_warning = Some(cp);
        }
    }
    first_warning.map(|cp| HiddenUnicodeFinding {
        severity: HiddenUnicodeSeverity::Warning,
        first_codepoint: cp,
    })
}
