"""Stock OXCE 8.7.1 presentation defaults; never mutate source/effective nodes."""
from __future__ import annotations
from collections import OrderedDict
from copy import deepcopy
import json
from pathlib import Path
from .domain_project import MISSING,get

ENGINE_DEFAULTS_PATCH_VERSION='1.29.0'
CATALOG=json.loads(Path(__file__).with_name('oxce_defaults.json').read_text(encoding='utf-8'))
BASELINE=CATALOG['baseline']
FIELDS=CATALOG['sections']
DEFAULTS={section:{key:entry['value'] for key,entry in fields.items() if entry['kind']=='fixed'} for section,fields in FIELDS.items()}
DEFAULT_COLOR='#829bb5'
COMPATIBILITY_COLOR='#bd91cf'
UNRESOLVED_COLOR='#c49a55'


def fields(section):return FIELDS.get(section,{})


def specification(section,field):
    return fields(section).get(field) or fields(section).get(field.split('.',1)[0])


def global_setting(session,key,default):
    stamp=id(session.files)
    cached=getattr(session,'_oxce_global_defaults',None)
    if cached is None or cached[0]!=stamp:
        keys={'kneelBonusGlobal','oneHandedPenaltyGlobal','closeQuartersAccuracyGlobal','noLOSAccuracyPenaltyGlobal','explodeInventoryGlobal'}
        values={}
        for lf in session.files.values():
            for name in keys:
                if name in lf.doc:values[name]=lf.doc[name]
        cached=(stamp,values);session._oxce_global_defaults=cached
    return (cached[1][key],'compatibility') if key in cached[1] else (default,'engine_default')


def action_cost(node,action,flat=False):
    components=('time','energy','morale','health','stun','mana')
    def own(name):
        if flat:
            default_time=node.get('flatRate',False) if name=='Use' else False
            result=dict.fromkeys(components,True if name in ('Use','Throw','Prime','Unprime') else None)
            result['time']=default_time if name in ('Use','Throw','Prime','Unprime') else None
            value=node.get('flat'+name,MISSING)
            if isinstance(value,bool):result['time']=value
            elif isinstance(value,dict):result.update(value)
        else:
            result=dict.fromkeys(components,None if name in ('Snap','Auto','MindControl','Panic') else 0)
            result['time']=node.get('tu'+name,{'Use':25,'Throw':25,'Prime':50,'Unprime':25}.get(name,0 if name not in ('MindControl','Panic') else None))
            value=node.get('cost'+name)
            if isinstance(value,dict):result.update(value)
        return result
    chain=[action]
    if action in ('Snap','Auto'):chain+=['Aimed']
    if flat and action in ('Aimed','Snap','Auto','Melee') or not flat and action in ('MindControl','Panic'):chain+=['Use']
    candidates=[own(name) for name in chain]
    result={key:next((candidate[key] for candidate in candidates if candidate.get(key) is not None),False if flat else 0) for key in components}
    if not flat and action=='Use' and node.get('battleType')==9 and not node.get('psiAttackName'):result=dict.fromkeys(components,0)
    return result


