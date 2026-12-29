"""Shared project readiness, without replacing individual command eligibility."""
from PySide6.QtCore import QObject,QEvent,Qt
from PySide6.QtWidgets import QLabel

STARTUP_STATE_PATCH_VERSION='1.24.0'

class _LoadHint(QObject):
    def __init__(self,table):
        super().__init__(table);self.table=table
        self.label=QLabel('Load a mod from File → Load Mod Folder to begin.',table.viewport())
        self.label.setAlignment(Qt.AlignCenter);self.label.setWordWrap(True)
        self.label.setStyleSheet('color:#777;background:transparent;padding:16px;')
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents)
        table.viewport().installEventFilter(self);self.place()
    def place(self):self.label.setGeometry(self.table.viewport().rect())
    def eventFilter(self,watched,event):
        if event.type()==QEvent.Resize:self.place()
        return False

class StartupState(QObject):
    def __init__(self,window):
        super().__init__(window);self.window=window;self.loaded=None
        self.pages=[window.units_view]+list(window.domain_views.values())
        self.shortcuts=[action for owner in (window,window.units_view) for action in owner.actions() if action.shortcut().toString() and action.isEnabled()]
        self.hints=[_LoadHint(page.table) for page in self.pages]
        window.project.loaded.connect(self.sync)
        window.project.changed.connect(self.sync)
        window.tabs.currentChanged.connect(self.sync)
        self.sync()
    def sync(self,*_):
        window=self.window;units=window.units_view
        ready=bool(units._mod_loaded or units._loaded_files)
        # Disable the toolbar parent, preserving each child's own dirty/undo/
        # sorting enabled state for when a project becomes available.
        if ready!=self.loaded:
            self.loaded=ready
            for action in self.shortcuts:action.setEnabled(ready)
            for page,hint in zip(self.pages,self.hints):
                toolbar=page.toolbar if hasattr(page,'section') else page._toolbar_container
                toolbar.setEnabled(ready);hint.label.setVisible(not ready)
                hint.place()
                menus=page.menus if hasattr(page,'section') else page._command_menus
                menus['Mods'].menuAction().setEnabled(ready)
                if hasattr(page,'section'):
                    for action in menus['Edit'].actions()[2:]:action.setEnabled(ready)
        for page in self.pages:
            model=page.model if hasattr(page,'section') else page._model
            has_rows=bool(model is not None and model.rowCount())
            has_selection=page.table.currentIndex().isValid()
            page.reload_selected_button.setEnabled(ready and has_selection and window.selected_refresh.job is None)
            if hasattr(page,'section'):
                page._details_action.setEnabled(ready and has_rows)
                page._visuals_action.setEnabled(ready and has_rows)
                page.refresh_button.setEnabled(ready and has_rows)
                page.clear_sort_button.setEnabled(ready and has_rows)
            else:
                for name in ('_btn_compare','_btn_cosmetics','_btn_panel','_source_target_btn'):
                    getattr(page,name).setEnabled(ready and has_rows)
                page._btn_cosmetics_log.setEnabled(ready and has_rows)
                page._btn_cosmetics_debug.setEnabled(ready and has_selection)
