"""Shared OXCE semantic-default resolver plus per-load soldier stat-cap fallback.

Presentation values are kept separate from source/effective ruleset nodes.
The pinned engine catalogue and coverage evidence live in engine_defaults.
"""
from .domain_project import MISSING,get
DOMAIN_VALUES_PATCH_VERSION='1.25.0'

from .engine_defaults import DEFAULTS,resolve

def training_fallbacks(session,ident,effective):
    """Follow the engine's per-load statCaps -> trainingStatCaps fallback.

    A child's partial trainingStatCaps must not erase a fallback established
    by an earlier source or parent. This presentation cache follows effective
    node identity and is bounded independently of the loaded source registry.
    """
    cache=getattr(session,'_training_fallback_cache',None)
    if cache is None:cache={};session._training_fallback_cache=cache
    key=(id(session.records),id(effective),ident)
    if key in cache:return cache[key][1]
    values={}
    def apply(record,node,seen):
        if id(node) in seen:return
        seen=seen|{id(node)};parent=node.get('refNode')
        if isinstance(parent,dict):apply(record,parent,seen)
        elif isinstance(parent,str):
            for template in session.records.get(('soldiers',parent),()):
                if template.path==record.path:apply(template,session._mutated(template),seen)
        caps=node.get('trainingStatCaps') if 'trainingStatCaps' in node else node.get('statCaps')
        if isinstance(caps,dict):
            for field,value in caps.items():
                # UnitStats::merge ignores zero components.
                if isinstance(value,(int,float)) and value:values[field]=value
    for record in session.records.get(('soldiers',ident),()):apply(record,session._mutated(record),set())
    cache[key]=(effective,values)
    while len(cache)>128:cache.pop(next(iter(cache)))
    return values
