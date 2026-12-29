"""Transactional file/asset refresh using the existing loaded-source registry.

Parsing and validation are separate from publication. No file or mod writes.
Only known contributing/reference files are reread; filesystem discovery is
reserved for a full mod load. Co-file changes are reported explicitly.
"""
from dataclasses import dataclass
from collections import defaultdict
from copy import copy
from pathlib import Path
from types import SimpleNamespace
from .domain_project import RulesProject,Record,IDENTITY,MISSING,get
from . import cosmetics_index as ci
from ..io.domain_text import plain
from ..io.yaml_bundle import load_roundtrip_files

SELECTED_RELOAD_PATCH_VERSION='1.26.0'

def _history_values(command):
    """Both scalar and grouped edit commands retain mutable source records."""
    for attr in ('before','after'):
        state=getattr(command,attr,None)
        for value in (state.values() if isinstance(state,dict) else (state,)):
            if hasattr(value,'target'):yield value

def leaves(value,seen=None):
    seen=set() if seen is None else seen
    if isinstance(value,str):yield value
    elif isinstance(value,(dict,list,tuple)):
        if id(value) in seen:return
        seen.add(id(value))
        for child in (value.values() if isinstance(value,dict) else value):yield from leaves(child,seen)

def dependency_values(section,node,index=None):
    # Compatibility lists and a unit's race tag are not visual dependencies.
    # Following them would fan a Soldier refresh out through every compatible
    # soldier/armor, or a Unit through its entire alien race.
    ignored={'units'} if section=='armors' else {'race','rank'} if section=='units' else set()
    values=set(leaves({key:value for key,value in node.items() if key not in ignored}))
    pending=list(values);seen=set()
    while pending and index is not None:
        value=pending.pop()
        if value in seen:continue
        seen.add(value);entry=index.weapon_sets.get(value)
        if entry:
            extra=set(leaves(entry.node))-values;values.update(extra);pending.extend(extra)
    yield from values

def stamp(session):
    u=session.units
    return (tuple(id(lf) for lf in u._loaded_files),tuple((k,id(c)) for k,c in session.changes.items()),
            tuple((name,stack.index()) for name,stack in session._histories.items()),u._undo_stack.index())

class Candidate:
    _mutated=RulesProject._mutated;_expanded=RulesProject._expanded;effective=RulesProject.effective
    value=RulesProject.value;source=RulesProject.source;comment_record=RulesProject.comment_record
    ids=RulesProject.ids;known_ids=RulesProject.known_ids
    affected_definitions=RulesProject.affected_definitions
    def __init__(self,files,infos,strict_paths=()):
        self.changes={};self.records=defaultdict(list);self._cache={};self._columns_cache={}
        self._ids_cache={};self._id_sets={};self._armor_display_cache={};self._dependants=defaultdict(set)
        for lf in files:
            if str(lf.path) not in strict_paths:continue
            if lf.has_duplicate_keys:raise ValueError(f'{lf.path}: duplicate YAML keys; fix the file before refreshing')
            if not isinstance(lf.doc,dict):raise ValueError(f'{lf.path}: YAML root must be a mapping')
            for section in ('extraSprites','extraSounds','ufopaedia','weaponSets'):
                if section in lf.doc and (not isinstance(lf.doc[section],list) or any(not isinstance(n,dict) for n in lf.doc[section])):
                    raise ValueError(f'{lf.path}: {section} must be a sequence of mappings')
            for section,identity in IDENTITY.items():
                nodes=lf.doc.get(section,[]) or []
                if not isinstance(nodes,list):raise ValueError(f'{lf.path}: {section} must be a sequence')
                for position,node in enumerate(nodes):
                    if not isinstance(node,dict):raise ValueError(f'{lf.path}: invalid {section} entry at {position}')
                    if node.get('delete'):continue
                    ident=str(node.get(identity,'')).strip()
                    # A shared file may contain OXCE rule-operation records
                    # without a type/id/name key. Preserve the full loader's
                    # existing handling; these are not malformed definitions.
                    if not ident and any(isinstance(node.get(op),str) and node[op].strip() for op in ('update','new','override','ignore')):continue
                    if not ident:raise ValueError(f'{lf.path}: {section} entry {position} has no {identity}')
        # Reuse the authoritative shared registry/index implementation. Dummy
        # notifications keep candidate validation entirely isolated from Qt/UI.
        self.units=SimpleNamespace(_loaded_files=files,_source_target_file_infos=lambda:infos)
        _isolated_notifications(self)
        RulesProject.reload(self)

    def validate(self,keys):
        for key in keys:
            for record in self.records.get(key,[]):
                ref=record.node.get('refNode')
                if isinstance(ref,str) and not any(r.path==record.path for r in self.records.get((record.section,ref),[])):
                    raise ValueError(f'{record.path}, line {record.line+1}: unknown refNode {ref}')
            node,_=self.effective(*key)
            if key in self.records and not node:raise ValueError(f'Empty effective definition: {key}')

