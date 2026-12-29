# yaml_io.py
import io
import os
import re
import time
from dataclasses import dataclass, field as _dc_field
from pathlib import Path
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

_yaml = YAML()
_yaml.preserve_quotes = True
_yaml.width = 4096
_yaml.indent(sequence=4, offset=2)

# Patch/version marker for save-log triage and file handoff.
ROUNDTRIP_PATCH_VERSION = "1.28.0"
SAVE_LOG_FORMAT_VERSION = "save_log_v28_unit_fields_splice_order"

# Fields whose block-sequence layout ruamel corrupts on round-trip
_PRESERVE_FIELDS = {"builtInWeapons", "weightedBuiltInWeaponSets", "builtInWeaponSets"}

# Mapping-valued fields in armors: ruamel collapses to quoted strings on round-trip
_PRESERVE_FIELDS_ARMORS = {"scripts"}

# Sections to index; others are ignored
_INDEX_SECTIONS = ("units", "armors")


# ══════════════════════════════════════════════════════════════════════════════
# Entry index
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(slots=True)
class EntryRecord:
    """Boundary record for one list entry within a top-level YAML section.

    All line numbers are 0-based indices into the splitlines() list of the
    source file at the time the index was built.

    opener_line       — line carrying "  - [&ANCHOR] [type: VALUE]"
    type_line         — line carrying "    type: VALUE"; equals opener_line
                        for normal entries, opener_line+1 for anchor entries
                        (TYPE_DEFERRED flag), None for delete/no-type entries
    last_content_line — last non-blank, non-comment line of the entry
                        (inclusive).  Trailing blank lines and inter-entry
                        comments are excluded from both adjacent entries.
    key_indent        — column of field keys inside this entry (e.g. 4 for a
                        normal "  - type:" entry).  Computed at index build
                        time; never guessed or defaulted.
    flags             — subset of {"ANCHOR", "TYPE_DEFERRED", "DELETE", "NO_TYPE"}
    anchor_name       — bare anchor token (without &) if ANCHOR flag is set
    """
    section:           str
    type_value:        str | None
    opener_line:       int
    type_line:         int | None
    last_content_line: int
    key_indent:        int
    flags:             list[str]
    anchor_name:       str | None = None


@dataclass
class SectionIndex:
    """All EntryRecords for one top-level section, plus a fast type→record map."""
    name:       str
    start_line: int                              # 0-based, the "section:" header line
    end_line:   int                              # 0-based exclusive
    entries:    list[EntryRecord] = _dc_field(default_factory=list)
    by_type:    dict[str, list[EntryRecord]] = _dc_field(default_factory=dict)

    def _build_lookup(self) -> None:
        d: dict[str, list[EntryRecord]] = {}
        for e in self.entries:
            if e.type_value is not None:
                d.setdefault(e.type_value, []).append(e)
        self.by_type = d


# ── internal helpers ──────────────────────────────────────────────────────────

_OPENER_PAT  = re.compile(r'^([ \t]*)- (?:&(\S+)\s*)?(.*)')
_TOP_KEY_PAT = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*\s*:')


def _opener_indent(line: str) -> int | None:
    m = _OPENER_PAT.match(line)
    return len(m.group(1)) if m else None


def _last_content_line(lines: list[str], start: int, before: int) -> int:
    """Return 0-based index of last non-blank, non-comment line in lines[start:before]."""
    for i in range(before - 1, start - 1, -1):
        s = lines[i].strip()
        if s and not s.startswith('#'):
            return i
    return start


def _find_section_spans(lines: list[str]) -> dict[str, tuple[int, int]]:
    headers: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        stripped = line.lstrip('\ufeff')
        if _TOP_KEY_PAT.match(stripped):
            name = re.match(r'^[a-zA-Z_][a-zA-Z0-9_]*', stripped).group(0)
            headers.append((i, name))
    spans: dict[str, tuple[int, int]] = {}
    for idx, (lineno, name) in enumerate(headers):
        end = headers[idx + 1][0] if idx + 1 < len(headers) else len(lines)
        spans[name] = (lineno, end)
    return spans


def _build_section_index(
    lines: list[str],
    section_name: str,
    section_start: int,
    section_end: int,
    entry_indent: int = 2,
) -> SectionIndex:
    si = SectionIndex(name=section_name, start_line=section_start,
                      end_line=section_end)

    openers: list[int] = []
    for i in range(section_start + 1, section_end):
        if _opener_indent(lines[i]) == entry_indent:
            openers.append(i)

    type_scan_pat = re.compile(
        r'^\s{' + str(entry_indent + 2) + r',}type\s*:\s*(\S+)')

    for pos, opener_idx in enumerate(openers):
        line = lines[opener_idx]
        m = _OPENER_PAT.match(line)
        anchor_name = m.group(2) if m else None
        rest = (m.group(3) or "").strip() if m else ""

        flags:      list[str]  = []
        type_value: str | None = None
        type_line:  int | None = None

        if anchor_name:
            flags.append("ANCHOR")

        raw_end   = openers[pos + 1] if pos + 1 < len(openers) else section_end
        last_line = _last_content_line(lines, opener_idx, raw_end)

        # key_indent: column of field keys inside this entry.
        # For a normal "  - type: X" opener the dash is at entry_indent,
        # so fields are at entry_indent + 2.  Computed from the actual line
        # so atypically-indented sections get the correct value.
        key_indent = entry_indent + 2

        # delete directive — single-line, no type key
        if re.match(r'delete\s*:', rest):
            flags.append("DELETE")
            si.entries.append(EntryRecord(
                section=section_name, type_value=None,
                opener_line=opener_idx, type_line=None,
                last_content_line=opener_idx,
                key_indent=key_indent,
                flags=flags, anchor_name=anchor_name,
            ))
            continue

        # type: on opener line (normal case)
        tm = re.match(r'type\s*:\s*(\S+)', rest)
        if tm:
            type_value = tm.group(1)
            type_line  = opener_idx
        else:
            # anchor entry: type: is on a following line
            for j in range(opener_idx + 1, last_line + 1):
                sub     = lines[j]
                stripped = sub.strip()
                if not stripped or stripped.startswith('#'):
                    continue
                if _opener_indent(sub) == entry_indent:
                    break
                tm2 = type_scan_pat.match(sub)
                if tm2:
                    type_value = tm2.group(1)
                    type_line  = j
                    flags.append("TYPE_DEFERRED")
                    break
            if type_value is None:
                flags.append("NO_TYPE")

        si.entries.append(EntryRecord(
            section=section_name, type_value=type_value,
            opener_line=opener_idx, type_line=type_line,
            last_content_line=last_line,
            key_indent=key_indent,
            flags=flags, anchor_name=anchor_name,
        ))

    si._build_lookup()
    return si


# ── public API ────────────────────────────────────────────────────────────────

def build_entry_index(raw_text: str) -> dict[str, SectionIndex]:
    """
    Build an entry boundary index for all indexed sections present in
    *raw_text*.  Returns dict mapping section name → SectionIndex.

    Only sections listed in _INDEX_SECTIONS ("units", "armors") are indexed;
    others are skipped.  Files with neither return an empty dict.

    Call this once at load time and store the result on LoadedFile.
    Rebuild it immediately after any save that updates raw_text.
    """
    if not raw_text:
        return {}
    lines = raw_text.splitlines(keepends=True)
    spans = _find_section_spans(lines)
    result: dict[str, SectionIndex] = {}
    for name in _INDEX_SECTIONS:
        if name not in spans:
            continue
        start, end = spans[name]
        result[name] = _build_section_index(lines, name, start, end)
    return result


# ══════════════════════════════════════════════════════════════════════════════
# Text-search helpers  (no .lc dependency)
# ══════════════════════════════════════════════════════════════════════════════

def _locate_field(
    raw_text: str,
    unit_type: str,
    field_name: str,
    section: str = "units",
) -> tuple[int, int, list[str]] | None:
    """
    Find *field_name* inside the entry identified by *unit_type* in
    *raw_text*, using pure text search (no ruamel .lc positions).

    Returns (field_line_idx, key_indent, lines) or None if not found.

    key_indent is the column of the field key (same as 'race:', 'armor:' etc.)
    — NOT the column of the list marker '- '.

    *section* restricts the search to a single top-level list (e.g. "units"
    or "armors"). This prevents a 'type:' line in one section (which can
    legitimately reuse the same id string as another section) from being
    matched instead of the entry actually being searched for.

    Within that section, tries every 'type: unit_type' occurrence since the
    same type string can legitimately repeat within a section (e.g. a refNode
    anchor/template entry followed by the entry that actually carries
    field_name).
    """
    try:
        if not unit_type or not raw_text:
            return None

        section_match = re.search(
            r'^\ufeff?' + re.escape(section) + r'[ \t]*:', raw_text, re.MULTILINE)
        if not section_match:
            return None
        section_start = section_match.end()
        next_top_level = re.search(r'^[^\s#]', raw_text[section_start:], re.MULTILINE)
        section_end = (section_start + next_top_level.start()
                       if next_top_level else len(raw_text))

        section_text = raw_text[section_start:section_end]
        line_offset  = raw_text[:section_start].count('\n')
        lines        = raw_text.splitlines(keepends=True)

        type_pat = re.compile(
            r'^([ \t]*)(?:-[ \t]+)?type:[ \t]+' +
            re.escape(unit_type) +
            r'[ \t]*(?:#.*)?$'
        )

        candidates: list[tuple[int, int]] = []
        for i, line in enumerate(section_text.splitlines(keepends=True)):
            m = type_pat.match(line)
            if not m:
                continue
            raw_indent = len(m.group(1))
            stripped   = line.lstrip()
            key_indent = raw_indent + 2 if stripped.startswith('-') else raw_indent
            candidates.append((line_offset + i, key_indent))

        if not candidates:
            return None

        for type_line_idx, key_indent in candidates:
            field_pat = re.compile(
                r'^' + re.escape(' ' * key_indent) + re.escape(field_name) + r'[ \t]*:'
            )
            for i in range(type_line_idx, len(lines)):
                line     = lines[i]
                stripped = line.lstrip()
                if not stripped:
                    continue
                line_indent = len(line) - len(stripped)
                if i > type_line_idx and line_indent < key_indent and not stripped.startswith('#'):
                    break
                if field_pat.match(line):
                    return (i, key_indent, lines)

        return None

    except Exception:
        return None


def _locate_field_indexed(
    entry_index: dict,
    lines: list[str],
    unit_type: str,
    field_name: str,
    section: str = "units",
) -> tuple[int, int, list[str]] | None:
    """
    Indexed replacement for _locate_field.

    Uses a pre-built SectionIndex to jump directly to candidate entry
    blocks rather than scanning the full section text.  O(entry_size)
    per call instead of O(section_size).

    Parameters
    ----------
    entry_index : dict[str, SectionIndex] as returned by build_entry_index()
    lines       : raw_text.splitlines(keepends=True) — caller pre-splits once
    unit_type   : value of the 'type:' key identifying the entry
    field_name  : YAML key to locate within the entry
    section     : top-level section name ("units" or "armors")

    Returns (field_line_idx, key_indent, lines) or None if not found.
    Return contract is identical to _locate_field for drop-in compatibility.
    """
    try:
        if not unit_type or not lines:
            return None

        si = entry_index.get(section)
        if si is None:
            return None

        candidates: list = si.by_type.get(unit_type, [])
        if not candidates:
            return None

        for record in candidates:
            key_indent = record.key_indent
            field_pat  = re.compile(
                r'^' + re.escape(' ' * key_indent) + re.escape(field_name) + r'[ \t]*:'
            )
            scan_start = record.opener_line
            scan_end   = record.last_content_line + 1
            for i in range(scan_start, min(scan_end, len(lines))):
                if field_pat.match(lines[i]):
                    return (i, key_indent, lines)

        return None

    except Exception:
        return None


def _extract_field_raw(raw_text: str, unit_node, field_name: str,
                       section: str = "units",
                       entry_index: dict | None = None,
                       lines: list[str] | None = None) -> str | None:
    """
    Extract the raw YAML block for *field_name* from *raw_text*, finding the
    entry by its 'type:' value via text search (not .lc positions), scoped
    to *section* ("units" or "armors").

    When *entry_index* and *lines* are provided, uses the indexed lookup path
    (O(entry_size)) instead of a full section scan (O(section_size)).

    Returns the key line + all child lines, trailing blank lines stripped.
    Returns None if the block cannot be found or is empty.
    """
    try:
        unit_type = unit_node.get("type", "")
        if entry_index is not None and lines is not None:
            result = _locate_field_indexed(entry_index, lines, unit_type, field_name, section=section)
        else:
            result = _locate_field(raw_text, unit_type, field_name, section=section)
        if result is None:
            return None

        field_line_idx, key_indent, lines = result
        result_lines: list[str] = [lines[field_line_idx]]

        for i in range(field_line_idx + 1, len(lines)):
            line     = lines[i]
            stripped = line.lstrip()
            if not stripped:
                result_lines.append(line)
                continue
            line_indent = len(line) - len(stripped)
            if stripped.startswith('#'):
                result_lines.append(line)
                continue
            if line_indent <= key_indent:
                break
            result_lines.append(line)

        # Strip trailing blank lines
        while result_lines and not result_lines[-1].strip():
            result_lines.pop()

        if not result_lines:
            return None

        return "".join(result_lines)

    except Exception:
        return None


def _get_key_indent(raw_text: str, unit_node, field_name: str,
                    section: str = "units",
                    entry_index: dict | None = None,
                    lines: list[str] | None = None) -> int:
    """Return the indentation of *field_name*'s key line, defaulting to 4.

    When *entry_index* and *lines* are provided, uses the indexed lookup path.
    """
    try:
        unit_type = unit_node.get("type", "")
        if entry_index is not None and lines is not None:
            result = _locate_field_indexed(entry_index, lines, unit_type, field_name, section=section)
        else:
            result = _locate_field(raw_text, unit_type, field_name, section=section)
        if result is None:
            return 4
        _, key_indent, _ = result
        return key_indent
    except Exception:
        return 4


def _count_blank_after_field(raw_text: str, unit_node, field_name: str,
                             section: str = "units",
                             entry_index: dict | None = None,
                             lines: list[str] | None = None) -> int:
    """
    Return the number of consecutive blank lines immediately following
    *field_name*'s block in the original file.

    When *entry_index* and *lines* are provided, uses the indexed lookup path.
    """
    try:
        unit_type = unit_node.get("type", "")
        if entry_index is not None and lines is not None:
            result = _locate_field_indexed(entry_index, lines, unit_type, field_name, section=section)
        else:
            result = _locate_field(raw_text, unit_type, field_name, section=section)
        if result is None:
            return 0

        field_line_idx, key_indent, lines = result
        last_content_idx = field_line_idx

        for i in range(field_line_idx + 1, len(lines)):
            line     = lines[i]
            stripped = line.lstrip()
            if not stripped:
                continue
            line_indent = len(line) - len(stripped)
            if stripped.startswith('#'):
                last_content_idx = i
                continue
            if line_indent <= key_indent:
                break
            last_content_idx = i

        count = 0
        idx   = last_content_idx + 1
        while idx < len(lines) and not lines[idx].strip():
            count += 1
            idx   += 1

        return count

    except Exception:
        return 0


def _serialize_seq_fresh(field_name: str, value, key_indent: int) -> str:
    """
    Fallback: serialize *value* using a fresh YAML instance.
    Returns the field block without trailing newline, or '' on failure.
    """
    fresh = YAML()
    fresh.preserve_quotes = True
    fresh.width = 4096
    fresh.indent(sequence=4, offset=2)

    wrapper = CommentedMap()
    wrapper[field_name] = value
    buf = io.StringIO()
    try:
        fresh.dump(wrapper, buf)
    except Exception:
        return ""

    text = buf.getvalue().rstrip("\n")
    if not text:
        return ""

    pad = " " * key_indent
    return "\n".join(
        (pad + line if line.strip() else line)
        for line in text.splitlines()
    )


# ══════════════════════════════════════════════════════════════════════════════
# Whole-section raw preservation (extraSprites, etc.)
# ══════════════════════════════════════════════════════════════════════════════

# Top-level sections the editor never reads or writes, but whose values
# ruamel can silently corrupt on round-trip (e.g. typeSingle: 70__0__0 being
# misread as a YAML 1.1 underscore-grouped integer and re-emitted as 7_0_0_0).
# These are preserved verbatim from raw_text rather than re-dumped.
_PRESERVE_SECTIONS_VERBATIM = {"extraSprites", "extraSounds"}


def _extract_top_level_section_raw(raw_text: str, section_name: str) -> str | None:
    """
    Extract the raw text of a top-level YAML section (e.g. 'extraSprites:')
    from *raw_text*, from its header line up to (but not including) the next
    top-level key or end of file.

    Returns the section text including the header line and any trailing blank
    lines (inter-section whitespace is preserved), or None if not found.
    """
    pat = re.compile(r'^' + re.escape(section_name) + r'[ \t]*:', re.MULTILINE)
    m   = pat.search(raw_text)
    if not m:
        return None

    start = m.start()
    lines = raw_text[start:].splitlines(keepends=True)

    result_lines: list[str] = [lines[0]]
    for line in lines[1:]:
        stripped = line.lstrip()
        if not stripped:
            result_lines.append(line)
            continue
        if stripped.startswith('#'):
            result_lines.append(line)
            continue
        # A line starting at column 0 with a non-space char is a new
        # top-level key — section ends here.
        if line[0] not in (' ', '\t'):
            break
        result_lines.append(line)

    if not result_lines:
        return None

    return "".join(result_lines)


