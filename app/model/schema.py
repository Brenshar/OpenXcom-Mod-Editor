from dataclasses import dataclass

SCHEMA_PATCH_VERSION = '1.21.0'

# Width categories
W_STR         = 80   # compact default for ordinary string/ID columns
W_NUMERIC_STR = 40   # numeric-reference strings such as sound IDs
W_BOOL        = 13   # compact T/F display width
W_INT         = 13   # 0-9 width; wider values are autosized by UnitsView

# editor hints
ED_YAML    = "yaml"      # complex field — opens raw-YAML dialog on double-click
ED_COMMENT = "comment"  # ruamel inline-comment round-trip

@dataclass(frozen=True)
class Column:
    key: str
    title: str
    typ: type                  # int / float / str / bool
    required: bool = False
    editor: str | None = None  # ED_YAML | ED_COMMENT | None
    enum: list[str] | None = None
    default_visible: bool = True
    default_width: int = W_STR

# ── items sheet ────────────────────────────────────────────────────────────────
ITEM_COLUMNS = [
    Column("type",              "ID",             str, required=True),
    Column("name",              "Name",           str, required=True),
    Column("weight",            "Weight",         int),
    Column("costBuy",           "Buy Cost",       int),
    Column("accuracy.auto",     "Acc Auto",       int),
    Column("accuracy.snap",     "Acc Snap",       int),
    Column("accuracy.aimed",    "Acc Aimed",      int),
    Column("compatibleAmmo",    "Compatible Ammo",str),
]

