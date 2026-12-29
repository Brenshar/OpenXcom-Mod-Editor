"""v1.4.0 domain preview plans from the shared, already loaded rule indexes."""
from __future__ import annotations
from copy import copy
from dataclasses import replace
from collections import ChainMap
from . import cosmetics_index as ci
from .domain_schema import flattened
from .domain_project import MISSING
from ..io.domain_text import dump

DOMAIN_VISUALS_PATCH_VERSION='1.30.0'

def affects_visuals(section,field):
    # Unknown/script fields remain conservative. Only known nonvisual numerical
    # stats, costs and resistance/protection values bypass artwork rebuilding.
    root=field.split('.')[0]
    return not (field.startswith('_comment.') or root in {
        'stats','minStats','maxStats','damageModifier','frontArmor','sideArmor','leftArmorDiff','rearArmor','underArmor',
        'weight','costBuy','costSell','costSalary','costHire','costManufacture','transferTime','listOrder','value'})

def visual_index(session,*,for_details=False):
    base=session.units._cosmetics_index
    if base is None:return None
    changes=[(key,id(c)) for key,c in session.changes.items() if key[0] in ('items','armors') and (for_details or affects_visuals(key[0],key[2]))]
    key=(id(base),id(session.records),getattr(base,'selected_language',''),id(getattr(base,'language_strings',None)),tuple(sorted(changes)))
    prefix='_details_visual_index' if for_details else '_visual_index'
    from ..performance import cache_event
    if getattr(session,prefix+'_key',None)==key:
        cache_event('visual_index.hit');return getattr(session,prefix+'_value')
    cache_event('visual_index.miss',reason='definitions_or_language_changed')
    result=base
    if changes:
        result=copy(base)
        result._domain_inventory_cache={}
        result._armor_looks_cache={}
        affected=session.affected_definitions({k[:2] for k,_ in changes})
        for section in ('items','armors'):
            overrides={}
            for sec,ident in affected:
                if sec!=section:continue
                node,origins=session.effective(section,ident)
                record=session.default_target(section,ident,'type')
                if not record:continue
                origin=ci.CosmeticOrigin(record.path,str(record.info.get('mod_id','')),str(record.info.get('mod_name','')),int(getattr(record.info['loaded'],'order',0)))
                field_origins={};hunks={}
                for field,r in origins.items():
                    field_origins[field]=ci.CosmeticOrigin(r.path,str(r.info.get('mod_id','')),str(r.info.get('mod_name','')),int(getattr(r.info['loaded'],'order',0)))
                    line=session.field_line(r,field);hunks[field]=(r.path,line,line)
                overrides[ident]=ci.CosmeticEntry(ident,node,origin,field_origins,(record.path,record.line,record.line),hunks)
            setattr(result,section,ChainMap(overrides,getattr(base,section)))
    from .resolved_visuals import DefaultEntries
    result=copy(result)
    result.items=DefaultEntries(result.items,session,'items')
    result.armors=DefaultEntries(result.armors,session,'armors')
    setattr(session,prefix+'_key',key);setattr(session,prefix+'_value',result)
    return result

def domain_report(session,section,ident):
    _,origins=session.effective(section,ident);lines=[];sources={}
    from .engine_defaults import presentation,resolve,origin_text
    node=session.effective(section,ident)[0];unknown={}
    for field,value in flattened(node).items():
        _,kind=resolve(session,section,ident,field)
        record=origins.get(field) or origins.get(field.split('.')[0]);path=record.path if record else ''
        if kind in ('engine_default','compatibility'):record=None;path=''
        hunk=None
        if record:
            hunk=session.physical_field_hunk(record,field)
            sources[path]=ci.CosmeticsReportSource(path,record.info.get('display_path',ci.Path(path).name),str(record.info.get('mod_id','')),str(record.info.get('mod_name','')),int(getattr(record.info['loaded'],'order',0)))
        text=dump(value).strip().replace('\n',' ') if isinstance(value,(dict,list)) else str(value)
        if kind in ('engine_default','compatibility'):text+=' — '+origin_text(session,section,ident,field,kind)
        lines.append(ci.CosmeticsReportLine((ci.CosmeticsReportSegment(field+': ','key',path,hunk),ci.CosmeticsReportSegment(text,'value',path,hunk))))
    
    return ci.CosmeticsReport(tuple(lines),tuple(sources.values()),max((s.order for s in sources.values()),default=0),next(iter(sources),''))