def _replace_top_level_section(output: str, section_name: str, replacement: str) -> str:
    """
    Replace ruamel's dumped version of a top-level section with *replacement*
    (raw text extracted from the original file).  Scans line-by-line from the
    section header to the next column-0 non-blank/non-comment key, or EOF.
    """
    header_pat = re.compile(r'^' + re.escape(section_name) + r'[ \t]*:', re.MULTILINE)
    m = header_pat.search(output)
    if not m:
        return output

    start = m.start()
    lines = output[start:].splitlines(keepends=True)

    end_offset = len(lines[0])
    for line in lines[1:]:
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            end_offset += len(line)
            continue
        if line[0] in (' ', '\t'):
            end_offset += len(line)
            continue
        break

    # Preserve the replacement exactly, including trailing separator blank lines.
    # Only guarantee that the replacement ends with a newline.
    if not replacement.endswith("\n"):
        replacement += "\n"
    return output[:start] + replacement + output[start + end_offset:]


# ══════════════════════════════════════════════════════════════════════════════
# Anchor preservation
# ══════════════════════════════════════════════════════════════════════════════

def _find_anchor_comment_lines(raw_text: str) -> dict[str, str]:
    """
    Scan *raw_text* for lines where an anchor (&TOKEN) or alias (*TOKEN)
    token is followed on the same line by a trailing '# comment'.

    Two shapes are matched:
      Shape A — list-item anchor definition:   '  - &TOKEN  # comment'
      Shape B — key-value alias reference:     '    key: *TOKEN  # comment'

    Returns dict: token_with_sigil -> original full line text.

    ruamel's dumper mishandles trailing comments attached to anchor/alias
    tokens — the comment gets relocated onto its own line, splitting one
    source line into two on every save.
    """
    result: dict[str, str] = {}

    shape_a = re.compile(r'^([ \t]*)-([ \t]+)&(\S+)([ \t]+)(#.*)$', re.MULTILINE)
    shape_b = re.compile(r'^([ \t]*)(\S+):([ \t]+)\*(\S+)([ \t]+)(#.*)$', re.MULTILINE)

    for m in shape_a.finditer(raw_text):
        token = '&' + m.group(3)
        if token not in result:
            result[token] = m.group(0)

    for m in shape_b.finditer(raw_text):
        token = '*' + m.group(4)
        if token not in result:
            result[token] = m.group(0)

    return result


def _reinsert_anchor_comments(output: str, anchor_comment_lines: dict[str, str]) -> str:
    """
    Restore single-line '- &TOKEN  # comment' / 'key: *TOKEN  # comment' form
    where ruamel split it into a comment-only line adjacent to a bare token line.

    Checks both preceding and following lines since ruamel splits the two
    shapes differently:
      Shape A ('- &TOKEN  # comment')    -> comment line BEFORE the token
      Shape B ('key: *TOKEN  # comment') -> comment line AFTER the token
    """
    if not anchor_comment_lines:
        return output

    for token, original_line in anchor_comment_lines.items():
        comment_m = re.search(r'(#.*)$', original_line)
        if not comment_m:
            continue
        comment_text = comment_m.group(1).rstrip('\r\n')

        token_pat = re.compile(
            r'^([ \t]*(?:-[ \t]+)?(?:\S+:[ \t]+)?)' + re.escape(token) + r'[ \t]*$',
            re.MULTILINE,
        )
        for m in token_pat.finditer(output):
            line_start = output.rfind('\n', 0, m.start()) + 1
            line_end   = output.find('\n', m.end())
            if line_end == -1:
                line_end = len(output)

            prev_line_end   = line_start - 1
            prev_line       = ""
            prev_line_start = -1
            if prev_line_end >= 0:
                prev_line_start = output.rfind('\n', 0, prev_line_end) + 1
                prev_line = output[prev_line_start:prev_line_end]

            next_line_start = line_end + 1
            next_line_end   = output.find('\n', next_line_start)
            if next_line_end == -1:
                next_line_end = len(output)
            next_line = output[next_line_start:next_line_end] if next_line_start <= len(output) else ""

            replacement = original_line.rstrip('\r\n')

            if prev_line.strip() == comment_text.strip():
                output = output[:prev_line_start] + replacement + output[line_end:]
                break
            elif next_line.strip() == comment_text.strip():
                output = output[:line_start] + replacement + output[next_line_end:]
                break

    return output


def _section_span(text: str, section: str) -> tuple[int, int] | None:
    """
    Return (start, end) char offsets of *section*'s content within *text*,
    or None if the section isn't present. BOM-tolerant.
    """
    m = re.search(r'^\ufeff?' + re.escape(section) + r'[ \t]*:', text, re.MULTILINE)
    if not m:
        return None
    start     = m.end()
    next_top  = re.search(r'^(?!-)[^\s#][^\n]*:', text[start:], re.MULTILINE)
    end       = start + next_top.start() if next_top else len(text)
    return start, end


def _section_entries(text: str, section_start: int, section_end: int,
                     identity_key: str = "type") -> list[tuple[str, int, int]]:
    """
    Find top-level list entries in a section, identified by *identity_key*.

    Returns list of (identity_value, entry_opener_line_idx_in_full_text,
    key_indent).  The line index is deliberately the list-entry opener, not
    merely the line containing the identity key.  This keeps entry-local key
    paths and block ranges stable for both normal entries::

        - type: STR_FOO

    and anchor/deferred entries::

        - &TEMPLATE
          type: STR_FOO

    Older versions scanned for every ``type:`` / ``name:`` text line anywhere
    in the section.  That was too broad: nested mappings and script fragments
    can contain identity-looking keys, which shifts occurrence ordinals and
    makes the formatter restore skip real candidates or match the wrong entry.
    This routine first detects the section's actual list-entry indentation and
    only considers openers at that indentation.
    """
    section_text = text[section_start:section_end]
    line_offset  = text[:section_start].count('\n')
    lines        = section_text.splitlines(keepends=True)

    opener_pat = re.compile(r'^([ \t]*)-[ \t]*(.*?)(?:\r?\n)?$')
    opener_rows: list[tuple[int, int, str]] = []
    for i, line in enumerate(lines):
        m = opener_pat.match(line)
        if not m:
            continue
        indent = len(m.group(1).replace('\t', '    '))
        opener_rows.append((i, indent, m.group(2)))

    if not opener_rows:
        return []

    # The real section entries are the minimally-indented list items.  Nested
    # lists under entry fields have a larger indent and must not be treated as
    # independent entries for formatter location.
    entry_indent = min(indent for _i, indent, _rest in opener_rows)
    openers = [(i, rest) for i, indent, rest in opener_rows if indent == entry_indent]

    direct_key_indent = entry_indent + 2
    direct_key_pat = re.compile(
        r'^[ \t]{' + str(direct_key_indent) + r'}'
        + re.escape(identity_key) + r'[ \t]*:[ \t]+(\S+)'
    )
    inline_id_pat = re.compile(
        r'^(?:&\S+[ \t]+)?' + re.escape(identity_key) + r'[ \t]*:[ \t]+(\S+)'
    )

    entries: list[tuple[str, int, int]] = []
    for pos, (opener_i, rest) in enumerate(openers):
        entry_end = openers[pos + 1][0] if pos + 1 < len(openers) else len(lines)
        identity_value: str | None = None

        rest_stripped = rest.strip()
        m_inline = inline_id_pat.match(rest_stripped)
        if m_inline:
            identity_value = m_inline.group(1)
        else:
            for j in range(opener_i + 1, entry_end):
                line = lines[j]
                stripped = line.lstrip()
                if not stripped or stripped.startswith('#'):
                    continue
                line_indent = len(line) - len(stripped)
                if line_indent < direct_key_indent:
                    break
                if line_indent != direct_key_indent:
                    continue
                m_direct = direct_key_pat.match(line)
                if m_direct:
                    identity_value = m_direct.group(1)
                    break

        if identity_value is not None:
            entries.append((identity_value, line_offset + opener_i, direct_key_indent))

    return entries



def _top_level_section_spans_text(text: str) -> dict[str, tuple[int, int]]:
    """Return char spans for every top-level mapping section in *text*.

    This is intentionally broader than _REFORMAT_SECTIONS.  Mods can place
    script/code blocks under top-level sections not known to the units editor,
    and ruamel can still normalize those blocks on force-save.
    """
    headers: list[tuple[int, str]] = []
    for m in re.finditer(r'^\ufeff?([A-Za-z_][A-Za-z0-9_]*)[ \t]*:', text, re.MULTILINE):
        headers.append((m.start(), m.group(1)))

    spans: dict[str, tuple[int, int]] = {}
    for idx, (start, name) in enumerate(headers):
        end = headers[idx + 1][0] if idx + 1 < len(headers) else len(text)
        # Keep the same section-content convention as _section_span: start
        # immediately after the header line's colon.
        header_end = text.find('\n', start)
        if header_end == -1:
            header_end = len(text)
        else:
            header_end += 1
        spans[name] = (header_end, end)
    return spans


def _ordinal_section_entries(text: str, section_start: int, section_end: int) -> list[tuple[int, int, int]]:
    """Find top-level list entries in a section without needing an identity key.

    Returns (entry_ordinal, entry_opener_line_idx_in_full_text, key_indent).
    This fallback locator is less semantically rich than type/name identity, but
    it covers top-level list sections unknown to _REFORMAT_SECTIONS.  It is
    safe for round-trip save because the editor does not reorder these unknown
    sections, and scalar/mapping candidates still require semantic equivalence.
    """
    section_text = text[section_start:section_end]
    line_offset = text[:section_start].count('\n')
    lines = section_text.splitlines(keepends=True)

    opener_pat = re.compile(r'^([ \t]*)-[ \t]*(.*?)(?:\r?\n)?$')
    opener_rows: list[tuple[int, int]] = []
    for i, line in enumerate(lines):
        m = opener_pat.match(line)
        if not m:
            continue
        indent = len(m.group(1).replace('\t', '    '))
        opener_rows.append((i, indent))

    if not opener_rows:
        return []

    entry_indent = min(indent for _i, indent in opener_rows)
    openers = [i for i, indent in opener_rows if indent == entry_indent]
    key_indent = entry_indent + 2
    return [(ordinal, line_offset + opener_i, key_indent)
            for ordinal, opener_i in enumerate(openers)]

def _entry_block_range(all_lines: list[str], entry_start_idx: int, key_indent: int) -> tuple[int, int]:
    """Return [start, end) line-index range for one entry's block."""
    end_idx = entry_start_idx + 1
    while end_idx < len(all_lines):
        line     = all_lines[end_idx]
        stripped = line.lstrip()
        if not stripped:
            end_idx += 1
            continue
        line_indent = len(line) - len(stripped)
        if line_indent < key_indent and not stripped.startswith('#'):
            break
        end_idx += 1
    return entry_start_idx, end_idx


# Lines where ruamel is known to rewrite the literal bytes without changing
# parsed meaning.  This subsystem handles only entry-local cosmetic formatting;
# structural preservation (raw placeholder blocks, anchors, inter-unit comments,
# verbatim sections) is handled elsewhere.
_REFORMAT_BLOCKSCALAR_PAT = re.compile(r'^([ \t]+)(\w[\w.]*?):([ \t]*)\|(\d*)([ \t]*(?:#.*)?)$')
_REFORMAT_SCALAR_PAT      = re.compile(r'^([ \t]+)(\w[\w.]*?):([ \t]+)([^\n]*?)(\r?\n)?$')

# Sections this mechanism scans, with each section's entry-identity key.
# extended: entries can be identified by 'update:' or 'new:' depending on
# whether the entry is modifying an existing script hook or adding a new one.
_REFORMAT_SECTIONS: tuple[tuple[str, str], ...] = (
    ("units",       "type"),
    ("armors",      "type"),
    ("items",       "type"),
    ("manufacture", "name"),
    ("extended",    "update"),
    ("extended",    "new"),
)

# kind, section, identity_key, identity_value, identity_ordinal, key_path, line_idx, original_line
# identity_ordinal is the 0-based occurrence of identity_value within that
# section/identity_key.  This disambiguates duplicate type/name/update/new
# entries without falling back to unsafe first-match behaviour.
# key_path is a dotted path inside the entry, with a #N occurrence suffix
# when the same path appears multiple times in one entry.
# kind is one of: scalar, mappingblock, collectionblock, blockscalar.
ReformatCandidate = tuple[str, str, str, str, int, str, int, str]
ReformatLocator = tuple[str, str, str, int, str]
BlockScalarSeparatorRecord = tuple[str, str, tuple[str, ...]]
DuplicateKeyBlockRecord = tuple[tuple[str, ...], str | None, str | None, tuple[str, ...]]


_ENTRY_KEY_LINE_PAT = re.compile(
    r'^([ \t]*)(?:-[ \t]+)?(\w[\w.]*?)[ \t]*:[ \t]*(.*?)(?:\r?\n)?$'
)


def _entry_line_key_paths(
    all_lines: list[str],
    block_start: int,
    block_end: int,
) -> dict[int, tuple[str, str]]:
    """Return line_idx -> (entry-local dotted key path, leaf key).

    The restore locator must distinguish nested keys such as
    ``stats.bravery`` from ``dogfightExperience.bravery``.  It must also handle
    repeated paths inside list entries, especially repeated ``code: |`` blocks
    under script hook lists.  Repeated paths get an occurrence suffix:
    ``damageUnit.code#1``, ``damageUnit.code#2``, etc.
    """
    result: dict[int, tuple[str, str]] = {}
    stack: list[tuple[int, str]] = []
    seen: dict[str, int] = {}

    for i in range(block_start, block_end):
        line = all_lines[i]
        m = _ENTRY_KEY_LINE_PAT.match(line)
        if not m:
            continue

        raw_prefix = m.group(1)
        stripped = line.lstrip()
        has_dash = stripped.startswith('- ')
        key_col = len(raw_prefix.replace('\t', '    ')) + (2 if has_dash else 0)

        while stack and stack[-1][0] >= key_col:
            stack.pop()

        leaf_key = m.group(2)
        parent_path = stack[-1][1] if stack else ""
        path = f"{parent_path}.{leaf_key}" if parent_path else leaf_key

        ordinal = seen.get(path, 0)
        seen[path] = ordinal + 1
        path_with_occurrence = f"{path}#{ordinal}" if ordinal else path

        result[i] = (path_with_occurrence, leaf_key)

        rhs = m.group(3).strip()
        # Only empty mapping keys become parents.  Block scalar openers and
        # normal scalar values are leaves, not parent containers.
        if rhs == "":
            stack.append((key_col, path))

    return result


def _leaf_key_from_path(key_path: str) -> str:
    """Return the actual YAML key name from an entry-local key_path."""
    base = key_path.rsplit('#', 1)[0]
    return base.rsplit('.', 1)[-1]


def _looks_cosmetically_fragile_scalar(line: str, key_indent: int) -> bool:
    """Return True for single-line scalar/flow lines ruamel may rewrite.

    This intentionally avoids capturing every scalar in every entry.  It targets
    known cosmetic churn classes:
      * non-standard indentation under an entry, e.g. 7-space stats keys
      * manually aligned values, e.g. ``foo:    1``
      * flow values, e.g. ``foo: [ 3 ]``
      * inline comment spacing, e.g. ``foo: 0 #comment``
      * quoted/numeric spellings that ruamel may normalize
      * key/colon spacing, e.g. ``STR_FOO : 1``
      * list-entry key spacing, e.g. ``-  title: STR_FOO``
    """
    key_line = _ENTRY_KEY_LINE_PAT.match(line)
    if key_line:
        rhs = key_line.group(3).rstrip('\r\n')
        rhs_stripped = rhs.strip()
        if not rhs_stripped:
            return False
        if rhs_stripped.startswith(('|', '>')):
            return False

        # Space before the colon in a mapping key is legal in ruamel's parser
        # but will be emitted as ``key:``. Preserve it when semantically equal.
        if re.match(r'^[ \t]*(?:-[ \t]+)?\w[\w.]*[ \t]+:', line):
            return True

        # Extra spaces after a list dash in a compact mapping item are
        # normalised by ruamel: ``-  title:`` -> ``- title:``.
        if re.match(r'^[ \t]*-[ \t]{2,}\w[\w.]*[ \t]*:', line):
            return True

    m = _REFORMAT_SCALAR_PAT.match(line)
    if not m:
        return False

    indent = len(m.group(1).replace('\t', '    '))
    spacing = m.group(3)
    rhs = m.group(4).rstrip('\r\n')
    rhs_stripped = rhs.strip()

    if not rhs_stripped:
        return False
    if rhs_stripped.startswith(('|', '>')):
        return False

    if indent != key_indent:
        return True
    if len(spacing) > 1:
        return True
    if rhs_stripped.startswith(('[', '{')):
        return True
    # Alias/anchor scalars are fragile because ruamel normalizes spacing, and
    # safe YAML parsing usually cannot resolve the alias outside the full file.
    if rhs_stripped.startswith(('*', '&')):
        return True
    if '#' in rhs:
        return True
    if rhs_stripped.startswith(("'", '"')):
        return True
    if '_' in rhs_stripped:
        return True

    return False


def _line_key_column(line: str) -> int | None:
    """Return the column where a mapping key starts, accounting for '- key:'."""
    m = _ENTRY_KEY_LINE_PAT.match(line)
    if not m:
        return None
    raw_prefix = m.group(1)
    stripped = line.lstrip()
    return len(raw_prefix.replace('\t', '    ')) + (2 if stripped.startswith('- ') else 0)


