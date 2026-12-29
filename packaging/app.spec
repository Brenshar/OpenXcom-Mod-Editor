# Build on the target OS; no user settings, mods or caches.
import sys,os
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules
root = Path(SPECPATH).parent
a = Analysis([str(root / 'packaging' / 'entry.py')],
    pathex=[str(root)], binaries=[],
    datas=[(str(root / 'app/model/oxce_defaults.json'), 'app/model')],
    hiddenimports=collect_submodules('app',filter=lambda name:name!='app.debug_rul'),
    excludes=['app.debug_rul','numpy', 'PIL', 'tkinter', 'matplotlib', 'pytest'],
    hookspath=[], runtime_hooks=[], noarchive=False)
sys.path.insert(0,str(root/'packaging'))
from prune_qt import prune_qt,prune_qt_data
a.binaries,pruning=prune_qt(a.binaries)
a.datas=prune_qt_data(a.datas,pruning)
(root/'build').mkdir(exist_ok=True)
(root/'build/qt-pruning.json').write_text(__import__('json').dumps(pruning,indent=2),encoding='utf-8')
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True,
    name='OpenXcom Mod Editor', debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=False, disable_windowed_traceback=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False,
    name='OpenXcom Mod Editor')
if sys.platform == 'darwin':
    bundle = BUNDLE(coll, name='OpenXcom Mod Editor.app',
        bundle_identifier='org.openxcommodeditor.app',
        info_plist={'CFBundleShortVersionString':__import__('runpy').run_path(str(root/'app/version.py'))['VERSION'].lstrip('v'),
                    'NSHighResolutionCapable':True})
if os.environ.get('EDITOR_BUILD_CHECK') == '1':
    scripts = [row for row in a.scripts if row[0] != 'entry']
    scripts.append(('check_entry',str(root/'packaging/check_entry.py'),'PYSOURCE'))
    checker = EXE(pyz,scripts,[],exclude_binaries=True,name='PackageCheck',
        debug=False,strip=False,upx=False,console=False)
    check_folder = COLLECT(checker,a.binaries,a.datas,strip=False,upx=False,name='PackageCheck')
