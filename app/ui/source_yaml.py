"""Composite YAML presentation and source-preserving field serialization.

Composite fields retain effective values, styles and owning source locations.
"""
from ..model.tag_catalog import path_parts
from copy import deepcopy
from dataclasses import dataclass
from collections import OrderedDict
from io import StringIO
import re
from ..io.domain_text import plain, parser, _field_end

SOURCE_YAML_PATCH_VERSION = '1.29.0'
@dataclass(frozen=True)
class FieldSource:
    path: str
    node: object

def physical(source, field):
    """Resolve an actual key location, including embedded refNode templates."""
    if source is None:
        return None
    def find(node, parts, seen):
        if id(node) in seen:
            return None
        seen=seen|{id(node)}
        if isinstance(node, dict):
            key=parts[0]
            if key not in node and key.isdigit() and int(key) in node:key=int(key)
            if key in node:
                try:
                    line,col=node.lc.key(key)
                except (AttributeError, KeyError, TypeError):
                    line=col=None
                if len(parts)==1:
                    return (node[key],line,col)
                result=find(node[key],parts[1:],seen)
                if result:return result
            ref=node.get('refNode')
            if isinstance(ref,dict):return find(ref,parts,seen)
        elif isinstance(node,(list,tuple)) and parts[0].isdigit():
            n=int(parts[0])
            if n<len(node):
                try:line,col=node.lc.item(n)
                except (AttributeError,KeyError,TypeError):line=col=None
                return (node[n],line,col) if len(parts)==1 else find(node[n],parts[1:],seen)
        return None
    return find(source.node,path_parts(field),set())

def _styled(value, template):
    """Retain a collection's flow style, order and scalar quote styles."""
    if isinstance(value,dict):
        dest=deepcopy(template) if isinstance(template,dict) else {}
        for key in list(dest):
            if key not in value:del dest[key]
        for key,child in value.items():dest[key]=_styled(child,dest.get(key))
        return dest
    if isinstance(value,list):
        dest=deepcopy(template) if isinstance(template,list) else []
        while len(dest)>len(value):dest.pop()
        for n,child in enumerate(value):
            if n<len(dest):dest[n]=_styled(child,dest[n])
            else:dest.append(deepcopy(child))
        return dest
    if template is not None and plain(template)==plain(value):
        return deepcopy(template)
    if isinstance(value,str) and isinstance(template,str) and type(template) is not str:
        try:return type(template)(value)
        except (TypeError,ValueError):pass
    return deepcopy(value)

def line_fields(lines, root=''):
    """Track mapping paths; list content retains its owning field."""
    stack=[];result={};last=root;scalar_indent=None
    for n,line in enumerate(lines):
        indent=len(line)-len(line.lstrip())
        if scalar_indent is not None:
            if not line.strip() or indent>scalar_indent:
                result[n]=last
                continue
            scalar_indent=None
        match=re.match(r'^(\s*)(?:-\s+)?([^\s#:\-\[\]{},]+)\s*:',line)
        if match:
            indent=match.start(2)
            while stack and stack[-1][0]>=indent:stack.pop()
            key=match[2].strip('"\'')
            field='.'.join([part[1] for part in stack]+[key])
            stack.append((indent,key));last=field
            if re.search(r':\s*[|>][+\-\d]*(?:\s*#.*)?$',line):
                scalar_indent=indent
        result[n]=last
    return result

