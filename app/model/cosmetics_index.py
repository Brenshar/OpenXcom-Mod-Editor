from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from collections.abc import Mapping
from contextvars import ContextVar

from ruamel.yaml import YAML

try:
    from PySide6.QtGui import QImage
except Exception:  # pragma: no cover - debug logging still works without Qt image plugins
    QImage = None

try:
    from .vanilla_visuals import (
        VANILLA_XCOM1_VISUALS_VERSION,
        iter_vanilla_xcom1_item_visuals,
    )
except Exception:  # pragma: no cover - keep the editor loadable during partial file copy
    VANILLA_XCOM1_VISUALS_VERSION = "unavailable"

    def iter_vanilla_xcom1_item_visuals():
        return iter(())


COSMETICS_PATCH_VERSION = '1.30.0'
COSMETICS_LOG_VERSION = COSMETICS_PATCH_VERSION

VANILLA_RESOURCE_LABEL = "Vanilla game"
VANILLA_IMAGE_LOCATION_STATUS = "image file location unavailable"
VANILLA_SOUND_LOCATION_STATUS = "sound file location unavailable"

VISUAL_SCRIPT_HOOKS = {
    "selectUnitSprite",
    "recolorUnitSprite",
    "selectItemSprite",
    "recolorItemSprite",
}

_ROW_VALUE_YAML = YAML(typ="safe")

_KNOWN_RESOURCE_ROOTS: list[Path] = []

# Centralized vanilla visual metadata lives in app/model/vanilla_visuals.py.
# Keep this resolver free of item-specific rescue hacks.

# Private read-only keys added only to the cosmetics-side merged mappings.
# These are not ruamel nodes and are never written back to rulesets.
_RESOLVED_REFNODE_KEY = "__visuals_resolved_refNode"
_RESOLVED_REFNODE_ENTRY_KEY = "__visuals_resolved_refNodeEntry"


@dataclass(frozen=True)
class CosmeticOrigin:
    path: str
    mod_id: str
    mod_name: str
    order: int

    @property
    def file_name(self) -> str:
        return Path(self.path).name if self.path else ""


_BUILTIN_XCOM1_ORIGIN = CosmeticOrigin(
    path="<builtin:vanilla_visuals.py:xcom1>",
    mod_id="xcom1",
    mod_name=f"OpenXcom vanilla xcom1 visual table {VANILLA_XCOM1_VISUALS_VERSION}",
    order=10_000,
)


@dataclass
class CosmeticEntry:
    id: str
    node: Any
    origin: CosmeticOrigin
    # For typed sections that can be overlaid across files, node is a merged
    # read-only mapping and field_origins records which file supplied each key.
    field_origins: dict[str, CosmeticOrigin] = field(default_factory=dict)
    # Source spans are captured while the already-parsed ruamel node is still
    # available.  They are zero-based inclusive line ranges and contain no
    # copied source text, keeping row navigation lightweight.
    entry_hunk: tuple[str, int, int] | None = None
    field_hunks: dict[str, tuple[str, int, int]] = field(default_factory=dict)


@dataclass
class CosmeticsIndex:
    """Read-only lookup tables for unit cosmetic/resource resolution.

    This index intentionally stores references to already-loaded ruamel nodes.
    It does not mutate them and is not part of save/dirty tracking.
    """

    units: dict[str, CosmeticEntry] = field(default_factory=dict)
    armors: dict[str, CosmeticEntry] = field(default_factory=dict)
    items: dict[str, CosmeticEntry] = field(default_factory=dict)
    weapon_sets: dict[str, CosmeticEntry] = field(default_factory=dict)
    ufopaedia: dict[str, CosmeticEntry] = field(default_factory=dict)
    # Preserve duplicate article ids so codex lookups can select the intended
    # unit/article type (normally 10) or armor/article type (normally 15).
    ufopaedia_by_id: dict[str, list[CosmeticEntry]] = field(default_factory=dict)
    # Every article in effective ruleset/file appearance order.  Requires-based
    # codex lookup uses this list rather than guessing from article ids.
    ufopaedia_entries: list[CosmeticEntry] = field(default_factory=list)

    extra_sprites_by_type: dict[str, list[CosmeticEntry]] = field(default_factory=dict)
    extra_sprites_by_single: dict[str, list[CosmeticEntry]] = field(default_factory=dict)
    extra_sounds_by_type: dict[str, list[CosmeticEntry]] = field(default_factory=dict)
    extra_sounds_by_single: dict[str, list[CosmeticEntry]] = field(default_factory=dict)
    # Pre-normalized sound-bank aliases keep case/punctuation-tolerant BATTLE.CAT
    # resolution out of the selection-time hot path.
    extra_sounds_by_normalized_type: dict[str, list[CosmeticEntry]] = field(default_factory=dict)
    # Lazy per-index lookup cache.  The index is immutable after loading, so
    # repeated row navigation can reuse filtered sound-bank lists without
    # rescanning source/mod aliases for every displayed sound.
    sound_sheet_query_cache: dict[tuple[str, str], tuple[CosmeticEntry, ...]] = field(default_factory=dict)

    vapor_tables: dict = field(default_factory=dict)
    visual_hooks: dict[str, list[CosmeticEntry]] = field(default_factory=dict)
    # Mod roots inferred from loaded Ruleset/ files, in load order.  Used for
    # resolving Resources/... paths that are referenced from one mod but live in
    # a master/base mod.
    resource_roots: list[str] = field(default_factory=list)

    # Language strings loaded from mod Language/*.yml files in the same mod
    # chain order as rulesets. Later child/submods override earlier parent text.
    # v84 preserves every locale separately so UFOpedia/name previews can switch
    # language without rebuilding the whole mod index. language_strings remains
    # the currently selected effective locale for older call sites.
    language_strings: dict[str, str] = field(default_factory=dict)
    language_string_origins: dict[str, CosmeticOrigin] = field(default_factory=dict)
    language_strings_by_locale: dict[str, dict[str, str]] = field(default_factory=dict)
    language_string_origins_by_locale: dict[str, dict[str, CosmeticOrigin]] = field(default_factory=dict)
    language_string_hunks_by_locale: dict[str, dict[str, tuple[str, int, int]]] = field(default_factory=dict)
    language_string_hunks: dict[str, tuple[str, int, int]] = field(default_factory=dict)
    selected_language: str = ""


def _is_mapping(value: Any) -> bool:
    return isinstance(value, Mapping)


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _stable_id(value: Any) -> str:
    """Convert YAML scalar-ish ids to stable string keys without normalising away meaning."""
    if value is None:
        return ""
    return str(value)


def _origin_for_loaded_file(lf: Any) -> CosmeticOrigin:
    return CosmeticOrigin(
        path=str(getattr(lf, "path", "")),
        mod_id=str(getattr(lf, "mod_id", "")),
        mod_name=str(getattr(lf, "mod_name", "")),
        order=int(getattr(lf, "order", 0)),
    )



_SOURCE_SPAN_LINE_CACHE: dict[str, tuple[int, int, list[str]]] = {}
_BUILD_SOURCE_LINES = ContextVar('cosmetics_source_lines', default=None)


def _source_span_lines(path: str) -> list[str]:
    snapshot=_BUILD_SOURCE_LINES.get()
    if snapshot is not None and str(path) in snapshot:
        value=snapshot[str(path)]
        if isinstance(value,str):
            value=value.splitlines();snapshot[str(path)]=value
        return value
    source = Path(str(path or ""))
    if not source.is_file():
        return []
    try:
        stat = source.stat()
        cache_key = str(source)
        stamp = int(stat.st_mtime_ns)
        size = int(stat.st_size)
        cached = _SOURCE_SPAN_LINE_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp and cached[1] == size:
            return cached[2]
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        _SOURCE_SPAN_LINE_CACHE[cache_key] = (stamp, size, lines)
        return lines
    except Exception:
        return []


def _ruamel_key_position(mapping: Any, key: Any) -> tuple[int, int] | None:
    try:
        pos = mapping.lc.key(key)
        if pos is not None and len(pos) >= 2:
            return int(pos[0]), int(pos[1])
    except Exception:
        pass
    return None


def _ruamel_node_line(node: Any) -> int | None:
    try:
        line = node.lc.line
        return int(line) if line is not None else None
    except Exception:
        return None


def _source_block_end(lines: list[str], start_line: int, key_column: int, *, entry: bool = False) -> int:
    """Return the inclusive end of a YAML block beginning at *start_line*."""
    if not lines or not (0 <= start_line < len(lines)):
        return max(0, start_line)
    start_text = lines[start_line]
    # Inline scalar values end on their own line.  A colon inside a quoted value
    # is irrelevant because only the first YAML delimiter is inspected.
    colon = start_text.find(":")
    if not entry and colon >= 0:
        tail = start_text[colon + 1:].split("#", 1)[0].strip()
        if tail:
            return start_line
    start_indent = len(start_text) - len(start_text.lstrip(" \t"))
    end_line = start_line
    for i in range(start_line + 1, len(lines)):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            end_line = i
            continue
        indent = len(raw) - len(raw.lstrip(" \t"))
        if entry:
            if indent < start_indent or (indent == start_indent and raw.lstrip().startswith("-")):
                break
            if indent == 0:
                break
        elif indent <= key_column:
            break
        end_line = i
    while end_line > start_line and not lines[end_line].strip():
        end_line -= 1
    return max(start_line, end_line)


def _node_source_hunks(node: Any, path: str) -> tuple[tuple[str, int, int] | None, dict[str, tuple[str, int, int]]]:
    """Capture entry and nested-key source spans from one ruamel mapping."""
    lines = _source_span_lines(path)
    entry_hunk: tuple[str, int, int] | None = None
    start = _ruamel_node_line(node)
    if start is not None and lines:
        entry_hunk = (str(path), start, _source_block_end(lines, start, 0, entry=True))
    hunks: dict[str, tuple[str, int, int]] = {}

    def walk(value: Any, prefix: str = "") -> None:
        if isinstance(value, Mapping):
            for child_key, child_value in value.items():
                key_text = str(child_key)
                key_path = f"{prefix}.{key_text}" if prefix else key_text
                pos = _ruamel_key_position(value, child_key)
                if pos is not None and lines:
                    line, column = pos
                    hunks[key_path] = (str(path), line, _source_block_end(lines, line, column))
                if isinstance(child_value, Mapping):
                    walk(child_value, key_path)
                elif isinstance(child_value, (list, tuple)):
                    for index, item in enumerate(child_value):
                        if isinstance(item, Mapping):
                            walk(item, f"{key_path}.{index}")
    walk(node)
    return entry_hunk, hunks


def _entry_field_hunk(entry: CosmeticEntry | None, field_path: str) -> tuple[str, int, int] | None:
    if entry is None:
        return None
    if callable(getattr(entry.node,'is_engine_default',None)) and entry.node.is_engine_default(field_path):return None
    path = str(field_path or "")
    if path in entry.field_hunks:
        return entry.field_hunks[path]
    root = path.split(".", 1)[0]
    if root in entry.field_hunks:
        return entry.field_hunks[root]
    try:
        ref_entry = entry.node.get(_RESOLVED_REFNODE_ENTRY_KEY) if _is_mapping(entry.node) else None
    except Exception:
        ref_entry = None
    if isinstance(ref_entry, CosmeticEntry) and ref_entry is not entry:
        inherited = _entry_field_hunk(ref_entry, field_path)
        if inherited is not None:
            return inherited
    return entry.entry_hunk


def _entry_source_hunk(entry: CosmeticEntry | None) -> tuple[str, int, int] | None:
    return entry.entry_hunk if entry is not None else None


def _entry_from_node(node: Any, origin: CosmeticOrigin, key: str) -> CosmeticEntry | None:
    if not _is_mapping(node):
        return None
    ident = _stable_id(node.get(key))
    if not ident:
        return None
    # Store a plain merged mapping for typed sections.  This prevents cosmetic
    # overrides such as gibs-of-gory armor entries from hiding older fields like
    # spriteInv, corpseItem, sounds, etc.  Source locations are captured before
    # converting the ruamel mapping to a plain read-only mapping.
    entry_hunk, field_hunks = _node_source_hunks(node, origin.path)
    merged = dict(node)
    return CosmeticEntry(
        id=ident,
        node=merged,
        origin=origin,
        field_origins={str(k): origin for k in node.keys()},
        entry_hunk=entry_hunk,
        field_hunks=field_hunks,
    )


_KNOWN_LANGUAGE_CODES = {
    # Common OpenXcom/OXCE language folders/locales.  A plain two-letter key is
    # accepted only when it is a plausible language code; this prevents helper
    # YAML sections such as ``ai:`` from appearing in the UFOpedia language
    # selector merely because they are two lowercase characters.
    "ar", "be", "bg", "ca", "cs", "da", "de", "el", "en", "es", "et",
    "fi", "fr", "he", "hu", "id", "it", "ja", "ko", "lt", "lv", "nl",
    "no", "pl", "pt", "ro", "ru", "sk", "sl", "sr", "sv", "tr", "uk",
    "vi", "zh",
}


def _looks_like_locale_key(key: Any) -> bool:
    text = _stable_id(key).strip()
    if not text:
        return False
    if re.match(r"^[a-z]{2}[-_][A-Za-z]{2}$", text):
        return True
    if re.match(r"^[a-z]{2}$", text):
        return text.lower() in _KNOWN_LANGUAGE_CODES
    return False


def _normalise_locale_key(key: Any) -> str:
    text = _stable_id(key).strip()
    if not text:
        return ""
    # Match OpenXcom's usual case while keeping unusual locale folders visible.
    parts = re.split(r"[-_]", text, maxsplit=1)
    if len(parts) == 2 and parts[0] and parts[1]:
        return f"{parts[0].lower()}-{parts[1].upper()}"
    return text


def _store_language_strings(idx: CosmeticsIndex, doc: Any, origin: CosmeticOrigin) -> None:
    """Merge mod Language/*.yml strings into the read-only cosmetics index.

    OpenXcom language files usually look like::

        en-US:
          STR_FOO: "Title"
          STR_FOO_CODEX: "Body text"

    v84+ keeps every locale as a separate dictionary so UFOpedia/name previews
    can switch languages. Later child/submods win within each locale because
    build_cosmetics_index scans files in effective load order.
    """
    if not _is_mapping(doc):
        return
    for locale_key, locale_map in doc.items():
        if not _looks_like_locale_key(locale_key) or not _is_mapping(locale_map):
            continue
        locale = _normalise_locale_key(locale_key)
        if not locale:
            continue
        strings = idx.language_strings_by_locale.setdefault(locale, {})
        origins = idx.language_string_origins_by_locale.setdefault(locale, {})
        hunks = idx.language_string_hunks_by_locale.setdefault(locale, {})
        for key, value in locale_map.items():
            ident = _stable_id(key).strip()
            if not ident:
                continue
            # Keep scalar strings/numbers readable, but ignore nested language
            # helper maps because UFOpedia text entries are scalar values.
            if isinstance(value, Mapping) or isinstance(value, (list, tuple, set)):
                continue
            strings[ident] = "" if value is None else str(value)
            origins[ident] = origin
            pos = _ruamel_key_position(locale_map, key)
            source_lines = _source_span_lines(origin.path)
            if pos is not None and source_lines:
                line, column = pos
                hunks[ident] = (
                    str(origin.path), line,
                    _source_block_end(source_lines, line, column),
                )


def available_cosmetics_languages(index: CosmeticsIndex | None) -> list[str]:
    if index is None:
        return []
    return sorted(getattr(index, "language_strings_by_locale", {}).keys(), key=lambda x: (x.lower() != "en-us", x.lower()))


def _choose_default_language(index: CosmeticsIndex) -> str:
    locales = available_cosmetics_languages(index)
    if not locales:
        return ""
    for wanted in ("en-US", "en-GB"):
        for locale in locales:
            if locale.lower() == wanted.lower():
                return locale
    return locales[0]


def set_cosmetics_language(index: CosmeticsIndex | None, locale: str | None) -> str:
    """Select the active language for read-only cosmetics/UFOpedia text."""
    if index is None:
        return ""
    locales = available_cosmetics_languages(index)
    selected = _normalise_locale_key(locale) if locale else ""
    if selected not in locales:
        selected = _choose_default_language(index)
    index.selected_language = selected
    if selected:
        index.language_strings = dict(index.language_strings_by_locale.get(selected, {}))
        index.language_string_origins = dict(index.language_string_origins_by_locale.get(selected, {}))
        index.language_string_hunks = dict(index.language_string_hunks_by_locale.get(selected, {}))
    else:
        index.language_strings = {}
        index.language_string_origins = {}
        index.language_string_hunks = {}
    return selected


def current_cosmetics_language(index: CosmeticsIndex | None) -> str:
    if index is None:
        return ""
    selected = getattr(index, "selected_language", "") or ""
    if not selected and available_cosmetics_languages(index):
        selected = set_cosmetics_language(index, None)
    return selected


# Fields where empty partial overrides should not erase already resolved
# visual metadata.  This is read-only cosmetics behavior; save/edit state still
# uses the original ruamel nodes.
_VISUAL_REFNODE_MATERIALIZE_SKIP_KEYS = {
    "type", "id", "refNode",
    _RESOLVED_REFNODE_KEY, _RESOLVED_REFNODE_ENTRY_KEY,
    "__visuals_refnode_materialized_fields",
    "__visuals_refnode_materialized_from",
}

_VISUAL_INHERITABLE_FIELDS = {
    "spriteSheet", "spriteInv", "customArmorPreviewIndex",
    "corpseItem", "corpseBattle", "corpseGeo", "selfDestructItem",
    "drawingRoutine", "size", "deathFrames", "overKill",
    "movementType", "constantAnimation", "drawBubbles", "forcedTorso",
    "bigSprite", "floorSprite", "handSprite", "specialIconSprite",
    "customItemPreviewIndex", "builtInWeapons", "builtInWeaponSets",
    "weightedBuiltInWeaponSets",
}
_LAYER_FIELDS = frozenset(("layersDefaultPrefix", "layersSpecificPrefix", "layersDefinition"))


def _materialize_entry_refnode_defaults(
    entry: CosmeticEntry,
    target: dict[str, CosmeticEntry],
    origin: CosmeticOrigin,
) -> None:
    """Copy one source entry's own refNode defaults before overlay merging.

    OXCE rulesets frequently use small later overlays for scripts/tags.  Those
    overlays can legitimately use a different refNode template for scripts,
    while an older source entry's refNode supplies visual defaults such as
    drawingRoutine, size, spriteSheet, and corpseBattle.  If we simply keep the
    latest refNode, those visual defaults disappear from the read-only Visuals
    index.

    This function expands each source entry against *its own* refNode first,
    then normal key-by-key overlay merging happens.  It does not mutate any
    save-tracked ruamel node and it does not add unit/item-specific exceptions.
    """
    if entry is None or not isinstance(entry.node, dict):
        return

    ref = entry.node.get("refNode")
    template: Mapping[str, Any] | None = None
    template_entry: CosmeticEntry | None = None
    template_label = ""

    if _is_mapping(ref):
        template = ref
        template_label = _stable_id(ref.get("type") or "<yaml-alias>")
    elif _has_value(ref):
        # Only use templates already seen in this typed section.  Later full
        # refNode resolution still handles scalar refs that could not be
        # materialized at source-overlay time.
        target_entry = _find_refnode_target(ref, target)
        if (target_entry is not None and _is_mapping(target_entry.node)
                and str(getattr(target_entry.origin, "path", "")) == str(getattr(origin, "path", ""))):
            template = target_entry.node
            template_entry = target_entry
            template_label = target_entry.id

    if not _is_mapping(template):
        return

    materialized: list[str] = []
    for k, v in template.items():
        ks = str(k)
        if ks in _VISUAL_REFNODE_MATERIALIZE_SKIP_KEYS or ks.startswith("__visuals_"):
            continue
        # Armor::load/tryRead replace a supplied layer map, including {}.
        # Only an absent field inherits; an explicit empty value is not absent.
        if ks in _LAYER_FIELDS and k in entry.node:
            continue
        if _has_value(entry.node.get(k)):
            continue
        entry.node[k] = v
        field_origin = origin
        if template_entry is not None:
            field_origin = (template_entry.field_origins or {}).get(ks, template_entry.origin)
        entry.field_origins[ks] = field_origin
        if template_entry is not None:
            inherited_hunk = _entry_field_hunk(template_entry, ks)
            if inherited_hunk is not None:
                entry.field_hunks[ks] = inherited_hunk
        materialized.append(ks)

    if materialized:
        existing = entry.node.get("__visuals_refnode_materialized_fields")
        fields = list(existing) if isinstance(existing, list) else []
        for ks in materialized:
            if ks not in fields:
                fields.append(ks)
        entry.node["__visuals_refnode_materialized_fields"] = fields
        if template_label:
            entry.node["__visuals_refnode_materialized_from"] = template_label


def _store_latest(target: dict[str, CosmeticEntry], node: Any, origin: CosmeticOrigin, key: str) -> None:
    entry = _entry_from_node(node, origin, key)
    if entry is None:
        return

    _materialize_entry_refnode_defaults(entry, target, origin)
    resolved_tags={}
    ref=entry.node.get('refNode')
    if not _is_mapping(ref) and _has_value(ref):
        template=_find_refnode_target(ref,target)
        if template is not None and template.origin.path==origin.path:
            resolved_tags.update(_armor_tags(template.node))
    resolved_tags.update(_armor_tags(entry.node))
    if resolved_tags:entry.node['tags']=resolved_tags

    existing = target.get(entry.id)
    if existing is None:
        target[entry.id] = entry
        return

    # Later entries override only keys they actually define.  Keep all older
    # keys so the resolver sees the effective armor/item/article, not merely
    # the latest partial override.  Empty visual fields in later partial
    # overlays do not erase already-usable visual data in this read-only index.
    if not isinstance(existing.node, dict):
        existing.node = dict(existing.node) if _is_mapping(existing.node) else {}
    for k, v in entry.node.items():
        ks = str(k)
        if ks == "refNode" and not _has_value(v) and _has_value(existing.node.get(k)):
            continue
        if (ks in _VISUAL_INHERITABLE_FIELDS and not _has_value(v)
                and not _is_explicit_clear_value(ks, v)
                and _has_value(existing.node.get(k))):
            continue
        if ks == "__visuals_refnode_materialized_fields":
            merged_fields = []
            for source in (existing.node.get(ks), v):
                if isinstance(source, list):
                    for item in source:
                        item_s = str(item)
                        if item_s not in merged_fields:
                            merged_fields.append(item_s)
            existing.node[ks] = merged_fields
            existing.field_origins[ks] = origin
            if ks in entry.field_hunks:
                existing.field_hunks[ks] = entry.field_hunks[ks]
            continue
        if ks == "__visuals_refnode_materialized_from":
            old_from = existing.node.get(ks)
            parts = []
            for item in (old_from, v):
                if _has_value(item):
                    item_s = str(item)
                    if item_s not in parts:
                        parts.append(item_s)
            existing.node[ks] = ", ".join(parts)
            existing.field_origins[ks] = origin
            if ks in entry.field_hunks:
                existing.field_hunks[ks] = entry.field_hunks[ks]
            continue
        if ks == 'tags':
            # ScriptValuesBase::loadBase preserves every tag not explicitly set.
            retained=dict(_armor_tags(existing.node))
            if _is_mapping(v):retained.update(v)
            existing.node[k]=retained
        else:existing.node[k] = v
        existing.field_origins[ks] = origin
        if ks in entry.field_hunks:
            existing.field_hunks[ks] = entry.field_hunks[ks]
        # Preserve nested spans for composite fields such as tags/files.
        prefix = ks + "."
        if ks in _LAYER_FIELDS:
            for old_key in tuple(existing.field_hunks):
                if old_key.startswith(prefix):
                    existing.field_hunks.pop(old_key, None)
        for nested_key, nested_hunk in entry.field_hunks.items():
            if nested_key.startswith(prefix):
                existing.field_hunks[nested_key] = nested_hunk
    existing.origin = origin
    existing.entry_hunk = entry.entry_hunk or existing.entry_hunk


def _append_entry(target: dict[str, list[CosmeticEntry]], node: Any, origin: CosmeticOrigin, key: str, *, lexical_id=None) -> None:
    entry = _entry_from_node(node, origin, key)
    if entry is not None:
        if lexical_id is not None:
            entry.id=lexical_id;entry.node=dict(entry.node);entry.node[key]=lexical_id
        target.setdefault(entry.id, []).append(entry)


def _lexical_sprite_id(node,key,lines):
    """Recover string IDs from loaded text, without altering round-trip YAML.

    ruamel parses 0__0__0 as integer zero and cannot reproduce its spelling.
    OXCE reads this field as a string. Only the resource index needs that token.
    """
    value=node.get(key) if isinstance(node,Mapping) else None
    if isinstance(value,int) and not isinstance(value,bool):
        try:
            row,col=node.lc.value(key)
            token=lines[row][col:].split('#',1)[0].strip()
            if re.fullmatch(r'[+-]?[0-9][0-9_]*',token) and '_' in token:return token
        except (AttributeError,KeyError,IndexError,TypeError):pass
    return None


def _inject_builtin_xcom1_item_visuals(index: CosmeticsIndex) -> None:
    """Seed read-only vanilla item visual fallbacks into the cosmetics index.

    Only missing item ids are inserted.  If the loaded mod chain defines any of
    these ids, the mod entry wins and this synthetic fallback is ignored.
    All data comes from vanilla_visuals.py so there are no scattered per-item
    rescue paths in the resolver.
    """
    for item_id, visual_fields in iter_vanilla_xcom1_item_visuals():
        item_id = _stable_id(item_id)
        if not item_id or item_id in index.items:
            continue
        node = {
            "type": item_id,
            **dict(visual_fields),
            "__visuals_builtin_base_item": True,
        }
        field_origins = {str(k): _BUILTIN_XCOM1_ORIGIN for k in node.keys()}
        index.items[item_id] = CosmeticEntry(
            id=item_id,
            node=node,
            origin=_BUILTIN_XCOM1_ORIGIN,
            field_origins=field_origins,
            entry_hunk=None,
            field_hunks={},
        )


def _refnode_candidate_ids(value: Any) -> list[str]:
    """Return exact plus STR_/non-STR aliases for scalar refNode ids."""
    if not _has_value(value) or _is_mapping(value):
        return []
    text = _stable_id(value).strip()
    if not text:
        return []
    out: list[str] = []
    for candidate in (text, f"STR_{text}" if not text.upper().startswith("STR_") else text[4:]):
        if candidate and candidate not in out:
            out.append(candidate)
    return out


def _find_refnode_target(
    ref: Any,
    primary_table: dict[str, CosmeticEntry],
    fallback_tables: Iterable[dict[str, CosmeticEntry]] = (),
) -> CosmeticEntry | None:
    """Resolve scalar refNode ids, first locally, then through fallback tables.

    OXCE mods often use scalar refNode ids, sometimes with inconsistent STR_
    prefixes.  A few visual templates also live in a neighboring section rather
    than the section of the child entry.  Keep this as a generic resolver rule
    rather than adding unit/item-specific rescue hacks.
    """
    for ref_id in _refnode_candidate_ids(ref):
        target = primary_table.get(ref_id)
        if target is not None:
            return target
    for table in fallback_tables:
        for ref_id in _refnode_candidate_ids(ref):
            target = table.get(ref_id)
            if target is not None:
                return target
    return None


def _link_entry_refnode(
    entry: CosmeticEntry,
    table: dict[str, CosmeticEntry],
    seen: set[str] | None = None,
    fallback_tables: Iterable[dict[str, CosmeticEntry]] = (),
) -> CosmeticEntry | None:
    """Attach a resolved refNode target to an effective cosmetic entry.

    Some rulesets use real YAML aliases, where ``refNode`` is already a
    mapping. Others use a scalar id such as ``refNode: STR_TERMAGANT_ARMOR``.
    The preview resolver needs both shapes to behave the same way, but the
    editor must not mutate save-tracked ruamel nodes. Store the resolved target
    only on this read-only merged cosmetics mapping.
    """
    if entry is None or not _is_mapping(entry.node):
        return None

    node = entry.node
    cached = node.get(_RESOLVED_REFNODE_ENTRY_KEY)
    if isinstance(cached, CosmeticEntry):
        return cached

    if seen is None:
        seen = set()
    seen_key = f"{id(table)}:{entry.id}"
    if seen_key in seen:
        return None
    seen = set(seen)
    seen.add(seen_key)

    ref = node.get("refNode")
    if _is_mapping(ref):
        # YAML alias refNodes are already the parent template mapping selected
        # by the ruleset parser.  In-game refNode inheritance is file-local; the
        # type field inside an alias template must not be used as a global jump
        # into the effective armor/item table.  Doing so can wrongly inherit
        # unrelated visuals such as CASTIGATOR_AC_ARMOR.spriteInv into any unit
        # using a same-file light/recovery template.
        node[_RESOLVED_REFNODE_KEY] = ref
        return None

    if not _has_value(ref):
        return None

    target = _find_refnode_target(ref, table, fallback_tables)
    if target is None:
        return None
    # Scalar refNode inheritance is file-local in OXCE.  Do not let a scalar
    # refNode pull fields from a same-named template in another loaded mod file.
    try:
        if str(getattr(target.origin, "path", "")) != str(getattr(entry.origin, "path", "")):
            return None
    except Exception:
        return None

    target_seen_key = f"{id(table)}:{target.id}"
    if target_seen_key in seen:
        return None

    _link_entry_refnode(target, table, seen, fallback_tables)
    node[_RESOLVED_REFNODE_KEY] = target.node
    node[_RESOLVED_REFNODE_ENTRY_KEY] = target
    return target


def _link_refnodes(index: CosmeticsIndex) -> None:
    """Resolve scalar refNode ids for read-only preview lookups."""
    all_tables = [index.armors, index.units, index.items, index.weapon_sets]
    for table in all_tables:
        fallbacks = [other for other in all_tables if other is not table]
        for entry in list(table.values()):
            _link_entry_refnode(entry, table, fallback_tables=fallbacks)

def _resolved_refnode_mapping(node: Any) -> Mapping[str, Any] | None:
    if not _is_mapping(node):
        return None
    resolved = node.get(_RESOLVED_REFNODE_KEY)
    if _is_mapping(resolved):
        return resolved
    raw = node.get("refNode")
    if _is_mapping(raw):
        return raw
    return None


def _scan_visual_hooks(value: Any, origin: CosmeticOrigin, out: dict[str, list[CosmeticEntry]]) -> None:
    """Recursively record visual script hook keys anywhere in a loaded doc."""
    if isinstance(value, Mapping):
        for k, v in value.items():
            ks = str(k)
            if ks in VISUAL_SCRIPT_HOOKS:
                out.setdefault(ks, []).append(CosmeticEntry(id=ks, node=value, origin=origin))
            _scan_visual_hooks(v, origin, out)
    elif isinstance(value, list):
        for item in value:
            _scan_visual_hooks(item, origin, out)


def build_cosmetics_index(loaded_files: Iterable[Any], *, resource_roots=None) -> CosmeticsIndex:
    files=list(loaded_files)
    # Exact loaded text is authoritative for source hunks. No per-definition
    # filesystem probes, and later builds receive a fresh snapshot after saves.
    token=_BUILD_SOURCE_LINES.set({str(lf.path):lf.raw_text for lf in files if getattr(lf,'raw_text',None)})
    try:return _build_cosmetics_index(files,resource_roots=resource_roots)
    finally:_BUILD_SOURCE_LINES.reset(token)


def _build_cosmetics_index(loaded_files: Iterable[Any], *, resource_roots=None) -> CosmeticsIndex:
    """Build read-only cosmetic/resource lookup tables from already-loaded files.

    Master/base files are processed first and selected child/sub-mod files last
    for normal typed sections, so sub-mod overrides win.  Partial overrides are
    merged key-by-key so older visual fields are not lost.  extraSprites/
    extraSounds are kept as ordered lists because entries can add ranges or
    single replacements rather than replacing the entire sheet.
    """
    global _KNOWN_RESOURCE_ROOTS
    _mod_root_from_path.cache_clear()
    idx = CosmeticsIndex()
    roots: list[Path] = []

    # Mod loader order values are highest for master/base mods and 0 for the
    # selected child/sub-mod.  Build cosmetic resources oldest-to-newest so
    # child/sub-mod overrides are appended/stored last and therefore win.
    sorted_files = sorted(loaded_files, key=lambda x: getattr(x, "order", 0), reverse=True)
    for lf in sorted_files:
        try:
            origin_probe = CosmeticEntry("", {}, _origin_for_loaded_file(lf))
            root = _mod_root_from_origin(origin_probe)
            if root is not None and root not in roots:
                roots.append(root)
        except Exception:
            pass

    idx.resource_roots = list(resource_roots) if resource_roots is not None else [str(r) for r in roots]
    if resource_roots is None:_KNOWN_RESOURCE_ROOTS = roots

    for lf in sorted_files:
        doc = getattr(lf, "doc", None)
        if not _is_mapping(doc):
            continue
        origin = _origin_for_loaded_file(lf)
        _store_language_strings(idx, doc, origin)
        from .vapor_preview import collect_tables
        collect_tables(idx, doc, origin)

        for node in _as_list(doc.get("units")):
            _store_latest(idx.units, node, origin, "type")

        for node in _as_list(doc.get("armors")):
            _store_latest(idx.armors, node, origin, "type")

        for node in _as_list(doc.get("items")):
            _store_latest(idx.items, node, origin, "type")

        for node in _as_list(doc.get("weaponSets")):
            _store_latest(idx.weapon_sets, node, origin, "type")

        for node in _as_list(doc.get("ufopaedia")):
            _store_latest(idx.ufopaedia, node, origin, "id")
            _append_entry(idx.ufopaedia_by_id, node, origin, "id")
            article_entry = _entry_from_node(node, origin, "id")
            if article_entry is not None:
                idx.ufopaedia_entries.append(article_entry)

        sprite_nodes=_as_list(doc.get("extraSprites"))
        raw_lines=getattr(lf,'raw_text','').splitlines() if sprite_nodes else []
        for node in sprite_nodes:
            _append_entry(idx.extra_sprites_by_type, node, origin, "type",lexical_id=_lexical_sprite_id(node,'type',raw_lines))
            _append_entry(idx.extra_sprites_by_single, node, origin, "typeSingle",lexical_id=_lexical_sprite_id(node,'typeSingle',raw_lines))

        for node in _as_list(doc.get("extraSounds")):
            _append_entry(idx.extra_sounds_by_type, node, origin, "type")
            _append_entry(idx.extra_sounds_by_single, node, origin, "typeSingle")

        _scan_visual_hooks(doc, origin, idx.visual_hooks)

    from .native_assets import install_index
    install_index(idx)
    for sheet_name, entries in idx.extra_sounds_by_type.items():
        normalized = ''.join(ch for ch in str(sheet_name or '').casefold() if ch.isalnum())
        if normalized:
            idx.extra_sounds_by_normalized_type.setdefault(normalized, []).extend(entries)

    from . import native_assets
    if native_assets.ACTIVE is None or native_assets.ACTIVE.game != "xcom2":
        _inject_builtin_xcom1_item_visuals(idx)
    set_cosmetics_language(idx, None)
    _link_refnodes(idx)
    from ..performance import phase
    with phase('load.sprite_symbols'):_sprite_lookup_tables(idx)
    return idx


# ══════════════════════════════════════════════════════════════════════════════
# Report generation for the selection-driven cosmetics panel
# ══════════════════════════════════════════════════════════════════════════════


def _value(node: Any, key: str, default: Any = None, _seen: set[int] | None = None) -> Any:
    """Return node[key], falling back through resolved cosmetic refNode links."""
    if not _is_mapping(node):
        return default
    if key in node:
        local = node.get(key, default)
        if _has_value(local) or _is_explicit_clear_value(key, local):
            return local
        # Empty local values in partial overrides are treated as missing for
        # read-only visual lookup so refNode templates can still supply data,
        # except explicit empty loadout lists, which are real child-mod clears.

    if _seen is None:
        _seen = set()
    ident = id(node)
    if ident in _seen:
        return default
    _seen = set(_seen)
    _seen.add(ident)

    ref = _resolved_refnode_mapping(node)
    if _is_mapping(ref):
        return _value(ref, key, default, _seen)
    return default


def _has_value(value: Any) -> bool:
    """Return True when a YAML value carries usable data for resolution.

    ruamel sequences/mappings can raise surprising errors later if they are
    treated as scalar lookup keys.  Keep this helper conservative: empty
    collections are missing data; non-empty collections are valid only for
    code paths that explicitly handle collection values.
    """
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip() != ""
    if isinstance(value, Mapping):
        return len(value) > 0
    if isinstance(value, (list, tuple, set)):
        return len(value) > 0
    return value != ""


_WEAPON_LOADOUT_FIELDS = {
    "builtInWeapons", "builtinWeapons", "builtinweapons",
    "builtInWeaponSets", "weightedBuiltInWeaponSets",
}


def _is_explicit_clear_value(field_name: str, value: Any) -> bool:
    """True when an explicit empty collection should block inheritance.

    For visual fields an empty value normally means "fall back to the parent
    refNode/base entry".  OXCE loadout fields are different: a child mod can
    intentionally use builtInWeapons: [] to clear a base-mod loadout.
    """
    if field_name in _LAYER_FIELDS:
        return True
    return field_name in _WEAPON_LOADOUT_FIELDS and isinstance(value, (list, tuple)) and len(value) == 0


def _fmt_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(_fmt_value(v) for v in value)
    if isinstance(value, Mapping):
        bits = []
        for k, v in value.items():
            bits.append(f"{k}: {_fmt_value(v)}")
        return "{" + ", ".join(bits) + "}"
    return str(value)


