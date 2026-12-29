"""Original loaded YAML excerpts, shared by all read-only source panels."""
from collections import OrderedDict
from dataclasses import dataclass
import re

RAW_SOURCE_PATCH_VERSION='1.16.1_original_yaml_source'

@dataclass(frozen=True)
class SourceEntry:
    path:str
    section:str
    ident:str
    position:int
    node:object
    loaded:object

@dataclass
class SourceDocument:
    text:str
    fields:dict
    hunks:dict
    owners:dict

def _state(session):
    state=getattr(session,'_raw_source_state',None)
    stamp=(id(session.files),getattr(session,'_stamp',None))
    if state is None or state['stamp']!=stamp:
        state={'stamp':stamp,'files':OrderedDict(),'documents':OrderedDict()}
        session._raw_source_state=state
    return state

def _file(session,path,section):
    loaded=session.files.get(str(path))
    if loaded is None:return None
    raw=loaded.raw_text;state=_state(session);cache=state['files'];key=(str(path),id(raw))
    if key not in cache:
        cache[key]=(raw,raw.splitlines(),{})
        while len(cache)>32 or len(cache)>1 and sum(len(v[0]) for v in cache.values())>16*1024*1024:cache.popitem(last=False)
    cache.move_to_end(key);raw,lines,sections=cache[key]
    if section in sections:return sections[section]
    from ..model.domain_schema import IDENTITY
    identity=IDENTITY.get(section,'name')
    seq=loaded.doc.get(section,[])
    if not isinstance(seq,list):seq=[]
    section_ends=[]
    for name in loaded.doc:
        try:section_ends.append(loaded.doc.lc.key(name)[0])
        except (AttributeError,KeyError,TypeError):pass
    entries=[];spans={}
    for pos,node in enumerate(seq):
        if not isinstance(node,dict):continue
        try:start=int(seq.lc.item(pos)[0])
        except (AttributeError,KeyError,TypeError):continue
        following=[]
        for next_pos in range(pos+1,len(seq)):
            try:following.append(int(seq.lc.item(next_pos)[0]));break
            except (AttributeError,KeyError,TypeError):pass
        end=min([n for n in section_ends+following if n>start]+[len(lines)])
        if following and following[0]==start:end=start+1
        ident=node.get(identity,'')
        if section not in IDENTITY:ident=ident or node.get('type') or node.get('id') or ''
        entry=SourceEntry(str(path),section,str(ident),pos,node,loaded)
        entries.append(entry);spans[pos]=(start,end,entry)
    result=(raw,lines,entries,spans);sections[section]=result
    return result

def entries_for(session,section,ident,path=''):
    records=session.records.get((section,str(ident)),())
    result=[]
    for record in records:
        if path and str(record.path)!=str(path):continue
        data=_file(session,record.path,section)
        if data:
            if record.position in data[3]:result.append(data[3][record.position][2])
    # Spawn-location metadata includes known loaded terrain paths. Resolve only
    # that file/section, never enumerate project files or parse disk YAML here.
    if not result and path:
        data=_file(session,path,section)
        if data:result=[e for e in data[2] if e.ident==str(ident)]
    return result

def _with_templates(session,entry,seen):
    key=(entry.path,entry.section,entry.position)
    if key in seen:return []
    seen.add(key);result=[];ref=entry.node.get('refNode')
    data=_file(session,entry.path,entry.section)
    if data and isinstance(ref,dict):
        parent=next((e for e in data[2] if e.node is ref and e.position!=entry.position),None)
        if parent:result.extend(_with_templates(session,parent,seen))
    elif isinstance(ref,str):
        for parent in entries_for(session,entry.section,ref,entry.path):
            if parent.position!=entry.position:result.extend(_with_templates(session,parent,seen))
    result.append(entry);return result

def _fields(lines):
    result={};stack=[];last='';scalar=None
    for n,line in enumerate(lines):
        indent=len(line)-len(line.lstrip())
        if scalar is not None:
            if not line.strip() or indent>scalar:result[n]=last;continue
            scalar=None
        m=re.match(r'^(\s*)(-\s+)?([^\s#:\[\]{},]+)\s*:(.*)$',line)
        if m:
            col=len(m[1])+len(m[2] or '')
            while stack and stack[-1][0]>=col:stack.pop()
            key=m[3].strip('\"\'');last='.'.join([s[1] for s in stack]+[key])
            rest=m[4].split('#',1)[0].strip()
            if not rest:stack.append((col,key))
            if re.fullmatch(r'[|>][+\-\d]*',rest):scalar=col
        result[n]=last
    return result

def source_document(session,requests,*,templates=True):
    """requests: (section,id,fields-or-None,optional-path). No synthesized YAML."""
    requested=OrderedDict()
    for section,ident,fields,path in requests:
        for entry in entries_for(session,section,ident,path):
            chain=_with_templates(session,entry,set()) if templates else [entry]
            for owner in chain:
                key=(owner.path,owner.section,owner.position)
                if key not in requested:requested[key]=[owner,None if fields is None else set(fields)]
                elif fields is None:requested[key][1]=None
                elif requested[key][1] is not None:requested[key][1].update(fields)
    signature=tuple((k,id(e.loaded.raw_text),None if fields is None else tuple(sorted(fields))) for k,(e,fields) in requested.items())
    cache=_state(session)['documents']
    if signature in cache:cache.move_to_end(signature);return cache[signature]
    lines=[];mapping={};hunks={};owners={};used=set()
    for entry,fields in requested.values():
        data=_file(session,entry.path,entry.section)
        if not data:continue
        raw,source,_,spans=data;start,end=spans[entry.position][:2]
        local=_fields(source[start:end]);selected=set(range(start,end))
        if fields is not None:
            selected=set()
            from ..model.domain_schema import IDENTITY
            from ..io.domain_text import _field_end
            identity=IDENTITY.get(entry.section,'name')
            roots={f.split('.')[0] for f in fields}|{identity,'refNode'}
            if entry.section not in IDENTITY:roots.update(k for k in ('name','type','id') if k in entry.node)
            # Keep the original entry opener, anchors and identity line.
            selected.add(start)
            for field in roots:
                if field not in entry.node:continue
                try:line,col=entry.node.lc.key(field)
                except (AttributeError,KeyError,TypeError):continue
                if not start<=line<end:continue
                selected.update(range(line,min(end,_field_end(source,line,col))))
        indices=[n for n in sorted(selected) if (entry.path,n) not in used]
        if not indices:continue
        if lines and lines[-1]!='':lines.append('')
        previous=None
        for line in indices:
            if previous is not None and line>previous+1 and lines[-1]!='':lines.append('')
            number=len(lines);lines.append(source[line]);mapping[number]=local.get(line-start,'')
            hunks[number]=(entry.path,line,line);owners[number]=(entry.section,entry.ident,mapping[number])
            used.add((entry.path,line));previous=line
    doc=SourceDocument('\n'.join(lines)+('\n' if lines else ''),mapping,hunks,owners)
    cache[signature]=doc
    while len(cache)>32 or sum(len(d.text) for d in cache.values())>2*1024*1024:cache.popitem(last=False)
    return doc

def definition_document(session,section,ident):
    return source_document(session,[(section,ident,None,'')])

def pending_notice(session,section,ident):
    count=sum(key[:2]==(section,ident) for key in session.changes)
    if section=='units':
        row=next((r for r in session.units._rows if str(r.get('type',''))==str(ident)),None)
        if row is not None:count+=len(session.units._row_pending_keys(row))
    return 'Loaded source shown; unsaved edits remain in the datasheet.' if count else ''