def _get_nested_mapping_block_range(
    all_lines: list[str],
    parent_idx: int,
    parent_indent: int | None = None,
    *,
    strip_trailing_blanks: bool = True,
) -> tuple[int, int]:
    """Return [start, end) for a mapping key plus its nested child block.

    This is used for mappings whose children have non-standard indentation,
    e.g. dogfightExperience: children at 8 spaces or stats: children at 7
    spaces.  Restoring the whole mapping block is safer than restoring each
    child scalar independently because it preserves the parent/child layout as
    an atomic unit.
    """
    if parent_indent is None:
        parent_indent = _line_key_column(all_lines[parent_idx])
    if parent_indent is None:
        return parent_idx, parent_idx + 1

    end = parent_idx + 1
    while end < len(all_lines):
        line = all_lines[end]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            end += 1
            continue
        line_indent = len(line) - len(stripped)
        if line_indent <= parent_indent:
            break
        end += 1

    if strip_trailing_blanks:
        while end > parent_idx + 1 and not all_lines[end - 1].strip():
            end -= 1

    return parent_idx, end


def _nested_mapping_block_needs_restore(
    all_lines: list[str],
    parent_idx: int,
    block_end: int,
) -> bool:
    """Return True when a nested mapping's *direct* children use fragile indent.

    ruamel normalizes odd direct-child indentation such as 7 or 8 spaces down
    to its configured indent.  Earlier versions accidentally considered
    grandchildren too, so a normal mapping containing a nested ``- code: |``
    list could be restored as a parent mapping block and swallow the
    block-scalar candidate that needed to preserve trailing blank separators.

    The robust test is: find the minimum mapping-key indentation greater than
    the parent indentation.  That minimum is the direct-child indentation.  Only
    that indentation is compared with the expected ``parent + 2``.
    """
    parent_indent = _line_key_column(all_lines[parent_idx])
    if parent_indent is None:
        return False

    parent_line = all_lines[parent_idx]
    m_parent = _ENTRY_KEY_LINE_PAT.match(parent_line)
    if not m_parent:
        return False
    rhs = m_parent.group(3).strip()
    if rhs != "":
        return False

    start, end = _get_nested_mapping_block_range(
        all_lines, parent_idx, parent_indent, strip_trailing_blanks=True
    )
    if end <= start + 1:
        return False

    expected_child_indent = parent_indent + 2

    # A nested list under this mapping has direct children at the dash column,
    # not at the key column after the dash.  For example:
    #
    #   damageUnit:
    #     - offset: 2
    #       code: |
    #
    # The key column for ``offset`` is parent+4, but the direct child list
    # indentation is parent+2 and is perfectly normal.  Do not restore the
    # whole parent mapping in that case; let the nested block-scalar candidate
    # restore its own raw range, including separator blanks.
    list_child_indents: list[int] = []
    list_pat = re.compile(r'^([ 	]*)-[ 	]+')
    for i in range(start + 1, min(end, block_end)):
        line = all_lines[i]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            continue
        m_list = list_pat.match(line)
        if m_list:
            dash_indent = len(m_list.group(1).replace('	', '    '))
            if dash_indent > parent_indent:
                list_child_indents.append(dash_indent)

    if list_child_indents and min(list_child_indents) == expected_child_indent:
        return False

    child_key_indents: list[int] = []
    for i in range(start + 1, min(end, block_end)):
        line = all_lines[i]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            continue
        child_indent = _line_key_column(line)
        if child_indent is None:
            continue
        if child_indent <= parent_indent:
            break
        child_key_indents.append(child_indent)

    if not child_key_indents:
        return False

    direct_child_indent = min(child_key_indents)
    return direct_child_indent != expected_child_indent



def _rhs_comment_stripped_for_collection(raw_rhs: str) -> str:
    """Return RHS text with pure inline comments ignored for collection tests."""
    rhs = raw_rhs.strip()
    if rhs.startswith('#'):
        return ""
    return rhs


def _get_collection_block_range(
    all_lines: list[str],
    parent_idx: int,
    parent_indent: int | None = None,
    *,
    strip_trailing_blanks: bool = True,
) -> tuple[int, int]:
    """Return [start, end) for a collection key plus child block.

    Unlike _get_nested_mapping_block_range(), this accepts YAML's
    indentationless sequence form:

        rankStrings:
        - STR_FOO

    where the direct child dash is at the same indentation as the key.  That
    form is legal and common in Piratez, and ruamel normalizes it unless the
    raw collection block is restored.
    """
    if parent_indent is None:
        parent_indent = _line_key_column(all_lines[parent_idx])
    if parent_indent is None:
        return parent_idx, parent_idx + 1

    end = parent_idx + 1
    saw_child = False

    while end < len(all_lines):
        line = all_lines[end]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            end += 1
            continue

        line_indent = len(line) - len(stripped)

        # Normal nested children are indented deeper than the collection key.
        if line_indent > parent_indent:
            saw_child = True
            end += 1
            continue

        # YAML indentationless sequences allow the direct dash child to be at
        # the same indentation as the key that owns it.  Continue through that
        # sequence and any deeper child lines.
        if line_indent == parent_indent and stripped.startswith('- '):
            saw_child = True
            end += 1
            continue

        # Once an indentationless sequence was seen, a same-indent mapping key
        # marks the next sibling field and therefore ends the collection.
        if line_indent <= parent_indent:
            break

        end += 1

    if strip_trailing_blanks:
        while end > parent_idx + 1 and not all_lines[end - 1].strip():
            end -= 1

    if not saw_child:
        return parent_idx, parent_idx + 1

    return parent_idx, end


def _collection_block_contains_fragile_flow(all_lines: list[str], start: int, end: int) -> bool:
    """Return True for flow-list lines ruamel rewrites cosmetically.

    Piratez uses shapes such as:
        - [12, {STR_LOOTBOX_EXPEDITION: 1}]
        - [A, B,  C]

    ruamel can drop flow-map braces and normalise repeated spaces inside flow
    sequences.  Parsed values remain equivalent, but the literal formatting is
    not.
    """
    for line in all_lines[start + 1:end]:
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if stripped.startswith('- [') and '{' in stripped and '}' in stripped:
            return True
        if stripped.startswith('- [') and re.search(r',[ \t]{2,}\S', stripped):
            return True
    return False


def _collection_block_contains_fragile_list_anchor(all_lines: list[str], start: int, end: int) -> bool:
    """Return True for sequence entries with anchored child lists.

    Piratez has blocks like::

        itemSets:
          -  &someSet
            - ITEM

    ruamel changes both the spacing on the anchor line and the indentation of
    the child list.  Restoring the owning collection block is the safest unit.
    """
    list_anchor_pat = re.compile(r'^[ \t]*-[ \t]+&\S+')
    for i in range(start + 1, end):
        line = all_lines[i]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            continue
        if list_anchor_pat.match(line):
            return True
    return False


def _parse_collection_block_value(all_lines: list[str], start: int, end: int, key: str):
    opener = all_lines[start]
    m = _ENTRY_KEY_LINE_PAT.match(opener)
    if not m or m.group(2) != key:
        return _PARSE_FAILURE_SENTINEL

    stripped = opener.lstrip()
    has_dash = stripped.startswith('- ')

    # For normal ``key:`` lines, dedent to the key column.  For ``- key:``
    # lines, dedent to the dash column so the fragment parses as a one-item
    # sequence and the value can be read from its first mapping item.
    if has_dash:
        base_indent = len(m.group(1).replace('\t', '    '))
    else:
        base_indent = _line_key_column(opener)
        if base_indent is None:
            return _PARSE_FAILURE_SENTINEL

    frag = _dedent_block_for_parse(all_lines[start:end], base_indent)
    try:
        loaded = _VERIFY_YAML.load(frag)
        if has_dash:
            if not isinstance(loaded, list) or not loaded:
                return _PARSE_FAILURE_SENTINEL
            first = loaded[0]
            if not isinstance(first, dict) or key not in first:
                return _PARSE_FAILURE_SENTINEL
            return first[key]
        if not isinstance(loaded, dict) or key not in loaded:
            return _PARSE_FAILURE_SENTINEL
        return loaded[key]
    except Exception:
        return _PARSE_FAILURE_SENTINEL


def _verify_collectionblock_equivalent(
    all_lines_orig: list[str],
    orig_idx: int,
    all_lines_out: list[str],
    out_idx: int,
    key: str,
) -> bool:
    """Confirm a collection block has the same parsed value.

    Uses _get_collection_block_range so indentationless sequences are included
    in the parsed fragment instead of being treated as a sibling top-level list.
    """
    orig_indent = _line_key_column(all_lines_orig[orig_idx])
    out_indent = _line_key_column(all_lines_out[out_idx])
    if orig_indent is None or out_indent is None:
        return False

    orig_start, orig_end = _get_collection_block_range(
        all_lines_orig, orig_idx, orig_indent, strip_trailing_blanks=True
    )
    out_start, out_end = _get_collection_block_range(
        all_lines_out, out_idx, out_indent, strip_trailing_blanks=True
    )
    orig_val = _parse_collection_block_value(all_lines_orig, orig_start, orig_end, key)
    out_val = _parse_collection_block_value(all_lines_out, out_start, out_end, key)
    if orig_val is _PARSE_FAILURE_SENTINEL or out_val is _PARSE_FAILURE_SENTINEL:
        return False
    return _strict_yaml_value_equal(orig_val, out_val)

def _collection_block_needs_restore(
    all_lines: list[str],
    parent_idx: int,
    block_end: int,
) -> bool:
    """Return True for collection blocks ruamel commonly rewrites cosmetically.

    This covers Piratez/X-Com style constructs such as:
      * anchored collection openers: ``stats: &AmberStats``;
      * collection openers with trailing space after the colon;
      * direct list children with nonstandard indentation;
      * dash-only list-of-lists layout, which ruamel compacts to ``-   -``.

    The restore pass still requires a unique locator and parsed-value equality,
    so this only schedules candidates; it does not blindly replace text.
    """
    parent_indent = _line_key_column(all_lines[parent_idx])
    if parent_indent is None:
        return False

    parent_line = all_lines[parent_idx]
    m_parent = _ENTRY_KEY_LINE_PAT.match(parent_line)
    if not m_parent:
        return False

    raw_rhs = m_parent.group(3).rstrip('\r\n')
    rhs = _rhs_comment_stripped_for_collection(raw_rhs)

    # A non-empty RHS is normally scalar, except an anchor declaration before
    # a nested collection, e.g. ``stats: &AmberStats``.  Comment-only RHS text
    # such as ``itemSets: # light melee`` is treated as an empty collection
    # opener.
    if rhs and not rhs.startswith('&'):
        return False

    start, end = _get_collection_block_range(
        all_lines, parent_idx, parent_indent, strip_trailing_blanks=True
    )
    if end <= start + 1:
        return False

    # Anchors attached to collection openers are lost by ruamel dumps unless the
    # opener/block is restored exactly.
    if rhs.startswith('&'):
        return True

    # ``key: `` with trailing spaces is cosmetic but common in mods and ruamel
    # strips it.  Restore the whole small collection block if semantically safe.
    opener_has_trailing_space = bool(re.search(r':[ \t]+(?:\r?\n)?$', parent_line))

    expected_child_indent = parent_indent + 2
    first_child_idx: int | None = None
    for i in range(parent_idx + 1, min(end, block_end)):
        stripped = all_lines[i].lstrip()
        if not stripped or stripped.startswith('#'):
            continue
        first_child_idx = i
        break

    if first_child_idx is None:
        return opener_has_trailing_space

    child_line = all_lines[first_child_idx]
    child_stripped = child_line.lstrip()
    child_indent = len(child_line) - len(child_stripped)

    if child_indent != expected_child_indent:
        return True

    # Piratez uses list-of-lists in expanded style:
    #   itemSets:
    #     -
    #       - ITEM
    # ruamel compacts this to ``-   - ITEM`` unless the block is restored.
    if child_stripped.strip() == '-':
        return True

    if _collection_block_contains_fragile_flow(all_lines, start, min(end, block_end)):
        return True

    if _collection_block_contains_fragile_list_anchor(all_lines, start, min(end, block_end)):
        return True

    return opener_has_trailing_space


def _alias_scalar_token(line: str, key: str) -> str | None:
    """Return a standalone alias/anchor token from a scalar line, if present."""
    m = _ENTRY_KEY_LINE_PAT.match(line)
    if not m or m.group(2) != key:
        return None
    rhs = m.group(3).strip()
    if not rhs.startswith(('*', '&')):
        return None
    return rhs.split()[0]


def _alias_scalar_equivalent(original_line: str, output_line: str, key: str) -> bool:
    """Alias scalars cannot usually be parsed standalone; compare token text."""
    orig_token = _alias_scalar_token(original_line, key)
    out_token = _alias_scalar_token(output_line, key)
    return bool(orig_token and out_token and orig_token == out_token)


def _prev_nonblank_line_text(lines: list[str], idx: int) -> str:
    """Return the nearest previous nonblank line text without line ending."""
    for j in range(idx - 1, -1, -1):
        if lines[j].strip():
            return lines[j].rstrip('\r\n')
    return ""


def _next_nonblank_line_text(lines: list[str], idx: int) -> str:
    """Return the nearest following nonblank line text without line ending."""
    for j in range(idx + 1, len(lines)):
        if lines[j].strip():
            return lines[j].rstrip('\r\n')
    return ""


def _restore_anchored_collection_openers(raw_text: str, output: str) -> str:
    """Restore anchors attached to collection opener lines, scoped by parent entry.

    v18 matched only the nearest previous and following nonblank lines.  Piratez
    repeats those tiny local contexts in unrelated entries, so anchors could be
    copied into fields that were not anchored in the original file.  This pass
    now uses the same parent-scope signature idea as duplicate-key recovery: the
    dropped-anchor target in the dumped output must live under the same parent
    chain as the anchored opener in the raw file.

    The implementation also builds a one-pass index of dumped empty collection
    openers instead of scanning the whole output once for every raw anchor.
    """
    if not raw_text or '&' not in raw_text:
        return output

    raw_lines = raw_text.splitlines(keepends=True)
    out_lines = output.splitlines(keepends=True)
    if not raw_lines or not out_lines:
        return output

    # Raw anchored opener: ``stats: &StatsAnchor`` or ``- data: &Anchor``.
    anchor_pat = re.compile(
        r'^([ \t]*(?:-[ \t]+)?)(\w[\w.]*?)([ \t]*:[ \t]*)&(\S+)([^\r\n]*)(\r?\n)?$'
    )

    # Dumped dropped-anchor opener: ``stats:`` / ``- data:`` with optional
    # trailing comment.  Anchored lines themselves intentionally do not match.
    dropped_pat = re.compile(
        r'^([ \t]*(?:-[ \t]+)?)(\w[\w.]*?)[ \t]*:[ \t]*(?:#.*)?(?:\r?\n)?$'
    )

    def _looks_like_collection_at(lines: list[str], idx: int) -> bool:
        """Return True if *idx* is followed by a nested/owned collection body."""
        next_line = _next_nonblank_line_text(lines, idx)
        if not next_line:
            return False
        line_indent = _line_indent_col(lines[idx])
        next_indent = _line_indent_col(next_line)
        # Normal nested child block.
        if next_indent > line_indent:
            return True
        # YAML indentationless sequence directly owned by this key.
        if next_indent == line_indent and next_line.lstrip().startswith('- '):
            return True
        return False

    # Build output index once.  Key:
    # (exact prefix, key name, previous nonblank line, next nonblank line,
    #  parent-scope signature)
    out_index: dict[tuple[str, str, str, str, tuple[str, ...]], list[int]] = {}
    for out_i, out_line in enumerate(out_lines):
        m = dropped_pat.match(out_line)
        if not m:
            continue
        if not _looks_like_collection_at(out_lines, out_i):
            continue
        info = _mapping_key_line_info(out_line)
        if info is None:
            continue
        key_col, key_name, _rhs, _has_dash, _dash_col = info
        prefix = m.group(1)
        # m.group(2) should equal key_name, but use key_name from the shared
        # parser so dash/key-column handling stays consistent.
        sig = _scope_signature_before(out_lines, out_i, key_col)
        idx_key = (
            prefix,
            key_name,
            _prev_nonblank_line_text(out_lines, out_i),
            _next_nonblank_line_text(out_lines, out_i),
            sig,
        )
        out_index.setdefault(idx_key, []).append(out_i)

    planned: list[tuple[int, str]] = []
    used_out_indexes: set[int] = set()

    for raw_i, raw_line in enumerate(raw_lines):
        m = anchor_pat.match(raw_line)
        if not m:
            continue
        if not _looks_like_collection_at(raw_lines, raw_i):
            continue

        info = _mapping_key_line_info(raw_line)
        if info is None:
            continue
        key_col, key_name, _rhs, _has_dash, _dash_col = info
        prefix, _key_from_regex, _colon_spacing, _anchor_name, _rest, newline = m.groups()
        original_line = raw_line.rstrip('\r\n') + (newline or '\n')

        sig = _scope_signature_before(raw_lines, raw_i, key_col)
        idx_key = (
            prefix,
            key_name,
            _prev_nonblank_line_text(raw_lines, raw_i),
            _next_nonblank_line_text(raw_lines, raw_i),
            sig,
        )
        matches = [idx for idx in out_index.get(idx_key, []) if idx not in used_out_indexes]

        if len(matches) != 1:
            continue

        out_i = matches[0]
        if out_lines[out_i].rstrip('\r\n') == raw_line.rstrip('\r\n'):
            continue
        planned.append((out_i, original_line))
        used_out_indexes.add(out_i)

    if not planned:
        return output

    for out_i, replacement in planned:
        out_lines[out_i] = replacement
    return ''.join(out_lines)

