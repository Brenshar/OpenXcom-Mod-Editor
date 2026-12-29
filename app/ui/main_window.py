from ..version import VERSION
from ..performance import timed_action
from PySide6.QtCore import Qt,QEvent,QItemSelectionModel
from PySide6.QtGui import QAction,QKeySequence
from PySide6.QtWidgets import (QMainWindow,QTabWidget,QStatusBar,QDialog,QVBoxLayout,
    QTableWidget,QTableWidgetItem,QPushButton,QHeaderView,QApplication,QWidget,QLabel)
from .units_view import UnitsView,_CopyableTableWidget
from ..model.domain_project import RulesProject,MISSING
from .domain_view import DomainView,ArmorDefinitionDialog,display
from .editor_controls import configure_main_tabs

MAIN_WINDOW_PATCH_VERSION='1.30.0'

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__();self.setWindowTitle(f'OpenXcom Mod Editor — {VERSION}');self.resize(1200,800)
        from .status_strip import PersistentStatusBar
        self.status_bar=PersistentStatusBar(self);self.setStatusBar(self.status_bar)
        self._row_count=QLabel(self);self.status_bar.addWidget(self._row_count)
        self._row_count.setStyleSheet('font-weight:bold;padding:3px 8px;background:rgba(128,145,165,28);border-right:1px solid #969ba3;')
        self._load_summary=QLabel(self);self.status_bar.addWidget(self._load_summary,1)
        self._selection_status=QLabel(self);self.status_bar.addPermanentWidget(self._selection_status)
        self._pending_status=QLabel(self);self.status_bar.addPermanentWidget(self._pending_status)
        self._status_context_generation=0
        self._refresh_report_button=QPushButton('Refresh report',self);self._refresh_report_button.hide()
        self._refresh_report_button.clicked.connect(self._show_refresh_report);self.status_bar.addPermanentWidget(self._refresh_report_button)
        # QStatusBar temporary messages hide normal child widgets. Permanent
        # left information is instead rendered by a single status container.
        from .status_strip import StatusStrip
        self.status_strip=StatusStrip(self.status_bar,self._row_count,self._load_summary)
        self.status_bar.messageChanged.connect(self.status_strip.message_changed)
        self.status_bar.setMinimumHeight(self.fontMetrics().height()+6)
        self._previous_page=None;self._shared_panels={};self._count_models=set()
        self._project_preview_dialog=None
        self.tabs=QTabWidget(self);self.units_view=UnitsView(self)
        from ..runtime import performance_logging_default
        self.units_view._settings['performanceLogging']=self.units_view._read_settings().get('performanceLogging',performance_logging_default())
        from ..performance import install
        self.performance=install(self.units_view._app_data_dir()/'performance'/'editor-performance.jsonl',self,
            enabled=self.units_view._settings['performanceLogging'])
        self.project=RulesProject(self.units_view);self.units_view._project_session=self.project
        self.tabs.addTab(self.units_view,'Units')
        self.domain_views={}
        for section,label in [('items','Items'),('soldiers','Soldiers'),('alienRaces','Alien Races'),('research','Research'),('manufacture','Manufacturing')]:
            view=DomainView(self.project,section,self);self.domain_views[section]=view;self.tabs.addTab(view,label)
        configure_main_tabs(self.tabs)
        self._install_performance_controls()
        self.tabs.currentChanged.connect(self._tab_changed);self.setCentralWidget(self.tabs)
        self._tab_changed(0)
        self.update_row_count()
        # One shortcut registration per project. The active tab owns selection,
        # and Undo/Redo operate on that tab's chronological command stack.
        for action in self.units_view.actions():
            if action.shortcut().toString() in ('Ctrl+Z','Ctrl+Y','Ctrl+F','Ctrl+Up','Ctrl+Down'):action.setShortcut(QKeySequence())
        for seq,fn in [('Ctrl+Z',self.units_view._route_undo),('Ctrl+Y',self.units_view._route_redo),('Ctrl+F',self.focus_search)]:
            action=QAction(self);action.setShortcut(seq);action.triggered.connect(fn);self.addAction(action)
        QApplication.instance().installEventFilter(self)
        from .interaction_probe import InteractionProbe
        self.interaction_probe=InteractionProbe(self)
        self._refresh_jobs=set();self.last_refresh_report=None
        from .selected_refresh import install_refresh_controls
        install_refresh_controls(self)
        from .project_resources import install_resource_controls
        install_resource_controls(self)
        from .editor_features import install as install_editor_features
        install_editor_features(self)
        from .text_panel_theme import install as install_text_theme
        install_text_theme(self)
        from .startup_state import StartupState
        self.startup_state=StartupState(self)
        from .button_states import install as install_button_states
        install_button_states(self)
        from .clipboard_actions import install as install_clipboard
        install_clipboard(self)
        self.status_bar.showMessage('Ready')
    def _set_load_failures(self, failures):
        self._load_failures=list(failures)
        old=getattr(self,'_load_issues_dialog',None)
        if old is not None:old.close()
        if hasattr(self,'_load_issues_action'):
            self._load_issues_action.setEnabled(bool(failures))
        if failures:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self._show_load_issues)

    def _show_load_issues(self):
        from .project_resources import show_load_issues
        show_load_issues(self)

    def eventFilter(self,watched,event):
        if (event.type() in (QEvent.ShortcutOverride,QEvent.KeyPress)
                and isinstance(watched,QWidget) and (watched is self or self.isAncestorOf(watched))
                and event.modifiers()==Qt.ControlModifier and event.key() in (Qt.Key_Up,Qt.Key_Down)
                and QApplication.activeModalWidget() is None):
            event.accept()
            if event.type()==QEvent.KeyPress:
                page=self.tabs.currentWidget()
                table=page.table
                if page is self.units_view and hasattr(page,'field_modes'):
                    other=page.field_modes.table;focus=QApplication.focusWidget()
                    if focus is other or focus and other.isAncestorOf(focus):table=other
                self.units_view._navigate_unit_selection(table,-1 if event.key()==Qt.Key_Up else 1)
            return True
        return super().eventFilter(watched,event)

    def event(self,event):
        # Leaving a menu emits an empty status tip. It must not erase the
        # last explicit load/save/action result immediately after it appears.
        if event.type()==QEvent.StatusTip:
            if event.tip():self.status_bar.showMessage(event.tip(),3000)
            event.accept();return True
        return super().event(event)

    def _install_performance_controls(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        self._performance_toggle=QAction('Performance logging',self);self._performance_toggle.setCheckable(True)
        self._performance_toggle.setChecked(self.performance.enabled)
        self._performance_toggle.toggled.connect(self._set_performance_logging)
        self._performance_open=QAction('Open performance log',self)
        self._performance_open.triggered.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.performance.path))))
        self._performance_summary=QAction('Performance session summary',self);self._performance_summary.triggered.connect(self._show_performance_summary)
        for menu in [self.units_view._command_menus['Tools']]+[v.menus['Tools'] for v in self.domain_views.values()]:
            menu.addSeparator()
            for action in (self._performance_toggle,self._performance_open,self._performance_summary):menu.addAction(action)
    def _set_performance_logging(self,enabled):
        self.performance.set_enabled(enabled);self.units_view._settings['performanceLogging']=bool(enabled)
        self.units_view._schedule_settings_save()
    def _show_performance_summary(self):
        from PySide6.QtWidgets import QMessageBox
        self.performance.write_summary()
        lines=[f"{row['tab'] or 'Project'} / {row['action']}: {row['count']} calls, max {row['max_ms']:.1f} ms, mean {row['mean_ms']:.1f} ms" for row in self.performance.summary()[:30]]
        if self.performance.writer.error:lines.append('Log file error: '+self.performance.writer.error)
        if self.performance.writer.dropped:lines.append(f'Dropped log records: {self.performance.writer.dropped}')
        QMessageBox.information(self,'Performance session summary','\n'.join(lines) or 'No timed actions recorded yet.')
    @timed_action('tab_switch')
    def _tab_changed(self,index):
        page=self.tabs.widget(index)
        previous=self._previous_page
        if previous is not None:self._capture_panel_states(previous)
        self._previous_page=page
        self._apply_panel_states(page)
        self.update_row_count()
        self.tabs.setCornerWidget(page.command_menu_bar,Qt.Corner.TopLeftCorner)
        # setCornerWidget reparents/hides the previous widget, so explicitly
        # restore the active one after subsequent tab changes.
        page.command_menu_bar.show()
        self.units_view._update_undo_redo_buttons()
        for view in self.domain_views.values():view._sync_toolbar()
        if page is self.units_view:
            row=getattr(page,'_pending_detail_source_row',-1)
            if row>=0:page._queue_detail_refresh(row)
            row=getattr(page,'_pending_cosmetics_row',-1)
            if row>=0:page._queue_cosmetics_refresh(row)
    def update_row_count(self,*_):
        page=self.tabs.currentWidget()
        if page is None:return
        model=page.table.model()
        if model is None:return
        if id(model) not in self._count_models:
            self._count_models.add(id(model))
            for signal in (model.rowsInserted,model.rowsRemoved,model.modelReset,model.layoutChanged):signal.connect(self.update_row_count)
        total=page.model.rowCount() if hasattr(page,'section') else len(page._rows)
        title=self.tabs.tabText(self.tabs.currentIndex()).lower()
        self._row_count.setText(f'{model.rowCount()} / {total} {title}')
        files=self.units_view._loaded_files
        section=getattr(page,'section','units')
        paths={str(lf.path) for lf in files if isinstance(lf.doc,dict) and isinstance(lf.doc.get(section),list) and lf.doc.get(section)}
        mods=', '.join(dict.fromkeys(lf.mod_name for lf in files)) or 'No mods loaded'
        duration=getattr(self,'_project_load_duration_ms',None)
        summary=f'{mods} · {len(paths)} {title} files'
        failures=getattr(self,'_load_failures',[])
        if failures:summary=f'INCOMPLETE — {len(failures)} failed files · '+summary
        if duration is not None:summary+=f' · Project load {duration/1000:.1f}s'
        self._load_summary.setText(summary);self._load_summary.setToolTip(summary)
        from PySide6.QtWidgets import QSizePolicy
        self._load_summary.setMinimumWidth(0);self._load_summary.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self._selection_status.setMaximumWidth(260)
        self.update_selection_status()

    def update_selection_status(self):
        if hasattr(self,"startup_state"):self.startup_state.sync()
        page=self.tabs.currentWidget()
        if page is None:return
        if hasattr(page,'section'):
            current=page.current();ident=current[0] if current else ''
            source=self.project.source(page.section,ident,current[1]) if current else None
            path=source.path if source else ''
        else:
            context=self.performance.context(page) if hasattr(self,'performance') else {}
            ident=context.get('entry_id','');path=''
            index=page.table.currentIndex()
            if index.isValid() and page._proxy is not None:
                row=page._proxy.mapToSource(index).row()
                if 0<=row<len(page._rows):path=page._rows[row].get('_source_path','')
        from pathlib import Path
        text=(ident+' · '+Path(path).name).strip(' ·') if path else ident
        self._selection_status.setText(text[:90]);self._selection_status.setToolTip(text+'\n'+path)
        stamp=(len(self.project.changes),self.units_view._undo_stack.index(),len(self.units_view._rows))
        if getattr(self,'_pending_count_stamp',None)!=stamp:
            self._pending_count_stamp=stamp
            self._pending_count_value=len(self.project.changes)+sum(len(r.get('_edited_keys',{}))+len(r.get('_deleted_keys',{})) for r in self.units_view._rows)
        pending=self._pending_count_value
        self._pending_status.setText(f'{pending} unsaved' if pending else 'Saved')

    def _show_refresh_report(self):
        from .selected_refresh import show_refresh_report
        show_refresh_report(self)

    def _capture_panel_states(self,page):
        if page is self.units_view:
            self._shared_panels.update(yaml=page._btn_panel.isChecked(),visuals=page._lower_panel_mode=='cosmetics',
                comparison=page._lower_panel_mode=='compare',source=page._source_target_btn.isChecked(),heatmap=page._heatmap_mode())
        else:
            self._shared_panels.update(yaml=page._details_action.isChecked(),visuals=page._visuals_action.isChecked())

    def _apply_panel_states(self,page):
        state=self._shared_panels
        if not state:return
        if page is self.units_view:
            if 'yaml' in state and page._btn_panel.isChecked()!=state['yaml']:page._btn_panel.click()
            if 'heatmap' in state and page._heatmap_mode()!=state['heatmap']:page._on_heatmap_menu_selected(state['heatmap'])
            if 'source' in state and page._source_target_btn.isEnabled() and page._source_target_btn.isChecked()!=state['source']:page._source_target_btn.click()
            desired='cosmetics' if state.get('visuals') else 'compare' if state.get('comparison') else ''
            if desired and page._lower_panel_mode!=desired:
                (page._btn_cosmetics if desired=='cosmetics' else page._btn_compare).click()
            elif not desired and page._lower_panel_mode in ('cosmetics','compare'):
                (page._btn_cosmetics if page._lower_panel_mode=='cosmetics' else page._btn_compare).click()
        else:
            for key,action in (('yaml',page._details_action),('visuals',page._visuals_action)):
                if key in state:action.setChecked(state[key])

    def active_undo_stack(self):
        page=self.tabs.currentWidget()
        return self.project.history(page.section) if hasattr(page,'section') else self.units_view._undo_stack
    def focus_search(self):
        page=self.tabs.currentWidget()
        if page is self.units_view:page._search_box.setFocus();page._search_box.selectAll()
        else:page.focus_search()
    @timed_action('rule_navigation')
    def navigate_rule(self,section,ident):
        if section=='armors':
            dialog=ArmorDefinitionDialog(self.project,ident,self)
            dialog.setAttribute(Qt.WA_DeleteOnClose);dialog.show();return
        if section in self.domain_views:
            view=self.domain_views[section];self.tabs.setCurrentWidget(view);view.select_rule(ident);return
        self.tabs.setCurrentWidget(self.units_view)
        if self.units_view._filter_timer.isActive():
            self.units_view._filter_timer.stop();self.units_view._apply_filter()
        for i,row in enumerate(self.units_view._rows):
            if str(row.get('type'))==ident:
                field=next((c.key for n,c in enumerate(self.units_view._columns) if not self.units_view.table.isColumnHidden(n)),'type')
                self.units_view._proxy._navigation_row=i;self.units_view._proxy.invalidateFilter()
                self.units_view._navigate_datasheet_cell(i,field)
                col=self.units_view._column_index_for_key(field)
                target=self.units_view._proxy.mapFromSource(self.units_view._model.index(i,col))
                if target.isValid():self.units_view.table.selectionModel().setCurrentIndex(target,QItemSelectionModel.ClearAndSelect)
                return
    def preview_rows(self):
        rows=[]
        for row in self.units_view._rows:
            for key in sorted(self.units_view._row_pending_keys(row)):
                if key.startswith('_armor.'):continue
                target=(row.get('_edited_keys') or {}).get(key) or (row.get('_preferred_targets') or {}).get(key) or (row.get('_field_sources') or {}).get(key,'')
                rows.append(('units',str(row.get('type','')),key,'Edit / source placement',display((row.get('_original_values') or {}).get(key,MISSING)),display(row.get(key,MISSING)),str(target)))
        for c in self.project.changes.values():
            rows.append(('Language' if c.section=='@language' else c.section,c.ident,'Name — '+c.field if c.section=='@language' else c.field,'Remove' if c.remove else 'Move' if c.move_from else 'Edit / override',display(c.original),display(c.value),c.target.path+f' (occurrence {c.target.occurrence+1})'))
        return rows
    def _show_project_preview(self):
        if self._project_preview_dialog is None:
            dlg=QDialog(self);dlg.setWindowTitle('Preview Changes — all sections');dlg.resize(1100,550)
            lay=QVBoxLayout(dlg);dlg.table=_CopyableTableWidget(0,7,dlg)
            dlg.table.setHorizontalHeaderLabels(['Section','Definition','Field','Operation','Original','Pending','Destination'])
            dlg.table.setEditTriggers(QTableWidget.NoEditTriggers);dlg.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive);dlg.table.horizontalHeader().setStretchLastSection(True)
            lay.addWidget(dlg.table)
            details=QPushButton('Detailed Units source review');details.clicked.connect(self.units_view._show_units_changes_preview);lay.addWidget(details)
            close=QPushButton('Close');close.clicked.connect(dlg.close);lay.addWidget(close)
            self._project_preview_dialog=dlg
        self._project_preview_dialog.show();self.refresh_project_preview();self._project_preview_dialog.raise_()
    def refresh_project_preview(self):
        for view in getattr(self,'domain_views',{}).values():
            if hasattr(view,'_toolbar_commands'):view._sync_toolbar()
        dlg=self._project_preview_dialog
        if dlg is None or not dlg.isVisible():return
        rows=self.preview_rows();dlg.table.setRowCount(len(rows))
        for r,row in enumerate(rows):
            for c,value in enumerate(row):dlg.table.setItem(r,c,QTableWidgetItem(value))
    def confirm_project_save(self):
        from PySide6.QtWidgets import QDialogButtonBox
        dlg=QDialog(self);dlg.setWindowTitle('Review project save — all sections');dlg.resize(1100,550)
        lay=QVBoxLayout(dlg);table=_CopyableTableWidget(0,7,dlg)
        table.setHorizontalHeaderLabels(['Section','Definition','Field','Operation','Original','Pending','Destination'])
        table.setEditTriggers(QTableWidget.NoEditTriggers);table.horizontalHeader().setStretchLastSection(True)
        rows=self.preview_rows();table.setRowCount(len(rows))
        for r,row in enumerate(rows):
            for c,value in enumerate(row):table.setItem(r,c,QTableWidgetItem(value))
        lay.addWidget(table);buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept);buttons.rejected.connect(dlg.reject);lay.addWidget(buttons)
        return dlg.exec()==QDialog.Accepted
    def closeEvent(self,event):
        if getattr(self.units_view,'_loading_mod',False):
            progress=getattr(self.units_view,'_loading_progress',None)
            if progress is not None and progress.cancellable:progress._cancel()
            event.ignore();return
        from .collection_editor import flush
        if not flush(self):event.ignore();return
        self.units_view._autosave()
        self.units_view._save_settings()
        self.project.clear_histories()
        self.performance.close()
        super().closeEvent(event)
