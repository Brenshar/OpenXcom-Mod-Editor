"""
Flatten / expand unit YAML nodes for the table model.

Special columns
---------------
stats.*             — extracted explicitly from nested stats dict
tags                — list[str] stored as comma-separated string; writes back to list
_comment.<field>    — ruamel inline-comment on that field key (round-trips via CommentedMap)
builtInWeapons,
builtInWeaponSets,
weightedBuiltInWeaponSets,
<all sound fields>  — stored as a raw-YAML string; writes back by parsing that string

refNode support
---------------
If a unit node has a "refNode" key, that value is a YAML alias pointing to a
template node.  flatten_unit merges the template's fields as fallback values and
records which keys are inherited in row["_inherited_keys"].  expand_unit skips
writing inherited keys back to the child node unless the user explicitly edited
them (tracked in row["_edited_keys"]).
"""

from __future__ import annotations

import io
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

UNITS_MAPPER_SOURCE_PROVENANCE_VERSION = "pre-v66_unversioned_baseline"
UNITS_MAPPER_PATCH_VERSION = "1.28.0"

# ── ruamel instance used only for serialising/deserialising sub-values ─────────
_yaml = YAML()
_yaml.preserve_quotes = True
_yaml.width = 4096


# ── field lists ────────────────────────────────────────────────────────────────

CORE_FIELDS = [
    # identity
    "type", "race", "rank", "armor", "spawnedSoldier",
    # stats
    "stats.tu", "stats.stamina", "stats.health", "stats.bravery",
    "stats.reactions", "stats.firing", "stats.throwing", "stats.strength",
    "stats.psiStrength", "stats.psiSkill", "stats.melee", "stats.mana",
    # scoring
    "value", "moraleLossWhenKilled", "energyRecovery",
    # AI
    "intelligence", "aggression", "berserkChance", "sniper", "spotter", "specab",
    # bool flags (default-on)
    "isLeeroyJenkins", "livingWeapon",
    # spawn / built-in weapons
    "spawnUnit", "meleeWeapon", "psiWeapon",
    "builtInWeapons", "builtInWeaponSets", "weightedBuiltInWeaponSets",
    "tags",
]

# Scalar fields that are extracted explicitly (not via the generic loop)
_EXPLICIT_SCALARS = {
    "type", "race", "rank", "armor",
    "stats",   # handled separately
    "value", "moraleLossWhenKilled", "energyRecovery",
    "intelligence", "aggression", "berserkChance", "sniper", "spotter", "specab",
    "isLeeroyJenkins", "livingWeapon",
    "spawnUnit", "meleeWeapon", "psiWeapon",
    "liveAlien", "civilianRecoveryType", "spawnedPersonName", "spawnedSoldier",
    "standHeight", "kneelHeight", "floatHeight",
    "avoidsFire", "canPanic", "canBeMindControlled", "canSurrender",
    "autoSurrender", "capturable", "cosmetic", "ignoredByAI", "vip",
    "waitIfOutsideWeaponRange", "pickUpWeaponsMoreActively",
    "showFullNameInAlienInventory",
}

# Fields stored as raw-YAML strings (complex / list / dict values)
YAML_FIELDS = {
    "builtInWeapons",
    "builtInWeaponSets",
    "weightedBuiltInWeaponSets",
    "tags",
    "aggroSound", "moveSound", "deathSound", "berserkSound", "panicSound",
    "selectUnitSound", "startMovingSound", "selectWeaponSound", "annoyedSound",
}

# Fields whose value IS a ruamel inline comment on a specific key
COMMENT_FIELDS = {"_comment.type", "_comment.race", "_comment.rank"}
# Map comment-key → yaml field name
_COMMENT_TARGET = {
    "_comment.type": "type",
    "_comment.race": "race",
    "_comment.rank": "rank",
}


# ── helpers ────────────────────────────────────────────────────────────────────

def _node_to_yaml_str(value: Any) -> str:
    """Serialise any ruamel value to a compact YAML string for display."""
    if value is None:
        return ""
    stream = io.StringIO()
    _yaml.dump(value, stream)
    return stream.getvalue().rstrip("\n")