def _isolated_notifications(candidate):
    """Relationship services can subscribe without touching live Qt objects."""
    signal=SimpleNamespace(emit=lambda *args:None,connect=lambda *args:None)
    candidate.loaded=signal;candidate.changed=signal
    candidate.units._model=SimpleNamespace(dataChanged=signal)
    if not hasattr(candidate.units,'_rows'):candidate.units._rows=[]

def snapshot(session):
    """Capture pending state on the GUI thread; worker never reads a QUndoStack."""
    # Snapshot registry containers, not a second synchronous project reindex.
    # Physical parsed nodes are immutable between reload/save transactions;
    # pending edits are separate Change objects and copied row dictionaries.
    result=object.__new__(Candidate)
    for name in ('records','_cache','_columns_cache','_ids_cache','_id_sets','_armor_display_cache','_dependants','_deletions','_path_rank'):
        setattr(result,name,copy(getattr(session,name)))
    result.infos=list(session.infos)
    result.units=SimpleNamespace(_loaded_files=list(session.units._loaded_files),_source_target_file_infos=lambda:result.infos)
    result._before_stamp=stamp(session)
    result.changes={k:copy(c) for k,c in session.changes.items()}
    result.files={str(lf.path):lf for lf in session.units._loaded_files}
    result.units._cosmetics_index=session.units._cosmetics_index
    result.units._rows=[dict(r, _edited_keys=dict(r.get('_edited_keys',{})),_deleted_keys=dict(r.get('_deleted_keys',{}))) for r in session.units._rows]
    result.units._units_index=session.units._units_index
    _isolated_notifications(result)
    history_indices={k:s.index() for k,s in session._histories.items()}
    result._histories={k:SimpleNamespace(index=lambda v=v:v) for k,v in history_indices.items()}
    current=session.units._undo_stack.index();result.units._undo_stack=SimpleNamespace(index=lambda:current)
    return result

def source_scope(session,root):
    """Follow loaded rule IDs and already indexed resource declarations."""
    index=session.units._cosmetics_index;by_id=defaultdict(list)
    for section,ident in session.records:
        if _visual_dependency_section(root,section):by_id[ident].append((section,ident))
    pending=[root];keys=set();references=set();paths=set();assets=set()
    if root[0]=='soldiers':
        from .domain_visuals import armor_options
        pending.extend(('armors',ident) for ident in armor_options(session,root[1]))
    while pending:
        key=pending.pop()
        if key in keys:continue
        keys.add(key)
        for record in session.records.get(key,[]):paths.add(record.path)
        node=session.effective(*key)[0]
        for value in dependency_values(key[0],node,index):
            references.add(value)
            pending.extend(k for k in by_id.get(value,()) if k not in keys)
    if index is not None:
        # Banks are indexed declarations. Reading their supplying YAML retains
        # cross-mod fallback/range semantics; it does not decode bank images.
        banks=set()
        for section,ident in keys:
            node=session.effective(section,ident)[0]
            fields=set(node)
            if section=='items':
                banks.update(bank for field,bank in (('bigSprite','BIGOBS.PCK'),('floorSprite','FLOOROB.PCK'),('handSprite','HANDOB.PCK')) if field in fields)
            if any('sound' in f.lower() for f in fields):banks.add('BATTLE.CAT')
        for table in (index.extra_sprites_by_type,index.extra_sprites_by_single,index.extra_sounds_by_type,index.extra_sounds_by_single,index.ufopaedia_by_id):
            for ident in references|banks:
                for entry in table.get(ident,()):paths.add(entry.origin.path)
        # UFOpedia requires-matches need their existing indexed declaration files.
        for entry in index.ufopaedia_entries:
            if entry.id in references or set(leaves(entry.node.get('requires',[]))) & references:paths.add(entry.origin.path)
        for ident in references:
            entry=index.weapon_sets.get(ident)
            if entry:paths.add(entry.origin.path)
        for ident in references|{root[1]}:
            origin=index.language_string_origins.get(ident)
            if origin:paths.add(origin.path)
        for lf in session.units._loaded_files:
            if any(ci._looks_like_locale_key(locale) and isinstance(values,dict) and references.intersection(values)
                   for locale,values in lf.doc.items()):paths.add(str(lf.path))
    known={str(lf.path) for lf in session.units._loaded_files}
    return keys,{p for p in paths if p in known},assets

