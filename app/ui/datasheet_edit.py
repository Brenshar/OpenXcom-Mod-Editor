"""v1.11.0 scalar edits use frozen source targets and explicit commit results."""
from copy import deepcopy
import math
from PySide6.QtCore import Qt, QObject, QEvent, QModelIndex, QPersistentModelIndex, QTimer
from PySide6.QtWidgets import QLineEdit, QCheckBox, QComboBox, QApplication
from ..diagnostics import operation_id, record, details, selection, cell, source_index

DATASHEET_EDIT_PATCH_VERSION = '1.28.0'

class EditorTrace(QObject):
    def eventFilter(self, editor, event):
        state = getattr(editor, '_datasheet_edit', None)
        if state is None:
            return False
        if event.type() == QEvent.KeyPress:
            if event.text() and event.text().isprintable() and not state.get('first_input_logged'):
                state['first_input_logged']=True
                record('editor_first_input',operation_id=state['id'],text=event.text())
            reasons = {Qt.Key_Return:'enter', Qt.Key_Enter:'enter', Qt.Key_Tab:'tab',
                       Qt.Key_Backtab:'backtab', Qt.Key_Escape:'escape', Qt.Key_Left:'arrow_left',
                       Qt.Key_Right:'arrow_right', Qt.Key_Up:'arrow_up', Qt.Key_Down:'arrow_down'}
            if event.key() in reasons:
                state['reason'] = reasons[event.key()]
                if event.key() == Qt.Key_Escape:
                    state['cancelled'] = True
                    record('editor_cancel', operation_id=state['id'], reason='escape',
                           initial_value=state['old'], submitted_text=editor_text(editor))
                elif event.key() in (Qt.Key_Return,Qt.Key_Enter,Qt.Key_Tab,Qt.Key_Backtab):
                    # Validate before Qt's delegate closes the editor. Rejected
                    # text remains available for correction or Escape.
                    commit_editor(editor,state['view'].model(),QModelIndex(state['proxy']))
                    source=QModelIndex(state['source'])
                    if source.isValid() and getattr(source.model(),'_last_edit_rejected',False):return True
        elif event.type() == QEvent.FocusOut:
            if state['reason'] == 'unspecified':
                state['reason'] = 'focus_loss'
            if isinstance(editor,QLineEdit) and not state['cancelled'] and not state['committed']:
                commit_editor(editor,state['view'].model(),QModelIndex(state['proxy']))
                source=QModelIndex(state['source'])
                if source.isValid() and getattr(source.model(),'_last_edit_rejected',False):
                    def restore_focus():
                        from shiboken6 import isValid
                        if isValid(editor) and editor.window().isActiveWindow():editor.setFocus()
                    QTimer.singleShot(0,restore_focus)
                    return True
        return False

def editor_text(editor):
    if isinstance(editor, QLineEdit):
        return editor.text()
    if isinstance(editor, QCheckBox):
        return editor.isChecked()
    if isinstance(editor, QComboBox):
        return editor.currentText()
    return None

def logical_value(index):
    model=index.model()
    if hasattr(model,'actual'):
        from ..model.domain_project import MISSING
        result=model.actual(index.row(),index.column())
        return {'missing':True} if result is MISSING else deepcopy(result)
    if hasattr(model,'_cols') and model._cols[index.column()].key in ('_label','_armor._label'):return deepcopy(index.data(Qt.EditRole))
    if hasattr(model,'_rows') and index.row()<len(model._rows):
        return deepcopy(model._rows[index.row()].get(model._cols[index.column()].key,''))
    return deepcopy(index.data(Qt.EditRole))

