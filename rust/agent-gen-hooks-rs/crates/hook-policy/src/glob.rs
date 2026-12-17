use std::fmt;
use std::str::FromStr;

use serde::{Deserialize, Deserializer, Serialize, Serializer};

use crate::error::{DomainError, ReasonCode};

/// Pure segment-aware POSIX path glob matcher with exact `shims/glob.py` (`fnmatchcase`) parity.
///
/// Contract:
/// - `a/**` matches BOTH `"a"` and `"a/b"`, and NEVER `"ab"`.
/// - `**/*.pem` matches BOTH `"secret.pem"` and `"a/b/key.pem"`.
/// - `*` and `?` never cross `/` segment boundaries.
/// - `{a,b}` is preserved literally (no brace expansion).
/// - Leading `/` presence must match between `path` and `pattern`.
/// - Zero heap allocations and zero recursion during `is_match`.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct PathGlob {
    raw: Box<str>,
    leading_slash: bool,
    segments: Box<[Box<str>]>,
}

impl PathGlob {
    pub fn new(pattern: &str) -> Result<Self, DomainError> {
        if pattern.is_empty() {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "PathGlob pattern must not be empty",
            ));
        }
        if pattern.chars().any(char::is_control) {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "PathGlob pattern must not contain control characters",
            ));
        }
        let leading_slash = pattern.starts_with('/');
        let mut collapsed: Vec<Box<str>> = Vec::new();
        for seg in pattern.split('/') {
            if seg == "**" && collapsed.last().is_some_and(|prev| prev.as_ref() == "**") {
                continue;
            }
            collapsed.push(seg.into());
        }
        Ok(Self {
            raw: pattern.into(),
            leading_slash,
            segments: collapsed.into_boxed_slice(),
        })
    }

    /// Compile a `path_globs` policy pattern, rejecting unnormalized POSIX spellings
    /// (`.`, `..`, empty inner `//` segments, or trailing `/`).
    pub fn new_hook_pattern(pattern: &str) -> Result<Self, DomainError> {
        let compiled = Self::new(pattern)?;
        if pattern.len() > 1 && pattern.ends_with('/') {
            return Err(DomainError::validation(
                ReasonCode::ValidationFailed,
                "Hook path_globs pattern must not have a trailing slash",
            ));
        }
        let body = pattern.strip_prefix('/').unwrap_or(pattern);
        if pattern != "/" {
            for seg in body.split('/') {
                if seg.is_empty() || seg == "." || seg == ".." {
                    return Err(DomainError::validation(
                        ReasonCode::ValidationFailed,
                        "Hook path_globs pattern must be normalized POSIX without '.', '..', or '//'",
                    ));
                }
            }
        }
        Ok(compiled)
    }

    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.raw
    }

    #[must_use]
    pub fn is_absolute(&self) -> bool {
        self.leading_slash
    }

    #[must_use]
    pub fn starts_with_doublestar(&self) -> bool {
        self.segments.first().is_some_and(|s| s.as_ref() == "**")
    }

    /// Returns `true` when evaluating `path` without an absolute `cwd` is indeterminate:
    /// - any non-matching relative payload path (e.g. `k` or `../secrets/k`, which could resolve
    ///   inside a guarded directory once joined with `cwd`), or
    /// - a relative non-`**` pattern evaluated against an absolute payload path.
    #[must_use]
    pub fn needs_cwd_for_path(&self, path: &str, cwd: Option<&str>) -> bool {
        if path.is_empty() || cwd.is_some_and(|c| c.starts_with('/')) {
            return false;
        }
        let norm = normalize_posix_path(path);
        let path_is_abs = norm.starts_with('/');
        if !path_is_abs {
            return true;
        }
        !self.leading_slash && !self.starts_with_doublestar()
    }

    /// Match `path` against this compiled `PathGlob` in `O(P * S)` worst-case time and `O(1)` stack memory.
    #[must_use]
    pub fn is_match(&self, path: &str) -> bool {
        if path.is_empty() || (path.starts_with('/') != self.leading_slash) {
            return false;
        }
        let pat_segs = &self.segments;
        let mut pat_idx = 0usize;
        let mut cursor = PathCursor::At(0, path);
        let mut star_pat_idx: Option<usize> = None;
        let mut star_cursor = PathCursor::Done;

        loop {
            if pat_idx < pat_segs.len() && pat_segs[pat_idx].as_ref() == "**" {
                star_pat_idx = Some(pat_idx);
                pat_idx += 1;
                star_cursor = cursor;
                continue;
            }
            if pat_idx < pat_segs.len()
                && let Some((seg, next_cursor)) = cursor.next_segment()
                && fnmatchcase_segment(seg, &pat_segs[pat_idx])
            {
                pat_idx += 1;
                cursor = next_cursor;
                continue;
            }
            if cursor.is_done() && pat_idx == pat_segs.len() {
                return true;
            }
            if let Some(sp) = star_pat_idx
                && let Some((_skipped, next_star_cursor)) = star_cursor.next_segment()
            {
                star_cursor = next_star_cursor;
                cursor = star_cursor;
                pat_idx = sp + 1;
                continue;
            }
            return false;
        }
    }
    /// Match a hook payload `path` against this compiled `PathGlob`:
    /// - Joins relative payload paths against an absolute `cwd` before normalization.
    /// - Normalizes `.`, `..`, and `//`.
    /// - Matches relative non-`**` patterns against `cwd` and every ancestor directory of `cwd`
    ///   so sessions `cd`'d into subdirectories or guarded folders still match project-relative rules.
    /// - Allows leading-`**` patterns (`**/.env*`, `**/secrets/**`) to match absolute paths.
    #[must_use]
    pub fn is_hook_path_match(&self, path: &str, cwd: Option<&str>) -> bool {
        if path.is_empty() {
            return false;
        }
        let abs_cwd = cwd.filter(|c| c.starts_with('/')).map(normalize_posix_path);
        let norm = normalize_posix_path(path);
        if self.is_match(&norm) {
            return true;
        }
        let joined = if !norm.starts_with('/') {
            abs_cwd
                .as_deref()
                .map(|c| normalize_posix_path(&format!("{c}/{path}")))
        } else {
            None
        };
        if let Some(abs_path) = joined.as_deref()
            && self.is_match(abs_path)
        {
            return true;
        }
        let candidate_abs = if norm.starts_with('/') {
            Some(norm.as_str())
        } else {
            joined.as_deref()
        };
        if !self.leading_slash
            && let Some(abs_path) = candidate_abs
        {
            if let Some(norm_cwd) = abs_cwd.as_deref()
                && self.matches_any_cwd_ancestor(abs_path, norm_cwd)
            {
                return true;
            }
            if self.starts_with_doublestar() {
                let stripped = abs_path.trim_start_matches('/');
                if !stripped.is_empty() && self.is_match(stripped) {
                    return true;
                }
            }
        }
        false
    }

    fn matches_any_cwd_ancestor(&self, abs_path: &str, norm_cwd: &str) -> bool {
        let mut ancestor = norm_cwd;
        loop {
            if let Some(rel) = strip_posix_prefix(abs_path, ancestor)
                && !rel.is_empty()
                && self.is_match(rel)
            {
                return true;
            }
            if ancestor == "/" {
                return false;
            }
            ancestor = match ancestor.rfind('/') {
                Some(0) | None => "/",
                Some(idx) => &ancestor[..idx],
            };
        }
    }
}