def _fingerprint(record):
    from .units_mapper import _get_inline_comment
    return plain(record.node),_get_inline_comment(record.node,IDENTITY[record.section])

def _visual_dependency_section(root,section):
    # An item/unit ID often also names a research/manufacture rule. Those are
    # not asset owners. Following every same-named rule recursively drags an
    # entire campaign into one selected-entry asset refresh.
    return root[0] not in ('units','items','armors','soldiers','alienRaces') or section in ('units','items','armors','soldiers','weaponSets')

def _asset_plans(index,candidate,keys):
    """Metadata resolution only. No QImage, QPixmap, audio decoder or widgets."""
    from .domain_visuals import item_previews,armor_appearances,appearance_preview
    assets=set()
    for section,ident in keys:
        node=candidate.effective(section,ident)[0];plans=[]
        if section=='units':plans=ci.cosmetics_previews_for_row(index,node)
        elif section=='items':plans=item_previews(index,ident,True)
        elif section=='armors':
            for appearance in armor_appearances(index,ident):
                assets.update(p for p in appearance['paths'] if p)
            plans=ci.cosmetics_previews_for_row(index,{'type':'','armor':ident},include_weapons=False)
        for plan in plans:
            assets.update(p for p in (plan.path,)+tuple(plan.image_paths) if p)
            assets.update(p for p,_ in plan.frame_parts if p)
        # File paths on indexed sound entries are resolved by the shared sound
        # resolver when applicable; no native sound bank is opened here.
        if section=='units':
            for sounds in ci.unit_sounds_for_row(index,node).values():assets.update(s.path for s in sounds if s.path)
        if section=='items':
            from .domain_visuals import item_sounds
            for sounds in item_sounds(index,{'type':ident}).values():assets.update(s.path for s in sounds if s.path)
        if section=='soldiers':
            from .domain_visuals import soldier_sounds
            for sounds in soldier_sounds(candidate,index,{'type':ident,'armor':node.get('armor','')}).values():assets.update(s.path for s in sounds if s.path)
    return assets

