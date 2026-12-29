"""Typed forward/reverse links over the shared loaded-source registry, v1.13.0."""
from collections import defaultdict
from dataclasses import dataclass
from .domain_project import MISSING

RELATIONSHIPS_PATCH_VERSION='1.20.0_tags_manufacturing'

# Explicit section/field semantics: equal strings in unrelated fields are not links.
FIELDS={
 'units':{'armor':('armors','Uses armor'),'liveAlien':('items','Captured as'),'spawnUnit':('units','Converts to'),'meleeWeapon':('items','Melee weapon'),'psiWeapon':('items','Psi weapon'),'builtInWeapons':('items','Built-in weapon'),'builtInWeaponSets':('items','Built-in weapon'),'weightedBuiltInWeaponSets':('weaponSets','Weighted equipment choice')},
 'armors':{'units':('soldiers','Compatible soldier type'),'corpseBattle':('items','Battlescape corpse'),'corpseGeo':('items','Recovered corpse'),'corpseItem':('items','Legacy corpse'),'storeItem':('items','Inventory item'),'requires':('research','Requires research'),'builtInWeapons':('items','Built-in weapon'),'specialWeapon':('items','Special weapon'),'selfDestructItem':('items','Self-destruct weapon')},
 'items':{'requires':('research','Research requirement'),'requiresBuy':('research','Purchase requirement'),'compatibleAmmo':('items','Accepts ammunition'),'spawnUnit':('units','Spawns unit'),'zombieUnit':('units','Converts victim to'),'spawnItem':('items','Spawns item')},
 'soldiers':{'armor':('armors','Default armor'),'requires':('research','Recruitment requirement'),'specialWeapon':('items','Special weapon')},
 'alienRaces':{'members':('units','Race member'),'membersRandom':('units','Random race member'),'baseCustomDeploy':('alienDeployments','Base deployment')},
 'research':{**{k:('research',label) for k,label in [('dependencies','Dependency'),('requires','Required gate'),('unlocks','Unlock route'),('disables','Disables'),('reenables','Reenables'),('getOneFree','Possible bonus discovery'),('lookup','Lookup topic')]},'neededItem':('items','Research specimen'),'spawnedItem':('items','Produces item'),'spawnedItemList':('items','Produces item'),'spawnedEvent':('events','Spawns event')},
 'manufacture':{'requires':('research','Manufacturing requirement'),'requiredItems':('items','Consumes item'),'requiredCrafts':('crafts','Consumes craft'),'producedItems':('items','Produces item'),'producedCraft':('crafts','Produces craft'),'spawnedPersonType':('soldiers','Produces personnel')},
 'facilities':{'requires':('research','Construction requirement')},
 'crafts':{'requires':('research','Craft requirement')},
 'ufopaedia':{'requires':('research','Article requirement'),'disabledBy':('research','Hides article')},
 'soldierTransformation':{'allowedSoldierTypes':('soldiers','Accepts soldier type'),'producedSoldierType':('soldiers','Produces soldier type'),'producedSoldierArmor':('armors','Assigns armor'),'requires':('research','Transformation requirement'),'requiredItems':('items','Consumes item'),'producedItem':('items','Produces item'),'requiredPreviousTransformations':('soldierTransformation','Requires transformation'),'forbiddenPreviousTransformations':('soldierTransformation','Forbids transformation')},
 'events':{'researchList':('research','Grants discovery'),'interruptResearch':('research','Interrupted by research')},
 'alienDeployments':{'unlockedResearch':('research','Mission-success discovery'),'unlockedResearchOnFailure':('research','Mission-failure discovery'),'unlockedResearchOnDespawn':('research','Despawn discovery')},
 'eventScripts':{'researchTriggers':('research','Research condition')},
 'missionScripts':{'researchTriggers':('research','Research condition')},
 'arcScripts':{'researchTriggers':('research','Research condition'),'sequentialArcs':('research','Sequential discovery'),'randomArcs':('research','Random discovery')},
 'weaponSets':{'weapons':('items','Equipment item')},
}

def ids(value,keys=False):
    if isinstance(value,str):
        if value:yield value
    elif isinstance(value,dict):
        if keys:yield from (str(k) for k in value)
        else:
            for child in value.values():yield from ids(child)
    elif isinstance(value,(list,tuple)):
        for child in value:yield from ids(child,keys)

