"""v1.29.0: feature-aware presentation; authored data and runtime values stay intact."""
DEFAULT_POLICY_PATCH_VERSION = '1.29.0'

MEDICAL = frozenset('painKiller heal stimulant woundRecovery healthRecovery stunRecovery energyRecovery manaRecovery moraleRecovery painKillerRecovery medikitType medikitTargetSelf medikitTargetImmune medikitTargetMatrix medikitBackground painKillerActionName stimulantActionName healActionName medikitActionName'.split())
PSI = frozenset('accuracyMindControl accuracyPanic tuMindControl costMindControl tuPanic costPanic psiTargetMatrix psiAnimation psiMissAnimation psiAnimFrames psiMissAnimFrames psiSound psiMissSound'.split())
RANGED = frozenset('accuracyAimed accuracyAuto accuracySnap aimRange autoRange snapRange autoShots confAimed confAuto confSnap tuAimed tuAuto tuSnap costAimed costAuto costSnap flatAimed flatAuto flatSnap waypoints sprayWaypoints'.split())
MELEE = frozenset('accuracyMelee confMelee tuMelee costMelee flatMelee meleePower meleeType meleeAlter meleeBonus meleeMultiplier meleeAnimation meleeMissAnimation meleeAnimFrames meleeMissAnimFrames meleeSound meleeHitSound meleeMissSound'.split())
PRIME = frozenset('primeActionName primeActionMessage unprimeActionName unprimeActionMessage tuPrime tuUnprime costPrime costUnprime flatPrime flatUnprime primeSound unprimeSound fuseTriggerEvents'.split())

def empty(value):
    return value is None or isinstance(value, (str, dict, list, tuple)) and len(value) == 0

def feature(node, field):
    value = node.get(field)
    return not empty(value) and value not in ('~', 'null')

def melee(node):
    return node.get('battleType', 0) == 3 or any(feature(node, k) for k in ('tuMelee', 'costMelee', 'confMelee'))

def priming(node):
    return node.get('battleType', 0) in (4, 5) or node.get('fuseType', -3) != -3

ACTION_NAMES=('MindControl','Unprime','Aimed','Melee','Throw','Prime','Panic','Snap','Auto','Use')

def action_for(field):
    for action in ACTION_NAMES:
        if field in tuple(prefix+action for prefix in ('cost','flat','tu','conf','accuracy')):
            return action
    return {'aimRange':'Aimed','snapRange':'Snap','autoRange':'Auto','autoShots':'Auto'}.get(field)

def action_available(node,action):
    """RuleItem-level ActionMenuState gates; no campaign/actor simulation."""
    from .engine_defaults import action_cost
    bt=node.get('battleType',0)
    try:positive=action_cost(node,action)['time']>0
    except (TypeError,ValueError,AttributeError):return False
    if action in ('Aimed','Snap','Auto'):return bt==1 and positive
    if action=='Melee':return positive
    if action=='Throw':return not node.get('fixedWeapon',False) and positive
    if action=='Prime':return priming(node) and positive
    if action=='Unprime':return priming(node) and bool(node.get('unprimeActionName')) and positive
    if action in ('MindControl','Panic'):return bt==9 and positive
    if action=='Use':return bt in (6,7,8) or bt==9 and positive
    return False

def ammo_slots(node):
    slots=node.get('ammo',{})
    result=set(slots) if isinstance(slots,dict) else set()
    if node.get('compatibleAmmo'):result.add(0)
    return {str(slot) for slot in result}

def applicable(session, section, node, field):
    root = field.split('.', 1)[0]
    if section == 'items':
        bt = node.get('battleType', 0)
        action=action_for(root)
        if action:return action_available(node,action)
        if root in ('ammo','tuLoad','tuUnload'):return bool(ammo_slots(node))
        if root in MEDICAL: return bt == 6
        if root in PSI: return bt == 9
        if root in RANGED: return bt == 1
        if root in MELEE: return melee(node)
        if root in PRIME: return priming(node)
        if root in ('spawnUnitChance', 'spawnUnitFaction'): return feature(node, 'spawnUnit')
        if root == 'spawnItemChance': return feature(node, 'spawnItem')
        if root in ('zombieUnitChance', 'zombieUnitFaction'):
            return any(feature(node, k) for k in ('zombieUnit','zombieUnitByType','zombieUnitByArmorMale','zombieUnitByArmorFemale'))
        if root == 'prisonType': return bool(node.get('liveAlien', False))
        if root in ('shotgunSpread', 'shotgunBehavior'): return bool(node.get('shotgunPellets', 0))
        if root == 'shotgunChoke':
            if node.get('shotgunPellets', 0): return True
            refs = list(node.get('compatibleAmmo') or [])
            for slot in (node.get('ammo') or {}).values() if isinstance(node.get('ammo'), dict) else ():
                if isinstance(slot, dict): refs.extend(slot.get('compatibleAmmo') or [])
            return any(isinstance(i, str) and session.effective('items', i)[0].get('shotgunPellets', 0) for i in refs)
        if root in ('vaporProbability','vaporDensity'): return node.get('vaporColor', -1) != -1
        if root in ('vaporProbabilitySurface','vaporDensitySurface'): return node.get('vaporColorSurface', -1) != -1
    elif section == 'research':
        if root == 'spawnedItemCount': return node.get('spawnedItem') in session.known_ids('items')
        if root == 'sequentialGetOneFree': return feature(node, 'getOneFree') or feature(node, 'getOneFreeProtected')
        if root in ('destroyItem','returnsItem'): return bool(node.get('needItem', False))
    elif section == 'manufacture' and root in ('spawnedPersonName','spawnedSoldier'):
        return node.get('spawnedPersonType') in session.known_ids('soldiers')
    return True

def yaml_values(session, section, ident, values, kinds):
    authored = session.effective(section, ident)[0]
    def trim(value, source):
        if isinstance(value, dict):
            source = source if isinstance(source, dict) else {}
            return {k:trim(v, source.get(k)) for k,v in value.items() if k in source or not empty(v)}
        return value
    result={key:trim(value, authored.get(key)) for key,value in values.items()
            if key in authored or kinds.get(key) not in ('engine_default','compatibility') or
            not empty(value) and applicable(session, section, authored, key)}
    if section=='items' and isinstance(result.get('ammo'),dict):
        configured=ammo_slots(authored)
        result['ammo']={key:value for key,value in result['ammo'].items() if str(key) in configured}
    return result

def item_column_allowed(node, key):
    """Type-level menu eligibility, extended by configured secondary actions."""
    root = key.split('.', 1)[0]
    bt = node.get('battleType', 0)
    if key.startswith('_'): return True
    if root in MEDICAL: return bt == 6
    if root in PSI: return bt == 9
    if root in RANGED: return bt == 1
    if root in MELEE: return melee(node)
    if root in PRIME: return priming(node)
    if root in ('shotgunSpread','shotgunBehavior'): return bt in (1,2) or bool(node.get('shotgunPellets', 0))
    if root == 'shotgunChoke': return bt in (1,2)
    return True