/// Normalize POSIX path separators (`//`, `.`, and `..`) without touching the filesystem.
#[must_use]
pub fn normalize_posix_path(path: &str) -> String {
    if path.is_empty() {
        return String::new();
    }
    let is_abs = path.starts_with('/');
    let mut stack: Vec<&str> = Vec::new();
    for seg in path.split('/') {
        match seg {
            "" | "." => {}
            ".." => {
                if let Some(&last) = stack.last()
                    && last != ".."
                {
                    stack.pop();
                } else if !is_abs {
                    stack.push("..");
                }
            }
            other => stack.push(other),
        }
    }
    if is_abs {
        if stack.is_empty() {
            "/".to_owned()
        } else {
            format!("/{}", stack.join("/"))
        }
    } else if stack.is_empty() {
        ".".to_owned()
    } else {
        stack.join("/")
    }
}

fn strip_posix_prefix<'a>(norm_path: &'a str, norm_cwd: &str) -> Option<&'a str> {
    if !norm_cwd.starts_with('/') {
        return None;
    }
    if norm_cwd == "/" {
        return norm_path.strip_prefix('/');
    }
    let tail = norm_path.strip_prefix(norm_cwd)?;
    tail.strip_prefix('/')
}

/// Convenience one-shot helper matching `shims/glob.py::match_glob(path, pattern)`.
#[must_use]
pub fn match_glob(path: &str, pattern: &str) -> bool {
    if path.is_empty() || pattern.is_empty() {
        return false;
    }
    PathGlob::new(pattern).is_ok_and(|glob| glob.is_match(path))
}

/// Convenience one-shot helper matching `shims/glob.py::match_hook_path(path, pattern, cwd)`.
#[must_use]
pub fn match_hook_path(path: &str, pattern: &str, cwd: Option<&str>) -> bool {
    if path.is_empty() || pattern.is_empty() {
        return false;
    }
    PathGlob::new_hook_pattern(pattern).is_ok_and(|glob| glob.is_hook_path_match(path, cwd))
}

#[derive(Copy, Clone, Debug)]
enum PathCursor<'a> {
    At(usize, &'a str),
    Done,
}

impl<'a> PathCursor<'a> {
    const fn is_done(self) -> bool {
        matches!(self, Self::Done)
    }

    fn next_segment(self) -> Option<(&'a str, Self)> {
        match self {
            Self::Done => None,
            Self::At(start, full) => {
                let tail = &full[start..];
                if let Some(slash_rel) = tail.find('/') {
                    let seg = &tail[..slash_rel];
                    let next_start = start + slash_rel + 1;
                    Some((seg, Self::At(next_start, full)))
                } else {
                    Some((tail, Self::Done))
                }
            }
        }
    }
}

