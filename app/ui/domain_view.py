"""v1.4.0 domain tables, shared YAML panels and lazy Visuals."""
from __future__ import annotations
from ..performance import timed_action
from copy import deepcopy
import html
from pathlib import Path
from urllib.parse import quote,unquote
from PySide6.QtCore import Qt,QAbstractTableModel,QItemSelectionModel,QModelIndex,QPoint,QTimer
from PySide6.QtGui import QAction,QFont,QColor
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QTableView,QToolBar,QLineEdit,
    QMenuBar,QMenu,QToolButton,QSplitter,QTextBrowser,QDialog,QDialogButtonBox,QPlainTextEdit,
    QTabWidget,QTreeWidget,QTreeWidgetItem,QPushButton,QComboBox,QLabel,QMessageBox,QInputDialog,
    QStyledItemDelegate,QSizePolicy)
from ..model.domain_schema import race_member_name,IDENTITY,TITLES,GROUPS,COMPLEX_FIELDS,columns_for,flattened
from ..model.domain_project import MISSING,DomainCommand,get
from ..io.domain_text import dump,parser,plain
from .units_view import (_ScrollTableView,_ScrollableColumnsMenu,_ColumnHeaderView,
                         _FlowLayout,UnitsFilterProxy,_shortcut_text)
from ..model.table_model import RowTableModel,RowHighlightDelegate,_EditorUndoFilter
from .editor_controls import (toolbar_group,search_control,configure_datasheet,
                              compact_numeric_width,sync_column_checks)
from .provenance_legend import SourceHunk,open_source_hunk

from .editor_controls import CommandMenuBar as QMenuBar
from .yaml_geometry import preserve_dimensions

DOMAIN_VIEW_PATCH_VERSION='1.30.0'

BATTLE_TYPES=((0,'None'),(1,'Firearm'),(2,'Ammo'),(3,'Melee'),(4,'Grenade'),
    (5,'Proximity grenade'),(6,'Medikit'),(7,'Scanner'),(8,'Mind probe'),
    (9,'Psi amp'),(10,'Flare'),(11,'Corpse'))

class DomainCellDelegate(RowHighlightDelegate):
    """Reuse Units painting/editor undo handling; keep domain source commands."""
    def createEditor(self,parent,option,index):
        view=self.parent().parentWidget()
        while view is not None and not isinstance(view,DomainView):view=view.parentWidget()
        if view is not None:
            current=view.current(index)
            if current:
                ident,field,src=current
                value=view.model.actual(src.row(),src.column())
                if isinstance(value,(dict,list)) or field in COMPLEX_FIELDS or field.startswith(('_member.','_random.')):
                    QTimer.singleShot(0,lambda:view.edit_field(index))
                    return None
                if view.model._cols[src.column()].typ in (int,float):
                    editor=QLineEdit(parent)
                    if self._undo_stack is not None:editor.installEventFilter(_EditorUndoFilter(self._undo_stack,editor))
                    from .datasheet_edit import capture_editor
                    return capture_editor(editor,self.parent(),index)
        return super().createEditor(parent,option,index)
    def setModelData(self,editor,model,index):
        from .datasheet_edit import commit_editor
        if not commit_editor(editor,model,index):QStyledItemDelegate.setModelData(self,editor,model,index)

def display(value):
    if value is MISSING:return ''
    if value is None:return 'null'
    if isinstance(value,(dict,list)):
        from ..model.cell_text import single_line
        return single_line(value)
    if isinstance(value,bool):return 'true' if value else 'false'
    if value=='':return '""'
    return str(value)

class ValueEditor(QWidget):
    """Typed recursive tree, with a synchronized YAML alternative."""
    def __init__(self,value,parent=None):
        super().__init__(parent)
        self.tabs=QTabWidget(self);self.tree=QTreeWidget();self.tree.setHeaderLabels(['Key / slot','Type','Value'])
        self.tree.setColumnWidth(0,220);self.tree.setColumnWidth(1,90)
        self.yaml=QPlainTextEdit();self.tabs.addTab(self.tree,'Structure');self.tabs.addTab(self.yaml,'YAML')
        self._page=0;self._load(value)
        self.tabs.currentChanged.connect(self._switch)
        bar=QHBoxLayout()
        for text,fn in [('Add child',self._add),('Remove',self._remove),('Up',lambda:self._move(-1)),('Down',lambda:self._move(1))]:
            button=QPushButton(text);button.clicked.connect(fn);bar.addWidget(button)
        lay=QVBoxLayout(self);lay.addWidget(self.tabs);lay.addLayout(bar)
    def _load(self,value):
        self.tree.clear()
        def add(parent,key,value):
            typ='null' if value is None else 'mapping' if isinstance(value,dict) else 'sequence' if isinstance(value,list) else 'boolean' if isinstance(value,bool) else 'integer' if isinstance(value,int) else 'number' if isinstance(value,float) else 'string'
            item=QTreeWidgetItem([str(key),typ,'' if isinstance(value,(dict,list)) or value is None else str(value)])
            item.setData(0,Qt.UserRole,key)
            item.setFlags(item.flags()|Qt.ItemIsEditable)
            if parent:parent.addChild(item)
            else:self.tree.addTopLevelItem(item)
            for k,v in (value.items() if isinstance(value,dict) else enumerate(value) if isinstance(value,list) else []):add(item,k,v)
            item.setExpanded(True)
            return item
        add(None,'Value',value);self.yaml.setPlainText(dump(value))
    def _read(self,item):
        typ=item.text(1).strip().lower();text=item.text(2)
        if typ=='mapping':
            keys=[]
            for i in range(item.childCount()):
                child=item.child(i);key=child.text(0);old=child.data(0,Qt.UserRole)
                if isinstance(old,int) and not isinstance(old,bool):key=int(key)
                keys.append(key)
            if len(set(keys))!=len(keys):raise ValueError('Duplicate mapping keys')
            return {k:self._read(item.child(i)) for i,k in enumerate(keys)}
        if typ=='sequence':return [self._read(item.child(i)) for i in range(item.childCount())]
        if typ=='null':return None
        if typ=='string':return text
        if typ in ('integer','number'):
            from ..model.advisory import parse_edit
            return parse_edit(text,int if typ=='integer' else float)
        if typ=='boolean':
            from ..model.advisory import parse_edit
            return parse_edit(text,bool)
        raise ValueError('Type must be mapping, sequence, string, integer, number, boolean or null')
    def value(self):
        return plain(parser().load(self.yaml.toPlainText())) if self.tabs.currentIndex()==1 else self._read(self.tree.topLevelItem(0))
    def _switch(self,index):
        try:
            if index==1:self.yaml.setPlainText(dump(self._read(self.tree.topLevelItem(0))))
            else:self._load(plain(parser().load(self.yaml.toPlainText())))
            self._page=index
        except Exception as e:
            QMessageBox.warning(self,'Invalid value',str(e));self.tabs.blockSignals(True);self.tabs.setCurrentIndex(self._page);self.tabs.blockSignals(False)
    def _add(self):
        item=self.tree.currentItem() or self.tree.topLevelItem(0)
        if item.text(1) not in ('sequence','mapping'):return
        key=str(item.childCount())
        if item.text(1)=='mapping':
            key,ok=QInputDialog.getText(self,'New key','Key:')
            if not ok or not key:return
        child=QTreeWidgetItem([key,'string','']);child.setFlags(child.flags()|Qt.ItemIsEditable);item.addChild(child);item.setExpanded(True)
    def _remove(self):
        item=self.tree.currentItem()
        if item and item.parent():item.parent().takeChild(item.parent().indexOfChild(item))
    def _move(self,delta):
        item=self.tree.currentItem()
        if not item or not item.parent():return
        p=item.parent();index=p.indexOfChild(item);target=index+delta
        if 0<=target<p.childCount():p.takeChild(index);p.insertChild(target,item);self.tree.setCurrentItem(item)

