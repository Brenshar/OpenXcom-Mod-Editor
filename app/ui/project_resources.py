"""Original game setup and persistent incomplete-project diagnostics."""
from pathlib import Path
from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,
    QListWidget,QTextEdit,QFileDialog,QLineEdit,QDialogButtonBox,QMessageBox,QProgressDialog,QApplication)
from ..model import native_assets

PROJECT_RESOURCES_PATCH_VERSION='1.13.0_research_and_relationships'

def settings():return QSettings('OpenXcomModEditor','OriginalGameData')

def install_resource_controls(window):
    window._load_failures=[];window._load_issues_dialog=None
    window._load_issues_action=QAction('Load errors / incomplete project…',window)
    window._load_issues_action.setEnabled(False);window._load_issues_action.triggered.connect(window._show_load_issues)
    window._resource_setup_action=QAction('Original game assets…',window)
    window._resource_setup_action.triggered.connect(lambda:configure_resources(window))
    for menu in [window.units_view._command_menus['Tools']]+[v.menus['Tools'] for v in window.domain_views.values()]:
        menu.addSeparator();menu.addAction(window._load_issues_action);menu.addAction(window._resource_setup_action)

def show_load_issues(window):
    old=getattr(window,'_load_issues_dialog',None)
    if old is not None:old.close()
    failures=getattr(window,'_load_failures',[])
    if not failures:return
    dialog=QDialog(window);dialog.setWindowTitle('Incomplete project — failed source files');dialog.resize(850,520)
    layout=QVBoxLayout(dialog)
    label=QLabel('Valid files are loaded. These files were excluded and will not be saved.\n'
        'Definitions and inherited values may be incomplete until the files are corrected and reloaded.')
    label.setWordWrap(True);layout.addWidget(label)
    files=QListWidget();detail=QTextEdit();detail.setReadOnly(True)
    for path,_ in failures:files.addItem(path)
    files.currentRowChanged.connect(lambda n:detail.setPlainText(failures[n][1]) if 0<=n<len(failures) else None)
    layout.addWidget(files);layout.addWidget(detail,2);files.setCurrentRow(0)
    buttons=QHBoxLayout();layout.addLayout(buttons)
    open_button=QPushButton('Open selected file');buttons.addWidget(open_button)
    open_button.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(failures[files.currentRow()][0])) if files.currentRow()>=0 else None)
    retry=QPushButton('Reload project after correction');buttons.addWidget(retry)
    def reload_project():
        # Existing Revert confirmation owns unsaved-edit handling and grouped history.
        dialog.close();window.units_view._revert_changes();window.update_row_count()
    retry.clicked.connect(reload_project)
    close=QPushButton('Close');buttons.addWidget(close);close.clicked.connect(dialog.close)
    window._load_issues_dialog=dialog;dialog.show()

def configure_resources(window,first_use=False):
    config=settings();dialog=QDialog(window);dialog.setWindowTitle('Original game assets')
    layout=QVBoxLayout(dialog);intro=QLabel('Optional: select your original game data folders.\n'
        'Images and sounds are prepared in a reusable cache. You can change these folders later in Tools.')
    intro.setWordWrap(True);layout.addWidget(intro);fields={}
    for game,title in [('xcom1','Enemy Unknown'),('xcom2','Terror from the Deep')]:
        layout.addWidget(QLabel(title));row=QHBoxLayout();field=QLineEdit(str(config.value(game,'')));fields[game]=field
        browse=QPushButton('Browse…');clear=QPushButton('Clear');row.addWidget(field,1);row.addWidget(browse);row.addWidget(clear);layout.addLayout(row)
        def choose(_=False,line=field):
            value=QFileDialog.getExistingDirectory(dialog,'Choose original game data folder',line.text())
            if value:line.setText(value)
        browse.clicked.connect(choose);clear.clicked.connect(field.clear)
    buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel)
    if first_use:buttons.button(QDialogButtonBox.Cancel).setText('Skip')
    layout.addWidget(buttons);buttons.rejected.connect(dialog.reject)
    def accept():
        try:
            for field in fields.values():
                if field.text().strip():native_assets.validate_root(field.text().strip())
        except (OSError,ValueError) as exc:QMessageBox.warning(dialog,'Game folder unavailable',str(exc));return
        for game,field in fields.items():config.setValue(game,field.text().strip())
        config.sync();dialog.accept()
    buttons.accepted.connect(accept);dialog.resize(760,240)
    result=dialog.exec();config.setValue('setupOffered',True)
    if result==QDialog.Accepted and not first_use and window.units_view._loaded_files:
        prepare_resources(window.units_view,offer=False)
        from ..model.cosmetics_index import build_cosmetics_index
        units=window.units_view;units._cosmetics_index=build_cosmetics_index(units._loaded_files)
        units._cosmetics_panel.invalidate_resolution_cache()
        current=units.table.currentIndex()
        if current.isValid():units._queue_cosmetics_refresh(units._proxy.mapToSource(current).row(),force=True)
        for view in window.domain_views.values():view._queue_visuals_refresh()

