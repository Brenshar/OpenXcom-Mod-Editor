from __future__ import annotations

from ..performance import timed_action

from dataclasses import dataclass
import html
from pathlib import Path
from typing import Iterable, Mapping
import os
import re
import shutil
import subprocess
from urllib.parse import parse_qs, quote, urlparse

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import QWidget


PROVENANCE_LEGEND_VERSION = "1.18.0_yaml_presentation"

# Provenance-only colours.  None of these exact values are reused by the YAML,
# AlienRaces, or Visual Details semantic colours (keys, resolved values,
# refNode, comments, anchors, filenames, indexes, warnings, or body text).
PROVENANCE_COLOR_HEXES: tuple[str, ...] = (
    # Maximal-contrast position order.  The first dozen colours are deliberately
    # spread around the hue wheel because most visible legends use far fewer
    # than the full palette capacity.
    "#FCD000",  # bright yellow
    "#40C4FC",  # bright cyan
    "#6C8CFF",  # royal blue
    "#FF9F1C",  # orange
    "#52C788",  # emerald
    "#C36BFF",  # violet
    "#D0E460",  # yellow-green
    "#2EC4B6",  # teal
    "#B07CFF",  # lavender
    "#F0C448",  # amber
    "#4EA8DE",  # sky blue
    "#00F5D4",  # aqua
    "#D9903D",  # copper
    "#A0E084",  # light green
    "#7C83FD",  # indigo
    "#E7C84B",  # gold
    "#64D8A6",  # mint
    "#9B7EDE",  # purple
    "#79B7ED",  # ice blue
    "#C5BD68",  # khaki
    "#5DA3A3",  # muted teal
    "#ADB6F3",  # periwinkle
    "#E8B874",  # sand
    "#A9D8CA",  # pale sea green
    # Last resorts only, after the non-red palette is exhausted.
    "#FC7878",  # coral red
    "#E56B4E",  # burnt coral
    "#FF8FA3",  # pink
    "#E05D9D",  # rose
    "#FF4D6D",  # crimson
    "#F72585",  # magenta
)
PROVENANCE_QCOLORS: tuple[QColor, ...] = tuple(
    QColor(value) for value in PROVENANCE_COLOR_HEXES
)

# Keep accidental future collisions visible during development rather than
# silently making a provenance colour indistinguishable from semantic markup.
_RESERVED_SEMANTIC_HEXES = {
    "#64dc64",  # normal YAML/AlienRaces key
    "#788c78",  # comment
    "#dcb464",  # anchor
    "#8ca0c8",  # inherited
    "#d25a5a",  # refNode
    "#ff87d2",  # resolved result
    "#89b4fa",  # STR_ token
    "#a6e3a1",  # filename/path
    "#fab387",  # numeric/index token
    "#cdd6f4",  # body/default text
    "#f5c2e7",  # unsourced details key fallback
}
assert not ({value.lower() for value in PROVENANCE_COLOR_HEXES} & _RESERVED_SEMANTIC_HEXES)


@dataclass(frozen=True)
class LegendSource:
    path: str
    file_name: str
    mod_id: str = ""
    mod_name: str = ""
    order: int = 0

    @property
    def mod_label(self) -> str:
        return str(self.mod_id or self.mod_name or "Unknown mod").strip()

    @property
    def compact_file_name(self) -> str:
        return str(self.file_name or Path(self.path).name or "Unknown source").strip()


@dataclass(frozen=True)
class SourceHunk:
    path: str
    start_line: int
    end_line: int

    def normalized(self) -> "SourceHunk":
        start = max(0, int(self.start_line))
        end = max(start, int(self.end_line))
        return SourceHunk(str(self.path or ""), start, end)


def source_hunk_tooltip(hunk: SourceHunk) -> str:
    normalized = hunk.normalized()
    start = normalized.start_line + 1
    end = normalized.end_line + 1
    file_name = Path(normalized.path).name or normalized.path
    location = f"Line {start}" if start == end else f"Lines {start}–{end}"
    return f"{file_name} — {location}"


def source_hunk_href(hunk: SourceHunk) -> str:
    normalized = hunk.normalized()
    return (
        "sourcehunk://open?path=" + quote(normalized.path, safe="")
        + f"&start={normalized.start_line}&end={normalized.end_line}"
    )