def capture_editor(editor, view, index):
    if editor is None:
        return editor
    # The original selection remains the transaction target if focus/current
    # selection changes before Qt delivers commitData.
    indices = list(view.selectionModel().selectedIndexes()) if view.selectionModel() else []
    if index not in indices:
        indices = [index]
    source = source_index(index)
    name_session=getattr(source.model(),'session',None) or getattr(source.model(),'_domain_session',None)
    targets = [QPersistentModelIndex(source_index(i)) for i in indices]
    state = {'id':operation_id(), 'view':view, 'source':QPersistentModelIndex(source),'proxy':QPersistentModelIndex(index),
             'targets':targets, 'snapshot':selection(view), 'old':logical_value(source),
             'initial_text':None, 'reason':'unspecified', 'cancelled':False, 'committed':False,
             'trigger':'typing' if view.property('_typing_to_edit') else (getattr(view, '_inline_trigger', None) or 'programmatic')}
    state['gesture_id']=getattr(view,'_last_gesture_id',None)
    state['name_locale']=str(getattr(name_session.units._cosmetics_index,'selected_language','')) if name_session is not None else None
    state['hidden_targets']={(p.row(),p.column()) for p,i in zip(targets,indices) if view.isColumnHidden(i.column()) or view.isRowHidden(i.row())}
    state['snapshot']['editable_cells']=sum(bool(p.model().flags(QModelIndex(p))&Qt.ItemIsEditable) for p in targets if p.isValid())
    editor._datasheet_edit = state
    state['user_edited']=state['trigger']=='typing'
    if isinstance(editor,QLineEdit):editor.textEdited.connect(lambda *_:state.update(user_edited=True))
    elif isinstance(editor,QComboBox):editor.activated.connect(lambda *_:state.update(user_edited=True))
    elif isinstance(editor,QCheckBox):editor.clicked.connect(lambda *_:state.update(user_edited=True))
    trace = EditorTrace(editor);editor.installEventFilter(trace);editor._datasheet_trace = trace
    editor.destroyed.connect(lambda *_:record('editor_close',operation_id=state['id'],reason=state['reason'],
                                            outcome='cancelled' if state['cancelled'] else 'committed' if state['committed'] else 'closed_without_commit'))
    return editor

def editor_ready(editor):
    state = getattr(editor, '_datasheet_edit', None)
    if state is not None and state['initial_text'] is None:
        editor.removeEventFilter(editor._datasheet_trace)
        editor.installEventFilter(editor._datasheet_trace)
        state['initial_text'] = editor_text(editor)
        record('editor_open', operation_id=state['id'], trigger=state['trigger'],
               gesture_id=state['gesture_id'],
               initial_value=state['old'], initial_text=state['initial_text'],
               selection=selection(state['view']), target_count=len(state['targets']))

def parse(text, typ):
    from ..model.advisory import parse_edit
    return parse_edit(text,typ)