def _cosmetic_subset(base,files,candidate,keys,touched):
    """Rebuild affected typed IDs/resource banks with their full override chains."""
    typed={'units':'units','items':'items','armors':'armors'}
    fragments={}
    by_path={str(lf.path):lf for lf in files}
    def fragment(path):
        if path not in fragments:
            lf=copy(by_path[path]);lf.doc={};fragments[path]=lf
        return fragments[path]
    for section,ident in keys:
        if section not in typed:continue
        for record in candidate.records.get((section,ident),()):
            seq=fragment(record.path).doc.setdefault(section,[])
            if all(record.node is not n for n in seq):seq.append(record.node)
    resources={}
    for section,attribute,identity in [('extraSprites','extra_sprites_by_type','type'),('extraSprites','extra_sprites_by_single','typeSingle'),
            ('extraSounds','extra_sounds_by_type','type'),('extraSounds','extra_sounds_by_single','typeSingle'),('ufopaedia','ufopaedia_by_id','id')]:
        affected={ident for ident,entries in getattr(base,attribute).items() if any(e.origin.path in touched for e in entries)}
        for lf in files:
            if str(lf.path) in touched:
                affected.update(str(n[identity]) for n in lf.doc.get(section,[]) or [] if isinstance(n,dict) and identity in n)
        resources[attribute]=affected
        entries=[entry for ident in affected for entry in getattr(base,attribute).get(ident,()) if entry.origin.path not in touched]
        for entry in entries:
            if entry.origin.path not in by_path:continue
            seq=fragment(entry.origin.path).doc.setdefault(section,[])
            if all(entry.node is not n for n in seq):seq.append(entry.node)
        for lf in files:
            if str(lf.path) in touched:
                seq=fragment(str(lf.path)).doc.setdefault(section,[])
                for node in lf.doc.get(section,[]) or []:
                    if isinstance(node,dict) and str(node.get(identity,'')) in affected and all(node is not n for n in seq):seq.append(node)
    for path,lf in fragments.items():
        for section in lf.doc:
            lf.doc[section].sort(key=lambda n:int(getattr(getattr(n,'lc',None),'line',0)))
    # Language documents read as part of this transaction are fed to the same
    # indexer; unrelated locale/name tables remain on the original index.
    language_changed=any(any(ci._looks_like_locale_key(k) for k in by_path[path].doc) for path in touched)
    if language_changed:
        # Use all already-loaded locale override chains, including fallbacks
        # exposed by a removed key. No directory scan or extra YAML parse.
        for path,lf in by_path.items():
            for locale,value in lf.doc.items():
                if ci._looks_like_locale_key(locale):fragment(path).doc[locale]=value
    resources['language_changed']=language_changed
    weapon_sets_changed=any('weaponSets' in by_path[path].doc for path in touched)
    if weapon_sets_changed:
        for path,lf in by_path.items():
            if 'weaponSets' in lf.doc:fragment(path).doc['weaponSets']=lf.doc['weaponSets']
    resources['weapon_sets_changed']=weapon_sets_changed
    # Preserve original file order within each mod level, as the full indexer
    # does. Set iteration order of affected IDs must never reorder overrides.
    ordered=[fragments[str(lf.path)] for lf in files if str(lf.path) in fragments]
    subset=ci.build_cosmetics_index(ordered,resource_roots=base.resource_roots)
    return subset,resources

@dataclass
class ReloadResult:
    root:tuple
    files:list
    infos:list
    candidate:object
    changed:set
    scope:set
    touched:set
    assets:set
    missing_assets:list
    subset:object
    resources:dict
    conflicts:dict
    before:tuple
    disk_stamps:dict

