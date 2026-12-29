"""Physical field layers and localized names from existing loaded indexes."""
from collections import OrderedDict
from dataclasses import dataclass
from .domain_project import MISSING
FIELD_HISTORY_PATCH_VERSION='1.21.0'

@dataclass(frozen=True)
class FieldLayer:
    path:str
    line:int
    value:object
    mod:str
    effective:bool=False

def history(session,section,ident,field):
    from ..ui.source_yaml import FieldSource,physical
    node,origins=session.effective(section,ident)
    key=(id(session.records),id(node),section,ident,field)
    cache=getattr(session,'_field_history_cache',None)
    if cache is None:cache=OrderedDict();session._field_history_cache=cache
    if key in cache:cache.move_to_end(key);return cache[key][1]
    effective=session.source(section,ident,field);dest=physical(FieldSource(effective.path,effective.node),field) if effective else None
    target=(effective.path,dest[1]) if effective and dest else None
    layers=OrderedDict();seen=set()
    def visit(record,current):
        if not isinstance(current,dict) or id(current) in seen:return
        seen.add(id(current));parent=current.get('refNode')
        if isinstance(parent,dict):visit(record,parent)
        elif isinstance(parent,str):
            for template in session.records.get((section,parent),()):
                if template.path==record.path:visit(template,template.node)
        found=physical(FieldSource(record.path,current),field)
        if found and found[1] is not None:
            value,line,_=found;token=record.path,line
            layers[token]=FieldLayer(record.path,line,value,str(record.info.get('mod_name') or record.info.get('mod_id') or ''),token==target)
    for record in session.records.get((section,ident),()):visit(record,record.node)
    result=tuple(reversed(tuple(layers.values())));cache[key]=(node,result)
    while len(cache)>128:cache.popitem(last=False)
    return result

def localized_name(session,section,ident):
    index=session.units._cosmetics_index
    if not ident:return '', '', None, None
    key=ident if section=='units' else session.value(section,ident,'name')
    key=ident if key is MISSING else str(key)
    strings=getattr(index,'language_strings',{}) or {};name=str(strings.get(key,key))
    origin=(getattr(index,'language_string_origins',{}) or {}).get(key)
    selected=str(getattr(index,'selected_language','') or '')
    hunk=(getattr(index,'language_string_hunks',{}) or {}).get(key)
    if hunk is None:hunk=(getattr(index,'language_string_hunks_by_locale',{}) or {}).get(selected,{}).get(key)
    locale=str(getattr(index,'selected_language','') or '')
    pending=session.changes.get(('@language',key,locale))
    if pending:name=pending.value
    return name,key,origin,hunk

def name_tooltip(session,section,ident):
    name,key,origin,hunk=localized_name(session,section,ident)
    rows=[name,'Language key: '+key]
    pending=session.changes.get(('@language',key,str(getattr(session.units._cosmetics_index,'selected_language','') or '')))
    if pending:rows.append('Pending translation edit: '+pending.target.path)
    rows.append('Editing changes this translation wherever its key is used.')
    if origin:
        rows.append(str(origin.mod_name or origin.mod_id));rows.append(str(origin.path))
        if hunk:rows.append('Line '+str(hunk[1]+1))
    else:rows.append('No translation loaded for the selected language; showing the key.')
    return '\n'.join(rows)
