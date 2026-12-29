"""Item projectile/impact frame strips using the existing sprite resolver."""
from dataclasses import replace
from . import cosmetics_index as ci

ITEM_EFFECTS_PATCH_VERSION='1.28.0'


from .vapor_preview import authored

def _defaulted(entry,field):
    resolver=getattr(entry.node,'is_engine_default',None)
    return bool(resolver(field)) if callable(resolver) else ci._value(entry.node,field) is None

def ammo_groups(index,entry):
    """Loaded ammo slots, with nested slot 0 replacing compatibleAmmo."""
    slots=ci._value(entry.node,'ammo') or {};slots=slots if isinstance(slots,dict) else {}
    grouped={}
    for slot in range(4):
        config=slots.get(slot,slots.get(str(slot),{}));config=config if isinstance(config,dict) else {}
        values=config.get('compatibleAmmo',ci._value(entry.node,'compatibleAmmo') if slot==0 else ()) or ()
        if isinstance(values,str):values=[values]
        if not isinstance(values,(list,tuple)):values=()
        modes=[]
        for mode in ('Aimed','Snap','Auto','Melee'):
            action=ci._value(entry.node,'conf'+mode) or {}
            if not isinstance(action,dict):continue
            default=-1 if mode=='Melee' and ci._value(entry.node,'battleType')!=3 else 0
            if action.get('ammoSlot',default)==slot:
                name=action.get('name') or mode
                modes.append(ci._language_name(index,name) or name)
        label='slot '+str(slot)+(' / '+', '.join(modes) if modes else '')
        for value in values:
            if isinstance(value,str):
                labels=grouped.setdefault(value,[])
                if label not in labels:labels.append(label)
    return tuple(grouped.items())

def _strip(index,entry,ident,title,field,sheet,count,multiplier=1,frame_offset=0):
    raw=ci._value(entry.node,field)
    if raw is None:return None
    try:start=int(raw.get('index') if isinstance(raw,dict) else raw)
    except (ValueError,TypeError,OverflowError):return ci.CosmeticPreviewImage(title,None,slot='effect_'+field,visual_state='ERROR',message='Invalid sprite reference',reference_key=field,reference_value=str(raw))
    if start<0:return None
    lookup,_=ci._item_sprite_lookup_mod(entry,field)
    if isinstance(raw,dict):lookup=raw.get('mod') or raw.get('modId') or raw.get('mod_id') or lookup
    count=max(1,min(1024,int(count)));parts=[];missing=[]
    for n in range(count):
        path,crop,note=ci._item_sprite_frame(index,start*multiplier+frame_offset+n,sheet,lookup)
        if not path:missing.append(start*multiplier+frame_offset+n)
        parts.append((path,crop))
    native=(3,3) if sheet in ('Projectiles','UnderwaterProjectiles') else (128,64) if sheet=='X1.PCK' else (32,40)
    if missing:
        return ci.CosmeticPreviewImage(title,None,slot='effect_'+field,visual_state='ERROR',message='Unresolved '+sheet+' frames: '+', '.join(map(str,missing[:8])),reference_key=field,reference_value=ci._preview_reference_text(raw),subject_id=ident,subject_text=ci._language_name(index,ci._item_display_name(index,ident)) or ident,note='Source: '+sheet,resource_bank=sheet,frame_start=start*multiplier+frame_offset,frame_count=count,box_size=(native[0]*count,native[1]),display_size=(native[0]*count,native[1]))
    width=sum(crop[2] if crop else native[0] for _,crop in parts);height=max(crop[3] if crop else native[1] for _,crop in parts)
    return ci.CosmeticPreviewImage(title,parts[0][0],slot='effect_'+field,frame_parts=tuple(parts),image_paths=tuple(p for p,_ in parts),composite_layout='frameStrip',box_size=(width,height),display_size=(width,height),reference_key=field,reference_value=ci._preview_reference_text(raw),subject_id=ident,subject_text=ci._language_name(index,ci._item_display_name(index,ident)) or ident,resource_source_label=ci._sprite_source_label(index,start*multiplier+frame_offset,sheet,lookup),note=f'{sheet} [{start*multiplier+frame_offset}–{start*multiplier+frame_offset+count-1}]',resource_bank=sheet,frame_start=start*multiplier+frame_offset,frame_count=count)

