"""Shared item reference image plans, resolved only for the displayed page."""
from dataclasses import replace
from collections import OrderedDict
from ..model.relationships import relationships
from ..model.domain_visuals import unit_inventory,unit_row
from ..model import cosmetics_index as ci

ITEM_CONTEXT_PATCH_VERSION='1.21.0'

def compatible_plans(session,index,ident):
    context=relationships(session).item_ammunition(ident)
    entry=index.items.get(ident);battle_type=entry.node.get('battleType') if entry else None
    reverse=battle_type==2
    rows=context['accepted_by'] if reverse else context['accepts']
    if not rows and not reverse:rows=context['accepted_by'];reverse=bool(rows)
    groups=OrderedDict()
    for row in rows:groups.setdefault(row[1],[]).append(row)
    plans=[]
    for number,(target,refs) in enumerate(groups.items()):
        fields=', '.join(dict.fromkeys(r[3] for r in refs));title=ci._item_display_name(index,target)
        p=ci._item_preview_for_item_id(index,target,title=title,slot=f'weapon_col_{number}_row_0',source=fields)
        if p.visual_state=='UNAVAILABLE':p=replace(p,box_size=(32,48),display_size=(32,48))
        # Metadata/missing-art references still receive a card.
        plans.append(replace(p,layout_group='weapon',layout_col=number,layout_row=0,column_header='Compatible firearms' if reverse else 'Ammunition',navigation_targets=(('items',target,title),),subject_id=target,subject_text=ci._language_name(index,title) or title or target,note=(p.note+'\n'+fields).strip()))
    return plans

def carrier_entries(session,ident):
    context=relationships(session).item_context(ident);grouped=OrderedDict()
    for kind in ('users','corpses'):
        for row in context[kind]:grouped.setdefault((row[0],row[1],row[5] if row[4]=='armors' else ''),[]).append((kind,row))
    return tuple(grouped.items())

def carrier_plans(session,index,ident,entries=None):
    plans=[]
    for owner,refs in (carrier_entries(session,ident) if entries is None else entries):
        section,target=owner[:2]
        row=unit_row(session,target) if section=='units' else {'type':target,'armor':relationships(session).node('soldiers',target).get('armor','')}
        # Use the effective armor reference, including unsaved unit edits.
        if section=='units':row=dict(row,armor=relationships(session).node('units',target).get('armor',row.get('armor','')))
        owner_armors=list(dict.fromkeys(item[5] for kind,item in refs if item[4]=='armors'))
        if owner_armors:row=dict(row,armor=owner_armors[0])
        p=unit_inventory(index,row)
        notes='\n'.join(dict.fromkeys(('Corpse of' if kind=='corpses' else item[2])+' — '+item[3] for kind,item in refs))
        name=relationships(session).title(section,target)
        p=replace(p,title=('Corpse of: ' if any(k=='corpses' for k,_ in refs) else '')+name,subject_id=target,subject_text=name,note=notes,slot='carrier',visual_state=p.visual_state if p.path or p.image_paths else 'UNAVAILABLE')
        plans.append((section,target,p))
    return plans