def _yaml_str_to_value(text: str) -> Any:
    """Parse a raw YAML string back to a Python/ruamel value."""
    return _yaml.load(text)


def _get_inline_comment(node: CommentedMap, key: str) -> str:
    """Return the inline comment text for *key* inside *node*, or ''."""
    try:
        ca = node.ca.items.get(key)
        if ca and ca[2]:
            raw = ca[2].value          # e.g. '# some text\n'
            return raw.lstrip("#").strip().rstrip("\n")
    except Exception:
        pass
    return ""


def _set_inline_comment(node: CommentedMap, key: str, text: str) -> None:
    """Write *text* as the inline comment for *key* inside *node*."""
    from ruamel.yaml.tokens import CommentToken
    from ruamel.yaml.error import CommentMark
    comment_str = f"  # {text}\n" if text.strip() else "\n"
    token = CommentToken(comment_str, CommentMark(0), None)
    if key not in node.ca.items:
        node.ca.items[key] = [None, None, None, None]
    node.ca.items[key][2] = token


def _resolve_refnode(node: dict) -> dict | None:
    """
    Return the template node referenced by a 'refNode' key, or None.

    ruamel resolves YAML aliases at load time, so node["refNode"] is already
    the live CommentedMap object of the template — no further lookup needed.
    """
    ref = node.get("refNode")
    if ref is None:
        return None
    if isinstance(ref, (dict, CommentedMap)):
        return ref
    return None


def _flatten_from(node: dict, template: dict | None,
                  source_layers: list[tuple] | None = None
                  ) -> tuple[dict, set[str], dict[str, str], dict[str, CommentedMap]]:
    """Extract effective fields and retain exact owning nodes.

    ``source_layers`` is ordered oldest-first.  The last explicit occurrence of
    a key wins, then ``refNode`` is used as fallback.  Besides path provenance,
    ``field_source_nodes`` records the precise unit entry that supplied each
    effective explicit value.  This is required when the same unit is defined
    more than once in one physical file.
    """
    if source_layers is None:
        source_layers = [(node, "")]

    inherited: set[str] = set()
    field_sources: dict[str, str] = {}
    field_source_nodes: dict[str, CommentedMap] = {}
    flat: dict[str, Any] = {}

    def _merge(key: str, default=None):
        value = default
        path = ""
        owner = None
        for layer, source_path in source_layers:
            if key in layer and layer[key] is not None:
                value = layer[key]
                path = source_path
                owner = layer
        if value is None and template is not None and key in template:
            inherited.add(key)
            value = template[key]
            path = ""
            owner = None
        return value, path, owner

    # Identity and direct scalar references.  liveAlien is special: an explicit
    # YAML null is a meaningful override and must not be mistaken for omission.
    for key in ("type", "race", "rank", "armor",
                "civilianRecoveryType", "spawnedPersonName", "spawnedSoldier",
                "spawnUnit", "meleeWeapon", "psiWeapon"):
        flat[key], path, owner = _merge(key)
        if path:
            field_sources[key] = path
            if isinstance(owner, CommentedMap):
                field_source_nodes[key] = owner

    live_value = None
    live_path = ""
    live_owner = None
    live_found = False
    for layer, source_path in source_layers:
        if "liveAlien" in layer:
            raw = layer.get("liveAlien")
            live_value = "~" if raw is None else raw
            live_path = source_path
            live_owner = layer
            live_found = True
    if not live_found and template is not None and "liveAlien" in template:
        raw = template.get("liveAlien")
        live_value = "~" if raw is None else raw
        inherited.add("liveAlien")
    flat["liveAlien"] = live_value
    if live_path:
        field_sources["liveAlien"] = live_path
        if isinstance(live_owner, CommentedMap):
            field_source_nodes["liveAlien"] = live_owner

    # Stats.
    template_stats = (template or {}).get("stats", {}) or {}
    for key in ("tu", "stamina", "health", "bravery", "reactions",
                "firing", "throwing", "strength", "psiStrength", "psiSkill", "melee", "mana"):
        flat_key = f"stats.{key}"
        value = None
        path = ""
        owner = None
        for layer, source_path in source_layers:
            stats = layer.get("stats", {}) or {}
            if key in stats:
                value = stats[key]
                path = source_path
                owner = layer
        if value is None and key in template_stats:
            value = template_stats[key]
            inherited.add(flat_key)
            path = ""
            owner = None
        flat[flat_key] = value
        if path:
            field_sources[flat_key] = path
            if isinstance(owner, CommentedMap):
                field_source_nodes[flat_key] = owner

    # Scoring.
    for key in ("value", "moraleLossWhenKilled", "energyRecovery"):
        flat[key], path, owner = _merge(key)
        if path:
            field_sources[key] = path
            if isinstance(owner, CommentedMap):
                field_source_nodes[key] = owner

    # AI.
    for key in ("intelligence", "aggression", "berserkChance", "sniper", "spotter", "specab",
                "pickUpWeaponsMoreActively", "showFullNameInAlienInventory"):
        flat[key], path, owner = _merge(key)
        if path:
            field_sources[key] = path
            if isinstance(owner, CommentedMap):
                field_source_nodes[key] = owner

    # Boolean flags.
    for key in ("isLeeroyJenkins", "livingWeapon", "avoidsFire", "canPanic",
                "canBeMindControlled", "canSurrender", "autoSurrender", "capturable",
                "cosmetic", "ignoredByAI", "vip", "waitIfOutsideWeaponRange"):
        flat[key], path, owner = _merge(key)
        if path:
            field_sources[key] = path
            if isinstance(owner, CommentedMap):
                field_source_nodes[key] = owner

    # Geometry.
    for key in ("standHeight", "kneelHeight", "floatHeight"):
        flat[key], path, owner = _merge(key)
        if path:
            field_sources[key] = path
            if isinstance(owner, CommentedMap):
                field_source_nodes[key] = owner

    # YAML-string fields.
    for key in YAML_FIELDS:
        value = None
        path = ""
        owner = None
        for layer, source_path in source_layers:
            if key in layer:
                raw = layer[key]
                value = _node_to_yaml_str(raw) if raw is not None else ""
                path = source_path
                owner = layer
        if value is None and template is not None and key in template:
            raw = template[key]
            value = _node_to_yaml_str(raw) if raw is not None else ""
            if value:
                inherited.add(key)
            path = ""
            owner = None
        flat[key] = value if value is not None else ""
        if path:
            field_sources[key] = path
            if isinstance(owner, CommentedMap):
                field_source_nodes[key] = owner

    return flat, inherited, field_sources, field_source_nodes