def source_hunk_from_href(href: str) -> SourceHunk | None:
    try:
        parsed = urlparse(str(href or ""))
        if parsed.scheme != "sourcehunk":
            return None
        query = parse_qs(parsed.query)
        path = (query.get("path") or [""])[0]
        start = int((query.get("start") or ["0"])[0])
        end = int((query.get("end") or [str(start)])[0])
        if not path:
            return None
        return SourceHunk(path, start, end).normalized()
    except Exception:
        return None


def source_hunk_tooltip_from_href(href: str) -> str:
    hunk = source_hunk_from_href(href)
    return source_hunk_tooltip(hunk) if hunk is not None else ""


def _launch_exact_line(path: Path, line: int) -> bool:
    """Open *path* in a known external editor at a 1-based line."""
    line = max(1, int(line))
    candidates: list[tuple[str | None, list[str]]] = [
        (shutil.which("code"), ["-g", f"{path}:{line}:1"]),
        (shutil.which("codium"), ["-g", f"{path}:{line}:1"]),
        (shutil.which("subl"), [f"{path}:{line}"]),
        (shutil.which("notepad++"), [f"-n{line}", str(path)]),
    ]
    if os.name == "nt":
        common = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Microsoft VS Code/bin/code.cmd",
            Path(os.environ.get("ProgramFiles", "")) / "Notepad++/notepad++.exe",
            Path(os.environ.get("ProgramFiles(x86)", "")) / "Notepad++/notepad++.exe",
        ]
        for exe in common:
            if exe.is_file():
                if "code" in exe.name.lower():
                    candidates.append((str(exe), ["-g", f"{path}:{line}:1"]))
                else:
                    candidates.append((str(exe), [f"-n{line}", str(path)]))
    for executable, args in candidates:
        if not executable:
            continue
        try:
            options = {}
            if os.name == "nt":
                # VS Code's command shim must not leave a console attached to
                # pythonw. Prefer the native GUI executable when available.
                shim = Path(executable)
                if shim.suffix.lower() in {".cmd", ".bat"}:
                    names = {"code": "Code.exe", "codium": "VSCodium.exe"}
                    native = shim.parent.parent / names.get(shim.stem.lower(), "")
                    if native.is_file():
                        executable = str(native)
                options["creationflags"] = subprocess.CREATE_NO_WINDOW
                if Path(executable).suffix.lower() in {".cmd", ".bat"}:
                    startup = subprocess.STARTUPINFO()
                    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    startup.wShowWindow = subprocess.SW_HIDE
                    options["startupinfo"] = startup
            subprocess.Popen([executable, *args], close_fds=True, **options)
            return True
        except Exception:
            continue
    return False


@timed_action('source_open')
def open_source_hunk(hunk: SourceHunk, parent: QWidget | None = None) -> bool:
    """Open the real source file externally at the exact first hunk line.

    Editors that support line navigation are auto-detected.  If none is found,
    the operating-system file association is used as a general-file fallback.
    """
    normalized = hunk.normalized()
    path = Path(normalized.path)
    if not path.is_file():
        return False
    if _launch_exact_line(path, normalized.start_line + 1):
        return True
    return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))

def open_source_hunk_link(href: str, parent: QWidget | None = None) -> bool:
    hunk = source_hunk_from_href(href)
    return bool(hunk is not None and open_source_hunk(hunk, parent))


_SOURCE_FILE_LINES_CACHE: dict[str, tuple[int, int, list[str]]] = {}


def _source_file_lines(path: str) -> list[str]:
    """Read one source file with file-state-aware caching for panel refreshes."""
    source = Path(str(path or ""))
    if not source.is_file():
        return []
    try:
        stat = source.stat()
        key = str(source)
        stamp = int(stat.st_mtime_ns)
        size = int(stat.st_size)
        cached = _SOURCE_FILE_LINES_CACHE.get(key)
        if cached is not None and cached[0] == stamp and cached[1] == size:
            return cached[2]
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        _SOURCE_FILE_LINES_CACHE[key] = (stamp, size, lines)
        return lines
    except Exception:
        return []