def render_yaml(values, sources, texts, *, dirty=(), comments=None,normalize_tags=False,section=None):
    """Return text, logical per-line fields and physical source hunks.

    Unchanged fields are copied from already loaded raw text. Effective fields
    assembled from several sources keep their source collection styles; each
    resulting line retains the source of its individual field.
    """
    dirty=set(dirty);comments=comments or {}
    order=[]
    visited=set()
    for source in sources.values():
        if source and isinstance(source.node,dict) and id(source.node) not in visited:
            visited.add(id(source.node))
            for key in source.node:
                if key in values and key not in order:order.append(key)
    generated=[key for key in values if key not in order]
    if section:
        from ..model.yaml_field_order import integrate_defaults
        order=integrate_defaults(section,order,generated)
    else:order.extend(generated)
    lines=[];fields={};hunks={};split_texts={}
    # Render unsourced defaults together. Creating one YAML emitter per absent
    # field made a complete catalogue noticeably delay first selection.
    unsourced={key:_styled(values[key],None) for key in order
               if key not in comments and not sources.get(key)
               and not any(field.startswith(key+'.') for field in sources)}
    prepared={}
    if unsourced:
        from ruamel.yaml.comments import CommentedMap
        stream=StringIO();parser().dump(CommentedMap(unsourced),stream)
        rendered_lines=stream.getvalue().removesuffix('...\n').rstrip('\n').splitlines()
        rendered_fields=line_fields(rendered_lines)
        starts=[(n,rendered_fields[n]) for n,line in enumerate(rendered_lines)
                if line and not line[0].isspace() and not line.startswith('#')]
        # Use the batch only when every root has an unambiguous block boundary.
        if len(starts)==len(unsourced) and {key for _,key in starts}==set(unsourced):
            for i,(start,key) in enumerate(starts):
                end=starts[i+1][0] if i+1<len(starts) else len(rendered_lines)
                prepared[key]=rendered_lines[start:end]
    for key in order:
        value=values[key];source=sources.get(key)
        if source is None:
            source=next((s for f,s in sources.items() if f.startswith(key+'.')),None)
        location=physical(source,key)
        raw=texts.get(source.path,'') if source else ''
        path=source.path if source else ''
        if path not in split_texts:split_texts[path]=raw.splitlines()
        raw_lines=split_texts[path]
        exact=None
        modified=key in dirty or any(f.startswith(key+'.') for f in dirty) or key in comments
        tagged=normalize_tags and location and str(getattr(getattr(location[0],'tag',None),'value','')) in ('!add','!remove')
        modified=modified or tagged
        if location and location[1] is not None and raw_lines:
            original,start,col=location
            if not modified and plain(original)==plain(value):
                end=_field_end(raw_lines,start,col)
                # Flow-map keys share a line; copying from the key's column
                # would otherwise include the remaining sibling fields.
                line_text=raw_lines[start]
                prefix=line_text[:col].strip()
                if '{' in prefix or (prefix not in ('','-') and ':' in prefix):
                    exact=None
                else:
                    exact=[line[col:] if len(line)>=col else '' for line in raw_lines[start:end]]
                    # A composite omits unrelated physical blocks. An alias
                    # whose anchor is outside this field must be materialized
                    # from its loaded value so copied YAML remains parseable.
                    block_text='\n'.join(exact)
                    aliases=set(re.findall(r'(?<!\S)\*([A-Za-z0-9_-]+)',block_text))
                    anchors=set(re.findall(r'(?<!\S)&([A-Za-z0-9_-]+)',block_text))
                    if aliases-anchors:exact=None
        if key in prepared:
            block=prepared[key]
        elif exact is not None:
            block=exact
        else:
            from ruamel.yaml.comments import CommentedMap
            template=location[0] if location else None
            rendered=_styled(value,template)
            if tagged:
                # The displayed value is already effective; replaying its original
                # additive directive would apply the operation a second time.
                from ruamel.yaml.comments import CommentedSeq
                rendered=CommentedSeq(plain(rendered)) if isinstance(rendered,list) else CommentedMap(plain(rendered))
                if hasattr(template,'fa') and template.fa.flow_style():rendered.fa.set_flow_style()
            # Sources can contribute different leaves to merged stat maps.
            if isinstance(rendered,dict):
                for child,child_value in value.items():
                    child_source=sources.get(f'{key}.{child}')
                    leaf=physical(child_source,f'{key}.{child}')
                    if leaf:
                        rendered[child]=_styled(child_value,leaf[0])
                        container=physical(child_source,key)
                        ca=getattr(container[0],'ca',None) if container else None
                        if ca and child in ca.items and hasattr(rendered,'ca'):
                            rendered.ca.items[child]=deepcopy(ca.items[child])
            wrapper=CommentedMap({key:rendered})
            if source and isinstance(source.node,dict):
                token=getattr(source.node,'ca',None)
                if token and key in token.items:
                    wrapper.ca.items[key]=deepcopy(token.items[key])
                    end_comment=wrapper.ca.items[key][2]
                    if end_comment is not None and location and location[2] is not None:
                        from ruamel.yaml.error import CommentMark
                        end_comment.start_mark=CommentMark(max(0,end_comment.start_mark.column-location[2]))
            if key in comments:
                from ..model.units_mapper import _set_inline_comment
                _set_inline_comment(wrapper,key,str(comments[key]))
            y=parser()
            style=getattr(template,'fa',None)
            if location and raw_lines and isinstance(template,(dict,list)) and (style is None or not style.flow_style()):
                start,col=location[1:]
                child_lines=[line for line in raw_lines[start+1:_field_end(raw_lines,start,col)] if line.strip() and not line.lstrip().startswith('#')]
                if child_lines:
                    spacing=min(len(line)-len(line.lstrip()) for line in child_lines)-col
                    if spacing>0:y.indent(mapping=spacing,sequence=spacing+2,offset=spacing)
            stream=StringIO();y.dump(wrapper,stream);block=stream.getvalue().removesuffix('...\n').rstrip('\n').splitlines()
        local_fields=line_fields(block,key)
        offset=len(lines)
        for n,line in enumerate(block):
            field=local_fields[n];fields[offset+n]=field
            owner=sources.get(field) or sources.get(path_parts(field)[0]) or source
            target=physical(owner,field)
            if exact is not None and source and location:
                hunks[offset+n]=(source.path,location[1]+n,location[1]+n)
            elif target and target[1] is not None:
                hunks[offset+n]=(owner.path,target[1],target[1])
        lines.extend(block)
    # A composite still represents one ruleset sequence entry. Retain a real
    # list dash in copied text, with every mapping key aligned two columns in.
    first=next((n for n,line in enumerate(lines) if line.strip() and not line.lstrip().startswith('#')),None)
    if first is not None:
        lines=[('- '+line if n==first else '  '+line if line else '') for n,line in enumerate(lines)]
    return '\n'.join(lines)+'\n',fields,hunks