# ── public API ─────────────────────────────────────────────────────────────────

def flatten_unit(node: dict, sources: list | None = None) -> dict:
    """Return a flat dict suitable for RowTableModel from a unit YAML node.

    sources: optional list of (node, FieldOrigin) tuples from UnitEntry.sources
             in load order (oldest first). When provided, fields are merged
             across all layers with last-value-wins, and row["_field_sources"]
             maps each flat key to the source file path it came from.
    """
    template = _resolve_refnode(node)

    source_layers: list[tuple] | None = None
    template_ids=set()
    if sources:
        source_layers=[]
        def append_layer(layer,path,seen):
            if id(layer) in seen:return
            seen=seen|{id(layer)};parent=_resolve_refnode(layer)
            if parent is not None:
                template_ids.add(id(parent));append_layer(parent,path,seen)
            source_layers.append((layer,path))
        for layer,origin in sources:
            append_layer(layer,origin.path,set())
            parent=_resolve_refnode(layer)
            if parent is not None:template=parent

    flat, inherited, field_sources, field_source_nodes = _flatten_from(
        node, None if sources else template, source_layers=source_layers)
    if sources:
        direct_ids={id(n) for n,_ in sources}
        inherited.update(key for key,owner in field_source_nodes.items()
                         if id(owner) in template_ids and id(owner) not in direct_ids)
    inherited_origins={key:(field_sources.get(key,''),field_source_nodes[key])
                       for key in inherited if key in field_source_nodes}
    # Keep inherited provenance distinct from explicit write destinations.
    # An edit must create a unit override, never mutate its parent template.
    for key in inherited:
        field_sources.pop(key,None);field_source_nodes.pop(key,None)

    row: dict[str, Any] = {"_ref": node}
    row.update(flat)

    row["_inherited_keys"] = inherited
    # dict[str, str]: key -> target file path
    row["_edited_keys"]    = {}
    # dict[str, str]: key -> source file path to delete from
    row["_deleted_keys"]   = {}
    row["_ref_template"]   = template
    row['_inherited_field_origins']=inherited_origins
    row["_field_sources"] = field_sources
    row["_field_source_nodes"] = field_source_nodes
    row["_original_field_sources"] = dict(field_sources)
    row["_original_field_source_nodes"] = dict(field_source_nodes)
    row["_original_inherited_keys"] = set(inherited)
    row["_preferred_targets"] = {}
    row["_source_placements"] = {}
    row["_source_only_keys"] = set()
    row["_source_committed_keys"] = set()
    row["_all_source_layers"] = [(o.path, n) for n, o in sources] if sources else []
    row["_all_source_nodes"] = {o.path: n for n, o in sources} if sources else {}

    # ── inline comments ───────────────────────────────────────────────────────
    if isinstance(node, CommentedMap):
        for ck, target in _COMMENT_TARGET.items():
            row[ck] = _get_inline_comment(node, target)
    else:
        for ck in _COMMENT_TARGET:
            row[ck] = ""

    return row