def item_previews(index,ident,include_codex=False):
    entry=index.items.get(ident);previews=[]
    for title,slot,field,sheet in [('Bigob','inventory','bigSprite','BIGOBS.PCK'),('Floorob','floor_object','floorSprite','FLOOROB.PCK'),('Hand sprite','handheld','handSprite','HANDOB.PCK')]:
        p=ci._item_sprite_preview(index,entry,ident,title=title,slot=slot,source='items',sprite_choices=((field,sheet),))
        if slot=='inventory' and not p.path:p=replace(p,box_size=(32,48),display_size=(32,48),reference_key='bigSprite')
        if slot=='handheld' and p.path:
            raw=ci._value(entry.node,field);lookup,_=ci._item_sprite_lookup_mod(entry,field)
            try:
                start=int(raw.get('index') if isinstance(raw,dict) else raw)
                if isinstance(raw,dict):lookup=raw.get('mod') or raw.get('modId') or raw.get('mod_id') or lookup
                parts=tuple(ci._item_sprite_frame(index,start+n,sheet,lookup)[:2] for n in range(8))
                if all(path for path,crop in parts):p=replace(p,crop=None,image_paths=tuple(path for path,crop in parts),frame_parts=parts,composite_layout='handStrip',box_size=(256,40),display_size=(256,40))
            except (TypeError,ValueError):pass
        previews.append(replace(p,subject_id=ident,subject_text=ci._language_name(index,ci._item_display_name(index,ident))))
    node=entry.node if entry else {};ammo=ci._armor_value(node,'compatibleAmmo',[])
    def groups(value):
        if isinstance(value,str):yield value
        elif isinstance(value,(list,tuple)):
            for child in value:yield from groups(child)
    for n,ammo_id in enumerate(groups(ammo)):
        p=ci._item_preview_for_item_id(index,ammo_id,title=ci._item_display_name(index,ammo_id),slot=f'weapon_col_{n}_row_0',source='compatibleAmmo')
        previews.append(replace(p,layout_group='weapon',layout_col=n,layout_row=0,column_header='Ammunition',navigation_targets=(('items',ammo_id,ci._item_display_name(index,ammo_id)),),subject_id=ammo_id,subject_text=ci._language_name(index,ci._item_display_name(index,ammo_id))))
    if include_codex:previews.extend(ci._codex_previews_for_row(index,{'type':ident},{}))
    return previews

ITEM_SOUND_FIELDS={'Fire':'fireSound','Reload':'reloadSound','Prime':'primeSound','Unprime':'unprimeSound','Hit':'hitSound','Miss':'hitMissSound','Melee':'meleeSound','Melee hit':'meleeHitSound','Melee miss':'meleeMissSound','Psi':'psiSound','Psi miss':'psiMissSound','Explosion hit':'explosionHitSound'}
def item_sounds(index,row):
    if index is None or not row:return {}
    ident=str(row.get('type',''));entry=index.items.get(ident)
    if not entry:return {}
    result={}
    for category,field in ITEM_SOUND_FIELDS.items():
        value=ci._armor_value(entry.node,field)
        if value is None and field=='meleeSound' and entry.node.get('battleType') in (1,3,9):value=39
        if value is None:continue
        choices=value if isinstance(value,list) else [value];resolved=[]
        for choice in choices:
            if choice is None or choice==-1:continue
            lookup=ci._field_mod_filter(entry,field)
            from .native_assets import ACTIVE
            native=ACTIVE.sounds.get('BATTLE.CAT',{}) if ACTIVE is not None else {}
            raw=choice.get('index') if isinstance(choice,dict) else choice
            shared=isinstance(raw,int) and raw in native.get('files',{})
            if shared:lookup=None
            sound=ci._resolve_playable_sound(index,raw if shared else choice,mod_filter=lookup)
            if shared:sound=replace(sound,reference_text=ci._sound_ref_text(choice))
            resolved.append(replace(sound,category=category,field_name=field))
        result[category]=tuple(resolved)
    return result

def unit_row(session,ident):
    rows=session.units._rows;stamp=id(rows)
    if getattr(session,'_visual_rows_stamp',None)!=stamp:
        session._visual_rows_stamp=stamp;session._visual_rows={str(r.get('type','')):r for r in rows}
    return session._visual_rows.get(ident) or {'type':ident}

