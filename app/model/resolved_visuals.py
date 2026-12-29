"""Read-only lazy default overlays for existing preview indexes, v1.25.0."""
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import replace
from . import cosmetics_index as ci
from .engine_defaults import resolve
from .domain_project import MISSING

RESOLVED_VISUALS_PATCH_VERSION='1.29.0'

def authored_index(index):
    """A report-only view; preview indexes keep their lazy engine fallbacks."""
    from copy import copy
    class Entries(Mapping):
        def __init__(self, base): self.base=base
        def __len__(self): return len(self.base)
        def __iter__(self): return iter(self.base)
        def __getitem__(self, key):
            entry=self.base[key]
            return replace(entry,node=entry.node.raw) if isinstance(entry.node,DefaultNode) else entry
    if index is None:return None
    result=copy(index)
    for name in ('items','armors','units'):
        entries=getattr(index,name,None)
        if isinstance(entries,Mapping):setattr(result,name,Entries(entries))
    return result

class DefaultNode(dict):
    def __init__(self,node,session,section,ident):
        super().__init__(node);self.raw=dict(node);self.session=session;self.section=section;self.ident=ident
    def _provided(self,key):
        return ci._value(self.raw,key,MISSING)
    def is_engine_default(self,key):
        return self._provided(key) is MISSING and resolve(self.session,self.section,self.ident,key)[1] in ('engine_default','compatibility')
    def get(self,key,default=None):
        if not isinstance(key,str):return self.raw.get(key,default)
        value=self._provided(key)
        if value is MISSING:value=resolve(self.session,self.section,self.ident,key)[0]
        return default if value is MISSING else value
    def __missing__(self,key):
        value=self.get(key,MISSING)
        if value is MISSING:raise KeyError(key)
        return value
    def __contains__(self,key):return self.get(key,MISSING) is not MISSING

class DefaultEntries(Mapping):
    def __init__(self,base,session,section):
        self.base=base;self.session=session;self.section=section;self.cache=OrderedDict()
    def __len__(self):return len(self.base)
    def __iter__(self):return iter(self.base)
    def __getitem__(self,key):
        entry=self.base[key]
        cached=self.cache.get(key)
        if cached and cached[0] is entry:
            self.cache.move_to_end(key);return cached[1]
        result=replace(entry,node=DefaultNode(entry.node,self.session,self.section,str(key)))
        self.cache[key]=(entry,result);self.cache.move_to_end(key)
        while len(self.cache)>128:self.cache.popitem(last=False)
        return result
