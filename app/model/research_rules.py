"""Engine-aware research overlays and authoring checks (v1.13.0)."""
from copy import deepcopy

RESEARCH_RULES_PATCH_VERSION='1.20.0_tags_manufacturing'
LISTS=set('dependencies requires unlocks disables reenables getOneFree requiresBaseFunc spawnedItemList increaseCounter decreaseCounter'.split())
FLAGS=set('needItem destroyItem returnsItem sequentialGetOneFree repeatable unlockFinalMission'.split())
NUMBERS=set('cost points listOrder spawnedItemCount'.split())

def tag(value):
    return str(getattr(getattr(value,'tag',None),'value',''))

def overlay(old,value):
    """Preserve OXCE list/map add/remove intent before converting ruamel nodes."""
    from ..io.domain_text import plain
    operation=tag(value)
    if operation in ('!add','!remove') and isinstance(value,list):
        result=deepcopy(old) if isinstance(old,list) else []
        if operation=='!add':result.extend(plain(value))
        else:result=[v for v in result if v not in value]
        return result
    if operation in ('!add','!remove') and isinstance(value,dict):
        result=deepcopy(old) if isinstance(old,dict) else {}
        for key,child in value.items():
            if operation=='!remove':result.pop(str(key),None)
            else:result[str(key)]=overlay(result.get(str(key)),child)
        return result
    return plain(value)

def effective(session,records,section='research'):
    result={};origins={}
    def apply(node,record,seen):
        if id(node) in seen:raise ValueError('Cyclic research refNode inheritance')
        seen=seen|{id(node)};parent=node.get('refNode')
        if isinstance(parent,str):
            parent_record=next((r for r in session.records.get((section,parent),[]) if r.path==record.path),None)
            if parent_record:apply(session._mutated(parent_record),parent_record,seen)
        elif isinstance(parent,dict):
            from .domain_schema import IDENTITY
            parent_id=str(parent.get(IDENTITY[section],''))
            parent_record=next((r for r in session.records.get((section,parent_id),[]) if r.path==record.path and r.node is parent),record)
            apply(session._mutated(parent_record) if parent_record is not record else parent,parent_record,seen)
        for field,value in node.items():
            if field=='refNode':continue
            if field=='tags' and isinstance(value,dict):
                dest=result.setdefault('tags',{})
                if not isinstance(dest,dict):dest={};result['tags']=dest
                for key,leaf in value.items():dest[key]=overlay(dest.get(key),leaf);origins['tags.'+str(key)]=record
                origins['tags']=record
            else:result[str(field)]=overlay(result.get(str(field)),value);origins[str(field)]=record
    for record in records:apply(session._mutated(record),record,set())
    return result,origins

def validate(node):
    errors=[]
    for key in LISTS:
        if key in node and (not isinstance(node[key],list) or any(not isinstance(v,str) or not v for v in node[key])):
            errors.append(key+' must be a list of IDs')
    for key in FLAGS:
        if key in node and not isinstance(node[key],bool):errors.append(key+' must be true or false')
    for key in NUMBERS:
        if key in node and (not isinstance(node[key],int) or isinstance(node[key],bool)):errors.append(key+' must be an integer')
    cost=node.get('cost',0)
    if isinstance(cost,int) and cost<0:errors.append('cost must not be negative')
    if node.get('requires') and cost!=0:errors.append('Research with requires must have cost 0 (indirect discovery)')
    groups=node.get('getOneFreeProtected',{})
    if not isinstance(groups,dict) or any(not isinstance(k,str) or not isinstance(v,list) or any(not isinstance(i,str) for i in v) for k,v in groups.items()):
        errors.append('getOneFreeProtected must map prerequisite IDs to lists of bonus topic IDs')
    return errors