# Deterministic schema fallback used only when contextual placement has no evidence.
# Keys not in this list are appended at the end in their existing order.
# _comment.* pseudo-keys are excluded — they live as ruamel comment metadata,
# not as real YAML keys.
_CANONICAL_KEY_ORDER: list[str] = [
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
    "builtInWeapons", "builtInWeaponSets", "weightedBuiltInWeaponSets",
    "tags",
    "aggroSound", "moveSound", "deathSound", "berserkSound", "panicSound",
    "selectUnitSound", "startMovingSound", "selectWeaponSound", "annoyedSound",
]
_CANONICAL_KEY_INDEX: dict[str, int] = {k: i for i, k in enumerate(_CANONICAL_KEY_ORDER)}


def _reorder_node_keys(node: CommentedMap) -> None:
    """
    Reorder *node*'s keys in-place to match _CANONICAL_KEY_ORDER.
    Keys not in the canonical list are appended at the end, preserving their
    relative order.  ruamel comment metadata (ca) is preserved correctly
    because CommentedMap.move_to_end() is used rather than reconstruction.
    """
    if not isinstance(node, CommentedMap):
        return

    present = list(node.keys())

    # Sort present keys: canonical index first, then by original position for unknowns
    def _sort_key(k: str) -> tuple[int, int]:
        canonical = _CANONICAL_KEY_INDEX.get(k)
        if canonical is not None:
            return (0, canonical)
        return (1, present.index(k))

    ordered = sorted(present, key=_sort_key)

    for k in ordered:
        node.move_to_end(k)


def _canonical_insert_position(node: CommentedMap, key: str) -> int:
    """Return a position that inserts *key* without reordering existing keys."""
    rank = _CANONICAL_KEY_INDEX.get(key)
    if rank is None:
        return len(node)
    keys = list(node.keys())
    for pos, existing in enumerate(keys):
        existing_rank = _CANONICAL_KEY_INDEX.get(str(existing))
        if existing_rank is not None and existing_rank > rank:
            return pos
    return len(node)


def _placement_insert_position(node: CommentedMap, key: str, placement: dict | None,
                               *, fallback: int | None = None) -> int:
    """Resolve one staged key placement against the current physical mapping.

    Placements store stable neighbouring key names first and a projected numeric
    index only as a final fallback.  Existing keys may therefore be reordered
    without rebuilding the mapping or losing ruamel comment metadata.
    """
    keys = [str(existing) for existing in node.keys() if str(existing) != str(key)]
    if isinstance(placement, dict):
        before = str(placement.get("before_key") or "")
        after = str(placement.get("after_key") or "")
        if before and before in keys:
            return keys.index(before)
        if after and after in keys:
            return keys.index(after) + 1
        try:
            projected = int(placement.get("index"))
        except (TypeError, ValueError):
            projected = -1
        if projected >= 0:
            return max(0, min(projected, len(keys)))
    if fallback is not None:
        return max(0, min(int(fallback), len(keys)))
    return _canonical_insert_position(node, key)


