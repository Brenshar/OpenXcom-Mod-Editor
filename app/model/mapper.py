"""Legacy item flatten/expand helpers used by sheet_view.py only.

The active units editor uses units_mapper.py.
"""

ITEM_MAPPER_PATCH_VERSION = "v53_legacy_label"

def flatten_item(node: dict) -> dict:
    acc = node.get("accuracy", {}) or {}
    return {
        "type": node.get("type", ""),
        "name": node.get("name", ""),
        "weight": node.get("weight", 0),
        "costBuy": node.get("costBuy", 0),
        "accuracy.auto": acc.get("auto", None),
        "accuracy.snap": acc.get("snap", None),
        "accuracy.aimed": acc.get("aimed", None),
        "compatibleAmmo": ",".join(node.get("compatibleAmmo", []) or []),
        "_ref": node,  # keep original YAML node for round-trip edits
    }

def expand_item(row: dict):
    node = row["_ref"]
    # Scalars
    for k in ("type", "name", "weight", "costBuy"):
        if k in row and row[k] is not None:
            node[k] = row[k]
    # Nested accuracy
    if any(row.get(f"accuracy.{k}") is not None for k in ("auto","snap","aimed")):
        acc = node.setdefault("accuracy", {})
        if row.get("accuracy.auto") is not None: acc["auto"] = int(row["accuracy.auto"])
        if row.get("accuracy.snap") is not None: acc["snap"] = int(row["accuracy.snap"])
        if row.get("accuracy.aimed") is not None: acc["aimed"] = int(row["accuracy.aimed"])
    # Arrays
    if "compatibleAmmo" in row:
        node["compatibleAmmo"] = [s.strip() for s in (row["compatibleAmmo"] or "").split(",") if s.strip()]
