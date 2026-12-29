"""Cell-anchored, nonmodal collection editing with explicit commit semantics."""
from copy import deepcopy
from PySide6.QtCore import Qt,QEvent,QObject,QPersistentModelIndex,QModelIndex,QPoint
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import QFrame,QVBoxLayout,QPlainTextEdit,QLabel,QApplication,QWidget
from ..model.collection_text import CollectionText,same,trim_lines
from ..io.domain_text import parser,plain
from ..diagnostics import operation_id,record,details
from ..performance import timed_action
COLLECTION_EDITOR_PATCH_VERSION='1.28.0'

LIST_FIELDS={'members','membersRandom','compatibleAmmo','corpseBattle','soldierNames','requires','dependencies','unlocks','disables','reenables','getOneFree','requiresBaseFunc','spawnedItemList','increaseCounter','decreaseCounter','builtInWeapons','builtInWeaponSets','weightedBuiltInWeaponSets','requiresBuyBaseFunc','requiresBuyCountry','categories','skills','aggroSound','moveSound','deathSound','berserkSound','panicSound','selectUnitSound','startMovingSound','selectWeaponSound','annoyedSound'}
LIST_FIELDS.add('randomProducedItems')

class CollectionInput(QPlainTextEdit):
    def __init__(self,owner):
        super().__init__(owner);self.owner=owner;self.setTabChangesFocus(False)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
    def keyPressEvent(self,event):
        key=event.key();mods=event.modifiers()
        if key in (Qt.Key_Return,Qt.Key_Enter):
            if mods&Qt.ShiftModifier:
                self.insertPlainText('\n');self.owner.grow();return
            self.owner.finish();return
        if key==Qt.Key_Escape:self.owner.cancel();return
        if key==Qt.Key_A and mods==(Qt.ControlModifier|Qt.ShiftModifier):self.owner.finish(deselect=True);return
        if key==Qt.Key_S and mods&Qt.ControlModifier:
            if self.owner.finish():self.owner.host.units_view._save_units()
            return
        super().keyPressEvent(event)