def _collection_block_has_dash_only_list(all_lines: list[str], start: int, end: int) -> bool:
    """Return True for expanded list-of-lists style using dash-only rows."""
    for line in all_lines[start + 1:end]:
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if stripped == '-':
            return True
    return False


def _restore_dash_only_collection_layouts(raw_text: str, output: str) -> str:
    """Restore expanded list-of-lists collection blocks.

    Piratez commonly uses::

        itemSets:
          -
            - ITEM_A
            - ITEM_B

    ruamel normalizes this to ``-   - ITEM_A``.  The main formatter restore can
    miss these when the entry-local locator is not unique in large dynamic
    sections.  This post-pass searches for dash-only collection blocks in the
    original, then replaces the unique dumped block with the same key, previous
    nonblank line, and strictly equivalent parsed value.
    """
    if not raw_text or '-' not in raw_text:
        return output

    raw_lines = raw_text.splitlines(keepends=True)
    out_lines = output.splitlines(keepends=True)
    if not raw_lines or not out_lines:
        return output

    records: list[dict] = []
    for i, line in enumerate(raw_lines):
        m = _ENTRY_KEY_LINE_PAT.match(line)
        if not m:
            continue
        key = m.group(2)
        key_indent = _line_key_column(line)
        if key_indent is None:
            continue
        start, end = _get_collection_block_range(
            raw_lines, i, key_indent, strip_trailing_blanks=True
        )
        if end <= start + 1:
            continue
        if not _collection_block_has_dash_only_list(raw_lines, start, end):
            continue
        value = _parse_collection_block_value(raw_lines, start, end, key)
        if value is _PARSE_FAILURE_SENTINEL:
            continue
        records.append({
            'key': key,
            'prev': _prev_nonblank_line_text(raw_lines, i),
            'value': value,
            'raw_block': raw_lines[start:end],
        })

    if not records:
        return output

    planned: list[tuple[int, int, list[str]]] = []
    used_ranges: list[tuple[int, int]] = []

    for rec in records:
        matches: list[tuple[int, int]] = []
        for out_i, line in enumerate(out_lines):
            m = _ENTRY_KEY_LINE_PAT.match(line)
            if not m or m.group(2) != rec['key']:
                continue
            if _prev_nonblank_line_text(out_lines, out_i) != rec['prev']:
                continue
            key_indent = _line_key_column(line)
            if key_indent is None:
                continue
            out_start, out_end = _get_collection_block_range(
                out_lines, out_i, key_indent, strip_trailing_blanks=True
            )
            if out_end <= out_start + 1:
                continue
            out_value = _parse_collection_block_value(out_lines, out_start, out_end, rec['key'])
            if out_value is _PARSE_FAILURE_SENTINEL:
                continue
            if not _strict_yaml_value_equal(rec['value'], out_value):
                continue
            matches.append((out_start, out_end))

        if len(matches) != 1:
            continue

        out_start, out_end = matches[0]
        if out_lines[out_start:out_end] == rec['raw_block']:
            continue
        if any(_ranges_overlap(out_start, out_end, a, b) for a, b in used_ranges):
            continue
        planned.append((out_start, out_end, rec['raw_block']))
        used_ranges.append((out_start, out_end))

    if not planned:
        return output

    for start, end, replacement_lines in sorted(planned, key=lambda x: x[0], reverse=True):
        out_lines[start:end] = replacement_lines
    return ''.join(out_lines)


def _detect_reformat_candidates(raw_text: str) -> list[ReformatCandidate]:
    """
    Scan raw_text for entry-local lines ruamel is known to rewrite cosmetically.

    Returns list of:
      (kind, section, identity_key, identity_value, identity_ordinal,
       key_path, line_idx, original_line_text)

    identity_ordinal is critical: large rulesets can contain duplicate
    identity values within one section, especially templates/overrides and
    delete/update entries.  A locator that only uses identity_value can either
    skip useful candidates as ambiguous or, worse, restore the wrong entry.
    """
    candidates: list[ReformatCandidate] = []
    all_lines = raw_text.splitlines(keepends=True)

    for section, identity_key in _REFORMAT_SECTIONS:
        span = _section_span(raw_text, section)
        if span is None:
            continue
        entries = _section_entries(raw_text, *span, identity_key=identity_key)
        identity_seen: dict[str, int] = {}

        for id_val, entry_idx, key_indent in entries:
            identity_ordinal = identity_seen.get(id_val, 0)
            identity_seen[id_val] = identity_ordinal + 1

            block_start, block_end = _entry_block_range(all_lines, entry_idx, key_indent)
            key_paths = _entry_line_key_paths(all_lines, block_start, block_end)

            for i in range(block_start, block_end):
                line = all_lines[i]
                key_info = key_paths.get(i)
                if key_info is None:
                    continue
                key_path, leaf_key = key_info

                if _collection_block_needs_restore(all_lines, i, block_end):
                    candidates.append((
                        'collectionblock',
                        section,
                        identity_key,
                        id_val,
                        identity_ordinal,
                        key_path,
                        i,
                        line,
                    ))
                    continue

                if _nested_mapping_block_needs_restore(all_lines, i, block_end):
                    candidates.append((
                        'mappingblock',
                        section,
                        identity_key,
                        id_val,
                        identity_ordinal,
                        key_path,
                        i,
                        line,
                    ))
                    continue

                key_line = _ENTRY_KEY_LINE_PAT.match(line)
                rhs = key_line.group(3).strip() if key_line else ""
                if rhs.startswith('|'):
                    candidates.append((
                        'blockscalar',
                        section,
                        identity_key,
                        id_val,
                        identity_ordinal,
                        key_path,
                        i,
                        line,
                    ))
                    continue

                if _looks_cosmetically_fragile_scalar(line, key_indent):
                    candidates.append((
                        'scalar',
                        section,
                        identity_key,
                        id_val,
                        identity_ordinal,
                        key_path,
                        i,
                        line,
                    ))


    # Fallback pass: scan every top-level list section by entry ordinal.  This
    # catches cosmetic churn in sections not listed in _REFORMAT_SECTIONS, and
    # also provides a conservative backup when an identity-based locator is too
    # strict for a particular mod file.  The pseudo identity key/value form is
    # understood by _build_output_key_index below.
    for section, span in _top_level_section_spans_text(raw_text).items():
        entries = _ordinal_section_entries(raw_text, *span)
        for entry_ordinal, entry_idx, key_indent in entries:
            block_start, block_end = _entry_block_range(all_lines, entry_idx, key_indent)
            key_paths = _entry_line_key_paths(all_lines, block_start, block_end)

            for i in range(block_start, block_end):
                line = all_lines[i]
                key_info = key_paths.get(i)
                if key_info is None:
                    continue
                key_path, _leaf_key = key_info

                if _collection_block_needs_restore(all_lines, i, block_end):
                    candidates.append((
                        'collectionblock',
                        section,
                        '__entry_ordinal__',
                        str(entry_ordinal),
                        0,
                        key_path,
                        i,
                        line,
                    ))
                    continue

                if _nested_mapping_block_needs_restore(all_lines, i, block_end):
                    candidates.append((
                        'mappingblock',
                        section,
                        '__entry_ordinal__',
                        str(entry_ordinal),
                        0,
                        key_path,
                        i,
                        line,
                    ))
                    continue

                key_line = _ENTRY_KEY_LINE_PAT.match(line)
                rhs = key_line.group(3).strip() if key_line else ""
                if rhs.startswith('|'):
                    candidates.append((
                        'blockscalar',
                        section,
                        '__entry_ordinal__',
                        str(entry_ordinal),
                        0,
                        key_path,
                        i,
                        line,
                    ))
                    continue

                if _looks_cosmetically_fragile_scalar(line, key_indent):
                    candidates.append((
                        'scalar',
                        section,
                        '__entry_ordinal__',
                        str(entry_ordinal),
                        0,
                        key_path,
                        i,
                        line,
                    ))

    return candidates

def _build_output_key_index(output: str) -> tuple[list[str], dict[ReformatLocator, list[tuple[int, str]]]]:
    """Build a one-pass lookup for post-dump output lines.

    Keyed by:
      (section, identity_key, identity_value, identity_ordinal,
       entry_local_key_path)

    The identity ordinal distinguishes duplicate type/name/update/new entries
    in the same section.  The key path distinguishes nested mapping keys and
    repeated same-path occurrences inside one entry.  Values remain lists as a
    final defensive check.
    """
    all_lines = output.splitlines(keepends=True)
    index: dict[ReformatLocator, list[tuple[int, str]]] = {}

    for section, identity_key in _REFORMAT_SECTIONS:
        span = _section_span(output, section)
        if span is None:
            continue
        entries = _section_entries(output, *span, identity_key=identity_key)
        identity_seen: dict[str, int] = {}

        for id_val, entry_idx, key_indent in entries:
            identity_ordinal = identity_seen.get(id_val, 0)
            identity_seen[id_val] = identity_ordinal + 1

            block_start, block_end = _entry_block_range(all_lines, entry_idx, key_indent)
            key_paths = _entry_line_key_paths(all_lines, block_start, block_end)

            for i, (key_path, _leaf_key) in key_paths.items():
                key = (section, identity_key, id_val, identity_ordinal, key_path)
                index.setdefault(key, []).append((i, all_lines[i]))


    # Ordinal fallback index for every top-level list section.  These locators
    # use identity_key='__entry_ordinal__' and identity_value=str(entry_ordinal).
    for section, span in _top_level_section_spans_text(output).items():
        entries = _ordinal_section_entries(output, *span)
        for entry_ordinal, entry_idx, key_indent in entries:
            block_start, block_end = _entry_block_range(all_lines, entry_idx, key_indent)
            key_paths = _entry_line_key_paths(all_lines, block_start, block_end)
            for i, (key_path, _leaf_key) in key_paths.items():
                key = (section, '__entry_ordinal__', str(entry_ordinal), 0, key_path)
                index.setdefault(key, []).append((i, all_lines[i]))

    return all_lines, index

def _get_block_scalar_body(
    all_lines: list[str],
    opener_idx: int,
    opener_indent: int,
    *,
    strip_trailing_blank_separators: bool = False,
) -> str:
    body_lines = []
    i = opener_idx + 1
    while i < len(all_lines):
        line     = all_lines[i]
        stripped = line.lstrip()
        if not stripped:
            body_lines.append(line)
            i += 1
            continue
        line_indent = len(line) - len(stripped)
        if line_indent <= opener_indent:
            break
        body_lines.append(line)
        i += 1

    if strip_trailing_blank_separators:
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()

    return "".join(body_lines)

def _get_block_scalar_range(all_lines: list[str], opener_idx: int, opener_indent: int) -> tuple[int, int]:
    """Return [start, end) for a block scalar opener plus body and trailing blanks."""
    end = opener_idx + 1
    while end < len(all_lines):
        line = all_lines[end]
        stripped = line.lstrip()
        if not stripped:
            end += 1
            continue
        line_indent = len(line) - len(stripped)
        if line_indent <= opener_indent:
            break
        end += 1
    return opener_idx, end


_PARSE_FAILURE_SENTINEL = object()
_VERIFY_YAML = YAML(typ='safe')


def _strip_inline_comment_for_parse(text: str) -> str:
    """Best-effort removal of inline comments for semantic comparison."""
    in_single = False
    in_double = False
    escape = False
    for i, ch in enumerate(text):
        if escape:
            escape = False
            continue
        if ch == '\\' and in_double:
            escape = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            continue
        if ch == '#' and not in_single and not in_double:
            # YAML comments require separation from the scalar value in normal
            # cases.  Treat any # preceded by whitespace as a comment marker.
            if i == 0 or text[i - 1].isspace():
                return text[:i].rstrip()
    return text.rstrip()


def _parse_line_value(line: str, key: str):
    # Accept both normal key lines and compact list-entry mapping lines.
    # Piratez uses cosmetic forms such as ``KEY : value`` and
    # ``-  title: value`` that ruamel normalizes unless the scalar line is
    # restored.  The verifier only needs the RHS value; it does not need the
    # original spacing.
    m = re.match(
        r'^[ \t]*(?:-[ \t]+)?' + re.escape(key) +
        r'[ \t]*:[ \t]*(.*?)\r?\n?$',
        line,
    )
    if not m:
        return _PARSE_FAILURE_SENTINEL
    rhs = _strip_inline_comment_for_parse(m.group(1))
    if rhs == "":
        return _PARSE_FAILURE_SENTINEL
    try:
        loaded = _VERIFY_YAML.load(f"{key}: {rhs}")
        if not isinstance(loaded, dict) or key not in loaded:
            return _PARSE_FAILURE_SENTINEL
        return loaded[key]
    except Exception:
        return _PARSE_FAILURE_SENTINEL


def _strict_yaml_value_equal(a, b) -> bool:
    """YAML semantic equality with Python's bool/int trap disabled.

    Python says True == 1, but YAML/OpenXcom must treat bool and integer as
    different values.  This function therefore requires matching types at every
    level before comparing values.  It is intentionally conservative: if ruamel
    changed a value's type spelling, the formatter restore is skipped.
    """
    if type(a) is not type(b):
        return False

    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_yaml_value_equal(x, y) for x, y in zip(a, b))

    if isinstance(a, dict):
        if set(a.keys()) != set(b.keys()):
            return False
        return all(_strict_yaml_value_equal(a[k], b[k]) for k in a.keys())

    return a == b


def _verify_scalar_equivalent(original_line: str, output_line: str, key: str) -> bool:
    """Confirm a single-line scalar/flow value is unchanged semantically."""
    orig_val = _parse_line_value(original_line, key)
    out_val  = _parse_line_value(output_line, key)
    if orig_val is _PARSE_FAILURE_SENTINEL or out_val is _PARSE_FAILURE_SENTINEL:
        return False
    return _strict_yaml_value_equal(orig_val, out_val)




def _dedent_block_for_parse(block_lines: list[str], base_indent: int) -> str:
    """Remove a common parent indent so a nested mapping fragment parses."""
    prefix = " " * base_indent
    out: list[str] = []
    for line in block_lines:
        if not line.strip():
            out.append("\n")
        elif line.startswith(prefix):
            out.append(line[base_indent:])
        else:
            # Fallback for tabs or malformed indentation: preserve content but
            # avoid manufacturing an apparently valid different structure.
            out.append(line.lstrip())
    return "".join(out)


def _parse_mapping_block_value(all_lines: list[str], start: int, end: int, key: str):
    key_indent = _line_key_column(all_lines[start])
    if key_indent is None:
        return _PARSE_FAILURE_SENTINEL
    frag = _dedent_block_for_parse(all_lines[start:end], key_indent)
    try:
        loaded = _VERIFY_YAML.load(frag)
        if not isinstance(loaded, dict) or key not in loaded:
            return _PARSE_FAILURE_SENTINEL
        return loaded[key]
    except Exception:
        return _PARSE_FAILURE_SENTINEL


def _verify_mappingblock_equivalent(
    all_lines_orig: list[str],
    orig_idx: int,
    all_lines_out: list[str],
    out_idx: int,
    key: str,
) -> bool:
    """Confirm a nested mapping block has the same parsed value."""
    orig_indent = _line_key_column(all_lines_orig[orig_idx])
    out_indent = _line_key_column(all_lines_out[out_idx])
    if orig_indent is None or out_indent is None:
        return False
    orig_start, orig_end = _get_nested_mapping_block_range(
        all_lines_orig, orig_idx, orig_indent, strip_trailing_blanks=True
    )
    out_start, out_end = _get_nested_mapping_block_range(
        all_lines_out, out_idx, out_indent, strip_trailing_blanks=True
    )
    orig_val = _parse_mapping_block_value(all_lines_orig, orig_start, orig_end, key)
    out_val = _parse_mapping_block_value(all_lines_out, out_start, out_end, key)
    if orig_val is _PARSE_FAILURE_SENTINEL or out_val is _PARSE_FAILURE_SENTINEL:
        return False
    return _strict_yaml_value_equal(orig_val, out_val)

def _verify_blockscalar_equivalent(all_lines_orig: list[str], orig_idx: int, orig_indent: int,
                                   all_lines_out: list[str], out_idx: int, out_indent: int,
                                   key: str) -> bool:
    """Confirm a literal block scalar's parsed string content is unchanged
    between original and dumped forms. Returns False on any parse failure."""
    orig_body = _get_block_scalar_body(
        all_lines_orig, orig_idx, orig_indent,
        strip_trailing_blank_separators=True,
    )
    out_body  = _get_block_scalar_body(
        all_lines_out, out_idx, out_indent,
        strip_trailing_blank_separators=True,
    )

    pad       = " " * orig_indent
    orig_frag = f"{pad}{key}: |\n{orig_body}"
    out_frag  = all_lines_out[out_idx].rstrip('\r\n') + "\n" + out_body

    try:
        orig_val = _VERIFY_YAML.load(orig_frag)[key]
    except Exception:
        return False
    try:
        out_val = _VERIFY_YAML.load(out_frag)[key]
    except Exception:
        return False
    return _strict_yaml_value_equal(orig_val, out_val)