def _preview_reference_text(value: Any) -> str:
    """Compact reference text for image hover metadata.

    OpenXcom resource references often use ``{mod, index}``, but the preview
    tooltip is intended to show the image-owning field and its actual numeric
    or symbolic reference, not repeat resolver diagnostics.
    """
    if isinstance(value, Mapping):
        for key in ("index", "id", "type"):
            if key in value and _has_value(value.get(key)):
                return _fmt_value(value.get(key))
    if isinstance(value, (list, tuple)):
        return ", ".join(
            part for part in (_preview_reference_text(item) for item in value)
            if part
        )
    return _fmt_value(value)


_STANDARD_BASE_MOD_IDS = {
    "xcom1", "ufo", "ufodefense", "ufoenemyunknown", "enemyunknown",
    "xcom2", "tftd", "terrorfromthedeep", "standard",
}


def _normalise_mod_alias(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip().lower() if ch.isalnum())


def _origin_is_standard_base(origin: CosmeticOrigin | None) -> bool:
    """Return True for built-in/standard OpenXcom master ruleset origins.

    Vanilla item entries such as SECTOPOD_CORPSE_1 live in the standard
    xcom1/xcom2 layer, but later mods may override the same base sprite sheet
    indexes through extraSprites.  Numeric sprite refs from these entries
    therefore need to resolve against the effective loaded sheet, not only
    against an xcom1-local extraSprites table.
    """
    if origin is None:
        return False
    values = [origin.mod_id, origin.mod_name]
    try:
        probe = CosmeticEntry("", {}, origin)
        root = _mod_root_from_origin(probe)
        if root is not None:
            values.append(root.name)
            parent = root.parent
            if parent is not None:
                values.append(parent.name)
    except Exception:
        pass
    aliases = {_normalise_mod_alias(v) for v in values if _has_value(v)}
    aliases.discard("")
    return bool(aliases & _STANDARD_BASE_MOD_IDS)


def _field_origin(entry: CosmeticEntry | None, field_name: str) -> CosmeticOrigin | None:
    if entry is None:
        return None
    if callable(getattr(entry.node,'is_engine_default',None)) and entry.node.is_engine_default(field_name):return None
    try:
        origin = (entry.field_origins or {}).get(field_name)
        if origin is not None:
            local_value = entry.node.get(field_name) if _is_mapping(entry.node) else None
            if _has_value(local_value):
                return origin
    except Exception:
        pass
    try:
        ref_entry = entry.node.get(_RESOLVED_REFNODE_ENTRY_KEY) if _is_mapping(entry.node) else None
    except Exception:
        ref_entry = None
    if isinstance(ref_entry, CosmeticEntry) and ref_entry is not entry:
        inherited = _field_origin(ref_entry, field_name)
        if inherited is not None:
            return inherited
    return entry.origin


def _report_field_source_entry(
    entry: CosmeticEntry | None, field_name: str,
) -> CosmeticEntry | None:
    """Return the actual entry block that supplied a report field.

    Overlay fields keep the same entry id, while refNode-materialized fields
    must navigate to the parent entry block rather than the child entry.
    """
    if entry is None:
        return None
    root_key = str(field_name or "").split(".", 1)[0]
    try:
        node = entry.node if _is_mapping(entry.node) else {}
        materialized = node.get("__visuals_refnode_materialized_fields", [])
        ref_entry = node.get(_RESOLVED_REFNODE_ENTRY_KEY)
        if root_key in materialized and isinstance(ref_entry, CosmeticEntry) and ref_entry is not entry:
            inherited = _report_field_source_entry(ref_entry, root_key)
            if inherited is not None:
                return inherited
        if _has_value(node.get(root_key)):
            return entry
        if isinstance(ref_entry, CosmeticEntry) and ref_entry is not entry:
            inherited = _report_field_source_entry(ref_entry, root_key)
            if inherited is not None:
                return inherited
    except Exception:
        pass
    return entry


def _parse_row_yaml_value(value: Any) -> Any:
    """Parse flattened ED_YAML cell text back into a scalar/list/dict for lookup.

    The units table stores complex/YAML-ish fields as display strings.  A
    scalar sound value such as -1 is therefore often present as the text
    ``-1\n...``.  Resource resolution should use the parsed value, not that
    display serialization.
    """
    if not isinstance(value, str):
        return value

    text = value.strip()
    if not text:
        return None

    try:
        parsed = _ROW_VALUE_YAML.load(text)
        return parsed
    except Exception:
        return value.strip()


def _is_disabled_index(value: Any) -> bool:
    """Return True for negative integer sentinel values such as -1."""
    try:
        return isinstance(value, int) and value < 0
    except Exception:
        return False


def _is_disabled_reference(value: Any) -> bool:
    """Return True for explicit no-resource sentinels used by rulesets."""
    if _is_disabled_index(value):
        return True
    if isinstance(value, str):
        return value.strip().upper() in {
            "NONE", "STR_NONE", "STR_NULL", "NULL", "NO", "FALSE"
        }
    return False


def _is_placeholder_reference(value: Any) -> bool:
    """Return True for obvious WIP placeholders that should not be logged as broken lookups."""
    if not isinstance(value, str):
        return False
    text = value.strip().upper()
    if not text:
        return False
    return (
        text in {"NOTDONE", "NOTDONEIMP", "TODO", "TBD", "PLACEHOLDER"}
        or text.startswith("NOTDONE")
        or text.startswith("TODO")
    )


def _looks_like_internal_sprite_id(value: Any) -> bool:
    """Heuristic for non-path sprite ids that may be handled by engine/base assets."""
    if isinstance(value, int):
        return value >= 0
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or any(sep in text for sep in ("/", "\\", ".")):
        return False
    # Many armor inventory refs are short engine/base ids or symbolic ids ending in _INV.
    return text.endswith("_INV") or (text.upper() == text and len(text) <= 24)


def _scan_hook_names_local(value: Any, out: set[str], seen: set[int] | None = None) -> None:
    if seen is None:
        seen = set()
    if isinstance(value, (Mapping, list)):
        ident = id(value)
        if ident in seen:
            return
        seen.add(ident)

    if isinstance(value, Mapping):
        for k, v in value.items():
            ks = str(k)
            # Private cosmetics-side refNode links are traversed by value access
            # helpers.  Do not rescan them here, or local script-hook reports can
            # duplicate parent-template hooks and cycles can recurse forever.
            if ks.startswith("__visuals_"):
                continue
            if ks in VISUAL_SCRIPT_HOOKS:
                out.add(ks)
            _scan_hook_names_local(v, out, seen)
    elif isinstance(value, list):
        for item in value:
            _scan_hook_names_local(item, out, seen)


