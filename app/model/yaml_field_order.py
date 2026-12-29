"""Insert generated presentation fields without reordering authored YAML."""
from functools import lru_cache

@lru_cache(maxsize=16)
def catalogue(section):
    from .domain_schema import GROUPS
    from .engine_defaults import fields
    families={}
    for group,members in GROUPS.get(section,{}).items():
        for field in members.split():families.setdefault(field.split('.',1)[0],group)
    return families,{key:n for n,key in enumerate(fields(section))}

@lru_cache(maxsize=2048)
def family(section,key):
    if section=='items':
        from .default_policy import action_for,MEDICAL,PSI,PRIME
        action=action_for(key)
        if action:return 'action:'+action
        if key in MEDICAL:return 'medical'
        if key in PSI:return 'psi'
        if key in PRIME:return 'priming'
        if key.startswith(('spawnUnit','spawnItem','zombieUnit')):
            return next(prefix for prefix in ('spawnUnit','spawnItem','zombieUnit') if key.startswith(prefix))
        if key.startswith(('costBuy','costSell','monthly','transfer','requires')) or key=='size':return 'Economy'
        if key.startswith(('inv','defaultInv','fixedWeapon','twoHanded','blockBothHands','clip','compatibleAmmo','ammo','tuLoad','tuUnload')):return 'Inventory'
        if key.startswith(('bigSprite','floorSprite','handSprite','bullet','hit','fireSound','specialIcon')):return 'Visuals and sounds'
        if key.startswith(('melee','damage','power','minRange','maxRange','dropoff','arcing')):return 'Combat'
    groups,_=catalogue(section)
    if key in groups:return groups[key]
    # Stat/flag families retain a common source anchor where declared.
    for known,group in groups.items():
        if key.startswith(known) or known.startswith(key):return group
    return None

def integrate_defaults(section,authored,generated):
    if not authored:return list(generated)
    _,ranks=catalogue(section);positions={key:n for n,key in enumerate(authored)}
    buckets={key:[] for key in authored}
    for key in generated:
        same=[anchor for anchor in authored if family(section,key) and family(section,anchor)==family(section,key)]
        candidates=same or [anchor for anchor in authored if anchor in ranks]
        if not candidates:candidates=authored[:1]
        rank=ranks.get(key,len(ranks))
        anchor=min(candidates,key=lambda anchor:(abs(ranks.get(anchor,rank)-rank),-positions[anchor]))
        buckets[anchor].append(key)
    result=[]
    for key in authored:result.extend((key,*buckets[key]))
    return result