# ── units sheet ────────────────────────────────────────────────────────────────
# Columns are listed in their intended display order.
# default_visible=False columns are hidden by default but inserted at their
# logical position so toggling them on places them next to their neighbours.
UNIT_COLUMNS: list["Column"] = [
    # ── identity ──────────────────────────────────────────────────────────────
    Column("type",                       "Unit ID",        str,  default_visible=True,  default_width=W_STR),
    Column("_comment.type",              "# type",         str,  default_visible=False, default_width=W_STR, editor=ED_COMMENT),
    Column("race",                       "Race",           str,  default_visible=False, default_width=W_STR),
    Column("_comment.race",              "# race",         str,  default_visible=False, default_width=W_STR, editor=ED_COMMENT),
    Column("rank",                       "Rank",           str,  default_visible=False, default_width=W_STR),
    Column("_comment.rank",              "# rank",         str,  default_visible=False, default_width=W_STR, editor=ED_COMMENT),
    Column("armor",                      "Armor ID",       str,  default_visible=True,  default_width=W_STR),
    # ── identity extras (default-off) ─────────────────────────────────────────
    Column("liveAlien",                  "Live Alien",     str,  default_visible=False, default_width=W_STR),
    Column("civilianRecoveryType",       "Civ Recovery",   str,  default_visible=False, default_width=W_STR),
    Column("spawnedPersonName",          "Spawn Name",     str,  default_visible=False, default_width=W_STR),
    Column("spawnedSoldier",             "Spawned Soldier",str,  default_visible=False, default_width=W_STR),
    # ── stats ─────────────────────────────────────────────────────────────────
    Column("stats.tu",                   "TU",             int,  default_visible=True,  default_width=W_INT),
    Column("stats.stamina",              "Stamina",        int,  default_visible=True,  default_width=W_INT),
    Column("stats.health",               "Health",         int,  default_visible=True,  default_width=W_INT),
    Column("stats.bravery",              "Bravery",        int,  default_visible=True,  default_width=W_INT),
    Column("stats.reactions",            "Reactions",      int,  default_visible=True,  default_width=W_INT),
    Column("stats.firing",               "Firing",         int,  default_visible=True,  default_width=W_INT),
    Column("stats.throwing",             "Throwing",       int,  default_visible=True,  default_width=W_INT),
    Column("stats.strength",             "Strength",       int,  default_visible=True,  default_width=W_INT),
    Column("stats.psiStrength",          "Psi Str",        int,  default_visible=True,  default_width=W_INT),
    Column("stats.psiSkill",             "Psi Skill",      int,  default_visible=True,  default_width=W_INT),
    Column("stats.melee",                "Melee",          int,  default_visible=True,  default_width=W_INT),
    Column("stats.mana",                 "Mana",           int,  default_visible=True,  default_width=W_INT),
    # ── geometry (default-off, near stats) ────────────────────────────────────
    Column("standHeight",                "Stand H",        int,  default_visible=False, default_width=W_INT),
    Column("kneelHeight",                "Kneel H",        int,  default_visible=False, default_width=W_INT),
    Column("floatHeight",                "Float H",        int,  default_visible=False, default_width=W_INT),
    # ── scoring ───────────────────────────────────────────────────────────────
    Column("value",                      "Value",          int,  default_visible=False, default_width=W_INT),
    Column("moraleLossWhenKilled",       "Morale Loss",    int,  default_visible=False, default_width=W_INT),
    Column("energyRecovery",             "Energy Rec",     int,  default_visible=False, default_width=W_INT),
    # ── AI ────────────────────────────────────────────────────────────────────
    Column("intelligence",               "Intel",          int,  default_visible=False, default_width=W_INT),
    Column("aggression",                 "Aggr",           int,  default_visible=False, default_width=W_INT),
    Column("berserkChance",              "Berserk%",       int,  default_visible=False, default_width=W_INT),
    Column("sniper",                     "Sniper",         int,  default_visible=False, default_width=W_INT),
    Column("spotter",                    "Spotter",        int,  default_visible=False, default_width=W_INT),
    Column("specab",                     "Specab",         int,  default_visible=False, default_width=W_INT),
    Column("isLeeroyJenkins",            "Leeroy",         bool, default_visible=False, default_width=W_BOOL),
    Column("livingWeapon",               "LivingWpn",      bool, default_visible=False, default_width=W_BOOL),
        # ── AI extras (default-off) ───────────────────────────────────────────────
    Column("showFullNameInAlienInventory","ShowFullName",   int,  default_visible=False, default_width=W_INT),
    Column("pickUpWeaponsMoreActively", "PickUp Wpns",    int,  default_visible=False, default_width=W_INT),
    # ── bool flags (default-off) ──────────────────────────────────────────────
    Column("avoidsFire",                 "AvoidFire",      bool, default_visible=False, default_width=W_BOOL),
    Column("canPanic",                   "CanPanic",       bool, default_visible=False, default_width=W_BOOL),
    Column("canBeMindControlled",        "CanMC",          bool, default_visible=False, default_width=W_BOOL),
    Column("canSurrender",               "CanSurr",        bool, default_visible=False, default_width=W_BOOL),
    Column("autoSurrender",              "AutoSurr",       bool, default_visible=False, default_width=W_BOOL),
    Column("capturable",                 "Capturable",     bool, default_visible=False, default_width=W_BOOL),
    Column("cosmetic",                   "Cosmetic",       bool, default_visible=False, default_width=W_BOOL),
    Column("ignoredByAI",                "IgnoredAI",      bool, default_visible=False, default_width=W_BOOL),
    Column("vip",                        "VIP",            bool, default_visible=False, default_width=W_BOOL),
    Column("waitIfOutsideWeaponRange",   "WaitOOR",        bool, default_visible=False, default_width=W_BOOL),
    # ── spawn / built-in weapons ──────────────────────────────────────────────
    Column("spawnUnit",                  "Spawn Unit",     str,  default_visible=False, default_width=W_STR),
    Column("meleeWeapon",                "Melee Wpn",      str,  default_visible=False, default_width=W_STR),
    Column("psiWeapon",                  "Psi Wpn",        str,  default_visible=False, default_width=W_STR),
    Column("builtInWeapons",             "BuiltIn Wpns",   str,  default_visible=False, default_width=W_STR, editor=ED_YAML),
    Column("builtInWeaponSets",          "BuiltIn Sets",   str,  default_visible=False, default_width=W_STR, editor=ED_YAML),
    Column("weightedBuiltInWeaponSets",  "Weighted Sets",  str,  default_visible=False, default_width=W_STR, editor=ED_YAML),
    Column("tags",                       "Tags",           str,  default_visible=False, default_width=W_STR, editor=ED_YAML),
    # ── sound fields (default-off) ────────────────────────────────────────────
    Column("aggroSound",                 "Aggro Snd",      str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
    Column("moveSound",                  "Move Snd",       str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
    Column("deathSound",                 "Death Snd",      str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
    Column("berserkSound",               "Berserk Snd",    str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
    Column("panicSound",                 "Panic Snd",      str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
    Column("selectUnitSound",            "Select Snd",     str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
    Column("startMovingSound",           "StartMov Snd",   str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
    Column("selectWeaponSound",          "SelWpn Snd",     str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
    Column("annoyedSound",               "Annoyed Snd",    str,  default_visible=False, default_width=W_NUMERIC_STR, editor=ED_YAML),
]

# Quick lookup: key -> Column
UNIT_COLUMN_BY_KEY: dict[str, Column] = {c.key: c for c in UNIT_COLUMNS}

# Keys that use the YAML dialog
YAML_EDITOR_KEYS: set[str] = {c.key for c in UNIT_COLUMNS if c.editor == ED_YAML}

# Keys that are inline ruamel comments
COMMENT_KEYS: set[str] = {c.key for c in UNIT_COLUMNS if c.editor == ED_COMMENT}

# Keys that are integers (for autosize logic)
INT_KEYS: set[str] = {c.key for c in UNIT_COLUMNS if c.typ is int}

# Named visibility groups. Synthetic view-only keys use a leading underscore
# internally but are displayed with normal user-facing headers.
UNIT_COLUMN_GROUPS: dict[str, tuple[str, ...]] = {
    "Default": (
        "_row_num", "type", "armor",
        "stats.tu", "stats.stamina", "stats.health", "stats.bravery",
        "stats.reactions", "stats.firing", "stats.throwing", "stats.strength",
        "stats.psiStrength", "stats.psiSkill", "stats.melee", "stats.mana",
    ),
    "Extended": (
        "_source_file", "_refNode", "race", "rank", "energyRecovery",
        "value", "specab", "spawnUnit",
    ),
    "Weapons": (
        "livingWeapon", "meleeWeapon", "psiWeapon", "builtInWeaponSets",
        "builtInWeapons", "weightedBuiltInWeaponSets",
    ),
    "AI": (
        "spotter", "sniper", "aggression", "intelligence", "isLeeroyJenkins",
        "berserkChance", "moraleLossWhenKilled", "canPanic",
        "canBeMindControlled", "waitIfOutsideWeaponRange",
        "pickUpWeaponsMoreActively", "avoidsFire", "canSurrender",
        "autoSurrender", "ignoredByAI",
    ),
    "Geo": (
        "vip", "civilianRecoveryType", "spawnedPersonName", "spawnedSoldier",
        "liveAlien", "capturable",
    ),
    "Visual": (
        "standHeight", "kneelHeight", "floatHeight", "cosmetic", "deathSound",
        "selectUnitSound", "startMovingSound", "selectWeaponSound", "annoyedSound",
        "panicSound", "berserkSound", "aggroSound", "moveSound",
        "showFullNameInAlienInventory",
    ),
}

UNIT_COLUMN_GROUP_BY_KEY: dict[str, str] = {
    key: group_name
    for group_name, keys in UNIT_COLUMN_GROUPS.items()
    for key in keys
}

# Initial/restore-default visibility is the requested Default group.
DEFAULT_VISIBLE_KEYS: set[str] = set(UNIT_COLUMN_GROUPS["Default"]) | {'_label'}
