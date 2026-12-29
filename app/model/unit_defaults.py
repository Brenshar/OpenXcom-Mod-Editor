"""OpenXcom/OXCE engine defaults for ``units:`` entries.

The values in this module are effective runtime values only.  They are never
materialised into YAML unless the user edits a default-valued cell and chooses
an explicit source target.

Reference baseline
------------------
Pinned stock OXCE 8.7.1; see engine_defaults.py and oxce_defaults.json.
Brutal AI additions and fork overrides are excluded.
"""

from __future__ import annotations

from typing import Any, Iterable

UNIT_DEFAULTS_PATCH_VERSION = "1.29.0"
ENGINE_DEFAULT_SOURCE_ID = "__ENGINE_DEFAULT__"
ENGINE_DEFAULT_LABEL = "Engine default"
ENGINE_DEFAULT_NULL_DISPLAY = "~"
OXC_COMPATIBILITY_LABEL = "OXC compatibility fallback"

# Only concrete documented defaults belong here.  Fields marked ``required`` or
# ``-`` in the reference are deliberately absent.  ``liveAlien`` and
# ``avoidsFire`` are resolved separately because their effective values depend
# on the loaded ruleset / another unit field.
from .engine_defaults import DEFAULTS as _OXCE_DEFAULTS
from ..io.domain_text import dump as _dump_default
STATIC_UNIT_DEFAULTS: dict[str, Any] = {}
for _key,_value in _OXCE_DEFAULTS['units'].items():
    if _key=='stats':
        STATIC_UNIT_DEFAULTS.update({'stats.'+k:v for k,v in _value.items()})
    else:
        STATIC_UNIT_DEFAULTS[_key]=_dump_default(_value).rstrip() if isinstance(_value,(dict,list)) else _value
# Native Unit sound columns store YAML scalars as text.
STATIC_UNIT_DEFAULTS['moveSound']=str(STATIC_UNIT_DEFAULTS.get('moveSound',-1))

DOCUMENTED_UNIT_DEFAULT_KEYS = frozenset({
    *STATIC_UNIT_DEFAULTS.keys(),
    "liveAlien",
    "avoidsFire",
})


def _missing(row: dict, key: str) -> bool:
    """Return True only when no explicit or inherited value owns *key*."""
    if key in (row.get("_field_sources") or {}):
        return False
    if key in (row.get("_inherited_keys") or set()):
        return False
    value = row.get(key)
    return value is None or value == ""


def effective_avoids_fire(row: dict) -> bool:
    """Reproduce the documented vanilla algorithm for omitted ``avoidsFire``.

    ``false`` means the unit can pathfind through fire without a penalty.
    Vanilla grants that behaviour to special-ability 2/3 units; other units use
    the penalised/avoidant pathfinding behaviour represented by ``true``.
    """
    try:
        specab = int(row.get("specab", 0) or 0)
    except (TypeError, ValueError):
        specab = 0
    return specab not in (2, 3)


def live_alien_fallback(row: dict, item_types: Iterable[str] | None = None) -> tuple[str, str]:
    """Return ``(value, provenance)`` for an omitted ``liveAlien`` field.

    The documented engine default is YAML null.  OpenXcom/OXCE also has a
    compatibility fallback that substitutes the unit type when an effective
    item with the same ID exists.  The latter is derived ruleset behaviour, not
    an ordinary engine default, and therefore needs distinct provenance.
    """
    unit_type = str(row.get("type") or "").strip()
    known_items = set(item_types or ())
    if unit_type and unit_type in known_items:
        return unit_type, "compatibility"
    return ENGINE_DEFAULT_NULL_DISPLAY, "engine_default"


def effective_live_alien(row: dict, item_types: Iterable[str] | None = None) -> str:
    """Return the effective omitted ``liveAlien`` display value."""
    return live_alien_fallback(row, item_types)[0]


def apply_unit_engine_defaults(row: dict, item_types: Iterable[str] | None = None) -> set[str]:
    """Fill omitted unit fields with effective defaults and return their keys.

    Explicit YAML and refNode inheritance always win.  The returned set is also
    stored in ``_engine_default_keys`` and exact values are stored in
    ``_engine_default_values`` for no-op detection, undo, provenance, and
    source-targeting decisions.
    """
    default_keys: set[str] = set()
    compatibility_keys: set[str] = set()
    values: dict[str, Any] = {}
    candidate_origins: dict[str, str] = {key: "engine_default" for key in STATIC_UNIT_DEFAULTS}
    candidates: dict[str, Any] = dict(STATIC_UNIT_DEFAULTS)
    civilian=row.get('valueCivilian')
    if civilian in (None,'',-999):civilian=row.get('value') or 0
    for key,value in {'valueCaptured':int(row.get('value') or 0)*2,
                      'valueCivilian':int(row.get('value') or 0),
                      'valueCivilianKilledByXcom':int(int(civilian)*5/3),
                      'valueVIP':int(row.get('value') or 0)}.items():
        candidates[key]=value;candidate_origins[key]='engine_default'
    candidates["avoidsFire"] = effective_avoids_fire(row)
    candidate_origins["avoidsFire"] = "engine_default"
    live_value, live_origin = live_alien_fallback(row, item_types)
    candidates["liveAlien"] = live_value
    candidate_origins["liveAlien"] = live_origin

    for key, value in candidates.items():
        if key in ("avoidsFire","liveAlien"):continue
        if _missing(row, key):
            row[key] = value
            default_keys.add(key)
            values[key] = value

    if _missing(row, "avoidsFire"):
        value = candidates["avoidsFire"]
        row["avoidsFire"] = value
        default_keys.add("avoidsFire")
        values["avoidsFire"] = value

    if _missing(row, "liveAlien"):
        value = candidates["liveAlien"]
        row["liveAlien"] = value
        if candidate_origins["liveAlien"] == "compatibility":
            compatibility_keys.add("liveAlien")
        else:
            default_keys.add("liveAlien")
        values["liveAlien"] = value

    from .default_policy import empty
    row["_hidden_default_keys"] = {key for key in default_keys if empty(_OXCE_DEFAULTS["units"].get(key,candidates.get(key))) or key=="liveAlien" and candidates.get(key)==ENGINE_DEFAULT_NULL_DISPLAY}
    row["_engine_default_keys"] = default_keys
    row["_compatibility_fallback_keys"] = compatibility_keys
    row["_engine_default_values"] = values
    # Candidates are retained even for explicit/inherited fields so deleting a
    # top-layer key can immediately reveal the exact effective fallback.
    row["_engine_default_candidates"] = candidates
    row["_engine_default_candidate_origins"] = candidate_origins
    row["_original_engine_default_keys"] = set(default_keys)
    row["_original_compatibility_fallback_keys"] = set(compatibility_keys)
    return default_keys


def values_equal(left: Any, right: Any) -> bool:
    """Comparison used for default no-op and undo restoration."""
    if left is right:
        return True
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    return ("" if left is None else str(left).strip()) == ("" if right is None else str(right).strip())
