from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path


PENDING_CHANGES_PATCH_VERSION = "1.1.1_source_location_navigation"


def target_display_path(info: Mapping) -> str:
    """Return the portable mod-relative target label used throughout the UI."""
    mod_name = str(info.get("mod_name") or info.get("mod_id") or "Loaded mod").strip()
    relative_path = str(info.get("relative_path") or info.get("filename") or "").strip()
    relative_path = relative_path.replace("\\", "/").lstrip("/")
    return f"{mod_name}/{relative_path}" if relative_path else mod_name


def filter_target_infos(
    infos: Iterable[Mapping],
    *,
    selected_mod_ids: set[str],
    include_contains_units: bool,
    include_without_units: bool,
    search_text: str = "",
) -> list[dict]:
    """Filter writable target metadata using the visible Source Locations controls.

    ``contains units`` includes both populated and empty top-level ``units:``
    sections.  Search matches the exact portable path shown in the target menu.
    An empty mod selection intentionally produces an empty result set.
    """
    selected_mod_ids = {str(value or "") for value in selected_mod_ids}
    search = str(search_text or "").strip().casefold()
    out: list[dict] = []
    for raw in infos:
        info = dict(raw)
        if str(info.get("mod_id") or "") not in selected_mod_ids:
            continue
        has_units = bool(info.get("has_units_section"))
        if has_units and not include_contains_units:
            continue
        if not has_units and not include_without_units:
            continue
        display_path = target_display_path(info)
        if search and search not in display_path.casefold():
            continue
        info["display_path"] = display_path
        out.append(info)
    # Every source-target surface uses filename-first ordering.  The full
    # displayed path remains visible/searchable and breaks ties for duplicate
    # filenames without making folder names dominate the list.
    out.sort(key=lambda item: (
        str(item.get("filename") or Path(str(item.get("path") or "")).name).casefold(),
        str(item.get("relative_path") or item.get("display_path") or "").casefold(),
        str(item.get("mod_name") or item.get("mod_id") or "").casefold(),
        int(item.get("load_order") or 0),
    ))
    return out


def _pending_insertion_targets(row: Mapping) -> set[str]:
    """Return resolved destinations already shared by new fields on one unit."""
    original_sources = dict(row.get("_original_field_sources") or {})
    edited = dict(row.get("_edited_keys") or {})
    preferred = dict(row.get("_preferred_targets") or {})
    targets: set[str] = set()
    for key, target in edited.items():
        if key in original_sources:
            continue
        target = str(target or "")
        if target:
            targets.add(target)
    for key, target in preferred.items():
        if key in original_sources:
            continue
        target = str(target or "")
        if target:
            targets.add(target)
    return targets


def infer_unit_insertion_target(
    row: Mapping,
    infos: Iterable[Mapping],
    *,
    bottom_mod_id: str,
) -> tuple[str, str]:
    """Infer a conservative destination for a new explicit unit field.

    Returns ``(path, reason)``.  Existing explicit fields are not handled here;
    they retain their actual source.  A unit with conflicting pending insertion
    destinations remains unresolved rather than silently choosing one.
    """
    shared_targets = _pending_insertion_targets(row)
    if len(shared_targets) == 1:
        return next(iter(shared_targets)), "shared pending unit target"
    if len(shared_targets) > 1:
        return "", "unit already has mixed pending targets"

    unit_type = str(row.get("type") or "")
    candidates = [dict(info) for info in infos]

    def highest(items: list[dict]) -> dict | None:
        if not items:
            return None
        return max(items, key=lambda item: (
            int(item.get("load_order") or 0),
            str(item.get("path") or ""),
        ))

    bottom_matches = [
        info for info in candidates
        if str(info.get("mod_id") or "") == str(bottom_mod_id or "")
        and unit_type in set(info.get("unit_types") or ())
    ]
    chosen = highest(bottom_matches)
    if chosen is not None:
        return str(chosen.get("path") or ""), "highest-order bottom-mod unit entry"

    any_matches = [
        info for info in candidates
        if unit_type in set(info.get("unit_types") or ())
    ]
    chosen = highest(any_matches)
    if chosen is not None:
        return str(chosen.get("path") or ""), "highest-order writable unit entry"

    bottom_unit_files = [
        info for info in candidates
        if str(info.get("mod_id") or "") == str(bottom_mod_id or "")
        and bool(info.get("has_units_section"))
    ]
    if len(bottom_unit_files) == 1:
        return str(bottom_unit_files[0].get("path") or ""), "sole bottom-mod units file"

    return "", "no unambiguous writable target"


def grouped_target_summary(target_paths: Iterable[str], unresolved_count: int,
                           display_lookup) -> str:
    """Summarize one unit group's destinations for the Source Locations tree."""
    unique = list(dict.fromkeys(str(path or "") for path in target_paths if str(path or "")))
    unresolved_count = max(0, int(unresolved_count or 0))
    if not unique:
        return "Unresolved" if unresolved_count else "—"
    if len(unique) == 1:
        label = str(display_lookup(unique[0]))
        return f"{label} · {unresolved_count} unresolved" if unresolved_count else label
    return f"Mixed · {unresolved_count} unresolved" if unresolved_count else "Mixed"
