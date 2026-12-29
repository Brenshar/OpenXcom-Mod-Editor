"""Single-line display only; authoring and clipboard retain source values."""
from functools import lru_cache
CELL_TEXT_PATCH_VERSION='1.21.0'

def single_line(value):
    if isinstance(value,dict):return '; '.join(str(k)+': '+single_line(v) for k,v in value.items()) or '{}'
    if isinstance(value,(list,tuple)):return '['+', '.join(single_line(v) for v in value)+']'
    if value is None:return 'null'
    if isinstance(value,bool):return 'true' if value else 'false'
    return str(value).replace('\r\n','\n').replace('\n',r'\n')

@lru_cache(maxsize=4096)
def yaml_cell(text):
    if '\n' not in text:return text
    from ..io.domain_text import parser
    try:return single_line(parser().load(text))
    except Exception:return single_line(text)