def prepare(session,root):
    before=getattr(session,'_before_stamp',None) or stamp(session);scope,paths,_=source_scope(session,root)
    if not paths:raise ValueError('No known loaded source files contribute to this entry')
    originals={str(lf.path):lf for lf in session.units._loaded_files}
    parsed={};disk_stamps={}
    # Discover newly referenced known IDs using the parsed candidate; never
    # enumerate directories or read every loaded rules file for a small refresh.
    for _ in range(12):
        pending=paths-parsed.keys()
        for path in sorted(pending):
            old=originals[path];p=Path(path)
            if not p.is_file():raise ValueError(f'Source file no longer found on disk: {path}')
            stat=p.stat();token=(stat.st_size,stat.st_mtime_ns)
            mod=SimpleNamespace(id=old.mod_id,name=old.mod_name,order=old.order)
            from ruamel.yaml import YAML
            reader=YAML();reader.preserve_quotes=True;reader.width=4096
            fresh=load_roundtrip_files([(p,mod)],reader=reader)[0]
            stat=p.stat()
            if token!=(stat.st_size,stat.st_mtime_ns):raise ValueError(f'Source changed during refresh: {path}; retry')
            parsed[path]=fresh;disk_stamps[path]=token
        files=[parsed.get(str(lf.path),lf) for lf in session.units._loaded_files]
        infos=[dict(info,loaded=parsed.get(str(info['path']),info['loaded'])) for info in session.infos]
        candidate=Candidate(files,infos,strict_paths=parsed.keys())
        candidate.units._cosmetics_index=session.units._cosmetics_index
        if any('weaponSets' in fresh.doc for fresh in parsed.values()):
            fragments=[]
            for lf in files:
                if 'weaponSets' in lf.doc:
                    fragment=copy(lf);fragment.doc={'weaponSets':lf.doc['weaponSets']};fragments.append(fragment)
            fresh_index=copy(session.units._cosmetics_index)
            fresh_index.weapon_sets=ci.build_cosmetics_index(fragments,resource_roots=fresh_index.resource_roots).weapon_sets
            candidate.units._cosmetics_index=fresh_index
        if root not in candidate.records:raise ValueError(f'{root[0]} / {root[1]} no longer found on disk (deleted or renamed)')
        known=defaultdict(list)
        for section,ident in candidate.records:
            if _visual_dependency_section(root,section):known[ident].append((section,ident))
        additions=set()
        if root[0]=='soldiers':
            from .domain_visuals import armor_options
            additions.update(('armors',ident) for ident in armor_options(candidate,root[1]))
        for key in list(scope):
            for value in dependency_values(key[0],candidate.effective(*key)[0],candidate.units._cosmetics_index):additions.update(known.get(value,()))
        scope.update(additions)
        for key in scope:
            paths.update(r.path for r in candidate.records.get(key,()))
            node=candidate.effective(*key)[0];references=set(dependency_values(key[0],node,candidate.units._cosmetics_index))
            for ref in references:
                entry=session.units._cosmetics_index.weapon_sets.get(ref)
                if entry and entry.origin.path in session.files:paths.add(entry.origin.path)
            if key[0]=='items':references.update(bank for field,bank in (('bigSprite','BIGOBS.PCK'),('floorSprite','FLOOROB.PCK'),('handSprite','HANDOB.PCK')) if field in node)
            if any('sound' in field.lower() for field in node):references.add('BATTLE.CAT')
            index=session.units._cosmetics_index
            for table in (index.extra_sprites_by_type,index.extra_sprites_by_single,index.extra_sounds_by_type,index.extra_sounds_by_single,index.ufopaedia_by_id):
                for ref in references:paths.update(entry.origin.path for entry in table.get(ref,()) if entry.origin.path in session.files)
        if not paths-parsed.keys():break
    else:raise ValueError('Reference graph kept expanding; full project reload required')
    possible={key for key in set(session.records)|set(candidate.records) if any(r.path in paths for r in list(session.records.get(key,()))+list(candidate.records.get(key,())))}
    changed={key for key in possible if
        [_fingerprint(r) for r in session.records.get(key,())]!=[_fingerprint(r) for r in candidate.records.get(key,())]}
    structural_units={key for key in changed if key[0]=='units' and ((key in session.records)!=(key in candidate.records))}
    if structural_units:
        raise ValueError('A contributing file adds/removes Unit IDs. Use full mod reload for structural Unit changes; existing row-based undo history was preserved.')
    # Validate co-file changes too, so anchors/inheritance cannot publish a
    # partly broken shared file even when the selected node itself is valid.
    for key in scope:
        if key in session.records and key not in candidate.records:raise ValueError(f'Referenced definition no longer found: {key[0]} / {key[1]}')
    candidate.validate(changed|scope)
    dependants=session.affected_definitions(changed)|candidate.affected_definitions(changed)
    subset,resources=_cosmetic_subset(session.units._cosmetics_index,files,candidate,scope|changed|dependants,paths)
    assets=_asset_plans(subset,candidate,scope)
    missing=sorted(p for p in assets if not Path(p).is_file())
    conflicts={}
    old_disk=Candidate(session.units._loaded_files,session.infos)
    for key,change in session.changes.items():
        if change.target.path not in paths and (change.move_from is None or change.move_from.path not in paths):continue
        old=old_disk.value(*key);new=candidate.value(*key)
        if (old is MISSING)!=(new is MISSING) or (old is not MISSING and old!=new):conflicts[key]={'old':old,'disk':new,'editor':change.value}
    for row in session.units._rows:
        key='units',str(row.get('type',''))
        if key not in changed:continue
        for field in set(row.get('_edited_keys',{}))|set(row.get('_deleted_keys',{})):
            old=old_disk.value(*key,field);new=candidate.value(*key,field)
            if (old is MISSING)!=(new is MISSING) or (old is not MISSING and old!=new):conflicts[key+(field,)]={'old':old,'disk':new,'editor':row.get(field)}
    return ReloadResult(root,files,infos,candidate,changed,scope,paths,assets,missing,subset,resources,conflicts,before,disk_stamps)

