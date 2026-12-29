"""Numeric editor projections; never write these values into ruleset fields."""
import math

ARMOR_STATS_PATCH_VERSION = '1.8.0_armor_stats_yaml_and_controls'
DAMAGE_NAMES = ('None', 'Armor piercing', 'Incendiary', 'High explosive', 'Laser',
                'Plasma', 'Stun', 'Melee', 'Acid', 'Smoke') + tuple(f'Type {i}' for i in range(10, 20))
DAMAGE_COUNT = len(DAMAGE_NAMES)
ARMOR_TOTALS = {
    '_protection_total': 'Total protection',
    '_resistance_total': 'Total damage modifiers',
    '_stat_total': 'Total stat modifiers',
    '_effective': 'Effective armor',
}

def number(value, default=None):
    if value in (None, '') or isinstance(value, bool):
        return default
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (ValueError, TypeError):
        return default

def numeric_value(row, key, default=''):
    """Presentation/sort/filter/heatmap number; raw row values remain editable."""
    return row.get('_effective_stats', {}).get(key, row.get(key, default))

def update_effective_stats(row):
    effective = {}
    for key, modifier in row.get('_armor_modifiers', {}).items():
        raw=row.get(key)
        base = number(raw,0 if raw in (None,'') else None)
        if base is not None and modifier:
            effective[key] = base + modifier
    row['_effective_stats'] = effective

def armor_metrics(node):
    protection = (number(node.get('frontArmor'), 0) + 2 * number(node.get('sideArmor'), 0)
                  + number(node.get('leftArmorDiff'), 0) + number(node.get('rearArmor'), 0)
                  + number(node.get('underArmor'), 0))
    raw = node.get('damageModifier', [])
    raw = raw if isinstance(raw, list) else []
    modifiers = [number(raw[i], 1.) if i < len(raw) else 1. for i in range(DAMAGE_COUNT)]
    resistance = sum(modifiers)
    stats = node.get('stats', {})
    bonuses = {'stats.' + str(k): number(v, 0) for k, v in stats.items()} if isinstance(stats, dict) else {}
    effective = ('Immune' if all(value==0 for value in modifiers) else
                 protection / (resistance / DAMAGE_COUNT) if resistance else '')
    return ({'_protection_total': protection, '_resistance_total': resistance,
             '_stat_total': sum(bonuses.values()), '_effective': effective}, bonuses, modifiers)
