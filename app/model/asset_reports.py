"""Resolved domain asset reports, using shared loaded indexes; no pixel work."""
from dataclasses import replace
from pathlib import Path
from . import cosmetics_index as ci

ASSET_REPORTS_PATCH_VERSION='1.30.0'

def _entry(session,section,ident):
    node,origins=session.effective(section,ident)
    record=session.default_target(section,ident,'type')
    if record is None:return None
    def origin(r):
        return ci.CosmeticOrigin(r.path,str(r.info.get('mod_id','')),str(r.info.get('mod_name','')),int(getattr(r.info['loaded'],'order',0)))
    hunks={key:session.physical_field_hunk(r,key) for key,r in origins.items()}
    return ci.CosmeticEntry(ident,node,origin(record),{k:origin(r) for k,r in origins.items()},
                           (record.path,record.line,record.line),hunks)

def _field(builder,entry,key,value,label=None):
    if callable(getattr(entry.node,'is_engine_default',None)) and entry.node.is_engine_default(key):
        return
    builder.add_segments(builder.segment((label or key)+': ',role='key',origin=ci._field_origin(entry,key),entry=entry,field_path=key),
                         builder.segment(ci._fmt_value(value),origin=ci._field_origin(entry,key),entry=entry,field_path=key))

def _resource(builder,info,*,path='',status='',indent='  '):
    text=path or info.path
    segments=[builder.plain(indent)]
    if text:
        segments.append(builder.resource(ci._report_resource_path(text),info,role='path'))
    else:segments.append(builder.resource(status or info.location_status or 'Resource not resolved',info,role='status'))
    if text and status:segments.extend((builder.plain(' — '),builder.resource(status,info,role='status')))
    builder.add_segments(*segments)

def _sprite(builder,index,entry,field,sheet=None,*,ref=None,label=None,default=None):
    value=ci._value(entry.node,field) if ref is None else ref
    if value is None:value=default
    if value is None:
        builder.add_segments(builder.plain((label or field)+': No image defined',role='status'));return
    if callable(getattr(entry.node,'is_engine_default',None)) and entry.node.is_engine_default(field):return
    _field(builder,entry,field,value,label)
    lookup=ci._item_sprite_lookup_mod(entry,field)[0] if sheet else ci._field_mod_filter(entry,field)
    info=ci._report_sprite_resource_info(index,value,preferred_sheet=sheet,mod_filter=lookup)
    if sheet:
        path,crop,_=ci._item_sprite_frame(index,value,sheet,lookup)
        raw=value.get('index') if isinstance(value,dict) else value
        record=ci._item_sprite_record(index,value,sheet,ci._shared_sprite_mod(raw,sheet,lookup))
        if record:
            source,start,*_=record
            info=replace(info,origin=source.origin,hunk=ci._report_entry_file_hunk(source,start),source_label=ci._resource_source_label(source.origin),location_status='')
        status='Frame '+str(crop) if crop else ''
        _resource(builder,info,path=path or '',status=status if path else 'Asset unavailable or index unresolved')
    else:_resource(builder,info)

def _sounds(builder,index,entry,sounds):
    for category,choices in sounds.items():
        if not choices:continue
        field=choices[0].field_name
        _field(builder,entry,field,[s.reference_text for s in choices],category+' ('+field+')')
        seen=set()
        for sound in choices:
            key=(sound.path,sound.source_path,sound.status,sound.location_status)
            if key in seen:continue
            seen.add(key)
            info=ci._ReportResourceInfo(origin=None,hunk=sound.source_hunk,source_label=sound.source_label)
            if sound.source_path:
                info=replace(info,origin=next((e.origin for e in index.extra_sounds_by_type.get('BATTLE.CAT',()) if str(e.origin.path)==sound.source_path),None))
            _resource(builder,info,path=sound.path,status=sound.status or sound.location_status)

def _ufopaedia(builder,index,ident):
    matches=ci._codex_requirement_matches(index,{'type':ident},{})
    found=False
    for article,image_id,_ in matches:
        found=True
        _field(builder,article,'id',article.id,'Ufopaedia')
        if image_id:_sprite(builder,index,article,'image_id',ref=image_id)
        else:builder.add_segments(builder.plain('  No image defined; text-only article',role='status'))
    if not found:builder.add_segments(builder.plain('Ufopaedia: No matching article',role='status'))

