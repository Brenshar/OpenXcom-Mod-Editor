from dataclasses import dataclass
from typing import Any

UNITS_INDEX_PROVENANCE_VERSION = "v66_provenance_only_preexisting_source"

@dataclass
class FieldOrigin:
    path: str
    mod_id: str
    mod_name: str
    order: int

@dataclass
class UnitEntry:
    id: str
    node: Any           # ruamel CommentedMap (effective/last override node)
    origins: dict[str, FieldOrigin]  # per-field provenance
    sources: list[tuple[Any, FieldOrigin]]  # all source nodes in order

def build_units_index(loaded_files):
    # Gather all units oldest-to-newest so later/child mod entries override
    # earlier/master entries.  ModInfo.order is highest for master/base mods
    # and 0 for the selected child mod, so descending order is the effective
    # ruleset load order.
    by_id: dict[str, UnitEntry] = {}
    for lf in sorted(loaded_files, key=lambda x: getattr(x, "order", 0), reverse=True):
        units = lf.doc.get("units", [])
        if not isinstance(units, list):
            continue
        for u in units:
            uid = u.get("type") or u.get("id")
            if not uid:
                continue
            origin = FieldOrigin(lf.path, lf.mod_id, lf.mod_name, lf.order)
            if uid not in by_id:
                by_id[uid] = UnitEntry(id=uid, node=u, origins={}, sources=[(u, origin)])
                # Seed origins for top-level scalar fields
                for k, v in u.items():
                    if isinstance(v, (str, int, float, bool)) or v is None:
                        by_id[uid].origins[k] = origin
            else:
                # Overlay: record source and update node reference to latest
                by_id[uid].sources.append((u, origin))
                # Update scalar-field origins to latest where present
                for k, v in u.items():
                    if isinstance(v, (str, int, float, bool)) or v is None:
                        by_id[uid].origins[k] = origin
                by_id[uid].node = u  # latest wins for editing
    return by_id