def _collect_local_visual_hooks(label_to_node: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for label, node in label_to_node.items():
        hooks: set[str] = set()
        _scan_hook_names_local(node, hooks)
        if hooks:
            lines.append(f"{label}: " + ", ".join(sorted(hooks)))
    return lines


def _ref_index_value(ref: Any) -> Any:
    if isinstance(ref, Mapping):
        return ref.get("index")
    return ref

def _short_origin(entry: CosmeticEntry | None) -> str:
    if entry is None:
        return ""
    file_name = entry.origin.file_name
    return f" ({file_name})" if file_name else ""


def _format_file_value(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(_format_file_value(v) for v in value)
    if isinstance(value, Mapping):
        return _fmt_value(value)
    return str(value)


def _lookup_mapping_key(mapping: Any, key: Any) -> Any:
    """Look up *key* in a ruamel mapping without assuming key is hashable.

    Export logging can encounter CommentedSeq values from malformed or list-
    valued sprite metadata.  ``key in mapping`` raises ``TypeError: unhashable
    type: 'CommentedSeq'`` for those values, so first try exact lookup only
    when safe, then fall back to string comparison.
    """
    if not isinstance(mapping, Mapping):
        return None
    try:
        if key in mapping:
            return mapping[key]
    except TypeError:
        pass
    key_s = str(key)
    for k, v in mapping.items():
        if str(k) == key_s:
            return v
    return None


def _entry_file_lines(entry: CosmeticEntry, wanted_index: Any | None = None) -> list[str]:
    node = entry.node
    lines: list[str] = []

    file_single = _value(node, "fileSingle")
    if _has_value(file_single) and wanted_index is None:
        lines.append(f"fileSingle -> {_format_file_value(file_single)}{_short_origin(entry)}")

    files = _value(node, "files")
    if isinstance(files, Mapping):
        if wanted_index is not None:
            val = _lookup_mapping_key(files, wanted_index)
            if val is not None:
                lines.append(f"files[{wanted_index}] -> {_format_file_value(val)}{_short_origin(entry)}")
            # Indexed lookups must be exact.  Do not fall back to dumping the
            # whole sheet/bank when the selected row asked for one sprite/sound.
            return lines

        for i, (k, v) in enumerate(files.items()):
            if i >= 12:
                lines.append(f"... +{len(files) - 12} more file entries")
                break
            lines.append(f"files[{k}] -> {_format_file_value(v)}{_short_origin(entry)}")

    return lines


def _latest(entries: list[CosmeticEntry] | None) -> CosmeticEntry | None:
    return entries[-1] if entries else None


def _resolve_extra_sprite(index: CosmeticsIndex, ref: Any, *, preferred_sheet: str | None = None, mod_filter: Any | None = None) -> list[str]:
    """Resolve a sprite reference to extraSprites metadata when possible.

    This does not decode images. It reports the exact file/range metadata found
    in extraSprites. When a preferred built-in sheet is supplied, numeric refs
    are first treated as an index into that sheet's files mapping.
    """
    if not _has_value(ref):
        return []

    lines: list[str] = []

    if isinstance(ref, Mapping):
        mod = ref.get("mod") or ref.get("modId") or ref.get("mod_id")
        idx = ref.get("index")
        lines.append(f"reference -> {_fmt_value(ref)}")
        if _has_value(idx):
            lines.extend(_resolve_extra_sprite(index, idx, preferred_sheet=preferred_sheet, mod_filter=mod or mod_filter))
        return lines

    ref_s = _stable_id(ref)

    if preferred_sheet:
        sheet_entries = _entries_for_mod(index.extra_sprites_by_type.get(preferred_sheet, []), mod_filter)
        mod_note = f" mod={_fmt_value(mod_filter)}" if _has_value(mod_filter) else ""
        for entry in reversed(sheet_entries):
            file_lines = _entry_file_lines(entry, wanted_index=ref)
            if file_lines:
                lines.append(f"{preferred_sheet}[{ref_s}]{mod_note} resolved:")
                lines.extend(f"  {line}" for line in file_lines)
                return lines
        lines.append(f"{preferred_sheet}[{ref_s}]{mod_note} (no extraSprites file entry found)")

    single_entries = index.extra_sprites_by_single.get(ref_s, [])
    if single_entries:
        entry = _latest(single_entries)
        lines.append(f"typeSingle {ref_s} resolved:")
        lines.extend(f"  {line}" for line in _entry_file_lines(entry))
        return lines

    type_entries = index.extra_sprites_by_type.get(ref_s, [])
    if type_entries:
        entry = _latest(type_entries)
        lines.append(f"extraSprites type {ref_s} resolved:")
        file_lines = _entry_file_lines(entry)
        if file_lines:
            lines.extend(f"  {line}" for line in file_lines)
        else:
            lines.append(f"  found in {entry.origin.file_name}, but no files/fileSingle field")
        return lines

    if not lines:
        lines.append(f"{ref_s} (no matching extraSprites entry found)")
    return lines


def _resolve_extra_sound(index: CosmeticsIndex, ref: Any, *, preferred_sheet: str | None = None) -> list[str]:
    """Resolve sound refs without dumping entire sound banks for indexed values."""
    if not _has_value(ref):
        return []

    if isinstance(ref, list):
        lines: list[str] = []
        for i, item in enumerate(ref):
            item_lines = _resolve_extra_sound(index, item, preferred_sheet=preferred_sheet)
            if item_lines:
                lines.append(f"choice[{i}] {_fmt_value(item)}:")
                lines.extend(f"  {line}" for line in item_lines)
        return lines

    if isinstance(ref, Mapping):
        idx_value = ref.get("index")
        if not _has_value(idx_value):
            return [f"reference {_fmt_value(ref)} has no index"]
        lines = [f"reference -> {_fmt_value(ref)}"]
        lines.extend(_resolve_extra_sound(index, idx_value, preferred_sheet=preferred_sheet))
        return lines

    if _is_disabled_index(ref):
        return [f"{ref} = disabled/no sound"]

    lines: list[str] = []
    ref_s = _stable_id(ref)

    if preferred_sheet:
        sheet_entries = index.extra_sounds_by_type.get(preferred_sheet, [])
        for entry in reversed(sheet_entries):
            file_lines = _entry_file_lines(entry, wanted_index=ref)
            if file_lines:
                lines.append(f"{preferred_sheet}[{ref_s}] resolved:")
                lines.extend(f"  {line}" for line in file_lines)
                return lines
        # Exact indexed lookup missed.  This may simply be a base-game CAT
        # index not overridden through extraSounds.
        lines.append(f"{preferred_sheet}[{ref_s}] -> base/internal CAT index; no extraSounds override found")
        return lines

    single_entries = index.extra_sounds_by_single.get(ref_s, [])
    if single_entries:
        entry = _latest(single_entries)
        lines.append(f"typeSingle {ref_s} resolved:")
        lines.extend(f"  {line}" for line in _entry_file_lines(entry))
        return lines

    type_entries = index.extra_sounds_by_type.get(ref_s, [])
    if type_entries:
        entry = _latest(type_entries)
        lines.append(f"extraSounds type {ref_s} resolved:")
        file_lines = _entry_file_lines(entry)
        if file_lines:
            lines.extend(f"  {line}" for line in file_lines)
        else:
            lines.append(f"  found in {entry.origin.file_name}, but no files/fileSingle field")
        return lines

    lines.append(f"{ref_s} (no matching extraSounds entry found)")
    return lines

def _append_block(lines: list[str], title: str, body: list[str]) -> None:
    if not body:
        return
    if lines and lines[-1] != "":
        lines.append("")
    lines.append(title)
    lines.extend(f"  {line}" if line else "" for line in body)


def _append_raw_field(body: list[str], label: str, value: Any) -> None:
    if _has_value(value):
        body.append(f"{label}: {_fmt_value(value)}")


def _sound_value_from_row(row: Mapping[str, Any], key: str) -> Any:
    return _parse_row_yaml_value(row.get(key))


def _row_lookup_value(row: Mapping[str, Any], key: str) -> Any:
    return _parse_row_yaml_value(row.get(key))


@dataclass(frozen=True)
class ResolvedUnitSound:
    category: str
    field_name: str
    reference_text: str
    filename: str = ""
    path: str = ""
    source_path: str = ""
    playable: bool = False
    status: str = ""
    source_label: str = ""
    location_status: str = ""
    source_hunk: tuple[str, int, int] | None = None


def _sound_ref_text(value: Any) -> str:
    return _fmt_value(value)


def _unit_sound_field_value(index: CosmeticsIndex, row: Mapping[str, Any], key: str) -> Any:
    value = _sound_value_from_row(row, key)
    if _has_value(value):
        return value
    unit_id = _stable_id(row.get("type"))
    entry = index.units.get(unit_id)
    if entry is not None:
        return _value(entry.node, key)
    return value


def _resolve_playable_sound(
    index: CosmeticsIndex,
    ref: Any,
    *,
    preferred_sheet: str = "BATTLE.CAT",
    mod_filter: Any | None = None,
) -> ResolvedUnitSound:
    original = ref
    explicit_mod = None
    lookup = ref
    if isinstance(ref, Mapping):
        explicit_mod = ref.get("mod") or ref.get("modId") or ref.get("mod_id")
        lookup = ref.get("index")
    if not _has_value(lookup) or _is_disabled_index(lookup):
        return ResolvedUnitSound("", "", _sound_ref_text(original), status="disabled")

    effective_filter = explicit_mod or mod_filter

    def resolve_index(entries: Iterable[CosmeticEntry]) -> ResolvedUnitSound | None:
        for entry in reversed(entries):
            raw = _report_entry_file_value(entry, lookup)
            if not _has_value(raw):
                continue
            path = _resource_path_from_value(entry, raw)
            filename = Path(str(path or raw)).name
            exists = bool(path and Path(path).is_file())
            return ResolvedUnitSound(
                "", "", _sound_ref_text(original), filename, str(path or ""),
                str(entry.origin.path or ""), exists, "ready" if exists else "missing file",
                _resource_source_label(entry.origin),
                "" if path else VANILLA_SOUND_LOCATION_STATUS,
                source_hunk=_report_entry_file_hunk(entry, lookup),
            )
        return None

    resolved = resolve_index(_extra_sound_sheet_entries(index, preferred_sheet, effective_filter))
    # Bare numeric sound references inherit the effective loaded BATTLE.CAT
    # chain. Try the field-owning mod first, then the complete dependency chain
    # when that mod does not define the requested index. Explicit {mod, index}
    # references remain strict and never fall through to another mod.
    if resolved is None and not explicit_mod and _has_value(mod_filter):
        resolved = resolve_index(_extra_sound_sheet_entries(index, preferred_sheet, None))
    if resolved is not None:
        return resolved

    from . import native_assets
    store=native_assets.ACTIVE
    try:
        number=int(lookup)
        native_path=store.sounds.get(preferred_sheet,{}).get('files',{}).get(number) if store and store.root.is_dir() else None
    except (ValueError,TypeError):native_path=None
    if native_path:
        return ResolvedUnitSound('', '', _sound_ref_text(ref), Path(native_path).name, native_path,
            store.sounds[preferred_sheet]['source'], True, 'ready', 'Original '+store.game)
    ref_s = _stable_id(lookup)

    def symbolic_candidates(filter_value: Any | None) -> list[list[CosmeticEntry]]:
        return [
            _entries_for_mod(index.extra_sounds_by_single.get(ref_s, []), filter_value),
            _entries_for_mod(index.extra_sounds_by_type.get(ref_s, []), filter_value),
        ]

    candidate_groups = symbolic_candidates(effective_filter)
    if not explicit_mod and _has_value(mod_filter):
        candidate_groups.extend(symbolic_candidates(None))
    seen_entries: set[int] = set()
    for candidates in candidate_groups:
        for entry in reversed(candidates):
            marker = id(entry)
            if marker in seen_entries:
                continue
            seen_entries.add(marker)
            raw = _report_entry_file_value(entry)
            if not _has_value(raw):
                continue
            path = _resource_path_from_value(entry, raw)
            filename = Path(str(path or raw)).name
            exists = bool(path and Path(path).is_file())
            return ResolvedUnitSound(
                "", "", _sound_ref_text(original), filename, str(path or ""),
                str(entry.origin.path or ""), exists, "ready" if exists else "missing file",
                _resource_source_label(entry.origin),
                "" if path else VANILLA_SOUND_LOCATION_STATUS,
                source_hunk=_report_entry_file_hunk(entry),
            )

    native = _known_native_resource(lookup, sheet=preferred_sheet, sound=True, explicit_mod=explicit_mod)
    return ResolvedUnitSound(
        "", "", _sound_ref_text(original),
        status=f"{preferred_sheet} index unresolved",
        source_label=native.source_label,
        location_status=native.location_status,
    )

def unit_sounds_for_row(index: CosmeticsIndex | None, row: Mapping[str, Any] | None) -> dict[str, tuple[ResolvedUnitSound, ...]]:
    """Resolve the three AI-unit sound categories used by the Visuals player.

    Resolution is metadata-only and does not decode audio.  Loose files from
    extraSounds are marked playable when they exist; base/internal CAT indexes
    remain visible but unavailable until a concrete file override is present.
    """
    if index is None or not row:
        return {}
    out: dict[str, tuple[ResolvedUnitSound, ...]] = {}
    unit_id = _stable_id(row.get("type"))
    unit_entry = index.units.get(unit_id)
    for category, key in (("Move", "moveSound"), ("Aggro", "aggroSound"), ("Death", "deathSound")):
        raw = _unit_sound_field_value(index, row, key)
        choices = _iter_sound_choices(raw)
        resolved: list[ResolvedUnitSound] = []
        field_mod = _field_mod_filter(unit_entry, key) if unit_entry is not None else ""
        for _label, ref in choices:
            item = _resolve_playable_sound(index, ref, mod_filter=field_mod or None)
            if item.status == "disabled" or not _has_value(ref):
                continue
            resolved.append(replace(item, category=category, field_name=key))
        if resolved:
            out[category] = tuple(resolved)
    return out


@dataclass(frozen=True)
class CosmeticsReportSegment:
    text: str
    role: str = "value"
    source_path: str = ""
    source_hunk: tuple[str, int, int] | None = None
    # Visual Details only: stable global source-position slot.  The UI uses
    # this to assign a source colour without compacting away missing slots.
    # YAML/AlienRaces provenance does not consume this metadata.
    source_position: int = -1
    source_kind: str = ""


@dataclass(frozen=True)
class CosmeticsReportLine:
    """One structured Details row made from independently sourced segments."""
    segments: tuple[CosmeticsReportSegment, ...] = ()

    @property
    def text(self) -> str:
        return "".join(segment.text for segment in self.segments)

    # Compatibility properties retained for older renderers/tests.  v99f's Qt
    # renderer consumes segments directly and no longer guesses suffix sources.
    @property
    def source_path(self) -> str:
        return next((segment.source_path for segment in self.segments if segment.source_path), "")

    @property
    def extra_source_paths(self) -> tuple[str, ...]:
        primary = self.source_path
        out: list[str] = []
        for segment in self.segments:
            path = str(segment.source_path or "")
            if path and path != primary and path not in out:
                out.append(path)
        return tuple(out)

    @property
    def source_hunk(self) -> tuple[str, int, int] | None:
        return next((segment.source_hunk for segment in self.segments if segment.source_hunk), None)

    @property
    def extra_source_hunks(self) -> tuple[tuple[str, int, int] | None, ...]:
        primary = self.source_path
        out: list[tuple[str, int, int] | None] = []
        seen: set[str] = set()
        for segment in self.segments:
            path = str(segment.source_path or "")
            if path and path != primary and path not in seen:
                seen.add(path)
                out.append(segment.source_hunk)
        return tuple(out)


@dataclass(frozen=True)
class CosmeticsReportSource:
    path: str
    file_name: str
    mod_id: str = ""
    mod_name: str = ""
    order: int = 0


@dataclass(frozen=True)
class CosmeticsReport:
    lines: tuple[CosmeticsReportLine, ...] = ()
    sources: tuple[CosmeticsReportSource, ...] = ()
    max_mod_order: int = 0
    main_source_path: str = ""

    @property
    def text(self) -> str:
        if not self.lines:
            return ""
        return "\n".join(line.text for line in self.lines).rstrip() + "\n"




def _report_source_lines(path: str) -> list[str]:
    return _source_span_lines(path)


def _report_find_source_hunk(path: str, *, key: str = "", section: str = "",
                              entry_id: str = "", text_hint: str = "") -> tuple[str, int, int] | None:
    """Fallback source lookup for data lacking captured ruamel spans."""
    lines = _report_source_lines(path)
    if not lines:
        return None
    start, end = 0, len(lines)
    if section:
        header = re.compile(rf"^{re.escape(section)}\s*:\s*(?:#.*)?$")
        starts = [i for i, line in enumerate(lines) if header.match(line.lstrip("\ufeff").rstrip())]
        if len(starts) == 1:
            start = starts[0]
            top = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\s*:")
            end = next((i for i in range(start + 1, len(lines)) if top.match(lines[i].lstrip("\ufeff"))), len(lines))
    if entry_id:
        wanted = str(entry_id).strip().strip("'\"")
        entry_starts = [i for i in range(start + 1, end) if re.match(r"^  -(?:\s|$)", lines[i])]
        for pos, es in enumerate(entry_starts):
            ee = entry_starts[pos + 1] if pos + 1 < len(entry_starts) else end
            block = lines[es:ee]
            if any(re.match(r"^\s*(?:-\s*)?(?:type|id|name)\s*:\s*" + re.escape(wanted) + r"\s*(?:#.*)?$", line) for line in block):
                start, end = es, ee
                break
    key_leaf = str(key or "").split(".")[-1].strip()
    if key_leaf:
        key_re = re.compile(rf"^(\s*)(?:-\s*)?{re.escape(key_leaf)}\s*:(.*)$")
        matches = [(i, key_re.match(lines[i])) for i in range(start, end) if key_re.match(lines[i])]
        if len(matches) == 1:
            line_no, match = matches[0]
            tail = match.group(2).split("#", 1)[0].strip()
            if tail:
                return (str(path), line_no, line_no)
            indent = len(match.group(1).expandtabs(2))
            return (str(path), line_no, _source_block_end(lines, line_no, indent))
    if entry_id:
        wanted = str(entry_id).strip().strip("'\"")
        identity_re = re.compile(r"^\s*(?:-\s*)?(?:type|id|name)\s*:\s*" + re.escape(wanted) + r"\s*(?:#.*)?$")
        hits = [i for i in range(start, end) if identity_re.match(lines[i])]
        if len(hits) == 1:
            return (str(path), hits[0], hits[0])
    return None


class _CosmeticsReportBuilder:
    def __init__(self, max_mod_order: int = 0) -> None:
        self.lines: list[CosmeticsReportLine] = []
        self.max_mod_order = int(max_mod_order)
        self.main_source_path = ""
        self._sources: list[CosmeticsReportSource] = []
        self._source_paths: set[str] = set()

    @staticmethod
    def _report_source(origin: CosmeticOrigin) -> CosmeticsReportSource:
        path = str(origin.path or "")
        file_name = origin.file_name or Path(path).name
        if path.startswith("<builtin:"):
            file_name = origin.mod_name or file_name
        return CosmeticsReportSource(
            path=path,
            file_name=file_name,
            mod_id=str(origin.mod_id or ""),
            mod_name=str(origin.mod_name or ""),
            order=int(origin.order or 0),
        )

    def track(self, origin: CosmeticOrigin | None) -> None:
        if origin is None:
            return
        path = str(origin.path or "")
        if not path or path in self._source_paths:
            return
        self._source_paths.add(path)
        self._sources.append(self._report_source(origin))

    def set_main_source(self, origin: CosmeticOrigin | None) -> None:
        self.track(origin)
        if origin is not None and not self.main_source_path:
            self.main_source_path = str(origin.path or "")

    def segment(self, text: str, *, role: str = "value",
                origin: CosmeticOrigin | None = None,
                hunk: tuple[str, int, int] | None = None,
                entry: CosmeticEntry | None = None,
                field_path: str = "",
                source_position: int = -1) -> CosmeticsReportSegment:
        self.track(origin)
        source_path = str(origin.path or "") if origin is not None else ""
        if hunk is None and entry is not None:
            hunk = _entry_field_hunk(entry, field_path) if field_path else _entry_source_hunk(entry)
        if hunk is None and source_path and not source_path.startswith("<builtin:") and field_path:
            hunk = _report_find_source_hunk(source_path, key=field_path)
        return CosmeticsReportSegment(
            str(text), str(role or "value"), source_path, hunk,
            int(source_position),
        )

    def resource(self, text: str, info, *, role: str = "path",
                 source_position: int = -1) -> CosmeticsReportSegment:
        segment = self.segment(text, role=role, origin=info.origin, hunk=info.hunk,
                               source_position=source_position)
        return replace(segment, source_kind="vanilla" if info.is_vanilla else "")

    @staticmethod
    def plain(text: str, role: str = "separator") -> CosmeticsReportSegment:
        return CosmeticsReportSegment(str(text), role)

    def add_segments(self, *segments: CosmeticsReportSegment) -> None:
        self.lines.append(CosmeticsReportLine(tuple(segments)))

    def add(self, text: str, origin: CosmeticOrigin | None = None,
            *extra_origins: CosmeticOrigin | None,
            source_section: str = "", source_entry_id: str = "",
            source_key: str = "") -> None:
        """Compatibility helper for unsplit/status rows."""
        self.track(origin)
        hunk = None
        path = str(origin.path or "") if origin is not None else ""
        if path and not path.startswith("<builtin:"):
            hunk = _report_find_source_hunk(
                path, key=source_key, section=source_section,
                entry_id=source_entry_id,
            )
        self.add_segments(self.segment(text, origin=origin, hunk=hunk))
        for extra in extra_origins:
            self.track(extra)

    def blank(self) -> None:
        if self.lines and self.lines[-1].text != "":
            self.lines.append(CosmeticsReportLine(()))

    def build(self) -> CosmeticsReport:
        while self.lines and self.lines[-1].text == "":
            self.lines.pop()
        return CosmeticsReport(
            tuple(self.lines), tuple(self._sources), self.max_mod_order,
            self.main_source_path,
        )


def _report_resource_path(value: Any) -> str:
    """Return a compact Resources/... style path without local filesystem roots."""
    text = _format_file_value(value).replace("\\", "/")
    marker = "/Resources/"
    probe = "/" + text.lstrip("/")
    pos = probe.lower().find(marker.lower())
    if pos >= 0:
        return probe[pos + 1:]
    return text


def _report_entry_file_value(entry: CosmeticEntry, wanted_index: Any | None = None) -> Any:
    if wanted_index is None:
        file_single = _value(entry.node, "fileSingle")
        if _has_value(file_single):
            return file_single
    files = _value(entry.node, "files")
    if isinstance(files, Mapping):
        if wanted_index is not None:
            return _lookup_mapping_key(files, wanted_index)
        for preferred in (0, "0"):
            value = _lookup_mapping_key(files, preferred)
            if value is not None:
                return value
        for _key, value in files.items():
            return value
    return None


def _report_entry_file_hunk(entry: CosmeticEntry, wanted_index: Any | None = None) -> tuple[str, int, int] | None:
    if wanted_index is None and _has_value(_value(entry.node, "fileSingle")):
        return _entry_field_hunk(entry, "fileSingle")
    if wanted_index is not None:
        for key_path in (f"files.{wanted_index}", "files"):
            hunk = _entry_field_hunk(entry, key_path)
            if hunk is not None:
                return hunk
    return _entry_field_hunk(entry, "files") or _entry_source_hunk(entry)



@dataclass(frozen=True)
class _ReportResourceInfo:
    path: str = ""
    origin: CosmeticOrigin | None = None
    hunk: tuple[str, int, int] | None = None
    reference_text: str = ""
    entry_hunk: tuple[str, int, int] | None = None
    source_label: str = ""
    location_status: str = ""

    @property
    def filename(self) -> str:
        return Path(str(self.path or "").replace("\\", "/")).name

    @property
    def is_vanilla(self) -> bool:
        return self.source_label in (VANILLA_RESOURCE_LABEL, "Original xcom1", "Original xcom2")


def _resource_source_label(origin: CosmeticOrigin | None) -> str:
    return VANILLA_RESOURCE_LABEL if _origin_is_standard_base(origin) else ""


def _known_native_resource(ref: Any, *, sheet: str | None = None,
                           sound: bool = False, explicit_mod: Any = None) -> _ReportResourceInfo:
    """Attribute only prepared native records, never numbers or names by shape.

    Native preparation already records exact bank bounds and source files.
    This lookup performs no file reads, directory scans or image decoding.
    """
    from . import native_assets
    store = native_assets.ACTIVE
    if store is None:
        return _ReportResourceInfo(reference_text=_fmt_value(ref))
    if explicit_mod and _normalise_mod_alias(explicit_mod) not in {
            _normalise_mod_alias(getattr(store, "game", "")), "vanilla"}:
        return _ReportResourceInfo(reference_text=_fmt_value(ref))
    lookup = ref.get("index") if isinstance(ref, Mapping) else ref
    banks = store.sounds if sound else store.images
    name = str(sheet or lookup)
    info = banks.get(name) or banks.get(name.upper())
    if not info:
        return _ReportResourceInfo(reference_text=_fmt_value(ref))
    path = ""
    if sheet:
        try:
            number = int(lookup)
        except (TypeError, ValueError):
            return _ReportResourceInfo(reference_text=_fmt_value(ref))
        if sound:
            files = info.get("files", {})
            path = files.get(number, files.get(str(number), ""))
            if not path:
                return _ReportResourceInfo(reference_text=_fmt_value(ref))
        else:
            if not 0 <= number < int(info.get("count", 0)):
                return _ReportResourceInfo(reference_text=_fmt_value(ref))
            frames = info.get("frames", ())
            path = frames[number] if number < len(frames) else info.get("path", "")
    else:
        path = info.get("path", "")
    return _ReportResourceInfo(str(path or ""), reference_text=_fmt_value(ref),
        source_label=VANILLA_RESOURCE_LABEL,
        location_status="" if path else (VANILLA_SOUND_LOCATION_STATUS if sound else VANILLA_IMAGE_LOCATION_STATUS))


def _report_entry_file_infos(entry: CosmeticEntry) -> list[_ReportResourceInfo]:
    """Return every fileSingle/files mapping entry without changing its YAML shape."""
    out: list[_ReportResourceInfo] = []
    file_single = _value(entry.node, "fileSingle")
    if _has_value(file_single):
        out.append(_ReportResourceInfo(
            _report_resource_path(file_single), entry.origin,
            _entry_field_hunk(entry, "fileSingle"), "fileSingle",
            _entry_source_hunk(entry), _resource_source_label(entry.origin),
        ))
    files = _value(entry.node, "files")
    if isinstance(files, Mapping):
        for file_index, raw in files.items():
            if not _has_value(raw):
                continue
            out.append(_ReportResourceInfo(
                _report_resource_path(raw), entry.origin,
                _report_entry_file_hunk(entry, file_index), _fmt_value(file_index),
                _entry_source_hunk(entry), _resource_source_label(entry.origin),
            ))
    return out


def _report_entry_file_choice(
    entry: CosmeticEntry,
    wanted_index: Any | None = None,
    *,
    excluded_indexes: Iterable[Any] = (),
) -> tuple[Any, Any, tuple[str, int, int] | None]:
    """Return raw file value, display index and exact extraSprites field hunk."""
    excluded = {str(value).strip() for value in excluded_indexes if _has_value(value)}
    if wanted_index is None:
        file_single = _value(entry.node, "fileSingle")
        if _has_value(file_single):
            return file_single, "fileSingle", _entry_field_hunk(entry, "fileSingle")
    files = _value(entry.node, "files")
    if not isinstance(files, Mapping):
        return None, None, None
    if wanted_index is not None:
        raw = _lookup_mapping_key(files, wanted_index)
        if _has_value(raw):
            return raw, wanted_index, _report_entry_file_hunk(entry, wanted_index)
        return None, None, None
    items = list(files.items())
    usable = [(key, value) for key, value in items if str(key).strip() not in excluded]
    for key, value in usable:
        if str(key).strip() == "0" and _has_value(value):
            return value, key, _report_entry_file_hunk(entry, key)
    for key, value in usable:
        if _has_value(value):
            return value, key, _report_entry_file_hunk(entry, key)
    return None, None, None


def _report_sprite_resource_info(
    index: CosmeticsIndex,
    ref: Any,
    *,
    preferred_sheet: str | None = None,
    mod_filter: Any | None = None,
    strict_sheet: bool = False,
    excluded_indexes: Iterable[Any] = (),
    _explicit_mod: Any = None,
) -> _ReportResourceInfo:
    if not _has_value(ref):
        return _ReportResourceInfo()
    if isinstance(ref, Mapping):
        mod = ref.get("mod") or ref.get("modId") or ref.get("mod_id")
        idx_value = ref.get("index")
        if not _has_value(idx_value):
            return _ReportResourceInfo(reference_text=_fmt_value(ref))
        info = _report_sprite_resource_info(
            index, idx_value, preferred_sheet=preferred_sheet,
            mod_filter=mod or mod_filter, strict_sheet=strict_sheet,
            excluded_indexes=excluded_indexes,
            _explicit_mod=mod or _explicit_mod,
        )
        return replace(info, reference_text=_fmt_value(ref))

    sheet_entries: list[CosmeticEntry] = []
    all_sheet_entries: list[CosmeticEntry] = []
    if preferred_sheet:
        all_sheet_entries = index.extra_sprites_by_type.get(preferred_sheet, [])
        sheet_entries = _entries_for_mod(all_sheet_entries, mod_filter)
        for entry in reversed(sheet_entries):
            raw, used_index, hunk = _report_entry_file_choice(entry, ref)
            if _has_value(raw):
                return _ReportResourceInfo(
                    _report_resource_path(raw), entry.origin, hunk, _fmt_value(ref),
                    _entry_source_hunk(entry), _resource_source_label(entry.origin),
                )
        # A registration may start at 0 and contain hundreds of subdivided
        # frames. An exact files[800] key is not required for frame 800.
        record = _item_sprite_record(index, ref, preferred_sheet, mod_filter)
        if record:
            entry, start, _offset, _sx, _sy, _width, _height, raw = record
            return _ReportResourceInfo(_report_resource_path(raw), entry.origin,
                _report_entry_file_hunk(entry, start), _fmt_value(ref),
                _entry_source_hunk(entry), _resource_source_label(entry.origin))
        if strict_sheet or isinstance(ref, int) or str(ref).lstrip('-').isdigit():
            native = _known_native_resource(ref, sheet=preferred_sheet, explicit_mod=_explicit_mod)
            if native.is_vanilla:
                return native
            return _ReportResourceInfo(reference_text=_fmt_value(ref),
                location_status=f"{preferred_sheet} index unresolved")

    ref_s = _stable_id(ref)
    candidates: list[CosmeticEntry] = []
    candidates.extend(_entries_for_mod(index.extra_sprites_by_single.get(ref_s, []), mod_filter))
    candidates.extend(_entries_for_mod(index.extra_sprites_by_type.get(ref_s, []), mod_filter))
    if not candidates:
        entry = _latest_sprite_entry_for_ref(index, ref, mod_filter=mod_filter)
        if entry is not None:
            candidates.append(entry)
    for entry in reversed(candidates):
        raw, used_index, hunk = _report_entry_file_choice(
            entry, excluded_indexes=excluded_indexes,
        )
        if _has_value(raw):
            return _ReportResourceInfo(
                _report_resource_path(raw), entry.origin, hunk,
                "fileSingle" if used_index == "fileSingle" else _fmt_value(used_index),
                _entry_source_hunk(entry), _resource_source_label(entry.origin),
            )

    path, _note = _sprite_file_for_ref(
        index, ref, preferred_sheet=preferred_sheet,
        mod_filter=mod_filter,
    )
    if path:
        native = _known_native_resource(ref, sheet=preferred_sheet, explicit_mod=_explicit_mod)
        if native.is_vanilla:
            return replace(native, path=_report_resource_path(path))
        return _ReportResourceInfo(
            _report_resource_path(path), None, None, _fmt_value(ref)
        )

    native = _known_native_resource(ref, sheet=preferred_sheet, explicit_mod=_explicit_mod)
    if native.is_vanilla:
        return native
    return _ReportResourceInfo(reference_text=_fmt_value(ref),
        location_status=f"{preferred_sheet} index unresolved" if preferred_sheet else "Resource not resolved")


def _report_sprite_sheet_resource_info(
    index: CosmeticsIndex,
    armor_entry: CosmeticEntry,
    armor: Any,
    sprite_sheet: Any,
) -> _ReportResourceInfo:
    sprite_entry = _latest_sprite_entry_for_ref(
        index, sprite_sheet,
        mod_filter=_field_mod_filter(armor_entry, "spriteSheet"),
    )
    if sprite_entry is None:
        return _report_sprite_resource_info(
            index, sprite_sheet,
            mod_filter=_field_mod_filter(armor_entry, "spriteSheet"),
        )
    normal_index = _armor_tag_value(armor, "NORMAL_SPRITESHEET")
    gib_index = _armor_tag_value(armor, "GIB_SPRITESHEET")
    wanted = normal_index if _has_value(normal_index) else None
    raw, used_index, hunk = _report_entry_file_choice(
        sprite_entry, wanted,
        excluded_indexes=(gib_index,) if not _has_value(normal_index) else (),
    )
    if not _has_value(raw) and not _has_value(normal_index):
        raw, used_index, hunk = _report_entry_file_choice(sprite_entry)
    if not _has_value(raw):
        source_label = _resource_source_label(sprite_entry.origin)
        return _ReportResourceInfo(
            reference_text=_fmt_value(sprite_sheet),
            source_label=source_label,
            location_status=(
                VANILLA_IMAGE_LOCATION_STATUS if source_label else ""
            ),
        )
    return _ReportResourceInfo(
        _report_resource_path(raw), sprite_entry.origin, hunk,
        "fileSingle" if used_index == "fileSingle" else _fmt_value(used_index),
        _entry_source_hunk(sprite_entry),
        _resource_source_label(sprite_entry.origin),
    )


def _report_sprite_sheet_resource_infos(
    index: CosmeticsIndex,
    armor_entry: CosmeticEntry,
    sprite_sheet: Any,
) -> tuple[_ReportResourceInfo, ...]:
    """Return the complete extraSprites file mapping for an armor spriteSheet."""
    sprite_entry = _latest_sprite_entry_for_ref(
        index, sprite_sheet,
        mod_filter=_field_mod_filter(armor_entry, "spriteSheet"),
    )
    if sprite_entry is not None:
        infos = _report_entry_file_infos(sprite_entry)
        if infos:
            return tuple(infos)
    fallback = _report_sprite_resource_info(
        index, sprite_sheet,
        mod_filter=_field_mod_filter(armor_entry, "spriteSheet"),
    )
    return (fallback,) if (fallback.path or fallback.source_label or fallback.location_status) else ()


def _report_sound_resource_info(
    index: CosmeticsIndex,
    ref: Any,
    *,
    preferred_sheet: str = "BATTLE.CAT",
    mod_filter: Any | None = None,
) -> _ReportResourceInfo:
    if not _has_value(ref) or _is_disabled_index(ref):
        return _ReportResourceInfo(reference_text=_fmt_value(ref))

    explicit_mod = None
    lookup = ref
    if isinstance(ref, Mapping):
        lookup = ref.get("index")
        explicit_mod = ref.get("mod") or ref.get("modId") or ref.get("mod_id")
        if not _has_value(lookup):
            return _ReportResourceInfo(reference_text=_fmt_value(ref))
    effective_filter = explicit_mod or mod_filter

    def resolve_index(entries: Iterable[CosmeticEntry]) -> _ReportResourceInfo | None:
        for entry in reversed(entries):
            raw, _used_index, hunk = _report_entry_file_choice(entry, lookup)
            if _has_value(raw):
                return _ReportResourceInfo(
                    _report_resource_path(raw), entry.origin, hunk,
                    _fmt_value(ref), _entry_source_hunk(entry),
                    _resource_source_label(entry.origin),
                )
        return None

    info = resolve_index(_extra_sound_sheet_entries(index, preferred_sheet, effective_filter))
    if info is None and not explicit_mod and _has_value(mod_filter):
        info = resolve_index(_extra_sound_sheet_entries(index, preferred_sheet, None))
    if info is not None:
        return info

    ref_s = _stable_id(lookup)

    def symbolic_groups(filter_value: Any | None) -> list[list[CosmeticEntry]]:
        return [
            _entries_for_mod(index.extra_sounds_by_single.get(ref_s, []), filter_value),
            _entries_for_mod(index.extra_sounds_by_type.get(ref_s, []), filter_value),
        ]

    groups = symbolic_groups(effective_filter)
    if not explicit_mod and _has_value(mod_filter):
        groups.extend(symbolic_groups(None))
    seen_entries: set[int] = set()
    for entries in groups:
        for entry in reversed(entries):
            marker = id(entry)
            if marker in seen_entries:
                continue
            seen_entries.add(marker)
            raw, used_index, hunk = _report_entry_file_choice(entry)
            if _has_value(raw):
                return _ReportResourceInfo(
                    _report_resource_path(raw), entry.origin, hunk,
                    "fileSingle" if used_index == "fileSingle" else _fmt_value(used_index),
                    _entry_source_hunk(entry), _resource_source_label(entry.origin),
                )
    native = _known_native_resource(lookup, sheet=preferred_sheet, sound=True, explicit_mod=explicit_mod)
    if native.is_vanilla:
        return replace(native, reference_text=_fmt_value(ref))
    return _ReportResourceInfo(reference_text=_fmt_value(ref),
        location_status=f"{preferred_sheet} index unresolved")

def _report_language_value(
    index: CosmeticsIndex,
    key: Any,
) -> tuple[str, CosmeticOrigin | None, tuple[str, int, int] | None]:
    ident = _stable_id(key).strip()
    if not ident:
        return "", None, None
    raw, origin = _language_lookup(index, ident)
    return (
        _game_text_to_plain(raw) if raw else "",
        origin,
        index.language_string_hunks.get(ident),
    )

def _report_sprite_resource(
    index: CosmeticsIndex,
    ref: Any,
    *,
    preferred_sheet: str | None = None,
    mod_filter: Any | None = None,
    strict_sheet: bool = False,
) -> tuple[str, CosmeticOrigin | None, tuple[str, int, int] | None]:
    info = _report_sprite_resource_info(
        index, ref, preferred_sheet=preferred_sheet, mod_filter=mod_filter,
        strict_sheet=strict_sheet,
    )
    return info.path, info.origin, info.hunk


def _report_sound_resource(
    index: CosmeticsIndex,
    ref: Any,
    *,
    preferred_sheet: str = "BATTLE.CAT",
    mod_filter: Any | None = None,
) -> tuple[str, CosmeticOrigin | None, tuple[str, int, int] | None]:
    info = _report_sound_resource_info(
        index, ref, preferred_sheet=preferred_sheet, mod_filter=mod_filter,
    )
    return info.path, info.origin, info.hunk


def _report_ref_values(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return [item for item in value if _has_value(item)]
    return [value] if _has_value(value) else []


def _report_inline_values(value: Any) -> str:
    values = _report_ref_values(value)
    return ", ".join(_fmt_value(item) for item in values)


def _report_field_origin(entry: CosmeticEntry | None, field_name: str) -> CosmeticOrigin | None:
    return _field_origin(entry, field_name) if entry is not None else None


def _report_sprite_mod_filter(entry: CosmeticEntry | None, field_name: str) -> str:
    origin = _report_field_origin(entry, field_name)
    if _origin_is_standard_base(origin):
        return ""
    return _field_mod_filter(entry, field_name) if entry is not None else ""


def _report_corpse_entries_for_armor(index: CosmeticsIndex, armor: Any) -> list[CosmeticEntry]:
    entries: list[CosmeticEntry] = []
    seen: set[tuple[str, str]] = set()
    # corpseItem is a fallback definition only.  When corpseBattle or corpseGeo
    # exists, do not resolve corpseItem graphics into the Details report either.
    corpse_battle = _armor_value(armor, "corpseBattle")
    corpse_geo = _armor_value(armor, "corpseGeo")
    field_names = ("corpseBattle", "corpseGeo") if (
        _has_value(corpse_battle) or _has_value(corpse_geo)
    ) else ("corpseItem",)
    for field_name in field_names:
        value = _armor_value(armor, field_name)
        for _label, target in _iter_visual_reference_targets(value):
            entry = index.items.get(_stable_id(target))
            if entry is None:
                continue
            key = (entry.id, entry.origin.path)
            if key not in seen:
                seen.add(key)
                entries.append(entry)
    if not entries:
        fallback, _item_id, _source = _corpse_item_target_for_armor(index, armor)
        if fallback is not None:
            entries.append(fallback)
    return entries


def _report_add_resolved_ref(
    builder: _CosmeticsReportBuilder,
    index: CosmeticsIndex,
    *,
    label: str,
    ref: Any,
    owner_entry: CosmeticEntry | None,
    preferred_sheet: str | None = None,
    mod_filter: Any | None = None,
    indent: str = "",
    source_section: str = "",
) -> None:
    values = _report_ref_values(ref)
    for value in values:
        path, resource_origin, resource_hunk = _report_sprite_resource(
            index, value, preferred_sheet=preferred_sheet, mod_filter=mod_filter,
        )
        text = f"{indent}{label}: {_fmt_value(value)}"
        if path:
            text += f" -> {path}"
        source_entry = _report_field_source_entry(owner_entry, label)
        builder.add(
            text, _report_field_origin(owner_entry, label), resource_origin,
            source_section=source_section,
            source_entry_id=(source_entry.id if source_entry is not None else ""),
            source_key=label,
        )


def _report_collect_weapon_items(index: CosmeticsIndex, value: Any) -> list[str]:
    """Resolve item ids and weaponSet ids from any built-in weapon field shape."""
    parsed = _parse_row_yaml_value(value)
    out: list[str] = []
    resolving_sets: set[str] = set()

    def add_item(item_id: str) -> None:
        if item_id in index.items and item_id not in out:
            out.append(item_id)

    def walk(obj: Any) -> None:
        if isinstance(obj, Mapping):
            for key, child in obj.items():
                walk(key)
                walk(child)
            return
        if isinstance(obj, (list, tuple, set)):
            for child in obj:
                walk(child)
            return
        if not isinstance(obj, str):
            return
        ident = obj.strip()
        if not ident:
            return
        if ident in index.items:
            add_item(ident)
            return
        if ident in index.weapon_sets and ident not in resolving_sets:
            resolving_sets.add(ident)
            set_entry = index.weapon_sets[ident]
            walk(_value(set_entry.node, "weapons"))
            resolving_sets.discard(ident)

    walk(parsed)
    return out


def _report_item_string(index: CosmeticsIndex, item_entry: CosmeticEntry, item_id: str) -> tuple[str, str, CosmeticOrigin | None]:
    name_key = _value(item_entry.node, "name")
    if not _has_value(name_key):
        name_key = item_id
    text, origin = _language_lookup(index, name_key)
    return _stable_id(name_key), (_game_text_to_plain(text) if text else ""), origin


def _report_item_visual_ref(item_entry: CosmeticEntry) -> tuple[str, Any, str]:
    for key, sheet in (
        ("bigSprite", "BIGOBS.PCK"),
        ("customItemPreviewIndex", "CustomItemPreviews"),
        ("floorSprite", "FLOOROB.PCK"),
        ("handSprite", "HANDOB.PCK"),
        ("specialIconSprite", "SPICONS.DAT"),
    ):
        value = _value(item_entry.node, key)
        if _has_value(value):
            return key, value, sheet
    return "", None, ""


# Stable global source positions used only by the Visual Details report.
#
# Position is deliberately independent of the sources present for one unit.
# If an optional position is absent, its palette slot remains skipped.  When a
# later segment resolves to a source already seen at an earlier position, that
# source keeps its original colour and the later slot is likewise skipped.
# Repeated logical blocks (items, sounds, corpse visuals) reuse their semantic
# positions; distinct sources in one repeated position are assigned otherwise
# unused Details colours before any colour is reused.
_DETAILS_SOURCE_POSITION_KEYS: tuple[str, ...] = (
    "armor.spriteSheet.field",
    "armor.spriteSheet.reference",
    "armor.spriteSheet.language",
    "armor.spriteSheet.resource",
    "armor.drawingRoutine.field",
    "armor.constantAnimation.field",
    "armor.drawBubbles.field",
    "armor.forcedTorso.field",
    "armor.spriteInv.field",
    "armor.spriteInv.reference",
    "armor.spriteInv.language",
    "armor.spriteInv.resource",
    "armor.customArmorPreviewIndex.field",
    "armor.customArmorPreviewIndex.language",
    "armor.customArmorPreviewIndex.resource",
    "armor.layersDefaultPrefix.field",
    "armor.layersSpecificPrefix.field",
    "armor.layersDefinition.field",
    "corpse.corpseBattle.field",
    "corpse.corpseBattle.language",
    "corpse.corpseGeo.field",
    "corpse.corpseGeo.language",
    "corpse.corpseItem.field",
    "corpse.corpseItem.language",
    "corpse.bigSprite.field",
    "corpse.bigSprite.resource",
    "corpse.floorSprite.field",
    "corpse.floorSprite.resource",
    "corpse.handSprite.field",
    "corpse.handSprite.resource",
    "corpse.specialIconSprite.field",
    "corpse.specialIconSprite.resource",
    "corpse.customItemPreviewIndex.field",
    "corpse.customItemPreviewIndex.resource",
    "corpse.tags.bigob.field",
    "corpse.tags.bigob.resource",
    "corpse.tags.floorob.field",
    "corpse.tags.floorob.resource",
    "armor.deathFrames.field",
    "armor.gibs.bigob.field",
    "armor.gibs.bigob.resource",
    "armor.gibs.floorob.field",
    "armor.gibs.floorob.resource",
    "armor.gibs.spritesheet.field",
    "armor.gibs.spritesheet.resource",
    "armor.gibs.other.field",
    "armor.gibs.other.resource",
    "unit.moveSound.field",
    "unit.moveSound.resource",
    "unit.deathSound.field",
    "unit.deathSound.resource",
    "unit.aggroSound.field",
    "unit.aggroSound.resource",
    "unit.berserkSound.field",
    "unit.berserkSound.resource",
    "unit.panicSound.field",
    "unit.panicSound.resource",
    "unit.selectUnitSound.field",
    "unit.selectUnitSound.resource",
    "unit.startMovingSound.field",
    "unit.startMovingSound.resource",
    "unit.selectWeaponSound.field",
    "unit.selectWeaponSound.resource",
    "unit.annoyedSound.field",
    "unit.annoyedSound.resource",
    "armor.deathMale.field",
    "armor.deathMale.resource",
    "armor.deathFemale.field",
    "armor.deathFemale.resource",
    "armor.selectUnitMale.field",
    "armor.selectUnitMale.resource",
    "armor.selectUnitFemale.field",
    "armor.selectUnitFemale.resource",
    "armor.startMovingMale.field",
    "armor.startMovingMale.resource",
    "armor.startMovingFemale.field",
    "armor.startMovingFemale.resource",
    "armor.selectWeaponMale.field",
    "armor.selectWeaponMale.resource",
    "armor.selectWeaponFemale.field",
    "armor.selectWeaponFemale.resource",
    "armor.annoyedMale.field",
    "armor.annoyedMale.resource",
    "armor.annoyedFemale.field",
    "armor.annoyedFemale.resource",
    "items.entry",
    "items.language",
    "items.visual.field",
    "items.visual.resource",
    "ufopedia.article",
    "ufopedia.language",
    "ufopedia.image.resource",
)
_DETAILS_SOURCE_POSITIONS: dict[str, int] = {
    key: position for position, key in enumerate(_DETAILS_SOURCE_POSITION_KEYS)
}


def _details_source_position(key: str) -> int:
    """Return one stable Visual Details position, failing loudly in tests."""
    return _DETAILS_SOURCE_POSITIONS[str(key)]


def cosmetics_report_data_for_row(
    index: CosmeticsIndex | None,
    row: Mapping[str, Any] | None,
    *, include_sounds: bool = True,
) -> CosmeticsReport:
    """Build the compact Details report while preserving source YAML shapes."""
    from .resolved_visuals import authored_index
    index = authored_index(index)
    if row is not None:
        row = dict(row)
        for field in row.get('_engine_default_keys', ()):
            row.pop(field, None)
    builder = _CosmeticsReportBuilder(
        max(0, len(index.resource_roots) - 1) if index is not None else 0
    )
    if index is None:
        builder.add("Load a mod to build the cosmetics metadata index.")
        return builder.build()
    if not row:
        builder.add("Select a unit row to resolve cosmetic resources.")
        return builder.build()

    unit_id = _stable_id(row.get("type"))
    unit_entry = index.units.get(unit_id)
    armor_id = _stable_id(row.get("armor"))
    armor_entry = index.armors.get(armor_id) if armor_id else None
    armor = armor_entry.node if armor_entry is not None else {}
    builder.set_main_source(unit_entry.origin if unit_entry is not None else (
        armor_entry.origin if armor_entry is not None else None
    ))

    def field_source(entry: CosmeticEntry | None, key: str):
        root = str(key or "").split(".", 1)[0]
        source_entry = _report_field_source_entry(entry, root)
        origin = _report_field_origin(entry, root)
        hunk = _entry_field_hunk(source_entry, key)
        return source_entry, origin, hunk

    def source_segment(text: str, entry: CosmeticEntry | None, key: str,
                       *, role: str = "value",
                       position_key: str) -> CosmeticsReportSegment:
        _source_entry, origin, hunk = field_source(entry, key)
        return builder.segment(
            text, role=role, origin=origin, hunk=hunk,
            source_position=_details_source_position(position_key),
        )

    def resource_segment(text: str, info: _ReportResourceInfo,
                         *, role: str = "path",
                         position_key: str) -> CosmeticsReportSegment:
        return builder.resource(
            text, info, role=role,
            source_position=_details_source_position(position_key),
        )

    def resource_attribution_segments(
        info: _ReportResourceInfo,
    ) -> list[CosmeticsReportSegment]:
        if not info.location_status or info.path:
            return []
        return [builder.plain(" — "), builder.resource(info.location_status, info, role="status")]

    def name_segments(name_key: Any, *, position_key: str) -> list[CosmeticsReportSegment]:
        name, origin, hunk = _report_language_value(index, name_key)
        if not name:
            return []
        return [builder.plain(" - "), builder.segment(
            name, role="string", origin=origin, hunk=hunk,
            source_position=_details_source_position(position_key),
        )]

    def resource_mapping_line(
        info: _ReportResourceInfo, *, indent: str = "  ",
        position_key: str,
    ) -> None:
        """Render extraSprites/extraSounds exactly as fileSingle or files mapping syntax."""
        if not info.path and not info.source_label and not info.location_status:
            return
        reference = info.reference_text or "fileSingle"
        segments = [
            builder.plain(indent),
            resource_segment(
                reference, info, role="index", position_key=position_key,
            ) if info.path else builder.plain(reference, role="index"),
            builder.plain(": "),
        ]
        if info.path:
            segments.append(resource_segment(
                info.path, info, role="path", position_key=position_key,
            ))
            segments.extend(resource_attribution_segments(info))
        else:
            segments.append(builder.resource(info.location_status or "Resource not resolved", info, role="status"))
        builder.add_segments(*segments)

    def resource_dash_line(
        info: _ReportResourceInfo,
        *,
        indent: str = "  ",
        reference_entry: CosmeticEntry | None = None,
        reference_key: str = "",
        reference_text: str | None = None,
        reference_position_key: str,
        resource_position_key: str,
    ) -> None:
        """Render one logical reference and its resource path with split provenance.

        The numeric/index reference belongs to the item/corpse/etc. field that
        contains it, while the path belongs to the extraSprites/extraSounds
        mapping that resolves it. Keeping those segments separate prevents an
        item bigSprite index from incorrectly opening the extraSprites hunk.
        """
        if not info.path and not info.source_label and not info.location_status:
            return
        reference = info.reference_text if reference_text is None else reference_text
        segments = [builder.plain(indent)]
        if reference:
            if reference_entry is not None and reference_key:
                segments.append(source_segment(
                    reference, reference_entry, reference_key, role="index",
                    position_key=reference_position_key,
                ))
            else:
                segments.append(resource_segment(
                    reference, info, role="index",
                    position_key=resource_position_key,
                ))
            segments.append(builder.plain(" - "))
        if info.path:
            segments.append(resource_segment(
                info.path, info, role="path",
                position_key=resource_position_key,
            ))
            segments.extend(resource_attribution_segments(info))
        else:
            segments.append(builder.resource(info.location_status or "Resource not resolved", info, role="status"))
        builder.add_segments(*segments)

    def add_plain_group(
        label: str,
        entries: list[tuple[Any, CosmeticEntry | None, str, Any]],
        *, field_position_key: str, language_position_key: str | None = None,
    ) -> None:
        """Show a logical key once and list all of its values without resource duplication."""
        if not entries:
            return
        if len(entries) == 1:
            value, entry, key, name_key = entries[0]
            segments = [
                source_segment(
                    f"{label}:", entry, key, role="key",
                    position_key=field_position_key,
                ),
                builder.plain(" "),
                source_segment(
                    _fmt_value(value), entry, key,
                    position_key=field_position_key,
                ),
            ]
            if language_position_key is not None:
                segments.extend(name_segments(
                    value if name_key is None else name_key,
                    position_key=language_position_key,
                ))
            builder.add_segments(*segments)
            return
        first_entry, first_key = entries[0][1], entries[0][2]
        builder.add_segments(source_segment(
            f"{label}:", first_entry, first_key, role="key",
            position_key=field_position_key,
        ))
        for value, entry, key, name_key in entries:
            segments = [builder.plain("  "), source_segment(
                _fmt_value(value), entry, key,
                position_key=field_position_key,
            )]
            if language_position_key is not None:
                segments.extend(name_segments(
                    value if name_key is None else name_key,
                    position_key=language_position_key,
                ))
            builder.add_segments(*segments)

    def add_inline_resource_group(
        label: str,
        entries: list[tuple[Any, CosmeticEntry | None, str, _ReportResourceInfo | None]],
        *, field_position_key: str, resource_position_key: str,
    ) -> None:
        """Keep corpse/item-style key, reference and resolved path on one compact row."""
        if not entries:
            return
        if len(entries) == 1:
            value, entry, key, info = entries[0]
            segments = [
                source_segment(
                    f"{label}:", entry, key, role="key",
                    position_key=field_position_key,
                ),
                builder.plain(" "),
                source_segment(
                    _fmt_value(value), entry, key,
                    position_key=field_position_key,
                ),
            ]
            if info is not None and (info.path or info.source_label or info.location_status):
                segments.append(builder.plain(" - "))
                if info.path:
                    segments.append(resource_segment(
                        info.path, info, role="path",
                        position_key=resource_position_key,
                    ))
                    segments.extend(resource_attribution_segments(info))
                else:
                    segments.append(builder.resource(info.location_status or "Resource not resolved", info, role="status"))
            builder.add_segments(*segments)
            return
        first_entry, first_key = entries[0][1], entries[0][2]
        builder.add_segments(source_segment(
            f"{label}:", first_entry, first_key, role="key",
            position_key=field_position_key,
        ))
        for value, entry, key, info in entries:
            segments = [builder.plain("  "), source_segment(
                _fmt_value(value), entry, key,
                position_key=field_position_key,
            )]
            if info is not None and (info.path or info.source_label or info.location_status):
                segments.append(builder.plain(" - "))
                if info.path:
                    segments.append(resource_segment(
                        info.path, info, role="path",
                        position_key=resource_position_key,
                    ))
                    segments.extend(resource_attribution_segments(info))
                else:
                    segments.append(builder.resource(info.location_status or "Resource not resolved", info, role="status"))
            builder.add_segments(*segments)

    def add_sound_group(
        labels: list[tuple[str, CosmeticEntry | None, str]],
        refs: list[Any],
    ) -> None:
        if not labels or not refs:
            return
        header: list[CosmeticsReportSegment] = []
        for position, (label, entry, key) in enumerate(labels):
            if position:
                header.append(builder.plain(", "))
            header.append(source_segment(
                label, entry, key, role="key",
                position_key=f"{label}.field",
            ))
        header.append(builder.plain(":"))
        builder.add_segments(*header)
        owner_entry, owner_key = labels[0][1], labels[0][2]
        owner_mod_filter = _field_mod_filter(owner_entry, owner_key) if owner_entry is not None else ""
        for ref in refs:
            info = _report_sound_resource_info(
                index, ref, mod_filter=owner_mod_filter or None,
            )
            segments = [builder.plain("  "), source_segment(
                _fmt_value(ref), owner_entry, owner_key,
                position_key=f"{labels[0][0]}.field",
            )]
            if info.path:
                segments.extend((builder.plain(" - "), resource_segment(
                    info.path, info, role="path",
                    position_key=f"{labels[0][0]}.resource",
                )))
                segments.extend(resource_attribution_segments(info))
            elif info.source_label or info.location_status:
                segments.extend((builder.plain(" - "), builder.resource(info.location_status or "Resource not resolved", info, role="status")))
            builder.add_segments(*segments)

    def add_section(build_fn) -> None:
        before = len(builder.lines)
        build_fn()
        if len(builder.lines) > before and before > 0:
            builder.lines.insert(before, CosmeticsReportLine(()))

    def build_armor_visuals() -> None:
        if not armor_id:
            builder.add("armor: <not set>")
            return
        if armor_entry is None:
            builder.add(f"armor: {armor_id} (not found)")
            return
        sprite_sheet = _armor_value(armor, "spriteSheet")
        if _has_value(sprite_sheet):
            infos = _report_sprite_sheet_resource_infos(index, armor_entry, sprite_sheet)
            link_info = infos[0] if infos else _ReportResourceInfo()
            sheet_segments = [
                source_segment(
                    "spriteSheet:", armor_entry, "spriteSheet", role="key",
                    position_key="armor.spriteSheet.field",
                ),
                builder.plain(" "),
            ]
            if link_info.origin is not None and (link_info.entry_hunk or link_info.hunk):
                sheet_segments.append(builder.segment(
                    _fmt_value(sprite_sheet), role="value",
                    origin=link_info.origin, hunk=link_info.entry_hunk or link_info.hunk,
                    source_position=_details_source_position("armor.spriteSheet.reference"),
                ))
            else:
                sheet_segments.append(source_segment(
                    _fmt_value(sprite_sheet), armor_entry, "spriteSheet",
                    position_key="armor.spriteSheet.reference",
                ))
            sheet_segments.extend(name_segments(
                unit_id, position_key="armor.spriteSheet.language",
            ))
            builder.add_segments(*sheet_segments)
            for info in infos:
                resource_mapping_line(
                    info, position_key="armor.spriteSheet.resource",
                )
        for key in ("drawingRoutine", "constantAnimation", "drawBubbles", "forcedTorso"):
            value = _armor_value(armor, key)
            if _has_value(value):
                add_plain_group(
                    key, [(value, armor_entry, key, None)],
                    field_position_key=f"armor.{key}.field",
                )
        sprite_inv = _armor_value(armor, "spriteInv")
        if _has_value(sprite_inv):
            info = _report_sprite_resource_info(
                index, sprite_inv,
                mod_filter=_report_sprite_mod_filter(armor_entry, "spriteInv") or None,
            )
            segments = [
                source_segment(
                    "spriteInv:", armor_entry, "spriteInv", role="key",
                    position_key="armor.spriteInv.field",
                ),
                builder.plain(" "),
            ]
            if info.origin is not None and (info.entry_hunk or info.hunk):
                segments.append(builder.segment(
                    _fmt_value(sprite_inv), role="value", origin=info.origin,
                    hunk=info.entry_hunk or info.hunk,
                    source_position=_details_source_position("armor.spriteInv.reference"),
                ))
            else:
                segments.append(source_segment(
                    _fmt_value(sprite_inv), armor_entry, "spriteInv",
                    position_key="armor.spriteInv.reference",
                ))
            segments.extend(name_segments(
                unit_id, position_key="armor.spriteInv.language",
            ))
            builder.add_segments(*segments)
            resource_mapping_line(
                info, position_key="armor.spriteInv.resource",
            )
        custom_preview = _armor_value(armor, "customArmorPreviewIndex")
        if _has_value(custom_preview):
            info = _report_sprite_resource_info(
                index, custom_preview, preferred_sheet="CustomArmorPreviews",
                mod_filter=_report_sprite_mod_filter(armor_entry, "customArmorPreviewIndex") or None,
            )
            add_plain_group(
                "customArmorPreviewIndex",
                [(custom_preview, armor_entry, "customArmorPreviewIndex", unit_id)],
                field_position_key="armor.customArmorPreviewIndex.field",
                language_position_key="armor.customArmorPreviewIndex.language",
            )
            resource_mapping_line(
                info, position_key="armor.customArmorPreviewIndex.resource",
            )
        for key in ("layersDefaultPrefix", "layersSpecificPrefix", "layersDefinition"):
            value = _armor_value(armor, key)
            if _has_value(value):
                add_plain_group(
                    key, [(value, armor_entry, key, None)],
                    field_position_key=f"armor.{key}.field",
                )

    build_armor_visuals()

    def build_corpses_and_gibs() -> None:
        if armor_entry is None:
            return
        corpse_battle = _armor_value(armor, "corpseBattle")
        corpse_geo = _armor_value(armor, "corpseGeo")
        corpse_item = _armor_value(armor, "corpseItem")
        for label, value in (("corpseBattle", corpse_battle), ("corpseGeo", corpse_geo)):
            refs = _report_ref_values(value)
            if refs:
                add_plain_group(
                    label, [(ref, armor_entry, label, ref) for ref in refs],
                    field_position_key=f"corpse.{label}.field",
                    language_position_key=f"corpse.{label}.language",
                )
        if not _has_value(corpse_battle) and not _has_value(corpse_geo) and _has_value(corpse_item):
            refs = _report_ref_values(corpse_item)
            add_plain_group(
                "corpseItem", [(ref, armor_entry, "corpseItem", ref) for ref in refs],
                field_position_key="corpse.corpseItem.field",
                language_position_key="corpse.corpseItem.language",
            )

        visual_groups: dict[str, list[tuple[Any, CosmeticEntry | None, str, _ReportResourceInfo | None]]] = {}
        for corpse_entry in _report_corpse_entries_for_armor(index, armor):
            for key, sheet in (
                ("bigSprite", "BIGOBS.PCK"), ("floorSprite", "FLOOROB.PCK"),
                ("handSprite", "HANDOB.PCK"), ("specialIconSprite", "SPICONS.DAT"),
                ("customItemPreviewIndex", "CustomItemPreviews"),
            ):
                value = _value(corpse_entry.node, key)
                for ref in _report_ref_values(value):
                    visual_groups.setdefault(key, []).append((
                        ref, corpse_entry, key,
                        _report_sprite_resource_info(
                            index, ref, preferred_sheet=sheet,
                            mod_filter=_report_sprite_mod_filter(corpse_entry, key) or None,
                        ),
                    ))
            tags = _value(corpse_entry.node, "tags")
            if isinstance(tags, Mapping):
                for tag_key, tag_value in tags.items():
                    upper = str(tag_key).upper()
                    sheet = "BIGOBS.PCK" if "BIGOB" in upper else ("FLOOROB.PCK" if "FLOOROB" in upper else "")
                    if not sheet:
                        continue
                    for ref in _report_ref_values(tag_value):
                        visual_groups.setdefault(f"tags.{tag_key}", []).append((
                            ref, corpse_entry, f"tags.{tag_key}",
                            _report_sprite_resource_info(index, ref, preferred_sheet=sheet, strict_sheet=True),
                        ))
        for label, entries in visual_groups.items():
            if label.startswith("tags."):
                upper = label.upper()
                prefix = "corpse.tags.bigob" if "BIGOB" in upper else "corpse.tags.floorob"
            else:
                prefix = f"corpse.{label}"
            add_inline_resource_group(
                label, entries,
                field_position_key=f"{prefix}.field",
                resource_position_key=f"{prefix}.resource",
            )

        death_frames = _armor_value(armor, "deathFrames")
        if _has_value(death_frames):
            add_plain_group(
                "deathFrames",
                [(_report_inline_values(death_frames), armor_entry, "deathFrames", None)],
                field_position_key="armor.deathFrames.field",
            )

        tag_groups: dict[str, list[tuple[Any, CosmeticEntry | None, str, _ReportResourceInfo | None]]] = {}
        # GIB_SPRITESHEET files are already listed faithfully under spriteSheet.
        for tag_key, tag_value in _gibs_detail_tags(armor):
            upper = tag_key.upper()
            if upper == "GIB_SPRITESHEET":
                continue
            for ref in _report_ref_values(tag_value):
                if "BIGOB" in upper:
                    info = _report_sprite_resource_info(index, ref, preferred_sheet="BIGOBS.PCK", strict_sheet=True)
                elif "FLOOROB" in upper:
                    info = _report_sprite_resource_info(index, ref, preferred_sheet="FLOOROB.PCK", strict_sheet=True)
                elif "SPRITESHEET" in upper:
                    info = _report_sprite_resource_info(index, ref,
                        preferred_sheet=_stable_id(_armor_value(armor, "spriteSheet")), strict_sheet=True,
                        mod_filter=_field_mod_filter(armor_entry, "spriteSheet"))
                else:
                    info = _ReportResourceInfo(reference_text=_fmt_value(ref))
                tag_groups.setdefault(f"tags.{tag_key}", []).append((ref, armor_entry, f"tags.{tag_key}", info))
        for label, entries in tag_groups.items():
            upper = label.upper()
            if "BIGOB" in upper:
                prefix = "armor.gibs.bigob"
            elif "FLOOROB" in upper:
                prefix = "armor.gibs.floorob"
            elif "SPRITESHEET" in upper:
                prefix = "armor.gibs.spritesheet"
            else:
                prefix = "armor.gibs.other"
            add_inline_resource_group(
                label, entries,
                field_position_key=f"{prefix}.field",
                resource_position_key=f"{prefix}.resource",
            )

    add_section(build_corpses_and_gibs)

    def build_sounds() -> None:
        for key in (
            "moveSound", "deathSound", "aggroSound", "berserkSound", "panicSound",
            "selectUnitSound", "startMovingSound", "selectWeaponSound", "annoyedSound",
        ):
            refs = _report_ref_values(_sound_value_from_row(row, key))
            if refs:
                add_sound_group([(f"unit.{key}", unit_entry, key)], refs)

        if armor_entry is None:
            return
        for male_key, female_key in (
            ("deathMale", "deathFemale"),
            ("selectUnitMale", "selectUnitFemale"),
            ("startMovingMale", "startMovingFemale"),
            ("selectWeaponMale", "selectWeaponFemale"),
            ("annoyedMale", "annoyedFemale"),
        ):
            male_refs = _report_ref_values(_armor_value(armor, male_key))
            female_refs = _report_ref_values(_armor_value(armor, female_key))
            if male_refs and female_refs and [
                _fmt_value(ref) for ref in male_refs
            ] == [_fmt_value(ref) for ref in female_refs]:
                add_sound_group([
                    (f"armor.{male_key}", armor_entry, male_key),
                    (f"armor.{female_key}", armor_entry, female_key),
                ], male_refs)
                continue
            if male_refs:
                add_sound_group([(f"armor.{male_key}", armor_entry, male_key)], male_refs)
            if female_refs:
                add_sound_group([(f"armor.{female_key}", armor_entry, female_key)], female_refs)

    if include_sounds:add_section(build_sounds)

    def build_items() -> None:
        unique_item_ids: list[str] = []
        def append_weapon_value(value: Any) -> None:
            for item_id in _report_collect_weapon_items(index, value):
                if item_id not in unique_item_ids:
                    unique_item_ids.append(item_id)
        for key in ("meleeWeapon", "psiWeapon", "builtInWeapons", "builtinWeapons", "builtinweapons", "builtInWeaponSets", "weightedBuiltInWeaponSets"):
            append_weapon_value(_row_lookup_value(row, key))
        if armor_entry is not None:
            for key in ("builtInWeapons", "builtinWeapons", "builtinweapons", "builtInWeaponSets", "weightedBuiltInWeaponSets"):
                append_weapon_value(_armor_value(armor, key))
        for choice in _builtin_weapon_choices(index, row, armor if armor_entry is not None else None):
            append_weapon_value(list(choice.item_ids))
            if choice.set_id:
                append_weapon_value(choice.set_id)
        for item_id in unique_item_ids:
            item_entry = index.items.get(item_id)
            if item_entry is None:
                continue
            name_key, name_text, string_origin = _report_item_string(index, item_entry, item_id)
            item_hunk = _entry_field_hunk(item_entry, "type") or _entry_source_hunk(item_entry)
            segments = [builder.segment(
                item_id, role="identifier", origin=item_entry.origin, hunk=item_hunk,
                source_position=_details_source_position("items.entry"),
            )]
            if name_text:
                segments.extend((builder.plain(" - "), builder.segment(
                    name_text, role="string", origin=string_origin,
                    hunk=index.language_string_hunks.get(name_key),
                    source_position=_details_source_position("items.language"),
                )))
            builder.add_segments(*segments)
            sprite_key, sprite_ref, sheet = _report_item_visual_ref(item_entry)
            if sprite_key:
                info = _report_sprite_resource_info(
                    index, sprite_ref, preferred_sheet=sheet,
                    mod_filter=_report_sprite_mod_filter(item_entry, sprite_key) or None,
                )
                resource_dash_line(
                    info,
                    reference_entry=item_entry,
                    reference_key=sprite_key,
                    reference_text=_fmt_value(sprite_ref),
                    reference_position_key="items.visual.field",
                    resource_position_key="items.visual.resource",
                )

    add_section(build_items)

    def build_ufopedia() -> None:
        matches = list(_codex_requirement_matches(index, row, armor if armor_entry is not None else {}))
        for article_entry, image_id, _matched_requirement in matches:
            article_id = _stable_id(_value(article_entry.node, "id"))
            article_hunk = _entry_field_hunk(article_entry, "id") or _entry_source_hunk(article_entry)
            title_key, title_text, body_key, body_text, title_origin, body_origin = _codex_article_text(index, article_entry, image_id)
            string_key = title_key or body_key or article_id
            string_text = title_text or body_text or "<not found>"
            string_origin = title_origin or body_origin
            segments = [builder.segment(
                article_id, role="identifier", origin=article_entry.origin, hunk=article_hunk,
                source_position=_details_source_position("ufopedia.article"),
            )]
            if string_text and string_text != "<not found>":
                segments.extend((builder.plain(" - "), builder.segment(
                    string_text, role="string", origin=string_origin,
                    hunk=index.language_string_hunks.get(string_key),
                    source_position=_details_source_position("ufopedia.language"),
                )))
            builder.add_segments(*segments)
            if image_id:
                resource_mapping_line(
                    _report_sprite_resource_info(index, image_id),
                    position_key="ufopedia.image.resource",
                )

    add_section(build_ufopedia)
    return builder.build()

def cosmetics_report_for_row(index: CosmeticsIndex | None, row: Mapping[str, Any] | None) -> str:
    """Backward-compatible plain-text wrapper for the structured report."""
    return cosmetics_report_data_for_row(index, row).text


# ══════════════════════════════════════════════════════════════════════════════
# Lightweight selected-row image preview planning
# ══════════════════════════════════════════════════════════════════════════════

_IMAGE_EXTS = {".png", ".bmp", ".jpg", ".jpeg", ".gif", ".webp"}


@dataclass(frozen=True)
class CosmeticPreviewImage:
    """One lazily-loadable image preview or diagnostic state card.

    The UI may crop the image when crop is set. Paths are resolved to absolute
    filesystem paths when possible, but may point to missing resources; the UI
    reports that cleanly instead of raising.

    display_size is an exact target display box for known logical sprites, such
    as the final 32x40 standing unit frame rendered at 2x. display_scale is a
    proportional scale applied after any crop, useful for large inventory art.
    If neither is set, the UI scales to the preview card's available box.

    When path is None, message is shown in the image area and note explains the state:
    IMAGE, METADATA, UNAVAILABLE, or ERROR.
    """
    title: str
    path: str | None
    note: str = ""
    crop: tuple[int, int, int, int] | None = None
    display_size: tuple[int, int] | None = None
    display_scale: float | None = None
    inventory_mode: str = ""
    # Logical image-box size.  The sprite/pixmap itself is not scaled to this
    # size; QLabel centers the natural-size image inside this box.  This
    # matches OXCE's editing use case: see the real pixels, but reserve a
    # predictable box footprint for 32x40/32x48 sprites.
    box_size: tuple[int, int] | None = None
    message: str = ""
    frame_parts: tuple = ()
    navigation_targets: tuple = ()
    # Stable UI binding target. Titles are user-facing and can change; slot is
    # how UnitCosmeticsPanel decides which primary card receives this preview.
    slot: str = ""
    # User-facing state for diagnostic cards/logs:
    # IMAGE = visible image, METADATA = data exists but renderer is pending,
    # UNAVAILABLE = this unit simply has no data for the category,
    # ERROR = data exists but failed to resolve/load.
    visual_state: str = ""
    # Optional resolved descriptive text. v83 uses this for dynamic UFOpedia
    # entries where multiple articles can share one image_id but have different
    # title/body string ids.
    detail_text: str = ""
    # Stable id and resolved language string used by hover tooltips.
    # Keeps image-box hover info from falling back to the card header text.
    subject_id: str = ""
    subject_text: str = ""
    loadout_name: str = ""
    # Compact source-field metadata used by image hover cards.  This is kept
    # structured so the UI never has to parse resolver/debug notes.
    reference_key: str = ""
    reference_value: str = ""
    # Resource attribution shown in compact image hover metadata.  The model
    # sets this only when the existing resolver classifies the winning resource
    # as a standard/base-game source or a base/internal index.
    resource_source_label: str = ""
    resource_location_status: str = ""
    # Layout hints consumed by UnitCosmeticsPanel.  They are intentionally
    # optional so old preview producers continue to work.
    layout_group: str = ""
    layout_col: int = -1
    layout_row: int = -1
    # Multiple image paths allow simple composites, currently used for 2x2
    # battlefield corpse FLOOROB previews.
    image_paths: tuple[str, ...] = ()
    composite_layout: str = ""
    # Drawing-routine composition hints.  For v28 these are used by the Qt
    # preview panel to compose the 2x2 front/battlescape image from four
    # 32x40 source tiles without pretending that a single frame crop is correct.
    composite_parts: tuple[int, ...] = ()
    renderer_name: str = ""
    uses_green_transparency: bool = False
    # Optional one-per-column heading for dynamic weapon/item columns.
    # The card title stays item-specific; the panel renders this once above the column.
    column_header: str = ""
    # Count for duplicate items within one weapon-set column.  The Qt panel
    # draws X# over the image when quantity > 1.
    quantity: int = 1
    # (one-based frame, registered count, source width/height, frame width/height).
    # Declared atlas metadata only; no decoding or filesystem scan.
    sheet_info: tuple[int, ...] = ()
    resource_bank: str = ''
    frame_start: int = -1
    frame_count: int = 0


from functools import lru_cache

def _mod_root_from_origin(entry: CosmeticEntry) -> Path | None:
    return _mod_root_from_path(str(entry.origin.path))

@lru_cache(maxsize=8192)
def _mod_root_from_path(source: str) -> Path | None:
    try:
        path = Path(source).resolve()
    except Exception:
        return None

    # Ruleset files can be nested below Ruleset/ subfolders.  Resource paths
    # such as Resources/foo.png are relative to the mod root, not necessarily
    # to the .rul file's immediate parent or grandparent.  Walk upward to the
    # nearest Ruleset directory and use its parent as the mod root.
    for parent in [path.parent, *path.parents]:
        if parent.name.lower() == "ruleset":
            return parent.parent

    # Standard xcom1/xcom2 rules live directly beside metadata.yml.
    for parent in [path.parent,*path.parents]:
        if (parent/"metadata.yml").is_file():return parent

    # Fallback for unusual layouts: keep the old common case behaviour.
    try:
        return path.parent.parent
    except Exception:
        return None


def _resource_path_from_value(entry: CosmeticEntry, value: Any) -> str | None:
    if isinstance(value, (list, tuple)):
        for item in value:
            resolved = _resource_path_from_value(entry, item)
            if resolved:
                return resolved
        return None
    if isinstance(value, Mapping):
        # Cross-mod refs are metadata references, not direct file paths.
        return None
    if value is None:
        return None

    text = str(value).strip()
    if not text:
        return None
    path = Path(text)
    if path.is_absolute():
        from .native_assets import converted_path
        return str(converted_path(path))

    candidates: list[Path] = []

    # Resource file paths are overlaid by later/child mods, even when the
    # metadata/index entry itself comes from a base mod.  This lets a child mod
    # replace Resources/foo/bar.png by providing the exact same relative path
    # without stealing unrelated numeric indexes from the base mod.
    for root in reversed(_KNOWN_RESOURCE_ROOTS):
        candidate = root / text
        if candidate not in candidates:
            candidates.append(candidate)

    origin_root = _mod_root_from_origin(entry)
    if origin_root is not None:
        candidate = origin_root / text
        if candidate not in candidates:
            candidates.append(candidate)

    for candidate in candidates:
        try:
            if candidate.exists():
                from .native_assets import converted_path
                return str(converted_path(candidate))
        except Exception:
            pass

    if candidates:
        return str(candidates[0])
    return text


def _is_imageish_path(path: str | None) -> bool:
    if not path:
        return False
    return Path(path).suffix.lower() in _IMAGE_EXTS


_RESOURCE_FILE_INDEX_CACHE: dict[str, dict[str, list[Path]]] = {}


def _resource_file_index_for_root(root: Path) -> dict[str, list[Path]]:
    """Return a cached case-insensitive image-file index for one mod root.

    This is a fallback for symbolic sprite ids such as ``CBINV`` or
    ``CCENT.PCK`` when no matching extraSprites type/typeSingle entry exists
    in the active metadata.  Numeric BIGOBS/FLOOROB indexes never use this
    fallback, so mod-local index spaces stay isolated.
    """
    key = str(root.resolve()) if root else ""
    cached = _RESOURCE_FILE_INDEX_CACHE.get(key)
    if cached is not None:
        return cached

    result: dict[str, list[Path]] = {}
    bases: list[Path] = []
    try:
        resources = root / "Resources"
        bases.append(resources if resources.exists() else root)
    except Exception:
        bases.append(root)

    for base in bases:
        try:
            iterator = base.rglob("*")
        except Exception:
            continue
        for p in iterator:
            try:
                if not p.is_file() or p.suffix.lower() not in _IMAGE_EXTS:
                    continue
                for k in {p.name.lower(), p.stem.lower(), _compact_sprite_key(p.name), _compact_sprite_key(p.stem)}:
                    if k:
                        result.setdefault(k, []).append(p)
            except Exception:
                continue

    for paths in result.values():
        paths.sort(key=lambda p: (len(p.parts), str(p).lower()))
    _RESOURCE_FILE_INDEX_CACHE[key] = result
    return result


def _compact_sprite_key(value: Any) -> str:
    """Case-insensitive id/file key used only for symbolic fallback matching."""
    return ''.join(ch for ch in str(value or '').strip().lower() if ch.isalnum())


def _symbolic_resource_lookup_keys(ref: Any) -> list[str]:
    if isinstance(ref, Mapping) or isinstance(ref, int):
        return []
    text = str(ref or "").strip()
    if not text:
        return []
    # Pure numeric strings are mod-local indexes, not symbolic filenames.
    if re.fullmatch(r"[-+]?\d+", text):
        return []

    keys: list[str] = []
    # Include STR_/non-STR aliases and legacy container suffixes.  This fixes
    # base/internal corpse ids such as SECTOPOD_CORPSE_1 when the on-disk or
    # extraSprites key uses STR_SECTOPOD_CORPSE_1, or the reverse.
    for candidate in _candidate_sprite_ids_for_ref(text):
        raw_name = Path(str(candidate).replace('\\', '/')).name
        stem = Path(raw_name).stem
        legacy_stripped = re.sub(r"(?i)\.(pck|spk|bdy|dat|tab)$", "", raw_name)
        for value in (raw_name, stem, legacy_stripped, Path(legacy_stripped).stem):
            value = str(value or "").strip().lower()
            if value and value not in keys:
                keys.append(value)
            compact = _compact_sprite_key(value)
            if compact and compact not in keys:
                keys.append(compact)
    return keys


def _direct_image_file_for_symbolic_ref(ref: Any) -> tuple[str | None, str]:
    """Find an image file by exact symbolic id across loaded mod Resources folders.

    This is deliberately *not* used for numeric indexes.  It fixes cases where
    a child/submod defines an armor using ``spriteSheet: CCENT.PCK`` or
    ``spriteInv: CBINV`` while the actual art file lives only in a parent mod
    and is not represented by an extraSprites entry in the child.

    v47 intentionally removed the previous broad compact/fuzzy Resources scan.
    It could match unrelated short file stems such as ``CT.gif`` for long
    corpse ids like ``SECTOPOD_CORPSE_1``.  Besides drawing the wrong blank-ish
    image, that scan was the cause of the large first-selection delay for some
    units.  Exact filename/stem/container-suffix aliases are still allowed.
    """
    keys = _symbolic_resource_lookup_keys(ref)
    if not keys:
        return None, ""

    # Same-relative-path/resource overrides should still prefer child mods, so
    # search roots in child-to-parent order.  If the child has no matching file,
    # the parent resource is accepted.  Only exact index keys are accepted here.
    for root in reversed(_KNOWN_RESOURCE_ROOTS):
        try:
            index = _resource_file_index_for_root(root)
        except Exception:
            continue

        for key in keys:
            matches = index.get(key)
            if matches:
                path = matches[0]
                try:
                    rel = path.relative_to(root)
                except Exception:
                    rel = path
                return str(path), f"direct Resources lookup {key} -> {rel}"

    return None, ""


def _entry_file_items(entry: CosmeticEntry) -> list[tuple[Any, Any]]:
    """Return (file_index, file_value) pairs from fileSingle/files in source order."""
    node = entry.node
    result: list[tuple[Any, Any]] = []

    file_single = _value(node, "fileSingle")
    if _has_value(file_single):
        result.append((None, file_single))

    files = _value(node, "files")
    if isinstance(files, Mapping):
        for k, v in files.items():
            result.append((k, v))

    return result


def _first_image_file_from_entry(entry: CosmeticEntry, *, wanted_index: Any | None = None) -> tuple[str | None, Any | None]:
    """Return (absolute path, file index) for an image-like file in an extraSprite entry."""
    if wanted_index is not None:
        files = _value(entry.node, "files")
        val = _lookup_mapping_key(files, wanted_index)
        path = _resource_path_from_value(entry, val)
        return (path, wanted_index) if _is_imageish_path(path) else (None, None)

    items = _entry_file_items(entry)
    # Prefer the base frame at index 0 when present; otherwise use the first
    # image-like file in the entry.
    for k, v in items:
        if str(k) == "0":
            path = _resource_path_from_value(entry, v)
            if _is_imageish_path(path):
                return path, k
    for k, v in items:
        path = _resource_path_from_value(entry, v)
        if _is_imageish_path(path):
            return path, k
    return None, None


def _first_death_or_gib_image_from_entry(entry: CosmeticEntry) -> tuple[str | None, Any | None]:
    """Deprecated compatibility helper: do not infer gibs from sheet layout.

    Earlier Visuals patches treated high file indexes inside a unit spriteSheet
    as a separate gibs/death source.  That was a mod-layout guess, not game
    logic, and caused false Gibs Death cards.  Keep this helper returning empty
    so no caller can accidentally reintroduce the heuristic.
    """
    return None, None


def _origin_matches_mod(entry: CosmeticEntry, mod_ref: Any | None) -> bool:
    """Return True only when an entry belongs to the requested mod.

    OXCE sprite references such as ``{mod: 40k, index: 1102}`` use ``mod``
    to choose the index table.  The index table is mod-local.  After that
    table yields a relative file path, _resource_path_from_value may still
    apply same-relative-path file overrides from child mods.

    This matcher is intentionally strict.  In v39, token aliases allowed a
    child id like ``40k_ROSIGMA_edits`` to match ``mod: 40k`` because one token
    was literally ``40k``.  That still collapsed the base 40k and Rosigma
    BIGOBS/FLOOROB index spaces.  Exact raw/compact aliases are safe; token and
    substring matches are not.
    """
    if not _has_value(mod_ref):
        return True

    def compact(value: Any) -> str:
        return ''.join(ch for ch in str(value or '').strip().lower() if ch.isalnum())

    def exact_aliases(value: Any) -> set[str]:
        if not _has_value(value):
            return set()
        raw = str(value).strip().lower()
        out = {raw, compact(raw)}
        out.discard('')
        return out

    targets = exact_aliases(mod_ref)
    if not targets:
        return True

    candidate_aliases: set[str] = set()
    candidate_aliases.update(exact_aliases(entry.origin.mod_id))
    candidate_aliases.update(exact_aliases(entry.origin.mod_name))

    root = _mod_root_from_origin(entry)
    if root is not None:
        try:
            candidate_aliases.update(exact_aliases(root.name))
        except Exception:
            pass

    candidate_aliases.discard('')
    return bool(targets & candidate_aliases)

def _entries_for_mod(entries: list[CosmeticEntry] | None, mod_ref: Any | None = None) -> list[CosmeticEntry]:
    out = list(entries or [])
    if _has_value(mod_ref):
        # A mod-qualified index should never silently fall through to another
        # mod's same numeric index. If the named mod is not loaded/matched,
        # return no entries and surface it as unresolved rather than showing
        # a wrong image.
        return [entry for entry in out if _origin_matches_mod(entry, mod_ref)]
    return out


def _extra_sound_sheet_entries(
    index: CosmeticsIndex,
    preferred_sheet: str,
    mod_ref: Any | None = None,
) -> tuple[CosmeticEntry, ...]:
    """Return one sound bank's entries with cached normalized/mod filtering.

    Rulesets normally use ``BATTLE.CAT`` exactly, but real mod chains contain
    harmless case and punctuation variants. The resulting tuple is cached on
    the immutable cosmetics index so selection-time resolution remains cheap.
    """
    wanted = ''.join(ch for ch in str(preferred_sheet or '').casefold() if ch.isalnum())
    mod_key = ''.join(ch for ch in str(mod_ref or '').casefold() if ch.isalnum())
    cache_key = (wanted, mod_key)
    cached = index.sound_sheet_query_cache.get(cache_key)
    if cached is not None:
        return cached

    candidates = list(index.extra_sounds_by_normalized_type.get(wanted, []))
    if not candidates:
        # Compatibility for synthetic/legacy indexes constructed without the
        # normalized map. Real loaded projects build this map once at load time.
        seen: set[int] = set()
        for sheet_name, entries in index.extra_sounds_by_type.items():
            normalized = ''.join(ch for ch in str(sheet_name or '').casefold() if ch.isalnum())
            if normalized != wanted:
                continue
            for entry in entries:
                marker = id(entry)
                if marker not in seen:
                    seen.add(marker)
                    candidates.append(entry)
    result = tuple(_entries_for_mod(candidates, mod_ref))
    index.sound_sheet_query_cache[cache_key] = result
    return result


def _origin_mod_filter(origin: CosmeticOrigin | None) -> str:
    """Return a stable mod filter string for numeric sprite indexes.

    Numeric BIGOBS/FLOOROB/etc. indexes are scoped to the mod that supplied the
    referencing field, not to a global combined index table.  Prefer mod_id,
    then root folder name, then mod_name.
    """
    if origin is None:
        return ""
    for value in (origin.mod_id,):
        if _has_value(value):
            return str(value)
    try:
        probe = CosmeticEntry("", {}, origin)
        root = _mod_root_from_origin(probe)
        if root is not None and root.name:
            return root.name
    except Exception:
        pass
    if _has_value(origin.mod_name):
        return str(origin.mod_name)
    return ""


def _field_mod_filter(entry: CosmeticEntry | None, field_name: str) -> str:
    """Return the mod that supplied *field_name* on an effective merged entry.

    If the field is inherited through a resolved scalar/YAML-alias refNode, use
    the template field's origin.  Numeric sprite indexes are mod-local, so an
    inherited value must be resolved against the mod that supplied the inherited
    field, not against the child entry that merely referenced the template.
    """
    if entry is None:
        return ""
    if callable(getattr(entry.node,'is_engine_default',None)) and entry.node.is_engine_default(field_name):return ""
    origin = None
    try:
        origin = (entry.field_origins or {}).get(field_name)
    except Exception:
        origin = None
    if origin is not None:
        local_value = entry.node.get(field_name) if _is_mapping(entry.node) else None
        if _has_value(local_value):
            return _origin_mod_filter(origin)

    try:
        ref_entry = entry.node.get(_RESOLVED_REFNODE_ENTRY_KEY) if _is_mapping(entry.node) else None
    except Exception:
        ref_entry = None
    if isinstance(ref_entry, CosmeticEntry) and ref_entry is not entry:
        inherited = _field_mod_filter(ref_entry, field_name)
        if inherited:
            return inherited

    return _origin_mod_filter(entry.origin)


def _is_numeric_sprite_ref(ref: Any) -> bool:
    if isinstance(ref, int):
        return True
    if isinstance(ref, str):
        return re.fullmatch(r"[-+]?\d+", ref.strip()) is not None
    return False



def _candidate_sprite_ids_for_ref(ref: Any) -> list[str]:
    """Return exact and legacy-extension ids for symbolic sprite refs.

    Some OpenXcom/OXCE rulesets mix string ids with and without the STR_
    prefix.  For example armor.corpseBattle may contain SECTOPOD_CORPSE_1
    while the actual sprite metadata is keyed as STR_SECTOPOD_CORPSE_1.PCK
    or vice versa.  Try both aliases before giving up.  Numeric refs remain
    untouched because those are mod-local index values.
    """
    if not _has_value(ref) or isinstance(ref, Mapping):
        return []
    ref_s = _stable_id(ref).strip()
    if not ref_s:
        return []

    base_forms = [ref_s]
    upper = ref_s.upper()
    if not _is_numeric_sprite_ref(ref_s):
        if upper.startswith("STR_"):
            base_forms.append(ref_s[4:])
        else:
            base_forms.append("STR_" + ref_s)

    out: list[str] = []
    for base in base_forms:
        if base and base not in out:
            out.append(base)
        if base and "." not in Path(base.replace("\\", "/")).name:
            for ext in (".PCK", ".SPK", ".BDY", ".DAT"):
                candidate = base + ext
                if candidate not in out:
                    out.append(candidate)

    deduped: list[str] = []
    for value in out:
        if value and value not in deduped:
            deduped.append(value)
    return deduped

def _latest_sprite_entry_for_ref(index: CosmeticsIndex, ref: Any, *, mod_filter: Any | None = None) -> CosmeticEntry | None:
    if not _has_value(ref) or isinstance(ref, Mapping):
        return None
    candidates = _candidate_sprite_ids_for_ref(ref)

    # Numeric refs are mod-local indexes.  Symbolic refs are names and may be
    # inherited from or satisfied by a parent mod when the child does not define
    # the same extraSprites type/typeSingle.  Also try common legacy suffixes
    # because rulesets often write spriteInv/corpseBattle without .SPK/.PCK.
    for ref_s in candidates:
        by_type = _latest(_entries_for_mod(index.extra_sprites_by_type.get(ref_s), mod_filter))
        if by_type is not None:
            return by_type
        by_single = _latest(_entries_for_mod(index.extra_sprites_by_single.get(ref_s), mod_filter))
        if by_single is not None:
            return by_single

    if _has_value(mod_filter) and not _is_numeric_sprite_ref(ref):
        for ref_s in candidates:
            by_type = _latest(_entries_for_mod(index.extra_sprites_by_type.get(ref_s), None))
            if by_type is not None:
                return by_type
            by_single = _latest(_entries_for_mod(index.extra_sprites_by_single.get(ref_s), None))
            if by_single is not None:
                return by_single

    return None



def _sprite_lookup_tables(index):
    """Normalize loaded sprite symbols once; preserve original table/key order."""
    tables=(index.extra_sprites_by_type,index.extra_sprites_by_single)
    stamp=tuple((id(table),len(table)) for table in tables)
    cached=getattr(index,'_sprite_lookup_tables_cache',None)
    if cached is None or cached[0]!=stamp:
        records=[];compact=[]
        for table in tables:
            current=[];mapping={}
            for order,(key,entries) in enumerate(table.items()):
                text=str(key);normalized=_compact_sprite_key(key)
                current.append((key,text,normalized,entries))
                mapping.setdefault(normalized,[]).append((order,entries))
            records.append(current);compact.append(mapping)
        cached=(stamp,records,compact);index._sprite_lookup_tables_cache=cached
        index._sprite_resolution_cache={};index._inventory_family_cache={}
    return cached

def _sprite_entries_with_compact_id(
    index: CosmeticsIndex,
    wanted_id: Any,
    *,
    mod_filter: Any | None = None,
) -> list[CosmeticEntry]:
    """Find extraSprites entries whose type/typeSingle id compactly matches wanted_id."""
    wanted_compacts = {
        _compact_sprite_key(v)
        for v in _candidate_sprite_ids_for_ref(wanted_id)
        if _compact_sprite_key(v)
    }
    if not wanted_compacts:
        return []

    maps=_sprite_lookup_tables(index)[2]
    def collect(use_filter):
        found=[]
        for mapping in maps:
            ordered=sorted((record for compact in wanted_compacts for record in mapping.get(compact,())),key=lambda pair:pair[0])
            for _,entries in ordered:found.extend(_entries_for_mod(entries,use_filter))
        return found
    found=collect(mod_filter)
    return found if found or not _has_value(mod_filter) else collect(None)


def _numbered_symbolic_sprite_file_for_ref(
    index: CosmeticsIndex,
    ref: Any,
    *,
    mod_filter: Any | None = None,
) -> tuple[str | None, str]:
    """Resolve symbolic refs that encode a frame number in the id.

    Large corpseBattle lists can name four symbols such as
    ``SECTOPOD_CORPSE_1`` .. ``SECTOPOD_CORPSE_4``.  Some mods store those as
    individual extraSprites entries, while others store a parent sprite entry
    like ``SECTOPOD_CORPSE.PCK`` with files[0..3] or files[1..4].  This helper
    handles the parent-entry shape without weakening numeric BIGOBS/FLOOROB
    mod-local lookup rules.
    """
    if not _has_value(ref) or isinstance(ref, Mapping) or _is_numeric_sprite_ref(ref):
        return None, ""

    ref_s = _stable_id(ref).strip()
    m = re.match(r"^(.*?)[_-]?(\d+)(?:\.(?:PCK|SPK|BDY|DAT))?$", ref_s, re.IGNORECASE)
    if not m:
        return None, ""

    prefix = m.group(1).rstrip("_- .")
    if not prefix:
        return None, ""
    try:
        num = int(m.group(2))
    except Exception:
        return None, ""

    base_candidates: list[str] = []
    for base in (prefix, prefix.replace("__", "_")):
        if not base:
            continue
        for candidate in _candidate_sprite_ids_for_ref(base):
            if candidate not in base_candidates:
                base_candidates.append(candidate)

    index_candidates: list[Any] = [num, str(num)]
    if num > 0:
        index_candidates.extend([num - 1, str(num - 1)])
    # Also try the full symbolic id as a mapping key for unusual files maps.
    index_candidates.extend([ref_s, Path(ref_s).stem])

    for base in base_candidates:
        entries: list[CosmeticEntry] = []
        entry = _latest_sprite_entry_for_ref(index, base, mod_filter=mod_filter)
        if entry is None and _has_value(mod_filter):
            entry = _latest_sprite_entry_for_ref(index, base, mod_filter=None)
        if entry is not None:
            entries.append(entry)

        for compact_entry in _sprite_entries_with_compact_id(index, base, mod_filter=mod_filter):
            if compact_entry not in entries:
                entries.append(compact_entry)

        for entry in reversed(entries):
            for wanted in index_candidates:
                path, used_index = _first_image_file_from_entry(entry, wanted_index=wanted)
                if path:
                    note = f"{entry.id} files[{used_index}]"
                    if _has_value(mod_filter):
                        note += f" mod={_fmt_value(mod_filter)}"
                    return path, note

            # Last chance: if the parent entry is itself a single image, use it.
            path, used_index = _first_image_file_from_entry(entry)
            if path:
                label = entry.id if used_index is None else f"{entry.id} files[{used_index}]"
                if _has_value(mod_filter):
                    label += f" mod={_fmt_value(mod_filter)}"
                return path, label

    return None, ""


def _fuzzy_symbolic_sprite_file_for_ref(
    index: CosmeticsIndex,
    ref: Any,
    *,
    mod_filter: Any | None = None,
) -> tuple[str | None, str]:
    """Conservative fallback for punctuation/extension variants of symbol ids."""
    if not _has_value(ref) or isinstance(ref, Mapping) or _is_numeric_sprite_ref(ref):
        return None, ""

    target = _compact_sprite_key(ref)
    if not target:
        return None, ""

    for mapping in _sprite_lookup_tables(index)[2]:
        groups=mapping.get(target,())
        matches=[entry for _,entries in groups for entry in _entries_for_mod(entries,mod_filter)]
        if not matches and _has_value(mod_filter):matches=[entry for _,entries in groups for entry in _entries_for_mod(entries,None)]
        for entry in reversed(matches):
            path, used_index = _first_image_file_from_entry(entry)
            if path:
                label = entry.id if used_index is None else f"{entry.id} files[{used_index}]"
                if _has_value(mod_filter):
                    label += f" mod={_fmt_value(mod_filter)}"
                return path, label

    return None, ""


def _sprite_file_for_ref(index,ref,*,preferred_sheet=None,mod_filter=None,allow_direct_resources=True):
    _sprite_lookup_tables(index)
    key=(_fmt_value(ref),preferred_sheet,_fmt_value(mod_filter),bool(allow_direct_resources))
    cache=index._sprite_resolution_cache
    if key not in cache:cache[key]=_sprite_file_for_ref_uncached(index,ref,preferred_sheet=preferred_sheet,mod_filter=mod_filter,allow_direct_resources=allow_direct_resources)
    return cache[key]

def _sprite_file_for_ref_uncached(index: CosmeticsIndex, ref: Any,
                         *, preferred_sheet: str | None = None,
                         mod_filter: Any | None = None,
                         allow_direct_resources: bool = True) -> tuple[str | None, str]:
    """Resolve one sprite reference to an image path for preview purposes.

    Mapping refs such as {mod: 40k, index: 1102} are two-stage:
    first pick the extraSprites index table from the named mod, then resolve
    the table's relative file path with normal child-mod file overlay rules.
    """
    if not _has_value(ref):
        return None, ""

    if isinstance(ref, Mapping):
        idx_value = ref.get("index")
        mod_value = ref.get("mod") or ref.get("modId") or ref.get("mod_id")
        if _has_value(idx_value):
            return _sprite_file_for_ref(
                index, idx_value, preferred_sheet=preferred_sheet,
                mod_filter=mod_value or mod_filter,
                allow_direct_resources=allow_direct_resources,
            )
        return None, _fmt_value(ref)

    mod_note = f" mod={_fmt_value(mod_filter)}" if _has_value(mod_filter) else ""

    if preferred_sheet:
        mod_filter=_shared_sprite_mod(ref,preferred_sheet,mod_filter)
        entries = _entries_for_mod(index.extra_sprites_by_type.get(preferred_sheet, []), mod_filter)
        for entry in reversed(entries):
            path, used_index = _first_image_file_from_entry(entry, wanted_index=ref)
            if path:
                return path, f"{preferred_sheet}[{used_index}]{mod_note}"
        from .native_assets import native_image
        info=native_image(preferred_sheet)
        if info and _is_numeric_sprite_ref(ref) and 0<=int(ref)<info['count']:
            return info.get('frames',[info['path']]*info['count'])[int(ref)], f"{preferred_sheet}[{ref}] (original game)"
        return None, f"{preferred_sheet}[{_fmt_value(ref)}]{mod_note}"

    entry = _latest_sprite_entry_for_ref(index, ref, mod_filter=mod_filter)
    if entry is not None:
        path, used_index = _first_image_file_from_entry(entry)
        label = _fmt_value(ref) if used_index is None else f"{_fmt_value(ref)} files[{used_index}]"
        if path:
            return path, label + mod_note

    # Symbolic numbered ids can refer to a parent entry with files[0..N] or
    # files[1..N], e.g. SECTOPOD_CORPSE_1 -> SECTOPOD_CORPSE.PCK files[0].
    numbered_path, numbered_note = _numbered_symbolic_sprite_file_for_ref(index, ref, mod_filter=mod_filter)
    if numbered_path:
        return numbered_path, numbered_note

    fuzzy_path, fuzzy_note = _fuzzy_symbolic_sprite_file_for_ref(index, ref, mod_filter=mod_filter)
    if fuzzy_path:
        return fuzzy_path, fuzzy_note

    # Last-resort symbolic file lookup.  This covers base/parent art that is
    # present in Resources/ but missing from extraSprites metadata.  It is not
    # used for numeric refs, so BIGOBS.PCK[267] in one mod can never steal
    # BIGOBS.PCK[267] from another.
    if allow_direct_resources:
        fallback_path, fallback_note = _direct_image_file_for_symbolic_ref(ref)
        if fallback_path:
            return fallback_path, fallback_note + mod_note

    if entry is None:
        from .native_assets import native_image
        info=native_image(ref)
        if info:return info['path'],_fmt_value(ref)+' (original game)'
        return None, _fmt_value(ref) + mod_note
    label = _fmt_value(ref)
    return None, label + mod_note




def _inventory_variant_files_for_ref(index,ref,*,mod_filter=None):
    _sprite_lookup_tables(index)
    key=(_fmt_value(ref),_fmt_value(mod_filter))
    cache=index._inventory_family_cache
    if key not in cache:cache[key]=_inventory_variant_files_for_ref_uncached(index,ref,mod_filter=mod_filter)
    return cache[key]

def _inventory_variant_files_for_ref_uncached(
    index: CosmeticsIndex,
    ref: Any,
    *,
    mod_filter: Any | None = None,
) -> tuple[tuple[str, ...], str]:
    """Return inventory image variants for spriteInv prefixes like SLCA_33.

    Supports both ``SLCA_33F0.SPK`` and shorter legacy ids such as
    ``PDF0`` / ``PDM0``.  Some rulesets put these in typeSingle, others in
    type, so both extraSprites maps are checked.  Numeric refs still never use
    this path.
    """
    if not _has_value(ref) or isinstance(ref, Mapping) or _is_numeric_sprite_ref(ref):
        return (), ""

    base = _stable_id(ref).strip()
    if not base:
        return (), ""
    base_u = base.upper()
    base_c = _compact_sprite_key(base)

    candidates: list[tuple[str, str, CosmeticEntry]] = []

    # Match:
    #   SLCA_33F0.SPK
    #   SLCA_33M9
    #   PD_F0.SPK
    #   PDF0.SPK
    #   PDM0
    raw_pattern=re.compile(r"^"+re.escape(base_u)+r"[_-]?([FM])(\d+)(?:\.(?:SPK|PCK|BDY|DAT))?$",re.I)
    compact_pattern=re.compile(r"^"+re.escape(base_c)+r"([FM])(\d+)$",re.I)
    key_compacts={key:compact for records in _sprite_lookup_tables(index)[1] for key,_,compact,_ in records}
    def key_match(raw_key: Any) -> tuple[str, str] | None:
        key_s = str(raw_key or "").strip()
        if not key_s:
            return None
        key_u = key_s.upper()
        key_c = key_compacts.get(raw_key,'')

        for pattern,value in ((raw_pattern,key_u),(compact_pattern,key_c)):
            m=pattern.match(value)
            if m:return m.group(1).upper(),m.group(2)
        return None

    def collect(use_mod_filter: Any | None) -> None:
        for table in (index.extra_sprites_by_single, index.extra_sprites_by_type):
            for key, entries in table.items():
                m = key_match(key)
                if not m:
                    continue
                for entry in _entries_for_mod(entries, use_mod_filter):
                    candidates.append((m[0], m[1], entry))

    collect(mod_filter)
    if _has_value(mod_filter) and not candidates:
        # Symbolic inventory families may live only in a parent/base mod even
        # when the child armor entry supplies spriteInv.  This mirrors the
        # symbolic sheet fallback while keeping numeric indexes strict.
        collect(None)

    if not candidates:
        return (), ""

    def sort_key(item: tuple[str, str, CosmeticEntry]) -> tuple[int, int, str]:
        sex, num, entry = item
        sex_order = 0 if sex == "F" else 1
        try:
            n = int(num)
        except Exception:
            n = 999
        return sex_order, n, entry.id

    paths: list[str] = []
    labels: list[str] = []
    seen: set[str] = set()
    for _sex, _num, entry in sorted(candidates, key=sort_key):
        path, _used = _first_image_file_from_entry(entry)
        if not path or path in seen:
            continue
        seen.add(path)
        paths.append(path)
        labels.append(entry.id)

    if not paths:
        return (), ""

    shown = labels[0] if labels else base
    note = f"inventory family {base}: showing {shown} (1/{len(paths)})"
    if len(paths) > 1:
        note += f"; {len(paths)} variants matched"
    return tuple(paths), note


def _armor_tile_size(armor: Any) -> int:
    """Return the OpenXcom armor tile footprint. Normal units are 1, large units are 2."""
    try:
        out = int(_armor_value(armor, "size"))
    except Exception:
        return 1
    return out if out > 1 else 1


def _standing_south_crop(entry: CosmeticEntry | None, armor: Any = None) -> tuple[int, int, int, int] | None:
    """Return the front/south standing cell location.

    The first eight frames are the standing directions.  South/front is the
    fourth cell, so normal units use x=3*32.  Large 2x2 units use a wider
    logical frame.  The UI displays the resulting crop at its resolved pixel
    size instead of scaling it into a generic card.
    """
    # The crop geometry is routine/armor-size based; an extraSprites entry is
    # not required when the sheet image came from direct Resources fallback.
    if _armor_tile_size(armor) >= 2:
        return (64 * 3, 0, 64, 56)
    return (32 * 3, 0, 32, 40)


def _positive_int(value: Any, default: int) -> int:
    try:
        out = int(value)
    except Exception:
        return default
    return out if out > 0 else default


def _unit_frame_size(entry: CosmeticEntry | None) -> tuple[int, int]:
    """Return the default source-frame size for one unit animation frame."""
    return 32, 40


def _death_strip_crop(entry: CosmeticEntry | None, armor: Any) -> tuple[int, int, int, int]:
    """Best-effort source crop for a death/gib strip.

    Most resolved direct gib images in these rulesets are already a compact
    strip, commonly 3 * 32 by 40 source pixels.  The UI can then display this
    at the requested 80px logical height without losing the exact frame count.
    """
    w, h = _unit_frame_size(entry)
    frames = _positive_int(_armor_value(armor, "deathFrames"), 3)
    return (0, 0, w * frames, h)


def _balanced_frame_rows(frame_count: int, max_per_row: int = 4) -> tuple[int, ...]:
    """Return balanced row lengths with no more than *max_per_row* frames."""
    count = max(1, int(frame_count))
    rows = max(1, (count + max_per_row - 1) // max_per_row)
    base, extra = divmod(count, rows)
    return tuple(base + (1 if row < extra else 0) for row in range(rows))


def _death_strip_display_size(armor: Any) -> tuple[int, int]:
    """Logical native display box for a balanced, wrapped death animation."""
    frames = _drawing_routine_death_frame_count(armor)
    row_lengths = _balanced_frame_rows(frames)
    return (32 * max(row_lengths), 40 * len(row_lengths))


def _gib_strip_display_size(armor: Any) -> tuple[int, int]:
    """Gib strips remain a single horizontal source strip."""
    frames = _positive_int(_armor_value(armor, "deathFrames"), 3)
    return (32 * frames, 40)


def _inventory_left_half_crop() -> tuple[int, int, int, int]:
    """Legacy source-region hint for consumers without inventory framing.

    Tagged armor inventory previews measure their complete image/composite in
    the worker and use square default framing with visible-art expansion.
    """
    return (0, 0, 240, 300)


def _standing_box_size(armor: Any) -> tuple[int, int]:
    # Reserve the native source footprint.  The Qt panel applies the default
    # battlescape zoom on top of this, so 1x1 becomes 48x60 at 1.5x and 2x2
    # becomes 96x84 at 1.5x instead of being locked to the old 2x box.
    if _armor_tile_size(armor) >= 2:
        return (64, 56)
    return (32, 40)


def _corpse_bigob_box_size(armor: Any) -> tuple[int, int]:
    # BIGOB/item art defaults to native resolution again.  The Qt card expands
    # only when the loaded image is larger than this nominal box.
    return (32, 48)


def _corpse_floor_box_size(armor: Any) -> tuple[int, int]:
    # FLOOROB defaults to native resolution.  Size:2 units compose four floorob
    # pieces into a 64x56 battlescape tile using the user-specified offsets.
    if _armor_tile_size(armor) >= 2:
        return (64, 56)
    return (32, 40)


def _weapon_box_size() -> tuple[int, int]:
    # Weapon/item previews default back to native nominal 32x48.
    return (32, 48)


# Drawing-routine scaffold. 2x2 front parts are zero-based tile indices in
# [top, right, left, bottom, optional overlay(s)] painter order. Optional
# overlay frames are drawn last at the same (16, 0) position as the top tile.
_DRAWING_ROUTINE_2X2_FRONT_PARTS: dict[int, tuple[int, ...]] = {
    # DR2 body frames #4/#12/#20/#28 plus turret frame #68 on top.
    2:  (3, 11, 19, 27, 67),
    3:  (4, 12, 20, 28),
    5:  (3, 11, 19, 27),
    # DR11 body frames #49/#53/#57/#61 plus turret frame #260 on top.
    11: (48, 52, 56, 60, 259),
    12: (4, 12, 20, 28),
    # DR20 south/front standing frames are #61/#66/#71/#76.
    20: (60, 65, 70, 75),
    # DR21 front frames are #49/#53/#57/#61.
    21: (48, 52, 56, 60),
    22: (4, 12, 20, 28),
}

# Layered 1x1 front standing routines. Values are zero-based tile indices,
# already in painter order: draw first entry first, last entry on top.
# User-visible frames:
#   DR0/DR10: #20, #36, #12, #4
#   DR1:      #20, #12, #4
#   DR4:      #4
#   DR6/DR7:  #20, #28, #12, #4
#   DR8/DR9:  #1
#   DR19:     #4
_DRAWING_ROUTINE_LAYERED_FRONT_PARTS: dict[int, tuple[int, ...]] = {
    0:  (19, 35, 11, 3),
    1:  (19, 11, 3),
    4:  (3,),
    6:  (19, 27, 11, 3),
    7:  (19, 27, 11, 3),
    8:  (0,),
    9:  (0,),
    10: (19, 35, 11, 3),
    19: (3,),
}

_DRAWING_ROUTINE_LAYERED_FRONT_LABELS: dict[int, str] = {
    0: "#20/#36/#12/#4",
    1: "#20/#12/#4",
    4: "#4",
    6: "#20/#28/#12/#4",
    7: "#20/#28/#12/#4",
    8: "#1",
    9: "#1",
    10: "#20/#36/#12/#4",
    19: "#4",
}

_DRAWING_ROUTINE_DEATH_START_INDEXES: dict[int, int] = {
    0: 264,   # frame #265
    1: 64,    # frame #65
    4: 72,    # frame #73
    6: 96,    # frame #97
    7: 224,   # frame #225
    8: 6,     # frame #7
    9: 25,    # frame #26
    10: 264,  # same as DR0
    16: 8,    # frames #9-#11
    19: 16,   # frames #17-#19
}

_DRAWING_ROUTINE_EXPLICIT_DEATH_COUNTS: dict[int, int] = {
    1: 3,  # #65-#67
    6: 3,  # #97-#99
    8: 3,  # #7-#9
    16: 3, # #9-#11
    19: 3, # #17-#19
}

def _armor_value(armor: Any, key: str, default: Any = None, _seen: set[int] | None = None) -> Any:
    """Return armor[key], falling back through resolved refNode templates.

    Cosmetic previews are read-only and do not mutate save-tracked ruamel nodes.
    The cosmetics index attaches scalar refNode ids such as
    ``refNode: STR_TERMAGANT_ARMOR`` to its private merged mappings, so this
    helper handles both scalar-id templates and actual YAML-alias mappings.
    """
    if not _is_mapping(armor):
        return default
    if key in armor:
        local = armor.get(key, default)
        if key in _LAYER_FIELDS or _has_value(local) or _is_explicit_clear_value(key, local):
            return local
        # Empty local values in partial overrides are treated as missing for
        # read-only visual lookup so refNode templates can still supply data.

    if _seen is None:
        _seen = set()
    ident = id(armor)
    if ident in _seen:
        return default
    _seen = set(_seen)
    _seen.add(ident)

    ref = _resolved_refnode_mapping(armor)
    if _is_mapping(ref):
        return _armor_value(ref, key, default, _seen)
    return default


def _armor_tags(armor: Any, _seen: set[int] | None = None) -> Mapping[str, Any]:
    merged: dict[str, Any] = {}
    if not _is_mapping(armor):
        return merged

    if _seen is None:
        _seen = set()
    ident = id(armor)
    if ident in _seen:
        return merged
    _seen = set(_seen)
    _seen.add(ident)

    ref = _resolved_refnode_mapping(armor)
    if _is_mapping(ref):
        merged.update(_armor_tags(ref, _seen))

    tags = _value(armor, "tags")
    if _is_mapping(tags):
        merged.update(tags)
    return merged


def _armor_tag_value(armor: Any, key: str) -> Any:
    return _armor_tags(armor).get(key)


def _item_tags(item: Any) -> Mapping[str, Any]:
    """Return RuleItem tags with the same refNode inheritance used by armors."""
    return _armor_tags(item)


def _item_tag_value(item: Any, key: str) -> Any:
    return _item_tags(item).get(key)


def _gibs_detail_tags(node: Any) -> list[tuple[str, Any]]:
    """Return gibs/variant art tags that belong in Details, not extra cards.

    GIB_SPRITESHEET, GIB_BIGOB, and the regular GIB_FLOOROB can drive image
    previews. Burned, Gauss, normal-sheet overrides, and other variant assets
    remain visible in the textual Details report.
    """
    tags = _armor_tags(node)
    out: list[tuple[str, Any]] = []
    for key, value in tags.items():
        key_s = str(key)
        upper = key_s.upper()
        asset_tag = any(token in upper for token in ("SPRITESHEET", "BIGOB", "FLOOROB"))
        variant_tag = upper == "NORMAL_SPRITESHEET" or any(
            token in upper for token in ("GIB", "BURN", "GAUSS")
        )
        if asset_tag and variant_tag and _has_value(value):
            out.append((key_s, value))
    out.sort(key=lambda pair: pair[0].upper())
    return out


def _drawing_routine_int(armor: Any) -> int | None:
    value = _armor_value(armor, "drawingRoutine")
    if value is None or value == "":
        return None
    try:
        return int(value)
    except Exception:
        return None


def _supported_drawing_routines_for_front() -> set[int]:
    return set(_DRAWING_ROUTINE_LAYERED_FRONT_PARTS) | set(_DRAWING_ROUTINE_2X2_FRONT_PARTS)


def _drawing_routine_supported_for_front(armor: Any) -> bool:
    routine = _drawing_routine_int(armor)
    return routine is None or routine in _supported_drawing_routines_for_front()


def _effective_drawing_routine(armor: Any) -> int:
    """Return the renderer routine used by the preview.

    Unknown/unsupported routines are shown with the DR0 renderer rather than a
    custom partial interpretation.  The original ruleset value is still logged
    separately so Visual Debug can show, for example, "DR16 displayed as DR0".
    """
    routine = _drawing_routine_int(armor)
    if routine is None:
        return 0
    if routine in _supported_drawing_routines_for_front():
        return routine
    return 0


def _drawing_routine_fallback_note(armor: Any) -> str:
    routine = _drawing_routine_int(armor)
    effective = _effective_drawing_routine(armor)
    if routine is not None and routine != effective:
        return f"DR{routine} unsupported; displayed with DR{effective} fallback"
    return ""


def _drawing_routine_front_parts(armor: Any) -> tuple[int, ...] | None:
    routine = _effective_drawing_routine(armor)
    return _DRAWING_ROUTINE_2X2_FRONT_PARTS.get(routine)


def _drawing_routine_layered_front_parts(armor: Any) -> tuple[int, ...] | None:
    """Return layered 1x1 front parts for DR0/DR1/DR10 or fallback DR0."""
    return _DRAWING_ROUTINE_LAYERED_FRONT_PARTS.get(_effective_drawing_routine(armor))


def _drawing_routine_layered_front_label(armor: Any) -> str:
    routine = _effective_drawing_routine(armor)
    return _DRAWING_ROUTINE_LAYERED_FRONT_LABELS.get(routine, "")


def _drawing_routine_uses_dr0_layout(armor: Any) -> bool:
    """Backward-compatible name: true for supported layered 1x1 routines."""
    return _drawing_routine_layered_front_parts(armor) is not None


def _drawing_routine_0_front_parts() -> tuple[int, ...]:
    return _DRAWING_ROUTINE_LAYERED_FRONT_PARTS[0]


def _death_drawing_routine(armor: Any) -> int:
    """Return the routine used for death frames, independently of front fallback.

    Some routines (notably DR16) have known death frames even though their
    standing renderer still falls back to DR0. Unknown death routines retain the
    previous DR0/front-fallback behavior.
    """
    routine = _drawing_routine_int(armor)
    if routine in _DRAWING_ROUTINE_DEATH_START_INDEXES:
        return int(routine)
    return _effective_drawing_routine(armor)


def _drawing_routine_death_start_index(armor: Any) -> int | None:
    return _DRAWING_ROUTINE_DEATH_START_INDEXES.get(_death_drawing_routine(armor))


def _drawing_routine_has_death_renderer(armor: Any) -> bool:
    return _drawing_routine_death_start_index(armor) is not None


def _drawing_routine_death_frame_count(armor: Any) -> int:
    routine = _death_drawing_routine(armor)
    if routine in _DRAWING_ROUTINE_EXPLICIT_DEATH_COUNTS:
        return _DRAWING_ROUTINE_EXPLICIT_DEATH_COUNTS[routine]
    return _positive_int(_armor_value(armor, "deathFrames"), 3)


def _drawing_routine_death_parts(armor: Any) -> tuple[int, ...]:
    frames = _drawing_routine_death_frame_count(armor)
    start = _drawing_routine_death_start_index(armor)
    if start is None:
        return ()
    return tuple(range(start, start + frames))


def _drawing_routine_death_label(armor: Any) -> str:
    frames = _drawing_routine_death_frame_count(armor)
    start = _drawing_routine_death_start_index(armor)
    routine = _death_drawing_routine(armor)
    if start is None:
        return f"DR{routine} death renderer pending"
    first = start + 1
    last = first + frames - 1
    return f"DR{routine} death frames #{first}-#{last} ({frames})"


def _sprite_sheet_primary_image_for_armor(index: CosmeticsIndex, sprite_entry: CosmeticEntry, armor: Any) -> tuple[str | None, Any | None, str]:
    """Return the normal sheet and never choose the explicit gibs sheet by default."""
    normal_index = _armor_tag_value(armor, "NORMAL_SPRITESHEET")
    if _has_value(normal_index):
        path, used_index = _first_image_file_from_entry(sprite_entry, wanted_index=normal_index)
        if path:
            return path, used_index, f"NORMAL_SPRITESHEET={_fmt_value(normal_index)}"
    gib_index = _armor_tag_value(armor, "GIB_SPRITESHEET")
    excluded = {str(gib_index).strip()} if _has_value(gib_index) else set()
    items = _entry_file_items(sprite_entry)
    usable = [(key, value) for key, value in items if str(key).strip() not in excluded]
    for key, value in usable:
        if str(key).strip() == "0":
            path = _resource_path_from_value(sprite_entry, value)
            if _is_imageish_path(path):
                return path, key, "normal sheet index 0"
    for key, value in usable:
        path = _resource_path_from_value(sprite_entry, value)
        if _is_imageish_path(path):
            return path, key, "first non-gibs sheet image"
    path, used_index = _first_image_file_from_entry(sprite_entry)
    return path, used_index, "first direct sheet image" if path else ""


def _sprite_sheet_image_for_armor(
    index: CosmeticsIndex,
    armor_entry: CosmeticEntry,
    armor: Any,
    sprite_sheet: Any,
    sprite_entry: CosmeticEntry | None,
) -> tuple[str | None, Any | None, str]:
    """Return a renderable sheet image even when metadata is incomplete.

    First use the resolved extraSprites entry so NORMAL_SPRITESHEET and indexed
    files are honored.  If there is no entry, fall back to symbolic resource
    lookup; this is what allows a Rosigma-defined armor to use a parent 40k
    resource such as ``CCENT.PCK``.
    """
    if sprite_entry is not None:
        return _sprite_sheet_primary_image_for_armor(index, sprite_entry, armor)
    path, note = _sprite_file_for_ref(
        index,
        sprite_sheet,
        mod_filter=_field_mod_filter(armor_entry, "spriteSheet"),
    )
    return path, None, note if path else ""


def _gib_death_image_for_armor(index: CosmeticsIndex, sprite_entry: CosmeticEntry, armor: Any) -> tuple[str | None, Any | None, str, bool]:
    """Return a separate gibs-death image only from explicit metadata.

    The editor must not infer game semantics from file index ranges, filename
    patterns, or mod-specific sheet layouts.  A separate Gibs Death card is
    therefore shown only when the resolved armor metadata explicitly supplies
    a GIB_SPRITESHEET tag that points to a spriteSheet file entry.
    """
    gib_index = _armor_tag_value(armor, "GIB_SPRITESHEET")
    if _has_value(gib_index):
        path, used_index = _first_image_file_from_entry(sprite_entry, wanted_index=gib_index)
        label = f"GIB_SPRITESHEET={_fmt_value(gib_index)}"
        return path, used_index if used_index is not None else gib_index, label, True

    return None, None, "", False


VISUAL_STATE_IMAGE = "IMAGE"
VISUAL_STATE_METADATA = "METADATA"
VISUAL_STATE_UNAVAILABLE = "UNAVAILABLE"
VISUAL_STATE_ERROR = "ERROR"


def _preview_state_from_message(message: str) -> str:
    msg = (message or "").strip().lower()
    if msg in {"unavailable", "no source data"}:
        return VISUAL_STATE_UNAVAILABLE
    if msg in {"error", "unresolved metadata", "missing file"}:
        return VISUAL_STATE_ERROR
    if msg in {"metadata", "no direct image", "renderer not implemented", "no direct death/gib image"}:
        return VISUAL_STATE_METADATA
    return VISUAL_STATE_METADATA


def _diagnostic_preview(title: str, visual_state: str, message: str, note: str = "", *, slot: str = "") -> CosmeticPreviewImage:
    """Create a visible diagnostic state card instead of silently omitting a category."""
    return CosmeticPreviewImage(title=title, path=None, note=note, message=message, slot=slot, visual_state=visual_state)


def _placeholder_preview(title: str, message: str, note: str = "", *, slot: str = "") -> CosmeticPreviewImage:
    """Backward-compatible wrapper for older call sites; new UI/logs use visual_state."""
    return _diagnostic_preview(title, _preview_state_from_message(message), message, note, slot=slot)


def _unavailable_preview(title: str, note: str = "", *, slot: str = "") -> CosmeticPreviewImage:
    return _diagnostic_preview(title, VISUAL_STATE_UNAVAILABLE, "Unavailable", note, slot=slot)


def _metadata_preview(title: str, note: str = "", *, slot: str = "") -> CosmeticPreviewImage:
    return _diagnostic_preview(title, VISUAL_STATE_METADATA, "Metadata", note, slot=slot)


def _error_preview(title: str, note: str = "", *, slot: str = "") -> CosmeticPreviewImage:
    return _diagnostic_preview(title, VISUAL_STATE_ERROR, "Error", note, slot=slot)


def _no_direct_image_preview(title: str, ref: Any, note: str, *, renderer: str, slot: str = "") -> CosmeticPreviewImage:
    ref_text = _fmt_value(ref) if _has_value(ref) else "no reference"
    bits = [ref_text]
    if note:
        bits.append(note)
    bits.append(renderer)
    return _metadata_preview(title, " · ".join(bits), slot=slot)


def _preview_with_layout(preview: CosmeticPreviewImage, *, layout_group: str = "", layout_col: int = -1, layout_row: int = -1) -> CosmeticPreviewImage:
    return replace(preview, layout_group=layout_group, layout_col=layout_col, layout_row=layout_row)


def _corpse_sprite_preview(
    index: CosmeticsIndex,
    corpse_entry: CosmeticEntry | None,
    corpse_item_id: Any,
    *,
    title: str,
    key: str,
    sheet: str,
) -> CosmeticPreviewImage:
    slot = title.lower().replace(" / ", "_").replace(" ", "_")
    if not _has_value(corpse_item_id):
        return _placeholder_preview(title, "Unavailable", f"armor has no corpseItem; cannot resolve {key}", slot=slot)

    if corpse_entry is None:
        return _placeholder_preview(title, "Error", f"corpseItem {_fmt_value(corpse_item_id)} not found in items:", slot=slot)

    corpse = corpse_entry.node
    ref = _value(corpse, key)
    if not _has_value(ref):
        return _placeholder_preview(title, "Unavailable", f"corpse item has no {key}", slot=slot)

    field_mod = _field_mod_filter(corpse_entry, key)
    path, note = _sprite_file_for_ref(index, ref, preferred_sheet=sheet, mod_filter=field_mod)
    if path:
        return CosmeticPreviewImage(
            title, path, note, slot=slot, uses_green_transparency=False,
            reference_key=key, reference_value=_preview_reference_text(ref),
        )

    return replace(
        _no_direct_image_preview(
            title, ref, note, renderer=f"{sheet} renderer not implemented yet", slot=slot
        ),
        reference_key=key, reference_value=_preview_reference_text(ref),
    )


def _first_item_target_from_ref(index: CosmeticsIndex, ref: Any) -> tuple[CosmeticEntry | None, str, str]:
    """Resolve a list/scalar corpse-style reference to the first loaded item target."""
    for label, target in _iter_visual_reference_targets(ref):
        if not _has_value(target):
            continue
        target_s = _stable_id(target)
        item_entry = index.items.get(target_s)
        if item_entry is not None:
            return item_entry, target_s, label
    return None, "", ""


def _corpse_item_target_for_armor(index: CosmeticsIndex, armor: Any) -> tuple[CosmeticEntry | None, str, str]:
    """Return the item that should supply corpse BIGOB/FLOOROB art.

    Prefer corpseBattle because it is the actual battlescape corpse reference
    and is also the source used by 2x2 corpse layouts. Fall back to corpseGeo
    when it names a real item, then to corpseItem for older definitions that do
    not expose either of the newer corpse fields.
    """
    for field_name in ("corpseBattle", "corpseGeo"):
        value = _armor_value(armor, field_name)
        item_entry, item_id, label = _first_item_target_from_ref(index, value)
        if item_entry is not None:
            return item_entry, item_id, f"armor.{field_name}.{label}"

    corpse_item_id = _armor_value(armor, "corpseItem")
    if _has_value(corpse_item_id):
        item_entry = index.items.get(_stable_id(corpse_item_id))
        if item_entry is not None:
            return item_entry, _stable_id(corpse_item_id), "armor.corpseItem"
        return None, _stable_id(corpse_item_id), "armor.corpseItem"

    return None, "", ""


def _shared_sprite_mod(ref,sheet,mod_filter):
    from .native_assets import native_image
    info=native_image('SMOKE.PCK' if sheet=='X1.PCK' else sheet)
    shared=385 if sheet in ('Projectiles','UnderwaterProjectiles') else int(info['count']) if info else 0
    try:frame=int(ref.get('index') if isinstance(ref,Mapping) else ref)
    except (TypeError,ValueError):return mod_filter
    # Native preparation retains the original bank's shared boundary; mod
    # additions above it must continue to use their qualified namespace.
    return None if 0<=frame<shared else mod_filter

def _item_sprite_lookup_mod(index_entry: CosmeticEntry | None, sprite_key: str) -> tuple[str | None, str]:
    """Return (mod_filter, note) for resolving one item sprite field.

    Vanilla table entries provide base-game numeric ids.  Those ids should be
    looked up against the effective loaded sheet so parent/child mods can
    override vanilla slots.  Mod-authored numeric sprite refs remain strict and
    mod-local.
    """
    origin = _field_origin(index_entry, sprite_key)
    field_mod = _origin_mod_filter(origin)
    if _origin_is_standard_base(origin):
        note = f"fieldMod={field_mod} · vanillaVisualTable={VANILLA_XCOM1_VISUALS_VERSION} · effective sheet" if field_mod else f"vanillaVisualTable={VANILLA_XCOM1_VISUALS_VERSION} · effective sheet"
        return None, note
    return (field_mod or None), (f"fieldMod={field_mod}" if field_mod else "")


def _item_sprite_record(index,wanted,sheet,mod_filter=None):
    """Resolve effective frame ownership from loaded records, without file scans."""
    if isinstance(wanted,Mapping):
        mod_filter=wanted.get('mod') or wanted.get('modId') or wanted.get('mod_id') or mod_filter
        wanted=wanted.get('index')
    try:wanted=int(wanted)
    except (ValueError,TypeError):return None
    for entry in reversed(_entries_for_mod(index.extra_sprites_by_type.get(sheet,[]),mod_filter)):
        node=entry.node;files=_value(node,'files')
        if not isinstance(files,Mapping):continue
        sx=int(node.get('subX',0) or 0);sy=int(node.get('subY',0) or 0)
        width=int(node.get('width',320) or 320);height=int(node.get('height',200) or 200)
        count=int(node.get('_nativeFrameCount', (width//sx)*(height//sy) if sx>0 and sy>0 else 1))
        for start,raw in reversed(sorted(files.items(),key=lambda pair:int(pair[0]))):
            offset=wanted-int(start)
            if 0<=offset<count and _is_imageish_path(_resource_path_from_value(entry,raw)):
                return entry,start,offset,sx,sy,width,height,raw
    return None

def _item_sheet_info(index,ref,sheet,mod_filter=None):
    if isinstance(ref,Mapping):
        mod_filter=ref.get('mod') or ref.get('modId') or ref.get('mod_id') or mod_filter
    record=_item_sprite_record(index,ref,sheet,_shared_sprite_mod(ref,sheet,mod_filter))
    if not record:return ()
    entry,start,offset,sx,sy,width,height,raw=record
    if sx<=0 or sy<=0 or width<sx or height<sy:return ()
    count=(width//sx)*(height//sy)
    if count<=1 or entry.node.get('_nativeFrameCount') is not None:return ()
    return offset+1,count,width,height,sx,sy

def _item_sprite_frame(index,ref,sheet,mod_filter=None):
    """Resolve the authored frame, including subdivided PNG/GIF sheets.

    Dimensions and row-major frame numbering follow ExtraSprites.cpp. This
    selects the definition's base frame; it does not evaluate sprite scripts.
    """
    if isinstance(ref,Mapping):
        mod_filter=ref.get('mod') or ref.get('modId') or ref.get('mod_id') or mod_filter
        ref=ref.get('index')
    try:wanted=int(ref)
    except (ValueError,TypeError):
        path,note=_sprite_file_for_ref(index,ref,preferred_sheet=sheet,mod_filter=mod_filter)
        return path,None,note
    cache=getattr(index,'_item_frame_cache',None)
    if cache is None:cache={};index._item_frame_cache=cache
    key=(sheet,str(mod_filter),wanted)
    if key in cache:return cache[key]
    mod_filter=_shared_sprite_mod(wanted,sheet,mod_filter)
    _sprite_lookup_tables(index)
    record=_item_sprite_record(index,wanted,sheet,mod_filter)
    if record:
        entry,start,offset,sx,sy,width,height,raw=record
        path=_resource_path_from_value(entry,raw)
        if _is_imageish_path(path):
            crop=((offset%(width//sx))*sx,(offset//(width//sx))*sy,sx,sy) if sx>0 and sy>0 else None
            cache[key]=(path,crop,f'{sheet}[{wanted}]');return cache[key]
    from .native_assets import native_image
    info=native_image(sheet)
    if info and 0<=wanted<info['count']:
        sx=info['subX'];sy=info['subY'];columns=info['width']//sx
        crop=((wanted%columns)*sx,(wanted//columns)*sy,sx,sy)
        cache[key]=(info['path'],crop,f'{sheet}[{wanted}] (original game)');return cache[key]
    cache[key]=(None,None,f'{sheet}[{wanted}]');return cache[key]


def _sprite_source_label(index,ref,sheet,lookup):
    raw=ref.get('index') if isinstance(ref,Mapping) else ref
    if isinstance(ref,Mapping):lookup=ref.get('mod') or ref.get('modId') or ref.get('mod_id') or lookup
    record=_item_sprite_record(index,raw,sheet,_shared_sprite_mod(raw,sheet,lookup))
    if record:
        origin=record[0].origin
        return _resource_source_label(origin) or origin.mod_name or origin.mod_id
    return _known_native_resource(raw,sheet=sheet,
        explicit_mod=_shared_sprite_mod(raw,sheet,lookup)).source_label

def _item_sprite_preview(
    index: CosmeticsIndex,
    item_entry: CosmeticEntry | None,
    item_id: Any,
    *,
    title: str,
    slot: str,
    source: str,
    sprite_choices: tuple[tuple[str, str], ...],
) -> CosmeticPreviewImage:
    """Preview one item visual using the first available sprite field."""
    if item_entry is None:
        if _has_value(item_id):
            return _error_preview(title, f"{source}: item {_fmt_value(item_id)} not found in items:", slot=slot)
        return _unavailable_preview(title, f"{source}: no item target", slot=slot)

    item = item_entry.node
    for sprite_key, sheet in sprite_choices:
        ref = _value(item, sprite_key)
        if not _has_value(ref):
            continue
        lookup_mod, origin_note = _item_sprite_lookup_mod(item_entry, sprite_key)
        path, crop, note = _item_sprite_frame(index, ref, sheet, lookup_mod)
        full_note = f"{source}: {_fmt_value(item_id)} · {sprite_key}={_fmt_value(ref)}"
        if origin_note and not isinstance(ref, Mapping):
            full_note += f" · {origin_note}"
        if note:
            full_note += f" · {note}"
        if path:
            return CosmeticPreviewImage(
                title, path, full_note, slot=slot, crop=crop, uses_green_transparency=False,
                reference_key=sprite_key,
                reference_value=_preview_reference_text(ref),
                resource_source_label=_sprite_source_label(index,ref,sheet,lookup_mod),
                sheet_info=_item_sheet_info(index,ref,sheet,lookup_mod) if sprite_key=="bigSprite" else (),
            )
        return replace(
            _no_direct_image_preview(
                title,
                ref,
                full_note,
                renderer=f"{sheet} asset unavailable or index unresolved (Tools → Original game assets)",
                slot=slot,
            ),
            reference_key=sprite_key,
            reference_value=_preview_reference_text(ref),
        )

    fields = ", ".join(k for k, _sheet in sprite_choices)
    return _unavailable_preview(title, f"{source}: item {_fmt_value(item_id)} has none of: {fields}", slot=slot)


def _corpse_bigob_preview(index: CosmeticsIndex, armor: Any) -> CosmeticPreviewImage:
    item_entry, item_id, source = _corpse_item_target_for_armor(index, armor)
    preview = _item_sprite_preview(
        index, item_entry, item_id,
        title="Bigob",
        slot="corpse_bigob",
        source=source or "corpse target",
        sprite_choices=(("bigSprite", "BIGOBS.PCK"), ("customItemPreviewIndex", "CustomItemPreviews")),
    )
    preview = replace(preview, box_size=_corpse_bigob_box_size(armor))
    return _preview_with_layout(preview, layout_group="corpse", layout_col=0, layout_row=0)


def _corpse_gib_bigob_preview(index: CosmeticsIndex, armor: Any) -> CosmeticPreviewImage | None:
    """Resolve only the regular corpse gibs BIGOB from RuleItem.tags.GIB_BIGOB.

    Burned/Gauss BIGOB variants remain report-only. The regular GIB_BIGOB is
    shown beneath Bigob, while regular GIB_FLOOROB is handled separately.
    """
    item_entry, item_id, source = _corpse_item_target_for_armor(index, armor)
    if item_entry is None:
        return None

    gib_bigob = _item_tag_value(item_entry.node, "GIB_BIGOB")
    if not _has_value(gib_bigob):
        return None

    tags_origin = _field_origin(item_entry, "tags")
    lookup_mod = _origin_mod_filter(tags_origin)
    path, note = _sprite_file_for_ref(
        index,
        gib_bigob,
        preferred_sheet="BIGOBS.PCK",
        mod_filter=lookup_mod or None,
    )
    full_note = (
        f"{source or 'corpse target'}: {_fmt_value(item_id)}"
        f" · tags.GIB_BIGOB={_fmt_value(gib_bigob)}"
    )
    if lookup_mod and not isinstance(gib_bigob, Mapping):
        full_note += f" · fieldMod={lookup_mod}"
    if note:
        full_note += f" · {note}"

    if path:
        preview = CosmeticPreviewImage(
            "Gibs bigob",
            path,
            full_note,
            slot="gib_bigob",
            uses_green_transparency=False,
            reference_key="GIB_BIGOB",
            reference_value=_preview_reference_text(gib_bigob),
        )
    else:
        preview = replace(
            _no_direct_image_preview(
                "Gibs bigob",
                gib_bigob,
                full_note,
                renderer="BIGOBS.PCK asset unavailable or index unresolved (Tools → Original game assets)",
                slot="gib_bigob",
            ),
            reference_key="GIB_BIGOB",
            reference_value=_preview_reference_text(gib_bigob),
        )

    preview = replace(preview, box_size=_corpse_bigob_box_size(armor))
    return _preview_with_layout(preview, layout_group="corpse", layout_col=0, layout_row=1)


def _corpse_gib_floorob_preview(index: CosmeticsIndex, armor: Any) -> CosmeticPreviewImage | None:
    """Resolve the regular corpse gibs FLOOROB from RuleItem.tags.GIB_FLOOROB."""
    item_entry, item_id, source = _corpse_item_target_for_armor(index, armor)
    if item_entry is None:
        return None

    gib_floorob = _item_tag_value(item_entry.node, "GIB_FLOOROB")
    refs = _report_ref_values(gib_floorob)
    if not refs:
        return None

    tags_origin = _field_origin(item_entry, "tags")
    lookup_mod = _origin_mod_filter(tags_origin)
    resolved_paths: list[str] = []
    notes: list[str] = []
    for ref in refs:
        path, note = _sprite_file_for_ref(
            index,
            ref,
            preferred_sheet="FLOOROB.PCK",
            mod_filter=lookup_mod or None,
        )
        if path:
            resolved_paths.append(path)
        notes.append(f"{_fmt_value(ref)}" + (f" · {note}" if note else ""))

    full_note = (
        f"{source or 'corpse target'}: {_fmt_value(item_id)}"
        f" · tags.GIB_FLOOROB={_fmt_value(gib_floorob)}"
    )
    if lookup_mod and not isinstance(gib_floorob, Mapping):
        full_note += f" · fieldMod={lookup_mod}"
    if notes:
        full_note += " · " + "; ".join(notes)

    if resolved_paths:
        preview = CosmeticPreviewImage(
            "Gibs",
            resolved_paths[0],
            full_note,
            slot="gib_floor_object",
            image_paths=tuple(resolved_paths),
            uses_green_transparency=True,
            reference_key="GIB_FLOOROB",
            reference_value=_preview_reference_text(gib_floorob),
        )
    else:
        preview = replace(
            _no_direct_image_preview(
                "Gibs",
                refs[0],
                full_note,
                renderer="FLOOROB.PCK asset unavailable or index unresolved (Tools → Original game assets)",
                slot="gib_floor_object",
            ),
            reference_key="GIB_FLOOROB",
            reference_value=_preview_reference_text(gib_floorob),
        )

    preview = replace(preview, box_size=_corpse_floor_box_size(armor))
    return _preview_with_layout(preview, layout_group="corpse", layout_col=2, layout_row=0)


def _item_floor_sprite_path(index: CosmeticsIndex, item_entry: CosmeticEntry, item_id: str) -> tuple[str | None, str]:
    item = item_entry.node
    ref = _value(item, "floorSprite")
    if not _has_value(ref):
        return None, f"{item_id}: no floorSprite"

    field_origin = _field_origin(item_entry, "floorSprite")
    field_mod = _origin_mod_filter(field_origin)

    # Standard/base-game item entries reference the vanilla sheet namespace.
    # Later loaded mods may override those vanilla FLOOROB.PCK indexes.  For
    # those origins, use the effective loaded sheet rather than requiring an
    # xcom1-local extraSprites entry.  Mod-authored item refs stay strict and
    # mod-local, preserving the v40 numeric-index collision fix.
    effective_sheet = _origin_is_standard_base(field_origin)
    lookup_mod = None if effective_sheet else field_mod

    path, note = _sprite_file_for_ref(index, ref, preferred_sheet="FLOOROB.PCK", mod_filter=lookup_mod)
    mod_note = f" · fieldMod={field_mod}" if field_mod and not isinstance(ref, Mapping) else ""
    if effective_sheet:
        mod_note += " · standardBaseItem=effective FLOOROB.PCK"
    if path:
        return path, f"{item_id} · floorSprite={_fmt_value(ref)}{mod_note}" + (f" · {note}" if note else "")
    return None, f"{item_id} · floorSprite={_fmt_value(ref)}{mod_note} · {note}"


def _corpse_floor_composite_preview(
    index: CosmeticsIndex,
    armor: Any,
    armor_entry: CosmeticEntry | None = None,
) -> CosmeticPreviewImage | None:
    if _armor_tile_size(armor) < 2:
        return None
    corpse_battle = _armor_value(armor, "corpseBattle")
    field_mod = _field_mod_filter(armor_entry, "corpseBattle") if armor_entry is not None else ""
    targets = [target for _label, target in _iter_visual_reference_targets(corpse_battle) if _has_value(target)]

    # First, try the normal broad path: corpseBattle values may be real item ids,
    # and item definitions may come from a parent mod through the merged index.
    paths: list[str] = []
    parts=[]
    notes: list[str] = []
    missing=[]
    for target in targets:
        item_id = _stable_id(target)
        item_entry = index.items.get(item_id)
        if item_entry is not None:
            ref=_value(item_entry.node,'floorSprite');lookup,_=_item_sprite_lookup_mod(item_entry,'floorSprite')
            path,crop,note=_item_sprite_frame(index,ref,'FLOOROB.PCK',lookup)
        else:
            crop=None
            # Direct symbolic sprite resolution is kept only as an
            # extraSprites-backed path.  Direct Resources fallback is disabled
            # here because it can match unrelated short inventory files and can
            # be slow on large mod resource trees.
            path, note = _sprite_file_for_ref(
                index, target, mod_filter=field_mod, allow_direct_resources=False
            )
            if path:
                note = f"{item_id} · direct corpseBattle sprite" + (f" · {note}" if note else "")
            else:
                note = (
                    f"{item_id} · direct corpseBattle sprite unresolved; "
                    f"{note or 'no image-backed extraSprites entry found'}"
                )
        if not path:missing.append(item_id)
        if path:
            paths.append(path);parts.append((path,crop))
            notes.append(note)
        if len(paths) >= 4:
            break

    if missing and len(targets)>1:
        return replace(_error_preview('Floorob','Missing corpse part images: '+', '.join(missing),slot='floor_object'),layout_group='corpse',box_size=_corpse_floor_box_size(armor))
    if len(paths) <= 1:
        return None
    return CosmeticPreviewImage(
        "Floorob",
        paths[0],
        "2x2 floorob raw order: raw[0] top at (16,0), raw[1] right at (32,8), raw[2] left at (0,8), raw[3] bottom at (16,14); " + "; ".join(notes[:4]),
        slot="floor_object",
        layout_group="corpse",
        layout_col=1,
        layout_row=0,
        box_size=_corpse_floor_box_size(armor),
        image_paths=tuple(paths[:4]),
        composite_layout="2x2_floorob",
        frame_parts=tuple(parts),
        resource_source_label="; ".join(dict.fromkeys(_sprite_source_label(index,_value(index.items[_stable_id(target)].node,"floorSprite"),"FLOOROB.PCK",_field_mod_filter(index.items[_stable_id(target)],"floorSprite")) for target in targets[:4] if _stable_id(target) in index.items)),
        uses_green_transparency=True,
        reference_key="floorSprite",
        reference_value=", ".join(
            _preview_reference_text(_value(index.items.get(_stable_id(target)).node, "floorSprite"))
            for target in targets[:4]
            if index.items.get(_stable_id(target)) is not None
            and _has_value(_value(index.items.get(_stable_id(target)).node, "floorSprite"))
        ),
    )


def _corpse_floor_preview(index: CosmeticsIndex, armor: Any, armor_entry: CosmeticEntry | None = None) -> CosmeticPreviewImage:
    composite = _corpse_floor_composite_preview(index, armor, armor_entry)
    if composite is not None:
        return composite
    item_entry, item_id, source = _corpse_item_target_for_armor(index, armor)
    preview = _item_sprite_preview(
        index, item_entry, item_id,
        title="Floorob",
        slot="floor_object",
        source=source or "corpse target",
        sprite_choices=(("floorSprite", "FLOOROB.PCK"), ("bigSprite", "BIGOBS.PCK")),
    )
    preview = replace(preview, box_size=_corpse_floor_box_size(armor))
    return _preview_with_layout(preview, layout_group="corpse", layout_col=1, layout_row=0)


def _item_preview_for_item_id(index: CosmeticsIndex, item_id: Any, *, title: str, slot: str, source: str) -> CosmeticPreviewImage:
    if not _has_value(item_id):
        return _unavailable_preview(title, f"{source}: no item id", slot=slot)
    item_s = _stable_id(item_id)
    item_entry = index.items.get(item_s)
    return _item_sprite_preview(
        index, item_entry, item_s,
        title=title,
        slot=slot,
        source=source,
        sprite_choices=(
            ("bigSprite", "BIGOBS.PCK"),
            ("floorSprite", "FLOOROB.PCK"),
            ("handSprite", "HANDOB.PCK"),
            ("specialIconSprite", "SPICONS.DAT"),
            ("customItemPreviewIndex", "CustomItemPreviews"),
        ),
    )


def _collect_item_ids_from_value(index: CosmeticsIndex, value: Any) -> list[str]:
    """Collect item ids from arbitrary YAML-ish values, preserving first-seen order.

    This intentionally only returns IDs that exist in items:.  Weapon-set names
    are handled by _builtin_weapon_choices(), because weightedBuiltInWeaponSets
    usually points at weaponSets: entries rather than items: directly.
    """
    parsed = _parse_row_yaml_value(value)
    out: list[str] = []

    def add(candidate: Any) -> None:
        if not isinstance(candidate, str):
            return
        text = candidate.strip()
        if not text:
            return
        if text in index.items:
            out.append(text)

    def walk(obj: Any) -> None:
        if isinstance(obj, Mapping):
            for k, v in obj.items():
                add(k)
                walk(v)
        elif isinstance(obj, (list, tuple, set)):
            for item in obj:
                walk(item)
        else:
            add(obj)

    walk(parsed)
    return out



def _item_display_name(index: CosmeticsIndex, item_id: Any) -> str:
    """Return the shortest useful user-facing item label for preview cards."""
    item_s = _stable_id(item_id).strip()
    if not item_s:
        return "Item"
    entry = index.items.get(item_s)
    if entry is None or not _is_mapping(entry.node):
        return item_s
    name = _value(entry.node, "name")
    if _has_value(name):
        return _stable_id(name)
    return item_s


def _split_label_tokens(text: str) -> list[str]:
    import re
    return [t for t in re.split(r"[_\s\-]+", text or "") if t and t.upper() != "STR"]


def _compact_similar_weapon_choice_titles(choices: list["_BuiltinWeaponChoice"]) -> list["_BuiltinWeaponChoice"]:
    """Generate compact weighted weapon-set headers from unique suffixes.

    The old compactor removed every token shared by all weighted set names.
    That helped with long IDs, but mixed or clipped headers could still show
    repeated stems while hiding the important suffix, e.g. several
    KHORNE_BERSERKER_AXE_* choices losing PLASMAPISTOL/COMBIBOLTER/GRAVPISTOL
    in the visible UI.  Prefer the shortest trailing token sequence that is
    unique among weighted choices, because the suffix is usually the weapon or
    loadout differentiator.  If only the full title is unique, combine the
    first differing prefix token with the trailing suffix so the visible label
    still keeps the important end token.
    """
    weighted_positions = [
        i for i, c in enumerate(choices)
        if c.field == "weightedBuiltInWeaponSets" and c.title
    ]
    if len(weighted_positions) < 2:
        return choices

    token_lists = [_split_label_tokens(choices[i].title) for i in weighted_positions]
    if not token_lists or any(not ts for ts in token_lists):
        return choices

    def suffix(tokens: list[str], count: int) -> str:
        if count <= 0:
            return ""
        return "_".join(tokens[-count:]).strip("_")

    def collision_count(candidate: str, candidates: list[str]) -> int:
        return sum(1 for other in candidates if other == candidate)

    def first_differing_token_index(tokens: list[str]) -> int:
        for idx, token in enumerate(tokens):
            same = True
            for other in token_lists:
                if idx >= len(other) or other[idx] != token:
                    same = False
                    break
            if not same:
                return idx
        return 0

    compact_by_position: dict[int, str] = {}
    for local_idx, choice_idx in enumerate(weighted_positions):
        tokens = token_lists[local_idx]
        compact = ""
        used_full_title = False
        for count in range(1, len(tokens) + 1):
            candidate = suffix(tokens, count)
            if not candidate:
                continue
            all_candidates = [suffix(other, count) for other in token_lists]
            if collision_count(candidate, all_candidates) == 1:
                compact = candidate
                used_full_title = (count == len(tokens))
                break

        # If the only unique suffix is the entire title, preserve the suffix but
        # add the first differing earlier token instead of returning a long ID
        # that may clip off the suffix again.
        if compact and used_full_title and len(tokens) > 2:
            diff_idx = first_differing_token_index(tokens)
            for tail_count in range(1, len(tokens)):
                parts = [tokens[diff_idx]]
                tail = tokens[-tail_count:]
                for t in tail:
                    if t not in parts:
                        parts.append(t)
                candidate = "_".join(parts).strip("_")
                all_candidates = []
                for other in token_lists:
                    other_diff = first_differing_token_index(other)
                    other_parts = [other[other_diff]]
                    other_tail = other[-tail_count:]
                    for t in other_tail:
                        if t not in other_parts:
                            other_parts.append(t)
                    all_candidates.append("_".join(other_parts).strip("_"))
                if candidate and collision_count(candidate, all_candidates) == 1:
                    compact = candidate
                    break

        # If titles are exact duplicates, no suffix can be unique. Keep the
        # original and add a stable occurrence number so the headers do not
        # collapse into indistinguishable columns.
        if not compact:
            compact = f"{choices[choice_idx].title}_{local_idx + 1}"

        compact_by_position[choice_idx] = compact

    out: list[_BuiltinWeaponChoice] = []
    for i, c in enumerate(choices):
        compact = compact_by_position.get(i)
        out.append(replace(c, title=compact) if compact else c)
    return out


def _truthy_ruleset_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "t", "yes", "y"}


def _item_fixed_weapon_state(index: CosmeticsIndex, item_id: Any) -> tuple[bool, bool]:
    item_s = _stable_id(item_id).strip()
    if not item_s:
        return False, False
    entry = index.items.get(item_s)
    if entry is None or not _is_mapping(entry.node):
        return False, False
    return True, _truthy_ruleset_value(_value(entry.node, "fixedWeapon"))


def _living_weapon_item_id(row: Mapping[str, Any]) -> str:
    if not _truthy_ruleset_value(row.get("livingWeapon")):
        return ""
    race_s = _stable_id(row.get("race")).strip()
    if not race_s:
        return ""
    if race_s.startswith("STR_"):
        race_s = race_s[4:]
    return f"{race_s}_WEAPON"


@dataclass(frozen=True)
class _BuiltinWeaponChoice:
    field: str
    choice_key: str
    title: str
    source: str
    item_ids: tuple[str, ...] = ()
    set_id: str = ""
    weight: str = ""
    status: str = "OK"
    detail: str = ""


def _weapon_set_item_ids(index: CosmeticsIndex, set_id: Any) -> tuple[list[str], CosmeticEntry | None]:
    set_s = _stable_id(set_id).strip()
    if not set_s:
        return [], None
    entry = index.weapon_sets.get(set_s)
    if entry is None:
        return [], None
    return _collect_item_ids_from_value(index, _value(entry.node, "weapons")), entry


def _builtin_weapon_choices(index: CosmeticsIndex, row: Mapping[str, Any], armor: Any | None = None) -> list[_BuiltinWeaponChoice]:
    """Return one dynamic display choice for each weapon-set option.

    Choices are emitted in the same relative order as the source unit fields
    when the row mapping preserves key order.  Each choice later becomes one
    weapon column; each item inside that choice becomes one row in that column.
    """
    out: list[_BuiltinWeaponChoice] = []

    def _first_present_row_value(*keys: str) -> tuple[str, Any]:
        for key in keys:
            if key in row:
                parsed = _parse_row_yaml_value(row.get(key))
                if _has_value(parsed):
                    return key, parsed
        return "", None

    def _first_present_armor_value(*keys: str) -> tuple[str, Any]:
        if armor is None:
            return "", None
        for key in keys:
            parsed = _armor_value(armor, key)
            if _has_value(parsed):
                return key, parsed
        return "", None

    def _append_built_in_weapons_choice(owner: str, key: str, parsed: Any) -> None:
        ids = _collect_item_ids_from_value(index, parsed)
        choice_key = f"{owner}.{key}"
        if ids:
            out.append(_BuiltinWeaponChoice(
                field=key,
                choice_key=choice_key,
                title=key,
                source=choice_key,
                item_ids=tuple(ids),
            ))
        else:
            out.append(_BuiltinWeaponChoice(
                field=key,
                choice_key=choice_key,
                title=key,
                source=choice_key,
                status="UNRESOLVED",
                detail=f"{owner} {key} exists but no item ids were found in items:",
            ))

    def append_unit_built_in_weapons() -> None:
        key, parsed = _first_present_row_value("builtInWeapons", "builtinWeapons", "builtinweapons")
        if key:
            _append_built_in_weapons_choice("unit", key, parsed)

    def append_armor_built_in_weapons() -> None:
        key, parsed = _first_present_armor_value("builtInWeapons", "builtinWeapons", "builtinweapons")
        if key:
            _append_built_in_weapons_choice("armor", key, parsed)

    def append_living_weapon() -> None:
        derived = _living_weapon_item_id(row)
        if not derived:
            return
        exists, is_fixed = _item_fixed_weapon_state(index, derived)
        if exists:
            detail = "derived from livingWeapon race; fixedWeapon=true" if is_fixed else "derived from livingWeapon race; WARNING: item exists but fixedWeapon is not true"
            out.append(_BuiltinWeaponChoice(
                field="livingWeapon",
                choice_key="unit.livingWeapon.derivedWeapon",
                title="Living",
                source=f"livingWeapon race -> {derived}",
                item_ids=(derived,),
                status="OK",
                detail=detail,
            ))
        else:
            # Do not create an Error image card for missing derived living
            # weapons.  The debug log still reports the unresolved derived id;
            # the visual panel should only render a living-weapon card when an
            # actual item exists and can be resolved.
            return

    def append_built_in() -> None:
        parsed = _parse_row_yaml_value(row.get("builtInWeaponSets"))
        if not _has_value(parsed):
            return
        if isinstance(parsed, list):
            for i, group in enumerate(parsed):
                ids = _collect_item_ids_from_value(index, group)
                if ids:
                    out.append(_BuiltinWeaponChoice(
                        field="builtInWeaponSets",
                        choice_key=f"unit.builtInWeaponSets.set[{i}]",
                        title=f"builtIn[{i}]",
                        source=f"builtInWeaponSets[{i}]",
                        item_ids=tuple(ids),
                    ))
                elif _has_value(group):
                    out.append(_BuiltinWeaponChoice(
                        field="builtInWeaponSets",
                        choice_key=f"unit.builtInWeaponSets.set[{i}]",
                        title=f"builtIn[{i}]",
                        source=f"builtInWeaponSets[{i}]",
                        status="UNRESOLVED",
                        detail="set exists but no item ids were found in items:",
                    ))
        else:
            ids = _collect_item_ids_from_value(index, parsed)
            if ids:
                out.append(_BuiltinWeaponChoice(
                    field="builtInWeaponSets",
                    choice_key="unit.builtInWeaponSets",
                    title="builtIn",
                    source="builtInWeaponSets",
                    item_ids=tuple(ids),
                ))

    def append_weighted() -> None:
        weighted = _parse_row_yaml_value(row.get("weightedBuiltInWeaponSets"))
        # A weighted list can repeat the same weaponSet in several probability
        # groups.  The visuals panel is for at-a-glance art, so show each
        # weighted weaponSet target once.
        seen_weighted_sets: set[str] = set()
        seen_weighted_payloads: set[tuple[str, ...]] = set()

        def add_weighted_choice(set_id: Any, weight: Any, group_index: int, choice_index: int) -> None:
            set_s = _stable_id(set_id).strip()
            key = f"unit.weightedBuiltInWeaponSets.group[{group_index}].choice[{choice_index}]"
            weight_s = _stable_id(weight).strip()
            title = set_s
            if not set_s:
                return
            if set_s in seen_weighted_sets:
                return
            ids, set_entry = _weapon_set_item_ids(index, set_s)
            payload = tuple(ids) if ids else (set_s,)
            if payload in seen_weighted_payloads:
                return
            seen_weighted_sets.add(set_s)
            seen_weighted_payloads.add(payload)
            if set_entry is not None:
                out.append(_BuiltinWeaponChoice(
                    field="weightedBuiltInWeaponSets",
                    choice_key=key,
                    title=title,
                    source=f"weightedBuiltInWeaponSets[{group_index}] -> weaponSets:{set_s}",
                    item_ids=tuple(ids),
                    set_id=set_s,
                    weight=weight_s,
                    status="OK" if ids else "MISSING_DATA",
                    detail="weaponSet resolved but no item ids were found in its weapons list" if not ids else "",
                ))
                return
            if set_s in index.items:
                out.append(_BuiltinWeaponChoice(
                    field="weightedBuiltInWeaponSets",
                    choice_key=key,
                    title=title,
                    source=f"weightedBuiltInWeaponSets[{group_index}] direct item",
                    item_ids=(set_s,),
                    weight=weight_s,
                ))
                return
            out.append(_BuiltinWeaponChoice(
                field="weightedBuiltInWeaponSets",
                choice_key=key,
                title=title,
                source=f"weightedBuiltInWeaponSets[{group_index}]",
                set_id=set_s,
                weight=weight_s,
                status="UNRESOLVED",
                detail="weighted weaponSet target not found in weaponSets: or items:",
            ))

        if not _has_value(weighted):
            return
        if isinstance(weighted, list):
            for gi, group in enumerate(weighted):
                if isinstance(group, Mapping):
                    for ci, (set_id, weight) in enumerate(group.items()):
                        add_weighted_choice(set_id, weight, gi, ci)
                else:
                    ids = _collect_item_ids_from_value(index, group)
                    if ids:
                        payload = tuple(ids)
                        if payload in seen_weighted_payloads:
                            continue
                        seen_weighted_payloads.add(payload)
                        out.append(_BuiltinWeaponChoice(
                            field="weightedBuiltInWeaponSets",
                            choice_key=f"unit.weightedBuiltInWeaponSets.group[{gi}]",
                            title=f"weighted[{gi}]",
                            source=f"weightedBuiltInWeaponSets[{gi}]",
                            item_ids=tuple(ids),
                        ))
                    elif isinstance(group, str):
                        add_weighted_choice(group, "", gi, 0)
        elif isinstance(weighted, Mapping):
            for ci, (set_id, weight) in enumerate(weighted.items()):
                add_weighted_choice(set_id, weight, 0, ci)
        elif isinstance(weighted, str):
            add_weighted_choice(weighted, "", 0, 0)

    source_order: list[str] = []
    try:
        for key in row.keys():
            if key in {"builtInWeapons", "builtinWeapons", "builtinweapons", "builtInWeaponSets", "weightedBuiltInWeaponSets"} and key not in source_order:
                source_order.append(key)
    except Exception:
        pass
    # livingWeapon derives a fixed weapon from race and belongs in the same
    # dynamic weapon area as built-ins.  Unit-level values are emitted first
    # when present; armor-level values are emitted immediately after melee so
    # inherited/armor weapons are visible too.
    append_living_weapon()
    append_unit_built_in_weapons()
    append_armor_built_in_weapons()

    if not source_order:
        source_order = ["builtInWeaponSets", "weightedBuiltInWeaponSets"]

    for key in source_order:
        if key in {"builtInWeapons", "builtinWeapons", "builtinweapons"}:
            # Already handled above so it appears before weapon sets.
            continue
        if key == "builtInWeaponSets":
            append_built_in()
        elif key == "weightedBuiltInWeaponSets":
            append_weighted()

    return _compact_similar_weapon_choice_titles(out)


def _builtin_weapon_previews(index: CosmeticsIndex, row: Mapping[str, Any], armor: Any | None = None) -> list[CosmeticPreviewImage]:
    choices = _builtin_weapon_choices(index, row, armor)
    if not choices:
        return []

    previews: list[CosmeticPreviewImage] = []
    # Column 0 is reserved for meleeWeapon.  Built-in/weighted choices start at
    # column 1 in the order produced by _builtin_weapon_choices().
    for choice_col, choice in enumerate(choices, start=1):
        if not choice.item_ids:
            slot = f"weapon_col_{choice_col}_row_0"
            if choice.status == "UNRESOLVED":
                p = _error_preview(choice.title, choice.detail or "weapon set target unresolved", slot=slot)
            else:
                p = _metadata_preview(choice.title, choice.detail or "weapon set metadata resolved but no item images found", slot=slot)
            p = replace(p, box_size=p.box_size or _weapon_box_size(), column_header=choice.title,loadout_name=choice.title)
            previews.append(_preview_with_layout(p, layout_group="weapon", layout_col=choice_col, layout_row=0))
            continue

        ordered_unique: list[str] = []
        counts: dict[str, int] = {}
        for item_id in choice.item_ids:
            item_s = _stable_id(item_id)
            counts[item_s] = counts.get(item_s, 0) + 1
            if item_s not in ordered_unique:
                ordered_unique.append(item_s)

        for row_index, item_id in enumerate(ordered_unique):
            slot = f"weapon_col_{choice_col}_row_{row_index}"
            title = _item_display_name(index, item_id)
            quantity = counts.get(item_id, 1)
            preview = _item_preview_for_item_id(
                index, item_id,
                title=title,
                slot=slot,
                source=f"{choice.source}.weapon[{row_index}]",
            )
            note = f"{choice.source}: {item_id}"
            if quantity > 1:
                note += f" · quantity=×{quantity}"
            if choice.set_id:
                note += f" · set={choice.set_id}"
            if choice.weight:
                note += f" · weight={choice.weight}"
            if choice.detail:
                note += f" · {choice.detail}"
            if preview.note:
                note += f" · {preview.note}"
            previews.append(CosmeticPreviewImage(
                preview.title,
                preview.path,
                note,
                crop=preview.crop,
                display_size=preview.display_size,
                display_scale=preview.display_scale,
                box_size=preview.box_size or _weapon_box_size(),
                message=preview.message,
                slot=slot,
                visual_state=preview.visual_state,
                layout_group="weapon",
                layout_col=choice_col,
                layout_row=row_index,
                image_paths=preview.image_paths,
                composite_layout=preview.composite_layout,
                composite_parts=preview.composite_parts,
                renderer_name=preview.renderer_name,
                uses_green_transparency=False,
                column_header=choice.title,
                loadout_name=choice.title,
                subject_id=item_id,
                subject_text=_language_name(index,_item_display_name(index,item_id)) or _item_display_name(index,item_id),
                quantity=quantity,
                reference_key=preview.reference_key,
                reference_value=preview.reference_value,
            ))
    return previews

def _melee_weapon_preview(index: CosmeticsIndex, row: Mapping[str, Any]) -> CosmeticPreviewImage:
    val = _row_lookup_value(row, "meleeWeapon")
    if not _has_value(val) or _is_disabled_reference(val):
        preview = _unavailable_preview("Melee", "unit has no meleeWeapon", slot="melee_weapon")
    else:
        preview = _item_preview_for_item_id(index, val, title="Melee", slot="melee_weapon", source="unit.meleeWeapon")
    preview = replace(preview, box_size=preview.box_size or _weapon_box_size(), column_header="Melee",loadout_name="Melee",subject_id=_stable_id(val) if _has_value(val) and not _is_disabled_reference(val) else "",subject_text=(_language_name(index,_item_display_name(index,val)) or _item_display_name(index,val)) if _has_value(val) and not _is_disabled_reference(val) else "")
    return _preview_with_layout(preview, layout_group="weapon", layout_col=0, layout_row=0)


def _spawn_unit_preview(index: CosmeticsIndex, row: Mapping[str, Any]) -> CosmeticPreviewImage:
    spawn_id = _row_lookup_value(row, "spawnUnit")
    if not _has_value(spawn_id) or _is_disabled_reference(spawn_id):
        p = _unavailable_preview("Spawn", "unit has no spawnUnit", slot="spawn_unit")
        return _preview_with_layout(replace(p, box_size=(64, 80)), layout_group="corpse", layout_col=2, layout_row=0)

    spawn_s = _stable_id(spawn_id)
    unit_entry = index.units.get(spawn_s)
    if unit_entry is None:
        return _preview_with_layout(_error_preview("Spawn", f"spawnUnit {spawn_s} not found in units:", slot="spawn_unit"), layout_group="corpse", layout_col=2, layout_row=0)

    spawn_armor_id = _stable_id(_value(unit_entry.node, "armor"))
    armor_entry = index.armors.get(spawn_armor_id)
    if armor_entry is None:
        return _preview_with_layout(_error_preview("Spawn", f"spawnUnit {spawn_s} armor {spawn_armor_id!r} not found", slot="spawn_unit"), layout_group="corpse", layout_col=2, layout_row=0)

    armor = armor_entry.node
    sprite_sheet = _armor_value(armor, "spriteSheet")
    sprite_entry = _latest_sprite_entry_for_ref(index, sprite_sheet, mod_filter=_field_mod_filter(armor_entry, "spriteSheet"))
    path, used_index, sheet_label = _sprite_sheet_image_for_armor(index, armor_entry, armor, sprite_sheet, sprite_entry)
    if path:
        note = f"{spawn_s} -> armor {spawn_armor_id}"
        routine = _drawing_routine_int(armor)
        effective_routine = _effective_drawing_routine(armor)
        parts = _drawing_routine_front_parts(armor)
        layered_parts = _drawing_routine_layered_front_parts(armor)
        if layered_parts is not None:
            return CosmeticPreviewImage(
                "Spawn", path, f"{note} DR{effective_routine} {_drawing_routine_layered_front_label(armor)}",
                crop=None, box_size=_standing_box_size(armor), slot="spawn_unit",
                layout_group="corpse", layout_col=2, layout_row=0,
                composite_layout="drawingRoutine0Front", composite_parts=layered_parts,
                renderer_name=f"spawn drawingRoutine {effective_routine} front",
                uses_green_transparency=True,
                reference_key="spriteSheet",
                reference_value=_preview_reference_text(sprite_sheet),
            )
        if _armor_tile_size(armor) >= 2 and parts is not None:
            return CosmeticPreviewImage(
                "Spawn", path, f"{note} DR{routine} parts={list(parts)}",
                crop=None, box_size=_standing_box_size(armor), slot="spawn_unit",
                layout_group="corpse", layout_col=2, layout_row=0,
                composite_layout="drawingRoutine2x2Front", composite_parts=parts,
                renderer_name=f"spawn drawingRoutine {routine} 2x2 front",
                uses_green_transparency=True,
                reference_key="spriteSheet",
                reference_value=_preview_reference_text(sprite_sheet),
            )
        return CosmeticPreviewImage(
            "Spawn", path, f"{note} {sheet_label}",
            crop=_standing_south_crop(sprite_entry, armor), box_size=_standing_box_size(armor),
            slot="spawn_unit", layout_group="corpse", layout_col=2, layout_row=0,
            renderer_name="spawn fallback standing crop", uses_green_transparency=True,
            reference_key="spriteSheet",
            reference_value=_preview_reference_text(sprite_sheet),
        )

    return _preview_with_layout(_metadata_preview("Spawn", f"{spawn_s} -> armor {spawn_armor_id}; spriteSheet exists but renderer is pending", slot="spawn_unit"), layout_group="corpse", layout_col=2, layout_row=0)


def _preview_target_summary(index: CosmeticsIndex, ref: Any) -> str:
    parts: list[str] = []
    for label, target in _iter_visual_reference_targets(ref):
        if not _has_value(target):
            parts.append(f"{label}: empty")
            continue
        target_s = _stable_id(target)
        if target_s in index.items:
            parts.append(f"{label}: item {target_s}")
        elif target_s in index.armors:
            parts.append(f"{label}: armor {target_s}")
        elif _latest_sprite_entry_for_ref(index, target) is not None:
            parts.append(f"{label}: extraSprites {target_s}")
        else:
            parts.append(f"{label}: base/internal {target_s}")
    return "; ".join(parts)


def _armor_visual_metadata_preview(index: CosmeticsIndex, armor: Any, *, title: str, key: str, renderer: str) -> CosmeticPreviewImage:
    ref = _armor_value(armor, key)
    slot = title.lower().replace(" / ", "_").replace(" ", "_")
    if not _has_value(ref):
        return _unavailable_preview(title, f"armor has no {key}", slot=slot)
    target_summary = _preview_target_summary(index, ref)
    note = f"armor.{key}: {_fmt_value(ref)}"
    if target_summary:
        note += f" · targets: {target_summary}"
    note += f" · {renderer}"
    return _metadata_preview(title, note, slot=slot)


def _ufopaedia_entries_for_id(index: CosmeticsIndex, article_id: Any) -> list[CosmeticEntry]:
    key = _stable_id(article_id)
    entries = list(index.ufopaedia_by_id.get(key, []))
    if not entries:
        fallback = index.ufopaedia.get(key)
        if fallback is not None:
            entries.append(fallback)
    return entries


def _ufopaedia_entry_for_id(index: CosmeticsIndex, article_id: Any,
                             preferred_type_id: int | None = None, *,
                             require_preferred: bool = False) -> CosmeticEntry | None:
    entries = _ufopaedia_entries_for_id(index, article_id)
    if preferred_type_id is not None:
        for entry in reversed(entries):
            try:
                if int(_value(entry.node, "type_id")) == preferred_type_id:
                    return entry
            except Exception:
                continue
        if require_preferred:
            return None
    return entries[-1] if entries else None


def _requirement_ids(value: Any) -> list[str]:
    """Return scalar requirement ids in source order.

    ``requires`` is normally a list, but mods occasionally use a single scalar.
    Nested collection shapes are flattened conservatively; mappings are ignored
    because they do not represent normal ufopaedia requirement ids.
    """
    out: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, (list, tuple, set)):
            for child in item:
                walk(child)
            return
        if isinstance(item, Mapping) or item is None:
            return
        text = _stable_id(item).strip()
        if text and text not in out:
            out.append(text)

    walk(value)
    return out


_UFOPAEDIA_REQUIREMENT_KEYS = (
    "requires", "required",
    "requiresBaseFunc", "requiresBuy", "requiresManufacture", "requiresResearch",
    "requiresItem", "requiresItems", "requiresArticle",
)


def _append_unique_id(out: list[str], ident: Any) -> None:
    for value in _requirement_ids(ident):
        if value not in out:
            out.append(value)


def _append_item_recovery_targets(index: CosmeticsIndex, out: list[str], item_id: Any) -> None:
    """Add recoveryTransformation target(s) for a corpse item when present."""
    for ident in _requirement_ids(item_id):
        entry = index.items.get(ident)
        if entry is None:
            continue
        for key in ("recoveryTransformation", "recoveryTransformations"):
            value = _value(entry.node, key)
            for recovered in _requirement_ids(value):
                if recovered not in out:
                    out.append(recovered)


def _codex_requirement_targets(index: CosmeticsIndex, row: Mapping[str, Any], armor: Any) -> list[str]:
    """Return unit/corpse/live-capture ids used by UFOpedia matching.

    v85 includes unit.liveAlien, live_capture/liveCapture, corpseItem,
    corpseBattle, corpseGeo, and corpse item recoveryTransformation targets.  UFOpedia
    matching also checks article id directly, because many articles are named
    after the unit even when the requirement list is sparse.
    """
    out: list[str] = []
    source_ref = row.get("_ref") if _is_mapping(row) else None

    unit_values = [
        row.get("type"),
        row.get("liveAlien"),
        row.get("live_capture"),
        row.get("liveCapture"),
    ]
    if _is_mapping(source_ref):
        unit_values.extend([
            _value(source_ref, "type"),
            _value(source_ref, "liveAlien"),
            _value(source_ref, "live_capture"),
            _value(source_ref, "liveCapture"),
        ])

    for value in unit_values:
        _append_unique_id(out, value)

    corpse_values = [
        _armor_value(armor, "corpseItem"),
        _armor_value(armor, "corpseBattle"),
        _armor_value(armor, "corpseGeo"),
    ]
    for value in corpse_values:
        before = list(out)
        _append_unique_id(out, value)
        for ident in out[len(before):]:
            _append_item_recovery_targets(index, out, ident)

    return out


def _language_lookup(index: CosmeticsIndex, key: Any) -> tuple[str, CosmeticOrigin | None]:
    ident = _stable_id(key).strip()
    if not ident:
        return "", None
    locales = getattr(index, "language_strings_by_locale", {}) or {}
    origins_by_locale = getattr(index, "language_string_origins_by_locale", {}) or {}
    selected = current_cosmetics_language(index)
    search_locales: list[str] = []
    for locale in (selected, "en-US", "en-GB"):
        if locale and locale in locales and locale not in search_locales:
            search_locales.append(locale)
    for locale in available_cosmetics_languages(index):
        if locale not in search_locales:
            search_locales.append(locale)
    for locale in search_locales:
        strings = locales.get(locale, {})
        if ident in strings:
            return strings.get(ident, ""), origins_by_locale.get(locale, {}).get(ident)
    # Backward compatibility for indexes built before v84.
    return index.language_strings.get(ident, ""), index.language_string_origins.get(ident)


def _language_name(index: CosmeticsIndex, key: Any) -> str:
    raw, _origin = _language_lookup(index, key)
    return _game_text_to_plain(raw) if raw else ""


def _codex_requirement_pairs(entry: CosmeticEntry) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for key in _UFOPAEDIA_REQUIREMENT_KEYS:
        for ident in _requirement_ids(_value(entry.node, key)):
            if (key, ident) not in pairs:
                pairs.append((key, ident))
    return pairs


def _codex_requirement_display_ids(entry: CosmeticEntry) -> list[str]:
    """Return visible UFOpedia requirement ids under one user-facing label.

    Rulesets use both ``required`` and ``requires`` plus several specialised
    requirement keys.  The UI should not display separate ``required:`` and
    ``requires:`` blocks; present all resolved requirement ids as ``Requires``
    while keeping exact key names in resolver/debug internals.
    """
    out: list[str] = []
    for _key, ident in _codex_requirement_pairs(entry):
        if ident and ident not in out:
            out.append(ident)
    return out

def _game_text_to_plain(text: str) -> str:
    """Convert common OpenXcom language tokens to readable preview text."""
    if not text:
        return ""
    out = str(text)
    replacements = {
        "{NEWLINE}": "\n",
        "{SMALLLINE}": "\n",
        "{ALT}": "\n",
        "{TAB}": "\t",
    }
    for token, repl in replacements.items():
        out = out.replace(token, repl)
    # Keep format placeholders like {0}; only collapse excessive blank lines.
    out = out.replace("\\n", "\n")
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def _codex_text_candidates(entry: CosmeticEntry, image_id: str) -> tuple[str, list[str]]:
    node = entry.node
    article_id = _stable_id(_value(node, "id")).strip()
    title_key = _stable_id(
        _value(node, "title") or _value(node, "title_id") or _value(node, "name") or article_id
    ).strip()

    body_keys: list[str] = []
    for key in (
        _value(node, "text"), _value(node, "text_id"), _value(node, "textID"),
        _value(node, "description"), _value(node, "desc"), _value(node, "body"),
    ):
        ident = _stable_id(key).strip()
        if ident and ident not in body_keys:
            body_keys.append(ident)
    for ident in (f"{article_id}_CODEX", f"{article_id}_UFOPAEDIA", f"{article_id}_TEXT", f"{image_id}_CODEX"):
        if ident and ident not in body_keys:
            body_keys.append(ident)
    return title_key, body_keys


def _codex_article_text(index: CosmeticsIndex, entry: CosmeticEntry, image_id: str) -> tuple[str, str, str, str, CosmeticOrigin | None, CosmeticOrigin | None]:
    """Resolve article title/body strings from loaded Language/*.yml files.

    Returns title_key, title_text, body_key, body_text, title_origin, body_origin.
    """
    title_key, body_keys = _codex_text_candidates(entry, image_id)
    title_text, title_origin = _language_lookup(index, title_key)
    if not title_text:
        title_text = title_key

    body_key = ""
    body_text = ""
    body_origin: CosmeticOrigin | None = None
    for candidate in body_keys:
        raw, origin = _language_lookup(index, candidate)
        if raw:
            body_key = candidate
            body_text = _game_text_to_plain(raw)
            body_origin = origin
            break
    return title_key, _game_text_to_plain(title_text), body_key, body_text, title_origin, body_origin


def _article_type_key(entry: CosmeticEntry) -> str:
    node = entry.node
    article_id = _stable_id(_value(node, "id")).strip()
    type_id = _stable_id(_value(node, "type_id")).strip()
    return f"{article_id}\x1f{type_id}" if type_id else article_id


def _codex_requirement_matches(index: CosmeticsIndex, row: Mapping[str, Any],
                               armor: Any) -> list[tuple[CosmeticEntry, str, str]]:
    """Return every UFOpedia article matched through selected-unit links.

    Articles are scanned in effective ruleset/file appearance order.  v84
    matches both requirement fields and the article id itself against unit,
    corpse, recoveryTransformation, live_capture/liveCapture, and liveAlien
    targets.  It deliberately does not dedupe by image_id: distinct articles
    can share art while still having different title/body language strings.
    """
    targets = set(_codex_requirement_targets(index, row, armor))
    if not targets:
        return []

    result: list[tuple[CosmeticEntry, str, str]] = []
    seen_articles: set[str] = set()
    for entry in index.ufopaedia_entries:
        article_id = _stable_id(_value(entry.node, "id")).strip()
        matched = f"id: {article_id}" if article_id in targets else ""
        if not matched:
            for req_key, req in _codex_requirement_pairs(entry):
                if req in targets:
                    matched = f"requires: {req}"
                    break
        if not matched:
            continue
        article_key = _article_type_key(entry)
        if article_key in seen_articles:
            # Avoid showing the exact same article/type twice from duplicate
            # parent/child files, but still allow different article ids or
            # article types to reuse the same image_id.
            for i in range(len(result) - 1, -1, -1):
                if _article_type_key(result[i][0]) == article_key:
                    result[i] = (entry, _stable_id(_value(entry.node, "image_id")).strip(), matched)
                    break
            continue
        seen_articles.add(article_key)
        image_id = _stable_id(_value(entry.node, "image_id")).strip()
        result.append((entry, image_id, matched))
    return result

def _codex_preview_from_match(index: CosmeticsIndex,
                              match: tuple[CosmeticEntry, str, str], *,
                              title: str, slot: str) -> CosmeticPreviewImage | None:
    entry, image_id, matched_requirement = match
    path, note = _sprite_file_for_ref(index, image_id) if image_id else (None, "")
    article_id = _stable_id(_value(entry.node, "id"))
    title_key, title_text, body_key, body_text, title_origin, body_origin = _codex_article_text(index, entry, image_id)
    required_ids = _codex_requirement_display_ids(entry)

    article_note = f"matched {matched_requirement}; article {article_id}"
    if required_ids:
        article_note += "; requires " + ", ".join(required_ids[:6])
    if image_id:
        article_note += f"; image_id {image_id}"
    if note:
        article_note += f"; {note}"

    detail_lines = [f"Article: {article_id}", f"imageID: {image_id or '<none>'}"]
    if required_ids:
        detail_lines.append("")
        detail_lines.append("Requires:")
        for ident in required_ids:
            detail_lines.append(f"  {ident}")
    else:
        detail_lines.append("")
        detail_lines.append("Requires: <none listed>")
    if title_text:
        detail_lines.append("")
        detail_lines.append(title_text)
    elif title_key:
        detail_lines.append("")
        detail_lines.append(title_key)
    if body_text:
        detail_lines.append("")
        detail_lines.append(body_text)

    return CosmeticPreviewImage(
        title_text or title or article_id or "UFOpedia",
        path if path and Path(path).is_file() else None,
        article_note,
        box_size=(240, 300),
        message="No UFOpedia image resolved" if not path else "",
        slot=slot,
        layout_group="codex",
        visual_state=VISUAL_STATE_IMAGE if path and Path(path).is_file() else VISUAL_STATE_METADATA,
        detail_text="\n".join(detail_lines).strip(),
        subject_id=article_id,
        subject_text=title_text,
        reference_key="image_id" if image_id else "",
        reference_value=_preview_reference_text(image_id) if image_id else "",
    )

def _codex_previews_for_row(index: CosmeticsIndex, row: Mapping[str, Any],
                            armor: Any) -> list[CosmeticPreviewImage]:
    previews: list[CosmeticPreviewImage] = []
    for idx, match in enumerate(_codex_requirement_matches(index, row, armor), start=1):
        preview = _codex_preview_from_match(index, match, title=f"UFOpedia {idx}", slot=f"codex_{idx}")
        if preview is not None:
            previews.append(preview)
    return previews


def _preview_with_subject(preview: CosmeticPreviewImage, index: CosmeticsIndex, ident: Any) -> CosmeticPreviewImage:
    ident_s = _stable_id(ident).strip()
    if not ident_s or getattr(preview, "subject_id", ""):
        return preview
    return replace(preview, subject_id=ident_s, subject_text=_language_name(index, ident_s))


def _apply_default_preview_subjects(index: CosmeticsIndex, row: Mapping[str, Any], armor: Any,
                                    previews: list[CosmeticPreviewImage]) -> list[CosmeticPreviewImage]:
    armor_id = _stable_id(_value(armor, "type") or row.get("armor"))
    corpse_entry, corpse_item_id, _corpse_source = _corpse_item_target_for_armor(index, armor)
    melee_id = _row_lookup_value(row, "meleeWeapon")
    spawn_id = _row_lookup_value(row, "spawnUnit")
    out: list[CosmeticPreviewImage] = []
    for preview in previews:
        slot = str(getattr(preview, "slot", "") or "")
        subject = ""
        if slot in {"standing", "inventory", "battlescape_sheet", "death_animation", "gib_death"}:
            subject = armor_id
        elif slot in {"corpse_bigob", "gib_bigob", "floor_object"}:
            subject = corpse_item_id
        elif slot == "spawn_unit":
            subject = spawn_id
        elif slot == "melee_weapon":
            subject = melee_id
        elif slot.startswith("weapon_col_"):
            subject = str(getattr(preview,'subject_id','') or '')
        preview=_preview_with_subject(preview,index,subject)
        section='armors' if slot in {'standing','inventory','battlescape_sheet','death_animation','gib_death'} else 'units' if slot=='spawn_unit' else 'items' if slot=='melee_weapon' or slot.startswith('weapon_col_') else None
        if section and subject and not preview.navigation_targets:
            name=_language_name(index,_item_display_name(index,subject)) if section=='items' else _language_name(index,subject)
            preview=replace(preview,navigation_targets=((section,subject,name),))
        if slot in {'corpse_bigob','gib_bigob','floor_object','gib_floor_object'}:
            refs=[_stable_id(value) for _,value in _iter_visual_reference_targets(_armor_value(armor,'corpseBattle'))] if slot=='floor_object' and _armor_tile_size(armor)>=2 else [corpse_item_id]
            preview=replace(preview,navigation_targets=tuple(('items',ref,_language_name(index,_item_display_name(index,ref)) or ref) for ref in dict.fromkeys(refs) if ref in index.items))
        out.append(preview)
    return out


def _preview_resource_refs(preview: CosmeticPreviewImage) -> list[Any]:
    text = str(getattr(preview, "reference_value", "") or "").strip()
    if not text:
        return []
    parsed = _parse_row_yaml_value(text)
    if isinstance(parsed, (list, tuple)):
        return [value for value in parsed if _has_value(value)]
    return [parsed] if _has_value(parsed) else []


def _preview_preferred_sheet(preview: CosmeticPreviewImage, armor: Any) -> str | None:
    key = str(getattr(preview, "reference_key", "") or "").strip()
    by_key = {
        "bigSprite": "BIGOBS.PCK",
        "GIB_BIGOB": "BIGOBS.PCK",
        "floorSprite": "FLOOROB.PCK",
        "GIB_FLOOROB": "FLOOROB.PCK",
        "handSprite": "HANDOB.PCK",
        "specialIconSprite": "SPICONS.DAT",
        "customItemPreviewIndex": "CustomItemPreviews",
        "customArmorPreviewIndex": "CustomArmorPreviews",
    }
    if key == "GIB_SPRITESHEET":
        sheet = _armor_value(armor, "spriteSheet")
        return _stable_id(sheet) if _has_value(sheet) else None
    return by_key.get(key)


def _apply_preview_resource_attribution(
    index: CosmeticsIndex,
    row: Mapping[str, Any],
    armor: Any,
    previews: list[CosmeticPreviewImage],
) -> list[CosmeticPreviewImage]:
    """Attach vanilla/base-internal attribution to image hover metadata.

    This intentionally reuses the Details resolver classification rather than
    treating every bare number as vanilla.  Concrete mod overrides therefore
    remain mod resources. Only prepared native records identify vanilla
    resources; unresolved references keep their unresolved status.
    """
    out: list[CosmeticPreviewImage] = []
    for preview in previews:
        if preview.resource_source_label:
            out.append(preview);continue
        refs = _preview_resource_refs(preview)
        if not refs:
            out.append(preview)
            continue
        preferred_sheet = _preview_preferred_sheet(preview, armor)
        infos = [
            _report_sprite_resource_info(
                index,
                ref,
                preferred_sheet=preferred_sheet,
                strict_sheet=bool(preferred_sheet),
            )
            for ref in refs
        ]
        concrete = [info for info in infos if info.path]
        candidates = concrete or infos
        is_vanilla = bool(candidates) and all(info.is_vanilla for info in candidates)
        if not is_vanilla:
            out.append(preview)
            continue
        resolved_locations = tuple(
            dict.fromkeys(info.path for info in candidates if info.path)
        )
        has_preview_location = bool(preview.path or preview.image_paths)
        out.append(replace(
            preview,
            resource_source_label=VANILLA_RESOURCE_LABEL,
            resource_location_status=(
                "" if has_preview_location
                else (resolved_locations[0] if resolved_locations else VANILLA_IMAGE_LOCATION_STATUS)
            ),
        ))
    return out


def inventory_preview_for_armor(index,armor_id):
    armor_entry=index.armors.get(armor_id)
    if armor_entry is None:return _unavailable_preview('Inventory','No armor definition',slot='inventory')
    armor=armor_entry.node;previews=[]
    # Primary 2: inventory / armor preview. Prefer spriteInv; fall back to
    # customArmorPreviewIndex when present.
    sprite_inv = _armor_value(armor, "spriteInv")
    custom_preview = _armor_value(armor, "customArmorPreviewIndex")
    inventory_added = False
    if _has_value(sprite_inv):
        field_mod = _field_mod_filter(armor_entry, "spriteInv")
        path, note = _sprite_file_for_ref(index, sprite_inv, mod_filter=field_mod)
        variant_paths: tuple[str, ...] = ()
        variant_note = ""
        if not path:
            variant_paths, variant_note = _inventory_variant_files_for_ref(index, sprite_inv, mod_filter=field_mod)
            if variant_paths:
                path = variant_paths[0]
                note = variant_note
        if path:
            previews.append(CosmeticPreviewImage(
                "Inventory",
                path,
                (note + "") if note else "",
                crop=_inventory_left_half_crop(),
                box_size=(160, 200),
                slot="inventory",
                layout_group="primary",
                image_paths=variant_paths if variant_paths else (),
                uses_green_transparency=False,
                reference_key="spriteInv",
                reference_value=_preview_reference_text(sprite_inv),
            ))
        else:
            previews.append(replace(
                _no_direct_image_preview(
                    "Inventory",
                    sprite_inv,
                    note,
                    renderer="inventory sprite renderer not implemented yet",
                    slot="inventory",
                ),
                reference_key="spriteInv",
                reference_value=_preview_reference_text(sprite_inv),
            ))
        inventory_added = True
    elif _has_value(custom_preview):
        field_mod = _field_mod_filter(armor_entry, "customArmorPreviewIndex")
        path, crop, note = _item_sprite_frame(index, custom_preview, "CustomArmorPreviews", field_mod)
        if path:
            previews.append(CosmeticPreviewImage(
                "Armor preview",
                path,
                (note + "") if note else "",
                crop=crop,
                box_size=(160, 200),
                slot="inventory",
                layout_group="primary",
                uses_green_transparency=False,
                reference_key="customArmorPreviewIndex",
                reference_value=_preview_reference_text(custom_preview),
            ))
        else:
            previews.append(replace(
                _no_direct_image_preview(
                    "Armor preview",
                    custom_preview,
                    note,
                    renderer="CustomArmorPreviews renderer not implemented yet",
                    slot="inventory",
                ),
                reference_key="customArmorPreviewIndex",
                reference_value=_preview_reference_text(custom_preview),
            ))
        inventory_added = True

    if not inventory_added:
        previews.append(_placeholder_preview(
            "Inventory",
            "Unavailable",
            "armor has no spriteInv or customArmorPreviewIndex",
            slot="inventory",
        ))


    return replace(_preview_with_subject(previews[0],index,armor_id),inventory_mode='normal')


def cosmetics_previews_for_row(index: CosmeticsIndex | None,
                               row: Mapping[str, Any] | None, *,
                               include_sheet: bool = True,
                               include_codex: bool = True,
                               include_primary: bool = True,
                               include_weapons: bool = True) -> list[CosmeticPreviewImage]:
    """Return selected-row image preview plans and diagnostic state cards.

    This is intentionally best-effort and lazy: it only plans previews for the
    selected row. Direct image files exposed by extraSprites are rendered; other
    known visual resources produce explicit diagnostic state cards so the UI can
    distinguish missing data from unresolved metadata and not-yet-implemented
    renderers.
    """
    if index is None or not row:
        return []

    armor_id = _stable_id(row.get("armor"))
    armor_entry = index.armors.get(armor_id)
    if armor_entry is None:
        return [
            _placeholder_preview("Battlescape", "Error", f"armor {armor_id!r} not found", slot="standing"),
            _placeholder_preview("Inventory", "Error", f"armor {armor_id!r} not found", slot="inventory"),
            _placeholder_preview("Death / gib frames", "Error", f"armor {armor_id!r} not found", slot="death"),
        ]

    armor = armor_entry.node
    previews: list[CosmeticPreviewImage] = []

    sprite_sheet = _armor_value(armor, "spriteSheet")
    sprite_entry = _latest_sprite_entry_for_ref(index, sprite_sheet, mod_filter=_field_mod_filter(armor_entry, "spriteSheet")) if include_primary or include_sheet else None
    routine = _drawing_routine_int(armor)
    effective_routine = _effective_drawing_routine(armor)
    tile_size = _armor_tile_size(armor)

    if include_primary:
        # Primary 1: battlescape/front standing.  v28 replaces the old fake
        # "crop frame 3" for known 2x2 routines with a real four-tile composite
        # based on the user-supplied merge.py layout data.  1x1 routines still use
        # the old direct crop as a temporary routine-0/standard fallback.
        if not _has_value(sprite_sheet):
            previews.append(_placeholder_preview("Battlescape", "Unavailable", "armor has no spriteSheet", slot="standing"))
        else:
            sheet_path, sheet_index, sheet_label = _sprite_sheet_image_for_armor(index, armor_entry, armor, sprite_sheet, sprite_entry)
            if not sheet_path and sprite_entry is None:
                previews.append(replace(
                    _placeholder_preview(
                        "Battlescape", "Error",
                        f"extraSprites/direct Resources image for {_fmt_value(sprite_sheet)} not found",
                        slot="standing",
                    ),
                    reference_key="spriteSheet",
                    reference_value=_preview_reference_text(sprite_sheet),
                ))
            elif sheet_path:
                parts = _drawing_routine_front_parts(armor)
                layered_parts = _drawing_routine_layered_front_parts(armor)
                if layered_parts is not None:
                    previews.append(CosmeticPreviewImage(
                        "Battlescape",
                        sheet_path,
                        f"{_drawing_routine_fallback_note(armor) + '; ' if _drawing_routine_fallback_note(armor) else ''}DR{effective_routine} {_drawing_routine_layered_front_label(armor)} {sheet_label}",
                        crop=None,
                        box_size=_standing_box_size(armor),
                        slot="standing",
                        layout_group="primary",
                        composite_layout="drawingRoutine0Front",
                        composite_parts=layered_parts,
                        renderer_name=f"drawingRoutine {effective_routine} front standing",
                        uses_green_transparency=True,
                        reference_key="spriteSheet",
                        reference_value=_preview_reference_text(sprite_sheet),
                    ))
                elif tile_size >= 2:
                    if parts is not None:
                        previews.append(CosmeticPreviewImage(
                            "Battlescape",
                            sheet_path,
                            f"DR{routine} parts={list(parts)} {sheet_label}",
                            crop=None,
                            box_size=_standing_box_size(armor),
                            slot="standing",
                            layout_group="primary",
                            composite_layout="drawingRoutine2x2Front",
                            composite_parts=parts,
                            renderer_name=f"drawingRoutine {routine} 2x2 front",
                            uses_green_transparency=True,
                            reference_key="spriteSheet",
                            reference_value=_preview_reference_text(sprite_sheet),
                        ))
                    else:
                        previews.append(replace(
                            _placeholder_preview(
                                "Battlescape",
                                "Metadata",
                                f"size={tile_size}; drawingRoutine={_fmt_value(routine)} unsupported by current front renderer; direct sheet available",
                                slot="standing",
                            ),
                            box_size=_standing_box_size(armor),
                            reference_key="spriteSheet",
                            reference_value=_preview_reference_text(sprite_sheet),
                        ))
                else:
                    previews.append(CosmeticPreviewImage(
                        "Battlescape",
                        sheet_path,
                        f"DR{_fmt_value(routine)} frame #4 fallback {sheet_label}",
                        crop=_standing_south_crop(sprite_entry, armor),
                        box_size=_standing_box_size(armor),
                        slot="standing",
                        layout_group="primary",
                        renderer_name="fallback 1x1 front crop",
                        uses_green_transparency=True,
                        reference_key="spriteSheet",
                        reference_value=_preview_reference_text(sprite_sheet),
                    ))
            else:
                previews.append(replace(
                    _placeholder_preview(
                        "Battlescape",
                        "Metadata",
                        f"extraSprites type {_fmt_value(sprite_sheet)} found, but no PNG/BMP/JPG/etc. file; PCK/TAB renderer not implemented yet",
                        slot="standing",
                    ),
                    reference_key="spriteSheet",
                    reference_value=_preview_reference_text(sprite_sheet),
                ))

        # Sheet: show the whole resolved sheet as a variable-size reference panel.
        # UI callers can disable this while the UFOpedia page is active so the sheet
        # resolver and image loader are skipped for that selection.
    if include_sheet and _has_value(sprite_sheet):
        sheet_path, sheet_index, sheet_label = _sprite_sheet_image_for_armor(index, armor_entry, armor, sprite_sheet, sprite_entry)
        if sheet_path:
            previews.append(CosmeticPreviewImage(
                "Spritesheet",
                sheet_path,
                f"{_fmt_value(sprite_sheet)} {sheet_label}",
                box_size=(384, 320),
                slot="battlescape_sheet",
                layout_group="sheet",
                uses_green_transparency=False,
                reference_key="spriteSheet",
                reference_value=_preview_reference_text(sprite_sheet),
            ))

    if include_primary:
        previews.append(inventory_preview_for_armor(index,armor_id))

        # Primary 3/4: death animation and gib-death animation are separate panels.
        # v30 rules:
        #   - 2x2 units do not show death/gib animation image boxes yet.
        #   - Explicit missing gib frames retain a diagnostic card.
        #   - Death frames do not get 00ff00 transparency.
        frames = _positive_int(_armor_value(armor, "deathFrames"), 3)
        death_box = _death_strip_display_size(armor)
        if tile_size < 2 and _has_value(sprite_sheet):
            sheet_path, sheet_index, sheet_label = _sprite_sheet_image_for_armor(index, armor_entry, armor, sprite_sheet, sprite_entry)
            if sheet_path and _drawing_routine_has_death_renderer(armor):
                death_parts = _drawing_routine_death_parts(armor)
                previews.append(CosmeticPreviewImage(
                    "Death animation",
                    sheet_path,
                    f"{_drawing_routine_death_label(armor)} {sheet_label}",
                    crop=None,
                    box_size=death_box,
                    slot="death_animation",
                    layout_group="primary",
                    composite_layout="drawingRoutineDeathStrip",
                    composite_parts=death_parts,
                    renderer_name=f"drawingRoutine {effective_routine} death strip; no 00ff00 transparency",
                    uses_green_transparency=False,
                    reference_key="spriteSheet",
                    reference_value=_preview_reference_text(sprite_sheet),
                ))

            # Render only the regular GIB_SPRITESHEET death strip.
            # Burned/Gauss/other scripted variants remain visible in Details only.
            if sprite_entry is not None:
                gib_path, gib_index, gib_label, gib_explicit = _gib_death_image_for_armor(index, sprite_entry, armor)
            else:
                gib_path, gib_index, gib_label, gib_explicit = None, None, "", False
            if gib_path and gib_explicit:
                previews.append(CosmeticPreviewImage(
                    "Gibs death",
                    gib_path,
                    f"{_fmt_value(sprite_sheet)} {gib_label}",
                    crop=_death_strip_crop(sprite_entry, armor),
                    box_size=_gib_strip_display_size(armor),
                    slot="gib_death",
                    layout_group="primary",
                    renderer_name="gibs death strip; no 00ff00 transparency",
                    uses_green_transparency=False,
                    reference_key="GIB_SPRITESHEET",
                    reference_value=_preview_reference_text(gib_index),
                ))
            elif gib_explicit and _has_value(gib_index) and gib_index != 0:
                previews.append(CosmeticPreviewImage(
                    'Gibs death',None,
                    f'{_fmt_value(sprite_sheet)} · GIB_SPRITESHEET={_fmt_value(gib_index)}',
                    box_size=_gib_strip_display_size(armor),slot='gib_death',
                    visual_state='UNAVAILABLE',
                    message=f'Gib frame {_fmt_value(gib_index)} not registered in {_fmt_value(sprite_sheet)}',
                    reference_key='GIB_SPRITESHEET',reference_value=_preview_reference_text(gib_index)))

        # Secondary cards: compact, art-bearing slots first.  Do not create
        # separate corpseIcon / corpseBattle / corpseGeo cards here: corpseBattle is
        # now used as a target source for the two real corpse-art panels, while
        # corpseGeo is metadata with no associated art in this ruleset.
        previews.append(_corpse_bigob_preview(index, armor))
        gib_bigob_preview = _corpse_gib_bigob_preview(index, armor)
        if gib_bigob_preview is not None:
            previews.append(gib_bigob_preview)
        previews.append(_corpse_floor_preview(index, armor, armor_entry))
        gib_floorob_preview = _corpse_gib_floorob_preview(index, armor)
        if gib_floorob_preview is not None:
            previews.append(gib_floorob_preview)
        previews.append(_spawn_unit_preview(index, row))
    if include_weapons:
        previews.append(_melee_weapon_preview(index, row))
        previews.extend(_builtin_weapon_previews(index, row, armor))
    if include_codex:
        previews.extend(_codex_previews_for_row(index, row, armor))

    previews = _apply_default_preview_subjects(index, row, armor, previews)
    return _apply_preview_resource_attribution(index, row, armor, previews)


# ══════════════════════════════════════════════════════════════════════════════
# Structured resolution logging for bugfixing/export
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class CosmeticResolutionEvent:
    """One attempted cosmetic/resource resolution for one selected unit.

    status is intentionally coarse and grep/filter friendly:
      OK              — direct resource resolved and file exists, or metadata lookup succeeded
      MISSING_FILE    — direct filename resolved, but the file is not present on disk
      MISSING_DATA    — the source key is absent/empty on this unit/armor/item/article
      UNRESOLVED      — a referenced ruleset object/extraSprites/extraSounds entry was not found
      BASE_INTERNAL   — base-game numeric resource index, no override filename available
      DISABLED        — negative sentinel such as -1
      NOT_IMPLEMENTED — metadata exists, but the renderer/decoder is not implemented yet

    Source labels used in result/detail are intentionally explicit:
      resolver_source=EXPLICIT_RULESET / VANILLA_TABLE / EXACT_EXTRA_SPRITES
      resolver_source=DIRECT_RESOURCE_FALLBACK / CONVENTION_DISCOVERY
    The last two are non-authoritative fallbacks, not claims about game logic.
    """
    unit_type: str
    source_file: str
    armor_id: str
    category: str
    key: str
    reference: str
    status: str
    visual_state: str = ""
    result: str = ""
    origin_file: str = ""
    resource_path: str = ""
    detail: str = ""


def _log_text(value: Any) -> str:
    text = _fmt_value(value)
    return " ".join(text.replace("\t", " ").replace("\r", " ").replace("\n", " ").split())


def _log_path_exists(path: str | None) -> bool:
    if not path:
        return False
    try:
        return Path(path).exists()
    except Exception:
        return False


def _log_origin(entry_or_origin: CosmeticEntry | CosmeticOrigin | None) -> str:
    """Return a compact source-file label for debug log events.

    Most resolver events pass a CosmeticEntry, but v83+ UFOpedia language
    diagnostics can pass a CosmeticOrigin directly for title/body strings.
    The old implementation assumed every origin-like object had an .origin
    attribute, which crashed the cosmetic resolution log with:
        'CosmeticOrigin' object has no attribute 'origin'
    """
    if entry_or_origin is None:
        return ""
    if isinstance(entry_or_origin, CosmeticOrigin):
        return entry_or_origin.file_name
    origin = getattr(entry_or_origin, "origin", None)
    if isinstance(origin, CosmeticOrigin):
        return origin.file_name
    return ""


def _visual_state_for_status(status: str, *, resource_path: str | None = None, category: str = "", result: str = "") -> str:
    """Translate resolver status into the UI/debug state vocabulary."""
    status = (status or "").upper()
    if status == "OK":
        if resource_path and _is_imageish_path(resource_path):
            return VISUAL_STATE_IMAGE
        return VISUAL_STATE_METADATA
    if status in {"MISSING_DATA", "DISABLED"}:
        return VISUAL_STATE_UNAVAILABLE
    if status in {"MISSING_FILE", "UNRESOLVED"}:
        return VISUAL_STATE_ERROR
    if status in {"BASE_INTERNAL", "NOT_IMPLEMENTED"}:
        return VISUAL_STATE_METADATA
    return VISUAL_STATE_METADATA


def _visual_state_for_preview(preview: CosmeticPreviewImage | None) -> str:
    if preview is None:
        return VISUAL_STATE_UNAVAILABLE
    if getattr(preview, "visual_state", ""):
        return preview.visual_state
    if getattr(preview, "path", None):
        return VISUAL_STATE_IMAGE
    return _preview_state_from_message(getattr(preview, "message", ""))


def _make_event(row: Mapping[str, Any], armor_id: str, category: str, key: str,
                reference: Any, status: str, *, result: str = "",
                origin: CosmeticEntry | CosmeticOrigin | None = None, resource_path: str | None = None,
                detail: str = "", visual_state: str | None = None) -> CosmeticResolutionEvent:
    state = visual_state or _visual_state_for_status(status, resource_path=resource_path, category=category, result=result)
    return CosmeticResolutionEvent(
        unit_type=_stable_id(row.get("type")),
        source_file=str(row.get("_source_file") or Path(str(row.get("_source_path") or "")).name),
        armor_id=_stable_id(armor_id),
        category=category,
        key=key,
        reference=_log_text(reference),
        status=status,
        visual_state=state,
        result=result,
        origin_file=_log_origin(origin),
        resource_path=resource_path or "",
        detail=detail,
    )


def _entry_for_origin(origin: CosmeticOrigin | None) -> CosmeticEntry | None:
    if origin is None:
        return None
    return CosmeticEntry(id="<field-origin>", node={}, origin=origin)


def _field_source_event(row: Mapping[str, Any], armor_id: str, category: str, key: str,
                        entry: CosmeticEntry | None, field_name: str,
                        value: Any, *, detail: str = "") -> CosmeticResolutionEvent:
    origin = _field_origin(entry, field_name)
    origin_entry = _entry_for_origin(origin)
    mod_filter = _origin_mod_filter(origin)
    status = "OK" if origin is not None else "MISSING_DATA"
    result = f"field source: {origin.file_name}" if origin is not None else "field source unavailable"
    parts = [f"value={_fmt_value(value)}"]
    if mod_filter:
        parts.append(f"fieldMod={mod_filter}")
    if origin is not None:
        parts.append(f"mod_id={origin.mod_id}")
        parts.append(f"mod_name={origin.mod_name}")
        parts.append(f"path={origin.path}")
    if detail:
        parts.append(detail)
    return _make_event(
        row, armor_id, category, key, value, status,
        result=result, origin=origin_entry,
        detail="; ".join(parts), visual_state=VISUAL_STATE_METADATA,
    )


def _file_value_for_entry_index(entry: CosmeticEntry, wanted_index: Any) -> Any:
    return _lookup_mapping_key(_value(entry.node, "files"), wanted_index)


def _resolve_sprite_event(row: Mapping[str, Any], armor_id: str, index: CosmeticsIndex,
                          category: str, key: str, ref: Any,
                          *, preferred_sheet: str | None = None,
                          renderer_name: str | None = None,
                          mod_filter: Any | None = None) -> list[CosmeticResolutionEvent]:
    """Return structured log events for a sprite/image resolution attempt."""
    events: list[CosmeticResolutionEvent] = []
    if not _has_value(ref):
        return [_make_event(row, armor_id, category, key, ref, "MISSING_DATA", detail=f"{key} is empty/missing")]

    if isinstance(ref, (list, tuple)):
        if not ref:
            return [_make_event(row, armor_id, category, key, ref, "MISSING_DATA", detail=f"{key} is an empty list")]
        events.append(_make_event(row, armor_id, category, key, ref, "OK", result="list reference parsed", detail="each list item is resolved separately"))
        for i, item in enumerate(ref):
            events.extend(_resolve_sprite_event(
                row, armor_id, index, category, f"{key}.choice[{i}]", item,
                preferred_sheet=preferred_sheet, renderer_name=renderer_name,
                mod_filter=mod_filter,
            ))
        return events

    if isinstance(ref, Mapping):
        idx_value = ref.get("index")
        mod_value = ref.get("mod") or ref.get("modId") or ref.get("mod_id")
        events.append(_make_event(row, armor_id, category, key, ref, "OK", result="cross-mod/index reference parsed"))
        if _has_value(idx_value):
            events.extend(_resolve_sprite_event(
                row, armor_id, index, category, key + ".index", idx_value,
                preferred_sheet=preferred_sheet, renderer_name=renderer_name,
                mod_filter=mod_value or mod_filter,
            ))
        else:
            events.append(_make_event(row, armor_id, category, key + ".index", ref, "UNRESOLVED", detail="mapping reference has no index"))
        return events

    if _is_disabled_reference(ref):
        return [_make_event(row, armor_id, category, key, ref, "DISABLED", result="disabled/no resource")]

    if _is_placeholder_reference(ref):
        return [_make_event(row, armor_id, category, key, ref, "MISSING_DATA", detail="WIP/placeholder reference, not a usable resource id")]

    if preferred_sheet:
        all_sheet_entries = index.extra_sprites_by_type.get(preferred_sheet, [])
        sheet_entries = _entries_for_mod(all_sheet_entries, mod_filter)
        mod_note = f" mod={_fmt_value(mod_filter)}" if _has_value(mod_filter) else ""
        if not all_sheet_entries:
            native = _known_native_resource(ref, sheet=preferred_sheet, explicit_mod=mod_filter)
            return [_make_event(row, armor_id, category, key, ref, "BASE_INTERNAL" if native.is_vanilla else "UNRESOLVED", result=f"{preferred_sheet}[{_log_text(ref)}]", detail=f"no matching {preferred_sheet} registration")]
        if _has_value(mod_filter) and not sheet_entries:
            return [_make_event(row, armor_id, category, key, ref, "UNRESOLVED", result=f"{preferred_sheet}[{_log_text(ref)}]{mod_note}", detail=f"no {preferred_sheet} extraSprites entry matched mod {mod_filter!r}; refusing to use another mod's index table")]

        for entry in reversed(sheet_entries):
            val = _file_value_for_entry_index(entry, ref)
            if val is None:
                continue
            path = _resource_path_from_value(entry, val)
            if _is_imageish_path(path):
                status = "OK" if _log_path_exists(path) else "MISSING_FILE"
                return [_make_event(
                    row, armor_id, category, key, ref, status,
                    result=f"{preferred_sheet}[{_log_text(ref)}]{mod_note} -> {_log_text(val)}",
                    origin=entry, resource_path=path,
                    detail=("resolver_source=EXACT_EXTRA_SPRITES; direct image file" if status == "OK" else "resolver_source=EXACT_EXTRA_SPRITES; direct image filename resolved but file is missing"),
                )]
            return [_make_event(
                row, armor_id, category, key, ref, "NOT_IMPLEMENTED",
                result=f"{preferred_sheet}[{_log_text(ref)}]{mod_note} -> {_log_text(val)}",
                origin=entry,
                detail=renderer_name or f"{preferred_sheet} renderer/decoder not implemented for non-image resource",
            )]

        native = _known_native_resource(ref, sheet=preferred_sheet, explicit_mod=mod_filter)
        return [_make_event(
            row, armor_id, category, key, ref, "BASE_INTERNAL" if native.is_vanilla else "UNRESOLVED",
            result=f"{preferred_sheet}[{_log_text(ref)}]{mod_note}",
            detail=renderer_name or f"no matching {preferred_sheet} index registration",
        )]

    ref_s = _stable_id(ref)
    mod_note = f" mod={_fmt_value(mod_filter)}" if _has_value(mod_filter) else ""
    entry = None
    source_kind = "extraSprites type"
    resolved_ref_s = ref_s
    for candidate_ref_s in _candidate_sprite_ids_for_ref(ref):
        entry = _latest(_entries_for_mod(index.extra_sprites_by_type.get(candidate_ref_s), mod_filter))
        source_kind = "extraSprites type"
        resolved_ref_s = candidate_ref_s
        if entry is not None:
            break
        entry = _latest(_entries_for_mod(index.extra_sprites_by_single.get(candidate_ref_s), mod_filter))
        source_kind = "extraSprites typeSingle"
        resolved_ref_s = candidate_ref_s
        if entry is not None:
            break
    if entry is None:
        if category == "inventory" or "spriteInv" in key:
            variant_paths, variant_note = _inventory_variant_files_for_ref(index, ref, mod_filter=mod_filter)
            if variant_paths:
                first_path = variant_paths[0]
                status = "OK" if _log_path_exists(first_path) else "MISSING_FILE"
                return [_make_event(
                    row, armor_id, category, key, ref, status,
                    result=variant_note or f"inventory family {ref_s}",
                    resource_path=first_path,
                    detail=("resolver_source=CONVENTION_DISCOVERY; first inventory family image displayed; additional variants are available through image_paths/context menu" if status == "OK" else "resolver_source=CONVENTION_DISCOVERY; inventory family image resolved but file is missing"),
                )]
            native = _known_native_resource(ref, explicit_mod=mod_filter)
            return [_make_event(
                row, armor_id, category, key, ref, "BASE_INTERNAL" if native.is_vanilla else "UNRESOLVED",
                result=ref_s,
                detail="inventory reference has no matching extraSprites or prepared native resource",
            )]
        path, note = _sprite_file_for_ref(
            index, ref, mod_filter=mod_filter,
            allow_direct_resources=(category != "corpse_battle"),
        )
        if path:
            status = "OK" if _log_path_exists(path) else "MISSING_FILE"
            return [_make_event(
                row, armor_id, category, key, ref, status,
                result=note or ref_s,
                resource_path=path,
                detail=("resolver_source=DIRECT_RESOURCE_FALLBACK; symbolic sprite fallback resolved an image file" if status == "OK" else "resolver_source=DIRECT_RESOURCE_FALLBACK; symbolic sprite fallback path is missing"),
            )]
        if _known_native_resource(ref, explicit_mod=mod_filter).is_vanilla:
            return [_make_event(
                row, armor_id, category, key, ref, "BASE_INTERNAL",
                result=ref_s,
                detail="prepared native resource metadata identifies this sprite",
            )]
        return [_make_event(row, armor_id, category, key, ref, "UNRESOLVED", detail="no matching extraSprites type/typeSingle entry")]

    path, used_index = _first_image_file_from_entry(entry)
    if path:
        status = "OK" if _log_path_exists(path) else "MISSING_FILE"
        return [_make_event(
            row, armor_id, category, key, ref, status,
            result=f"{source_kind} {resolved_ref_s}{mod_note}" + (f" files[{used_index}]" if used_index is not None else ""),
            origin=entry, resource_path=path,
            detail=("resolver_source=EXACT_EXTRA_SPRITES; direct image file" if status == "OK" else "resolver_source=EXACT_EXTRA_SPRITES; direct image filename resolved but file is missing"),
        )]

    return [_make_event(
        row, armor_id, category, key, ref, "NOT_IMPLEMENTED",
        result=f"{source_kind} {ref_s}{mod_note}",
        origin=entry,
        detail=renderer_name or "extraSprites entry found, but no direct image file was available",
    )]


def _iter_sound_choices(value: Any) -> list[tuple[str, Any]]:
    value = _parse_row_yaml_value(value)
    if isinstance(value, list):
        return [(f"choice[{i}]", item) for i, item in enumerate(value)]
    return [("value", value)]


def _resolve_sound_event(row: Mapping[str, Any], armor_id: str, index: CosmeticsIndex,
                         category: str, key: str, ref: Any,
                         *, preferred_sheet: str = "BATTLE.CAT") -> list[CosmeticResolutionEvent]:
    events: list[CosmeticResolutionEvent] = []
    for label, item in _iter_sound_choices(ref):
        explicit_mod = None
        if not _has_value(item):
            events.append(_make_event(row, armor_id, category, f"{key}.{label}", item, "MISSING_DATA", detail="sound key empty/missing"))
            continue
        if isinstance(item, Mapping):
            explicit_mod = item.get("mod") or item.get("modId") or item.get("mod_id")
            idx_value = item.get("index")
            events.append(_make_event(row, armor_id, category, f"{key}.{label}", item, "OK", result="sound mapping parsed"))
            if not _has_value(idx_value):
                events.append(_make_event(row, armor_id, category, f"{key}.{label}.index", item, "UNRESOLVED", detail="sound mapping has no index"))
                continue
            item = idx_value
        if _is_disabled_index(item):
            events.append(_make_event(row, armor_id, category, f"{key}.{label}", item, "DISABLED", result="disabled/no sound"))
            continue

        sheet_entries = _extra_sound_sheet_entries(index, preferred_sheet, explicit_mod)
        if not sheet_entries:
            native = _known_native_resource(item, sheet=preferred_sheet, sound=True, explicit_mod=explicit_mod)
            events.append(_make_event(row, armor_id, category, f"{key}.{label}", item, "BASE_INTERNAL" if native.is_vanilla else "UNRESOLVED", result=f"{preferred_sheet}[{_log_text(item)}]", detail="no matching extraSounds bank registration"))
            continue

        resolved = False
        for entry in reversed(sheet_entries):
            val = _file_value_for_entry_index(entry, item)
            if val is None:
                continue
            path = _resource_path_from_value(entry, val)
            status = "OK" if _log_path_exists(path) else "MISSING_FILE"
            events.append(_make_event(
                row, armor_id, category, f"{key}.{label}", item, status,
                result=f"{preferred_sheet}[{_log_text(item)}] -> {_log_text(val)}",
                origin=entry, resource_path=path,
                detail="direct sound file" if status == "OK" else "sound filename resolved but file is missing",
            ))
            resolved = True
            break
        if not resolved:
            native = _known_native_resource(item, sheet=preferred_sheet, sound=True, explicit_mod=explicit_mod)
            events.append(_make_event(
                row, armor_id, category, f"{key}.{label}", item, "BASE_INTERNAL" if native.is_vanilla else "UNRESOLVED",
                result=f"{preferred_sheet}[{_log_text(item)}]",
                detail="no matching extraSounds index registration",
            ))
    return events



def _iter_visual_reference_targets(value: Any) -> list[tuple[str, Any]]:
    """Return stable target labels for corpseBattle/corpseGeo style refs."""
    if isinstance(value, Mapping):
        idx = value.get("index")
        if _has_value(idx):
            return [("index", idx)]
        return [("value", value)]
    if isinstance(value, (list, tuple)):
        return [(f"choice[{i}]", item) for i, item in enumerate(value)]
    if isinstance(value, str) and "," in value:
        parts = [part.strip() for part in value.split(",") if part.strip()]
        if len(parts) > 1:
            return [(f"choice[{i}]", part) for i, part in enumerate(parts)]
    return [("value", value)]


def _target_item_summary(item_node: Any) -> str:
    bits: list[str] = []
    for key in ("bigSprite", "floorSprite", "specialIconSprite", "handSprite", "customItemPreviewIndex"):
        val = _value(item_node, key)
        if _has_value(val):
            bits.append(f"{key}={_fmt_value(val)}")
    return "; ".join(bits) if bits else "item has no obvious visual sprite fields"


def _resolve_visual_target_events(
    row: Mapping[str, Any],
    armor_id: str,
    index: CosmeticsIndex,
    category: str,
    key: str,
    ref: Any,
    *,
    renderer_name: str,
) -> list[CosmeticResolutionEvent]:
    """Resolve metadata refs such as corpseBattle/corpseGeo to likely targets.

    This does not render the corpse yet. It records whether each referenced id
    is a loaded item, armor, extraSprites entry, or a base/internal symbol so the
    next renderer patch has reproducible target information in the log.
    """
    if not _has_value(ref):
        return [_make_event(row, armor_id, category, key, ref, "MISSING_DATA", detail=f"armor has no {key.split('.')[-1]}")]

    events: list[CosmeticResolutionEvent] = [
        _make_event(
            row, armor_id, category, key, ref, "OK",
            result="metadata captured; target resolution follows",
            detail=f"visual_state={VISUAL_STATE_METADATA}; {renderer_name}; renderer pending",
            visual_state=VISUAL_STATE_METADATA,
        )
    ]

    targets = _iter_visual_reference_targets(ref)

    for label, target in targets:
        target_key = f"{key}.target.{label}"
        if not _has_value(target):
            events.append(_make_event(row, armor_id, category, target_key, target, "MISSING_DATA", detail="empty target reference"))
            continue

        target_s = _stable_id(target)
        item_entry = index.items.get(target_s)
        if item_entry is not None:
            events.append(_make_event(
                row, armor_id, category, target_key, target, "OK",
                result="target item resolved",
                origin=item_entry,
                detail=f"visual_state={VISUAL_STATE_METADATA}; {_target_item_summary(item_entry.node)}; renderer pending",
                visual_state=VISUAL_STATE_METADATA,
            ))
            # Log likely visual fields on the target item without assuming which
            # one a final corpse renderer should prefer.
            item = item_entry.node
            for sprite_key, sheet, renderer in (
                ("bigSprite", "BIGOBS.PCK", "BIGOBS.PCK renderer/decoder not implemented"),
                ("floorSprite", "FLOOROB.PCK", "FLOOROB.PCK renderer/decoder not implemented"),
                ("specialIconSprite", "SPICONS.DAT", "SPICONS.DAT renderer/decoder not implemented"),
                ("handSprite", "HANDOB.PCK", "HANDOB.PCK renderer/decoder not implemented"),
                ("customItemPreviewIndex", "CustomItemPreviews", "CustomItemPreviews renderer not implemented for non-image resources"),
            ):
                val = _value(item, sprite_key)
                if _has_value(val):
                    if sprite_key == "floorSprite":
                        events.append(_field_source_event(
                            row, armor_id, "field_source", f"{target_key}.item.floorSprite.source",
                            item_entry, "floorSprite", val,
                            detail=f"target item={target_s}; source key={key}",
                        ))
                    lookup_mod, origin_note = _item_sprite_lookup_mod(item_entry, sprite_key)
                    events.extend(_resolve_sprite_event(
                        row, armor_id, index, category,
                        f"{target_key}.item.{sprite_key}", val,
                        preferred_sheet=sheet, renderer_name=renderer,
                        mod_filter=lookup_mod,
                    ))
            continue

        armor_entry = index.armors.get(target_s)
        if armor_entry is not None:
            events.append(_make_event(
                row, armor_id, category, target_key, target, "OK",
                result="target armor resolved",
                origin=armor_entry,
                detail=f"visual_state={VISUAL_STATE_METADATA}; target is an armor entry, not directly renderable yet; renderer pending",
                visual_state=VISUAL_STATE_METADATA,
            ))
            continue

        sprite_events = _resolve_sprite_event(
            row, armor_id, index, category, target_key, target,
            renderer_name=f"{renderer_name}; extraSprites target renderer pending",
        )
        if sprite_events and not (len(sprite_events) == 1 and sprite_events[0].status == "UNRESOLVED"):
            events.extend(sprite_events)
            continue

        events.append(_make_event(
            row, armor_id, category, target_key, target, "BASE_INTERNAL",
            result=target_s,
            detail="no loaded item/armor/extraSprites target found; treating as base/internal or engine-handled corpse resource; renderer pending",
            visual_state=VISUAL_STATE_METADATA,
        ))

    return events

def cosmetics_resolution_events_for_row(index: CosmeticsIndex | None,
                                        row: Mapping[str, Any] | None) -> list[CosmeticResolutionEvent]:
    """Return all selected-row cosmetic resolution attempts as structured events."""
    if index is None or not row:
        return []

    events: list[CosmeticResolutionEvent] = []
    armor_id = _stable_id(row.get("armor"))
    if not armor_id:
        return [_make_event(row, "", "armor", "armor", None, "MISSING_DATA", detail="selected row has no armor value")]

    armor_entry = index.armors.get(armor_id)
    if armor_entry is None:
        return [_make_event(row, armor_id, "armor", "armor", armor_id, "UNRESOLVED", detail="armor id not found in armors:")]

    armor = armor_entry.node
    events.append(_make_event(row, armor_id, "armor", "armor", armor_id, "OK", result="armor resolved", origin=armor_entry))

    if _is_mapping(armor):
        raw_ref = armor.get("refNode")
        ref_entry = armor.get(_RESOLVED_REFNODE_ENTRY_KEY)
        materialized = armor.get("__visuals_refnode_materialized_fields")
        materialized_from = armor.get("__visuals_refnode_materialized_from")
        ref_result = ""
        ref_origin = None
        if isinstance(ref_entry, CosmeticEntry):
            ref_result = ref_entry.id
            ref_origin = ref_entry
        elif _is_mapping(raw_ref):
            ref_result = _stable_id(raw_ref.get("type") or "<yaml-alias>")
        events.append(_make_event(
            row, armor_id, "armor", "armor.refNode", raw_ref,
            "OK" if _has_value(raw_ref) else "MISSING_DATA",
            result=ref_result, origin=ref_origin,
            detail="resolved refNode for read-only Visuals inheritance" if ref_result else "armor has no resolved refNode",
            visual_state=VISUAL_STATE_METADATA,
        ))
        if isinstance(materialized, list) and materialized:
            events.append(_make_event(
                row, armor_id, "armor", "armor.refNode.materializedFields", materialized_from, "OK",
                result=", ".join(str(x) for x in materialized[:24]),
                detail="source entry refNode defaults were materialized before later partial overlays were merged",
                visual_state=VISUAL_STATE_METADATA,
            ))

    sprite_sheet = _armor_value(armor, "spriteSheet")
    routine = _drawing_routine_int(armor)
    effective_routine = _effective_drawing_routine(armor)
    tile_size = _armor_tile_size(armor)
    events.extend(_resolve_sprite_event(row, armor_id, index, "standing", "armor.spriteSheet", sprite_sheet, renderer_name="unit spritesheet renderer pending for non-image resources", mod_filter=_field_mod_filter(armor_entry, "spriteSheet")))
    effective_routine = _effective_drawing_routine(armor)
    dr_note = _drawing_routine_fallback_note(armor)
    dr_result = f"DR{effective_routine}" if routine is None else f"DR{routine}"
    if dr_note:
        dr_result += f" -> DR{effective_routine} fallback"
    events.append(_make_event(row, armor_id, "standing", "armor.drawingRoutine", routine, "OK" if routine is not None else "MISSING_DATA", result=dr_result, detail=("v58 renderer scaffold; unsupported routines display with DR0 fallback; DR0/DR1/DR4/DR6/DR7/DR8/DR9/DR10/DR19 layered fronts; DR20/DR21 2x2 fronts; strict transparency scope" + (f"; {dr_note}" if dr_note else ""))))
    events.append(_make_event(row, armor_id, "standing", "armor.size", _armor_value(armor, "size"), "OK", result=f"{tile_size} tile(s)", detail="size >= 2 uses 2x2 composite when drawingRoutine is supported"))
    for field_name in ("spriteSheet", "drawingRoutine", "size", "corpseBattle"):
        events.append(_field_source_event(
            row, armor_id, "field_source", f"armor.{field_name}.source",
            armor_entry, field_name, _armor_value(armor, field_name),
            detail="resolved after read-only merge/refNode visual inheritance",
        ))

    sprite_entry = _latest_sprite_entry_for_ref(index, sprite_sheet, mod_filter=_field_mod_filter(armor_entry, "spriteSheet"))
    if _has_value(sprite_sheet):
        source_path, source_index, source_label = _sprite_sheet_image_for_armor(index, armor_entry, armor, sprite_sheet, sprite_entry)
        if source_path and _log_path_exists(source_path):
            parts = _drawing_routine_front_parts(armor)
            layered_parts = _drawing_routine_layered_front_parts(armor)
            if layered_parts is not None:
                events.append(_make_event(
                    row, armor_id, "standing", "drawingRoutine.frontComposite", list(layered_parts), "OK",
                    result=(f"{_drawing_routine_fallback_note(armor)}; " if _drawing_routine_fallback_note(armor) else "") + f"DR{effective_routine} front = frames {_drawing_routine_layered_front_label(armor)} layered in painter order",
                    origin=sprite_entry, resource_path=source_path,
                    detail=f"source={source_label}; output 32x40 before UI scale; each tile is green-screened before composition",
                ))
            elif tile_size >= 2 and parts is not None:
                events.append(_make_event(
                    row, armor_id, "standing", "drawingRoutine.frontComposite", list(parts), "OK",
                    result=f"DR{routine} 2x2 front = top/right/left/bottom tiles {list(parts)}",
                    origin=sprite_entry, resource_path=source_path,
                    detail=f"source={source_label}; output 64x56 before UI scale; 00ff00 transparency may be applied only to this composed battlescape preview",
                ))
            elif tile_size >= 2:
                events.append(_make_event(
                    row, armor_id, "standing", "drawingRoutine.frontComposite", routine, "NOT_IMPLEMENTED",
                    result=f"DR{_fmt_value(routine)} unsupported for size {tile_size}",
                    origin=sprite_entry, resource_path=source_path,
                    detail="unsupported 2x2 routine uses DR0 fallback instead of a fake frame crop",
                    visual_state=VISUAL_STATE_METADATA,
                ))
            else:
                crop = _standing_south_crop(sprite_entry, armor)
                events.append(_make_event(
                    row, armor_id, "standing", "standingFrontCrop", crop, "OK",
                    result="temporary 1x1 front crop metadata available",
                    origin=sprite_entry, resource_path=source_path,
                    detail=f"source={source_label}; full 1x1 drawingRoutine renderer still pending; 00ff00 transparency may be applied only after this small crop",
                ))
        elif source_path:
            events.append(_make_event(
                row, armor_id, "standing", "battlescapeSource", source_index, "MISSING_FILE",
                result=f"source {_log_text(source_label)} is missing",
                origin=sprite_entry, resource_path=source_path,
                detail="cannot render battlescape preview because the resolved spriteSheet image file is missing",
            ))
        else:
            events.append(_make_event(
                row, armor_id, "standing", "battlescapeSource", sprite_sheet, "NOT_IMPLEMENTED",
                origin=sprite_entry,
                detail="cannot render because spriteSheet has no direct image file; PCK/TAB renderer pending",
            ))
    else:
        events.append(_make_event(row, armor_id, "standing", "battlescapeSource", sprite_sheet, "MISSING_DATA", detail="armor has no spriteSheet"))

    sprite_inv = _armor_value(armor, "spriteInv")
    custom_preview = _armor_value(armor, "customArmorPreviewIndex")
    events.extend(_resolve_sprite_event(row, armor_id, index, "inventory", "armor.spriteInv", sprite_inv, renderer_name="inventory sprite renderer not implemented for non-image resources", mod_filter=_field_mod_filter(armor_entry, "spriteInv")))
    events.extend(_resolve_sprite_event(row, armor_id, index, "inventory", "armor.customArmorPreviewIndex", custom_preview, preferred_sheet="CustomArmorPreviews", renderer_name="CustomArmorPreviews renderer not implemented for non-image resources", mod_filter=_field_mod_filter(armor_entry, "customArmorPreviewIndex")))

    frames = _positive_int(_armor_value(armor, "deathFrames"), 3)
    events.append(_make_event(row, armor_id, "death", "armor.deathFrames", _armor_value(armor, "deathFrames"), "OK", result=f"using {frames} frame(s)", detail="default is 3 when missing/invalid"))
    if _has_value(sprite_sheet):
        death_source_path, death_source_index, death_source_label = _sprite_sheet_image_for_armor(index, armor_entry, armor, sprite_sheet, sprite_entry)
        if death_source_path and _log_path_exists(death_source_path) and _drawing_routine_has_death_renderer(armor):
            death_parts = _drawing_routine_death_parts(armor)
            events.append(_make_event(
                row, armor_id, "death", "deathAnimation", list(death_parts), "OK",
                result=_drawing_routine_death_label(armor),
                origin=sprite_entry, resource_path=death_source_path,
                detail=f"source={death_source_label}; {frames} frame strip from configured routine start; no 00ff00 transparency is applied to death animation frames",
            ))
        else:
            events.append(_make_event(
                row, armor_id, "death", "deathAnimation", sprite_sheet, "NOT_IMPLEMENTED",
                origin=sprite_entry, resource_path=death_source_path or "",
                detail="normal death animation renderer pending for this drawingRoutine; no 00ff00 transparency is applied to death animation frames",
                visual_state=VISUAL_STATE_METADATA,
            ))
        # Render only the regular GIB_SPRITESHEET death strip.
        # Burned/Gauss/other scripted variants remain visible in Details only.
        if sprite_entry is not None:
            gib_path, gib_index, gib_label, gib_explicit = _gib_death_image_for_armor(index, sprite_entry, armor)
        else:
            gib_path, gib_index, gib_label, gib_explicit = None, None, "", False
        if gib_path and gib_explicit:
            status = "OK" if _log_path_exists(gib_path) else "MISSING_FILE"
            events.append(_make_event(
                row, armor_id, "death", "gibsDeathSource", gib_index, status,
                result=f"gibs death source {gib_label}",
                origin=sprite_entry, resource_path=gib_path,
                detail=f"gibs death strip crop metadata used by UI ({frames} frame(s)); regular gibs floorob resolved separately; no 00ff00 transparency" if status == "OK" else "filename resolved but file is missing",
            ))
        elif gib_explicit and _has_value(gib_index) and gib_index != 0:
            events.append(_make_event(row, armor_id, 'death', 'gibsDeathSource', gib_index, 'UNRESOLVED', origin=sprite_entry, detail=f'Gib frame {_fmt_value(gib_index)} not registered in {_fmt_value(sprite_sheet)}', visual_state=VISUAL_STATE_UNAVAILABLE))
        else:
            events.append(_make_event(row, armor_id, "death", "gibsDeathSource", sprite_sheet, "NOT_IMPLEMENTED", origin=sprite_entry, detail="no explicit GIB_SPRITESHEET metadata; no separate Gibs Death card will be inferred from spriteSheet file indexes or names", visual_state=VISUAL_STATE_METADATA))
    else:
        status = "MISSING_DATA" if not _has_value(sprite_sheet) else "UNRESOLVED"
        detail = "armor has no spriteSheet" if status == "MISSING_DATA" else "spriteSheet not resolved"
        events.append(_make_event(row, armor_id, "death", "spriteSheet.deathOrGibSource", sprite_sheet, status, detail=detail))

    corpse_item_id = _armor_value(armor, "corpseItem")
    if not _has_value(corpse_item_id):
        events.append(_make_event(row, armor_id, "corpse", "armor.corpseItem", corpse_item_id, "MISSING_DATA", detail="armor has no corpseItem"))
        corpse_entry = None
    else:
        corpse_entry = index.items.get(_stable_id(corpse_item_id))
        if corpse_entry is None:
            events.append(_make_event(row, armor_id, "corpse", "armor.corpseItem", corpse_item_id, "UNRESOLVED", detail="corpse item not found in items:"))
        else:
            events.append(_make_event(row, armor_id, "corpse", "armor.corpseItem", corpse_item_id, "OK", result="corpse item resolved", origin=corpse_entry))
            corpse = corpse_entry.node
            for sprite_key, sheet, cat, renderer in (
                ("bigSprite", "BIGOBS.PCK", "corpse_bigob", "BIGOBS.PCK renderer/decoder not implemented"),
                ("floorSprite", "FLOOROB.PCK", "floor_object", "FLOOROB.PCK renderer/decoder not implemented"),
                ("specialIconSprite", "SPICONS.DAT", "corpse_icon", "SPICONS.DAT renderer/decoder not implemented"),
                ("handSprite", "HANDOB.PCK", "hand_object", "HANDOB.PCK renderer/decoder not implemented"),
                ("customItemPreviewIndex", "CustomItemPreviews", "item_preview", "CustomItemPreviews renderer not implemented for non-image resources"),
            ):
                val = _value(corpse, sprite_key)
                if sprite_key == "floorSprite" and _has_value(val):
                    events.append(_field_source_event(
                        row, armor_id, "field_source", "corpseItem.item.floorSprite.source",
                        corpse_entry, "floorSprite", val,
                        detail=f"corpseItem={_fmt_value(corpse_item_id)}",
                    ))
                events.extend(_resolve_sprite_event(row, armor_id, index, cat, f"corpseItem.{sprite_key}", val, preferred_sheet=sheet, renderer_name=renderer, mod_filter=_field_mod_filter(corpse_entry, sprite_key)))

    for armor_key, category, renderer in (
        ("corpseBattle", "corpse_battle", "battle corpse visual renderer not implemented yet"),
        ("corpseGeo", "corpse_geo", "geoscape corpse visual renderer not implemented yet"),
    ):
        events.extend(_resolve_visual_target_events(
            row, armor_id, index, category, f"armor.{armor_key}", _armor_value(armor, armor_key),
            renderer_name=renderer,
        ))

    val = _armor_value(armor, "selfDestructItem")
    if not _has_value(val):
        events.append(_make_event(row, armor_id, "self_destruct", "armor.selfDestructItem", val, "MISSING_DATA", detail="armor has no selfDestructItem"))
    else:
        events.append(_make_event(
            row, armor_id, "self_destruct", "armor.selfDestructItem", val, "NOT_IMPLEMENTED",
            result="self-destruct item/effect metadata",
            detail=f"visual_state={VISUAL_STATE_METADATA}; metadata exists, but this visual path does not have a renderer/resolver yet",
            visual_state=VISUAL_STATE_METADATA,
        ))

    for key in (
        "moveSound", "deathSound", "aggroSound", "berserkSound", "panicSound",
        "selectUnitSound", "startMovingSound", "selectWeaponSound", "annoyedSound",
    ):
        events.extend(_resolve_sound_event(row, armor_id, index, "unit_sound", f"unit.{key}", row.get(key)))

    for key in (
        "deathMale", "deathFemale", "selectUnitMale", "selectUnitFemale",
        "startMovingMale", "startMovingFemale", "selectWeaponMale",
        "selectWeaponFemale", "annoyedMale", "annoyedFemale",
    ):
        events.extend(_resolve_sound_event(row, armor_id, index, "armor_sound", f"armor.{key}", _armor_value(armor, key)))

    for key in ("meleeWeapon", "psiWeapon"):
        val = _row_lookup_value(row, key)
        if not _has_value(val):
            events.append(_make_event(row, armor_id, "weapon", f"unit.{key}", val, "MISSING_DATA", detail=f"unit has no {key}"))
            continue
        if _is_disabled_reference(val):
            events.append(_make_event(row, armor_id, "weapon", f"unit.{key}", val, "DISABLED", result="disabled/no weapon"))
            continue
        item_entry = index.items.get(_stable_id(val))
        if item_entry is None:
            events.append(_make_event(row, armor_id, "weapon", f"unit.{key}", val, "UNRESOLVED", detail="weapon item not found in items:"))
            continue
        events.append(_make_event(row, armor_id, "weapon", f"unit.{key}", val, "OK", result="weapon item resolved", origin=item_entry))
        item = item_entry.node
        found_sprite_field = False
        for sprite_key, sheet in (("bigSprite", "BIGOBS.PCK"), ("floorSprite", "FLOOROB.PCK"), ("handSprite", "HANDOB.PCK"), ("specialIconSprite", "SPICONS.DAT")):
            if _has_value(_value(item, sprite_key)):
                found_sprite_field = True
            lookup_mod, origin_note = _item_sprite_lookup_mod(item_entry, sprite_key)
            events.extend(_resolve_sprite_event(row, armor_id, index, "weapon", f"{key}.{sprite_key}", _value(item, sprite_key), preferred_sheet=sheet, renderer_name=f"{sheet} renderer/decoder not implemented", mod_filter=lookup_mod))
    # Dynamic built-in / weighted built-in weapon set choices.  Each outer
    # builtInWeaponSets entry and each weightedBuiltInWeaponSets choice is
    # logged separately so the dynamic secondary cards can be reproduced.
    builtin_choices = _builtin_weapon_choices(index, row, armor)
    if not builtin_choices:
        events.append(_make_event(
            row, armor_id, "builtin_weapons", "unit.builtinWeaponChoices", "", "MISSING_DATA",
            detail="no resolved livingWeapon / builtInWeapons / builtInWeaponSets / weightedBuiltInWeaponSets choices",
        ))
    else:
        events.append(_make_event(
            row, armor_id, "builtin_weapons", "unit.builtinWeaponChoices", len(builtin_choices), "OK",
            result=f"{len(builtin_choices)} dynamic weapon choice card(s)",
            detail="one preview card is generated per built-in/weighted weapon choice",
        ))
        for ci, choice in enumerate(builtin_choices):
            choice_ref = choice.set_id or ", ".join(choice.item_ids)
            status = "OK" if choice.item_ids else (choice.status or "MISSING_DATA")
            choice_detail = f"title={choice.title}; source={choice.source}; set={choice.set_id}; weight={choice.weight}"
            if choice.detail:
                choice_detail += f"; {choice.detail}"
            events.append(_make_event(
                row, armor_id, "builtin_weapons", choice.choice_key, choice_ref, status,
                result=f"{len(choice.item_ids)} item id(s)" if choice.item_ids else choice.detail,
                detail=choice_detail,
                visual_state=VISUAL_STATE_METADATA if not choice.item_ids else VISUAL_STATE_IMAGE,
            ))
            if choice.field == "livingWeapon":
                derived_ref = choice.item_ids[0] if choice.item_ids else _living_weapon_item_id(row)
                exists, is_fixed = _item_fixed_weapon_state(index, derived_ref)
                fixed_status = "OK" if exists and is_fixed else ("UNRESOLVED" if not exists else "WARNING")
                events.append(_make_event(
                    row, armor_id, "fixed_weapons", "unit.livingWeapon.fixedWeapon",
                    derived_ref, fixed_status,
                    result="fixedWeapon=true" if exists and is_fixed else ("item not found" if not exists else "fixedWeapon is not true"),
                    detail="livingWeapon ignores deployment weapon loadout and derives race_without_STR + _WEAPON",
                    visual_state=VISUAL_STATE_METADATA,
                ))
            for wi, item_id in enumerate(choice.item_ids):
                item_entry = index.items.get(item_id)
                item_key = f"{choice.choice_key}.weapon[{wi}]"
                if item_entry is None:
                    events.append(_make_event(row, armor_id, "builtin_weapons", item_key, item_id, "UNRESOLVED", detail="weapon item not found in items:"))
                    continue
                _, is_fixed_weapon = _item_fixed_weapon_state(index, item_id)
                events.append(_make_event(
                    row, armor_id, "builtin_weapons", item_key, item_id, "OK",
                    result="weapon item resolved", origin=item_entry,
                    detail="fixedWeapon=true" if is_fixed_weapon else "fixedWeapon not set/false",
                ))
                if wi == 0:
                    item = item_entry.node
                    found_sprite_field = False
                    for sprite_key, sheet in (("bigSprite", "BIGOBS.PCK"), ("floorSprite", "FLOOROB.PCK"), ("handSprite", "HANDOB.PCK"), ("specialIconSprite", "SPICONS.DAT")):
                        if _has_value(_value(item, sprite_key)):
                            found_sprite_field = True
                        lookup_mod, origin_note = _item_sprite_lookup_mod(item_entry, sprite_key)
                        events.extend(_resolve_sprite_event(row, armor_id, index, "builtin_weapons", f"{item_key}.{sprite_key}", _value(item, sprite_key), preferred_sheet=sheet, renderer_name=f"{sheet} renderer/decoder not implemented", mod_filter=lookup_mod))
    codex_matches = _codex_requirement_matches(index, row, armor)
    if not codex_matches:
        events.append(_make_event(
            row, armor_id, "codex", "ufopaedia.requires",
            ", ".join(_codex_requirement_targets(index, row, armor)),
            "UNRESOLVED", detail="no UFOpedia article matched selected unit/corpse/corpseGeo/live_capture requires targets"))
    for idx, (article_entry, image_id, matched_requirement) in enumerate(codex_matches, start=1):
        category = f"codex_{idx}"
        article_id = _stable_id(_value(article_entry.node, "id"))
        title_key, title_text, body_key, body_text, title_origin, body_origin = _codex_article_text(index, article_entry, image_id)
        events.append(_make_event(
            row, armor_id, category, "ufopaedia.requires", matched_requirement, "OK",
            result=f"article {article_id}; image_id {image_id or '<none>'}", origin=article_entry,
            detail="duplicate image_id allowed; article/text identity is preserved"))
        events.append(_make_event(
            row, armor_id, category, "ufopaedia.title", title_key, "OK" if title_text else "UNRESOLVED",
            result=title_text, origin=title_origin or article_entry.origin,
            detail="resolved from loaded Language/*.yml" if title_origin else "language title key missing; displaying key"))
        events.append(_make_event(
            row, armor_id, category, "ufopaedia.text", body_key or f"{article_id}_CODEX", "OK" if body_text else "UNRESOLVED",
            result=body_text[:240].replace("\n", " / ") if body_text else "", origin=body_origin or article_entry.origin,
            detail="resolved from loaded Language/*.yml" if body_origin else "no matching body text key found"))
        if image_id:
            events.extend(_resolve_sprite_event(
                row, armor_id, index, category, "ufopaedia.image_id", image_id,
                renderer_name="UFOpedia image renderer not implemented for non-image resources"))

    # Local visual script hooks: metadata only, selected-row scope.
    local_nodes: dict[str, Any] = {"selected unit": row.get("_ref"), f"armor {armor_id}": armor}
    if corpse_entry is not None:
        local_nodes[f"corpse item {_fmt_value(corpse_item_id)}"] = corpse_entry.node
    hook_lines = _collect_local_visual_hooks(local_nodes)
    if hook_lines:
        for line in hook_lines:
            events.append(_make_event(row, armor_id, "script_hooks", "localVisualHook", line, "NOT_IMPLEMENTED", detail="hook detected; script evaluation not implemented"))
    else:
        events.append(_make_event(row, armor_id, "script_hooks", "localVisualHook", "", "OK", result="no selected-row visual hooks detected"))

    return events


def _tsv_cell(value: Any) -> str:
    return str(value if value is not None else "").replace("\t", " ").replace("\r", " ").replace("\n", " ")


def cosmetics_resolution_log_for_rows(index: CosmeticsIndex | None,
                                      rows: Iterable[Mapping[str, Any]]) -> str:
    """Return a complete TSV log of cosmetic resolution attempts for rows.

    The first columns intentionally carry the exporter version and generation
    timestamp so an accidentally re-used old log is obvious during bug triage.
    """
    generated_at = datetime.now().isoformat(timespec="seconds")
    header = [
        "log_version", "generated_at",
        "unit_type", "source_file", "armor_id", "category", "key", "reference",
        "status", "visual_state", "result", "origin_file", "resource_path", "detail",
    ]
    out = ["\t".join(header)]
    prefix = [COSMETICS_LOG_VERSION, generated_at]
    if index is None:
        row = prefix + [
            "", "", "", "index", "cosmetics_index", "", "UNRESOLVED", VISUAL_STATE_ERROR,
            "cosmetics index not built", "", "", "Load a mod first",
        ]
        return "\n".join(out + ["\t".join(_tsv_cell(v) for v in row)]) + "\n"

    for row in rows:
        for ev in cosmetics_resolution_events_for_row(index, row):
            out.append("\t".join(
                [_tsv_cell(v) for v in prefix] +
                [_tsv_cell(getattr(ev, name)) for name in (
                    "unit_type", "source_file", "armor_id", "category", "key", "reference",
                    "status", "visual_state", "result", "origin_file", "resource_path", "detail",
                )]
            ))
    return "\n".join(out) + "\n"


def cosmetics_resolution_summary_for_rows(index: CosmeticsIndex | None,
                                         rows: Iterable[Mapping[str, Any]]) -> str:
    """Return a compact TSV pivot of resolution counts by status/category/key.

    This is generated from the same event stream as the full cosmetic log, so it
    is useful for quick triage without opening the 40k+ row detailed TSV.
    """
    generated_at = datetime.now().isoformat(timespec="seconds")
    header = ["log_version", "generated_at", "status", "visual_state", "category", "key", "count"]
    out = ["\t".join(header)]

    counts: dict[tuple[str, str, str, str], int] = {}
    if index is None:
        counts[("UNRESOLVED", VISUAL_STATE_ERROR, "index", "cosmetics_index")] = 1
    else:
        for row in rows:
            for ev in cosmetics_resolution_events_for_row(index, row):
                key = (ev.status, ev.visual_state, ev.category, ev.key)
                counts[key] = counts.get(key, 0) + 1

    for (status, visual_state, category, key), count in sorted(counts.items()):
        out.append("	".join(_tsv_cell(v) for v in (
            COSMETICS_LOG_VERSION, generated_at, status, visual_state, category, key, count,
        )))
    return "\n".join(out) + "\n"



def _render_probe_for_preview(preview: CosmeticPreviewImage) -> dict[str, str]:
    """Return reproducible image-load/render diagnostics for one preview record.

    This mirrors the information needed to debug the Qt card path without
    requiring the UI inspector to be visible: path existence, QImage decode
    result, image dimensions, crop validity, display hints, and the final
    display-vs-diagnostic-state decision.
    """
    path_text = preview.path or ""
    out: dict[str, str] = {
        "image_path_exists": "",
        "image_file_size": "",
        "qimage_available": "YES" if QImage is not None else "NO",
        "qimage_is_null": "",
        "image_width": "",
        "image_height": "",
        "crop_rect": "",
        "crop_valid": "",
        "display_hint": "",
        "card_decision": "",
    }

    hints: list[str] = []
    if preview.display_size is not None:
        hints.append(f"display_size={preview.display_size}")
    if preview.display_scale is not None:
        hints.append(f"display_scale={preview.display_scale}")
    if preview.box_size is not None:
        hints.append(f"box_size={preview.box_size}; pixmap_natural_pixels")
    if preview.composite_layout:
        hints.append(f"composite_layout={preview.composite_layout}")
    if preview.composite_parts:
        hints.append(f"composite_parts={list(preview.composite_parts)}")
    if preview.renderer_name:
        hints.append(f"renderer={preview.renderer_name}")
    if preview.uses_green_transparency:
        hints.append("green00ff00=targeted_battlescape_only")
    if not hints:
        hints.append("natural_pixels")
    out["display_hint"] = "; ".join(hints)

    if preview.crop is not None:
        out["crop_rect"] = str(preview.crop)

    if not path_text:
        state = _visual_state_for_preview(preview)
        out["card_decision"] = f"{state}: {preview.message or state.title()}"
        return out

    path = Path(path_text)
    try:
        exists = path.exists()
    except Exception as e:
        exists = False
        out["card_decision"] = f"PATH_CHECK_ERROR: {e}"
    out["image_path_exists"] = "YES" if exists else "NO"

    if exists:
        try:
            out["image_file_size"] = str(path.stat().st_size)
        except Exception:
            out["image_file_size"] = ""
    else:
        if not out["card_decision"]:
            out["card_decision"] = "MISSING_FILE: preview card will show Missing file"
        return out

    if QImage is None:
        out["card_decision"] = "QIMAGE_UNAVAILABLE: file exists but Qt image probe could not run"
        return out

    try:
        img = QImage(str(path))
    except Exception as e:
        out["qimage_is_null"] = "ERROR"
        out["card_decision"] = f"QIMAGE_EXCEPTION: {e}"
        return out

    is_null = img.isNull()
    out["qimage_is_null"] = "YES" if is_null else "NO"
    if is_null:
        out["card_decision"] = "UNSUPPORTED_IMAGE: QImage isNull; preview card will show Unsupported image"
        return out

    w = img.width()
    h = img.height()
    out["image_width"] = str(w)
    out["image_height"] = str(h)

    if preview.crop is not None:
        x, y, cw, ch = preview.crop
        full = (cw > 0 and ch > 0 and x >= 0 and y >= 0 and x + cw <= w and y + ch <= h)
        partial = (cw > 0 and ch > 0 and x >= 0 and y >= 0 and x < w and y < h)
        if full:
            out["crop_valid"] = "FULL"
        elif partial:
            out["crop_valid"] = "PARTIAL"
        else:
            out["crop_valid"] = "NO"
    else:
        out["crop_valid"] = "NO_CROP"

    out["card_decision"] = "DISPLAY_IMAGE: QImage can decode; preview card should display a pixmap"
    return out


def cosmetics_selected_row_debug_for_row(index: CosmeticsIndex | None,
                                        row: Mapping[str, Any] | None) -> str:
    """Return a selected-row TSV combining preview-slot, render, and event diagnostics.

    The full log proves what the resolver attempted. This row-level debug dump
    also records what the UI preview layer would try to render for each slot:
    image path, path existence, QImage decode status, dimensions, crop validity,
    display hints, and the card decision. This is meant to reproduce the
    on-screen inspector information in a file that can be uploaded for triage.
    """
    generated_at = datetime.now().isoformat(timespec="seconds")
    unit_type = _stable_id((row or {}).get("type")) if row else ""
    source_file = str((row or {}).get("_source_file") or Path(str((row or {}).get("_source_path") or "")).name) if row else ""
    armor_id = _stable_id((row or {}).get("armor")) if row else ""

    header = [
        "log_version", "generated_at", "unit_type", "source_file", "armor_id",
        "debug_section", "slot", "slot_index", "slot_count",
        "category", "key", "reference", "status", "visual_state", "result", "origin_file", "resource_path",
        "image_path_exists", "image_file_size", "qimage_available", "qimage_is_null",
        "image_width", "image_height", "crop_rect", "crop_valid", "display_hint",
        "card_decision", "detail",
    ]
    out = ["\t".join(header)]

    def add(debug_section: str, slot: str = "", slot_index: Any = "", slot_count: Any = "",
            category: str = "", key: str = "", reference: Any = "", status: str = "",
            visual_state: str = "", result: str = "", origin_file: str = "", resource_path: str = "",
            image_path_exists: str = "", image_file_size: str = "",
            qimage_available: str = "", qimage_is_null: str = "",
            image_width: str = "", image_height: str = "", crop_rect: str = "",
            crop_valid: str = "", display_hint: str = "", card_decision: str = "",
            detail: str = "") -> None:
        out.append("\t".join(_tsv_cell(v) for v in (
            COSMETICS_LOG_VERSION, generated_at, unit_type, source_file, armor_id,
            debug_section, slot, slot_index, slot_count,
            category, key, reference, status, visual_state, result, origin_file, resource_path,
            image_path_exists, image_file_size, qimage_available, qimage_is_null,
            image_width, image_height, crop_rect, crop_valid, display_hint,
            card_decision, detail,
        )))

    if index is None or not row:
        add("metadata", category="index", key="cosmetics_index", status="UNRESOLVED", visual_state=VISUAL_STATE_ERROR, detail="Load a mod and select a row first")
        return "\n".join(out) + "\n"

    add("metadata", category="version", key="resolver", status="OK", visual_state=VISUAL_STATE_METADATA, result=COSMETICS_PATCH_VERSION)
    add("metadata", category="version", key="vanilla_visuals", status="OK", visual_state=VISUAL_STATE_METADATA, result=VANILLA_XCOM1_VISUALS_VERSION)
    add("metadata", category="row", key="unit_type", status="OK", visual_state=VISUAL_STATE_METADATA, result=unit_type)
    add("metadata", category="row", key="armor", status="OK" if armor_id else "MISSING_DATA", visual_state=VISUAL_STATE_METADATA if armor_id else VISUAL_STATE_UNAVAILABLE, result=armor_id)
    add("metadata", category="row", key="source_file", status="OK" if source_file else "MISSING_DATA", visual_state=VISUAL_STATE_METADATA if source_file else VISUAL_STATE_UNAVAILABLE, result=source_file)

    previews = cosmetics_previews_for_row(index, row)
    if not previews:
        add("preview", category="preview", status="MISSING_DATA", visual_state=VISUAL_STATE_UNAVAILABLE, detail="cosmetics_previews_for_row returned no preview records")

    slot_counts: dict[str, int] = {}
    slot_seen: dict[str, int] = {}
    for preview in previews:
        slot_key = getattr(preview, "slot", "") or ""
        slot_counts[slot_key] = slot_counts.get(slot_key, 0) + 1

    for preview in previews:
        slot_key = getattr(preview, "slot", "") or ""
        slot_seen[slot_key] = slot_seen.get(slot_key, 0) + 1
        slot_index = slot_seen[slot_key]
        slot_count = slot_counts.get(slot_key, 1)

        path = preview.path or ""
        visual_state = _visual_state_for_preview(preview)
        if path:
            status = "OK" if _log_path_exists(path) else "MISSING_FILE"
            result = "direct image path exists" if status == "OK" else "direct image path does not exist"
        else:
            status = "MISSING_DATA" if visual_state == VISUAL_STATE_UNAVAILABLE else ("UNRESOLVED" if visual_state == VISUAL_STATE_ERROR else "NOT_IMPLEMENTED")
            result = preview.message or visual_state.title()

        detail_parts = []
        if preview.note:
            detail_parts.append(preview.note)
        if slot_count > 1:
            detail_parts.append(f"duplicate_slot_count={slot_count}; real-image previews should win over diagnostic state cards")
        if preview.message:
            detail_parts.append(f"message={preview.message}")

        probe = _render_probe_for_preview(preview)
        add(
            "preview_render",
            slot=slot_key,
            slot_index=slot_index,
            slot_count=slot_count,
            category="preview",
            key=preview.title,
            reference=preview.message or "",
            status=status,
            visual_state=visual_state,
            result=result,
            resource_path=path,
            image_path_exists=probe.get("image_path_exists", ""),
            image_file_size=probe.get("image_file_size", ""),
            qimage_available=probe.get("qimage_available", ""),
            qimage_is_null=probe.get("qimage_is_null", ""),
            image_width=probe.get("image_width", ""),
            image_height=probe.get("image_height", ""),
            crop_rect=probe.get("crop_rect", ""),
            crop_valid=probe.get("crop_valid", ""),
            display_hint=probe.get("display_hint", ""),
            card_decision=probe.get("card_decision", ""),
            detail="; ".join(detail_parts),
        )

    for ev in cosmetics_resolution_events_for_row(index, row):
        add(
            "event", category=ev.category, key=ev.key, reference=ev.reference,
            status=ev.status, visual_state=ev.visual_state, result=ev.result, origin_file=ev.origin_file,
            resource_path=ev.resource_path, detail=ev.detail,
        )

    return "\n".join(out) + "\n"

def cosmetics_resolution_status_counts(index: CosmeticsIndex | None,
                                       rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    if index is None:
        return {"UNRESOLVED": 1}
    for row in rows:
        for ev in cosmetics_resolution_events_for_row(index, row):
            counts[ev.status] = counts.get(ev.status, 0) + 1
    return counts