class CollectionEditor(QFrame):
    def __init__(self,host,view,index,field,value,commit,identity):
        super().__init__(host,Qt.Tool|Qt.FramelessWindowHint)
        self.host=host;self.view=view;self.index=QPersistentModelIndex(index)
        self.field=field;self.identity=identity;self.commit_value=commit;self._finishing=False
        self.operation=operation_id()
        self.setObjectName('collectionEditor');self.setAttribute(Qt.WA_DeleteOnClose)
        self.setStyleSheet('QFrame#collectionEditor{background:#ffffdc;border:1px solid #929292;} QPlainTextEdit{background:#ffffdc;color:#181818;border:0;} QLabel{background:#ffffdc;color:#6b5600;}')
        layout=QVBoxLayout(self);layout.setContentsMargins(3,3,3,3);layout.setSpacing(2)
        self.text=CollectionInput(self);self.text.setFont(view.font());layout.addWidget(self.text)
        self.error=QLabel(self);self.error.setWordWrap(True);self.error.hide();layout.addWidget(self.error)
        self.codec=CollectionText(field,value);self.original=deepcopy(value)
        try:initial=self.codec.encode()
        except (ValueError,TypeError) as exc:
            initial=CollectionText('__existing_value',value).encode()
            self.error.setText(str(exc)+' — existing contents retained; correct their structure or press Escape.');self.error.show()
        self.text.setPlainText(initial);self.text.setToolTip(self.codec.hint)
        self.text.textChanged.connect(self.grow)
        self.text.textChanged.connect(self.update_warning)
        self._outside=OutsideCommit(self);QApplication.instance().installEventFilter(self._outside)
        self.grow();self.show();self.raise_();self.text.setFocus(Qt.OtherFocusReason)
        record('editor_open',operation_id=self.operation,trigger='collection',section=identity[0],entry_id=identity[1],field=field,initial_value=value)

    def update_warning(self):
        try:value=self.codec.decode(self.text.toPlainText())
        except ValueError as exc:
            self.error.setText(str(exc));self.error.show();self.grow();return
        from ..model.advisory import text
        message=text(self.identity[0],self.field,value,getattr(self.host,'project',None),ident=self.identity[1])
        self.error.setText(message);self.error.setVisible(bool(message))
        self.grow()

    def grow(self):
        if self._finishing:return
        index=QModelIndex(self.index)
        if not index.isValid():return
        rect=self.view.visualRect(index);anchor=self.view.viewport().mapToGlobal(rect.bottomLeft()+QPoint(0,1))
        area=self.view.screen().availableGeometry();metrics=self.text.fontMetrics()
        longest=max((metrics.horizontalAdvance(line) for line in self.text.toPlainText().splitlines()),default=0)
        width=min(max(rect.width(),280,longest+30),max(100,min(640,area.width()-20)))
        self.resize(width,self.height());self.text.document().setTextWidth(max(50,width-12))
        # QPlainTextDocumentLayout's size is expressed in text lines.
        lines=max(self.text.blockCount(),int(self.text.document().size().height()))
        height=min(max(42,lines*metrics.lineSpacing()+14)+(self.error.sizeHint().height()+4 if self.error.isVisible() else 0),max(42,area.height()-30))
        self.resize(width,height)
        self.move(min(max(area.left()+4,anchor.x()),area.right()-width-4),min(max(area.top()+4,anchor.y()),area.bottom()-height-4))

    @timed_action('collection_commit')
    def finish(self,deselect=False):
        if self._finishing:return True
        try:
            record('edit_commit_request',operation_id=self.operation,section=self.identity[0],entry_id=self.identity[1],field=self.field,submitted_text=self.text.toPlainText())
            if not self.index.isValid():raise ValueError('The edited row changed. Copy the draft, then cancel and reopen the field.')
            value=self.codec.decode(self.text.toPlainText())
            if not same(value,self.original):
                self._finishing=True
                try:target=self.commit_value(value,self.operation)
                finally:self._finishing=False
                details('edit_targets',[dict(section=self.identity[0],entry_id=self.identity[1],field=self.field,old=self.original,parsed_value=value,result='accepted',**(target or {}))],operation_id=self.operation)
                record('edit_result',operation_id=self.operation,changed=1,parsed_value=value)
            else:record('edit_result',operation_id=self.operation,changed=0,reason='editor_unchanged')
        except (ValueError,TypeError,OverflowError) as exc:
            record('edit_rejected',operation_id=self.operation,changed=0,reason=str(exc))
            self.error.setText(str(exc));self.error.show();self.grow();self.show();self.activateWindow();self.text.setFocus();return False
        self._finishing=True
        if getattr(self.host,'_collection_editor',None) is self:self.host._collection_editor=None
        QApplication.instance().removeEventFilter(self._outside)
        if deselect:self.view.clearSelection()
        self.close();self.host.units_view._update_change_action_buttons();self.view.setFocus(Qt.OtherFocusReason);return True

    def cancel(self):
        record('editor_cancel',operation_id=self.operation,reason='escape',submitted_text=self.text.toPlainText())
        self._finishing=True
        if getattr(self.host,'_collection_editor',None) is self:self.host._collection_editor=None
        QApplication.instance().removeEventFilter(self._outside)
        self.close();self.host.units_view._update_change_action_buttons();self.view.setFocus(Qt.OtherFocusReason)

class OutsideCommit(QObject):
    def __init__(self,editor):super().__init__(editor);self.editor=editor
    def eventFilter(self,obj,event):
        editor=self.editor
        if editor._finishing:return False
        if event.type()==QEvent.MouseButtonPress and isinstance(obj,QWidget):
            # A standard text context menu is a separate window. Its actions
            # belong to this edit, even though their widget parent is elsewhere.
            from PySide6.QtWidgets import QMenu
            popup=QApplication.activePopupWidget()
            if isinstance(obj,QMenu) or isinstance(popup,QMenu):return False
            current=obj
            while current is not None:
                if current is editor:return False
                current=current.parentWidget()
            return not editor.finish()
        return False

def flush(window):
    editor=getattr(window,'_collection_editor',None)
    return editor is None or editor.finish()

def _open(host,view,index,field,value,commit,identity):
    current=getattr(host,'_collection_editor',None)
    if current:
        if current.identity==identity and current.field==field:
            current.text.setFocus();return current
        if not current.finish():return current
    try:editor=CollectionEditor(host,view,index,field,value,commit,identity)
    except (ValueError,TypeError) as exc:
        # Never replace invalid work-in-progress source with an empty list.
        from PySide6.QtWidgets import QToolTip
        QToolTip.showText(view.viewport().mapToGlobal(view.visualRect(index).bottomLeft()),str(exc),view)
        return None
    host._collection_editor=editor
    # The application's Save must be available even before the draft is committed.
    host.units_view._btn_save.setEnabled(True)
    return editor

