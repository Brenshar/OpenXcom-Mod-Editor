"""Read-only vanilla OpenXcom/X-COM UFO Defense visual metadata.

This module deliberately stores *ruleset-style metadata*, not image paths.
The cosmetics resolver uses these values only when the loaded mod chain does
not define the same item id.  Final image paths still resolve through the
currently loaded mod chain's extraSprites overrides, e.g. FLOOROB.PCK[60].

Scope of this first table:
- UFO Defense / xcom1 item bigSprite and floorSprite relationships that are
  documented by the vanilla BIGOBS.PCK and FLOOROB.PCK index tables.
- A small alias set for corpse ids used both with and without STR_ in mods.

Intentionally not completed yet:
- handSprite values are recorded as HANDOB rows below for audit/reference, but
  are not injected into item entries until the resolver's expected field
  semantics are confirmed for row-vs-first-frame indexing.
- armors/units/weaponSets are placeholders for the next expansion stage.
"""

from __future__ import annotations

from typing import Any, Iterable

VANILLA_XCOM1_VISUALS_VERSION = "v01_item_big_floor"

# Source notes for maintainers:
# - BIGOBS.PCK page: vanilla inventory/UFOpaedia big-object index 0..56.
# - FLOOROB.PCK page: vanilla dropped-object index 0..72.
# - OpenXcom Ruleset Reference: item bigSprite/floorSprite are sprite IDs into
#   BIGOBS.PCK and FLOOROB.PCK respectively.

