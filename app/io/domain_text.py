"""v1.3.0: patch exact physical fields without reserializing untouched rules."""
from ..model.tag_catalog import path_parts
from copy import deepcopy
from io import StringIO
import re
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from .yaml_io import _splice_replace_scalar_line, _raw_key_block_end

DOMAIN_TEXT_PATCH_VERSION='1.20.0_tags_manufacturing'

def parser():
    y=YAML();y.preserve_quotes=True;y.width=4096;y.indent(mapping=2,sequence=4,offset=2)
    return y

def dump(value):
    stream=StringIO();parser().dump(value,stream)
    return stream.getvalue().removesuffix('...\n')

def plain(value):
    if isinstance(value,dict): return {plain(k):plain(v) for k,v in value.items()}
    if isinstance(value,list): return [plain(v) for v in value]
    if isinstance(value,bool):return bool(value)
    if isinstance(value,int):return int(value)
    if isinstance(value,float):return float(value)
    if isinstance(value,str):return str(value)
    return value

def _field_end(lines,start,col):
    end=_raw_key_block_end(lines,start,col)
    # Comments between fields belong to their neighbour, not the edited value.
    while end>start+1:
        line=lines[end-1]
        if not line.strip() or line.lstrip().startswith('#') and len(line)-len(line.lstrip())<=col:end-=1
        else:break
    return end

