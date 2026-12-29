"""Validate public download contents and embedded app modules before delivery."""
import json,marshal,re,sys,tempfile,types,zipfile
from pathlib import Path
from PyInstaller.archive.readers import CArchiveReader
from prune_qt import forbidden_components
root=Path(__file__).resolve().parents[1]
private_names={'PATCH_LOG.txt','FUTURE_FEATURES.txt','OpenXcom_Project_Workflow_Rules.txt','AGENTS.md','settings.units.json','autosave.json','domain-recovery.json','save_log.txt'}
def inspect_zip(path):
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None,path
        for name in z.namelist():
            parts=Path(name).parts
            assert not Path(name).is_absolute() and '..' not in parts,name
            assert not set(parts)&private_names,name
            assert not set(parts)&{'.ruleset_editor','.venv','.git','desktop-backups','notice-inputs'},name
            assert Path(name).name!='debug_rul.py',name
            assert 'PackageCheck' not in name,name
            if Path(name).suffix.lower() in ('.py','.txt','.json','.yml','.spec','.md'):
                text=z.read(name).decode('utf-8-sig').lower().replace('\\','/')
                for marker in (str(Path.home()),str(root)):
                    assert marker.lower().replace('\\','/') not in text,('local path leaked',name)
        return z.namelist()

def inspect_binary(path):
    names=inspect_zip(path)
    forbidden=forbidden_components(names)
    assert not forbidden,('Excluded Qt components remain in archive',forbidden)
    with zipfile.ZipFile(path) as z:
        executables=[name for name in names if name.endswith('/OpenXcom Mod Editor.exe') or name.endswith('/Contents/MacOS/OpenXcom Mod Editor') or name=='OpenXcom Mod Editor/OpenXcom Mod Editor']
        assert len(executables)==1,executables
        assert any(name.endswith('/RELEASE_NOTES.txt') for name in names)
        assert any(name.endswith('/LICENSES/attributions.json') for name in names)
        with tempfile.TemporaryDirectory() as td:
            file=Path(td)/'application';file.write_bytes(z.read(executables[0]))
            reader=CArchiveReader(file)
            for name,entry in reader.toc.items():
                if entry[-1]=='z':
                    pyz=reader.open_embedded_archive(name)
                    assert 'app.debug_rul' not in pyz.toc
                    assert 'app.ui.mod_folders' in pyz.toc
                    for module in pyz.toc:
                        if not module.startswith('app.'):continue
                        code=pyz.extract(module)
                        def check_code(value):
                            if not isinstance(value,types.CodeType):return
                            assert not Path(value.co_filename).is_absolute(),module
                            for child in value.co_consts:check_code(child)
                        check_code(code)
    return len(names)

if __name__=='__main__':
    archives=list((root/'release').glob('*.zip'));assert len(archives)==2,'one native archive and one source archive expected'
    reports=[]
    for path in archives:
        count=len(inspect_zip(path)) if path.name.endswith('-build-source.zip') else inspect_binary(path)
        reports.append({'archive':path.name,'files':count,'status':'PASS'})
    (root/'build/public-archive-audit.json').write_text(json.dumps(reports,indent=2),encoding='utf-8')
    print(json.dumps(reports))