def _strip_yaml_scalar(value: str) -> str:
    raw = str(value or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
        raw = raw[1:-1]
    return raw.strip()


def _section_span(lines: list[str], section: str) -> tuple[int, int] | None:
    if not section:
        return (0, len(lines))
    start = -1
    header_re = re.compile(rf"^{re.escape(section)}\s*:\s*(?:#.*)?$")
    top_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\s*:")
    for i, line in enumerate(lines):
        if header_re.match(line.lstrip("\ufeff").rstrip()):
            start = i
            break
    if start < 0:
        return None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if top_re.match(lines[i].lstrip("\ufeff")):
            end = i
            break
    return start, end


def _entry_span(lines: list[str], section_span: tuple[int, int], entry_id: str) -> tuple[int, int] | None:
    """Locate a direct list entry robustly across normal indentation styles.

    Earlier code assumed every top-level ruleset entry began with exactly two
    spaces followed by ``-``.  Real mod files can use different indentation or
    tabs, which made Unit/AlienRaces/Spawn Loc. links appear only sporadically.
    The direct-entry indent is now inferred as the shallowest list indent under
    the section header, while nested lists are ignored.
    """
    start, end = section_span
    if not entry_id:
        return section_span
    wanted = _strip_yaml_scalar(entry_id)
    if not wanted or start >= len(lines):
        return None

    def indent_width(text: str) -> int:
        prefix = text[:len(text) - len(text.lstrip(" \t"))]
        return len(prefix.expandtabs(2))

    section_indent = indent_width(lines[start])
    dash_rows: list[tuple[int, int]] = []
    for i in range(start + 1, min(end, len(lines))):
        match = re.match(r"^(\s*)-\s*(?:$|[^#])", lines[i])
        if not match:
            continue
        indent = len(match.group(1).expandtabs(2))
        if indent > section_indent:
            dash_rows.append((i, indent))
    if not dash_rows:
        return None

    entry_indent = min(indent for _row, indent in dash_rows)
    entry_starts = [row for row, indent in dash_rows if indent == entry_indent]
    identity_re = re.compile(
        r"^\s*(?:-\s*)?(?:type|id|name)\s*:\s*(.*?)\s*(?:#.*)?$"
    )
    for pos, entry_start in enumerate(entry_starts):
        entry_end = entry_starts[pos + 1] if pos + 1 < len(entry_starts) else end
        identities: list[str] = []
        for line in lines[entry_start:entry_end]:
            match = identity_re.match(line)
            if match:
                value = _strip_yaml_scalar(match.group(1))
                if value:
                    identities.append(value)
        if wanted not in identities:
            continue
        last = min(entry_end, len(lines)) - 1
        while last > entry_start and not lines[last].strip():
            last -= 1
        return entry_start, last + 1
    return None


def find_source_entry_hunk(path: str, *, section: str = "", entry_id: str = "") -> SourceHunk | None:
    """Return the exact entry block, or the file-local partial hunk for overlays."""
    source = Path(str(path or ""))
    if not source.is_file() or not str(entry_id or "").strip():
        return None
    lines = _source_file_lines(str(source))
    if not lines:
        return None
    span = _section_span(lines, str(section or ""))
    if span is None:
        return None
    entry_span = _entry_span(lines, span, str(entry_id or ""))
    if entry_span is None:
        return None
    start, end_exclusive = entry_span
    return SourceHunk(str(source), start, max(start, end_exclusive - 1))


def find_source_hunk(
        path: str, key: str, *, value_hint: str = "", section: str = "", entry_id: str = ""
) -> SourceHunk | None:
    """Locate a YAML key line/block without guessing among ambiguous matches."""
    source = Path(str(path or ""))
    if not source.is_file() or not str(key or "").strip():
        return None
    lines = _source_file_lines(str(source))
    if not lines:
        return None
    span = _section_span(lines, str(section or ""))
    if span is None:
        return None
    entry_span = _entry_span(lines, span, str(entry_id or ""))
    search_start, search_end = entry_span or span
    key_text = str(key).strip().split(".")[-1]
    key_re = re.compile(rf"^(\s*)(?:-\s*)?{re.escape(key_text)}\s*:(.*)$")
    hint = _strip_yaml_scalar(str(value_hint or "").split(" -> ", 1)[0].split(" - fileSingle", 1)[0])
    candidates: list[tuple[int, re.Match]] = []
    for i in range(search_start, min(search_end, len(lines))):
        match = key_re.match(lines[i])
        if not match:
            continue
        if hint:
            source_value = _strip_yaml_scalar(match.group(2).split("#", 1)[0])
            if hint not in source_value and source_value not in hint:
                continue
        candidates.append((i, match))
    if len(candidates) != 1:
        # Exact source navigation must never guess: missing or ambiguous keys
        # remain non-interactive instead of linking the surrounding entry.
        return None
    line_no, match = candidates[0]
    tail = match.group(2).split("#", 1)[0].strip()
    if tail:
        return SourceHunk(str(source), line_no, line_no)
    indent = len(match.group(1).expandtabs(2))
    block_end = line_no
    for i in range(line_no + 1, min(search_end, len(lines))):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            block_end = i
            continue
        current_indent = len(lines[i]) - len(lines[i].lstrip(" \t"))
        if current_indent <= indent:
            break
        block_end = i
    return SourceHunk(str(source), line_no, max(line_no, block_end))



def _normalise_source_identity(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().casefold()


def _is_language_source_path(path: str) -> bool:
    """Return True for normal OpenXcom language YAML source files."""
    source = Path(str(path or "").replace("\\", "/"))
    suffix = source.suffix.casefold()
    if suffix not in {".yml", ".yaml"}:
        return False
    return any(part.casefold() in {"language", "languages"} for part in source.parts)


def order_provenance_sources(
        sources: Iterable[LegendSource], *, main_path: str = ""
) -> list[LegendSource]:
    """Return one deterministic display order for all provenance consumers.

    The selected entry's primary mod group is first and the primary file leads
    that group.  Remaining groups follow effective mod order.  Within every
    group, ordinary ruleset files precede language YAML files so the displayed
    order and position-based colour assignment stay aligned.
    """
    unique: list[LegendSource] = []
    seen_identities: set[str] = set()
    for source in sources:
        path = str(source.path or "")
        identity = _normalise_source_identity(path)
        if not path or not identity or identity in seen_identities:
            continue
        seen_identities.add(identity)
        unique.append(source)

    main_identity = _normalise_source_identity(main_path)
    groups: dict[tuple[int, str, str], list[LegendSource]] = {}
    main_group: tuple[int, str, str] | None = None
    for source in unique:
        key = (int(source.order), source.mod_label, str(source.mod_id or ""))
        groups.setdefault(key, []).append(source)
        if _normalise_source_identity(source.path) == main_identity:
            main_group = key

    ordered_groups = sorted(groups, key=lambda key: (
        0 if key == main_group else 1,
        -int(key[0]),
        str(key[1]).casefold(),
        str(key[2]).casefold(),
    ))

    ordered: list[LegendSource] = []
    for key in ordered_groups:
        members = sorted(groups[key], key=lambda source: (
            0 if _normalise_source_identity(source.path) == main_identity else 1,
            1 if _is_language_source_path(source.path) else 0,
            source.compact_file_name.casefold(),
            _normalise_source_identity(source.path),
        ))
        ordered.extend(members)
    return ordered


def assign_provenance_qcolors(paths: Iterable[str], *, main_path: str = "") -> dict[str, QColor]:
    return {
        path: QColor(color)
        for path, color in assign_provenance_hexes(paths, main_path=main_path).items()
    }


def assign_provenance_hexes(paths: Iterable[str], *, main_path: str = "") -> dict[str, str]:
    """Assign colours by deterministic visible-source position.

    The primary source uses normal YAML-key green.  Secondary sources receive
    the maximal-contrast palette sequentially in the order supplied by the
    caller.  Callers use :func:`order_provenance_sources` so this order matches
    the legend without maintaining global assignment state.
    """
    original_by_identity: dict[str, list[str]] = {}
    identities: list[str] = []
    for raw in paths:
        path = str(raw or "")
        identity = _normalise_source_identity(path)
        if not path or not identity:
            continue
        if identity not in original_by_identity:
            identities.append(identity)
            original_by_identity[identity] = []
        originals = original_by_identity[identity]
        if path not in originals:
            originals.append(path)

    if not original_by_identity:
        return {}

    main_identity = _normalise_source_identity(main_path)
    if main_identity not in original_by_identity:
        main_identity = identities[0] if len(identities) == 1 else ""

    identities.sort(key=lambda identity: 0 if identity == main_identity else 1)

    color_by_identity: dict[str, str] = {}
    secondary_index = 0
    for identity in identities:
        if identity == main_identity or len(identities) == 1:
            color_by_identity[identity] = "#64dc64"
            continue
        color_by_identity[identity] = PROVENANCE_COLOR_HEXES[
            secondary_index % len(PROVENANCE_COLOR_HEXES)
        ]
        secondary_index += 1

    result: dict[str, str] = {}
    for identity in identities:
        color = color_by_identity[identity]
        for original in original_by_identity[identity]:
            result[original] = color
    return result

def qcolor_to_hex(color: QColor) -> str:
    return f"#{color.red():02x}{color.green():02x}{color.blue():02x}"


def _legend_source_href(path: str) -> str:
    """Return a local-file link for a real provenance source path."""
    raw = str(path or "").strip()
    if not raw or raw.startswith("<builtin:"):
        return ""
    try:
        return QUrl.fromLocalFile(str(Path(raw))).toString()
    except Exception:
        return ""


def open_legend_source_link(href: str) -> bool:
    """Open a clicked source file, falling back to its containing folder."""
    try:
        url = QUrl(str(href or ""))
        local = url.toLocalFile()
        if not local:
            return False
        path = Path(local)
        if path.exists() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            return True
        folder = path if path.is_dir() else path.parent
        while folder and not folder.exists() and folder != folder.parent:
            folder = folder.parent
        return bool(folder.exists() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))
    except Exception:
        return False


def grouped_legend_html(
    sources: Iterable[LegendSource],
    path_colors: Mapping[str, QColor | str],
    *,
    max_mod_order: int | None = None,
    main_path: str = "",
) -> str:
    """Render horizontal mod groups whose file chips wrap only as needed.

    A mod name is printed once, followed by all source files belonging to that
    mod.  The mod label and its first file are kept together; later files
    and later mod groups provide legal wrap points for a word-wrapping QLabel.
    """
    # ``max_mod_order`` remains in the public signature for compatibility with
    # existing callers.  Ordering now comes from one shared deterministic rule.
    _ = max_mod_order
    unique = order_provenance_sources(sources, main_path=main_path)
    if not unique:
        return ""

    groups: dict[tuple[int, str, str], list[LegendSource]] = {}
    group_order: list[tuple[int, str, str]] = []
    for source in unique:
        key = (int(source.order), source.mod_label, str(source.mod_id or ""))
        if key not in groups:
            group_order.append(key)
        groups.setdefault(key, []).append(source)

    chunks: list[str] = []
    for order, mod_label, _mod_id in group_order:
        members = groups[(order, mod_label, _mod_id)]
        header_text = mod_label
        header = (
            '<span style="color:#cdd6f4;font-weight:bold;">'
            f'{html.escape(header_text)}'
            '</span>'
        )
        file_chunks: list[str] = []
        for source in members:
            raw_color = path_colors.get(source.path, PROVENANCE_COLOR_HEXES[0])
            color = qcolor_to_hex(raw_color) if isinstance(raw_color, QColor) else str(raw_color)
            chip = (
                '<span style="white-space:nowrap;">'
                f'<span style="color:{color};font-size:8px;font-weight:bold;">■</span>'
                f'&nbsp;<span style="color:{color};">{html.escape(source.compact_file_name)}</span>'
                '</span>'
            )
            href = _legend_source_href(source.path)
            if href:
                chip = (
                    f'<a href="{html.escape(href, quote=True)}" '
                    f'style="color:{color};text-decoration:none;">'
                    + chip + '</a>'
                )
            file_chunks.append(chip)
        if not file_chunks:
            continue
        # Keep the group heading with its first file.  Every subsequent file is
        # separated by an ordinary trailing space, so the legend stays on one
        # line until the available panel width is exhausted.
        group_chunks = [
            '<span style="white-space:nowrap;">'
            + header + '&nbsp;&nbsp;' + file_chunks[0]
            + '</span>'
        ]
        group_chunks.extend(file_chunks[1:])
        chunks.append("&nbsp;&nbsp; ".join(group_chunks))

    # A provenance source switch between mods always begins a fresh legend row.
    # Files from the same mod remain horizontal and may wrap naturally.
    return "<br/>".join(chunks)