def _take_leading_comment(node: CommentedMap, target_key: str):
    """Detach a standalone comment block immediately preceding *target_key*.

    ruamel stores a comment line before one mapping key on the previous key's
    comment slot.  Moving/inserting between those keys without transferring the
    token would silently associate that comment with the new key.  Inline
    comments remain attached to their own key and are deliberately not moved.
    """
    keys = [str(existing) for existing in node.keys()]
    try:
        index = keys.index(str(target_key))
    except ValueError:
        return None
    if index <= 0:
        return None
    previous = keys[index - 1]
    comment_data = node.ca.items.get(previous)
    token = comment_data[2] if comment_data and len(comment_data) > 2 else None
    if token is None:
        return None
    value = str(getattr(token, "value", ""))
    from ruamel.yaml.tokens import CommentToken
    from ruamel.yaml.error import CommentMark
    mark = getattr(token, "start_mark", None) or CommentMark(0)
    if value.startswith("\n"):
        comment_data[2] = None
        return token
    newline = value.find("\n")
    if newline < 0 or not value[newline + 1:]:
        return None
    # Preserve the first inline-comment line on the preceding key and detach
    # only the following standalone block that visually belongs to target_key.
    comment_data[2] = CommentToken(value[:newline + 1], mark, None)
    return CommentToken("\n" + value[newline + 1:], mark, None)


def _attach_leading_comment(node: CommentedMap, target_key: str, token) -> None:
    if token is None:
        return
    keys = [str(existing) for existing in node.keys()]
    try:
        index = keys.index(str(target_key))
    except ValueError:
        return
    if index <= 0:
        # Unit identity remains first, so this path is not expected for editable
        # unit fields. Leave the token untouched rather than fabricating file-level
        # comment metadata with uncertain ownership.
        return
    previous = keys[index - 1]
    comment_data = node.ca.items.setdefault(previous, [None, None, None, None])
    existing = comment_data[2]
    if existing is None:
        comment_data[2] = token
        return
    from ruamel.yaml.tokens import CommentToken
    from ruamel.yaml.error import CommentMark
    existing_value = str(getattr(existing, "value", ""))
    incoming_value = str(getattr(token, "value", ""))
    combined = existing_value.rstrip("\n") + incoming_value
    comment_data[2] = CommentToken(
        combined, getattr(existing, "start_mark", None) or CommentMark(0), None)


def _set_placed_value(node: CommentedMap, key: str, value: Any,
                      placement: dict | None = None) -> None:
    """Set or reorder one unit key according to staged placement metadata."""
    if not isinstance(node, CommentedMap):
        node[key] = value
        return
    if not placement:
        if key in node:
            node[key] = value
            return
        node.insert(_canonical_insert_position(node, key), key, value)
        return

    original_keys = [str(existing) for existing in node.keys()]
    original_next = ""
    if str(key) in original_keys:
        original_index = original_keys.index(str(key))
        if original_index + 1 < len(original_keys):
            original_next = original_keys[original_index + 1]

    # Capture standalone comments whose physical predecessor will change.
    attached_comments: dict[str, Any] = {}
    own_comment = _take_leading_comment(node, str(key)) if str(key) in original_keys else None
    if own_comment is not None:
        attached_comments[str(key)] = own_comment
    if original_next:
        following_comment = _take_leading_comment(node, original_next)
        if following_comment is not None:
            attached_comments[original_next] = following_comment

    keys_without_moving = [name for name in original_keys if name != str(key)]
    pos = _placement_insert_position(node, key, placement)
    before_key = keys_without_moving[pos] if pos < len(keys_without_moving) else ""
    if before_key and before_key not in attached_comments:
        displaced_comment = _take_leading_comment(node, before_key)
        if displaced_comment is not None:
            attached_comments[before_key] = displaced_comment

    node.insert(pos, key, value)
    for target_key, token in attached_comments.items():
        _attach_leading_comment(node, target_key, token)


