"""Static lookup tables, regexes, and line-level hidden-Unicode scanner helpers."""

from __future__ import annotations

import re
from typing import Final

from artagon_agent_gen.domain.skills.diagnostics import DiagnosticSeverity, SkillDiagnostic

# Glassworm / hidden-Unicode warning codepoints outside critical ranges.
WARNING_UNICODE_CODEPOINTS: Final[frozenset[int]] = frozenset(
    {
        0x00AD,  # Soft hyphen
        0x061C,  # Arabic Letter Mark
        0x200B,  # Zero Width Space
        0x200C,  # Zero Width Non-Joiner
        0x200D,  # Zero Width Joiner
        0x200E,  # Left-To-Right Mark
        0x200F,  # Right-To-Left Mark
        0x2060,  # Word Joiner
        0x2061,  # Function Application
        0x2062,  # Invisible Times
        0x2063,  # Invisible Separator
        0x2064,  # Invisible Plus
        0xFEFF,  # Byte Order Mark / ZWNBSP
    }
    | set(range(0xFE00, 0xFE10))  # BMP Variation Selectors
)

CREDENTIAL_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI-style API key", re.compile(r"\bsk-(?!ant-)(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}")),
    ("GitHub classic credential", re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,}")),
    ("GitHub fine-grained credential", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack credential", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    (
        "PEM private key",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----"),
    ),
)

PLACEHOLDER_EXEMPT_RE: Final[re.Pattern[str]] = re.compile(
    r"\$\{[^}]+\}|\$[A-Z_][A-Z0-9_]*|<[^>]+>|YOUR[_-]|EXAMPLE|xxxx",
    re.IGNORECASE,
)

# Exact parity with scripts/generate-apm-exports.py plus wildcard families.
FORBIDDEN_SKILL_COMPONENTS: Final[frozenset[str]] = frozenset(
    {
        ".git",
        ".env",
        ".mcp.json",
        ".ds_store",
        ".apm",
        ".hcom",
        ".claude",
        ".claude-plugin",
        ".codex",
        ".codex-plugin",
        ".gemini",
        ".antigravity",
        ".agy",
        ".kimi",
        ".kimi-code",
        ".kimi-plugin",
        ".copilot",
        ".copilot-plugin",
        ".cursor",
        ".opencode",
        ".windsurf",
        ".kiro",
        ".agents",
        ".local",
        ".config",
        ".github",
        ".vscode",
        ".idea",
        "tests",
        "test",
        "evidence",
        "cache",
        "caches",
        ".cache",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
        "sessions",
        "transcripts",
        "credentials",
        ".credentials",
    }
)

FORBIDDEN_CREDENTIAL_FILES: Final[frozenset[str]] = frozenset(
    {
        "auth.json",
        "auth.toml",
        "auth.yaml",
        "auth.yml",
        "credentials.json",
        "credentials.toml",
        "credentials.yaml",
        "credentials.yml",
        "credentials.ini",
        "token.json",
        "tokens.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "secret.json",
        "secret.yaml",
        "secret.yml",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
    }
)

FORBIDDEN_CREDENTIAL_SUFFIXES: Final[tuple[str, ...]] = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
)
DOC_PROSE_SUFFIXES: Final[tuple[str, ...]] = (".md", ".txt", ".rst")
FORBIDDEN_COMPONENT_PREFIXES: Final[tuple[str, ...]] = (".env", ".kimi", ".copilot", "id_")


def is_critical_hidden_codepoint(cp: int) -> bool:
    """Classify critical Glassworm/spoofing Unicode codepoints."""
    return (
        0xD800 <= cp <= 0xDFFF  # Unpaired UTF-16 surrogates
        or 0xE0000 <= cp <= 0xE007F  # Unicode Tags block (Glassworm)
        or 0x202A <= cp <= 0x202E  # Bidi overrides and embeddings
        or 0x2066 <= cp <= 0x2069  # Bidi isolates
        or 0xE0100 <= cp <= 0xE01EF  # SMP Variation Selectors Supplement
    )


def scan_line_hidden_unicode(line: str, lineno: int, path: str) -> list[SkillDiagnostic]:
    """Scan a single non-ASCII line for critical (ERROR) and warning (WARNING) Unicode."""
    crit_codes: set[str] = set()
    warn_codes: set[str] = set()
    crit_col: int | None = None
    warn_col: int | None = None
    for col, ch in enumerate(line, start=1):
        cp = ord(ch)
        if is_critical_hidden_codepoint(cp):
            crit_codes.add(f"U+{cp:04X}")
            crit_col = col if crit_col is None else crit_col
        elif cp in WARNING_UNICODE_CODEPOINTS:
            warn_codes.add(f"U+{cp:04X}")
            warn_col = col if warn_col is None else warn_col
    out: list[SkillDiagnostic] = []
    if crit_codes:
        codes = ", ".join(sorted(crit_codes))
        out.append(
            SkillDiagnostic(
                severity=DiagnosticSeverity.ERROR,
                code="hidden_unicode_critical",
                path=path,
                line=lineno,
                column=crit_col,
                message=f"Critical hidden or spoofed Unicode codepoints detected ({codes})",
            )
        )
    if warn_codes:
        codes = ", ".join(sorted(warn_codes))
        out.append(
            SkillDiagnostic(
                severity=DiagnosticSeverity.WARNING,
                code="hidden_unicode_warning",
                path=path,
                line=lineno,
                column=warn_col,
                message=f"Suspicious invisible Unicode codepoints detected ({codes})",
            )
        )
    return out


__all__ = [
    "CREDENTIAL_PATTERNS",
    "DOC_PROSE_SUFFIXES",
    "FORBIDDEN_COMPONENT_PREFIXES",
    "FORBIDDEN_CREDENTIAL_FILES",
    "FORBIDDEN_CREDENTIAL_SUFFIXES",
    "FORBIDDEN_SKILL_COMPONENTS",
    "PLACEHOLDER_EXEMPT_RE",
    "WARNING_UNICODE_CODEPOINTS",
    "is_critical_hidden_codepoint",
    "scan_line_hidden_unicode",
]
