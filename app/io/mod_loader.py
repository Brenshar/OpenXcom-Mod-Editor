from pathlib import Path
from dataclasses import dataclass, replace
import os
from ruamel.yaml import YAML

yaml = YAML()
yaml.preserve_quotes = True
yaml.width = 4096

MOD_LOADER_PATCH_VERSION = "1.20.1_recursive_rule_discovery"

@dataclass
class ModInfo:
    id: str
    name: str
    root: Path
    order: int

def read_metadata(mod_root: Path) -> dict:
    md = mod_root / "metadata.yml"
    if not md.exists():
        return {}
    with md.open("r", encoding="utf-8") as f:
        return yaml.load(f) or {}

def mod_info_from_root(mod_root: Path, order: int = 0) -> ModInfo:
    """Return a ModInfo for a mod folder without following dependencies."""
    root = Path(mod_root)
    md = read_metadata(root)
    mod_id = md.get("id", root.name)
    name = md.get("name", mod_id)
    return ModInfo(id=str(mod_id), name=str(name), root=root, order=int(order))

def renumber_mod_chain(mods: list[ModInfo]) -> list[ModInfo]:
    """Return *mods* with OpenXcom/editor load-order numbers reset.

    The list order is oldest/base first and selected child/sub-mod last.
    Existing editor indexes expect larger order values for older/base mods
    and 0 for the selected child mod, so preserve that convention after
    manual dependency insertion/removal.
    """
    out: list[ModInfo] = []
    total = len(mods)
    for i, mod in enumerate(mods):
        out.append(replace(mod, order=total - 1 - i))
    return out

def resolve_mod_chain(start_root: Path) -> list[ModInfo]:
    chain = []
    seen = set()
    cur = start_root
    idx = 0
    while True:
        if cur in seen:
            break
        seen.add(cur)
        chain.append(mod_info_from_root(cur, idx))
        md = read_metadata(cur)
        master = md.get("master")
        if not master:
            break
        parent = cur.parent / str(master)
        if not parent.exists():
            break
        cur = parent
        idx += 1
    return renumber_mod_chain(list(reversed(chain)))

def collect_rules(mods: list[ModInfo]) -> list[tuple[Path, ModInfo]]:
    """Discover each mod's rules once, in OXCE's effective load order.

    OXCE accepts case-insensitive .rul extensions anywhere below a mod root
    and loads them in descending, case-sensitive full-path order. Preserve
    the caller's base-to-child mod order. Existing editor-only Ruleset YAML
    and Language locale support retain their previous ordering after rules.
    Discovery happens on project load/revert; source panels reuse the loaded
    registry rather than walking the filesystem again.
    """
    out = []
    for m in mods:
        root = Path(m.root)
        rules, editor_yaml, locale_yml, locale_yaml = [], [], [], []
        # os.walk enumerates names without statting/reading every image or
        # other resource file. Do not follow directory links into cycles.
        for directory, _subdirs, filenames in os.walk(root, followlinks=False):
            directory = Path(directory)
            relative = directory.relative_to(root)
            top = relative.parts[0].casefold() if relative.parts else ""
            for name in filenames:
                suffix = Path(name).suffix.casefold()
                if suffix == ".rul":
                    rules.append(directory / name)
                elif suffix == ".yaml" and top == "ruleset":
                    editor_yaml.append(directory / name)
                elif top == "language" and suffix in (".yml", ".yaml"):
                    (locale_yml if suffix == ".yml" else locale_yaml).append(directory / name)
        # C++ std::string path comparison is bytewise, not a WindowsPath
        # comparison (which would fold case and change override precedence).
        rules.sort(key=lambda p: p.as_posix().encode("utf-8"), reverse=True)
        for paths in (rules, sorted(editor_yaml), sorted(locale_yml), sorted(locale_yaml)):
            out.extend((p, m) for p in paths)
    return out
