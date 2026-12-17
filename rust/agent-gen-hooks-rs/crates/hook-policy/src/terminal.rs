use std::fmt::{self, Write as _};
use std::io;

use serde::Serialize;
use serde_json::ser::{CompactFormatter, Formatter, PrettyFormatter};

use crate::error::DomainError;

/// Returns `true` when a Unicode scalar `ch` is an invisible, bidi, control, variation-selector,
/// line-separator, or Glassworm Tag codepoint that must be escaped in JSON string fragments
/// (note: `serde_json` already escapes `"`, `\`, and C0 `0x00..=0x1F` via `write_char_escape`).
#[must_use]
pub const fn is_json_hazardous_scalar(ch: char) -> bool {
    let cp = ch as u32;
    matches!(
        cp,
        0x007F                   // DEL
        | 0x0080..=0x009F        // C1 control characters (incl. C1 CSI U+009B, OSC U+009D)
        | 0x00AD                 // Soft hyphen
        | 0x061C                 // Arabic Letter Mark
        | 0x200B..=0x200F        // ZWSP, ZWNJ, ZWJ, LRM, RLM
        | 0x2028..=0x202E        // Line/Paragraph Separators + Bidi embeddings/overrides
        | 0x2060..=0x2064        // Word Joiner + invisible math operators
        | 0x2066..=0x2069        // Bidi isolates (LRI, RLI, FSI, PDI)
        | 0xFE00..=0xFE0F        // BMP Variation Selectors
        | 0xFEFF                 // BOM / ZWNBSP
        | 0xE0000..=0xE007F      // Unicode Tags block (Glassworm)
        | 0xE0100..=0xE01EF      // Supplementary Variation Selectors
    )
}

/// Sanitized terminal-safe text wrapper neutralizing ANSI/CSI/OSC-52 escape injection, C0/DEL/C1
/// controls, bidi spoofing, zero-width characters, Unicode Tags, variation selectors, and
/// `U+2028`/`U+2029`.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct TerminalSafe(Box<str>);

impl TerminalSafe {
    /// Sanitize `input` for multi-line terminal output (preserving LF `\n` and TAB `\t`,
    /// while escaping `\`, CR, ESC, all other C0/DEL/C1 controls, bidi, zero-width,
    /// variation selectors, Unicode Tags, and `U+2028`/`U+2029`).
    #[must_use]
    pub fn new(input: &str) -> Self {
        Self(sanitize_impl(input, true).into_boxed_str())
    }

    /// Sanitize `input` into a single-line terminal-safe string (additionally escaping
    /// LF `\n` and TAB `\t`).
    #[must_use]
    pub fn single_line(input: &str) -> Self {
        Self(sanitize_impl(input, false).into_boxed_str())
    }

    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

fn sanitize_impl(input: &str, allow_lf_tab: bool) -> String {
    let mut out = String::with_capacity(input.len());
    for ch in input.chars() {
        let cp = ch as u32;
        if ch == '\\' {
            out.push_str("\\\\");
        } else if ch == '\n' {
            if allow_lf_tab {
                out.push('\n');
            } else {
                out.push_str("\\n");
            }
        } else if ch == '\t' {
            if allow_lf_tab {
                out.push('\t');
            } else {
                out.push_str("\\t");
            }
        } else if ch == '\r' {
            out.push_str("\\r");
        } else if cp < 0x20 || is_json_hazardous_scalar(ch) {
            let _ = write!(out, "\\u{{{cp:04X}}}");
        } else {
            out.push(ch);
        }
    }
    out
}

impl fmt::Display for TerminalSafe {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl AsRef<str> for TerminalSafe {
    fn as_ref(&self) -> &str {
        &self.0
    }
}

impl From<&str> for TerminalSafe {
    fn from(value: &str) -> Self {
        Self::new(value)
    }
}

/// Custom `serde_json::ser::Formatter` wrapper encoding DEL, C1 controls, bidi controls/marks,
/// zero-width scalars, variation selectors, `U+2028`/`U+2029`, and astral Unicode Tags /
/// variation selectors (`> U+FFFF`) strictly as RFC 8259 §7 `\uXXXX` / UTF-16 surrogate pairs
/// (`\uHHHH\uLLLL`, never invalid 5-hex escapes).
pub struct TerminalSafeJsonFormatter<F = CompactFormatter> {
    inner: F,
}

impl TerminalSafeJsonFormatter<CompactFormatter> {
    #[must_use]
    pub const fn compact() -> Self {
        Self {
            inner: CompactFormatter,
        }
    }
}

impl<'a> TerminalSafeJsonFormatter<PrettyFormatter<'a>> {
    #[must_use]
    pub fn pretty() -> Self {
        Self {
            inner: PrettyFormatter::new(),
        }
    }
}

impl Default for TerminalSafeJsonFormatter<CompactFormatter> {
    fn default() -> Self {
        Self::compact()
    }
}

fn write_surrogate_safe_fragment<W: ?Sized + io::Write>(
    writer: &mut W,
    fragment: &str,
) -> io::Result<()> {
    let mut clean_start = 0usize;
    let mut utf16_buf = [0u16; 2];
    for (idx, ch) in fragment.char_indices() {
        if is_json_hazardous_scalar(ch) {
            if clean_start < idx {
                writer.write_all(&fragment.as_bytes()[clean_start..idx])?;
            }
            for unit in ch.encode_utf16(&mut utf16_buf) {
                write!(writer, "\\u{unit:04X}")?;
            }
            clean_start = idx + ch.len_utf8();
        }
    }
    if clean_start < fragment.len() {
        writer.write_all(&fragment.as_bytes()[clean_start..])?;
    }
    Ok(())
}

impl<F: Formatter> Formatter for TerminalSafeJsonFormatter<F> {
    fn write_null<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.write_null(writer)
    }