def armor_preview_plans(index,armor_id,include_sheet=True):
    """Immutable armor plans reused across Soldiers and Alien Races, no pixels."""
    cache=getattr(index,'_armor_preview_plans',None)
    if cache is None:cache={};index._armor_preview_plans=cache
    key=(armor_id,id(index.armors.get(armor_id)),id(index.items),id(index.language_strings),index.selected_language,include_sheet)
    if key not in cache:
        from ..performance import phase
        with phase('visual.armor_plan',armor_id=armor_id):
            cache[key]=tuple(ci.cosmetics_previews_for_row(index,{'armor':armor_id},include_sheet=include_sheet,include_codex=False,include_weapons=False))
    return cache[key]

def unit_inventory(index,row):
    key=(id(index),str(row.get('armor','')))
    cache=getattr(index,'_domain_inventory_cache',None)
    if cache is None:cache={};index._domain_inventory_cache=cache
    if key not in cache:
        armor=str(row.get('armor',''))
        choices=armor_appearances(index,armor)
        choice=next((a for a in choices if a.get('paths') and all(path for value,path in zip(a['layers'],a['paths']) if value)),None)
        preview=appearance_preview(choice) if choice else ci.inventory_preview_for_armor(index,armor)
        cache[key]=preview
    return cache[key]

def armor_options(session,soldier_id,include_transformations=True):
    from .relationships import relationships
    service=relationships(session);service.sync()
    default=session.value('soldiers',soldier_id,'armor');default='' if default is MISSING else str(default)
    stamp=(id(session.units._cosmetics_index),tuple((key,id(value)) for key,value in session.changes.items() if key[0] in ('armors','items')))
    cache=getattr(session,'_soldier_armor_options',None)
    if cache is None or getattr(session,'_soldier_armor_options_stamp',None)!=stamp:
        cache={};session._soldier_armor_options=cache;session._soldier_armor_options_stamp=stamp
        items=session.known_ids('items');candidates=[];by_soldier={};unrestricted=[];other=[]
        for ident in session.ids('armors'):
            node=session.effective('armors',ident)[0];store=node.get('storeItem')
            candidates.append((ident,node.get('units',[]),store=='STR_NONE' or bool(store and store in items)))
            rank=len(candidates)-1;_,allowed,equipable=candidates[-1]
            if not equipable:continue
            if not allowed:unrestricted.append(rank)
            elif isinstance(allowed,(list,tuple,set)):
                for soldier in dict.fromkeys(str(value) for value in allowed):by_soldier.setdefault(soldier,[]).append(rank)
            else:other.append(rank)
        session._soldier_armor_candidates=candidates
        session._soldier_armor_by_soldier=by_soldier
        session._soldier_armor_unrestricted=unrestricted
        session._soldier_armor_other=other
    cache_key=(soldier_id,default,service.revision,include_transformations)
    if cache_key in cache:return list(cache[cache_key])
    from heapq import merge
    ranks=merge(session._soldier_armor_unrestricted,session._soldier_armor_by_soldier.get(soldier_id,[]))
    selected=set(ranks)
    for rank in session._soldier_armor_other:
        allowed=session._soldier_armor_candidates[rank][1]
        try:
            if soldier_id in allowed:selected.add(rank)
        except TypeError:pass
    options=[session._soldier_armor_candidates[rank][0] for rank in sorted(selected)]
    if default and default not in options:options.insert(0,default)
    result=([default]+[i for i in options if i!=default]) if default else options
    for transformation,produced,armor,node in (service.transformation_appearances(soldier_id) if include_transformations else ()):
        if armor and armor not in result:result.append(armor)
    cache[cache_key]=tuple(result);return result


def soldier_armor_information(session,soldier_id):
    """Computed datasheet values from cached rule relationships, without pixels."""
    from .field_history import localized_name
    index=session.units._cosmetics_index
    options=tuple(armor_options(session,soldier_id))
    stamp=(id(index),id(getattr(index,'language_strings',None)))
    cache=getattr(session,'_soldier_armor_information',None)
    if cache is None or getattr(session,'_soldier_armor_information_stamp',None)!=stamp:
        cache={};session._soldier_armor_information=cache;session._soldier_armor_information_stamp=stamp
    key=(soldier_id,options)
    if key not in cache:
        from ..performance import phase
        with phase('soldier.armor_information',tab='soldiers',entry_id=soldier_id):
            direct=set(armor_options(session,soldier_id,include_transformations=False))
            values=[]
            for armor_id in options:
                name=localized_name(session,'armors',armor_id)[0]
                text=f'{name} [{armor_id}]' if name and name!=armor_id else armor_id
                if armor_id not in direct:text+=' (transformation)'
                values.append(text)
            cache[key]=tuple(values)
    return list(cache[key])

