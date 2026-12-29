"""Selected-entry reload command, background preparation, durable conflict report."""
from time import perf_counter
from PySide6.QtCore import QObject,Signal,QRunnable,QThreadPool,Qt,Slot,QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QPushButton,QMessageBox,QDialog,QVBoxLayout,QPlainTextEdit,QHBoxLayout,QLabel
from ..model.selected_reload import snapshot,prepare,publish
from ..model.domain_project import MISSING,DomainCommand

SELECTED_REFRESH_PATCH_VERSION='1.10.0_selected_reload_and_interaction'

class _Result(QObject):done=Signal(object)
class _ReloadJob(QRunnable):
    def __init__(self,state,root):
        super().__init__();self.state=state;self.root=root;self.result=_Result()
    def run(self):
        start=perf_counter()
        try:result=prepare(self.state,self.root);error=''
        except Exception as exc:result=None;error=str(exc)
        self.result.done.emit((result,error,(perf_counter()-start)*1000))

class RefreshCommand(QObject):
    def __init__(self,window):
        super().__init__(window);self.window=window;self.job=None;self.root=None
    def selected(self):
        page=self.window.tabs.currentWidget()
        if hasattr(page,'section'):
            current=page.current();return (page.section,current[0]) if current else None
        context=self.window.performance.context(page)
        return ('units',context['entry_id']) if context.get('entry_id') else None
    def start(self):
        window=self.window
        if self.job is not None:return
        self.root=self.selected()
        if self.root is None:
            window.status_bar.showMessage('Select an entry to reload.',5000);return
        try:state=snapshot(window.project)
        except Exception as exc:self._failed(str(exc));return
        self.job=_ReloadJob(state,self.root)
        self.job.result.done.connect(self.finish,Qt.QueuedConnection)
        window._refresh_jobs.add(self.job)
        for button in window._selected_refresh_buttons:button.setEnabled(False)
        window.status_bar.showMessage(f'Reloading {self.root[1]} and referenced assets…')
        QThreadPool.globalInstance().start(self.job)
    @Slot(object)
    def finish(self,payload):
        result,error,milliseconds=payload;window=self.window
        if self.job is not None:window._refresh_jobs.discard(self.job)
        self.job=None
        for button in window._selected_refresh_buttons:button.setEnabled(True)
        if error:self._failed(error);return
        state=window.units_view._capture_datasheet_selection_state()
        domain_state={}
        for name,view in window.domain_views.items():
            current=view.current()
            domain_state[name]=(current[:2] if current else None,view.table.horizontalScrollBar().value(),view.table.verticalScrollBar().value())
        try:
            with window.performance.span('selected_reload.publish',**dict(tab=self.root[0],entry_id=self.root[1])):
                affected=publish(window.project,result)
            window.units_view._restore_datasheet_selection_state(state)
            from PySide6.QtCore import QItemSelectionModel
            for name,(current,horizontal,vertical) in domain_state.items():
                view=window.domain_views[name]
                if current and current[0] in view.model.ids:
                    row=view.model.ids.index(current[0]);col=next((n for n,c in enumerate(view.model._cols) if c.key==current[1]),0)
                    target=view.proxy.mapFromSource(view.model.index(row,col))
                    if not target.isValid():view.proxy._navigation_row=row;view.proxy.invalidateFilter();target=view.proxy.mapFromSource(view.model.index(row,col))
                    view.table.selectionModel().setCurrentIndex(target,QItemSelectionModel.ClearAndSelect)
                view.table.horizontalScrollBar().setValue(horizontal);view.table.verticalScrollBar().setValue(vertical)
        except Exception as exc:self._failed(str(exc));return
        report={'root':self.root,'status':'ok','duration_ms':round(milliseconds,2),'files':sorted(result.touched),
                'affected':sorted(affected),'missing_assets':result.missing_assets,'conflicts':list(result.conflicts),
                'message':f'Reloaded {self.root[1]}: {len(result.touched)} files, {len(result.assets)} referenced assets checked/invalidated. Unselected previews were not decoded.'}
        if result.conflicts:report['message']+=' Unsaved changes preserved; disk/editor conflicts require a choice before saving.'
        if result.missing_assets:report['message']+=' Some assets are missing; valid definition changes were loaded.'
        self._set_report(report)
        window.performance.record('selected_reload',duration_ms=round(milliseconds,3),tab=self.root[0],entry_id=self.root[1],files=len(result.touched),affected_definitions=len(affected),assets=len(result.assets),conflicts=len(result.conflicts))
        for page in [window.units_view]+list(window.domain_views.values()):
            visual=getattr(page,'visuals',getattr(page,'_cosmetics_panel',None))
            if visual is None:continue
            player=getattr(visual,'sounds_player',getattr(visual,'_sounds_player',None))
            if player is not None:player.invalidate_assets(result.assets)
            if hasattr(visual,'_last_soldier_signature'):visual._last_soldier_signature=None
            if hasattr(visual,'_race_signature'):visual._race_signature=None
            if hasattr(visual,'_item_mode_cache'):visual._item_mode_cache.clear()
        window.units_view._last_cosmetics_source_row=-1
        if window.units_view._detail_source_row>=0:
            window.units_view._queue_detail_refresh(window.units_view._detail_source_row)
            window.units_view._queue_cosmetics_refresh(window.units_view._detail_source_row,force=True)
        for view in window.domain_views.values():view.refresh_details();view._queue_visuals_refresh()
        window.update_row_count()
    def _failed(self,error):
        report={'root':self.root,'status':'failed','message':'Previous version — refresh failed. '+error,'error':error}
        self.window.project._refresh_notices=getattr(self.window.project,'_refresh_notices',{})
        if self.root:self.window.project._refresh_notices[self.root]=report['message']
        self._set_report(report)
        self.window.performance.record('selected_reload',status='failed',tab=self.root[0] if self.root else '',entry_id=self.root[1] if self.root else '',error=error)
    def _set_report(self,report):
        window=self.window;window.last_refresh_report=report
        button=window._refresh_report_button
        conflicts=getattr(window.project,'_refresh_conflicts',{})
        button.setText('Previous data — refresh failed' if report['status']=='failed' else 'Refresh conflicts' if conflicts else 'Refresh report')
        button.setStyleSheet('color:#c04040;font-weight:bold;' if report['status']=='failed' or conflicts else '')
        button.setToolTip(report['message']);button.show();window.status_bar.showMessage(report['message'],12000)
        window.units_view._settings['lastSelectedRefreshReport']={k:v for k,v in report.items() if k!='conflicts'}
        persist_conflicts(window)
        window.units_view._schedule_settings_save()