def _set_canonical_value(node: CommentedMap, key: str, value: Any) -> None:
    """Set one key, canonically positioning only newly-created keys."""
    _set_placed_value(node, key, value, None)


def _set_placed_stat(stats: CommentedMap, stat_key: str, value: Any,
                     placement: dict | None = None) -> None:
    if placement:
        _set_placed_value(stats, stat_key, value, placement)
        return
    _set_canonical_stat(stats, stat_key, value)


def _set_canonical_stat(stats: CommentedMap, stat_key: str, value: Any) -> None:
    if stat_key in stats:
        stats[stat_key] = value
        return
    stat_order = ("tu", "stamina", "health", "bravery", "reactions",
                  "firing", "throwing", "strength", "psiStrength", "psiSkill",
                  "melee", "mana")
    rank = {key: index for index, key in enumerate(stat_order)}.get(stat_key)
    if rank is None:
        stats[stat_key] = value
        return
    keys = list(stats.keys())
    ranks = {key: index for index, key in enumerate(stat_order)}
    for pos, existing in enumerate(keys):
        existing_rank = ranks.get(str(existing))
        if existing_rank is not None and existing_rank > rank:
            stats.insert(pos, stat_key, value)
            return
    stats[stat_key] = value


def ensure_unit_target_entry(row: dict, target_path: str, doc: Any,
                             placement: dict | None = None) -> CommentedMap:
    """Return or create the exact unit entry selected for a source operation.

    ``placement`` may identify a repeated physical occurrence, a unit-sequence
    gap, or top/bottom placement for a newly-created ``units:`` section.
    Physical file creation remains outside this helper.
    """
    from ruamel.yaml.comments import CommentedSeq
    all_nodes = row.setdefault("_all_source_nodes", {})
    if not isinstance(doc, CommentedMap):
        raise ValueError(f"Target file is not a writable ruleset mapping: {target_path}")
    unit_type = str(row.get("type") or "").strip()
    if not unit_type:
        raise ValueError("Cannot create a target entry for a unit without type")

    raw_placement = dict(placement or {}) if isinstance(placement, dict) else {}
    entry_placement = raw_placement
    if (str(raw_placement.get("kind") or "") == "key"
            and isinstance(raw_placement.get("entry_placement"), dict)):
        # Key insertions into a not-yet-physical entry carry the containing
        # entry placement nested under entry_placement. UI-only entry options
        # (notably Blank row above entry) live on the active key placement, so
        # merge them into the entry placement before creating the unit node.
        entry_placement = dict(raw_placement.get("entry_placement") or {})
        for option_key in ("blank_row_above_entry", "existing_blank_above"):
            if option_key in raw_placement:
                entry_placement[option_key] = raw_placement.get(option_key)

    units = doc.get("units")
    if units is None:
        units = CommentedSeq()
        section_position = str((entry_placement or {}).get("section_position") or "bottom")
        if section_position == "top":
            doc.insert(0, "units", units)
        else:
            doc["units"] = units
    if not isinstance(units, (list, CommentedSeq)):
        raise ValueError(f"Target file has a non-list units section: {target_path}")

    matches = [node for node in units
               if isinstance(node, CommentedMap) and str(node.get("type") or "") == unit_type]
    if matches:
        requested = (placement or {}).get("unit_occurrence")
        if requested is None:
            node = matches[-1]
        else:
            try:
                occurrence = int(requested)
            except (TypeError, ValueError):
                occurrence = -1
            if not (0 <= occurrence < len(matches)):
                raise ValueError(
                    f"Selected occurrence {requested!r} is unavailable for {unit_type} in {target_path}")
            node = matches[occurrence]
        all_nodes[target_path] = node
        row.setdefault("_target_nodes", {})[(target_path, int(matches.index(node)))] = node
        layers = row.setdefault("_all_source_layers", [])
        if not any(path == target_path and existing is node for path, existing in layers):
            layers.append((target_path, node))
        return node

    node = CommentedMap()
    node["type"] = unit_type
    try:
        unit_index = int((entry_placement or {}).get("unit_index"))
    except (TypeError, ValueError):
        unit_index = len(units)
    unit_index = max(0, min(unit_index, len(units)))
    units.insert(unit_index, node)
    if (bool((entry_placement or {}).get("blank_row_above_entry"))
            and not bool((entry_placement or {}).get("existing_blank_above"))):
        # A blank line before a sequence item is represented as a ruamel
        # pre-item comment. This survives both round-trip dumping and the unit
        # splice path while leaving an already-present separator untouched.
        try:
            units.yaml_set_comment_before_after_key(unit_index, before="")
        except Exception:
            pass
    all_nodes[target_path] = node
    row.setdefault("_all_source_layers", []).append((target_path, node))
    row.setdefault("_created_target_entries", set()).add(target_path)
    return node