def publish(session,result):
    """Rollback publication if a late model/derived-value check rejects it."""
    owner=session.units;index=owner._cosmetics_index
    def clone_values(obj):return {k:copy(v) if isinstance(v,(dict,list,set)) else v for k,v in vars(obj).items() if not k.startswith('__')}
    session_before=clone_values(session);index_before=clone_values(index)
    owner_before={k:copy(v) if isinstance(v,(dict,list,set)) else v for k,v in vars(owner).items() if k.startswith('_') and not k.startswith('__')}
    rows_before=[dict(row) for row in owner._rows]
    command_changes={}
    def collect(command):
        for change in _history_values(command):
            command_changes[id(change)]=(change,change.target,change.move_from,change.original)
        for n in range(command.childCount()):collect(command.child(n))
    for stack in session._histories.values():
        for n in range(stack.count()):collect(stack.command(n))
    from . import asset_revisions
    versions=asset_revisions._versions.copy();serial=asset_revisions._serial;epoch=asset_revisions._epoch
    owner._refresh_publishing=True
    try:return _publish(session,result)
    except Exception:
        for key,value in session_before.items():setattr(session,key,value)
        for key,value in index_before.items():setattr(index,key,value)
        for key,value in owner_before.items():setattr(owner,key,value)
        for row,before in zip(owner._rows,rows_before):row.clear();row.update(before)
        for change,target,move,original in command_changes.values():change.target=target;change.move_from=move;change.original=original
        for model in (owner._model,owner._ref_model):
            if model is not None and hasattr(model,'_invalidate_paint_values'):model._invalidate_paint_values()
        asset_revisions._versions=versions;asset_revisions._serial=serial;asset_revisions._epoch=epoch
        raise
    finally:owner._refresh_publishing=False