class FieldDialog(QDialog):
    def __init__(self,session,section,ident,field,parent=None):
        super().__init__(parent);self.session=session;self.section=section;self.ident=ident;self.field=field
        self.setWindowTitle(f'{TITLES[section]} / {ident} / {field}');self.resize(760,560)
        lay=QVBoxLayout(self)
        shared=[r.get('type','') for r in session.units._rows if str(r.get('armor',''))==ident] if section=='armors' else []
        label=QLabel(f'Shared armor {ident} — affects {len(shared)} loaded unit rows' if section=='armors' else f'{section}: {ident}')
        label.setTextInteractionFlags(Qt.TextSelectableByMouse);lay.addWidget(label)
        source=session.source(section,ident,field)
        origin=QLabel('Effective source: '+(f'{source.info.get("display_path",source.path)}, line {session.field_line(source,field)+1}' if source else 'not explicitly set'))
        origin.setTextInteractionFlags(Qt.TextSelectableByMouse);lay.addWidget(origin)
        value=session.value(section,ident,field)
        if value is MISSING:value=[] if field in ('members','membersRandom','compatibleAmmo','corpseBattle','soldierNames','requires','dependencies','unlocks','disables','reenables','getOneFree','requiresBaseFunc','spawnedItemList','increaseCounter','decreaseCounter') else {} if field in COMPLEX_FIELDS else ''
        self.editor=ValueEditor(value);lay.addWidget(self.editor,1)
        row=QHBoxLayout();row.addWidget(QLabel('Destination:'))
        self.targets=session.targets(section,ident);self.dest=QComboBox()
        default=session.default_target(section,ident,field)
        for i,r in enumerate(self.targets):
            label=r.info.get('display_path',r.path)
            self.dest.addItem(f'{label} — occurrence {r.occurrence+1}' if r.node else f'{label} — new {section} entry')
            if default and r.key==default.key:self.dest.setCurrentIndex(i)
        row.addWidget(self.dest,1);lay.addLayout(row)
        self.operation=QComboBox();self.operation.addItems(['Edit / override','Move explicit field','Remove explicit field'])
        lay.addWidget(self.operation)
        buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel);buttons.accepted.connect(self._apply);buttons.rejected.connect(self.reject);lay.addWidget(buttons)
    def _apply(self):
        try:
            if self.dest.currentIndex()<0:raise ValueError('No loaded writable destination')
            self.session.change(self.section,self.ident,self.field,self.editor.value(),self.targets[self.dest.currentIndex()],move=self.operation.currentIndex()==1,remove=self.operation.currentIndex()==2)
            self.accept()
        except Exception as e:QMessageBox.warning(self,'Cannot apply field change',str(e))

class ArmorDefinitionDialog(QDialog):
    """Canonical armor access, including armor referenced only by soldiers."""
    def __init__(self,session,ident,parent=None):
        super().__init__(parent);self.session=session;self.ident=ident
        self.setWindowTitle(f'Armor definition — {ident}');self.resize(900,560)
        lay=QVBoxLayout(self);lay.addWidget(QLabel(f'Shared armors: definition: {ident}'))
        self.fields=QTreeWidget();self.fields.setHeaderLabels(['Field','Effective value','Source'])
        self.fields.setColumnWidth(0,220);self.fields.setColumnWidth(1,280);lay.addWidget(self.fields)
        edit=QPushButton('Edit selected field / source');edit.clicked.connect(self.edit_selected);lay.addWidget(edit)
        self.fields.itemDoubleClicked.connect(lambda *_:self.edit_selected())
        buttons=QDialogButtonBox(QDialogButtonBox.Close);buttons.rejected.connect(self.close);lay.addWidget(buttons)
        session.changed.connect(self.refresh);self.refresh()
    def refresh(self):
        affected=self.session._changed_definitions
        if affected is not None and ('armors',self.ident) not in affected:return
        current=self.fields.currentItem();selected=current.text(0) if current else None
        self.fields.clear()
        for col in self.session.columns('armors'):
            field=col.key
            if field.startswith('_'):continue
            value=self.session.value('armors',self.ident,field)
            source=self.session.source('armors',self.ident,field)
            item=QTreeWidgetItem([field,display(value),source.info.get('display_path',source.path) if source else ''])
            self.fields.addTopLevelItem(item)
            if field==selected:self.fields.setCurrentItem(item)
    def edit_selected(self):
        item=self.fields.currentItem()
        if item and item.text(0) not in ('type','refNode'):
            FieldDialog(self.session,'armors',self.ident,item.text(0),self).exec()