def commit_editor(editor, model, index):
    state = getattr(editor, '_datasheet_edit', None)
    if state is None:
        view = editor.parentWidget()
        while view is not None and not hasattr(view, 'selectionModel'):
            view = view.parentWidget()
        if view is None:return False
        capture_editor(editor, view, index);state = editor._datasheet_edit
    if state['cancelled'] or state['committed']:
        return True
    submitted = editor_text(editor)
    if submitted is None:return False
    view = state['view'];source = QModelIndex(state['source']);owner = source.model() if source.isValid() else None
    if owner is None:
        record('edit_rejected',operation_id=state['id'],reason='source_index_invalidated',submitted_text=submitted)
        return True
    owner._last_edit_rejected = False
    current_selection = selection(view)
    record('edit_commit_request',operation_id=state['id'],reason=state['reason'],trigger=state['trigger'],
           gesture_id=state['gesture_id'],
           submitted_text=submitted,selection_at_open=state['snapshot'],selection_at_commit=current_selection)
    # Merely moving focus away from an untouched single-click editor must not
    # copy its old contents across the selection.
    if not state['user_edited'] and (submitted == state['initial_text'] or (state['initial_text'] is None and str(submitted).strip() == str(state['old'] or '').strip())):
        state['committed'] = True
        record('edit_result',operation_id=state['id'],changed=0,reason='editor_unchanged')
        return True
    source_col = owner._cols[source.column()]
    armor = source_col.key.startswith('_armor.')
    rows = [];requests = [];outcomes = [];dedup = set();changed = [];materialized=[]
    try:
        if source_col.key in ('_label','_armor._label'):
            name_session=getattr(owner,'session',None) or getattr(owner,'_domain_session',None)
            locale=str(getattr(name_session.units._cosmetics_index,'selected_language','')) if name_session is not None else None
            if state['name_locale']!=locale or logical_value(source)!=state['old']:
                raise ValueError('The language or name changed while this editor was open. Reopen the name field before editing.')
        parsed = parse(submitted, source_col.typ)
        for persistent in state['targets']:
            target = QModelIndex(persistent)
            description = cell(target)
            reason = None
            if not target.isValid() or target.model() is not owner:
                reason = 'invalidated_target'
            elif (target.row(),target.column()) in state['hidden_targets']:
                reason = 'hidden'
            elif not owner.flags(target) & Qt.ItemIsEditable:
                reason = 'read_only'
            else:
                column = owner._cols[target.column()]
                if column.typ is not source_col.typ or column.editor != source_col.editor:
                    reason = 'incompatible'
            if reason:
                outcomes.append({'cell':description,'result':'skipped','reason':reason});continue
            old = logical_value(target)
            if type(old) is type(parsed) and old == parsed:
                outcomes.append({'cell':description,'result':'skipped','reason':'unchanged'});continue
            target_armor=column.key.startswith('_armor.')
            target_tag=column.key.startswith('tags.')
            target_name=column.key in ('_label','_armor._label')
            if target_name:
                session=getattr(owner,'session',None) or getattr(owner,'_domain_session',None)
                if session is None:raise ValueError('No loaded language session')
                key=(owner.section,owner.ids[target.row()],'_label') if hasattr(owner,'session') else ('armors' if target_armor else 'units',str(owner._rows[target.row()].get('armor' if target_armor else 'type') or ''),'_label')
            elif target_armor:
                key = ('armors',str(owner._rows[target.row()].get('armor') or ''),column.key[7:])
                session = getattr(owner,'_domain_session',None)
                if session is None:raise ValueError('No shared armor session is loaded')
            elif target_tag:
                key=('units',str(owner._rows[target.row()].get('type') or ''),column.key)
                session=getattr(owner,'_domain_session',None)
                if session is None:raise ValueError('No loaded rules session')
            elif hasattr(owner, 'session'):
                key = (owner.section,owner.ids[target.row()],column.key);session = owner.session
            else:
                key = (target.row(),target.column())
            if key in dedup:
                outcomes.append({'cell':description,'result':'skipped','reason':'shared_target_duplicate','target':list(key)});continue
            dedup.add(key)
            entry = {'cell':description,'target':list(key),'old':old,'submitted_text':submitted,'parsed_value':parsed,'result':'accepted'}
            outcomes.append(entry);changed.append(entry)
            materialized.append((entry,target,key))
            if target_name or target_armor or target_tag or hasattr(owner,'session'):
                requests.append((*key,parsed))
            else:
                rows.append((target.row(),target.column(),old,parsed))
        if requests and rows:
            # Validate the shared definitions before touching either family.
            # Both command types belong to the Units history, so one macro
            # preserves one user-visible undo across native and linked fields.
            from ..model.table_model import CellEditCommand
            linked=session.prepare_many(requests,operation=state['id'])
            native=CellEditCommand(owner,rows,'Edit selected cells',operation=state['id'])
            stack=owner._undo_stack
            if stack is not None:
                stack.beginMacro('Edit selected cells')
                try:
                    stack.push(native)
                    if linked is not None:stack.push(linked)
                finally:stack.endMacro()
            else:
                native.redo()
                if linked is not None:linked.redo()
        elif requests:
            session.change_many(requests,operation=state['id'])
        elif rows:
            from ..model.table_model import CellEditCommand
            command = CellEditCommand(owner,rows,'Edit selected cells',operation=state['id'])
            if owner._undo_stack is not None:owner._undo_stack.push(command)
            else:command.redo()
        state['committed'] = True
        actual_changed=0
        for entry,target,key in materialized:
            if len(key)==3:
                from ..model.domain_project import MISSING
                if key[2]=='_label':
                    from ..model.field_history import localized_name
                    actual,name_key,origin,_=localized_name(session,key[0],key[1])
                    locale=str(session.units._cosmetics_index.selected_language)
                    pending=session.changes.get(('@language',name_key,locale))
                    entry['source_file']=pending.target.path if pending else str(origin.path) if origin else None
                    entry['language_key']=name_key;entry['locale']=locale
                else:
                    actual=session.value(*key)
                    actual={'missing':True} if actual is MISSING else deepcopy(actual)
                    origin=session.source(*key)
                    entry['source_file']=origin.path if origin else None
            else:
                actual=logical_value(target)
                row=owner._rows[target.row()];field=owner._cols[target.column()].key
                entry['source_file']=(row.get('_edited_keys') or {}).get(field)
            entry['resulting_value']=actual
            value_changed=type(entry['old']) is not type(actual) or entry['old']!=actual
            entry['value_changed']=value_changed
            actual_changed+=int(value_changed)
        details('edit_targets',outcomes,operation_id=state['id'])
        record('edit_result',operation_id=state['id'],submitted_text=submitted,parsed_value=parsed,
               attempted=len(state['targets']),accepted=len(changed),skipped=len(outcomes)-len(changed),rejected=0,changed=actual_changed,
               selection=selection(view))
    except (ValueError,TypeError,OverflowError) as exc:
        owner._last_edit_rejected = True
        editor.setToolTip(str(exc));editor.setStyleSheet('border:1px solid #d05050;')
        record('edit_rejected',operation_id=state['id'],submitted_text=submitted,reason=str(exc),changed=0,
               attempted=len(state['targets']),selection=current_selection)
    return True