def _conditional(session,section,ident,field,node):
    if field=='listOrder':
        order=getattr(session,'_engine_list_order',None)
        if order is None or order[0]!=id(session.records):
            ranks={};counts={}
            for sec,uid in session.records:
                counts[sec]=counts.get(sec,0)+100;ranks[sec,uid]=counts[sec]
            order=(id(session.records),ranks);session._engine_list_order=order
        return order[1].get((section,ident),100),'engine_default'
    if section=='items':
        bt=node.get('battleType',0)
        if field=='loadOrder':
            return node.get('listOrder',_conditional(session,section,ident,'listOrder',node)[0]),'engine_default'
        if field=='damageType':return (3 if bt==11 else 0),'engine_default'
        if field=='meleeType':return 7,'engine_default'
        if field=='blastRadius':
            damage=node.get('damageType',3 if bt==11 else 0)
            if not isinstance(damage,int) or isinstance(damage,bool):return MISSING,'unresolved'
            radius=-1 if damage in (2,3,6,9) else 0
            alter=node.get('damageAlter',{})
            return alter.get('FixRadius',radius) if isinstance(alter,dict) else radius,'engine_default'
        if field=='name':return ident,'engine_default'
        if field=='fuseType':return -2 if bt==5 else -1 if bt==4 else -3,'engine_default'
        if field=='ignoreInCraftEquip':return bt in (0,11),'engine_default'
        if field=='psiRequired':return bt==9,'engine_default'
        if field=='dropoff':return 1 if bt==9 else 2,'engine_default'
        if field=='psiTargetMatrix':return 6 if bt==9 else 7,'engine_default'
        globals_={'kneelBonus':('kneelBonusGlobal',115),'oneHandedPenalty':('oneHandedPenaltyGlobal',80),'accuracyCloseQuarters':('closeQuartersAccuracyGlobal',100),'noLOSAccuracyPenalty':('noLOSAccuracyPenaltyGlobal',-1)}
        if field in globals_:return global_setting(session,*globals_[field])
        if field=='explodeInventory':
            if 'isExplodingInHands' in node:
                if not isinstance(node['isExplodingInHands'],bool):return MISSING,'unresolved'
                return (2 if node['isExplodingInHands'] else 0),'compatibility'
            return global_setting(session,'explodeInventoryGlobal',0) if bt==4 else (0,'engine_default')
        if field in ('spawnUnitChance','zombieUnitChance','spawnItemChance'):return node.get('specialChance',100),'engine_default'
        if field=='isExplodingInHands':return False,'engine_default' # legacy alias default; explodeInventory is authoritative
        if field in ('skillApplied','strengthApplied','flatRate'):return (field=='skillApplied'),'engine_default'
        for prefix in ('cost','flat','tu'):
            if field.startswith(prefix):
                action=field[len(prefix):]
                if action in ('Aimed','Auto','Snap','Melee','Use','MindControl','Panic','Throw','Prime','Unprime'):
                    value=action_cost(node,action,flat=prefix=='flat')
                    return value['time'] if prefix=='tu' else value,'engine_default'
        if field in ('confAimed','confSnap','confAuto','confMelee'):
            action=field[4:]
            return {'shots':node.get('autoShots',3) if action=='Auto' else 1,'spendPerShot':1,'followProjectiles':True,'ammoSlot':-1 if action=='Melee' and bt!=3 else 0,'ammoZombieUnitChanceOverride':-1,'ammoSpawnUnitChanceOverride':-1,'ammoSpawnItemChanceOverride':-1,'arcing':False,'name':{'Aimed':'STR_AIMED_SHOT','Snap':'STR_SNAP_SHOT','Auto':'STR_AUTO_SHOT'}.get(action,''),'shortName':''},'engine_default'
        if field=='ammo':
            result={}
            for slot in range(4):
                result[str(slot)]={'compatibleAmmo':node.get('compatibleAmmo',[]) if slot==0 else [],'tuLoad':node.get('tuLoad',15) if slot==0 else 15,'tuUnload':node.get('tuUnload',8) if slot==0 else 8}
            return result,'engine_default'
        if field in ('tuLoad','tuUnload','compatibleAmmo'):
            ammo=node.get('ammo',{})
            slot=ammo.get(0,ammo.get('0',{})) if isinstance(ammo,dict) else {}
            if isinstance(slot,dict) and field in slot:return slot[field],'engine_default'
            return (15 if field=='tuLoad' else 8 if field=='tuUnload' else []),'engine_default'
        actions={'Aimed':('confAimed',200,1,'STR_AIMED_SHOT'), 'Snap':('confSnap',15,1,'STR_SNAP_SHOT'), 'Auto':('confAuto',7,3,'STR_AUTO_SHOT'), 'Melee':('confMelee',0,1,'')}
        for action,(key,range_default,shots,name) in actions.items():
            conf=node.get(key,{})
            if not isinstance(conf,dict):conf={}
            props={'accuracy'+action:('accuracy',0),'tu'+action:('cost',{}),('aimRange' if action=='Aimed' else action.lower()+'Range'):('range',0 if bt==9 and action=='Aimed' else range_default)}
            if field in props:
                prop,default=props[field];value=default
                if prop=='cost':value=action_cost(node,action)['time']
                else:value=conf.get(prop,default)
                return value,'engine_default'
            if field=='autoShots':return (node.get('confAuto',{}).get('shots',3) if isinstance(node.get('confAuto',{}),dict) else 3),'engine_default'
    if section=='manufacture' and field=='producedItems':
        if node.get('randomProducedItems') or node.get('spawnedPersonType'):return MISSING,'unresolved'
        return {ident:1},'engine_default'
    if section=='soldiers' and field.startswith('trainingStatCaps'):
        from .domain_values import training_fallbacks
        caps=training_fallbacks(session,ident,node)
        if field=='trainingStatCaps':return ({**{k:0 for k in 'tu stamina health bravery reactions firing throwing strength psiStrength psiSkill melee mana'.split()},**caps}),'compatibility'
        return caps.get(field.split('.',1)[1],0),'compatibility'
    if section=='units':
        if field=='avoidsFire':return node.get('specab',0) not in (2,3),'engine_default'
        if field=='liveAlien':return (ident,'compatibility') if ident in session.known_ids('items') else (None,'engine_default')
        base=node.get('value',0)
        if field in ('valueCaptured','valueCivilian','valueCivilianKilledByXcom','valueVIP'):
            civilian=node.get('valueCivilian',base)
            if civilian==-999:civilian=base
            return {'valueCaptured':base*2,'valueCivilian':base,'valueCivilianKilledByXcom':int(civilian*5/3),'valueVIP':base}[field],'engine_default'
    if section=='armors':
        if field=='allowsMoving':return True,'engine_default'
        if node.get('size',1)!=1 and field in ('fearImmune','bleedImmune','painImmune','zombiImmune','ignoresMeleeThreat','createsMeleeThreat'):
            return field!='createsMeleeThreat','engine_default'
        if field.startswith('damageModifier.'):
            value=get(node,field)
            return (1.0 if value is MISSING else value),'engine_default'
        if field in ('corpseGeo','corpseBattle'):
            if 'corpseItem' in node:return node['corpseItem'] if field=='corpseGeo' else [node['corpseItem']],'compatibility'
            battle=node.get('corpseBattle')
            if field=='corpseGeo' and isinstance(battle,list) and battle:return battle[0],'engine_default'
        if field=='loftemps' and 'loftempsSet' in node:return MISSING,'unresolved'
    return MISSING,'unresolved'