/// Single-segment case-sensitive `fnmatch.fnmatchcase` matcher (non-recursive, zero allocations).
///
/// Exact Python `fnmatchcase` semantics:
/// - `*` matches zero or more characters.
/// - `?` matches any single Unicode scalar.
/// - `[seq]` / `[!seq]` character classes (`[^seq]` treats `^` literally, unclosed `[` is literal,
///   leading `]` inside `[]...]` or `[!]...]` is literal, `a-z` ranges compare Unicode codepoints).
/// - All other characters (`\`, `{`, `}`, `,`, `.`, `+`, etc.) match literally.
#[must_use]
pub fn fnmatchcase_segment(text: &str, pat: &str) -> bool {
    let mut t_pos = 0usize;
    let mut p_pos = 0usize;
    let mut star_p_pos: Option<usize> = None;
    let mut star_t_pos = 0usize;

    loop {
        if let Some((token, next_p_pos)) = next_pat_token(pat, p_pos) {
            match token {
                PatToken::Star => {
                    star_p_pos = Some(p_pos);
                    p_pos = next_p_pos;
                    star_t_pos = t_pos;
                    continue;
                }
                PatToken::AnyChar => {
                    if let Some((_ch, next_t_pos)) = next_char_at(text, t_pos) {
                        p_pos = next_p_pos;
                        t_pos = next_t_pos;
                        continue;
                    }
                }
                PatToken::Literal(expected) => {
                    if let Some((actual, next_t_pos)) = next_char_at(text, t_pos)
                        && actual == expected
                    {
                        p_pos = next_p_pos;
                        t_pos = next_t_pos;
                        continue;
                    }
                }
                PatToken::CharClass { negate, body } => {
                    if let Some((actual, next_t_pos)) = next_char_at(text, t_pos)
                        && char_in_class(actual, body) != negate
                    {
                        p_pos = next_p_pos;
                        t_pos = next_t_pos;
                        continue;
                    }
                }
            }
        } else if t_pos == text.len() {
            return true;
        }

        if let Some(sp) = star_p_pos
            && let Some((_skipped, next_star_t)) = next_char_at(text, star_t_pos)
        {
            star_t_pos = next_star_t;
            t_pos = star_t_pos;
            p_pos = sp + 1;
            continue;
        }
        return false;
    }
}

#[derive(Copy, Clone, Debug)]
enum PatToken<'a> {
    Star,
    AnyChar,
    Literal(char),
    CharClass { negate: bool, body: &'a str },
}

fn next_char_at(s: &str, byte_idx: usize) -> Option<(char, usize)> {
    let ch = s[byte_idx..].chars().next()?;
    Some((ch, byte_idx + ch.len_utf8()))
}

fn next_pat_token(pat: &str, p_pos: usize) -> Option<(PatToken<'_>, usize)> {
    let (ch, after_open) = next_char_at(pat, p_pos)?;
    match ch {
        '*' => Some((PatToken::Star, after_open)),
        '?' => Some((PatToken::AnyChar, after_open)),
        '[' => {
            let mut scan = after_open;
            let mut negate = false;
            if let Some(('!', after_bang)) = next_char_at(pat, scan) {
                negate = true;
                scan = after_bang;
            }
            let body_start = scan;
            // Leading ']' right after '[' or '[!' is literal inside the bracket class.
            if let Some((']', after_first_close)) = next_char_at(pat, scan) {
                scan = after_first_close;
            }
            while let Some((c, next_scan)) = next_char_at(pat, scan) {
                if c == ']' {
                    let body = &pat[body_start..scan];
                    return Some((PatToken::CharClass { negate, body }, next_scan));
                }
                scan = next_scan;
            }
            // Unclosed '[' falls back to literal '[' (exact Python fnmatch behavior).
            Some((PatToken::Literal('['), after_open))
        }
        other => Some((PatToken::Literal(other), after_open)),
    }
}

fn char_in_class(target: char, body: &str) -> bool {
    let mut chars = body.chars();
    while let Some(c1) = chars.next() {
        let mut lookahead = chars.clone();
        if lookahead.next() == Some('-')
            && let Some(c2) = lookahead.next()
        {
            let _ = chars.next();
            let _ = chars.next();
            if (c1..=c2).contains(&target) {
                return true;
            }
            continue;
        }
        if c1 == target {
            return true;
        }
    }
    false
}

impl fmt::Display for PathGlob {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.raw)
    }
}

impl TryFrom<&str> for PathGlob {
    type Error = DomainError;

    fn try_from(value: &str) -> Result<Self, Self::Error> {
        Self::new(value)
    }
}

impl FromStr for PathGlob {
    type Err = DomainError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::new(s)
    }
}

impl Serialize for PathGlob {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.raw)
    }
}

impl<'de> Deserialize<'de> for PathGlob {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let raw = String::deserialize(deserializer)?;
        Self::new(&raw).map_err(|e| serde::de::Error::custom(e.message()))
    }
}
