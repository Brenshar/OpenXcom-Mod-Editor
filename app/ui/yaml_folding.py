"""Lossless source block ranges; never parse or rewrite displayed YAML."""
import re
YAML_FOLDING_PATCH_VERSION='1.19.0_inline_collections'

def comment_start(text):
    quote=None;escape=False
    for i,c in enumerate(text):
        if escape:escape=False;continue
        if c=='\\' and quote=='"':escape=True;continue
        if c in ('"',"'"):
            if quote==c:quote=None
            elif quote is None:quote=c
        if c=='#' and quote is None and (i==0 or text[i-1].isspace()):return i
    return len(text)

def fold_ranges(lines,mode):
    if not mode:return {}
    nonblank=[(n,len(line)-len(line.lstrip(' \t')),line.strip()) for n,line in enumerate(lines) if line.strip() and not line.lstrip().startswith('#')]
    if not nonblank:return {}
    scalar_indent=None;valid=[]
    for n,i,s in nonblank:
        if scalar_indent is not None:
            if i>scalar_indent:continue
            scalar_indent=None
        valid.append((n,i,s))
        if re.search(r':\s*[|>][+\-\d]*\s*$',s[:comment_start(s)]):scalar_indent=i
    result={}
    # One stack pass supplies subtree ends even for very large race tables.
    ends={};stack=[]
    for n,i,s in valid:
        while stack and stack[-1][1]>=i:ends[stack.pop()[0]]=n
        stack.append((n,i))
    for n,_ in stack:ends[n]=len(lines)
    if mode=='missions':
        for n,i,s in valid:
            if not re.match(r'''^(?:-\s+)?['"]?raceWeights['"]?\s*:''',s):continue
            end=ends[n]
            value=s.split(':',1)[1].lstrip()
            if value.startswith(('{','[')):
                # Flow-style tables may close at the heading indentation.
                # Include their closing delimiters rather than leaving an
                # orphan brace visible when the table is collapsed.
                depth=0;quote=None;escaped=False
                for k in range(n,len(lines)):
                    text=lines[k].split(':',1)[1] if k==n else lines[k]
                    for c in text[:comment_start(text)]:
                        if escaped:escaped=False;continue
                        if c=='\\' and quote=='"':escaped=True;continue
                        if c in ('"',"'"):
                            if quote==c:quote=None
                            elif quote is None:quote=c
                        elif quote is None:
                            if c in '{[':depth+=1
                            elif c in '}]':depth-=1
                    if depth<=0:end=k+1;break
            if end>n+1:
                result[n]=[(n+1,end)]
        return result
    for n,i,s in valid:
        if not re.match(r'^(?:-\s+)?[^:#]+:\s*(?:#[^\n]*)?$',s):continue
        end=ends[n]
        if end>n+1 and any(lines[k].strip() for k in range(n+1,end)):result[n]=[(n+1,end)]
    return result