def fallback_value_for_key(row: dict, key: str, excluded_path: str = "",
                           excluded_node: Any = None) -> tuple[Any, str, str, Any]:
    """Resolve the effective value below one explicitly removed source layer.

    Returns ``(value, source_path, origin, source_node)``.  Exact node identity
    is used so repeated definitions of one unit in the same file remain
    distinguishable.
    """
    found = False
    value: Any = None
    source_path = ""
    source_node = None
    layers = row.get("_all_source_layers") or [
        (path, node) for path, node in (row.get("_all_source_nodes") or {}).items()
    ]
    for path, node in layers:
        if excluded_node is not None and node is excluded_node:
            continue
        if excluded_node is None and path == excluded_path:
            continue
        if not isinstance(node, (dict, CommentedMap)):
            continue
        if key.startswith("stats."):
            stat_key = key[6:]
            stats = node.get("stats") or {}
            if isinstance(stats, (dict, CommentedMap)) and stat_key in stats:
                value = stats[stat_key]
                source_path = path
                source_node = node
                found = True
        elif key.startswith("_comment."):
            target = _COMMENT_TARGET.get(key)
            if target:
                comment = _get_inline_comment(node, target)
                if comment:
                    value = comment
                    source_path = path
                    source_node = node
                    found = True
        elif key in node:
            raw = node.get(key)
            if key == "liveAlien" and raw is None:
                value = "~"
            else:
                value = _node_to_yaml_str(raw) if key in YAML_FIELDS else raw
            source_path = path
            source_node = node
            found = True
    if found:
        return value, source_path, "explicit", source_node

    template = row.get("_ref_template")
    if isinstance(template, (dict, CommentedMap)):
        if key.startswith("stats."):
            stat_key = key[6:]
            stats = template.get("stats") or {}
            if isinstance(stats, (dict, CommentedMap)) and stat_key in stats:
                return stats[stat_key], "", "inherited", None
        elif key.startswith("_comment."):
            target = _COMMENT_TARGET.get(key)
            if target:
                comment = _get_inline_comment(template, target)
                if comment:
                    return comment, "", "inherited", None
        elif key in template:
            raw = template.get(key)
            if key == "liveAlien" and raw is None:
                return "~", "", "inherited", None
            return (_node_to_yaml_str(raw) if key in YAML_FIELDS else raw), "", "inherited", None

    candidates = row.get("_engine_default_candidates") or {}
    if key in candidates:
        origins = row.get("_engine_default_candidate_origins") or {}
        return candidates[key], "", str(origins.get(key) or "engine_default"), None
    return "", "", "missing", None


