"""Localized display-name edits share project history and save transactions."""
from ..io.domain_text import parser, dump, _field_end
from .domain_project import Record, Change, DomainCommand

NAME_EDITS_PATCH_VERSION='1.21.0'
SECTION='@language'

def source_hunk(session,section,ident):
    from .field_history import localized_name
    from ..ui.provenance_legend import SourceHunk
    _,key,origin,hunk=localized_name(session,section,ident)
    if hunk:return SourceHunk(*hunk)
    if origin:return SourceHunk(str(origin.path),0,0)
    return None

def apply_pending_labels(session):
    index=session.units._cosmetics_index
    if index is None:return
    locale=index.selected_language
    index.language_strings=dict(index.language_strings_by_locale.get(locale,{}))
    for c in session.changes.values():
        if c.section==SECTION and c.field==locale:index.language_strings[c.ident]=c.value

def target(session,key,locale,path=None):
    index=session.units._cosmetics_index
    origin=getattr(index,'language_string_origins_by_locale',{}).get(locale,{}).get(key)
    path=path or (str(origin.path) if origin else None)
    candidates=[lf for lf in session.units._loaded_files if isinstance(lf.doc,dict) and isinstance(lf.doc.get(locale),dict)]
    if path is None:
        if len(candidates)!=1:raise ValueError('No unique language destination. Add the translation in a loaded language source before editing this name.')
        path=str(candidates[0].path)
    lf=next((lf for lf in candidates if str(lf.path)==path),None)
    if lf is None:raise ValueError('The owning language source is no longer loaded. Reload before editing this name.')
    session.files[path]=lf
    return Record(path,SECTION,key,0,0,lf.doc[locale],{'loaded':lf,'mod_name':str(getattr(origin,'mod_name',''))})

def prepare_name(session,section,ident,value):
    from .field_history import localized_name
    _,key,_,_=localized_name(session,section,ident)
    if not key:raise ValueError('There is no linked definition to name.')
    locale=str(getattr(session.units._cosmetics_index,'selected_language','') or '')
    if not locale:raise ValueError('Select a loaded language before editing a name.')
    return prepare(session,key,locale,str(value))

def prepare(session,key,locale,value,path=None):
    record=target(session,key,locale,path)
    token=(SECTION,key,locale);before=session.changes.get(token)
    original=record.node.get(key)
    if original is not None and not isinstance(original,str):raise ValueError('This translation is not a text value.')
    after=None if original==value else Change(SECTION,key,locale,str(value),record,original=original)
    if before is None and after is None:return
    return DomainCommand(session,token,before,after)

def patch(text,c):
    from ..io.yaml_io import _splice_replace_scalar_line
    from ruamel.yaml.comments import CommentedMap
    root=parser().load(text);node=root[c.field];lines=text.splitlines(True)
    if getattr(node.anchor,'value',None):raise ValueError('Anchored/aliased language mappings need source review before editing.')
    if node.fa.flow_style():raise ValueError('Flow-style language mappings need source review before editing.')
    newline='\r\n' if '\r\n' in text else '\n'
    if c.ident in node:
        start,col=node.lc.key(c.ident);end=_field_end(lines,start,col)
        if getattr(node[c.ident],'anchor',None) and node[c.ident].anchor.value:
            raise ValueError('Anchored translation needs source review before editing.')
        if end==start+1 and '\n' not in c.value:
            replacement=_splice_replace_scalar_line(lines[start],c.ident,c.value)
            if replacement is not None:
                lines[start]=replacement;return ''.join(lines)
        snippet=dump(CommentedMap({c.ident:c.value})).splitlines(True)
        comment=getattr(node,'ca',None);comment=comment.items.get(c.ident,[None,None,None,None])[2] if comment else None
        if comment and comment.start_mark.line==start:snippet[0]=snippet[0].rstrip('\n')+'  '+comment.value.strip()+'\n'
        lines[start:end]=[' '*col+line.replace('\n',newline) for line in snippet]
    else:
        col=node.lc.col
        start=root.lc.key(c.field)[0]+1
        if node:
            last=max(node.lc.key(k)[0] for k in node);start=_field_end(lines,last,node.lc.key(next(reversed(node)))[1])
        snippet=dump(CommentedMap({c.ident:c.value}))
        if start and not lines[start-1].endswith(('\n','\r')):lines[start-1]+=newline
        lines[start:start]=[' '*max(2,col)+line.replace('\n',newline) for line in snippet.splitlines(True)]
    return ''.join(lines)

def refresh_index(session):
    """Update effective keys/hunks only in committed language sources."""
    from .cosmetics_index import set_cosmetics_language, CosmeticOrigin, _source_block_end
    index=session.units._cosmetics_index
    if index is None:return
    changes=[c for c in session.changes.values() if c.section==SECTION]
    if not changes:return
    paths={c.target.path for c in changes}
    for path in paths:
        lf=session.files[path];lines=lf.raw_text.splitlines()
        for locale,node in lf.doc.items():
            if locale not in index.language_strings_by_locale or not isinstance(node,dict):continue
            strings=index.language_strings_by_locale[locale]
            origins=index.language_string_origins_by_locale.setdefault(locale,{})
            hunks=index.language_string_hunks_by_locale.setdefault(locale,{})
            for key,value in node.items():
                owner=origins.get(key)
                changed=any(c.ident==key and c.field==locale for c in changes)
                if not changed and (owner is None or str(owner.path)!=path):continue
                strings[key]=str(value) if value is not None else ''
                origins[key]=owner if owner and str(owner.path)==path else CosmeticOrigin(path,lf.mod_id,lf.mod_name,lf.order)
                line,col=node.lc.key(key);hunks[key]=(path,line,_source_block_end(lines,line,col))
    set_cosmetics_language(index,index.selected_language)