def _candidate_locator_counts(candidates: list[ReformatCandidate]) -> dict[ReformatLocator, int]:
    counts: dict[ReformatLocator, int] = {}
    for (_kind, section, identity_key, identity_value, identity_ordinal,
         key_path, _orig_idx, _orig_line) in candidates:
        locator = (section, identity_key, identity_value, identity_ordinal, key_path)
        counts[locator] = counts.get(locator, 0) + 1
    return counts

def _ranges_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def _restore_verified_reformats(output: str, candidates: list[ReformatCandidate],
                                raw_text: str) -> str:
    """
    Restore cosmetic formatting only when all safety checks pass.

    Safety rules:
      * the occurrence-aware original locator must be unique in the candidate set;
      * the occurrence-aware output locator must resolve to exactly one line;
      * the parsed values must be strictly equivalent, including type equality
        so YAML bools never compare equal to integers;
      * replacements are applied from bottom to top so block-scalar range
        replacements cannot shift later line indexes.
    """
    if not candidates:
        return output

    all_lines_orig = raw_text.splitlines(keepends=True)
    out_lines, out_index = _build_output_key_index(output)
    original_counts = _candidate_locator_counts(candidates)

    # Each item is (priority, start_line, end_line_exclusive, replacement_lines).
    # Higher priority wins when restore ranges overlap.  Block scalars are
    # deliberately highest priority because their trailing blank separator is
    # part of the raw script/code layout we are trying to preserve.  A broader
    # parent mapping restore may parse equivalently while still stripping that
    # separator, so it must not swallow an overlapping block-scalar restore.
    replacements: list[tuple[int, int, int, list[str]]] = []

    kind_priority = {
        'blockscalar': 4,
        'collectionblock': 3,
        'mappingblock': 2,
        'scalar': 1,
    }

    for kind, section, identity_key, type_val, identity_ordinal, key_path, orig_idx, orig_line in candidates:
        locator = (section, identity_key, type_val, identity_ordinal, key_path)
        key = _leaf_key_from_path(key_path)

        # If the same locator appears more than once in the original candidate
        # set, restoring any one of them by key alone is unsafe.
        if original_counts.get(locator, 0) != 1:
            continue

        matches = out_index.get(locator)
        if not matches or len(matches) != 1:
            continue
        out_idx, out_line = matches[0]

        if kind == 'scalar':
            # Fast no-op path: many candidate lines survive ruamel unchanged.
            # Do not pay for YAML parsing or replacement scheduling when there
            # is literally nothing to restore.
            if orig_line.rstrip('\r\n') == out_line.rstrip('\r\n'):
                continue
            if not (_alias_scalar_equivalent(orig_line, out_line, key)
                    or _verify_scalar_equivalent(orig_line, out_line, key)):
                continue
            replacements.append((kind_priority['scalar'], out_idx, out_idx + 1, [orig_line.rstrip('\r\n') + '\n']))

        elif kind == 'collectionblock':
            orig_indent = _line_key_column(all_lines_orig[orig_idx])
            out_indent = _line_key_column(out_lines[out_idx])
            if orig_indent is None or out_indent is None:
                continue
            orig_start, orig_end = _get_collection_block_range(
                all_lines_orig, orig_idx, orig_indent, strip_trailing_blanks=True
            )
            out_start, out_end = _get_collection_block_range(
                out_lines, out_idx, out_indent, strip_trailing_blanks=True
            )
            orig_block = all_lines_orig[orig_start:orig_end]
            out_block = out_lines[out_start:out_end]
            if orig_block == out_block:
                continue
            if not _verify_collectionblock_equivalent(
                all_lines_orig, orig_idx,
                out_lines,      out_idx, key,
            ):
                continue
            replacements.append((kind_priority['collectionblock'], out_start, out_end, orig_block))

        elif kind == 'mappingblock':
            orig_indent = _line_key_column(all_lines_orig[orig_idx])
            out_indent = _line_key_column(out_lines[out_idx])
            if orig_indent is None or out_indent is None:
                continue
            orig_start, orig_end = _get_nested_mapping_block_range(
                all_lines_orig, orig_idx, orig_indent, strip_trailing_blanks=True
            )
            out_start, out_end = _get_nested_mapping_block_range(
                out_lines, out_idx, out_indent, strip_trailing_blanks=True
            )
            orig_block = all_lines_orig[orig_start:orig_end]
            out_block = out_lines[out_start:out_end]
            if orig_block == out_block:
                continue
            if not _verify_mappingblock_equivalent(
                all_lines_orig, orig_idx,
                out_lines,      out_idx, key,
            ):
                continue
            replacements.append((kind_priority['mappingblock'], out_start, out_end, orig_block))

        elif kind == 'blockscalar':
            # Block scalars are raw text fields.  ruamel may alter body
            # indentation, which changes the parsed string, so parse-equality is
            # the wrong safety gate here.  Locator uniqueness is the safety gate.
            # In the current Units editor these script/code blocks are not user
            # editable, so restoring the original raw block is the correct
            # round-trip behaviour.
            orig_indent = len(orig_line) - len(orig_line.lstrip())
            out_indent  = len(out_line)  - len(out_line.lstrip())
            orig_start, orig_end = _get_block_scalar_range(all_lines_orig, orig_idx, orig_indent)
            out_start, out_end   = _get_block_scalar_range(out_lines,      out_idx,  out_indent)
            orig_block = all_lines_orig[orig_start:orig_end]
            if orig_block == out_lines[out_start:out_end]:
                continue
            replacements.append((kind_priority['blockscalar'], out_start, out_end, orig_block))

    if not replacements:
        return output

    # Prefer larger raw blocks over individual child scalar lines when ranges
    # overlap, then apply accepted replacements from bottom to top so line
    # indexes stay valid.
    accepted: list[tuple[int, int, list[str]]] = []
    accepted_ranges: list[tuple[int, int]] = []
    for _priority, start, end, replacement_lines in sorted(
        replacements, key=lambda x: (x[0], x[2] - x[1], x[1]), reverse=True
    ):
        if start < 0 or end < start or end > len(out_lines):
            continue
        if any(_ranges_overlap(start, end, a, b) for a, b in accepted_ranges):
            continue
        accepted.append((start, end, replacement_lines))
        accepted_ranges.append((start, end))

    for start, end, replacement_lines in sorted(accepted, key=lambda x: x[0], reverse=True):
        out_lines[start:end] = replacement_lines

    return "".join(out_lines)



def _find_blockscalar_separator_records(raw_text: str) -> list[BlockScalarSeparatorRecord]:
    """Capture blank separator runs immediately after block-scalar bodies.

    Some ruamel round-trips preserve the block scalar opener and body content
    but drop the blank separator line between the body and the following list
    entry or top-level section.  The normal block-scalar restore should handle
    most cases, but this narrow post-pass protects the remaining edge case
    without touching scalar values or unrelated mappings.

    A record is intentionally strict: it stores the exact last nonblank body
    line, exact following boundary line, and exact blank separator lines.  The
    restore pass applies it only when that body/boundary pair is unique in the
    output and the output has fewer blank separator lines than the original.
    """
    if not raw_text:
        return []

    lines = raw_text.splitlines(keepends=True)
    records: list[BlockScalarSeparatorRecord] = []

    for opener_idx, line in enumerate(lines):
        key_info = _ENTRY_KEY_LINE_PAT.match(line)
        if not key_info:
            continue
        rhs = key_info.group(3).strip()
        if not rhs.startswith('|'):
            continue

        opener_indent = len(line) - len(line.lstrip())
        _start, end = _get_block_scalar_range(lines, opener_idx, opener_indent)
        if end >= len(lines):
            continue

        body_end = end
        while body_end > opener_idx + 1 and not lines[body_end - 1].strip():
            body_end -= 1

        separator_lines = tuple(lines[body_end:end])
        if not separator_lines:
            continue
        if body_end <= opener_idx:
            continue

        last_nonblank = lines[body_end - 1].rstrip('\r\n')
        boundary_line = lines[end].rstrip('\r\n')
        if not last_nonblank or not boundary_line:
            continue

        records.append((last_nonblank, boundary_line, separator_lines))

    return records


def _restore_blockscalar_separator_blanks(
    output: str,
    records: list[BlockScalarSeparatorRecord],
) -> str:
    """Restore uniquely located blank separators after block scalars.

    This is deliberately narrower than a formatter restore.  It never changes
    a nonblank line.  It only inserts missing blank lines immediately before a
    boundary line when the exact preceding nonblank line and boundary line pair
    from the original appears exactly once in the dumped output.
    """
    if not records:
        return output

    lines = output.splitlines(keepends=True)

    # Deduplicate identical records while preserving order.  If the same
    # body/boundary pair appears repeatedly with the same separator shape, the
    # uniqueness check below will still protect against ambiguous insertion.
    seen_records: set[BlockScalarSeparatorRecord] = set()
    unique_records: list[BlockScalarSeparatorRecord] = []
    for rec in records:
        if rec in seen_records:
            continue
        seen_records.add(rec)
        unique_records.append(rec)

    planned: list[tuple[int, tuple[str, ...]]] = []

    for last_nonblank, boundary_line, separator_lines in unique_records:
        matches: list[tuple[int, int]] = []  # (boundary_idx, current_blank_count)

        for i, line in enumerate(lines):
            if line.rstrip('\r\n') != boundary_line:
                continue

            j = i - 1
            current_blank_count = 0
            while j >= 0 and not lines[j].strip():
                current_blank_count += 1
                j -= 1

            if j < 0:
                continue
            if lines[j].rstrip('\r\n') != last_nonblank:
                continue

            matches.append((i, current_blank_count))

        if len(matches) != 1:
            continue

        boundary_idx, current_blank_count = matches[0]
        wanted_blank_count = len(separator_lines)
        if current_blank_count >= wanted_blank_count:
            continue

        missing = separator_lines[current_blank_count:wanted_blank_count]
        if missing:
            planned.append((boundary_idx, missing))

    if not planned:
        return output

    # Apply from bottom to top so indexes remain valid.
    for boundary_idx, missing_lines in sorted(planned, key=lambda x: x[0], reverse=True):
        lines[boundary_idx:boundary_idx] = list(missing_lines)

    return ''.join(lines)


# ══════════════════════════════════════════════════════════════════════════════
# Duplicate-key reinsertion for disposable-copy stress testing
# ══════════════════════════════════════════════════════════════════════════════

def _line_indent_col(line: str) -> int:
    """Return leading indentation width, treating tabs as four columns."""
    return len(line[:len(line) - len(line.lstrip(' \t'))].replace('\t', '    '))


def _mapping_key_line_info(line: str) -> tuple[int, str, str, bool, int | None] | None:
    """Return mapping-key details for one block-style key line.

    Returns ``(key_column, key, rhs, has_dash, dash_column)``.

    Handles both normal mapping keys and list-entry inline keys, e.g.::

        key: value
        - key: value

    The ``has_dash``/``dash_column`` information is important for duplicate-key
    recovery.  Repeated ``- name:`` entries in a YAML sequence are not duplicate
    keys in one mapping; each dash starts a fresh sequence-item mapping scope.
    Flow mappings are intentionally ignored here; duplicate-key recovery is for
    block YAML that ruamel cannot represent after loading with
    allow_duplicate_keys=True.
    """
    m = re.match(
        r'^([ \t]*)(?:-[ \t]+)?([A-Za-z_][A-Za-z0-9_.-]*?)[ \t]*:[ \t]*(.*?)(?:\r?\n)?$',
        line,
    )
    if not m:
        return None
    raw_prefix = m.group(1)
    stripped = line.lstrip(' \t')
    has_dash = stripped.startswith('- ')
    dash_col = len(raw_prefix.replace('\t', '    ')) if has_dash else None
    key_col = len(raw_prefix.replace('\t', '    ')) + (2 if has_dash else 0)
    return key_col, m.group(2), m.group(3).strip(), has_dash, dash_col


def _has_nested_child_line(lines: list[str], idx: int, key_col: int) -> bool:
    """Return True if the mapping key at *idx* has an indented child block."""
    j = idx + 1
    while j < len(lines):
        line = lines[j]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            j += 1
            continue
        return _line_indent_col(line) > key_col
    return False


def _raw_key_block_end(lines: list[str], start_idx: int, key_col: int) -> int:
    """Return [start_idx, end) for one raw mapping key block.

    The range includes nested children and immediately attached blank/comment
    lines, stopping at the next non-comment line whose indentation returns to
    this key's column or above.
    """
    end = start_idx + 1
    while end < len(lines):
        line = lines[end]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            end += 1
            continue
        if _line_indent_col(line) <= key_col:
            break
        end += 1
    return end


def _nearest_nonblank_line_before(lines: list[str], idx: int) -> str | None:
    j = idx - 1
    while j >= 0:
        if lines[j].strip():
            return lines[j].rstrip('\r\n')
        j -= 1
    return None


def _first_nonblank_line_at_or_after(lines: list[str], idx: int) -> str | None:
    j = idx
    while j < len(lines):
        if lines[j].strip():
            return lines[j].rstrip('\r\n')
        j += 1
    return None


def _scope_signature_before(lines: list[str], idx: int, key_col: int) -> tuple[str, ...]:
    """Return stable parent-scope context immediately before *idx*.

    Duplicate-key reinsertion cannot rely only on the nearest previous and next
    nonblank lines: huge OpenXcom mods often repeat the same local pattern in
    many unrelated entries.  The signature walks upward and records parent
    lines at decreasing indentation levels, e.g.::

        units:
          - type: STR_FOO
            damageAlter:

    for a duplicate key inside that mapping.  During restore we require the
    same signature at the candidate insertion point, which prevents a duplicate
    block from being inserted into a different entry that merely has the same
    prev/boundary lines.
    """
    signature_reversed: list[str] = []
    threshold = key_col

    j = idx - 1
    while j >= 0:
        line = lines[j]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            j -= 1
            continue

        indent = _line_indent_col(line)
        if indent < threshold:
            signature_reversed.append(line.rstrip('\r\n'))
            threshold = indent
            if indent == 0:
                break

        j -= 1

    return tuple(reversed(signature_reversed))


def _find_duplicate_key_blocks(raw_text: str) -> list[DuplicateKeyBlockRecord]:
    """Capture raw duplicate mapping-key occurrences from *raw_text*.

    ruamel can be configured to load files with duplicate keys, but the parsed
    mapping can only contain one value for a key.  On dump, later duplicate
    key/value blocks disappear.  For disposable-copy stress tests, capture those
    later raw duplicate blocks and reinsert them after dumping so force-save can
    continue to expose unrelated formatter bugs.

    Records are intentionally context based rather than semantic: each stores
    the parent-scope signature, the nearest surviving nonblank line before the
    duplicate, the next nonblank boundary line after the duplicate, and the
    exact raw duplicate block lines.  The restore pass applies a record only
    when that scoped context is unique in the dumped output.
    """
    if not raw_text:
        return []

    lines = raw_text.splitlines(keepends=True)
    records: list[DuplicateKeyBlockRecord] = []

    # Scope stack entries: (key_column, path_token).  The path token includes
    # occurrence numbers so two sibling mappings with the same key do not share
    # duplicate-key state.
    scope_stack: list[tuple[int, str]] = []
    seen_in_scope: dict[tuple[str, ...], dict[str, int]] = {}

    block_scalar_key_col: int | None = None

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.lstrip()

        if block_scalar_key_col is not None:
            if not stripped or _line_indent_col(line) > block_scalar_key_col:
                i += 1
                continue
            block_scalar_key_col = None

        info = _mapping_key_line_info(line)
        if info is None:
            i += 1
            continue

        key_col, key, rhs, has_dash, dash_col = info

        if has_dash:
            # A list-entry inline key (e.g. ``  - name: FOO``) starts a fresh
            # mapping scope.  Repeated keys across sibling list entries are
            # normal YAML, not duplicate keys.  Without this sequence-item
            # scope, large sections such as manufacture: get misdetected as
            # thousands of duplicate ``name`` mappings and v11 can reinsert
            # whole entries at the wrong later boundary.
            assert dash_col is not None
            while scope_stack and scope_stack[-1][0] >= dash_col:
                scope_stack.pop()
            scope_stack.append((dash_col, f'@seqitem:{i}'))
        else:
            while scope_stack and scope_stack[-1][0] >= key_col:
                scope_stack.pop()

        scope = tuple(token for _col, token in scope_stack)
        counts = seen_in_scope.setdefault(scope, {})
        occurrence = counts.get(key, 0)
        counts[key] = occurrence + 1

        if occurrence >= 1:
            end = _raw_key_block_end(lines, i, key_col)

            # Consecutive duplicate sibling keys are dropped as a run by ruamel.
            # Capture the whole run as one raw block.  If we capture each line
            # separately, the first duplicate's boundary may be the second
            # duplicate, which no longer exists in the dumped output, and the
            # entire run becomes impossible to reinsert.
            run_end = end
            scan_idx = end
            while scan_idx < len(lines):
                next_info = _mapping_key_line_info(lines[scan_idx])
                if next_info is None:
                    break
                next_key_col, next_key, _next_rhs, next_has_dash, _next_dash_col = next_info
                if next_has_dash or next_key_col != key_col or next_key != key:
                    break
                next_end = _raw_key_block_end(lines, scan_idx, next_key_col)
                run_end = next_end
                counts[key] = counts.get(key, 0) + 1
                scan_idx = next_end

            block_lines = tuple(lines[i:run_end])
            if block_lines:
                scope_signature = _scope_signature_before(lines, i, key_col)
                prev_line = _nearest_nonblank_line_before(lines, i)
                boundary_line = _first_nonblank_line_at_or_after(lines, run_end)
                records.append((scope_signature, prev_line, boundary_line, block_lines))

            # Skip the duplicate run.  Nested duplicate keys inside a duplicate
            # block are deliberately not handled here; this test-mode recovery
            # is for preserving the outer raw duplicate blocks that ruamel drops.
            i = run_end
            continue

        if rhs.startswith(('|', '>')):
            block_scalar_key_col = key_col
        elif (rhs == '' or re.match(r'^&\S+(?:[ \t]*(?:#.*)?)?$', rhs)) and _has_nested_child_line(lines, i, key_col):
            scope_stack.append((key_col, f'{key}#{occurrence}'))

        i += 1

    return records


