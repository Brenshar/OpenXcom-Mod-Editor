"""Manufacture authoring shapes; no campaign availability or profitability model."""
MANUFACTURE_RULES_PATCH_VERSION='1.28.0'

def validate_field(field,value):
    if field in ('requiredItems','requiredCrafts','producedItems','transferTimes'):
        if not isinstance(value,dict) or any(not isinstance(k,str) or not isinstance(v,int) or isinstance(v,bool) for k,v in value.items()):raise ValueError(field+' must map IDs to integer quantities/times')
    if field=='randomProducedItems':
        if not isinstance(value,list) or any(not isinstance(g,list) or len(g)!=2 or not isinstance(g[0],int) or isinstance(g[0],bool) or g[0]<0 or not isinstance(g[1],dict) or any(not isinstance(k,str) or not isinstance(v,int) or isinstance(v,bool) for k,v in g[1].items()) for g in value):raise ValueError('Random outputs require [weight, item-quantity mapping] groups')
    if field in ('space','time','cost','points','listOrder') and (not isinstance(value,int) or isinstance(value,bool)):raise ValueError(field+' must be an integer')
    if field in ('requires','requiresBaseFunc') and (not isinstance(value,list) or any(not isinstance(v,str) for v in value)):raise ValueError(field+' must contain IDs')
