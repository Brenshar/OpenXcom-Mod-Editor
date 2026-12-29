"""v1.29.0: cached authored-field presets for every domain datasheet."""
from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction
from .unit_field_modes import authored_paths
from .editor_controls import is_computed_column
from ..model.default_policy import item_column_allowed, melee, priming

DOMAIN_COLUMN_MODES_PATCH_VERSION = '1.29.0'

class DomainColumnModes:
    def __init__(self, view):
        self.view = view
        self.mode = view.units._settings.get(view._layout_key+'_columnView', 'custom')
        if self.mode not in ('custom','all','listed'): self.mode = 'custom'
        self.hidden = dict(view.units._settings.get(view._layout_key, {}).get('hidden', {}))
        self.rows = {}; self.all_fields = set(); self.listed_fields = set(); self.allowed = set()
        self.profiles = []; self.busy = False; self.mask = None
        self.timer = QTimer(view); self.timer.setSingleShot(True); self.timer.timeout.connect(self.refresh)
        view.session.loaded.connect(lambda:self.timer.start(0))
        view.session.changed.connect(self.source_changed)
        view.model.modelReset.connect(lambda:self.timer.start(0))

    def source_changed(self):
        affected=self.view.session._changed_definitions
        if affected is None or any(section==self.view.section for section,_ in affected):self.timer.start(0)

    def refresh(self):
        view=self.view; current={}; profiles={}
        for ident in view.model.ids:
            node=view.session.effective(view.section,ident)[0]
            old=self.rows.get(ident)
            if old and old[0] is node: paths=old[1]
            else:
                paths=authored_paths(node)
                if any('refNode' in r.node for r in view.session.records.get((view.section,ident),())): paths.add('refNode')
            current[ident]=(node,paths)
            if view.section=='items':
                signature=(node.get('battleType',0),melee(node),priming(node))
                profiles[signature]=node
        self.rows=current; self.profiles=list(profiles.values())
        self.all_fields=set().union(*(p for _,p in current.values())) if current else set()
        for i,col in enumerate(view.model._cols):self.hidden.setdefault(col.key,view.table.isColumnHidden(i))
        self.mask=None; self.update_allowed(); self.update_listed(); self.apply()

    def update_allowed(self):
        view=self.view;columns=view.model._cols
        if view.section!='items': self.allowed=set(range(len(columns)));return
        types=view._battle_type_values
        if types is None:types=set(range(12))
        profiles=[{'battleType':t} for t in types]
        profiles.extend(n for n in self.profiles if n.get('battleType',0) in types)
        self.allowed={i for i,c in enumerate(columns) if c.key.startswith('_') or any(item_column_allowed(n,c.key) for n in profiles)}

    def update_listed(self):
        if self.mode!='listed':
            self.mask=None;return
        view=self.view
        ids=tuple(view.model.ids[view.proxy.mapToSource(view.proxy.index(r,0)).row()] for r in range(view.proxy.rowCount()))
        if ids!=self.mask:
            self.mask=ids
            self.listed_fields=set().union(*(self.rows[i][1] for i in ids if i in self.rows)) if ids else set()
        if self.mode=='listed':self.apply()

    def apply(self):
        if self.busy:return
        self.busy=True;view=self.view;restoring=getattr(view,'_restoring',False);view._restoring=True
        try:
            fields=self.all_fields if self.mode=='all' else self.listed_fields
            for i,col in enumerate(view.model._cols):
                visible=not self.hidden.get(col.key,True) if self.mode=='custom' or is_computed_column(col.key) else col.key in fields
                hide=i not in self.allowed or not visible
                if view.table.isColumnHidden(i)!=hide:view.table.setColumnHidden(i,hide)
        finally:view._restoring=restoring;self.busy=False
        view._sync_column_checks()

    def set_mode(self, mode):
        self.mode=mode; self.update_listed(); self.apply()
        self.view.units._settings[self.view._layout_key+'_columnView']=mode
        self.view.store_layout(); self.view.apply_filter()

    def set_columns(self, indices, show):
        view=self.view
        if self.mode!='custom':
            self.hidden.update({c.key:view.table.isColumnHidden(i) for i,c in enumerate(view.model._cols) if i in self.allowed})
            self.mode='custom'
        for i in indices:
            if i in self.allowed:self.hidden[view.model._cols[i].key]=not show
        view.units._settings[view._layout_key+'_columnView']='custom'
        self.apply();view.store_layout();view.apply_filter()

    def add_actions(self, menu):
        anchor=menu.actions()[2] if len(menu.actions())>2 else None
        for mode,label in [('all','YAML fields — all loaded rows'),('listed','YAML fields — currently listed rows')]:
            action=QAction(label,menu);action.setCheckable(True);action.setChecked(self.mode==mode)
            action.triggered.connect(lambda _checked=False,m=mode:self.set_mode(m))
            menu.insertAction(anchor,action)
        menu.insertSeparator(anchor)