# Entries use canonical ids as keys.  The optional "aliases" tuple is expanded
# by iter_vanilla_xcom1_item_visuals() so callers do not need to duplicate data.
VANILLA_XCOM1_ITEM_VISUALS: dict[str, dict[str, Any]] = {
    # Weapons and carried/dropped items.  floorSprite values come from
    # FLOOROB.PCK; bigSprite values come from BIGOBS.PCK when a vanilla big
    # object exists for the same item.
    "STR_LASER_RIFLE": {"floorSprite": 0, "bigSprite": 0},
    "STR_RIFLE": {"floorSprite": 1, "bigSprite": 1},
    "STR_RIFLE_CLIP": {"floorSprite": 2, "bigSprite": 2},
    "STR_PISTOL": {"floorSprite": 3, "bigSprite": 3},
    "STR_PISTOL_CLIP": {"floorSprite": 4, "bigSprite": 4},
    "STR_LASER_PISTOL": {"floorSprite": 5, "bigSprite": 5},
    "STR_HEAVY_LASER": {"floorSprite": 6, "bigSprite": 6},
    "STR_AUTO_CANNON": {"floorSprite": 7, "bigSprite": 7},
    "STR_AC_AP_AMMO": {"floorSprite": 8, "bigSprite": 8},
    "STR_AC_HE_AMMO": {"floorSprite": 9, "bigSprite": 9},
    "STR_AC_I_AMMO": {"floorSprite": 10, "bigSprite": 10},
    "STR_HEAVY_CANNON": {"floorSprite": 11, "bigSprite": 11},
    "STR_HC_AP_AMMO": {"floorSprite": 12, "bigSprite": 12},
    "STR_HC_HE_AMMO": {"floorSprite": 13, "bigSprite": 13},
    "STR_HC_I_AMMO": {"floorSprite": 14, "bigSprite": 14},
    "STR_ROCKET_LAUNCHER": {"floorSprite": 15, "bigSprite": 15},
    "STR_SMALL_ROCKET": {"floorSprite": 16, "bigSprite": 16},
    "STR_LARGE_ROCKET": {"floorSprite": 17, "bigSprite": 17},
    "STR_INCENDIARY_ROCKET": {"floorSprite": 18, "bigSprite": 18},
    "STR_GRENADE": {"floorSprite": 19, "bigSprite": 19},
    "STR_SMOKE_GRENADE": {"floorSprite": 20, "bigSprite": 20},
    "STR_PROXIMITY_GRENADE": {"floorSprite": 21, "bigSprite": 21},
    "STR_HIGH_EXPLOSIVE": {"floorSprite": 22, "bigSprite": 22},
    "STR_MOTION_SCANNER": {"floorSprite": 23, "bigSprite": 23},
    "STR_MEDI_KIT": {"floorSprite": 24, "bigSprite": 24},
    "STR_STUN_ROD": {"floorSprite": 26, "bigSprite": 26},
    "STR_MIND_PROBE": {"floorSprite": 28, "bigSprite": 29},
    "STR_HEAVY_PLASMA": {"floorSprite": 29, "bigSprite": 30},
    "STR_PLASMA_RIFLE": {"floorSprite": 30, "bigSprite": 31},
    "STR_PLASMA_PISTOL": {"floorSprite": 31, "bigSprite": 32},
    "STR_PSI_AMP": {"floorSprite": 32, "bigSprite": 33},
    # FLOOROB uses one image for all plasma clips; BIGOBS has separate images.
    "STR_HEAVY_PLASMA_CLIP": {"floorSprite": 33, "bigSprite": 25},
    "STR_PLASMA_RIFLE_CLIP": {"floorSprite": 33, "bigSprite": 41},
    "STR_PLASMA_PISTOL_CLIP": {"floorSprite": 33, "bigSprite": 34},
    "STR_BLASTER_LAUNCHER": {"floorSprite": 34, "bigSprite": 35},
    "STR_BLASTER_BOMB": {"floorSprite": 35, "bigSprite": 36},
    "STR_SMALL_LAUNCHER": {"floorSprite": 36, "bigSprite": 37},
    # FLOOROB shares the Stun Bomb/Elerium slot; BIGOBS has separate entries.
    "STR_STUN_BOMB": {"floorSprite": 37, "bigSprite": 38},
    "STR_ELERIUM_115": {"floorSprite": 37, "bigSprite": 56},
    "STR_ALIEN_GRENADE": {"floorSprite": 38, "bigSprite": 39},
    "STR_ELECTRO_FLARE": {"floorSprite": 72, "bigSprite": 55},

    # 1x1 corpse floor/big object relationships.
    "STR_CORPSE": {"floorSprite": 39, "bigSprite": 45},
    "STR_CORPSE_ARMOR": {"floorSprite": 40, "bigSprite": 28},
    "STR_CORPSE_SUIT": {"floorSprite": 41, "bigSprite": 44},
    "SECTOID_CORPSE": {"floorSprite": 42, "bigSprite": 46, "aliases": ("STR_SECTOID_CORPSE",)},
    "CELATID_CORPSE": {"floorSprite": 43, "bigSprite": 47, "aliases": ("STR_CELATID_CORPSE",)},
    "MUTON_CORPSE": {"floorSprite": 44, "bigSprite": 48, "aliases": ("STR_MUTON_CORPSE",)},
    "ETHEREAL_CORPSE": {"floorSprite": 45, "bigSprite": 49, "aliases": ("STR_ETHEREAL_CORPSE",)},
    "SNAKEMAN_CORPSE": {"floorSprite": 46, "bigSprite": 50, "aliases": ("STR_SNAKEMAN_CORPSE",)},
    "SILACOID_CORPSE": {"floorSprite": 47, "bigSprite": 51, "aliases": ("STR_SILACOID_CORPSE",)},
    "FLOATER_CORPSE": {"floorSprite": 48, "bigSprite": 52, "aliases": ("STR_FLOATER_CORPSE",)},
    "CHRYSSALID_CORPSE": {"floorSprite": 49, "bigSprite": 53, "aliases": ("STR_CHRYSSALID_CORPSE",)},
    "MALE_CIVILIAN_CORPSE": {"floorSprite": 50, "aliases": ("STR_MALE_CIVILIAN_CORPSE",)},
    "FEMALE_CIVILIAN_CORPSE": {"floorSprite": 51, "aliases": ("STR_FEMALE_CIVILIAN_CORPSE",)},

    # 2x2/vehicle corpse pieces.  These generally only need FLOOROB.PCK for
    # the editor's 2x2 composite floor-object preview.
    "REAPER_CORPSE_1": {"floorSprite": 52, "aliases": ("STR_REAPER_CORPSE_1",)},
    "REAPER_CORPSE_4": {"floorSprite": 53, "aliases": ("STR_REAPER_CORPSE_4",)},
    "REAPER_CORPSE_3": {"floorSprite": 54, "aliases": ("STR_REAPER_CORPSE_3",)},
    "REAPER_CORPSE_2": {"floorSprite": 55, "aliases": ("STR_REAPER_CORPSE_2",)},
    "CYBERDISC_CORPSE_1": {"floorSprite": 56, "aliases": ("STR_CYBERDISC_CORPSE_1",)},
    "CYBERDISC_CORPSE_2": {"floorSprite": 57, "aliases": ("STR_CYBERDISC_CORPSE_2",)},
    "CYBERDISC_CORPSE_3": {"floorSprite": 58, "aliases": ("STR_CYBERDISC_CORPSE_3",)},
    "CYBERDISC_CORPSE_4": {"floorSprite": 59, "aliases": ("STR_CYBERDISC_CORPSE_4",)},
    "SECTOPOD_CORPSE_1": {"floorSprite": 60, "aliases": ("STR_SECTOPOD_CORPSE_1",)},
    "SECTOPOD_CORPSE_2": {"floorSprite": 61, "aliases": ("STR_SECTOPOD_CORPSE_2",)},
    "SECTOPOD_CORPSE_3": {"floorSprite": 62, "aliases": ("STR_SECTOPOD_CORPSE_3",)},
    "SECTOPOD_CORPSE_4": {"floorSprite": 63, "aliases": ("STR_SECTOPOD_CORPSE_4",)},
    "HOVERTANK_CORPSE_1": {"floorSprite": 64, "aliases": ("STR_HOVERTANK_CORPSE_1",)},
    "HOVERTANK_CORPSE_2": {"floorSprite": 65, "aliases": ("STR_HOVERTANK_CORPSE_2",)},
    "HOVERTANK_CORPSE_3": {"floorSprite": 66, "aliases": ("STR_HOVERTANK_CORPSE_3",)},
    "HOVERTANK_CORPSE_4": {"floorSprite": 67, "aliases": ("STR_HOVERTANK_CORPSE_4",)},
    "TANK_CORPSE_1": {"floorSprite": 68, "aliases": ("STR_TANK_CORPSE_1",)},
    "TANK_CORPSE_2": {"floorSprite": 69, "aliases": ("STR_TANK_CORPSE_2",)},
    "TANK_CORPSE_3": {"floorSprite": 70, "aliases": ("STR_TANK_CORPSE_3",)},
    "TANK_CORPSE_4": {"floorSprite": 71, "aliases": ("STR_TANK_CORPSE_4",)},
}

