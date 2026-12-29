"""Crash-recovery snapshots for pending unit edits and source targets."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

AUTOSAVE_PATCH_VERSION = "1.1.7_source_placement_commit_recovery"
_VERSION = 4


def _serialisable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _serialisable_tree(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _serialisable_tree(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialisable_tree(item) for item in value]
    return _serialisable(value)


def write_autosave(autosave_path: Path, dirty_rows: list[dict]) -> None:
    """Persist only pending edits/deletions and their exact destinations."""
    entries = []
    for row in dirty_rows:
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        if not isinstance(edited, dict):
            edited = {}
        if not isinstance(deleted, dict):
            deleted = {}
        changes = {key: _serialisable(row.get(key)) for key in edited}
        original_values = row.get("_original_values") or {}
        # Recovery lookup must use the pre-edit identity. Otherwise a pending
        # type rename cannot find its original row after the next launch.
        recovery_unit_type = original_values.get("type", row.get("type"))
        entries.append({
            "unit_type": recovery_unit_type or row.get("_unit_type", ""),
            "source_path": row.get("_source_path", ""),
            "changes": changes,
            "targets": {key: str(path or "") for key, path in edited.items()},
            "deletions": {key: str(path or "") for key, path in deleted.items()},
            "target_auto_suppressed": sorted(
                str(key) for key in (row.get("_target_auto_suppressed_keys") or set())
            ),
            "placements": {
                str(key): _serialisable_tree(value)
                for key, value in (row.get("_source_placements") or {}).items()
            },
            "source_only": sorted(
                str(key) for key in (row.get("_source_only_keys") or set())
            ),
            "source_location_pins": sorted(
                str(key) for key in (row.get("_source_location_pins") or set())
            ),
            "source_committed": sorted(
                str(key) for key in (row.get("_source_committed_keys") or set())
            ),
        })

    payload = {
        "version": _VERSION,
        "patch_version": AUTOSAVE_PATCH_VERSION,
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "dirty": entries,
    }
    autosave_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def read_autosave(autosave_path: Path) -> list[dict] | None:
    if not autosave_path.exists():
        return None
    try:
        payload = json.loads(autosave_path.read_text(encoding="utf-8"))
        version = payload.get("version")
        if version not in (1, 2, 3, _VERSION):
            return None
        entries = payload.get("dirty", [])
        if version == 1:
            # Legacy recovery files had no explicit targets.  Preserve their
            # old source path as a best-effort target for explicit values; the
            # v1.0.0 restore path will still leave inherited/default edits
            # unresolved when no owning source can be established.
            for entry in entries:
                changes = entry.get("changes") or {}
                source = str(entry.get("source_path") or "")
                entry.setdefault("targets", {key: source for key in changes})
                entry.setdefault("deletions", {})
        for entry in entries:
            entry.setdefault("target_auto_suppressed", [])
            entry.setdefault("placements", {})
            entry.setdefault("source_only", [])
            entry.setdefault("source_location_pins", [])
            entry.setdefault("source_committed", [])
        return entries
    except Exception:
        return None


def delete_autosave(autosave_path: Path) -> None:
    try:
        autosave_path.unlink(missing_ok=True)
    except Exception:
        pass