def open_domain(view,index=None):
    index=index if index is not None else view.table.currentIndex()
    current=view.current(index)
    if not current:return
    ident,field,source=current
    if field.startswith('_member.'):field='members'
    elif field.startswith('_random.'):field='membersRandom'
    from ..model.domain_project import MISSING
    value=view.session.value(view.section,ident,field)
    was_missing=value is MISSING
    if value is MISSING:value=[] if field in LIST_FIELDS else {}
    target=view.session.default_target(view.section,ident,field)
    original_value=deepcopy(value)
    def commit(value,operation=None):
        if ident not in view.session.ids(view.section):raise ValueError('The definition is no longer loaded')
        current=view.session.value(view.section,ident,field)
        if (current is MISSING)!=was_missing or current is not MISSING and not same(plain(current),original_value):raise ValueError('The field changed while this box was open. Copy the draft and reopen the field.')
        live=next((r for r in view.session.targets(view.section,ident) if target and r.key==target.key),None)
        if live is None:raise ValueError('The source destination changed. Copy the draft and reopen the field.')
        view.session.change(view.section,ident,field,value,live,operation=operation)
        return dict(source_file=live.path,target=[view.section,ident,field])
    return _open(view.window,view.table,index,field,value,commit,(view.section,ident))

def open_units(units,row,col):
    if not 0<=row<len(units._rows) or not 0<=col<len(units._columns):return
    model=units._model;column=units._columns[col];field=column.key;record=units._rows[row]
    index=units._proxy.mapFromSource(model.index(row,col));original=record.get(field,'')
    if field.startswith('_armor.') or field=='tags' or field.startswith('tags.'):
        from ..model.domain_project import MISSING
        section='armors' if field.startswith('_armor.') else 'units'
        ident=str(record.get('armor' if section=='armors' else 'type',''));field=field[7:] if section=='armors' else field;session=units._project_session
        value=session.value(section,ident,field)
        was_missing=value is MISSING
        if value is MISSING:value=[] if field in LIST_FIELDS else {}
        target=session.default_target(section,ident,field)
        original_value=deepcopy(value)
        def commit(value,operation=None):
            current=session.value(section,ident,field)
            if (current is MISSING)!=was_missing or current is not MISSING and not same(plain(current),original_value):raise ValueError('The field changed while this box was open. Copy the draft and reopen the field.')
            live=next((r for r in session.targets(section,ident) if target and r.key==target.key),None)
            if live is None:raise ValueError('The source destination changed. Copy the draft and reopen the field.')
            session.change(section,ident,field,value,live,operation=operation)
            return dict(source_file=live.path,target=[section,ident,field])
        identity=(section,ident)
    else:
        text=trim_lines(str(original)).strip('\n')
        value=plain(parser().load(text)) if text.strip() else [] if field in LIST_FIELDS else {}
        ident=str(record.get('type',''));identity=('units',ident)
        original_value=deepcopy(value)
        def commit(value,operation=None):
            current=next((n for n,r in enumerate(units._rows) if str(r.get('type',''))==ident),None)
            if current is None:raise ValueError('The unit is no longer loaded')
            existing=trim_lines(str(units._rows[current].get(field,''))).strip('\n')
            current_value=plain(parser().load(existing)) if existing.strip() else [] if field in LIST_FIELDS else {}
            if not same(current_value,original_value):raise ValueError('The field changed while this box was open. Copy the draft and reopen the field.')
            column_index=units._column_index_for_key(field)
            from ..model.table_model import CellEditCommand
            from io import StringIO
            y=parser();y.indent(mapping=2,sequence=2,offset=0);buffer=StringIO();y.dump(value,buffer)
            encoded=trim_lines(buffer.getvalue().removesuffix('...\n')).rstrip('\n')
            if not same(plain(parser().load(encoded)),value):raise ValueError('The field could not be serialized without changing its structure')
            units._undo_stack.push(CellEditCommand(model,[(current,column_index,units._rows[current].get(field,''),encoded)],f'Edit {field}',operation=operation))
            return dict(source_file=units._rows[current].get('_edited_keys',{}).get(field),target=[current,column_index])
    return _open(units.window(),units.table,index,field,value,commit,identity)