def _publish(session,result):
    """Publish a fully prepared candidate on the GUI thread, retaining edits."""
    if stamp(session)!=result.before:raise ValueError('Editor data changed while refresh was running; retry the refresh')
    for path,token in result.disk_stamps.items():
        stat=Path(path).stat()
        if token!=(stat.st_size,stat.st_mtime_ns):raise ValueError(f'Source changed during refresh: {path}; retry')
    owner=session.units;candidate=result.candidate;old_cache=session._cache
    affected=session.affected_definitions(result.changed)|candidate.affected_definitions(result.changed)|result.changed|result.scope
    # Build replacement UnitEntries before publishing; unchanged IDs retain
    # their existing objects, models, row order and command ownership.
    from .units_index import build_units_index
    unit_ids={ident for section,ident in affected if section=='units'}
    fragments=[]
    for lf in result.files:
        nodes=[n for n in lf.doc.get('units',[]) or [] if isinstance(n,dict) and str(n.get('type','')) in unit_ids]
        if nodes:
            fragment=copy(lf);fragment.doc={'units':nodes};fragments.append(fragment)
    unit_entries=build_units_index(fragments)
    # Retarget the mutable Change objects already referenced by undo commands.
    records_by_key={record.key:record for records in candidate.records.values() for record in records}
    infos_by_path={str(info['path']):info for info in result.infos}
    def retarget(record):
        if record is None:return None
        if record.section=='@language':return record
        if record.key in records_by_key:return records_by_key[record.key]
        info=infos_by_path.get(record.path)
        if info is None:raise ValueError(f'Pending destination no longer loaded: {record.path}')
        seq=info['loaded'].doc.get(record.section,[]) or []
        # A virtual insertion target may intentionally have no physical node.
        if not record.node:return Record(record.path,record.section,record.ident,record.occurrence,len(seq),{},info)
        raise ValueError(f'Pending destination was deleted or renamed: {record.path} / {record.ident}')
    changes_to_retarget={id(c):c for c in session.changes.values()}
    def visit(command):
        for value in _history_values(command):changes_to_retarget[id(value)]=value
        for n in range(command.childCount()):visit(command.child(n))
    for stack in session._histories.values():
        for n in range(stack.count()):visit(stack.command(n))
    retargeted={n:(retarget(c.target),retarget(c.move_from)) for n,c in changes_to_retarget.items()}
    # No mutation of working state has happened before all fallible source
    # validation, file-stamp and destination checks above finish.
    owner._loaded_files=result.files
    owner._invalidate_source_target_file_cache();owner._source_target_file_infos()
    session.records=candidate.records;session._deletions=candidate._deletions;session._path_rank=candidate._path_rank
    session._dependants=candidate._dependants;session.infos=result.infos
    session.files={str(lf.path):lf for lf in result.files};session._stamp=tuple(id(lf) for lf in result.files)
    provenance_keys={key for key,records in candidate.records.items() if any(record.path in result.touched for record in records)}
    session._cache={key:value for key,value in old_cache.items() if key not in affected|provenance_keys}
    yaml_cache=getattr(session,'_source_yaml_cache',{})
    for key in tuple(yaml_cache):
        if key[:2] in affected|provenance_keys:yaml_cache.pop(key,None)
    for n,change in changes_to_retarget.items():change.target,change.move_from=retargeted[n]
    for section,ident in affected:
        session._ids_cache.pop(section,None);session._id_sets.pop(section,None);session._columns_cache.pop(section,None)
        if section=='armors':session._armor_display_cache.pop(ident,None)
    index=owner._cosmetics_index
    for section,attribute in (('units','units'),('items','items'),('armors','armors')):
        dest=dict(getattr(index,attribute));fresh=getattr(result.subset,attribute)
        for sec,ident in affected:
            if sec==section:
                if ident in fresh:dest[ident]=fresh[ident]
                else:dest.pop(ident,None)
        setattr(index,attribute,dest)
    for attribute,keys in result.resources.items():
        if attribute in ('language_changed','weapon_sets_changed'):continue
        dest=dict(getattr(index,attribute));fresh=getattr(result.subset,attribute)
        for key in keys:
            if key in fresh:dest[key]=fresh[key]
            else:dest.pop(key,None)
        setattr(index,attribute,dest)
    if result.resources.get('ufopaedia_by_id'):
        index.ufopaedia={key:entries[-1] for key,entries in index.ufopaedia_by_id.items() if entries}
        index.ufopaedia_entries=sorted([e for entries in index.ufopaedia_by_id.values() for e in entries],key=lambda e:(-e.origin.order,e.origin.path,getattr(getattr(e.node,'lc',None),'line',0)))
    if result.resources.get('language_changed'):
        for attr in ('language_strings_by_locale','language_string_origins_by_locale','language_string_hunks_by_locale'):
            setattr(index,attr,getattr(result.subset,attr))
        ci.set_cosmetics_language(index,index.selected_language)
    if result.resources.get('weapon_sets_changed'):index.weapon_sets=result.subset.weapon_sets
    if any(result.resources.get(name) for name in ('extra_sounds_by_type','extra_sounds_by_single')):
        index.extra_sounds_by_normalized_type={}
        for name,entries in index.extra_sounds_by_type.items():index.extra_sounds_by_normalized_type.setdefault(''.join(c for c in name.casefold() if c.isalnum()),[]).extend(entries)
        index.sound_sheet_query_cache.clear()
    for attr in ('_sprite_lookup_tables_cache','_sprite_lookup_tables_stamp'):setattr(index,attr,None)
    for attr in ('_armor_looks_cache','_domain_inventory_cache','_race_standing_cache','_armor_preview_plans','_layer_visibility','_item_frame_cache'):
        cache=getattr(index,attr,None)
        if cache is not None:cache.clear()
    session._visual_index_key=None;session._details_visual_index_key=None
    index._asset_generation=getattr(index,'_asset_generation',0)+1
    session._soldier_armor_options_stamp=None
    getattr(session,'_soldier_option_counts',{}).clear()
    from .asset_revisions import invalidate
    invalidate(result.assets)
    owner._units_index.update(unit_entries)
    previous_index=owner._units_index
    owner._units_index=unit_entries
    try:new_rows={str(row['type']):row for row in owner._build_rows_for_paths(set(session.files))}
    finally:owner._units_index=previous_index
    changed_rows=[];owner._refresh_publishing=True
    try:
        for n,row in enumerate(owner._rows):
            ident=str(row.get('type',''))
            if ident not in new_rows:continue
            fresh=new_rows[ident];fields=set(row.get('_edited_keys',{}))|set(row.get('_deleted_keys',{}))
            for field in fields:
                fresh.setdefault('_original_values',{})[field]=fresh.get(field)
                if field in row:fresh[field]=row[field]
                else:fresh.pop(field,None)
            for attr in ('_edited_keys','_deleted_keys','_preferred_targets','_preferred_insertions'):
                if attr in row:fresh[attr]=copy(row[attr])
            for field,path in fresh.get('_edited_keys',{}).items():
                fresh.setdefault('_field_sources',{})[field]=path
                if path in fresh.get('_all_source_nodes',{}):fresh.setdefault('_field_source_nodes',{})[field]=fresh['_all_source_nodes'][path]
            fresh['_row_num']=row.get('_row_num',n+1);row.clear();row.update(fresh);changed_rows.append(n)
        session._refresh_conflicts=getattr(session,'_refresh_conflicts',{})|result.conflicts
        session._refresh_notices=getattr(session,'_refresh_notices',{})
        for key in result.scope:session._refresh_notices.pop(key,None)
        armor_ids={ident for section,ident in affected if section=='armors'}
        armor_rows=set(changed_rows)|{n for n,row in enumerate(owner._rows) if str(row.get('armor','')) in armor_ids}
        if armor_rows:session.refresh_armor(armor_rows)
        owner._detail_render_cache.clear()
        owner._cosmetics_panel.invalidate_resolution_cache(owner._rows[n] for n in changed_rows)
        # Paint-only publication avoids replaying edit ownership/source assignment.
        from PySide6.QtCore import Qt
        for model in (owner._model,owner._ref_model):
            if model is None:continue
            model._numeric_gradient_dirty=True;model._numeric_gradient_dirty_columns=None
            for n in changed_rows:model.dataChanged.emit(model.index(n,0),model.index(n,len(owner._columns)-1),[Qt.DisplayRole,Qt.ToolTipRole])
        session.notify_changed(affected)
        # A selected definition may introduce a previously unseen field. Add
        # only new columns; do not reset existing headers, order or widths.
        known={c.key for c in owner._columns}
        additions=[c for c in owner._build_columns(owner._rows) if c.key not in known]
        if additions:
            models=[m for m in (owner._model,owner._ref_model) if m is not None]
            first=len(owner._columns);last=first+len(additions)-1
            from PySide6.QtCore import QModelIndex
            for model in models:model.beginInsertColumns(QModelIndex(),first,last)
            owner._columns.extend(additions)
            for model in models:
                if model._cols is not owner._columns:model._cols.extend(additions)
                model.endInsertColumns()
            owner._install_int_delegates()
            for n,column in enumerate(additions,first):
                owner.table.setColumnHidden(n,not column.default_visible);owner.ref_table.setColumnHidden(n,not column.default_visible)
                owner.table.setColumnWidth(n,column.default_width);owner.ref_table.setColumnWidth(n,column.default_width)
            owner._build_columns_menu();owner._sync_all_footer_column_geometry()
    finally:owner._refresh_publishing=False
    return affected