def hide_engine_defaults(values, authored, kinds,section=None):
    """Keep authored leaves verbatim, including explicit empties and sentinels."""
    def trim(value, source):
        if isinstance(value,dict) and isinstance(source,dict):
            return {k:trim(v,source[k]) for k,v in value.items() if k in source}
        if isinstance(value,list) and isinstance(source,list):return value[:len(source)]
        return value
    result={}
    for key,value in values.items():
        if key not in authored and kinds.get(key) in ('engine_default','compatibility'):continue
        configured_cost=(section=='items' and key.startswith(('cost','flat')) and isinstance(authored.get(key),dict) and bool(authored[key]))
        result[key]=trim(value,authored[key]) if key in authored and kinds.get(key)!='compatibility' and not configured_cost else value
    return result

def domain_yaml(session,section,ident,*,show_defaults=True):
    from ..model.domain_schema import IDENTITY
    node,origins=session.effective(section,ident)
    cache=getattr(session,'_source_yaml_cache',None)
    if cache is None:cache=OrderedDict();session._source_yaml_cache=cache
    key=(section,ident,bool(show_defaults))
    old=cache.get(key)
    if old and old[0] is node and old[1] is origins:
        cache.move_to_end(key);return old[2]
    from ..model.engine_defaults import presentation
    values,kinds,unknown=presentation(session,section,ident)
    values=dict(values)
    from ..model.default_policy import yaml_values
    values=yaml_values(session,section,ident,values,kinds)
    if not show_defaults:values=hide_engine_defaults(values,node,kinds,section)
    record=session.default_target(section,ident,IDENTITY[section])
    if record and record.node.get('refNode'):
        ref=record.node['refNode']
        values['refNode']=ref.get(IDENTITY[section],'?') if isinstance(ref,dict) else str(ref)
        origins=dict(origins);origins['refNode']=record
    sources={field:FieldSource(r.path,r.node) for field,r in origins.items()}
    pending=[c for c in session.changes.values() if (c.section,c.ident)==(section,ident)]
    identity=IDENTITY[section]
    comments={identity:session.value(section,ident,'_comment.type')} if any(c.field.startswith('_comment.') for c in pending) else {}
    result=render_yaml(values,sources,{path:lf.raw_text for path,lf in session.files.items()},
                       dirty=[c.field for c in pending],comments=comments,normalize_tags=section=='research',section=section)
    cache[key]=(node,session.effective(section,ident)[1],result)
    cache.move_to_end(key)
    while len(cache)>32 or sum(len(entry[2][0].encode('utf-8')) for entry in cache.values())>2*1024*1024:
        cache.popitem(last=False)
    return result