def _game_for_mods(mods):
    from ..io.mod_loader import read_metadata
    for mod in mods:
        try:metadata=read_metadata(Path(mod.root))
        except Exception:metadata={}
        values=[getattr(mod,'id',''),metadata.get('master','')]
        if any(str(v).casefold() in ('xcom2','tftd') for v in values):return 'xcom2'
    return 'xcom1'

def prepare_resources(units,offer=True):
    config=settings();window=units.window()
    if offer and not config.value('setupOffered',False,type=bool):configure_resources(window,first_use=True)
    game=_game_for_mods(getattr(units,'_mod_chain',[]));root=str(config.value(game,'') or '')
    native_assets.ACTIVE=None
    if not root:return
    progress=QProgressDialog('Preparing original game assets…','',0,100,window)
    progress.setCancelButton(None);progress.setWindowModality(Qt.WindowModal);progress.setMinimumDuration(0)
    progress.setWindowTitle('Preparing reusable image and sound cache')
    def update(n,total,label):
        progress.setLabelText('Preparing '+label);progress.setValue(round(n*100/max(1,total)));QApplication.processEvents()
    try:
        defs=[];image_defs=[]
        from ..model.cosmetics_index import CosmeticEntry,CosmeticOrigin,_resource_path_from_value
        for lf in units._loaded_files:
            value=lf.doc.get('soundDefs',[])
            if isinstance(value,list):defs.extend(value)
            for node in lf.doc.get('extraSprites',[]) if isinstance(lf.doc.get('extraSprites'),list) else []:
                if not isinstance(node,dict) or not isinstance(node.get('files'),dict):continue
                entry=CosmeticEntry(str(node.get('type','')),node,CosmeticOrigin(str(lf.path),lf.mod_id,lf.mod_name,lf.order))
                for value in node['files'].values():
                    path=_resource_path_from_value(entry,value)
                    if path and Path(path).suffix.upper() in ('.PCK','.SPK','.BDY','.SCR'):
                        width=node.get('subX') or node.get('width');height=node.get('subY') or node.get('height')
                        dimensions=(int(width),int(height)) if isinstance(width,int) and isinstance(height,int) and width>0 and height>0 else None
                        image_defs.append((path,dimensions,True))
        store=native_assets.AssetStore(root,units._app_data_dir()/'native-assets',game)
        store.prepare([m.root for m in getattr(units,'_mod_chain',[])],defs,update,image_defs)
        native_assets.ACTIVE=store
        from ..diagnostics import record
        record('native_assets_prepared',game=game,duration_ms=round(store.duration*1000,2),
               created=store.created,reused=store.reused,disk_bytes=store.disk_bytes,errors=store.errors)
        if store.errors:
            message=QMessageBox(QMessageBox.Warning,'Some original assets could not be prepared',
                f'{len(store.errors)} asset(s) unavailable. Other prepared assets remain usable.',QMessageBox.Ok,window)
            message.setDetailedText('\n'.join(store.errors));message.exec()
    except (OSError,ValueError) as exc:
        QMessageBox.warning(window,'Original game assets unavailable',str(exc)+'\nExisting missing-asset messages will be used.')
    finally:progress.close()