def patch_field(text,section,ident,identity,occurrence,field,value,*,remove=False):
    y=parser();root=y.load(text)
    if not isinstance(root,dict): raise ValueError('Source is not a YAML mapping')
    seq=root.get(section)
    if seq is not None and not isinstance(seq,list): raise ValueError(f'{section}: is not a sequence')
    matches=[n for n in (seq or []) if isinstance(n,dict) and str(n.get(identity,''))==ident]
    newline='\r\n' if '\r\n' in text else '\n'
    if occurrence>=len(matches):
        if remove: return text
        if occurrence!=len(matches): raise ValueError('Physical occurrence no longer exists')
        node=CommentedMap({identity:ident})
        parts=path_parts(field);dest=node
        for key in parts[:-1]: dest=dest.setdefault(key,CommentedMap())
        dest[parts[-1]]=deepcopy(value)
        block=dump([node])
        # Match the established ruleset list indentation without reserializing it.
        if seq:
            opener=text.splitlines()[seq.lc.item(0)[0]]
            match=re.match(r'^(\s*)-',opener)
            indent=len(match.group(1)) if match else 2
        else: indent=2
        initial=len(block)-len(block.lstrip(' '))
        block=''.join(' '*indent+line[initial:] if line.strip() else line for line in block.splitlines(True))
        lines=text.splitlines(True)
        if section not in root:
            return text+('' if not text or text.endswith(('\n','\r')) else newline)+f'{section}:{newline}'+block.replace('\n',newline)
        section_line=root.lc.key(section)[0]
        if not seq and re.search(r':\s*\[\s*\]',lines[section_line]):
            lines[section_line]=re.sub(r':\s*\[\s*\]',':',lines[section_line],count=1)
        start=section_line+1
        end=start
        while end<len(lines) and not re.match(r'^[^\s#][^:]*:',lines[end]): end+=1
        while end>start and not lines[end-1].strip(): end-=1
        if end and not lines[end-1].endswith(('\n','\r')): lines[end-1]+=newline
        lines[end:end]=block.replace('\n',newline).splitlines(True)
        return ''.join(lines)
    node=matches[occurrence]
    if field.startswith('_comment.'):
        # Replace only the identity line's comment, preserving quotes/spacing.
        start,col=node.lc.key(identity)
        lines=text.splitlines(True)
        token=getattr(node,'ca',None)
        comment=token.items.get(identity,[None,None,None,None])[2] if token else None
        body=lines[start].rstrip('\r\n')
        if comment is not None and comment.start_mark.line==start:
            body=body[:comment.start_mark.column].rstrip()
        ending='\r\n' if lines[start].endswith('\r\n') else '\n'
        content='' if remove else str(value).strip().lstrip('#').strip()
        lines[start]=body+('  # '+content if content else '')+ending
        return ''.join(lines)
    if node.fa.flow_style(): raise ValueError('Flow-style entries need a block-style override destination')
    entryline=node.lc.line
    lines=text.splitlines(True)
    # An alias used as a whole entry cannot be edited without editing its template.
    ownline=next((i for i,n in enumerate(seq) if n is node),None)
    if ownline is None: raise ValueError('Entry identity is ambiguous')
    physical_line=seq.lc.item(ownline)[0]
    if physical_line!=entryline: raise ValueError('Alias entry: choose a new override destination')
    current=node
    parts=path_parts(field)
    for depth,key in enumerate(parts):
        explicit=dict(current.non_merged_items()) if hasattr(current,'non_merged_items') else dict(current)
        exists=key in explicit
        last=depth==len(parts)-1
        if exists and not last and isinstance(current[key],dict) and not current[key].fa.flow_style():
            current=current[key];continue
        if exists:
            start,col=current.lc.key(key)
            if start<entryline: raise ValueError('Inherited YAML merge field: choose a child override destination')
            end=_field_end(lines,start,col)
            oldblock=''.join(lines[start:end])
            if remove and last:
                if current is not node and len(explicit)==1:
                    return patch_field(text,section,ident,identity,occurrence,'.'.join(parts[:depth]),None,remove=True)
                lines[start:end]=[];return ''.join(lines)
            newvalue=deepcopy(value)
            if not last:
                if not isinstance(current[key],dict):raise ValueError('Nested field does not have a mapping parent')
                newvalue=deepcopy(current[key]);dest=newvalue
                remaining=parts[depth+1:]
                for rest in remaining[:-1]:dest=dest.setdefault(rest,CommentedMap())
                if remove:dest.pop(remaining[-1],None)
                else:dest[remaining[-1]]=deepcopy(value)
            if last and not isinstance(value,(dict,list)) and end==start+1:
                patched=_splice_replace_scalar_line(lines[start],key,value)
                if patched is not None:
                    lines[start]=patched;return ''.join(lines)
            if re.search(r'(^|\s)[&*][A-Za-z0-9_]',oldblock):
                raise ValueError('Anchored/aliased collection: choose an override destination to retain shared anchors')
            snippet=dump(CommentedMap({key:newvalue}))
            # Keep an inline comment from the old opener when replacing a collection.
            comment=re.search(r'\s+#.*',lines[start].rstrip('\r\n'))
            sl=snippet.splitlines(True)
            if comment and sl: sl[0]=sl[0].rstrip('\n')+comment.group()+ '\n'
            replacement=[' '*col+line if line.strip() else line for line in sl]
            lines[start:end]=''.join(replacement).replace('\n',newline).splitlines(True)
            return ''.join(lines)
        if remove: return text
        # Insert only the missing subtree, never all inherited/default values.
        newvalue=deepcopy(value)
        for rest in reversed(parts[depth+1:]): newvalue=CommentedMap({rest:newvalue})
        if current is node:
            existing=[current.lc.key(k) for k in explicit if k in current.lc.data]
            col=min((c for _,c in existing),default=node.lc.col+2)
            # Identity on the '- type:' opener has the normal key column.
            lastline=max((r for r,_ in existing),default=entryline)
            end=_field_end(lines,lastline,col)
        else:
            parentline,parentcol=node.lc.line,node.lc.col+2
            # The parent mapping's first child establishes indentation; empty
            # mappings are replaced as a whole by the branch above.
            existing=[current.lc.key(k) for k in explicit if k in current.lc.data]
            col=min((c for _,c in existing),default=parentcol+2)
            end=_field_end(lines,max((r for r,_ in existing),default=parentline),col)
        snippet=''.join(' '*col+line if line.strip() else line for line in dump(CommentedMap({key:newvalue})).splitlines(True))
        if end and not lines[end-1].endswith(('\n','\r')): lines[end-1]+=newline
        lines[end:end]=snippet.replace('\n',newline).splitlines(True)
        return ''.join(lines)
    return text