@dataclass(frozen=True)
class Link:
    source_section:str
    source_id:str
    field:str
    target_section:str
    target_id:str
    meaning:str
    inferred:bool=False

class Relationships:
    def __init__(self,session):
        self.session=session;self.forward={};self.reverse=defaultdict(set);self.dirty=None;self._unit_rows={};self._item_cache={};self.revision=0
        session.loaded.connect(self.reset);session.changed.connect(self.changed)
        session.units._model.dataChanged.connect(self.unit_changed)
    def reset(self,*_):self.dirty=None;self._unit_rows={};self._item_cache={};self.revision+=1
    def changed(self):
        self._item_cache.clear();self.revision+=1
        affected=self.session._changed_definitions
        if affected is None:self.reset()
        elif self.dirty is not None:self.dirty.update(affected)
    def unit_changed(self,first,last,*_):
        self._item_cache.clear();self.revision+=1
        if self.dirty is not None:
            for row in self.session.units._rows[max(0,first.row()):last.row()+1]:self.dirty.add(('units',str(row.get('type',''))))
    def node(self,section,ident):
        node=self.session.effective(section,ident)[0]
        if section=='units':
            if not self._unit_rows:self._unit_rows={str(r.get('type')):r for r in self.session.units._rows}
            row=self._unit_rows.get(ident)
            if row:
                node=dict(node)
                for field in set(FIELDS['units'])|{'race','livingWeapon'}:
                    if field in row and field in (row.get('_edited_keys') or {}):
                        value=row[field]
                        if isinstance(value,str) and (field in ('builtInWeapons','builtInWeaponSets','weightedBuiltInWeaponSets') or value in ('null','""')):
                            from ..io.domain_text import parser
                            value=parser().load(value)
                        node[field]=value
        return node
    def _links(self,section,ident):
        node=self.node(section,ident)
        for field,(target,meaning) in FIELDS.get(section,{}).items():
            if section=='research' and field=='neededItem' and not node.get('needItem'):continue
            if section=='armors' and field=='corpseItem' and ('corpseBattle' in node or 'corpseGeo' in node):continue
            value=node.get(field)
            mapping_keys=field in ('requiredItems','requiredCrafts','producedItems','researchTriggers','randomArcs','weightedBuiltInWeaponSets')
            for ref in ids(value,mapping_keys):
                actual_target='items' if field=='weightedBuiltInWeaponSets' and ('weaponSets',ref) not in self.session.records and ('items',ref) in self.session.records else target
                if section=='manufacture' and field=='producedItems' and ('crafts',ref) in self.session.records:actual_target='crafts'
                yield Link(section,ident,field,actual_target,ref,meaning)
        if section=='manufacture':
            if 'producedItems' not in node and not node.get('randomProducedItems') and not node.get('spawnedPersonType'):
                target='crafts' if ('crafts',ident) in self.session.records else 'items'
                yield Link(section,ident,'producedItems',target,ident,'Default production output',True)
            for group in node.get('randomProducedItems',[]) or []:
                if isinstance(group,(list,tuple)) and len(group)==2 and isinstance(group[1],dict):
                    for item in group[1]:yield Link(section,ident,'randomProducedItems','items',str(item),'Possible weighted output')
        if section=='units' and node.get('liveAlien') is None and ('items',ident) in self.session.records:
            yield Link(section,ident,'liveAlien','items',ident,'Capture item (same-ID fallback)',True)
        if section=='units' and node.get('livingWeapon'):
            from .cosmetics_index import _living_weapon_item_id
            target=_living_weapon_item_id(node)
            if target:yield Link(section,ident,'livingWeapon','items',target,'Living weapon derived from race',True)
        if section=='items':
            slots=node.get('ammo') or {}
            if not isinstance(slots,dict):slots={}
            for slot in range(4):
                config=slots.get(slot,slots.get(str(slot)))
                if isinstance(config,dict):
                    for target in ids(config.get('compatibleAmmo')):
                        yield Link(section,ident,f'ammo.{slot}.compatibleAmmo','items',target,f'Accepts ammunition (slot {slot})')
        if section=='alienDeployments':
            def equipment(value,path=''):
                if isinstance(value,dict):
                    for field,child in value.items():
                        current=path+'.'+str(field) if path else str(field)
                        if field in ('itemSets','extraRandomItems'):
                            for target in ids(child):yield Link(section,ident,current,'items',target,'Possible deployment equipment')
                        else:yield from equipment(child,current)
                elif isinstance(value,(list,tuple)):
                    for number,child in enumerate(value):yield from equipment(child,path+'.'+str(number))
            yield from equipment({k:node[k] for k in ('data','reinforcements') if k in node})
        if section=='research':
            if node.get('needItem') and not node.get('neededItem'):
                yield Link(section,ident,'needItem','items',ident,'Research specimen (same-ID fallback)',True)
            groups=node.get('getOneFreeProtected') or {}
            for gate,topics in (groups.items() if isinstance(groups,dict) else ()):
                yield Link(section,ident,'getOneFreeProtected','research',str(gate),'Bonus-pool gate')
                for topic in ids(topics):yield Link(section,ident,'getOneFreeProtected','research',topic,'Possible bonus after '+str(gate))
    def sync(self,sections=None):
        if self.dirty is None:
            self.forward.clear();self.reverse.clear();pending=set(self.session.records)
        else:pending=self.dirty
        if sections is not None:
            selected={key for key in pending if key[0] in sections}
            self.dirty=pending-selected;pending=selected
        else:self.dirty=set()
        for key in pending:
            for link in self.forward.pop(key,()):self.reverse[link.target_section,link.target_id].discard(link)
            links=tuple(self._links(*key));self.forward[key]=links
            for link in links:self.reverse[link.target_section,link.target_id].add(link)
    def item_ammunition(self,ident):
        """Ammo cards need item links, not every unit/research/deployment link."""
        self.sync({'items'})
        result={'accepts':[],'accepted_by':[]}
        for link in self.forward.get(('items',ident),()):
            if link.target_section=='items' and (link.field=='compatibleAmmo' or link.field.startswith('ammo.')):
                if link.field=='compatibleAmmo' and self._ammo_overrides_legacy(ident):continue
                row=('items',link.target_id,link.meaning,link.field,'items',ident)
                if row not in result['accepts']:result['accepts'].append(row)
        for link in sorted(self.reverse.get(('items',ident),()),key=lambda l:(l.source_section,l.source_id,l.field,l.target_id)):
            if link.source_section=='items' and (link.field=='compatibleAmmo' or link.field.startswith('ammo.')):
                if link.field=='compatibleAmmo' and self._ammo_overrides_legacy(link.source_id):continue
                row=('items',link.source_id,link.meaning,link.field,'items',link.source_id)
                if row not in result['accepted_by']:result['accepted_by'].append(row)
        return result
    def _ammo_overrides_legacy(self,weapon):
        slots=self.node('items',weapon).get('ammo') or {}
        if not isinstance(slots,dict):return False
        slot0=slots.get(0,slots.get('0',{}))
        return isinstance(slot0,dict) and 'compatibleAmmo' in slot0
    def incoming(self,section,ident):
        self.sync();return sorted(self.reverse.get((section,ident),()),key=lambda l:(l.source_section,l.source_id,l.field,l.target_id))
    def outgoing(self,section,ident):
        self.sync();return self.forward.get((section,ident),())
    def title(self,section,ident):
        strings=getattr(self.session.units._cosmetics_index,'language_strings',{})
        return strings.get(ident,ident)
    def item_context(self,ident):
        self.sync()
        if ident in self._item_cache:return self._item_cache[ident]
        result={'users':[],'lists':[],'corpses':[],'accepts':[],'accepted_by':[]}
        seen=set()
        overrides_legacy=self._ammo_overrides_legacy
        def add(group,section,target,meaning,field,owner_section=None,owner=None):
            row=(section,target,meaning,field,owner_section or section,owner or target)
            if (group,row) not in seen:seen.add((group,row));result[group].append(row)
        def users_of_armor(armor,meaning,field,owner_section,owner,group='users'):
            for use in self.incoming('armors',armor):
                if use.source_section in ('units','soldiers') and use.field=='armor':
                    add(group,use.source_section,use.source_id,meaning+' via armor '+armor,field,owner_section,owner)
            for use in self.outgoing('armors',armor):
                if use.field=='units' and use.target_section=='soldiers':
                    add(group,'soldiers',use.target_id,'Possible '+meaning.lower()+' via compatible armor '+armor,field,owner_section,owner)
        for link in self.incoming('items',ident):
            sec,target,field=link.source_section,link.source_id,link.field
            if sec=='items' and (field=='compatibleAmmo' or field.startswith('ammo.')):
                add('accepted_by',sec,target,link.meaning,field)
            elif sec in ('units','soldiers') and field not in ('liveAlien',):
                if field in ('builtInWeapons','builtInWeaponSets','meleeWeapon','psiWeapon','specialWeapon','weightedBuiltInWeaponSets','livingWeapon'):
                    possible=field in ('builtInWeaponSets','weightedBuiltInWeaponSets')
                    add('users',sec,target,('Possible equipment: ' if possible else '')+link.meaning,field)
                    if 'Set' in field:add('lists',sec,target,'Equipment list',field)
            elif sec=='armors':
                if field in ('builtInWeapons','specialWeapon','selfDestructItem','storeItem'):
                    add('lists',sec,target,link.meaning,field)
                    users_of_armor(target,link.meaning,field,sec,target)
                elif field in ('corpseBattle','corpseGeo','corpseItem'):
                    users_of_armor(target,'Corpse of',field,sec,target,'corpses')
            elif sec=='weaponSets':
                add('lists',sec,target,'Named equipment set',field)
                for use in self.incoming(sec,target):
                    if use.source_section=='units':add('users','units',use.source_id,'Possible equipment via weapon set '+target,use.field)
            elif sec=='alienDeployments':
                add('lists',sec,target,link.meaning,field)
                container=self.node(sec,target)
                try:
                    for part in field.rsplit('.',1)[0].split('.'):
                        container=container[int(part)] if isinstance(container,(list,tuple)) else container[part]
                except (KeyError,IndexError,ValueError,TypeError):container={}
                if isinstance(container,dict):
                    unit=container.get('customUnitType')
                    if unit:add('users','units',unit,'Possible equipment via deployment '+target,field,sec,target)
                    else:
                        rank=container.get('alienRank')
                        for use in self.incoming(sec,target):
                            if use.source_section!='alienRaces' or not isinstance(rank,int):continue
                            race=self.node('alienRaces',use.source_id)
                            for member_field in ('members','membersRandom'):
                                members=race.get(member_field) or []
                                if isinstance(members,(list,tuple)) and 0<=rank<len(members):
                                    for member in ids(members[rank]):add('users','units',member,'Possible equipment via '+use.source_id+' / '+target,field,sec,target)

        for link in self.outgoing('items',ident):
            if link.field=='compatibleAmmo' or link.field.startswith('ammo.'):
                # Slot 0's nested definition replaces the legacy top-level list.
                if link.field=='compatibleAmmo' and overrides_legacy(ident):continue
                add('accepts','items',link.target_id,link.meaning,link.field,'items',ident)
        # Apply the same slot-0 override rule to reverse results.
        result['accepted_by']=[row for row in result['accepted_by'] if row[3]!='compatibleAmmo' or not overrides_legacy(row[1])]
        self._item_cache[ident]=result
        return result
    def transformation_appearances(self,soldier):
        self.sync();result=[]
        for ident in self.session.ids('soldierTransformation'):
            node=self.node('soldierTransformation',ident)
            if node.get('producedItem'):continue
            allowed=node.get('allowedSoldierTypes',[])
            if soldier not in allowed:continue
            armor=node.get('producedSoldierArmor');produced=node.get('producedSoldierType')
            if not armor and not produced:continue
            target_type=produced or soldier
            if node.get('keepSoldierArmor'):armor=None
            elif not armor:armor=self.node('soldiers',target_type).get('armor')
            result.append((ident,target_type,armor,node))
        return result

def relationships(session):
    service=getattr(session,'_relationships',None)
    if service is None:service=Relationships(session);session._relationships=service
    return service