def exact_layer_file(index,resource):
    """Layer names are exact symbols; numeric/fuzzy/filename rescue is unsafe."""
    ci._sprite_lookup_tables(index)
    key=('exact-layer',resource);cache=index._sprite_resolution_cache
    if key not in cache:
        path=None
        for table in (index.extra_sprites_by_single,index.extra_sprites_by_type):
            for entry in reversed(table.get(resource,())):
                path,_=ci._first_image_file_from_entry(entry)
                if path:break
            if path:break
        cache[key]=path
    return cache[key]


def armor_appearances(index,armor_id):
    cache=getattr(index,'_armor_looks_cache',None)
    if cache is None:cache={};index._armor_looks_cache=cache
    key=(armor_id,id(index.armors.get(armor_id)))
    if key not in cache:cache[key]=_build_armor_appearances(index,armor_id)
    return cache[key]

def _build_armor_appearances(index,armor_id):
    """Keep physical slot indices (including empty slots); never form products."""
    entry=index.armors.get(armor_id)
    if not entry:return []
    node=entry.node;prefix=ci._armor_value(node,'layersDefaultPrefix','');specific=ci._armor_value(node,'layersSpecificPrefix',{}) or {};definitions=ci._armor_value(node,'layersDefinition',{})
    prefix='' if prefix is None else str(prefix)
    result=[]
    if prefix and isinstance(definitions,dict):
        for name,layers in definitions.items():
            if not isinstance(layers,(list,tuple)):continue
            refs=[];paths=[];resources=[]
            for slot,value in enumerate(layers):
                value='' if value is None else str(value)
                layer_prefix=specific.get(slot,specific.get(str(slot),prefix)) if isinstance(specific,dict) else prefix
                resource=f'{layer_prefix}__{slot}__{value}' if value else ''
                path=exact_layer_file(index,resource) if resource else None
                refs.append(value);paths.append(path);resources.append(resource)
            result.append({'name':str(name),'gender':'F' if str(name).upper().startswith('F') else 'M' if str(name).upper().startswith('M') else '',
                'layers':tuple(refs),'paths':tuple(paths),'resources':tuple(resources),'layered':True})
        return result
    base=ci._armor_value(node,'spriteInv')
    if base:
        # Resolve the exact indexed family, without walking resource folders.
        import re
        pattern=re.compile(r'^'+re.escape(str(base))+r'[_-]?([MF])(\d+)(?:\.(?:SPK|PCK|BDY|DAT))?$',re.I)
        found={}
        for table in (index.extra_sprites_by_single,index.extra_sprites_by_type):
            for key in table:
                match=pattern.match(str(key))
                if match:
                    path=ci._sprite_file_for_ref(index,key)[0]
                    if path:found[match[1].upper()+match[2]]=(match[1].upper(),path,key)
        for name,(gender,path,resource) in sorted(found.items(),key=lambda x:(x[1][0]!='M',int(x[0][1:]))):
            result.append({'name':name,'gender':gender,'layers':(name,),'paths':(path,),'resources':(resource,),'layered':False})
        if not result:
            path=ci._sprite_file_for_ref(index,base)[0]
            if path:result.append({'name':str(base),'gender':'','layers':(str(base),),'paths':(path,),'resources':(base,),'layered':False})
    return result

def appearance_preview(appearance,title='Inventory'):
    paths=tuple(path for path in appearance['paths'] if path)
    missing=any(value and not path for value,path in zip(appearance['layers'],appearance['paths']))
    return ci.CosmeticPreviewImage(title,paths[0] if paths and not missing else None,
        note='Defined appearance: '+appearance['name'],crop=ci._inventory_left_half_crop(),box_size=(160,200),
        slot='inventory',inventory_mode='normal',uses_green_transparency=True,image_paths=paths if not missing else (),composite_layout='inventoryLayers' if appearance['layered'] else '',
        message='Missing layer resource' if missing else '',visual_state='ERROR' if missing else 'IMAGE')