class DomainModel(QAbstractTableModel):
    def __init__(self,session,section,parent=None):
        super().__init__(parent);self.session=session;self.section=section;self.ids=[];self._rows=[];self._cols=[]
        self._sort_header_levels={};self._sort_header_font=QFont()
        self._display_cache={};self._id_rows={}
        session.loaded.connect(self.refresh);session.changed.connect(self.refresh);self.refresh()
    def refresh(self):
        if getattr(self.session,'_load_notification',False):return
        self._armor_information_changed=False
        affected=self.session._changed_definitions
        changed_ids=None if affected is None else {ident for section,ident in affected if section==self.section}
        if self.section=='soldiers':
            index=self.session.units._cosmetics_index
            dependency=(self.session.known_ids('items'),id(index),id(getattr(index,'armors',None)),id(self.session.records),id(getattr(index,'language_strings',None)),
                        tuple((key,id(c)) for key,c in self.session.changes.items() if key[0] in ('armors','items','soldierTransformation')))
            previous=getattr(self,'_counts_dependency',None);self._counts_dependency=dependency
            if affected is not None and previous!=dependency:
                self._armor_information_changed=True
                count_cols=[i for i,c in enumerate(self._cols) if c.key in ('_armor_count','_layer_count','_armor_options')]
                for row,cache in self._display_cache.items():
                    for i in count_cols:cache.pop(i,None)
                if self.ids and count_cols:self.dataChanged.emit(self.index(0,min(count_cols)),self.index(len(self.ids)-1,max(count_cols)))
        if changed_ids==set():return
        full=changed_ids is None
        ids=self.session.ids(self.section);cols=self.session.columns(self.section)
        from ..model.schema import Column
        cols=[Column('_label','Name',str,default_width=128),Column('_source','Source location',str,default_width=120),Column('_comment.type','Type comment',str,default_width=160)]+cols
        if not self.session.units._loaded_files:cols=[]
        if self.section=='alienRaces' and self.session.units._loaded_files:
            cols += [Column('_members_total','Total members',int,default_visible=False,default_width=64)]
            def slots(ident,field):
                value=self.session.effective(self.section,ident)[0].get(field,[])
                return len(value) if isinstance(value,list) else 0
            maximum=max((slots(i,'members') for i in ids),default=0)
            cols += [Column(f'_member.{n}',race_member_name(n),str) for n in range(maximum)]
            random_max=max((slots(i,'membersRandom') for i in ids),default=0)
            cols += [Column(f'_random.{n}',f'Random — {race_member_name(n)}',str) for n in range(random_max)]
        if self.section=='soldiers' and self.session.units._loaded_files:
            cols += [Column('_armor_count','Armor types',int,default_width=64),Column('_layer_count','Layer options',int,default_width=64),
                     Column('_armor_options','Available armors',str,default_width=280)]
        from .editor_controls import is_computed_column
        identity=IDENTITY[self.section]
        leading=[c for c in cols if c.key in ('_label',identity)]
        extra=[c for c in cols if is_computed_column(c.key) and c not in leading]
        cols=leading+extra+[c for c in cols if c not in leading and c not in extra]
        reset=ids!=self.ids or [c.key for c in cols]!=[c.key for c in self._cols]
        if reset:self.beginResetModel()
        self.ids=ids;self._cols=cols
        if reset or changed_ids is None:
            self._display_cache.clear();self._rows=[{} for _ in ids]
            self._id_rows={ident:i for i,ident in enumerate(ids)}
            changed_ids=set(ids)
        from ..model.domain_values import resolve,DEFAULTS
        from ..model.engine_defaults import specification
        plans=[]
        for column in cols:
            field=column.key
            lookup='members' if field.startswith('_member.') else 'membersRandom' if field.startswith('_random.') else field
            if not lookup.startswith('_'):plans.append((field,lookup,lookup.split('.',1)[0]))
        defaults=DEFAULTS.get(self.section,{})
        for progress_number,ident in enumerate(changed_ids):
            if progress_number%50==0:
                from .loading import checkpoint
                checkpoint(self.session.units,f'Preparing {TITLES.get(self.section,self.section)}…',progress_number,len(changed_ids))
            if ident not in self._id_rows:continue
            index=self._id_rows[ident];self._display_cache.pop(index,None)
            node,origins=self.session.effective(self.section,ident);row=flattened(node)
            latest=self.session.default_target(self.section,ident,IDENTITY[self.section])
            row['_source_path']=latest.path if latest else ''
            row['_semantic_kinds']={}
            for field,lookup,root in plans:
                # Absent ordinary fields are already missing/normal. Resolve
                # only present roots and supported defaults/fallbacks.
                if root not in node and lookup not in defaults and specification(self.section,lookup) is None and not (
                    self.section=='items' and lookup=='name' or
                    self.section=='manufacture' and lookup=='producedItems' or
                    self.section=='soldiers' and root=='trainingStatCaps'):continue
                value,kind=resolve(self.session,self.section,ident,lookup,effective=(node,origins))
                row['_semantic_kinds'][field]=kind
                if value is not MISSING and not field.startswith('_'):row[field]=value
            self._rows[index]=row
        if reset:self.endResetModel()
        elif full and self.ids and self._cols:
            self.dataChanged.emit(self.index(0,0),self.index(len(ids)-1,len(cols)-1))
        elif self._cols:
            for ident in sorted(changed_ids):
                row=self._id_rows.get(ident)
                if row is not None:self.dataChanged.emit(self.index(row,0),self.index(row,len(cols)-1))
    def is_heatmap_summary_row(self,row):
        # Domain tables have no synthetic footer rows. Defining the shared
        # model protocol also avoids repeated slow Qt missing-attribute probes.
        return False
    def rowCount(self,parent=QModelIndex()):return 0 if parent.isValid() else len(self.ids)
    def columnCount(self,parent=QModelIndex()):return 0 if parent.isValid() else len(self._cols)
    # These presentation-only methods operate on _cols and the sort header state.
    # Reuse Units' arrows, priorities, bold font and explanatory tooltips exactly.
    headerData=RowTableModel.headerData
    set_sort_header_font=RowTableModel.set_sort_header_font
    set_sort_header_levels=RowTableModel.set_sort_header_levels
    def actual(self,row,col):
        field=self._cols[col].key;ident=self.ids[row]
        value=self.session.value(self.section,ident,field) if not field.startswith('_') else MISSING
        if field=='_comment.type':return self.session.value(self.section,ident,field)
        if field=='_members_total':
            node=self.session.effective(self.section,ident)[0];members=set()
            def collect(value):
                if isinstance(value,str) and value:members.add(value)
                elif isinstance(value,(list,tuple)):
                    for child in value:collect(child)
            collect(node.get('members',[]));collect(node.get('membersRandom',[]))
            return len(members)
        if field=='_armor_count':
            from ..model.domain_visuals import armor_options
            return len(armor_options(self.session,ident))
        if field=='_layer_count':
            from ..model.domain_visuals import soldier_option_counts
            counts=soldier_option_counts(self.session,ident)
            return counts[1]
        if field=='_armor_options':
            from ..model.domain_visuals import soldier_armor_information
            return soldier_armor_information(self.session,ident)
        if field=='_label':
            from ..model.field_history import localized_name
            return localized_name(self.session,self.section,ident)[0]
        if field=='_source':
            r=self.session.default_target(self.section,ident,IDENTITY[self.section]);return Path(r.path).name if r else ''
        if field.startswith('_member.'):
            members=self.session.value(self.section,ident,'members');n=int(field.split('.')[1])
            return members[n] if isinstance(members,list) and n<len(members) else MISSING
        if field.startswith('_random.'):
            members=self.session.value(self.section,ident,'membersRandom');n=int(field.split('.')[1])
            return members[n] if isinstance(members,list) and n<len(members) else MISSING
        if value is MISSING and not field.startswith('_'):return self._rows[row].get(field,MISSING)
        return value
    def display_value(self,row,col):
        cached=self._display_cache.setdefault(row,{})
        if col not in cached:cached[col]=display(self.actual(row,col))
        return cached[col]
    def filter_values(self,row,columns):
        cached=self._display_cache.setdefault(row,{})
        values=self._rows[row]
        for col in columns:
            if col not in cached:
                key=self._cols[col].key
                cached[col]=display(self.actual(row,col) if key.startswith('_') else values.get(key,MISSING))
            yield col,cached[col]
    def data(self,index,role=Qt.DisplayRole):
        result=self._data_value(index,role)
        if role==Qt.ToolTipRole and index.isValid():
            from ..model.advisory import text
            note=text(self.section,self._cols[index.column()].key,self.actual(index.row(),index.column()),self.session,ident=self.ids[index.row()])
            if note:result=note+('\n'+str(result) if result else '')
        return result

    def _data_value(self,index,role=Qt.DisplayRole):
        if not index.isValid():return None
        row,col=index.row(),index.column();field=self._cols[col].key;ident=self.ids[row]
        if role==Qt.EditRole:
            value=self.actual(row,col)
            return dump(value).rstrip() if isinstance(value,(dict,list)) else display(value)
        if role==Qt.DisplayRole:
            from ..model.default_policy import empty
            if self._rows[row].get('_semantic_kinds',{}).get(field) in ('engine_default','compatibility') and empty(self.actual(row,col)):return ''
            if self._rows[row].get('_semantic_kinds',{}).get(field) in ('unresolved','required'):
                return '' if self._rows[row]['_semantic_kinds'][field]=='unresolved' else 'Required'
            cached=self._display_cache.setdefault(row,{})
            if col not in cached:cached[col]=display(self.actual(row,col))
            return cached[col]
        if role==Qt.FontRole and (self.section,ident,field) in self.session.changes:
            f=QFont();f.setBold(True);return f
        if role==Qt.ToolTipRole:
            if field=='_armor_options':return '\n'.join(self.actual(row,col))
            if field=='_label':
                from ..model.field_history import name_tooltip
                return name_tooltip(self.session,self.section,ident)
            value=self.actual(row,col)
            lookup=IDENTITY[self.section] if field in ('_source','_comment.type') else 'name' if field=='_label' else field
            src=self.session.source(self.section,ident,lookup)
            if field in ('_source','_label') and src is None:
                src=self.session.default_target(self.section,ident,IDENTITY[self.section])
            missing=self.session.unresolved('members' if field.startswith('_member.') else 'membersRandom' if field.startswith('_random.') else field,value)
            from ..model.tag_catalog import tag_field,tooltip
            tag_note=tooltip(self.session,field)+'\n' if tag_field(field) else ''
            warning=getattr(self.session,'_refresh_notices',{}).get((self.section,ident),'')
            if (self.section,ident,field) in getattr(self.session,'_refresh_conflicts',{}):warning+=' Disk/editor conflict — see Refresh report.'
            kind=self._rows[row].get('_semantic_kinds',{}).get(field,'normal')
            from ..model.engine_defaults import origin_text
            semantic='Inherited from refNode' if kind=='inherited' else origin_text(self.session,self.section,ident,field,kind)
            if semantic:warning+=('\n' if warning else '')+semantic
            return tag_note+warning+('\n' if warning else '')+f'{self.section}: {ident}\n{field}\n'+(f'{src.path}\nOccurrence {src.occurrence+1}, line {self.session.field_line(src,field)+1}' if src else 'No physical source; an intentional edit creates an explicit override.')+ ('\nUnresolved references: '+', '.join(missing) if missing else '')
        if role==Qt.ForegroundRole:
            value=self.actual(row,col)
            missing=self.session.unresolved('members' if field.startswith('_member.') else 'membersRandom' if field.startswith('_random.') else field,value)
            if missing:return QColor('#d34b4b')
            from ..model.table_model import semantic_value_foreground
            return semantic_value_foreground(self._rows[row].get('_semantic_kinds',{}).get(field,'normal'))
    def flags(self,index):
        if not index.isValid():return Qt.NoItemFlags
        f=Qt.ItemIsSelectable|Qt.ItemIsEnabled
        if index.isValid() and self._cols[index.column()].key not in (IDENTITY[self.section],'_source','_armor_count','_layer_count','_armor_options','_members_total'):f|=Qt.ItemIsEditable
        return f
    @timed_action('edit_commit')
    def setData(self,index,value,role=Qt.EditRole):
        self._last_edit_rejected=False
        if role!=Qt.EditRole or not index.isValid() or not self.flags(index)&Qt.ItemIsEditable:return False
        row,col=index.row(),index.column();field=self._cols[col].key
        try:
            if field.startswith('_member.'):
                members=deepcopy(self.session.value(self.section,self.ids[row],'members'));members[int(field.split('.')[1])]=str(value);field='members';value=members
            else:
                typ=self._cols[col].typ
                if typ is not str and isinstance(value,str):value=plain(parser().load(value))
            current=self.actual(row,col)
            same_type=type(current) is type(value) or (self._cols[col].typ is float and isinstance(current,float) and isinstance(value,int) and not isinstance(value,bool))
            if field==self._cols[col].key and same_type and current==value:return True
            self.session.change(self.section,self.ids[row],field,value)
            return True
        except Exception as e:
            self._last_edit_rejected=True;QMessageBox.warning(self.parent(),'Cannot edit value',str(e));return False