def install_refresh_controls(window):
    window.selected_refresh=RefreshCommand(window);window._selected_refresh_buttons=[]
    for page in [window.units_view]+list(window.domain_views.values()):
        button=QPushButton('Reload selected',page)
        button.setToolTip('Reread this entry’s contributing YAML files and referenced assets. Pending edits are preserved; failures retain previous working data.')
        button.clicked.connect(window.selected_refresh.start)
        if hasattr(page,'section'):
            from .editor_controls import toolbar_group
            group=toolbar_group(page);group.addWidget(button);page.toolbar.layout().addWidget(group)
        else:page._toolbar_groups[1].addWidget(button)
        page.reload_selected_button=button;window._selected_refresh_buttons.append(button)
        (page.refresh_button if hasattr(page,'section') else page._sort_refresh_btn).setToolTip('Reapply the current sort/filter to in-memory rows. Does not reread files or assets.')
    saved=window.units_view._read_settings()
    previous=window.units_view._settings.get('lastSelectedRefreshReport',saved.get('lastSelectedRefreshReport'))
    if isinstance(previous,dict) and previous.get('status')=='failed':
        window.last_refresh_report=previous;window._refresh_report_button.setText('Previous refresh report');window._refresh_report_button.show()
    def restore_conflicts():
        files=set(window.project.files)
        rows=window.units_view._settings.get('selectedRefreshConflicts',saved.get('selectedRefreshConflicts',[]))
        for item in rows:
            if item.get('source') not in files:continue
            values={name:(MISSING if value=={'__refresh_missing__':True} else value) for name,value in item['values'].items()}
            if not hasattr(window.project,'_refresh_conflicts'):window.project._refresh_conflicts={}
            window.project._refresh_conflicts[tuple(item['key'])]=values
        if getattr(window.project,'_refresh_conflicts',{}):
            window._refresh_report_button.setText('Refresh conflicts');window._refresh_report_button.show()
            if window.last_refresh_report is None:window.last_refresh_report={'status':'conflict','message':'Unresolved disk/editor conflicts restored. Review before saving.'}
    window.project.loaded.connect(restore_conflicts)

