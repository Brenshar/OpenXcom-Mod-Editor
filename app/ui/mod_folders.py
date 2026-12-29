"""Bounded, platform-aware starting folder for the shared Load mod dialog."""
import os,sys
from pathlib import Path

def standard_mod_directories(*,platform=None,home=None,env=None,documents=None,cwd=None):
    platform=platform or sys.platform;home=Path(home) if home is not None else Path.home()
    env=os.environ if env is None else env;cwd=Path(cwd) if cwd is not None else Path.cwd()
    def xdg():
        value=env.get('XDG_DATA_HOME','')
        return Path(value)/'openxcom' if value and Path(value).is_absolute() else None
    if platform=='win32':
        if documents is None:
            from PySide6.QtCore import QStandardPaths
            documents=QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        roots=[Path(documents)/'OpenXcom' if documents else home/'Documents/OpenXcom']
    elif platform=='darwin':roots=[xdg(),home/'Library/Application Support/OpenXcom',home/'.openxcom']
    else:roots=[xdg() or home/'.local/share/openxcom',home/'.openxcom']
    roots.extend((Path(sys.executable).parent/'user',cwd/'user'))
    return list(dict.fromkeys(root/'mods' for root in roots if root is not None))

def initial_mod_directory(settings,**platform_options):
    saved=settings.get('lastModsDirectory','')
    if isinstance(saved,str) and saved:
        folder=Path(saved)
        if folder.is_absolute() and folder.is_dir():return str(folder)
    return next((str(path) for path in standard_mod_directories(**platform_options) if path.is_dir()),'')

def remember_loaded_mod(view,root):
    view._settings['lastModsDirectory']=str(Path(root).resolve().parent)
    view._save_settings()