    fn write_bool<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: bool) -> io::Result<()> {
        self.inner.write_bool(writer, value)
    }

    fn write_i8<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: i8) -> io::Result<()> {
        self.inner.write_i8(writer, value)
    }

    fn write_i16<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: i16) -> io::Result<()> {
        self.inner.write_i16(writer, value)
    }

    fn write_i32<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: i32) -> io::Result<()> {
        self.inner.write_i32(writer, value)
    }

    fn write_i64<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: i64) -> io::Result<()> {
        self.inner.write_i64(writer, value)
    }

    fn write_i128<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: i128) -> io::Result<()> {
        self.inner.write_i128(writer, value)
    }

    fn write_u8<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: u8) -> io::Result<()> {
        self.inner.write_u8(writer, value)
    }

    fn write_u16<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: u16) -> io::Result<()> {
        self.inner.write_u16(writer, value)
    }

    fn write_u32<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: u32) -> io::Result<()> {
        self.inner.write_u32(writer, value)
    }

    fn write_u64<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: u64) -> io::Result<()> {
        self.inner.write_u64(writer, value)
    }

    fn write_u128<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: u128) -> io::Result<()> {
        self.inner.write_u128(writer, value)
    }

    fn write_f32<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: f32) -> io::Result<()> {
        self.inner.write_f32(writer, value)
    }

    fn write_f64<W: ?Sized + io::Write>(&mut self, writer: &mut W, value: f64) -> io::Result<()> {
        self.inner.write_f64(writer, value)
    }

    fn write_number_str<W: ?Sized + io::Write>(
        &mut self,
        writer: &mut W,
        value: &str,
    ) -> io::Result<()> {
        self.inner.write_number_str(writer, value)
    }

    fn begin_string<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.begin_string(writer)
    }

    fn end_string<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.end_string(writer)
    }

    fn write_string_fragment<W: ?Sized + io::Write>(
        &mut self,
        writer: &mut W,
        fragment: &str,
    ) -> io::Result<()> {
        write_surrogate_safe_fragment(writer, fragment)
    }

    fn write_char_escape<W: ?Sized + io::Write>(
        &mut self,
        writer: &mut W,
        char_escape: serde_json::ser::CharEscape,
    ) -> io::Result<()> {
        self.inner.write_char_escape(writer, char_escape)
    }

    fn begin_array<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.begin_array(writer)
    }

    fn end_array<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.end_array(writer)
    }

    fn begin_array_value<W: ?Sized + io::Write>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> io::Result<()> {
        self.inner.begin_array_value(writer, first)
    }

    fn end_array_value<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.end_array_value(writer)
    }

    fn begin_object<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.begin_object(writer)
    }

    fn end_object<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.end_object(writer)
    }

    fn begin_object_key<W: ?Sized + io::Write>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> io::Result<()> {
        self.inner.begin_object_key(writer, first)
    }

    fn end_object_key<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.end_object_key(writer)
    }

    fn begin_object_value<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.begin_object_value(writer)
    }

    fn end_object_value<W: ?Sized + io::Write>(&mut self, writer: &mut W) -> io::Result<()> {
        self.inner.end_object_value(writer)
    }
}

/// Serialize `value` as compact UTF-16 surrogate-safe JSON bytes (`TerminalSafeJsonFormatter::compact`).
pub fn to_terminal_safe_json_vec<T: Serialize + ?Sized>(value: &T) -> Result<Vec<u8>, DomainError> {
    let mut buf = Vec::with_capacity(128);
    let mut ser =
        serde_json::Serializer::with_formatter(&mut buf, TerminalSafeJsonFormatter::compact());
    value
        .serialize(&mut ser)
        .map_err(|_| DomainError::internal("Failed to serialize terminal-safe JSON payload"))?;
    Ok(buf)
}

/// Serialize `value` as compact UTF-16 surrogate-safe JSON string.
pub fn to_terminal_safe_json_string<T: Serialize + ?Sized>(
    value: &T,
) -> Result<String, DomainError> {
    let bytes = to_terminal_safe_json_vec(value)?;
    String::from_utf8(bytes)
        .map_err(|_| DomainError::internal("Serialized JSON buffer contained non-UTF-8 bytes"))
}

/// Serialize `value` as pretty-printed UTF-16 surrogate-safe JSON string.
pub fn to_terminal_safe_json_string_pretty<T: Serialize + ?Sized>(
    value: &T,
) -> Result<String, DomainError> {
    let mut buf = Vec::with_capacity(256);
    let mut ser =
        serde_json::Serializer::with_formatter(&mut buf, TerminalSafeJsonFormatter::pretty());
    value.serialize(&mut ser).map_err(|_| {
        DomainError::internal("Failed to serialize pretty terminal-safe JSON payload")
    })?;
    String::from_utf8(buf)
        .map_err(|_| DomainError::internal("Serialized JSON buffer contained non-UTF-8 bytes"))
}