def persist_conflicts(window):
    session=window.project;items=[]
    for key,values in getattr(session,'_refresh_conflicts',{}).items():
        record=session.default_target(key[0],key[1],key[2])
        items.append({'key':key,'source':record.path if record else '',
            'values':{name:({'__refresh_missing__':True} if value is MISSING else value) for name,value in values.items()}})
    window.units_view._settings['selectedRefreshConflicts']=items

def show_refresh_report(window):
    report=window.last_refresh_report
    if not report:return
    import json
    dialog=QDialog(window);dialog.setWindowTitle('Selected-entry refresh report');dialog.resize(850,550)
    layout=QVBoxLayout(dialog);text=QPlainTextEdit(dialog);text.setReadOnly(True)
    conflicts=getattr(window.project,'_refresh_conflicts',{})
    lines=[report['message'],'','Files reread:']+report.get('files',[])+['','Missing assets:']+report.get('missing_assets',[])
    for (section,ident,field),values in conflicts.items():
        def display(value):return '(missing)' if value is MISSING else str(value)
        lines.extend(['',f'{section} / {ident} / {field}',f'Previous disk: {display(values["old"])}',f'Current disk: {display(values["disk"])}',f'Editor: {display(values["editor"])}'])
    text.setPlainText('\n'.join(lines));layout.addWidget(text)
    bar=QHBoxLayout();layout.addLayout(bar)
    def resolve(keep):
        resolve_conflicts(window,keep_editor=keep);dialog.accept()
    if conflicts:
        keep=QPushButton('Keep editor changes');keep.clicked.connect(lambda:resolve(True));bar.addWidget(keep)
        disk=QPushButton('Use disk values');disk.clicked.connect(lambda:resolve(False));bar.addWidget(disk)
    close=QPushButton('Close');close.clicked.connect(dialog.reject);bar.addWidget(close);dialog.exec()

def resolve_conflicts(window,*,keep_editor):
    session=window.project;conflicts=getattr(session,'_refresh_conflicts',{})
    for key,values in list(conflicts.items()):
        if key in session.changes:
            change=session.changes[key]
            if keep_editor:change.original=values['disk']
            else:session.history(key[0]).push(DomainCommand(session,key,change,None))
        elif key[0]=='units':
            for n,row in enumerate(window.units_view._rows):
                if str(row.get('type',''))!=key[1]:continue
                field=key[2];row.setdefault('_original_values',{})[field]=None if values['disk'] is MISSING else values['disk']
                if not keep_editor:
                    from ..model.table_model import CellEditCommand
                    col=window.units_view._column_index_for_key(field)
                    if col is not None:window.units_view._undo_stack.push(CellEditCommand(window.units_view._model,[(n,col,row.get(field),None if values['disk'] is MISSING else values['disk'])],'Use refreshed disk value'))
        conflicts.pop(key,None)
    window._refresh_report_button.setText('Refresh report');window._refresh_report_button.setStyleSheet('')
    session.notify_changed(set())
    persist_conflicts(window);window.units_view._schedule_settings_save()
    window.update_selection_status()