def expand_unit(row: dict, writable_paths: set[str] | None = None) -> None:
    """Write pending edits/deletions to their exact explicitly selected nodes.

    ``writable_paths`` is retained for API compatibility but no longer performs
    silent redirection.  Source targeting remains authoritative in v1.0.1; missing
    or invalid targets must be rejected by save preflight instead of falling
    back to the unit's current source.
    """
    edited: dict[str, str] = row.get("_edited_keys", {})
    deleted: dict[str, str] = row.get("_deleted_keys", {})
    all_nodes: dict = row.get("_all_source_nodes", {})
    default_node = row.get("_ref")

    if default_node is None or (not edited and not deleted):
        return

    original_sources = row.get("_original_field_sources") or {}
    original_source_nodes = row.get("_original_field_source_nodes") or {}
    placements = row.get("_source_placements") or {}

    def _get_node(path: str, key: str = "", *, original: bool = False):
        if not path:
            raise ValueError("unresolved source target")
        original_path = str(original_sources.get(key) or "") if key else ""
        original_node = original_source_nodes.get(key) if key else None
        if original and isinstance(original_node, CommentedMap):
            return original_node
        placement = (row.get("_source_placements") or {}).get(key) or {}
        occurrence = placement.get("unit_occurrence") if isinstance(placement, dict) else None
        if occurrence is not None:
            node = (row.get("_target_nodes") or {}).get((path, int(occurrence)))
            if isinstance(node, CommentedMap):
                return node
        if key and path == original_path and isinstance(original_node, CommentedMap):
            return original_node
        node = all_nodes.get(path)
        if not isinstance(node, CommentedMap):
            raise ValueError(f"target unit entry is unavailable: {path}")
        return node

    # Deletions are always routed to the exact original source entry.
    for key, src_path in list(deleted.items()):
        node = _get_node(src_path, key, original=True)
        if key.startswith("stats."):
            stat_key = key[6:]
            stats = node.get("stats")
            if isinstance(stats, (dict, CommentedMap)) and stat_key in stats:
                del stats[stat_key]
                if not stats:
                    node.pop("stats", None)
        elif key.startswith("_comment."):
            target = _COMMENT_TARGET.get(key)
            if target is not None:
                _set_inline_comment(node, target, "")
        else:
            node.pop(key, None)

    node_groups: dict[tuple[str, int], tuple[CommentedMap, list[str]]] = {}
    for key, target_path in edited.items():
        if not target_path:
            raise ValueError(f"unresolved source target for {key}")
        node = _get_node(target_path, key)
        group_key = (target_path, id(node))
        if group_key not in node_groups:
            node_groups[group_key] = (node, [])
        node_groups[group_key][1].append(key)

    for (_target_path, _node_id), (node, keys) in node_groups.items():
        stats_keys = [key for key in keys if key.startswith("stats.")]
        comment_keys = [key for key in keys if key.startswith("_comment.")]
        other_keys = [key for key in keys
                      if not key.startswith("stats.") and not key.startswith("_comment.")]

        if stats_keys:
            stats = node.get("stats")
            if not isinstance(stats, CommentedMap):
                stats = CommentedMap(stats or {})
                first_stat_placement = dict(placements.get(stats_keys[0]) or {})
                stats_placement = (placements.get("stats")
                                   or first_stat_placement.get("container_placement"))
                _set_placed_value(node, "stats", stats, stats_placement)
            stat_rank = {name: index for index, name in enumerate(
                ("tu", "stamina", "health", "bravery", "reactions", "firing",
                 "throwing", "strength", "psiStrength", "psiSkill", "melee", "mana"))}
            for key in sorted(stats_keys, key=lambda item: stat_rank.get(item[6:], 9999)):
                value = row.get(key)
                from ruamel.yaml.scalarstring import ScalarString
                if value is not None and (value != "" or isinstance(value,ScalarString)):
                    _set_placed_stat(stats, key[6:], value, placements.get(key))

        for key in sorted(other_keys, key=lambda item: _CANONICAL_KEY_INDEX.get(item, 9999)):
            value = row.get(key)
            if value is None:
                continue
            if key in YAML_FIELDS:
                raw_text = str(value).strip() if value != "" else None
                if raw_text is None:
                    node.pop(key, None)
                else:
                    _set_placed_value(node, key, _yaml_str_to_value(raw_text), placements.get(key))
            elif key == "liveAlien" and value == "~":
                _set_placed_value(node, key, None, placements.get(key))
            else:
                _set_placed_value(node, key, value, placements.get(key))

        for comment_key in comment_keys:
            target = _COMMENT_TARGET.get(comment_key)
            if target is not None:
                _set_inline_comment(node, target, row.get(comment_key) or "")