def soldier_option_counts(session,ident):
    index=visual_index(session)
    if index is None:return (0,0)
    options=armor_options(session,ident)
    default=session.value('soldiers',ident,'armor')
    frequency=session.value('soldiers',ident,'femaleFrequency')
    key=(ident,id(index),default,str(frequency),tuple(options))
    cache=getattr(session,'_soldier_option_counts',None)
    if cache is None:cache={};session._soldier_option_counts=cache
    if key not in cache:
        choices=set()
        for armor_id in options:
            entry=index.armors.get(armor_id);node=entry.node if entry else {}
            prefix=ci._armor_value(node,'layersDefaultPrefix','')
            specific=ci._armor_value(node,'layersSpecificPrefix',{}) or {}
            if not prefix or not isinstance(ci._armor_value(node,'layersDefinition',{}),dict):continue
            for look in armor_appearances(index,armor_id):
                if isinstance(frequency,(int,float)) and (look['gender']=='F' and frequency<=0 or look['gender']=='M' and frequency>=100):continue
                if not look['layered']:continue
                for slot,value in enumerate(look['layers']):
                    if not value:continue
                    layer_prefix=specific.get(slot,specific.get(str(slot),prefix)) if isinstance(specific,dict) else prefix
                    choices.add((str(layer_prefix),slot,value))
        cache[key]=(len(options),len(choices))
    return cache[key]

SOLDIER_SOUND_FIELDS={'Move':'moveSound','Death male':'deathMale','Death female':'deathFemale',
    'Select male':'selectUnitMale','Select female':'selectUnitFemale','Start moving male':'startMovingMale','Start moving female':'startMovingFemale',
    'Select weapon male':'selectWeaponMale','Select weapon female':'selectWeaponFemale','Annoyed male':'annoyedMale','Annoyed female':'annoyedFemale',
    'Panic male':'panicMale','Panic female':'panicFemale','Berserk male':'berserkMale','Berserk female':'berserkFemale'}

def soldier_sound_sources(session,index,row):
    """Effective rule-field owners, shared by the player and asset Details.

    BattleUnit::prepareDeathOrAggroSounds/prepareUnitResponseSounds: armor
    nonempty lists override soldier lists. Soldier movement is armor-only;
    soldiers have no Aggro. Campaign name/voice-set choices are not simulated.
    """
    if index is None or not row:return ()
    ident=str(row.get('type',''));node,origins=session.effective('soldiers',ident)
    armor_id=str(row.get('armor',''));armor=index.armors.get(armor_id);result=[]
    for category,field in SOLDIER_SOUND_FIELDS.items():
        armor_value=ci._armor_value(armor.node,field) if armor else None
        if field=='moveSound' or armor_value:
            value=armor_value;owner=armor;record=None
        else:
            value=node.get(field);record=origins.get(field);owner=None
        if value is None:continue
        lookup=str(record.info.get('mod_id','')) if record else ci._field_mod_filter(owner,field) if owner else None
        choices=value if isinstance(value,(list,tuple)) else [value]
        choices=tuple(v for v in choices if v is not None and not ci._is_disabled_index(v.get('index') if isinstance(v,dict) else v))
        if choices:result.append((category,field,choices,lookup,owner,record))
    return tuple(result)

def soldier_sounds(session,index,row):
    result={}
    for category,field,choices,lookup,owner,record in soldier_sound_sources(session,index,row):
        result[category]=tuple(replace(ci._resolve_playable_sound(index,v,mod_filter=lookup),category=category,field_name=field) for v in choices)
    return result


def gendered_standing(index,armor_id,preview,gender):
    """OXCE UnitSprite DR0/10 torso indexes; non-gendered routines share art.

    https://github.com/MeridianOXC/OpenXcom/blob/oxce-plus/src/Battlescape/UnitSprite.cpp
    Front direction3: male torso32+3, female267+3. DR0 respects forcedTorso.
    """
    entry=index.armors.get(armor_id)
    if entry is None or gender not in ('M','F') or preview.composite_layout!='drawingRoutine0Front':return preview
    if ci._effective_drawing_routine(entry.node) not in (0,10):return preview
    female=gender=='F';forced=ci._armor_value(entry.node,'forcedTorso',0)
    if ci._drawing_routine_int(entry.node)==0:
        if forced==1:female=False
        elif forced==2:female=True
    parts=tuple(270 if p==35 and female else p for p in preview.composite_parts)
    return replace(preview,composite_parts=parts,note=('Female' if female else 'Male')+' torso; frames '+str(parts))
