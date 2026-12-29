"""YAML-only saved layer navigation, using the shared loaded field history."""
from pathlib import Path
from .provenance_legend import SourceHunk,open_source_hunk
from ..model.field_history import history
FIELD_SOURCE_MENU_PATCH_VERSION='1.18.0_yaml_presentation'

def add_history(menu,parent,session,section,ident,field,current=None):
    if not ident or not field:return
    layers=history(session,section,ident,field)
    seen={(str(current.path),current.start_line)} if current else set()
    submenu=None
    for layer in layers:
        key=(str(layer.path),layer.line)
        if key in seen:continue
        seen.add(key)
        if submenu is None:submenu=menu.addMenu('Overwritten / inherited field sources')
        hunk=SourceHunk(layer.path,layer.line,layer.line)
        label=f'{layer.mod} — {Path(layer.path).name} — line {layer.line+1}'
        from .field_hover import preview
        value=preview(layer.value)
        compact=value if len(value)<=60 else value[:59]+'…'
        action=submenu.addAction(label+' — '+compact,lambda _=False,hunk=hunk:open_source_hunk(hunk,parent))
        action.setToolTip(str(layer.path)+'\n'+value)