def _restore_duplicate_key_blocks(
    output: str,
    records: list[DuplicateKeyBlockRecord],
) -> str:
    """Reinsert uniquely located duplicate-key raw blocks into *output*.

    This is deliberately a temporary testing aid.  It never edits existing
    output lines.  It only inserts raw duplicate blocks that were present in the
    original and absent from the dumped text, and only when the before/after
    context resolves to one insertion point.
    """
    if not records:
        return output

    lines = output.splitlines(keepends=True)
    planned: list[tuple[int, int, tuple[str, ...]]] = []

    for order, (scope_signature, prev_line, boundary_line, block_lines) in enumerate(records):
        # Do not use a global "block_text in output" skip here.  Large mods can
        # legitimately contain the exact same duplicate line elsewhere, e.g.
        # many unrelated ``power: 18`` or ``placeSound: 305`` values.  The only
        # thing that matters is whether this duplicate block is already present
        # at the unique local insertion point resolved below.
        if not block_lines:
            continue

        first_info = _mapping_key_line_info(block_lines[0])
        if first_info is None:
            continue
        key_col = first_info[0]

        matches: list[int] = []

        if boundary_line is not None:
            for idx, line in enumerate(lines):
                if line.rstrip('\r\n') != boundary_line:
                    continue
                j = idx - 1
                while j >= 0 and not lines[j].strip():
                    j -= 1
                if prev_line is not None:
                    if j < 0 or lines[j].rstrip('\r\n') != prev_line:
                        continue
                matches.append(idx)
        elif prev_line is not None:
            for idx, line in enumerate(lines):
                if line.rstrip('\r\n') == prev_line:
                    matches.append(idx + 1)

        scoped_matches = [
            idx for idx in matches
            if _scope_signature_before(lines, idx, key_col) == scope_signature
        ]

        if len(scoped_matches) != 1:
            continue

        insert_idx = scoped_matches[0]
        block_list = list(block_lines)
        block_len = len(block_list)

        def _same_lines_ignoring_eol(a: list[str], b: list[str]) -> bool:
            """Return True when two raw line lists differ only by line endings.

            Duplicate-key restoration runs after raw preserve-field blocks have
            already been spliced back into the output.  If a captured duplicate
            block's final line had no newline but the preserve-field restore now
            has a normal newline, an exact list comparison fails and the restore
            can insert a second copy immediately before the existing line.  That
            produced corruption like:

                KEY: 20        KEY: 20

            Treating EOL-only differences as already-present prevents that
            false reinsertion while still keeping the scoped-context safety gate.
            """
            if len(a) != len(b):
                return False
            return all(x.rstrip('\r\n') == y.rstrip('\r\n') for x, y in zip(a, b))

        # If the block already exists at this boundary, do not duplicate it.
        # Check both before and after the insertion index to cover records where
        # the boundary line is absent or the duplicate was already restored by an
        # earlier record.  EOL-only differences are ignored because preserve-field
        # restoration may normalize the final newline of a raw block.
        if block_len:
            before_start = max(0, insert_idx - block_len)
            if _same_lines_ignoring_eol(lines[before_start:insert_idx], block_list):
                continue
            if _same_lines_ignoring_eol(lines[insert_idx:insert_idx + block_len], block_list):
                continue

        # If a raw duplicate block came from a no-newline final line but is being
        # inserted before an existing boundary line, force a line separator so the
        # inserted duplicate cannot concatenate onto that boundary line.
        planned_block = tuple(block_list)
        if insert_idx < len(lines) and planned_block:
            last = planned_block[-1]
            if not last.endswith(('\n', '\r')):
                boundary = lines[insert_idx] if insert_idx < len(lines) else ''
                newline = '\r\n' if boundary.endswith('\r\n') else '\n'
                planned_block = planned_block[:-1] + (last + newline,)

        planned.append((insert_idx, order, planned_block))

    if not planned:
        return output

    # For multiple blocks targeting the same boundary, preserve original order.
    grouped: dict[int, list[tuple[int, tuple[str, ...]]]] = {}
    for idx, order, block_lines in planned:
        grouped.setdefault(idx, []).append((order, block_lines))

    for idx in sorted(grouped.keys(), reverse=True):
        insert_lines: list[str] = []
        for _order, block_lines in sorted(grouped[idx], key=lambda x: x[0]):
            insert_lines.extend(block_lines)
        lines[idx:idx] = insert_lines

    return ''.join(lines)

def _find_anchor_declarations(text: str) -> dict[str, tuple[str, str]]:
    """
    Scan *text* for YAML anchor declarations of the form:

        <indent>- &ANCHOR_NAME
        <indent>  type: TYPE_VALUE

    Returns dict: anchor_name -> (indent_str, type_value).
    Only the first occurrence of each anchor name is recorded.
    """
    pat = re.compile(
        r'^([ \t]*)-[ \t]+&(\S+)[ \t]*(?:#[^\n]*)?\n'
        r'(?:[ \t]*\n)*'
        r'\1[ \t]+type:[ \t]+(\S+)',
        re.MULTILINE,
    )
    result: dict[str, tuple[str, str]] = {}
    for m in pat.finditer(text):
        anchor_name = m.group(2)
        if anchor_name not in result:
            result[anchor_name] = (m.group(1), m.group(3).rstrip())
    return result


def _reinsert_dropped_anchors(raw_text: str, output: str) -> str:
    """
    Re-insert YAML anchor declarations that ruamel dropped during dump.

    For each anchor found in raw_text but absent from output, locates the
    corresponding '  - type: X' line and restores the '  - &ANCHOR\\n    type: X'
    two-line form.
    """
    if not raw_text:
        return output

    raw_anchors = _find_anchor_declarations(raw_text)
    if not raw_anchors:
        return output

    out_anchor_names: set[str] = set(re.findall(r'&(\S+)', output))

    for anchor_name, (indent, type_value) in raw_anchors.items():
        if anchor_name in out_anchor_names:
            continue

        pat = re.compile(
            r'^' + re.escape(indent) + r'-[ \t]+type:[ \t]+'
            + re.escape(type_value) + r'[ \t]*$',
            re.MULTILINE,
        )
        replacement = f'{indent}- &{anchor_name}\n{indent}  type: {type_value}'
        new_output  = pat.sub(replacement, output, count=1)
        if new_output != output:
            output = new_output
            out_anchor_names.add(anchor_name)

    return output


# ══════════════════════════════════════════════════════════════════════════════
# Inter-unit comment preservation
# ══════════════════════════════════════════════════════════════════════════════

def _find_inter_unit_comments(raw_text: str) -> dict[str, str]:
    """
    Scan the units: section of *raw_text* for comment blocks that appear
    immediately before a unit entry opener ('  - type: UNIT_TYPE').

    Returns dict: unit_type -> comment_block_text.
    """
    result: dict[str, str] = {}

    units_match = re.search(r'^units\s*:', raw_text, re.MULTILINE)
    if not units_match:
        return result

    next_section = re.search(r'^\w', raw_text[units_match.end():], re.MULTILINE)
    if next_section:
        units_text = raw_text[units_match.start():units_match.end() + next_section.start()]
    else:
        units_text = raw_text[units_match.start():]

    pattern = re.compile(
        r'((?:^[ \t]*#[^\n]*\n)+(?:^[ \t]*\n)*)'
        r'^  - type:\s*(\S+)',
        re.MULTILINE,
    )
    for m in pattern.finditer(units_text):
        comment_block = m.group(1)
        unit_type     = m.group(2)
        if unit_type and comment_block.strip() and unit_type not in result:
            result[unit_type] = comment_block

    return result


def _reinsert_inter_unit_comments(output: str, inter_comments: dict[str, str]) -> str:
    """
    Re-insert *inter_comments* into *output* immediately before each unit's
    '  - type: UNIT_TYPE' line, scoped to the units: section only.
    """
    if not inter_comments:
        return output

    units_out_match = re.search(r'\nunits\s*:', output)
    if not units_out_match:
        return output

    split_pos     = units_out_match.start()
    prefix        = output[:split_pos]
    units_section = output[split_pos:]

    def _unit_opener_pos(text: str, unit_type: str) -> int:
        m = re.search(
            r'\n  - type: ' + re.escape(unit_type) + r'(?:[ \t]|$|\n|#)',
            text,
        )
        return m.start() if m else -1

    for unit_type, comment_block in inter_comments.items():
        opener_pos = _unit_opener_pos(units_section, unit_type)
        if opener_pos < 0:
            continue

        insert_pos    = opener_pos + 1
        already_start = insert_pos - len(comment_block)
        if already_start >= 0 and units_section[already_start:insert_pos] == comment_block:
            continue

        wrong_pos = units_section.find(comment_block)
        if wrong_pos >= 0:
            units_section = (units_section[:wrong_pos] +
                             units_section[wrong_pos + len(comment_block):])
            opener_pos = _unit_opener_pos(units_section, unit_type)
            if opener_pos < 0:
                continue
            insert_pos = opener_pos + 1

        already_start = insert_pos - len(comment_block)
        if already_start < 0 or units_section[already_start:insert_pos] != comment_block:
            units_section = (units_section[:insert_pos] +
                             comment_block +
                             units_section[insert_pos:])

    return prefix + units_section


# ══════════════════════════════════════════════════════════════════════════════
# Save log
# ══════════════════════════════════════════════════════════════════════════════

def _write_save_log(log_path: Path, raw_text: str, output: str,
                    source_path: Path) -> None:
    """Append a unified diff of raw_text -> output to log_path."""
    import difflib
    from datetime import datetime

    def _visible(line: str) -> str:
        return (
            line.rstrip("\n")
                .replace(" ", "·")
                .replace("\t", "→")
            + "¶"
        )

    def _blank_runs(text: str):
        lines    = text.splitlines()
        runs     = []
        run_len  = 0
        run_start = None
        for i, line in enumerate(lines, start=1):
            if not line.strip():
                if run_len == 0:
                    run_start = i
                run_len += 1
            else:
                if run_len >= 2:
                    runs.append((run_start, run_len))
                run_len   = 0
                run_start = None
        if run_len >= 2:
            runs.append((run_start, run_len))
        return runs

    a = raw_text.lstrip('\ufeff')
    b = output.lstrip('\ufeff')

    diff = list(difflib.unified_diff(
        a.splitlines(keepends=True),
        b.splitlines(keepends=True),
        fromfile=f"{source_path.name} (before)",
        tofile=f"{source_path.name} (after)",
        lineterm="",
    ))

    if not diff:
        return

    visible_diff = list(difflib.unified_diff(
        [_visible(x) for x in a.splitlines(True)],
        [_visible(x) for x in b.splitlines(True)],
        fromfile=f"{source_path.name} (before-visible)",
        tofile=f"{source_path.name} (after-visible)",
        lineterm="",
    ))

    before_blank_runs = _blank_runs(a)
    after_blank_runs  = _blank_runs(b)

    try:
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"\n{'='*72}\n")
            f.write(f"SAVE  2026-06-15T00:00:00\n")  # placeholder replaced below
            f.write(f"VERSION  {ROUNDTRIP_PATCH_VERSION}\n")
            f.write(f"LOG_FORMAT  {SAVE_LOG_FORMAT_VERSION}\n")
            f.write(f"FILE  {source_path}\n")
            f.write(f"{'='*72}\n")
            for line in diff:
                f.write(line + "\n")
            f.write("\n" + "=" * 72 + "\n")
            f.write("VISIBLE WHITESPACE DIFF\n")
            f.write("=" * 72 + "\n")
            for line in visible_diff:
                f.write(line + "\n")
            f.write("\n" + "=" * 72 + "\n")
            f.write("DOUBLE+ BLANK LINE RUNS (BEFORE)\n")
            f.write("=" * 72 + "\n")
            if before_blank_runs:
                for line_no, count in before_blank_runs:
                    f.write(f"line {line_no}: {count} consecutive blank lines\n")
            else:
                f.write("none\n")
            f.write("\n" + "=" * 72 + "\n")
            f.write("DOUBLE+ BLANK LINE RUNS (AFTER)\n")
            f.write("=" * 72 + "\n")
            if after_blank_runs:
                for line_no, count in after_blank_runs:
                    f.write(f"line {line_no}: {count} consecutive blank lines\n")
            else:
                f.write("none\n")
    except Exception:
        pass

    try:
        ts   = datetime.now().isoformat(timespec='seconds')
        text = log_path.read_text(encoding="utf-8")
        text = text.replace("SAVE  2026-06-15T00:00:00", f"SAVE  {ts}", 1)
        log_path.write_text(text, encoding="utf-8")
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════════════════════

def load_roundtrip(path: str | Path) -> CommentedMap:
    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        data = _yaml.load(f) or CommentedMap()
    if not isinstance(data, CommentedMap):
        data = CommentedMap(data or {})
    return data



# ══════════════════════════════════════════════════════════════════════════════
# Fast normal-save path: splice existing edited units only
# ══════════════════════════════════════════════════════════════════════════════

# Conservative canonical order for inserting newly-created scalar keys in unit
# entries. Unknown keys are appended after known keys. This intentionally mirrors
# the editor's unit-table order only for common scalar/stat fields; complex YAML
# fields fall back to the whole-file save path.
_SPLICE_UNIT_KEY_ORDER: tuple[str, ...] = (
    "type", "refNode",
    "race", "rank", "armor",
    "liveAlien", "civilianRecoveryType", "spawnedPersonName", "spawnedSoldier",
    "stats",
    "standHeight", "kneelHeight", "floatHeight",
    "value", "moraleLossWhenKilled", "energyRecovery",
    "intelligence", "aggression", "berserkChance", "sniper", "spotter", "specab",
    "pickUpWeaponsMoreActively", "showFullNameInAlienInventory",
    "isLeeroyJenkins", "livingWeapon",
    "avoidsFire", "canPanic", "canBeMindControlled", "canSurrender",
    "autoSurrender", "capturable", "cosmetic", "ignoredByAI", "vip",
    "waitIfOutsideWeaponRange",
    "spawnUnit", "meleeWeapon", "psiWeapon",
)
_SPLICE_UNIT_KEY_RANK: dict[str, int] = {k: i for i, k in enumerate(_SPLICE_UNIT_KEY_ORDER)}
_SPLICE_STAT_ORDER: tuple[str, ...] = (
    "tu", "stamina", "health", "bravery", "reactions", "firing", "throwing",
    "strength", "psiStrength", "psiSkill", "melee", "mana",
)
_SPLICE_STAT_RANK: dict[str, int] = {k: i for i, k in enumerate(_SPLICE_STAT_ORDER)}

# Keys stored by the table as YAML strings / collections. These are deliberately
# not handled by the first splice fast path; they fall back to save_roundtrip(),
# which already has the raw-block preservation machinery for them.
_SPLICE_COMPLEX_UNIT_KEYS = {
    "builtInWeapons", "builtInWeaponSets", "weightedBuiltInWeaponSets", "tags",
    "aggroSound", "moveSound", "deathSound", "berserkSound", "panicSound",
    "selectUnitSound", "startMovingSound", "selectWeaponSound", "annoyedSound",
}


# Flat table pseudo-fields for ruamel inline comments.  These can be patched
# safely inside a single raw unit entry; they do not require whole-file dump.
_SPLICE_COMMENT_TARGETS = {
    "_comment.type": "type",
    "_comment.race": "race",
    "_comment.rank": "rank",
}


def _splice_line_newline(lines: list[str]) -> str:
    """Return the dominant newline spelling for inserted splice-save lines."""
    for line in lines:
        if line.endswith("\r\n"):
            return "\r\n"
        if line.endswith("\n"):
            return "\n"
    return "\n"