def _hand_strip(builder,index,entry):
    raw=ci._value(entry.node,'handSprite')
    if raw is None:
        builder.add_segments(builder.plain('handSprite: No image defined',role='status'));return
    _field(builder,entry,'handSprite',raw)
    try:start=int(raw.get('index') if isinstance(raw,dict) else raw)
    except (ValueError,TypeError):
        builder.add_segments(builder.plain('  Invalid hand sprite reference',role='status'));return
    if start<0:
        builder.add_segments(builder.plain('  Hand sprite disabled',role='status'));return
    lookup=ci._item_sprite_lookup_mod(entry,'handSprite')[0]
    if isinstance(raw,dict):lookup=raw.get('mod') or raw.get('modId') or raw.get('mod_id') or lookup
    builder.add_segments(builder.plain(f'  Hand strip: 8 frames, indexes {start}–{start+7}; 32×40 each'))
    seen=set();missing=[]
    for n in range(8):
        frame=start+n;path,crop,_=ci._item_sprite_frame(index,frame,'HANDOB.PCK',lookup)
        if not path:missing.append(frame);continue
        record=ci._item_sprite_record(index,frame,'HANDOB.PCK',ci._shared_sprite_mod(frame,'HANDOB.PCK',lookup))
        origin=record[0].origin if record else None
        key=(path,origin.path if origin else '')
        if key in seen:continue
        seen.add(key)
        info=ci._report_sprite_resource_info(index,frame,preferred_sheet='HANDOB.PCK',mod_filter=lookup)
        if record:info=replace(info,origin=origin,hunk=ci._report_entry_file_hunk(record[0],record[1]),source_label=ci._resource_source_label(origin),location_status='')
        _resource(builder,info,path=path)
    if missing:builder.add_segments(builder.plain('  Missing HANDOB.PCK frames: '+', '.join(map(str,missing)),role='status'))

def item_asset_report(session,index,ident):
    from .domain_visuals import item_sounds
    from .item_effects import item_effect_previews,ammo_groups
    entry=index.items.get(ident) if index else None
    if entry is None:return ci.CosmeticsReport((ci.CosmeticsReportLine((ci.CosmeticsReportSegment('Item definition unavailable', 'status'),)),))
    builder=ci._CosmeticsReportBuilder(max(0,len(index.resource_roots)-1));builder.set_main_source(entry.origin)
    _field(builder,entry,'type',ident,'Item')
    name=ci._language_name(index,ci._item_display_name(index,ident))
    if name:builder.add_segments(builder.plain('Name: '+name,role='string'))
    for field,sheet in (('bigSprite','BIGOBS.PCK'),('floorSprite','FLOOROB.PCK')):
        _sprite(builder,index,entry,field,sheet)
    _hand_strip(builder,index,entry)
    builder.blank()
    for ammo,labels in ammo_groups(index,entry):
        target=index.items.get(ammo)
        builder.add_segments(builder.plain('Ammunition: '+ammo+' — '+', '.join(labels)))
        if target:
            _sprite(builder,index,target,'bigSprite','BIGOBS.PCK')
            _sounds(builder,index,target,item_sounds(index,{'type':ammo}))
        else:builder.add_segments(builder.plain('  Item definition not loaded',role='status'))
    for plan in item_effect_previews(index,ident):
        owner=index.items.get(plan.subject_id,entry)
        _field(builder,owner,plan.reference_key,plan.reference_value,plan.title)
        builder.add_segments(builder.plain('  '+plan.note))
        # Plans resolve frames through the same atlas/native services as the UI.
        seen=set();lookup=ci._item_sprite_lookup_mod(owner,plan.reference_key)[0]
        raw=ci._value(owner.node,plan.reference_key)
        if isinstance(raw,dict):lookup=raw.get('mod') or raw.get('modId') or raw.get('mod_id') or lookup
        for n,(path,crop) in enumerate(plan.frame_parts):
            if path in seen:continue
            seen.add(path);frame=plan.frame_start+n
            info=ci._report_sprite_resource_info(index,frame,preferred_sheet=plan.resource_bank,mod_filter=lookup)
            record=ci._item_sprite_record(index,frame,plan.resource_bank,ci._shared_sprite_mod(frame,plan.resource_bank,lookup))
            if record:info=replace(info,origin=record[0].origin,hunk=ci._report_entry_file_hunk(record[0],record[1]),source_label=ci._resource_source_label(record[0].origin),location_status='')
            _resource(builder,info,path=path)
        if plan.message:builder.add_segments(builder.plain('  '+plan.message,role='status'))
    builder.blank();_ufopaedia(builder,index,ident)
    builder.blank();_sounds(builder,index,entry,item_sounds(index,{'type':ident}))
    return builder.build()