# HANDOB is row-based: each row has eight facings.  Kept separately until the
# exact item.handSprite convention needed by the previewer is confirmed.
VANILLA_XCOM1_HANDOB_ROWS: dict[str, int] = {
    "STR_RIFLE": 0,
    "STR_LASER_RIFLE": 1,
    "STR_HEAVY_LASER": 2,
    "STR_HEAVY_CANNON": 3,
    "STR_AUTO_CANNON": 4,
    "STR_HEAVY_PLASMA": 5,
    "STR_PLASMA_RIFLE": 6,
    "STR_BLASTER_LAUNCHER": 7,
    "STR_SMALL_LAUNCHER": 8,
    "STR_ROCKET_LAUNCHER": 9,
    "STR_STUN_ROD": 10,
    "STR_PSI_AMP": 11,
    "STR_PISTOL": 12,
    "STR_PLASMA_PISTOL": 13,
    "STR_LASER_PISTOL": 14,
    "STR_GRENADE": 15,
}

# Placeholders for later broadening.  The resolver already has table support;
# these can be filled from canonical vanilla sources without changing the UI.
VANILLA_XCOM1_ARMOR_VISUALS: dict[str, dict[str, Any]] = {}
VANILLA_XCOM1_UNIT_VISUALS: dict[str, dict[str, Any]] = {}
VANILLA_XCOM1_WEAPON_SET_VISUALS: dict[str, dict[str, Any]] = {}


def _public_visual_fields(fields: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if k not in {"aliases", "source"}}


def iter_vanilla_xcom1_item_visuals() -> Iterable[tuple[str, dict[str, Any]]]:
    """Yield canonical and alias item ids with ruleset-style visual fields."""
    for item_id, fields in VANILLA_XCOM1_ITEM_VISUALS.items():
        clean = _public_visual_fields(fields)
        yield item_id, dict(clean)
        for alias in fields.get("aliases", ()) or ():
            yield str(alias), dict(clean)
