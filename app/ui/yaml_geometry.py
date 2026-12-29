"""Keep content refreshes from renegotiating a user's existing YAML split."""
from functools import wraps
from PySide6.QtWidgets import QSplitter
YAML_GEOMETRY_PATCH_VERSION='1.28.0'

def preserve_dimensions(render):
    @wraps(render)
    def refresh(owner,*args,**kwargs):
        pane=getattr(owner,'details',None) or getattr(owner,'_detail_pane',None)
        splits=[];parent=pane.parentWidget() if pane is not None else None
        while parent is not None:
            if isinstance(parent,QSplitter) and parent.isVisible():
                sizes=parent.sizes()
                if all(sizes):splits.append((parent,parent.size(),sizes))
            parent=parent.parentWidget()
        try:return render(owner,*args,**kwargs)
        finally:
            # Activate content layouts now, before painting; no delayed callback
            # can undo a subsequent intentional divider drag or window resize.
            for split,geometry,sizes in reversed(splits):
                if split.layout():split.layout().activate()
                if split.size()==geometry and split.sizes()!=sizes:split.setSizes(sizes)
    return refresh