def soldier_asset_report(session,index,ident,armor_id,looks=()):
    from .domain_visuals import soldier_sound_sources,soldier_sounds,armor_appearances
    soldier=_entry(session,'soldiers',ident)
    if index is None or soldier is None:return ci.CosmeticsReport()
    # Reuse the full Units armor/corpse/gib/sheet report without pretending this
    # soldier is an entry in units:. The player-effective sounds are below.
    armor_report=ci.cosmetics_report_data_for_row(index,{'armor':armor_id},include_sounds=False)
    builder=ci._CosmeticsReportBuilder(max(0,len(index.resource_roots)-1));builder.set_main_source(soldier.origin)
    _field(builder,soldier,'type',ident,'Soldier')
    armor=index.armors.get(armor_id)
    if armor:
        _field(builder,armor,'type',armor_id,'Selected armor')
        builder.lines.extend(line for line in armor_report.lines if not line.text.startswith('layersDefinition:'))
        for source in armor_report.sources:builder.track(ci.CosmeticOrigin(source.path,source.mod_id,source.mod_name,source.order))
        definitions=armor_appearances(index,armor_id)
        genders={look['gender'] for look in looks}
        layered=[look for look in definitions if look['layered'] and (not genders or look['gender'] in genders)]
        slots={}
        for look in layered:
            for slot,(value,path) in enumerate(zip(look['layers'],look['paths'])):
                if value in (None,'') and not path:continue
                resource=look['resources'][slot]
                slots.setdefault(slot,{}).setdefault(resource,(look['name'],value,path))
        for slot,options in sorted(slots.items()):
            builder.blank();builder.add_segments(builder.plain('Layer '+str(slot)+':',role='group'))
            for resource,(appearance,value,path) in options.items():
                key='layersDefinition.'+appearance+'.'+str(slot)
                origin=ci._field_origin(armor,key)
                record=session.source('armors',armor_id,key)
                hunk=session.physical_field_hunk(record,key)
                builder.add_segments(builder.segment('  '+ci._fmt_value(value),role='group',origin=origin,hunk=hunk))
                info=ci._report_sprite_resource_info(index,resource)
                _resource(builder,info,path=path or '',status='' if path else 'Missing layer resource',indent='    ')
        for look in (() if layered else looks):
            layers=[(slot,value,path) for slot,(value,path) in enumerate(zip(look['layers'],look['paths']))
                    if value not in (None,'') or path]
            if not layers:continue
            builder.blank();builder.add_segments(builder.plain('Appearance: '+look['name']+' ('+(look['gender'] or 'Shared')+')',role='group'))
            for slot,value,path in layers:
                _field(builder,armor,'layersDefinition.'+look['name'] if look['layered'] else 'spriteInv',value,'  Layer '+str(slot))
                prefix=ci._armor_value(armor.node,'layersDefaultPrefix','')
                specific=ci._armor_value(armor.node,'layersSpecificPrefix',{}) or {}
                prefix=specific.get(slot,specific.get(str(slot),prefix)) if isinstance(specific,dict) else prefix
                resource=f'{prefix}__{slot}__{value}' if look['layered'] and value else value
                if slot<len(look.get('resources',())):resource=look['resources'][slot]
                info=ci._report_sprite_resource_info(index,resource) if resource else ci._ReportResourceInfo()
                _resource(builder,info,path=path or '',status='' if path else 'Missing layer resource',indent='    ')
    else:builder.add_segments(builder.plain('Selected armor definition unavailable',role='status'))
    builder.blank();builder.add_segments(builder.plain('Effective soldier sounds (selected armor)'))
    sources=soldier_sound_sources(session,index,{'type':ident,'armor':armor_id})
    sounds=soldier_sounds(session,index,{'type':ident,'armor':armor_id})
    for category,field,values,lookup,owner,record in sources:
        _sounds(builder,index,owner or soldier,{category:sounds[category]})
    builder.add_segments(builder.plain('Aggro: not used by soldiers; Annoyed is a separate response category.',role='status'))
    builder.add_segments(builder.plain('Campaign-specific voice sets/name overrides are not simulated.',role='status'))
    return builder.build()
