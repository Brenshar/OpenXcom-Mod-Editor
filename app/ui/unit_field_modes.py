"""Cached authored column views with remembered Show/Hide armor visibility."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QPushButton
from .editor_controls import is_computed_column
from ..performance import phase

UNIT_FIELD_MODES_PATCH_VERSION='1.30.0'
ARMOR_DEFAULT_KEYS={'armor','_armor._label','_armor.frontArmor','_armor.sideArmor','_armor.rearArmor','_armor.underArmor','_armor.corpseBattle','_armor.corpseGeo','_armor.spriteSheet','_armor.size'}

def authored_paths(node,prefix='',seen=None):
    paths=set()
    seen=set() if seen is None else seen
    if id(node) in seen:return paths
    if isinstance(node,dict):items=node.items()
    elif isinstance(node,(list,tuple)):items=enumerate(node)
    else:return paths
    seen=seen|{id(node)}
    for key,value in items:
        key=str(key)
        if key=='refNode':continue
        path=prefix+'.'+key if prefix else key;paths.add(path)
        paths.update(authored_paths(value,path,seen))
    return paths

class UnitFieldModes:
    def __init__(self,view):
        self.view=view;self.table=view.table;self.footer=view.summary_table
        settings=view._read_settings();settings.update(view._settings)
        enabled=settings.get('unitArmorFields')
        if not isinstance(enabled,bool):enabled=settings.get('unitFieldMode','unit') in ('armor','split')
        self.mode='split' if enabled else 'unit'
        self.busy=False;self.base_hidden=dict(settings.get('unitFieldHidden',{}));self.widths=dict(settings.get('columnWidths',{}))
        saved=settings.get('unitColumnViews',{})
        if not isinstance(saved,dict):saved={}
        self.presets={g:saved.get(g,'custom') if saved.get(g,'custom') in ('custom','all','listed') else 'custom' for g in ('unit','armor')}
        self.row_fields={};self.unit_armors={};self.all_fields=set();self.listed_fields=set();self._mask=None
        self.choice=QPushButton('Show armor',view);self.choice.setCheckable(True)
        self.choice.toggled.connect(lambda on:self.set_mode('split' if on else 'unit'))
        view._toolbar_groups[3].insertWidget(view._toolbar_groups[3].actions()[0],self.choice)
        self.timer=QTimer(view);self.timer.setSingleShot(True);self.timer.timeout.connect(self.refresh_listed)
        view._model.modelReset.connect(lambda:QTimer.singleShot(0,self.rebind))
        self._bound_proxy=None
        session=getattr(view,'_project_session',None)
        if session:session.changed.connect(self.source_changed)
        self.rebind()
    def row_presence(self,ident):
        session=self.view._project_session
        node,_=session.effective('units',ident);fields=authored_paths(node)
        if any('refNode' in record.node for record in session.records.get(('units',ident),())):fields.add('_refNode')
        armor=str(node.get('armor',''));self.unit_armors[ident]=armor
        if armor:
            armor_node,_=session.effective('armors',armor)
            fields.update('_armor.'+p for p in authored_paths(armor_node))
        return fields
    def rebind(self):
        proxy=self.view._proxy
        if proxy is not None and proxy is not self._bound_proxy:
            self._bound_proxy=proxy
            for signal in (proxy.layoutChanged,proxy.rowsInserted,proxy.rowsRemoved):signal.connect(lambda *_:self.timer.start(0))
        for i,col in enumerate(self.view._columns):
            if col.key not in self.base_hidden:self.base_hidden[col.key]=False if col.key in ARMOR_DEFAULT_KEYS else self.table.isColumnHidden(i)
        with phase('columns.presence',tab='units'):
            self.row_fields={str(row.get('type','')):self.row_presence(str(row.get('type',''))) for row in self.view._rows}
            self.all_fields=set().union(*self.row_fields.values()) if self.row_fields else set()
        self._mask=None;self.refresh_listed(apply=False);self.set_mode(self.mode,save=False)
    def source_changed(self):
        session=self.view._project_session;affected=getattr(session,'_changed_definitions',None)
        if affected is None:
            QTimer.singleShot(0,self.rebind);return
        units={ident for section,ident in affected if section=='units'}
        armors={ident for section,ident in affected if section=='armors'}
        units.update(ident for ident,armor in self.unit_armors.items() if armor in armors)
        if not units:return
        for ident in units:
            if ident in self.row_fields:self.row_fields[ident]=self.row_presence(ident)
        self.all_fields=set().union(*self.row_fields.values()) if self.row_fields else set()
        self._mask=None;self.refresh_listed()
    def refresh_listed(self,apply=True):
        proxy=self.view._proxy
        mask=tuple(proxy.mapToSource(proxy.index(r,0)).row() for r in range(proxy.rowCount())) if proxy is not None else ()
        if mask!=self._mask:
            self._mask=mask
            ids=[str(self.view._rows[r].get('type','')) for r in mask if 0<=r<len(self.view._rows)]
            self.listed_fields=set().union(*(self.row_fields.get(i,set()) for i in ids)) if ids else set()
        if apply and not self.busy and 'listed' in self.presets.values():self.apply_visibility()
    def visible(self,index):
        col=self.view._columns[index];group='armor' if self.view._is_armor_column(col.key) else 'unit'
        preset=self.presets[group]
        if preset=='custom' or is_computed_column(col.key):return not self.base_hidden.get(col.key,False)
        return col.key in (self.all_fields if preset=='all' else self.listed_fields)
    def displayed(self,index):
        return (self.mode=='split' or not self.view._is_armor_column(self.view._columns[index].key)) and self.visible(index)
    def apply_visibility(self):
        self.busy=True
        try:
            for i,col in enumerate(self.view._columns):
                hidden=not self.displayed(i)
                if col.key in ('_stats_avg','_stats_weighted'):hidden=col.key!={'simple':'_stats_avg','weighted':'_stats_weighted'}.get(self.view._averages_mode())
                if self.table.isColumnHidden(i)!=hidden:
                    if hidden and self.table.columnWidth(i)>0:self.widths[col.key]=self.table.columnWidth(i)
                    self.table.setColumnHidden(i,hidden)
            self.sync_geometry()
        finally:self.busy=False
        self.view._refresh_column_action_states(self.table)
    def set_mode(self,mode,save=True):
        self.mode='unit' if mode=='unit' else 'split'
        self.choice.blockSignals(True);self.choice.setChecked(self.mode=='split');self.choice.blockSignals(False)
        self.choice.setText('Hide armor' if self.mode=='split' else 'Show armor')
        self.choice.setEnabled(bool(self.view._loaded_files) and any(self.view._is_armor_column(c.key) for c in self.view._columns))
        self.apply_visibility()
        if hasattr(self.view,'_apply_filter'):self.view._apply_filter()
        if save:self.save()
    def set_preset(self,group,value):
        if value not in ('custom','all','listed'):return
        self.refresh_listed(apply=False);self.presets[group]=value
        self.set_mode('split' if group=='armor' else self.mode)
    def sync_geometry(self):self.view._sync_footer_column_geometry(self.table,self.footer)
    def sync_scroll(self,source,target,value):return
    def resized(self,col,old,width):
        if not self.busy and 0<=col<len(self.view._columns):self.widths[self.view._columns[col].key]=width;self.save()
    def hide_right(self,col):
        if 0<=col<len(self.view._columns):self.set_columns([col],False)
    def set_columns(self,indices,visible):
        indices=list(indices)
        groups={'armor' if self.view._is_armor_column(self.view._columns[i].key) else 'unit' for i in indices if 0<=i<len(self.view._columns)}
        activating=self.mode=='unit' and 'armor' in groups and visible
        for group in groups:
            if group=='armor' and activating:
                # A direct menu choice starts from what that menu displays
                # (all unchecked), rather than adding hidden remembered fields.
                for col in self.view._columns:
                    if self.view._is_armor_column(col.key):self.base_hidden[col.key]=True
                self.presets[group]='custom'
                continue
            if self.presets[group]!='custom':
                for i,col in enumerate(self.view._columns):
                    if ('armor' if self.view._is_armor_column(col.key) else 'unit')==group:self.base_hidden[col.key]=not self.visible(i)
                self.presets[group]='custom'
        for i in indices:
            if 0<=i<len(self.view._columns):self.base_hidden[self.view._columns[i].key]=not visible
        self.set_mode('split' if activating else self.mode)
    def save(self):
        if self.busy:return
        self.view._settings.update(unitFieldMode=self.mode,unitArmorFields=self.mode=='split',unitFieldHidden=dict(self.base_hidden),unitColumnViews=dict(self.presets))
        self.view._schedule_settings_save()
    def context_menu(self,pos):
        from .relationship_navigation import cell_menu
        menu=cell_menu(self.view,self.table,self.table.indexAt(pos))
        if menu:menu.exec(self.table.viewport().mapToGlobal(pos))