def item_effect_previews(index,ident,*,include_ammo=True,depth=0,ammo_id=None):
    """Configured art, resolved by damage owner and attack path, never a name guess."""
    weapon=index.items.get(ident)
    if weapon is None:return []
    groups={}
    def val(entry,key,default=None):return ci._value(entry.node,key,default)
    def supplied(entry,key):
        if not authored(entry,key):return False
        raw=val(entry,key)
        number=raw.get('index') if isinstance(raw,dict) else raw
        return number != -1
    def name(entry):return ci._language_name(index,ci._item_display_name(index,entry.id)) or entry.id
    def add(owner,kind,candidates,sheet,default_count,underwater=False):
        chosen=None;count=-1
        for entry,field,count_field in candidates:
            raw_count=val(entry,count_field,-1)
            if isinstance(raw_count,int) and raw_count>0:count=raw_count
            if supplied(entry,field):chosen=(entry,field)
        if chosen is None:return
        entry,field=chosen
        frames=count if count>0 else default_count
        plan=_strip(index,entry,entry.id,kind,field,sheet,frames,35 if field=='bulletSprite' else 1,-frames if depth and underwater else 0)
        if plan is None:return
        marker=(kind,plan.resource_bank,plan.frame_start,plan.frame_count,plan.frame_parts,plan.message,plan.reference_value)
        if marker not in groups:groups[marker]=[plan,[],[]]
        names,targets=groups[marker][1:]
        label=name(owner)
        if label not in names:names.append(label)
        target=('items',owner.id,label)
        if target not in targets:targets.append(target)
    def area(entry,miss=False):
        if miss or val(entry,'battleType')==3:return False
        radius=val(entry,'blastRadius',-1 if val(entry,'damageType') in (2,3,6,9) else 0)
        alter=val(entry,'damageAlter',{})
        if isinstance(alter,dict):radius=alter.get('FixRadius',radius)
        return isinstance(radius,(int,float)) and not isinstance(radius,bool) and radius!=0
    ammunition=ammo_groups(index,weapon) if include_ammo else ()
    missing=[]
    context_ids=[ammo_id] if ammo_id else [key for key,_ in ammunition] if ammunition else [ident]
    contexts=[index.items[key] for key in context_ids if key in index.items]
    for key in context_ids:
        if key not in index.items:
            label=ci._language_name(index,key) or key
            missing.append(ci.CosmeticPreviewImage('Ammo impact — '+label,None,slot='effect_hitAnimation',visual_state='ERROR',message='Ammunition definition is not loaded',subject_id=key,navigation_targets=(('items',key,label),)))
    # Explicit self-powered firing actions may coexist with external ammunition.
    if ammunition and any(isinstance(val(weapon,'conf'+mode),dict) and val(weapon,'conf'+mode).get('ammoSlot')==-1 for mode in ('Aimed','Snap','Auto','Use')):contexts.append(weapon)
    for damage in contexts:
        if damage is None:continue
        projectile=damage if supplied(damage,'bulletSprite') else weapon
        add(damage,'Projectile',[(projectile,'bulletSprite','__none')],'UnderwaterProjectiles' if depth else 'Projectiles',35)
        # Melee weapons do not use ordinary hitAnimation. Psi amps also expose
        # their BA_USE path, which can produce an ordinary hit or an explosion.
        if val(damage,'battleType')!=3:
            add(damage,'Explosion' if area(damage) else 'Ammo impact',[(damage,'hitAnimation','hitAnimFrames')],'X1.PCK' if area(damage) else 'SMOKE.PCK',8 if area(damage) else 10,area(damage))
            if supplied(damage,'hitMissAnimation'):
                add(damage,'Ammo miss',[(damage,'hitAnimation','hitAnimFrames'),(damage,'hitMissAnimation','hitMissAnimFrames')],'SMOKE.PCK',10)
    # Melee takes weapon art, then an applicable melee-ammo override. A normal
    # firearm's melee action is self-powered unless confMelee chooses a slot.
    melee_config=val(weapon,'confMelee',{})
    melee_slot=melee_config.get('ammoSlot',0 if val(weapon,'battleType')==3 else -1) if isinstance(melee_config,dict) else -1
    melee_owners=[weapon]
    if isinstance(melee_slot,int) and not isinstance(melee_slot,bool) and melee_slot>=0 and include_ammo:
        slots=val(weapon,'ammo',{});slots=slots if isinstance(slots,dict) else {}
        config=slots.get(melee_slot,slots.get(str(melee_slot),{}));config=config if isinstance(config,dict) else {}
        ids=config.get('compatibleAmmo',val(weapon,'compatibleAmmo',()) if melee_slot==0 else ()) or ()
        if isinstance(ids,str):ids=[ids]
        if not isinstance(ids,(list,tuple)):ids=()
        melee_owners=[index.items[i] for i in ids if isinstance(i,str) and i in index.items] or [weapon]
    for owner in melee_owners:
        chain=[(weapon,'meleeAnimation','meleeAnimFrames')]+([(owner,'meleeAnimation','meleeAnimFrames')] if owner is not weapon else [])
        add(owner,'Melee impact',chain,'HIT.PCK',4)
        misses=[(weapon,'meleeMissAnimation','meleeMissAnimFrames')]+([(owner,'meleeMissAnimation','meleeMissAnimFrames')] if owner is not weapon else [])
        if any(supplied(e,f) for e,f,_ in misses):add(owner,'Melee miss',chain+misses,'HIT.PCK',4)
    if val(weapon,'battleType')==9 or supplied(weapon,'psiAnimation') or supplied(weapon,'psiMissAnimation'):
        chain=[(weapon,'meleeAnimation','meleeAnimFrames'),(weapon,'psiAnimation','psiAnimFrames')]
        add(weapon,'Psi impact',chain,'HIT.PCK',4)
        misses=[(weapon,'meleeMissAnimation','meleeMissAnimFrames'),(weapon,'psiMissAnimation','psiMissAnimFrames')]
        if any(supplied(e,f) for e,f,_ in misses):add(weapon,'Psi miss',chain+misses,'HIT.PCK',4)
    return [replace(plan,title=marker[0]+' — '+', '.join(names),subject_text='',navigation_targets=tuple(targets)) for marker,(plan,names,targets) in groups.items()]+missing