class DomainView(QWidget):
    def __init__(self,session,section,window):
        super().__init__(window);self.session=session;self.section=section;self.window=window;self.units=session.units
        self.visuals=None;self._visuals_dirty=True
        self._visuals_timer=QTimer(self);self._visuals_timer.setSingleShot(True);self._visuals_timer.setInterval(0);self._visuals_timer.timeout.connect(self._refresh_visuals)
        self.model=DomainModel(session,section,self);self.proxy=UnitsFilterProxy(self);self.proxy.setSourceModel(self.model)
        self.proxy.setDynamicSortFilter(False)
        self.table=_ScrollTableView(self);self.table.setModel(self.proxy);self.table.setSortingEnabled(True)
        self.table.setHorizontalHeader(_ColumnHeaderView(Qt.Horizontal,self.table,
            on_alt_click=lambda col:self.set_columns([col],False)))
        configure_datasheet(self.table,self.units.table)
        self.table.setHorizontalScrollMode(self.units.table.horizontalScrollMode())
        self.table.setVerticalScrollMode(QTableView.ScrollPerPixel)
        self._delegate=DomainCellDelegate(self.table);self._delegate.set_undo_stack(session.history(section))
        self.table.setItemDelegate(self._delegate);self._delegate.install(self.table)
        self.table.setEditTriggers(QTableView.AnyKeyPressed | QTableView.EditKeyPressed);self.table.clicked.connect(self._clicked)
        self.proxy.sortLevelsChanged.connect(self._sync_sort_headers)
        self.table.selectionModel().currentChanged.connect(self._selection_changed)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu);self.table.customContextMenuRequested.connect(self.context_menu)
        search_container,self.search,self.search_clear=search_control(self,self._queue_search,_shortcut_text('focus_search'))
        self.command_menu_bar=QMenuBar();self.command_menu_bar.setNativeMenuBar(False)
        from .editor_controls import command_font
        self.command_menu_bar.setFont(command_font())
        self.menus={n:self.command_menu_bar.addMenu(n) for n in ('File','Edit','View','Datasheet','Mods','Tools')}
        # PySide 6.11 can invalidate a native QMenu wrapper when the temporary
        # wrapper for its menuAction is collected. Retain both for the page.
        self._menu_actions=[menu.menuAction() for menu in self.menus.values()]
        original=self.units._command_menus
        for name in ('File','Tools'):
            for action in original[name].actions():self.menus[name].addAction(action)
            self.menus[name].aboutToShow.connect(original[name].aboutToShow.emit)
        for action in original['Edit'].actions()[:2]:self.menus['Edit'].addAction(action)
        self.menus['Edit'].aboutToShow.connect(original['Edit'].aboutToShow.emit)
        self.menus['Edit'].addAction('Discard selected changes',self.discard_selected)
        self.menus['Edit'].addAction('Discard all project changes',self.units._discard_all_changes)
        language=self.menus['View'].addMenu('Language');language.aboutToShow.connect(lambda:self.units._populate_language_menu(language))
        self.menus['View'].aboutToShow.connect(lambda:language.setEnabled(self.units._language_combo.isEnabled()))
        text_menu=self.menus['View'].addMenu('Text size')
        from .text_controls import font_choices
        font_choices(text_menu,lambda:self.table.font().pointSize(),self.font_size)
        details=self.menus['Datasheet'].addAction('YAML');details.setCheckable(True)
        self._details_action=details
        self._visuals_action=self.menus['View'].addAction('Visuals');self._visuals_action.setCheckable(True);self._visuals_action.toggled.connect(self._show_visuals)
        self.source_location_action=self.menus['Datasheet'].addAction('Source Location')
        self.source_location_action.setEnabled(False)
        self.source_location_action.setToolTip('Source Location is not available for this tab yet.')
        source_action=QAction(self);source_action.setShortcut('Ctrl+Alt+S');source_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        source_action.setEnabled(False);self.addAction(source_action)
        self.columns_menu=self.menus['Datasheet'].addMenu('Columns');self.columns_menu.aboutToShow.connect(self.build_columns)
        self._battle_type_values=set(range(1,11)) if self.section=='items' else None;self._battle_type_actions={}
        if section=='items':
            battle_menu=self.menus['Datasheet'].addMenu('Battle type')
            self._battle_menu_ref=(battle_menu,battle_menu.menuAction())
            self.units._configure_wrapped_menu(battle_menu)
            battle_menu.addAction('Select all',lambda:self.set_battle_types({n for n,_ in BATTLE_TYPES}))
            battle_menu.addAction('Deselect all',lambda:self.set_battle_types(set()))
            battle_menu.addSeparator()
            for number,label in BATTLE_TYPES:
                action=battle_menu.addAction(f'{number} — {label}');action.setCheckable(True);action.setChecked(number in self._battle_type_values)
                action.toggled.connect(lambda checked,n=number:self._battle_type_toggled(n,checked))
                self._battle_type_actions[number]=action
            self.proxy.set_battle_types(self._battle_type_values)
        self._menu_actions.extend([language.menuAction(),text_menu.menuAction(),self.columns_menu.menuAction()])
        self.menus['Mods'].aboutToShow.connect(self.build_mods)
        from .yaml_panel import YamlPanel
        self.details=YamlPanel(self);self.details.hide();details.toggled.connect(self._show_details)
        self.data_split=QSplitter(Qt.Vertical);self.data_split.addWidget(self.table)
        self.split=QSplitter();self.split.addWidget(self.data_split);self.split.addWidget(self.details);self.split.setSizes([900,300])
        toolbar=QWidget(self);toolbar.setMinimumWidth(0)
        toolbar.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Preferred)
        flow=_FlowLayout(toolbar,margin=0,h_spacing=1,v_spacing=0)
        groups=[toolbar_group(self) for _ in range(3)]
        self._toolbar_commands=[]
        for backing,group in ((self.units._btn_save,groups[0]),(self.units._btn_undo,groups[1]),(self.units._btn_redo,groups[1])):
            button=QPushButton();button.clicked.connect(lambda _=False,b=backing:b.click());group.addWidget(button);self._toolbar_commands.append((backing,button))
        self.refresh_button=QPushButton('Refresh rows');self.refresh_button.clicked.connect(self.proxy.invalidate);groups[1].addWidget(self.refresh_button)
        self.clear_sort_button=QPushButton('Clear sort');self.clear_sort_button.clicked.connect(lambda:self.proxy.sort(-1));groups[1].addWidget(self.clear_sort_button)
        from .editor_controls import configure_menu_font
        for menu in self.menus.values():configure_menu_font(menu)
        from .editor_controls import action_button,menu_button
        self.command_menu_bar.removeAction(self.menus['Datasheet'].menuAction())
        self._datasheet_toolbar=[]
        for action in list(self.menus['Datasheet'].actions()):
            button=menu_button(action.menu(),self) if action.menu() else action_button(action,self)
            group=toolbar_group(self);group.addWidget(button);groups.append(group);self._datasheet_toolbar.append(button)
        self.menus['View'].removeAction(self._visuals_action)
        self.visuals_button=action_button(self._visuals_action,self);group=toolbar_group(self);group.addWidget(self.visuals_button);groups.append(group)
        groups[2].addWidget(search_container)
        for group in groups:flow.addWidget(group)
        if self.section in ('research','manufacture'):self.visuals_button.hide();self._visuals_action.setVisible(False)
        self.toolbar=toolbar;self._sync_toolbar()
        session.historyChanged.connect(self._sync_toolbar)
        session.changed.connect(self._sync_toolbar)
        self.count=QLabel();layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.addWidget(toolbar);layout.addWidget(self.split,1);self.count.hide()
        self.selected_files=None;self._layout_key='domain_'+section;self._column_widths={}
        self.model.modelAboutToBeReset.connect(self._begin_layout_reset)
        self.model.modelReset.connect(self.restore_layout)
        self.table.horizontalHeader().sectionResized.connect(self._column_resized)
        self.table.horizontalHeader().sectionMoved.connect(lambda *_:self.store_layout())
        from .domain_column_modes import DomainColumnModes
        self.column_modes=DomainColumnModes(self)
        session.changed.connect(self._project_changed);session.loaded.connect(self._loaded);self._loaded()
    def _project_changed(self):
        affected=self.session._changed_definitions
        fields=getattr(self.session,'_changed_fields',None)
        if affected is None or any(section==self.section for section,_ in affected) or getattr(self.model,'_armor_information_changed',False):
            needs_filter=(fields is None or bool(self.search.text()) or self.selected_files is not None
                          or any(section==self.section and field=='battleType' for section,_,field in fields))
            if needs_filter:self.apply_filter()
            else:
                # With no text/source constraint, an ordinary value edit cannot
                # change row membership. Sorting still follows Refresh rows.
                self.refresh_details()
                from .interaction_probe import note
                note('filter.skipped',reason='unchanged_membership')
        from ..model.domain_visuals import affects_visuals
        visual_change=fields is None or any(affects_visuals(section,field) for section,_,field in fields)
        if visual_change and (affected is None or any(section in (self.section,'items','armors','units') for section,_ in affected)):self._queue_visuals_refresh()
        elif self.visuals is not None and self.visuals.isVisible():
            if getattr(self.visuals,'right_mode','') in ('Details','details'):self.visuals.refresh_report_only()
        if hasattr(self.window,'update_row_count'):self.window.update_row_count()
    @timed_action('selection')
    def _selection_changed(self,*_):
        self.refresh_details()
        current=self.current();ident=current[0] if current else None
        if ident!=getattr(self,'_last_visual_ident',object()):
            self._last_visual_ident=ident;self._queue_visuals_refresh()
        else:
            from .interaction_probe import note
            note('visuals.skipped',reason='same_entry')
        if hasattr(self.window,'update_selection_status'):self.window.update_selection_status()
    @timed_action('panel_open')
    def _show_visuals(self,visible):
        if self.section in ('research','manufacture'):return
        if self.visuals is None and visible:
            from .domain_visuals import make_visuals
            self.visuals=make_visuals(self);self.data_split.addWidget(self.visuals)
            from .context_controls import register_visual_toggles
            register_visual_toggles(self.visuals)
            self.data_split.splitterMoved.connect(self._save_visual_split)
        if self.visuals is None:return
        self.visuals.setVisible(visible)
        if visible:
            height=max(400,self.data_split.height())
            saved=self.units._settings.get('domain_'+self.section+'_visual_split')
            if not getattr(self,'_visual_split_initialized',False):
                self.data_split.setSizes(saved if isinstance(saved,list) and len(saved)==2 else ([height*35//100,height*65//100] if self.section in ('soldiers','alienRaces') else [height//2,height//2]))
                self._visual_split_initialized=True
            self._queue_visuals_refresh()
        elif hasattr(self.visuals,'_sounds_player'):self.visuals._sounds_player.set_panel_active(False)
    def _save_visual_split(self,*_):
        if self.visuals is not None and self.visuals.isVisible():
            self.units._settings['domain_'+self.section+'_visual_split']=self.data_split.sizes();self.units._schedule_settings_save()
    def _queue_visuals_refresh(self):
        from time import perf_counter
        from .interaction_probe import note
        if getattr(self,'_visuals_requested_at',None) is not None:note('visuals.replaced',reason='newer_selection')
        self._visuals_requested_at=perf_counter();self._visuals_dirty=True
        if self.visuals is not None and self.visuals.isVisible():self._visuals_timer.start()
        else:note('visuals.deferred',reason='closed_or_inactive')
    @timed_action('visual_plan')
    def _refresh_visuals(self):
        if self.visuals is None or not self.visuals.isVisible():return
        from time import perf_counter
        from ..performance import monitor
        started=getattr(self,'_visuals_requested_at',None);self._visuals_requested_at=None
        log=monitor()
        if log and started is not None:log.record('refresh_queue_wait',panel='visuals',duration_ms=round((perf_counter()-started)*1000,3),**log.context(self))
        current=self.current();self.visuals.set_definition(current[0] if current else None);self._visuals_dirty=False
    @timed_action('panel_open')
    def _show_details(self,visible):
        self.details.setVisible(visible)
        if visible:self.refresh_details()
    def showEvent(self,event):
        super().showEvent(event)
        if hasattr(self,'details'):self.refresh_details()
        if hasattr(self,'visuals') and self._visuals_dirty:self._queue_visuals_refresh()
    def hideEvent(self,event):
        if self.visuals is not None and hasattr(self.visuals,'_sounds_player'):self.visuals._sounds_player.set_panel_active(False)
        super().hideEvent(event)
    def _loaded(self):
        self.selected_files=None;configure_datasheet(self.table,self.units.table)
        self.restore_layout();self.column_modes.refresh();self.apply_filter();self._sync_sort_headers();self._update_mod_summary()
    def _begin_layout_reset(self):self._restoring=True
    def _sync_sort_headers(self):
        self.model.set_sort_header_font(self.table.horizontalHeader().font())
        self.model.set_sort_header_levels(self.proxy.getSortColumnsDetailed())
    def _sync_toolbar(self):
        for backing,button in self._toolbar_commands:
            stack=self.session.history(self.section)
            if backing is self.units._btn_undo:
                button.setText(f'Undo ({stack.index()})');button.setEnabled(stack.canUndo());button.setToolTip('Undo  (Ctrl+Z)');continue
            if backing is self.units._btn_redo:
                button.setText(f'Redo ({stack.count()-stack.index()})');button.setEnabled(stack.canRedo());button.setToolTip('Redo  (Ctrl+Y)');continue
            button.setText(backing.text());button.setEnabled(backing.isEnabled());button.setToolTip(backing.toolTip())
    def focus_search(self):self.search.setFocus();self.search.selectAll()
    def font_size(self,delta):
        f=self.table.font();old=max(1,f.pointSize());size=max(5,min(18,old+delta))
        if size==old:return
        self._restoring=True
        try:
            f.setPointSize(size);self.table.setFont(f);self.table.horizontalHeader().setFont(f)
            for i,col in enumerate(self.model._cols):
                width=self._column_widths.get(col.key,self.table.columnWidth(i))
                width=max(1,round(width*size/old));self._column_widths[col.key]=width
                self.table.setColumnWidth(i,width)
            self.table.verticalHeader().setDefaultSectionSize(max(8,int(size*1.4)))
        finally:self._restoring=False
        self.units._settings[self._layout_key+'_fontSize']=size
        self._sync_sort_headers();self.store_layout()
    def _column_resized(self,index,old,width):
        if getattr(self,'_restoring',False):return
        if 0<=index<len(self.model._cols) and width>0:
            self._column_widths[self.model._cols[index].key]=width
        self.store_layout()
    def store_layout(self):
        if getattr(self,'_restoring',False):return
        settings={'widths':{},'hidden':{},'order':[]}
        h=self.table.horizontalHeader()
        for i,c in enumerate(self.model._cols):
            hidden=self.table.isColumnHidden(i)
            width=self._column_widths.get(c.key,c.default_width) if hidden else self.table.columnWidth(i)
            settings['widths'][c.key]=max(1,width);settings['hidden'][c.key]=self.column_modes.hidden.get(c.key,hidden) if hasattr(self,'column_modes') else hidden
        settings['order']=[self.model._cols[h.logicalIndex(i)].key for i in range(h.count())]
        self.units._settings[self._layout_key]=settings;self.units._schedule_settings_save()
    def restore_layout(self):
        self._restoring=True
        saved=self.units._settings.get(self._layout_key,{})
        size=self.units._settings.get(self._layout_key+'_fontSize')
        if size is not None:
            font=self.table.font();font.setPointSize(max(5,min(18,int(size))))
            self.table.setFont(font);self.table.horizontalHeader().setFont(font)
            self.table.verticalHeader().setDefaultSectionSize(max(8,int(font.pointSize()*1.4)))
        basics={'items':{'type','name','weight','power','battleType','costBuy'},'soldiers':{'type','armor','_armor_options','costBuy','minStats.tu','maxStats.tu','minStats.health','maxStats.health'},'alienRaces':{'id','members','membersRandom'},'research':{'name','lookup','cost','points','dependencies','requires','unlocks','needItem','neededItem'},'manufacture':{'name','category','space','time','cost','requiredItems','producedItems','requires'}}[self.section]
        for i,c in enumerate(self.model._cols):
            width=max(compact_numeric_width(self.table),c.default_width) if c.typ in (int,float,bool) else c.default_width
            if c.key.startswith(('_member.','_random.')):width=120 if c.key.startswith('_member.') else 160
            stored=saved.get('widths',{}).get(c.key,width)
            width=stored if stored>0 else width
            self._column_widths[c.key]=width;self.table.setColumnWidth(i,width)
            self.table.setColumnHidden(i,saved.get('hidden',{}).get(c.key,c.key not in basics and not c.key.startswith(('_member.','_random.')) and c.key not in ('_label','_source')))
        h=self.table.horizontalHeader();keys=[c.key for c in self.model._cols]
        for visual,key in enumerate(saved.get('order',[])):
            if key in keys:h.moveSection(h.visualIndex(keys.index(key)),min(visual,h.count()-1))
        self._restoring=False
        self._sync_sort_headers()
    def restore_default_layout(self):
        self.units._settings.pop(self._layout_key,None)
        self.column_modes.mode='custom';self.column_modes.hidden.clear()
        self._restoring=True
        header=self.table.horizontalHeader()
        for logical in range(header.count()):header.moveSection(header.visualIndex(logical),logical)
        self._restoring=False
        self.restore_layout();self.column_modes.refresh();self.store_layout();self._sync_column_checks();self.apply_filter()
    def _queue_search(self,*_):
        if not hasattr(self,'_search_timer'):
            self._search_timer=QTimer(self);self._search_timer.setSingleShot(True);self._search_timer.setInterval(120);self._search_timer.timeout.connect(self.apply_filter)
        self._search_timer.start()
    @timed_action('filter')
    def apply_filter(self,*_):
        if hasattr(self,'_search_timer'):self._search_timer.stop()
        visible={i for i in range(len(self.model._cols)) if not self.table.isColumnHidden(i)}
        valid=self.proxy.set_filter(self.search.text(),visible)
        self.search.setStyleSheet('' if valid or not self.search.text() else 'QLineEdit{border:1px solid red;background:#ffe0e0;}')
        if self.selected_files is not None:self.proxy.set_allowed_paths(self.selected_files)
        self.count.setText(f'{self.proxy.rowCount()} / {self.model.rowCount()} {TITLES[self.section].lower()}')
        if hasattr(self.window,'update_row_count'):self.window.update_row_count()
        if hasattr(self,'column_modes'):self.column_modes.update_listed()
        self.refresh_details()
    @timed_action('battle_type_filter')
    def set_battle_types(self,values):
        self._battle_type_values=set(values)
        for n,action in self._battle_type_actions.items():
            action.blockSignals(True);action.setChecked(n in values);action.blockSignals(False)
        self.proxy.set_battle_types(values);self.column_modes.update_allowed();self.column_modes.apply();self.apply_filter()
    def _battle_type_toggled(self,number,checked):
        values={n for n,_ in BATTLE_TYPES} if self._battle_type_values is None else set(self._battle_type_values)
        if checked:values.add(number)
        else:values.discard(number)
        self.set_battle_types(values)
    def build_columns(self):
        from .column_choices import populate
        self._column_actions,self._column_group_actions=populate(self,self.columns_menu,self.table,self.model._cols,GROUPS[self.section],self.set_columns,self.units._column_menu_name,allowed=self.column_modes.allowed)
        for label,show in [('Deselect all',False),('Select all',True)]:
            action=QAction(label,self.columns_menu);action.triggered.connect(lambda _=False,show=show:self.set_columns(range(len(self.model._cols)),show));self.columns_menu.insertAction(self.columns_menu.actions()[0],action)
        self.column_modes.add_actions(self.columns_menu)
        self.columns_menu.addAction('Restore default layout',self.restore_default_layout)
    def _sync_column_checks(self):
        if hasattr(self.columns_menu,'_sync_choices'):self.columns_menu._sync_choices();return
        if hasattr(self,'_column_actions'):
            sync_column_checks(self.table,self.model._cols,self._column_actions,self._column_group_actions,GROUPS[self.section])
    @timed_action('columns')
    def set_columns(self,indices,show):
        self.column_modes.set_columns(indices,show)
    def build_mods(self):
        menu=self.menus['Mods']
        for a in menu.actions():
            if a.menu():a.menu().deleteLater()
        menu.clear()
        # Explicit Python references complement the native menu/action ownership.
        # Avoid collecting styled submenu wrappers while their actions are live.
        self._mod_menus=[];self._mod_menu_actions=[]
        bymod={}
        for info in self.session.infos:
            if isinstance(info['loaded'].doc.get(self.section),list):bymod.setdefault(info['mod_name'],[]).append(info)
        for mod,infos in bymod.items():
            sub=_ScrollableColumnsMenu(mod,menu);menu.addMenu(sub)
            self._mod_menus.append(sub)
            self._mod_menu_actions.append(sub.menuAction())
            from .editor_controls import configure_menu_font
            configure_menu_font(sub)
            sub.addAction('Select all',lambda _=False,infos=infos:self.set_files(infos,True));sub.addAction('Deselect all',lambda _=False,infos=infos:self.set_files(infos,False))
            sub.addSeparator()
            for info in infos:
                a=QAction(Path(info['path']).name,sub);sub.add_column_action(a);a.setToolTip(info['path']);a.setData(info['path'])
                a.setCheckable(True);a.setChecked(self.selected_files is None or info['path'] in self.selected_files)
                a.toggled.connect(lambda checked,info=info:self.set_files([info],checked))
        if not bymod:menu.addAction('No loaded files').setEnabled(False)
        self._update_mod_summary()
    @timed_action('source_filter')
    def set_files(self,infos,checked):
        if self.selected_files is None:self.selected_files={i['path'] for i in self.session.infos}
        for info in infos:
            if checked:self.selected_files.add(info['path'])
            else:self.selected_files.discard(info['path'])
        for root in self.menus['Mods'].actions():
            if root.menu():
                for action in root.menu().actions():
                    if action.isCheckable():
                        action.blockSignals(True);action.setChecked(action.data() in self.selected_files);action.blockSignals(False)
        self._update_mod_summary()
        self.apply_filter()
    def _update_mod_summary(self):
        paths={i['path'] for i in self.session.infos if isinstance(i['loaded'].doc.get(self.section),list)}
        checked=len(paths if self.selected_files is None else paths&self.selected_files)
        self.menus['Mods'].setTitle(f'Mods ({checked}/{len(paths)})' if paths else 'Mods')
    def current(self,index=None):
        index=index if index is not None else self.table.currentIndex()
        if not index.isValid():return None
        src=self.proxy.mapToSource(index)
        return self.model.ids[src.row()],self.model._cols[src.column()].key,src
    def _clicked(self,index):
        if (getattr(self.table,'_selection_dragged',False) or
                getattr(self.table,'_selection_modifiers',Qt.NoModifier)&(Qt.ControlModifier|Qt.ShiftModifier|Qt.AltModifier)):return
        self.table._inline_trigger='mouse_click'
        current=self.current(index)
        if not current:return
        ident,field,src=current
        if field in (IDENTITY[self.section],'_source'):return
        value=self.model.actual(src.row(),src.column())
        if isinstance(value,(dict,list)) or field in COMPLEX_FIELDS or field.startswith(('_member.','_random.')):self.edit_field(index)
        else:self.table.edit(index)
    @timed_action('collection_editor')
    def edit_field(self,index=None):
        current=self.current(index)
        if not current:return
        ident,field,src=current
        if field.startswith('_member.'):field='members'
        if field.startswith('_random.'):field='membersRandom'
        if field=='_label':
            self.table.edit(index if index is not None else self.table.currentIndex());return
        if (field.startswith('_') and not field.startswith('_comment.')) or field==IDENTITY[self.section]:return
        from .collection_editor import open_domain
        open_domain(self,index)
    def edit_yaml_field(self,field):
        current=self.current()
        if current:FieldDialog(self.session,self.section,current[0],field,self).exec()
    @timed_action('source_open')
    def open_source(self,index=None):
        current=self.current(index)
        if not current:return
        ident,field,_=current
        if field=='_label':
            from ..model.name_edits import source_hunk
            hunk=source_hunk(self.session,self.section,ident)
            if hunk:open_source_hunk(hunk,self)
            return
        r=self.session.source(self.section,ident,field) or self.session.default_target(self.section,ident,IDENTITY[self.section])
        if r:
            line=self.session.field_line(r,field);open_source_hunk(SourceHunk(r.path,line,line),self)
    def context_menu(self,pos):
        index=self.table.indexAt(pos)
        if not index.isValid():return
        menu=QMenu(self)
        from .clipboard_actions import add_actions
        add_actions(menu,self.table,index)
        current=self.current(index)
        if current:
            from .relationship_navigation import add_links
            add_links(menu,self.session,self.window,self.section,current[0],current[1])
        menu.addAction('Edit value…',lambda:self.edit_field(index))
        if current[1]!='_label':menu.addAction('Source location / move / remove…',lambda:FieldDialog(self.session,self.section,current[0],current[1],self).exec())
        menu.addAction('Open exact source',lambda:self.open_source(index));menu.exec(self.table.viewport().mapToGlobal(pos))
    def discard_selected(self):
        keys=set()
        for index in self.table.selectionModel().selectedIndexes():
            current=self.current(index)
            if current:
                field=current[1]
                field='members' if field.startswith('_member.') else 'membersRandom' if field.startswith('_random.') else field
                if field=='_label':
                    from ..model.field_history import localized_name
                    _,key,_,_=localized_name(self.session,self.section,current[0])
                    keys.add(('@language',key,str(getattr(self.units._cosmetics_index,'selected_language',''))))
                else:keys.add((self.section,current[0],field))
        stack=self.session.history(self.section);stack.beginMacro('Discard selected domain changes')
        try:
            for key in keys:
                if key in self.session.changes:stack.push(DomainCommand(self.session,key,self.session.changes[key],None))
        finally:stack.endMacro()
    @timed_action('yaml_panel')
    @preserve_dimensions
    def refresh_details(self):
        if not self.details.isVisible():return
        current=self.current()
        if not current:self.details.clear();return
        ident,field,_=current;node,origins=self.session.effective(self.section,ident)
        self.details.set_definition(ident,node,origins)
    def open_link(self,url):
        section=next((s for s in ('units','items','soldiers','alienRaces','armors') if s.casefold()==url.scheme().casefold()),url.scheme())
        self.window.navigate_rule(section,unquote(url.path()))
    def select_rule(self,ident):
        if ident not in self.model.ids:return
        if hasattr(self,'_search_timer') and self._search_timer.isActive():self.apply_filter()
        self.proxy._navigation_row=self.model.ids.index(ident);self.proxy.invalidateFilter()
        column=next((n for n in range(self.model.columnCount()) if not self.table.isColumnHidden(n)),0)
        src=self.model.index(self.model.ids.index(ident),column);index=self.proxy.mapFromSource(src)
        self.table.selectionModel().setCurrentIndex(index,QItemSelectionModel.ClearAndSelect);self.table.scrollTo(index);self._details_action.setChecked(True);self.refresh_details()
