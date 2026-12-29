"""Explicit public contents and fresh, disposable staging for native archives."""
from contextlib import contextmanager
from pathlib import Path
import shutil,tempfile,zipfile

@contextmanager
def stage_application(dist,platform):
    dist=Path(dist).resolve()
    with tempfile.TemporaryDirectory(prefix='release-stage-',dir=dist) as td:
        temporary=Path(td).resolve();assert temporary.is_relative_to(dist)
        folder=temporary/'OpenXcom Mod Editor';folder.mkdir()
        if platform=='darwin':
            shutil.copytree(dist/'OpenXcom Mod Editor.app',folder/'OpenXcom Mod Editor.app',symlinks=True)
        else:
            source=dist/'OpenXcom Mod Editor'
            filename='OpenXcom Mod Editor.exe' if platform=='win32' else 'OpenXcom Mod Editor'
            shutil.copy2(source/filename,folder/filename)
            shutil.copytree(source/'_internal',folder/'_internal',symlinks=True)
        yield folder

def source_members(root):
    root=Path(root);files=[]
    files.extend(p for p in (root/'app').rglob('*.py') if '__pycache__' not in p.parts and p.name!='debug_rul.py')
    files.append(root/'app/model/oxce_defaults.json')
    files.extend(p for p in (root/'packaging').rglob('*') if p.is_file() and '__pycache__' not in p.parts and p.suffix in ('.py','.spec','.txt','.json'))
    files.append(root/'.github/workflows/desktop-builds.yml')
    return sorted(set(p.relative_to(root).as_posix() for p in files))

def archive_source(root,archive):
    root=Path(root)
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        for rel in source_members(root):z.write(root/rel,rel)
        z.write(root/'packaging/BUILD.txt','README.txt')
        z.write(root/'packaging/RELEASE_NOTES.txt','RELEASE_NOTES.txt')
        z.writestr('.gitignore','.venv/\n.ruleset_editor/\n__pycache__/\n*.py[cod]\nbuild/\ndist/\nrelease/\n*.zip\n*.log\n.vscode/\n')
