"""Clipboard menus and keys share existing typed edit/undo/source commands."""
import csv,io
from PySide6.QtCore import QObject,QEvent,Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication,QToolTip
CLIPBOARD_ACTIONS_PATCH_VERSION='1.28.0'

def targets(table,index):
    selected=list(table.selectionModel().selectedIndexes()) if table.selectionModel() else []
    return selected if index in selected else [index] if index.isValid() else selected

def copy(table,index):
    indices=targets(table,index)
    if not indices:return False
    rows=sorted({i.row() for i in indices});cols=sorted({i.column() for i in indices});lookup={(i.row(),i.column()):i for i in indices}
    out=io.StringIO();writer=csv.writer(out,delimiter='\t',lineterminator='\n')
    for row in rows:writer.writerow(['' if (row,col) not in lookup or lookup[row,col].data(Qt.EditRole) is None else str(lookup[row,col].data(Qt.EditRole)) for col in cols])
    QApplication.clipboard().setText(out.getvalue().removesuffix('\n'));return True

def paste(table,index):
    from .datasheet_edit import logical_value
    from ..diagnostics import source_index
    from ..model.advisory import parse_edit
    from ..io.domain_text import dump
    from ..model.table_model import CellEditCommand
    text=QApplication.clipboard().text()
    if not index.isValid() or not text:return False
    try:
        # A multiline YAML cell is one value when the target is a collection.
        source=source_index(index);owner=source.model();column=owner._cols[source.column()]
        rows=list(csv.reader(io.StringIO(text),delimiter='\t'))
        if column.editor=='yaml' and '\t' not in text:rows=[[text]]
        cells=[]
        if len(rows)==1 and len(rows[0])==1:cells=[(i,rows[0][0]) for i in targets(table,index)]
        else:
            columns=[c for c in range(index.column(),table.model().columnCount()) if not table.isColumnHidden(c)]
            for r,values in enumerate(rows):
                for c,value in enumerate(values):
                    if index.row()+r<table.model().rowCount() and c<len(columns):cells.append((table.model().index(index.row()+r,columns[c]),value))
        native=[];pending={};seen=set();session=getattr(owner,'session',None) or getattr(owner,'_domain_session',None)
        for proxy,raw in cells:
            target=source_index(proxy)
            if not target.isValid() or not target.model().flags(target)&Qt.ItemIsEditable:continue
            col=owner._cols[target.column()];field=col.key
            if col.editor=='yaml':
                from ..model.collection_text import CollectionText
                value=CollectionText(field,logical_value(target)).decode(raw)
            else:value=parse_edit(raw,col.typ)
            if hasattr(owner,'session'):
                section=owner.section;ident=owner.ids[target.row()]
                if field.startswith(('_member.','_random.')):
                    from copy import deepcopy
                    root='members' if field.startswith('_member.') else 'membersRandom';slot=int(field.split('.')[1]);key=(section,ident,root)
                    old=deepcopy(pending.get(key,session.value(section,ident,root)))
                    if not isinstance(old,list):old=[]
                    while len(old)<=slot:old.append([] if root=='membersRandom' else '')
                    old[slot]=value;field=root;value=old
                    pending[key]=value
                    continue
                key=(section,ident,field)
            elif field.startswith(('_armor.','tags.')) or field in ('tags','_label'):
                armor=field.startswith('_armor.');key=('armors' if armor else 'units',str(owner._rows[target.row()].get('armor' if armor else 'type','')),field[7:] if armor else field)
            else:
                key=(target.row(),target.column())
                if col.editor=='yaml':value=dump(value).rstrip('\n')
            if key in seen:continue
            seen.add(key)
            if len(key)==3:pending[key]=value
            else:native.append((target.row(),target.column(),logical_value(target),value))
        requests=[(*key,value) for key,value in pending.items()]
        linked=session.prepare_many(requests) if requests else None
        stack=session.history(requests[0][0]) if requests else getattr(owner,'_undo_stack',None)
        commands=([CellEditCommand(owner,native,'Paste cells')] if native else [])+([linked] if linked is not None else [])
        if stack is not None:
            stack.beginMacro('Paste cells')
            try:
                for command in commands:stack.push(command)
            finally:stack.endMacro()
        else:
            for command in commands:command.redo()
        return bool(commands)
    except (ValueError,TypeError,IndexError) as exc:
        QToolTip.showText(table.viewport().mapToGlobal(table.visualRect(index).bottomLeft()),str(exc),table);return False

def add_actions(menu,table,index):
    a=menu.addAction('Copy');a.setEnabled(bool(targets(table,index)));a.triggered.connect(lambda: (copy(table,index),menu.close()))
    a=menu.addAction('Paste');a.setEnabled(bool(QApplication.clipboard().text()) and any(i.flags()&Qt.ItemIsEditable for i in targets(table,index)));a.triggered.connect(lambda:(paste(table,index),menu.close()))
    menu.addSeparator()

class ClipboardKeys(QObject):
    def __init__(self,table):
        super().__init__(table);self.table=table;table.installEventFilter(self);table.viewport().installEventFilter(self)
    def eventFilter(self,obj,event):
        if event.type()==QEvent.KeyPress:
            if event.matches(QKeySequence.Copy):copy(self.table,self.table.currentIndex());return True
            if event.matches(QKeySequence.Paste):paste(self.table,self.table.currentIndex());return True
        return False

def install(window):
    for table in [window.units_view.table]+[view.table for view in window.domain_views.values()]:table._clipboard_keys=ClipboardKeys(table)