def resolve(session,section,ident,field,*,effective=None):
    node,origins=effective or session.effective(section,ident)
    if not node and not session.records.get((section,ident)):return MISSING,'normal'
    if field.startswith('_comment.'):return session.value(section,ident,field),'normal'
    value=get(node,field)
    if value is not MISSING:
        source=origins.get(field)
        if source is None and not field.startswith(('tags.','damageModifier.')):source=origins.get(field.split('.',1)[0])
        return value, 'inherited' if source and source.ident!=ident else 'normal'
    entry=specification(section,field)
    if entry is None:return MISSING,'normal'
    if '.' in field:
        # Presentation already resolves conditional parent structures. A
        # generated child is not a new conditional field named 'ammo.3.tuLoad'.
        root,child=field.split('.',1)
        values,kinds,_=presentation(session,section,ident)
        parent=values.get(root,MISSING)
        nested=get(parent,child) if isinstance(parent,(dict,list)) else MISSING
        if nested is not MISSING:
            kind=kinds.get(root,'engine_default')
            if root.startswith('cost') and child=='time' and 'tu'+root[4:] in node:kind='compatibility'
            return nested,kind if kind in ('engine_default','compatibility') else 'engine_default'
        return MISSING,'unresolved'
    if entry['kind']=='fixed':
        value=entry['value'] if '.' not in field else get(entry['value'],field.split('.',1)[1])
        return value,'engine_default' if value is not MISSING else 'unresolved'
    if entry['kind']=='required':return MISSING,'required'
    if entry['kind']=='structural':return MISSING,'normal'
    try:return _conditional(session,section,ident,field,node)
    except (TypeError,ValueError,OverflowError,AttributeError):
        # A warning-only edit may intentionally be invalid for the engine.
        # Keep its authored value; unavailable dependent defaults stay unresolved.
        return MISSING,'unresolved'


def presentation(session,section,ident):
    node,origins=session.effective(section,ident)
    if not node and not session.records.get((section,ident)):return {},{},{}
    cache=getattr(session,'_engine_presentation_cache',None)
    if cache is None:cache=OrderedDict();session._engine_presentation_cache=cache
    key=section,ident
    old=cache.get(key)
    if old and old[0] is node and old[1] is origins:cache.move_to_end(key);return old[2:]
    values=dict(node);kinds={};unknown={}
    for field,entry in fields(section).items():
        if entry['kind']=='structural':continue
        value,kind=resolve(session,section,ident,field,effective=(node,origins))
        if value is not MISSING:
            if field not in values:values[field]=deepcopy(value)
            # Fill partial numerical/default structures without changing the source.
            if isinstance(value,dict) and entry['kind']=='fixed' and isinstance(entry.get('value'),dict) and isinstance(values.get(field),dict):
                values[field]=complete_mapping(entry['value'],values[field])
            elif isinstance(value,dict) and entry['kind']=='conditional':
                base,_=_conditional(session,section,ident,field,{k:v for k,v in node.items() if k!=field})
                if isinstance(base,dict):
                    values[field]=complete_mapping(base,value)
            if field=='damageModifier' and isinstance(value,list):values[field]=list(value)+[1.0]*max(0,20-len(value))
        elif kind in ('unresolved','required'):unknown[field]=entry.get('reason','Context-dependent value.')
        kinds[field]=kind
    result=(values,kinds,unknown)
    cache[key]=(node,origins,*result);cache.move_to_end(key)
    while len(cache)>512:cache.popitem(last=False)
    return result


def complete_mapping(defaults,supplied):
    """Complete read-only structures, retaining authored order/explicit clears."""
    if not isinstance(defaults,dict) or not isinstance(supplied,dict) or not supplied:
        return deepcopy(supplied)
    result={};used=set()
    for key,value in supplied.items():
        equivalent=key if key in defaults else str(key)
        if equivalent not in defaults and isinstance(key,str) and key.isdigit() and int(key) in defaults:equivalent=int(key)
        used.add(equivalent)
        result[key]=complete_mapping(defaults[equivalent],value) if equivalent in defaults else deepcopy(value)
    for key,value in defaults.items():
        if key not in used:result[key]=deepcopy(value)
    return result


def origin_text(session,section,ident,field,kind):
    entry=specification(section,field)
    if kind=='engine_default':return 'Engine default (stock OXCE 8.7.1); no saved source for this value.'
    if kind=='compatibility':return 'OXCE compatibility fallback; derived from loaded rules.'
    if kind=='required':return 'Required field has no supplied value.'
    if kind=='unresolved':return ''
    return ''
