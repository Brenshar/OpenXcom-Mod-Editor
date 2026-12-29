"""Generic assigned-tag discovery and authored documentation associations."""
import re
from collections import defaultdict
TAG_CATALOG_PATCH_VERSION='1.20.0_tags_manufacturing'

def path_parts(field):
    # A tag name is an opaque symbol, including any dots it contains.
    return ['tags',field[5:]] if field.startswith('tags.') else field.split('.')

def tag_field(field):return field.removeprefix('_armor.').startswith('tags.')

def assigned(session):
    stamp=(id(session.records),tuple((key,id(c)) for key,c in session.changes.items() if key[2]=='tags' or key[2].startswith('tags.')))
    if getattr(session,'_assigned_tags_stamp',None)==stamp:return session._assigned_tags
    found=defaultdict(set)
    # Loaded source records include non-editor owners (e.g. soldier bonuses).
    for info in session.infos:
        for section,nodes in info['loaded'].doc.items():
            if not isinstance(nodes,list):continue
            for node in nodes:
                if isinstance(node,dict) and isinstance(node.get('tags'),dict):found[str(section)].update(map(str,node['tags']))
    for (section,ident,field),change in session.changes.items():
        if change.remove:continue
        if field=='tags' and isinstance(change.value,dict):found[section].update(map(str,change.value))
        elif field.startswith('tags.'):found[section].add(field[5:])
    session._assigned_tags_stamp=stamp;session._assigned_tags={s:tuple(sorted(keys,key=str.casefold)) for s,keys in found.items()}
    return session._assigned_tags

def documentation(session,field):
    key=field.removeprefix('_armor.').removeprefix('tags.')
    index=session.units._cosmetics_index;strings=getattr(index,'language_strings',{}) or {}
    names=tuple(sorted({k for keys in assigned(session).values() for k in keys}))
    stamp=(id(session.records),id(strings),getattr(index,'selected_language',''),names,tuple((k,id(c)) for k,c in session.changes.items() if k[0]=='ufopaedia'))
    if getattr(session,'_tag_docs_stamp',None)!=stamp:
        docs=defaultdict(list);wanted=set(names)
        opaque=[name for name in names if re.search(r'\W',name)]
        symbols=re.compile(r'(?<!\w)(?:'+'|'.join(re.escape(name) for name in sorted(opaque,key=len,reverse=True))+r')(?!\w)') if opaque else None
        def strings_in(value):
            if isinstance(value,str):yield value
            elif isinstance(value,dict):
                for child in value.values():yield from strings_in(child)
            elif isinstance(value,list):
                for child in value:yield from strings_in(child)
        for ident in session.ids('ufopaedia'):
            node=session.effective('ufopaedia',ident)[0]
            refs=list(strings_in({k:v for k,v in node.items() if k not in ('refNode','requires','disabledBy')}))
            title=str(strings.get(str(node.get('title',ident)),node.get('title',ident)))
            text='\n'.join(dict.fromkeys(str(strings.get(v,v)) for v in refs if v!=ident))
            content=ident+'\n'+'\n'.join(refs)+'\n'+text
            identifiers=set(re.findall(r'[\w]+',content))
            if symbols:identifiers.update(symbols.findall(content))
            record=session.default_target('ufopaedia',ident,'id')
            item=(ident,title,text[:4000],record)
            for token in identifiers & wanted:docs[token].append(item)
            # Exact opaque identifiers may contain punctuation.
            for token in set(refs+[ident]) & wanted:docs[token].append(item)
        session._tag_docs=docs;session._tag_docs_stamp=stamp
    matches=[];seen=set()
    for ident,title,text,record in session._tag_docs.get(key,()):
        if ident in seen:continue
        seen.add(ident);matches.append((ident,title,text,record,'Article identifier' if ident==key else 'Article reference / mention'))
    direct=str(strings.get(key,'')).strip()
    return direct,tuple(matches)

def tooltip(session,field):
    key=field.removeprefix('_armor.').removeprefix('tags.')
    direct,articles=documentation(session,field);rows=['Tag: '+key]
    if direct and direct!=key:rows.append(direct)
    for ident,title,text,record,kind in articles[:6]:
        rows.append(kind+': '+title+' ['+ident+']')
        if text:rows.append(text[:1400])
    return '\n'.join(rows)