def _splice_is_simple_scalar(value) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _splice_scalar_rhs(value) -> str:
    """Serialize a scalar for use on the right-hand side of one YAML line."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        if value == "":
            from ruamel.yaml.scalarstring import ScalarString
            if isinstance(value,ScalarString):return '""'
            return ""
        # Keep IDs fast, but never serialize a deliberately entered string as
        # a YAML number, boolean, null, timestamp or structural token.
        if re.match(r'^[A-Za-z_][A-Za-z0-9_./+\-]*$', value) and value.lower() not in ('true','false','null'):
            return value
        # Fallback to ruamel for quoted scalars, then extract the RHS.
        wrapper = CommentedMap()
        wrapper["v"] = value
        buf = io.StringIO()
        try:
            fresh = YAML()
            fresh.preserve_quotes = True
            fresh.width = 4096
            fresh.dump(wrapper, buf)
            line = buf.getvalue().strip()
            if line.startswith("v:"):
                return line[2:].strip()
        except Exception:
            pass
        return repr(value)
    return str(value)


def _splice_is_delete_value(value) -> bool:
    from ruamel.yaml.scalarstring import ScalarString
    return value is None or value == "" and not isinstance(value,ScalarString)


def _splice_key_on_line(line: str) -> tuple[int | None, str | None, str]:
    """Return (key_column, key, rhs) for a YAML key line, or (None, None, '')."""
    m = _ENTRY_KEY_LINE_PAT.match(line)
    if not m:
        return None, None, ""
    return _line_key_column(line), m.group(2), m.group(3).strip()


def _splice_find_top_key_line(lines: list[str], key_indent: int, key: str) -> int | None:
    for i, line in enumerate(lines):
        col, k, _rhs = _splice_key_on_line(line)
        if col == key_indent and k == key:
            return i
    return None


def _splice_block_end(lines: list[str], start_idx: int, key_col: int) -> int:
    """Return [start_idx, end) for a key line and any nested children."""
    end = start_idx + 1
    while end < len(lines):
        line = lines[end]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            end += 1
            continue
        col = _line_key_column(line)
        if col is not None and col <= key_col:
            break
        line_indent = len(line) - len(stripped)
        if col is None and line_indent <= key_col:
            break
        end += 1
    return end


def _splice_top_insert_index(lines: list[str], key_indent: int, key: str) -> int:
    """Choose a stable insertion point for a new top-level unit key."""
    target_rank = _SPLICE_UNIT_KEY_RANK.get(key, 10_000)
    first_later: int | None = None
    best_previous_end: int | None = None

    for i, line in enumerate(lines):
        col, k, _rhs = _splice_key_on_line(line)
        if col != key_indent or k is None:
            continue
        rank = _SPLICE_UNIT_KEY_RANK.get(k, 10_000)
        if rank < target_rank:
            best_previous_end = _splice_block_end(lines, i, key_indent)
        elif rank > target_rank and first_later is None:
            first_later = i

    if best_previous_end is not None:
        return best_previous_end
    if first_later is not None:
        return first_later
    return len(lines)


def _splice_replace_scalar_line(line: str, key: str, value) -> str | None:
    """Replace RHS of an existing scalar key line, preserving spacing/comment."""
    newline = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
    body = line[:-len(newline)] if newline else line
    m = re.match(r'^(\s*(?:-[ \t]+)?' + re.escape(key) + r'[ \t]*:[ \t]*)(.*)$', body)
    if not m:
        return None
    rhs = m.group(2)
    comment = ""
    # Preserve normal YAML inline comments. This intentionally handles only the
    # common OpenXcom form: two-space separator before '#'. Complex quoted '#'
    # cases fall back before reaching this path because edited values are simple.
    cm = re.match(r'^(.*?)(\s+#.*)$', rhs)
    if cm:
        comment = cm.group(2)
    return m.group(1) + _splice_scalar_rhs(value) + comment + newline


def _splice_comment_text(unit_node: CommentedMap, target_key: str) -> str:
    """Return edited inline-comment text for target_key from ruamel metadata."""
    try:
        ca = unit_node.ca.items.get(target_key)
        if ca and ca[2]:
            raw = ca[2].value or ""
            return raw.strip().lstrip("#").strip().rstrip("\n")
    except Exception:
        pass
    return ""


def _splice_strip_inline_comment(rhs: str) -> tuple[str, str]:
    """Split a simple RHS into (value_part, comment_part)."""
    # OpenXcom scalar fields edited by the table are simple.  This deliberately
    # mirrors _splice_replace_scalar_line and treats whitespace+# as the inline
    # comment separator.
    m = re.match(r'^(.*?)(\s+#.*)$', rhs)
    if m:
        return m.group(1).rstrip(), m.group(2)
    return rhs.rstrip(), ""


def _splice_patch_inline_comment(
    lines: list[str],
    key_indent: int,
    comment_key: str,
    unit_node: CommentedMap,
) -> tuple[bool, str]:
    """Patch/remove one inline comment such as _comment.race in raw entry text."""
    target_key = _SPLICE_COMMENT_TARGETS.get(comment_key)
    if not target_key:
        return False, f"unsupported comment field {comment_key}"

    idx = _splice_find_top_key_line(lines, key_indent, target_key)
    if idx is None:
        # A comment on a missing field has no raw line to attach to.  Usually
        # the real field edit is present too, and comment patching runs after
        # scalar insertion; if it is still absent, skip harmlessly.
        return True, ""

    col, _k, rhs = _splice_key_on_line(lines[idx])
    if col != key_indent:
        return False, f"comment target {target_key} is not a top-level unit key"

    end = _splice_block_end(lines, idx, key_indent)
    if end > idx + 1 or rhs in ("", "|", ">") or rhs.startswith(("|", ">")):
        return False, f"comment target {target_key} is not a simple scalar line"

    newline = "\r\n" if lines[idx].endswith("\r\n") else "\n" if lines[idx].endswith("\n") else ""
    body = lines[idx][:-len(newline)] if newline else lines[idx]
    m = re.match(r'^(\s*(?:-[ \t]+)?' + re.escape(target_key) + r'[ \t]*:[ \t]*)(.*)$', body)
    if not m:
        return False, f"could not patch comment for {target_key}"

    value_part, _old_comment = _splice_strip_inline_comment(m.group(2))
    comment_text = _splice_comment_text(unit_node, target_key)

    # Match ruamel's common spacing for these editor-created inline comments:
    #   key: value   # comment
    suffix = f"   # {comment_text}" if comment_text else ""
    lines[idx] = m.group(1) + value_part + suffix + newline
    return True, ""


def _splice_patch_top_scalar(
    lines: list[str],
    key_indent: int,
    key: str,
    value,
) -> tuple[bool, str]:
    if not _splice_is_simple_scalar(value):
        return False, f"unsupported non-scalar value for {key}"

    idx = _splice_find_top_key_line(lines, key_indent, key)
    newline = _splice_line_newline(lines)

    if idx is None:
        if _splice_is_delete_value(value):
            return True, ""
        insert_at = _splice_top_insert_index(lines, key_indent, key)
        lines[insert_at:insert_at] = [" " * key_indent + f"{key}: {_splice_scalar_rhs(value)}" + newline]
        return True, ""

    _col, _k, rhs = _splice_key_on_line(lines[idx])
    end = _splice_block_end(lines, idx, key_indent)

    # This first splice implementation only edits scalar lines. A mapping/list
    # value at this key falls back to the whole-file save path.
    if end > idx + 1 or rhs in ("", "|", ">") or rhs.startswith(("|", ">")):
        return False, f"{key} is not a simple scalar line"

    if _splice_is_delete_value(value):
        del lines[idx:end]
        return True, ""

    replacement = _splice_replace_scalar_line(lines[idx], key, value)
    if replacement is None:
        return False, f"could not replace scalar line for {key}"
    lines[idx] = replacement
    return True, ""


def _splice_find_stats_child_line(
    lines: list[str],
    stats_idx: int,
    stats_col: int,
    stat_key: str,
) -> tuple[int | None, int]:
    end = _splice_block_end(lines, stats_idx, stats_col)
    child_indent: int | None = None
    for i in range(stats_idx + 1, end):
        col, k, _rhs = _splice_key_on_line(lines[i])
        if col is None or col <= stats_col:
            continue
        if child_indent is None or col < child_indent:
            child_indent = col
        if k == stat_key:
            return i, col
    return None, (child_indent if child_indent is not None else stats_col + 2)


def _splice_stat_insert_index(
    lines: list[str],
    stats_idx: int,
    stats_col: int,
    child_indent: int,
    stat_key: str,
) -> int:
    target_rank = _SPLICE_STAT_RANK.get(stat_key, 10_000)
    end = _splice_block_end(lines, stats_idx, stats_col)
    best_previous_end: int | None = None
    first_later: int | None = None

    for i in range(stats_idx + 1, end):
        col, k, _rhs = _splice_key_on_line(lines[i])
        if col != child_indent or k is None:
            continue
        rank = _SPLICE_STAT_RANK.get(k, 10_000)
        if rank < target_rank:
            best_previous_end = _splice_block_end(lines, i, child_indent)
        elif rank > target_rank and first_later is None:
            first_later = i

    if best_previous_end is not None:
        return best_previous_end
    if first_later is not None:
        return first_later
    return end


def _splice_build_stats_block_lines(
    stats_map,
    key_indent: int,
    newline: str,
    opener_rhs: str = "",
) -> list[str] | None:
    """Render a full nested stats: block for splice-save.

    This is used when the original entry had stats written as a scalar/alias,
    e.g. ``stats: *SomeStatsAnchor``.  Once the user edits stats.* fields, the
    alias reference has logically become an explicit override, so the splice
    path may replace that single scalar line with a normal nested stats block.
    """
    if not isinstance(stats_map, (dict, CommentedMap)):
        return None

    children: list[tuple[str, object]] = []
    known = [k for k in _SPLICE_STAT_ORDER if k in stats_map]
    unknown = [k for k in stats_map.keys() if k not in _SPLICE_STAT_RANK]

    for key in known + unknown:
        value = stats_map.get(key)
        if _splice_is_delete_value(value):
            continue
        if not _splice_is_simple_scalar(value):
            return None
        children.append((str(key), value))

    if not children:
        return []

    opener_suffix = f" {opener_rhs}" if opener_rhs else ""
    out = [" " * key_indent + "stats:" + opener_suffix + newline]
    child_indent = key_indent + 2
    for key, value in children:
        out.append(" " * child_indent + f"{key}: {_splice_scalar_rhs(value)}" + newline)
    return out


def _splice_patch_stats_scalar(
    lines: list[str],
    key_indent: int,
    stat_key: str,
    value,
    stats_map=None,
) -> tuple[bool, str]:
    if not _splice_is_simple_scalar(value):
        return False, f"unsupported non-scalar stats.{stat_key} value"

    newline = _splice_line_newline(lines)
    stats_idx = _splice_find_top_key_line(lines, key_indent, "stats")

    if stats_idx is None:
        if _splice_is_delete_value(value):
            return True, ""
        insert_at = _splice_top_insert_index(lines, key_indent, "stats")
        lines[insert_at:insert_at] = [
            " " * key_indent + "stats:" + newline,
            " " * (key_indent + 2) + f"{stat_key}: {_splice_scalar_rhs(value)}" + newline,
        ]
        return True, ""

    stats_col, _k, stats_rhs = _splice_key_on_line(lines[stats_idx])
    if stats_col is None:
        return False, "could not locate stats block"

    if stats_rhs:
        # Original raw text uses scalar/alias form, e.g. ``stats: *Foo``.  If
        # ruamel now has a mapping for stats, replacing the scalar line with
        # a full nested stats block is the intended logical edit and avoids a
        # full-file fallback for alias-backed units.
        opener_rhs = ""
        stripped_stats_rhs = (stats_rhs or "").strip()
        if stripped_stats_rhs.startswith("&"):
            # Preserve anchor declarations on mapping openers such as:
            #   stats: &SECTION_TRUCK_TURRET_STATS
            # When stats.* fields are edited, the nested mapping body changes,
            # but the anchor declaration itself must remain so any unedited
            # aliases elsewhere in the file still resolve correctly.  Alias
            # references (stats: *Foo) are deliberately not preserved here; an
            # edit to an alias-backed unit becomes an explicit per-unit override.
            opener_rhs = stripped_stats_rhs
        block_lines = _splice_build_stats_block_lines(
            stats_map, key_indent, newline, opener_rhs=opener_rhs
        )
        if block_lines is None:
            return False, "stats is not a nested mapping"
        end = _splice_block_end(lines, stats_idx, stats_col)
        if block_lines:
            lines[stats_idx:end] = block_lines
        else:
            del lines[stats_idx:end]
        return True, ""

    child_idx, child_indent = _splice_find_stats_child_line(lines, stats_idx, stats_col, stat_key)

    if child_idx is None:
        if _splice_is_delete_value(value):
            return True, ""
        insert_at = _splice_stat_insert_index(lines, stats_idx, stats_col, child_indent, stat_key)
        lines[insert_at:insert_at] = [
            " " * child_indent + f"{stat_key}: {_splice_scalar_rhs(value)}" + newline,
        ]
        return True, ""

    _col, _k, rhs = _splice_key_on_line(lines[child_idx])
    end = _splice_block_end(lines, child_idx, child_indent)
    if end > child_idx + 1 or rhs in ("", "|", ">") or rhs.startswith(("|", ">")):
        return False, f"stats.{stat_key} is not a simple scalar line"

    if _splice_is_delete_value(value):
        del lines[child_idx:end]
        # If stats now has no non-comment child keys, remove the empty parent.
        stats_end = _splice_block_end(lines, stats_idx, stats_col)
        has_child = False
        for i in range(stats_idx + 1, stats_end):
            col, _k, _rhs = _splice_key_on_line(lines[i])
            if col is not None and col > stats_col:
                has_child = True
                break
        if not has_child:
            del lines[stats_idx:stats_end]
        return True, ""

    replacement = _splice_replace_scalar_line(lines[child_idx], stat_key, value)
    if replacement is None:
        return False, f"could not replace stats.{stat_key} line"
    lines[child_idx] = replacement
    return True, ""


def _splice_patch_unit_entry_lines(
    entry_lines: list[str],
    unit_node: CommentedMap,
    edited_keys: set[str],
    key_indent: int,
) -> tuple[list[str] | None, str]:
    """Patch one raw unit entry in-place for simple scalar/stat/comment edits."""
    lines = list(entry_lines)

    # Apply real value edits first so inserted scalar keys exist before their
    # pseudo comment fields are attached.  For example, rank may be inserted and
    # _comment.rank applied in the same save operation.
    value_keys = sorted(k for k in edited_keys if k and not k.startswith("_comment."))
    comment_keys = sorted(k for k in edited_keys if k and k.startswith("_comment."))

    for key in value_keys:
        if key == "type":
            return None, "type/id edits require whole-file save"
        if key in _SPLICE_COMPLEX_UNIT_KEYS:
            return None, f"complex YAML field {key} requires whole-file save"
        if "." in key and not key.startswith("stats."):
            return None, f"nested field {key} is not supported by splice save"

        if key.startswith("stats."):
            stat_key = key[6:]
            stats = unit_node.get("stats", {}) or {}
            value = stats.get(stat_key) if isinstance(stats, (dict, CommentedMap)) else None
            ok, reason = _splice_patch_stats_scalar(lines, key_indent, stat_key, value, stats)
        else:
            value = unit_node.get(key)
            ok, reason = _splice_patch_top_scalar(lines, key_indent, key, value)

        if not ok:
            return None, reason

    for key in comment_keys:
        if key not in _SPLICE_COMMENT_TARGETS:
            return None, f"comment field {key} requires whole-file save"
        ok, reason = _splice_patch_inline_comment(lines, key_indent, key, unit_node)
        if not ok:
            return None, reason

    return lines, ""


def _write_splice_save_log(
    log_path: Path,
    source_path: Path,
    replacement_records: list[tuple[int, int, list[str], str, list[str]]],
) -> None:
    """Append a small entry-local diff for splice saves.

    The splice path cannot change bytes outside the replaced entry ranges, so
    a full-file difflib pass is unnecessary and very expensive on XPiratez-size
    rulesets.  This preserves useful diagnostics while keeping normal saves
    fast.
    """
    import difflib
    from datetime import datetime

    chunks: list[str] = []
    for _start, _end, new_lines, unit_type, old_lines in replacement_records:
        if old_lines == new_lines:
            continue
        diff = list(difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"{source_path.name}::{unit_type} (before)",
            tofile=f"{source_path.name}::{unit_type} (after)",
            lineterm="",
        ))
        if diff:
            chunks.extend(diff)
            if chunks and chunks[-1] != "\n":
                chunks.append("\n")

    if not chunks:
        return

    header = (
        "\n" + "=" * 80 + "\n"
        f"{datetime.now().isoformat(timespec='seconds')}  {source_path}  [splice-save]  VERSION {ROUNDTRIP_PATCH_VERSION}  LOG_FORMAT {SAVE_LOG_FORMAT_VERSION}\n"
        + "=" * 80 + "\n"
    )
    try:
        with log_path.open("a", encoding="utf-8") as f:
            f.write(header)
            for line in chunks:
                f.write(line)
                if not line.endswith("\n"):
                    f.write("\n")
    except Exception:
        pass


def try_save_units_splice(
    root,
    path: str | Path,
    raw_text: str = "",
    dirty_row_map: dict[str, set[str]] | None = None,
    entry_index: dict | None = None,
) -> tuple[bool, int, float, str, str, dict]:
    """Fast-path normal save for existing unit scalar/stat edits.

    This deliberately does not replace save_roundtrip().  It only handles a
    conservative subset where raw entry boundaries are known and every edited
    key can be represented by changing/inserting/removing one scalar line.  Any
    unsupported case returns ok=False with a reason so the caller can fall back
    to the whole-file round-trip saver.

    Returns (ok, bytes_written, elapsed_seconds, output_text, reason, report).
    report is a small dict of splice-stage timings/counts for diagnostics.
    """
    t0 = time.perf_counter()
    p = Path(path)

    dirty_unit_count = len(dirty_row_map or {})
    dirty_key_count = sum(len(v or set()) for v in (dirty_row_map or {}).values())
    report = {
        "mode": "splice",
        "dirty_units": dirty_unit_count,
        "dirty_keys": dirty_key_count,
        "patched_units": 0,
        "precheck_ms": 0.0,
        "split_ms": 0.0,
        "patch_ms": 0.0,
        "join_ms": 0.0,
        "diff_log_ms": 0.0,
        "write_ms": 0.0,
        "stat_ms": 0.0,
        "total_ms": 0.0,
    }

    def _fail(reason: str) -> tuple[bool, int, float, str, str, dict]:
        elapsed = time.perf_counter() - t0
        report["mode"] = "fallback"
        report["fallback_reason"] = reason
        report["total_ms"] = elapsed * 1000.0
        return False, 0, elapsed, raw_text, reason, report

    precheck_t0 = time.perf_counter()
    if not raw_text:
        return _fail("missing raw_text")
    if not dirty_row_map:
        return _fail("no dirty unit map")
    if entry_index is None or "units" not in entry_index:
        return _fail("missing units entry index")

    units = root.get("units", [])
    if not isinstance(units, (list, CommentedSeq)):
        return _fail("document has no units list")

    si = entry_index.get("units")
    if si is None:
        return _fail("missing units section index")
    report["precheck_ms"] = (time.perf_counter() - precheck_t0) * 1000.0

    split_t0 = time.perf_counter()
    all_lines = raw_text.splitlines(keepends=True)
    report["split_ms"] = (time.perf_counter() - split_t0) * 1000.0

    patch_t0 = time.perf_counter()
    replacements: list[tuple[int, int, list[str], str, list[str]]] = []
    patched_count = 0

    for unit_type, edited_keys in dirty_row_map.items():
        if not unit_type or not edited_keys:
            continue
        edited_keys = set(edited_keys)

        records = si.by_type.get(unit_type, [])
        if len(records) != 1:
            return _fail(f"unit {unit_type} has {len(records)} indexed entries")
        record = records[0]

        if record.opener_line < 0 or record.last_content_line >= len(all_lines):
            return _fail(f"unit {unit_type} index range is out of bounds")

        matching_nodes = [
            u for u in units
            if isinstance(u, CommentedMap) and u.get("type") == unit_type
        ]
        if len(matching_nodes) != 1:
            return _fail(f"unit {unit_type} has {len(matching_nodes)} ruamel nodes")
        unit_node = matching_nodes[0]

        entry_lines = all_lines[record.opener_line:record.last_content_line + 1]
        patched_lines, reason = _splice_patch_unit_entry_lines(
            entry_lines, unit_node, edited_keys, record.key_indent
        )
        if patched_lines is None:
            return _fail(f"unit {unit_type}: {reason}")

        replacements.append((
            record.opener_line,
            record.last_content_line + 1,
            patched_lines,
            unit_type,
            entry_lines,
        ))
        patched_count += 1

    if not replacements:
        return _fail("no spliceable unit edits")
    report["patch_ms"] = (time.perf_counter() - patch_t0) * 1000.0
    report["patched_units"] = patched_count

    join_t0 = time.perf_counter()
    output_lines = list(all_lines)
    for start, end, replacement, _unit_type, _old_lines in sorted(replacements, key=lambda x: x[0], reverse=True):
        output_lines[start:end] = replacement
    output = "".join(output_lines)
    report["join_ms"] = (time.perf_counter() - join_t0) * 1000.0

    # Preserve diagnostic behavior, but only diff the replaced entry ranges.
    # A full-file difflib pass on XPiratez-size files can cost several seconds
    # even though splice-save cannot alter bytes outside these ranges.
    diff_t0 = time.perf_counter()
    _write_splice_save_log(p.parent / ".ruleset_editor_save.log", p, replacements)
    report["diff_log_ms"] = (time.perf_counter() - diff_t0) * 1000.0

    write_t0 = time.perf_counter()
    p.write_text(output, encoding="utf-8")
    report["write_ms"] = (time.perf_counter() - write_t0) * 1000.0

    stat_t0 = time.perf_counter()
    bytes_written = p.stat().st_size
    report["stat_ms"] = (time.perf_counter() - stat_t0) * 1000.0

    elapsed = time.perf_counter() - t0
    report["total_ms"] = elapsed * 1000.0
    return True, bytes_written, elapsed, output, f"spliced {patched_count} unit(s)", report

def save_roundtrip(
    root,
    path: str | Path,
    raw_text: str = "",
    dirty_row_map: dict[str, set[str]] | None = None,
    entry_index: dict | None = None,
) -> tuple[int, float, str]:
    """
    Write *root* to *path*, preserving block-sequence fields that ruamel
    corrupts on round-trip, and restoring inter-unit comments ruamel drops.

    Parameters
    ----------
    root          : CommentedMap — the ruamel document root
    path          : destination file path
    raw_text      : original UTF-8 text of this file (including BOM if present)
                    for raw-block extraction.  Pass '' to skip raw preservation.
    dirty_row_map : dict mapping unit_type -> set of edited flat keys.
                    Used to decide raw block vs fresh serialization per field.
                    If None, all preserve-fields are treated as unedited.
    entry_index   : dict[str, SectionIndex] as returned by build_entry_index().
                    When provided, field lookups use the indexed path (O(entry_size))
                    instead of full section scans (O(section_size)).

    Returns
    -------
    (bytes_written, elapsed_seconds, output_text)
    """
    p = Path(path)

    # Optional timing profile. Set RULESET_EDITOR_PROFILE_SAVE=1 to append a
    # per-file phase breakdown to .ruleset_editor_perf.log next to the saved
    # ruleset. This stays disabled by default so normal saves are unaffected.
    profile_enabled = bool(os.environ.get("RULESET_EDITOR_PROFILE_SAVE"))
    profile_start = time.perf_counter()
    profile_last = profile_start
    profile_steps: list[tuple[str, float, float]] = []

    def _profile_mark(name: str) -> None:
        nonlocal profile_last
        if not profile_enabled:
            return
        now = time.perf_counter()
        profile_steps.append((name, now - profile_last, now - profile_start))
        profile_last = now

    # Pre-split lines once for all indexed lookups in this save call.
    _lines: list[str] = raw_text.splitlines(keepends=True) if raw_text else []

    # ── 1. Capture inter-unit comments from raw_text BEFORE any mutation ──────
    inter_comments = _find_inter_unit_comments(raw_text) if raw_text else {}
    _profile_mark("capture_inter_comments")

    # ── 1a. Capture anchor/alias trailing-comment lines BEFORE any mutation ───
    anchor_comment_lines = _find_anchor_comment_lines(raw_text) if raw_text else {}
    _profile_mark("capture_anchor_comments")

    # ── 1b. Capture verbatim sections (extraSprites etc.) BEFORE any mutation ─
    verbatim_sections: dict[str, str] = {}
    if raw_text:
        for section_name in _PRESERVE_SECTIONS_VERBATIM:
            if section_name not in root:
                continue
            raw_section = _extract_top_level_section_raw(raw_text, section_name)
            if raw_section is not None:
                verbatim_sections[section_name] = raw_section
    _profile_mark("capture_verbatim_sections")

    # ── 1c. Capture generic cosmetic-reformat candidates BEFORE mutation ──────
    reformat_candidates = _detect_reformat_candidates(raw_text) if raw_text else []
    _profile_mark(f"detect_reformats[{len(reformat_candidates)}]")

    # ── 1d. Capture blank separators after block scalars BEFORE mutation ─────
    blockscalar_separator_records = (
        _find_blockscalar_separator_records(raw_text) if raw_text else []
    )
    _profile_mark(f"capture_blockscalar_separators[{len(blockscalar_separator_records)}]")

    # ── 1e. Capture duplicate-key raw blocks BEFORE mutation ─────────────────
    duplicate_key_records = _find_duplicate_key_blocks(raw_text) if raw_text else []
    _profile_mark(f"capture_duplicate_keys[{len(duplicate_key_records)}]")

    # Placeholder strings must be unique per field occurrence, not per Python
    # object id.  YAML anchors/aliases can make multiple fields share the same
    # CommentedSeq object, and id(field_val)-based placeholders then collide
    # and expand aliases into the wrong raw block.
    preserve_placeholder_counter = 0

    def _new_preserve_placeholder(field_name: str) -> str:
        nonlocal preserve_placeholder_counter
        preserve_placeholder_counter += 1
        return f"__PRESERVE_{field_name}_{preserve_placeholder_counter:08x}__"

    # ── 2a. Preserve scripts: blocks in armors: ───────────────────────────────
    armors_preserved: list[tuple[str, str, str, object]] = []
    armors = root.get("armors", [])

    if isinstance(armors, (list, CommentedSeq)) and raw_text:
        for armor_node in armors:
            if not isinstance(armor_node, CommentedMap):
                continue
            for field in _PRESERVE_FIELDS_ARMORS:
                if field not in armor_node:
                    continue
                field_val = armor_node[field]
                if not isinstance(field_val, (dict, CommentedMap)):
                    continue
                raw_block = _extract_field_raw(raw_text, armor_node, field, section="armors",
                                               entry_index=entry_index, lines=_lines)
                if raw_block is None:
                    continue

                # scripts: blocks are often the final field of an armor entry,
                # and their last child is frequently a literal ``code: |``
                # body.  _extract_field_raw intentionally strips trailing
                # blank lines from the raw field block, so we must restore the
                # exact blank separator count here just as units preserve-fields
                # do below.  Without this, a force-save drops the blank line
                # between the script body and the next armor entry / top-level
                # section.
                blank_count = _count_blank_after_field(
                    raw_text, armor_node, field, section="armors",
                    entry_index=entry_index, lines=_lines,
                )

                placeholder = _new_preserve_placeholder(field)
                replacement = raw_block.rstrip("\n") + ("\n" * (blank_count + 1))
                armors_preserved.append((field, placeholder, replacement, field_val))
                armor_node[field] = placeholder
    _profile_mark(f"preserve_armors[{len(armors_preserved)}]")

    # ── 2. Build placeholder table ────────────────────────────────────────────
    preserved: list[tuple[str, str, str, object]] = []
    units = root.get("units", [])

    if isinstance(units, (list, CommentedSeq)):
        for unit_node in units:
            if not isinstance(unit_node, CommentedMap):
                continue

            unit_type   = unit_node.get("type", "")
            edited_keys: set[str] = set()
            if dirty_row_map and unit_type:
                edited_keys = dirty_row_map.get(unit_type, set())

            for field in _PRESERVE_FIELDS:
                if field not in unit_node:
                    continue
                field_val = unit_node[field]

                if isinstance(field_val, (list, CommentedSeq)) and len(field_val) == 0:
                    continue
                if not isinstance(field_val, (list, CommentedSeq)):
                    continue

                unit_keys     = list(unit_node.keys())
                is_last_field = bool(unit_keys) and unit_keys[-1] == field

                if is_last_field and raw_text:
                    blank_count = _count_blank_after_field(
                        raw_text, unit_node, field,
                        entry_index=entry_index, lines=_lines,
                    )
                else:
                    blank_count = 0

                placeholder = _new_preserve_placeholder(field)

                raw_block: str | None = None
                if raw_text and field not in edited_keys:
                    raw_block = _extract_field_raw(raw_text, unit_node, field,
                                                   entry_index=entry_index, lines=_lines)

                if raw_block is not None:
                    replacement = raw_block.rstrip("\n") + ("\n" * (blank_count + 1))
                else:
                    key_indent = (
                        _get_key_indent(raw_text, unit_node, field,
                                        entry_index=entry_index, lines=_lines)
                        if raw_text else 4
                    )
                    replacement = _serialize_seq_fresh(field, field_val, key_indent)
                    if replacement:
                        replacement = replacement.rstrip("\n") + ("\n" * (blank_count + 1))
                    # Last resort: raw extraction ignoring edited_keys.
                    # Handles CommentedSeq nodes with comment metadata that
                    # ruamel cannot dump in isolation.
                    if not replacement.strip() and raw_text:
                        raw_block = _extract_field_raw(raw_text, unit_node, field,
                                                       entry_index=entry_index, lines=_lines)
                        if raw_block:
                            replacement = raw_block.rstrip("\n") + ("\n" * (blank_count + 1))

                if not replacement.strip():
                    continue

                preserved.append((field, placeholder, replacement, field_val))
                unit_node[field] = placeholder
    _profile_mark(f"preserve_units[{len(preserved)}]")

    # ── 3. Dump via ruamel ────────────────────────────────────────────────────
    t0  = time.perf_counter()
    buf = io.StringIO()
    _yaml.dump(root, buf)
    elapsed = time.perf_counter() - t0
    output  = buf.getvalue()
    _profile_mark("ruamel_dump")

    # ── 4a. Splice preserved armors field blocks back in ─────────────────────
    for field, placeholder, replacement, _orig in armors_preserved:
        pat = re.compile(
            r"^[^\S\n]*" + re.escape(field) + r":[^\n]*" + re.escape(placeholder) + r"[^\n]*\n",
            re.MULTILINE,
        )
        output = pat.sub(replacement, output)
    _profile_mark("splice_armors")

    # ── 4. Splice preserved field blocks back in ──────────────────────────────
    for field, placeholder, replacement, _orig in preserved:
        pat = re.compile(
            r"^[^\S\n]*" + re.escape(field) + r":[^\n]*" + re.escape(placeholder) + r"[^\n]*\n",
            re.MULTILINE,
        )
        output = pat.sub(replacement, output)
    _profile_mark("splice_units")

    # ── 5a. Restore original values into armor nodes (cleanup) ───────────────
    if isinstance(armors, (list, CommentedSeq)):
        for armor_node in armors:
            if not isinstance(armor_node, CommentedMap):
                continue
            for field, placeholder, _replacement, orig_val in armors_preserved:
                if armor_node.get(field) == placeholder:
                    armor_node[field] = orig_val

    # ── 5. Restore original values into nodes (cleanup) ──────────────────────
    if isinstance(units, (list, CommentedSeq)):
        for unit_node in units:
            if not isinstance(unit_node, CommentedMap):
                continue
            for field, placeholder, _replacement, orig_val in preserved:
                if unit_node.get(field) == placeholder:
                    unit_node[field] = orig_val

    # ── 6. Re-insert inter-unit comments dropped by ruamel ───────────────────
    output = _reinsert_inter_unit_comments(output, inter_comments)
    _profile_mark("restore_inter_comments")

    # ── 6b. Re-insert anchor declarations dropped by ruamel ──────────────────
    if raw_text:
        output = _reinsert_dropped_anchors(raw_text, output)
    _profile_mark("restore_dropped_anchors")

    # ── 6b2. Restore single-line form of anchor/alias trailing comments ──────
    output = _reinsert_anchor_comments(output, anchor_comment_lines)
    _profile_mark("restore_anchor_comments")

    # ── 6b3. Restore verified-equivalent cosmetic reformats ──────────────────
    output = _restore_verified_reformats(output, reformat_candidates, raw_text)
    _profile_mark("restore_reformats")

    # ── 6b3b. Restore anchors/list layout missed by ambiguous locators ──────
    if raw_text:
        output = _restore_anchored_collection_openers(raw_text, output)
        output = _restore_dash_only_collection_layouts(raw_text, output)
    _profile_mark("restore_collection_anchor_layout_postpass")

    # ── 6b4. Restore blank separators after block scalars ───────────────────
    output = _restore_blockscalar_separator_blanks(
        output, blockscalar_separator_records
    )
    _profile_mark("restore_blockscalar_separator_blanks")

    # ── 6c. Replace verbatim-preserved sections with original raw text ────────
    for section_name, raw_section in verbatim_sections.items():
        output = _replace_top_level_section(output, section_name, raw_section)
    _profile_mark("replace_verbatim_sections")

    # ── 6d. Reinsert duplicate-key raw blocks for disposable test saves ──────
    output = _restore_duplicate_key_blocks(output, duplicate_key_records)
    _profile_mark("restore_duplicate_key_blocks")

    # ── 7. Preserve UTF-8 BOM if the original file had one ───────────────────
    if raw_text.startswith('\ufeff') and not output.startswith('\ufeff'):
        output = '\ufeff' + output

    # ── 7b. Preserve absence of a trailing newline ────────────────────────────
    if raw_text and not raw_text.endswith('\n') and output.endswith('\n'):
        output = output[:-1]

    # ── 7c. Preserve leading blank lines before first section ─────────────────
    # ruamel never emits a leading blank line. If the original file had one
    # (after optional BOM), restore it.
    if raw_text:
        raw_body = raw_text.lstrip('\ufeff')
        out_body = output.lstrip('\ufeff')
        leading  = len(raw_body) - len(raw_body.lstrip('\n'))
        if leading and not out_body.startswith('\n'):
            bom    = output[:len(output) - len(out_body)]
            output = bom + ('\n' * leading) + out_body

    # ── 8. Write save log ─────────────────────────────────────────────────────
    if raw_text:
        _write_save_log(p.parent / ".ruleset_editor_save.log", raw_text, output, p)
    _profile_mark("write_save_log")

    # ── 9. Write to disk ──────────────────────────────────────────────────────
    p.write_text(output, encoding="utf-8")
    bytes_written = p.stat().st_size
    _profile_mark("write_file")

    if profile_enabled:
        try:
            total = time.perf_counter() - profile_start
            with (p.parent / ".ruleset_editor_perf.log").open("a", encoding="utf-8") as f:
                f.write(f"\n{'='*72}\n")
                f.write(f"SAVE_PROFILE {ROUNDTRIP_PATCH_VERSION} {SAVE_LOG_FORMAT_VERSION}  {p}\n")
                f.write(f"total={total*1000:.1f}ms  bytes={bytes_written}\n")
                for name, delta, cumulative in profile_steps:
                    f.write(f"{name:40s} {delta*1000:9.1f}ms  cum={cumulative*1000:9.1f}ms\n")
        except Exception:
            pass

    return bytes_written, elapsed, output
