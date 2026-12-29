"""Exclude unused optional plugins; retain any Qt library still imported elsewhere."""
from pathlib import Path
import re

def module_name(name):
    base=str(name).replace('\\','/').rsplit('/',1)[-1]
    match=re.match(r'^(?:lib)?Qt6?(Pdf|VirtualKeyboard(?:Qml)?|Quick|Qml(?:Meta|Models|WorkerScript)?)(?:\.|$)',base,re.I)
    return match[1].lower() if match else None

def _owned_module(name):
    # Framework metadata and directory symlinks belong to their framework,
    # even when their final component is Info.plist, Resources or Current.
    for part in str(name).replace('\\','/').split('/'):
        if part.lower().endswith('.framework'):
            return module_name(part)
    return module_name(name)

def _blocked_plugin(name):
    base=str(name).replace('\\','/').rsplit('/',1)[-1].lower()
    return base.startswith(('qpdf.','libqpdf.','qtvirtualkeyboardplugin.','libqtvirtualkeyboardplugin.'))

def prune_qt(binaries,read_imports=None):
    if read_imports is None:
        from PyInstaller.depend.bindepend import get_imports
        search=list({str(Path(row[1]).parent) for row in binaries})
        read_imports=lambda path:[name for name,_ in get_imports(path,search_paths=search)]
    removed_plugins=[row for row in binaries if _blocked_plugin(row[0])]
    remaining=[row for row in binaries if row not in removed_plugins]
    candidates={module_name(row[0]) for row in remaining}-{None}
    graph={};needed=set();import_cache={};required_by={}
    for row in remaining:
        if row[2]=='SYMLINK':continue
        if row[1] not in import_cache:
            import_cache[row[1]]={module_name(name) for name in read_imports(row[1])}-{None}
        own=module_name(row[0]);imports=import_cache[row[1]]
        if own:graph.setdefault(own,set()).update(imports)
        else:
            needed.update(imports)
            for name in imports:required_by.setdefault(name,[]).append(row[0])
    todo=list(needed)
    while todo:
        for child in graph.get(todo.pop(),set())-needed:needed.add(child);todo.append(child)
    removed_modules=candidates-needed
    removed=[row for row in remaining if module_name(row[0]) in removed_modules]
    return [row for row in remaining if row not in removed],{'removed_plugins':[row[0] for row in removed_plugins],'removed_unreferenced_libraries':[row[0] for row in removed],'removed_modules':sorted(removed_modules),'retained_optional_dependencies':sorted(needed&candidates),'required_by':{name:sorted(paths) for name,paths in sorted(required_by.items())}}

def prune_qt_data(datas,report):
    # Analysis keeps Unix library aliases and reconstructed framework metadata
    # in datas, separately from BINARY/EXTENSION entries. Remove their owners'
    # support files only when the dependency analysis removed that owner.
    removed_modules=set(report['removed_modules'])
    removed=[row for row in datas if _blocked_plugin(row[0]) or _owned_module(row[0]) in removed_modules]
    report['removed_support_files']=[row[0] for row in removed]
    return [row for row in datas if row not in removed]

def forbidden_components(names):
    return [name for name in names if _blocked_plugin(name) or _owned_module(name) in ('pdf','virtualkeyboard','virtualkeyboardqml')]
