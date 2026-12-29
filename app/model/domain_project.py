"""v1.4.0 shared rules session with per-tab histories and scoped invalidation."""
from __future__ import annotations
from .tag_catalog import path_parts
from ..performance import timed_action
from dataclasses import dataclass
from copy import deepcopy
from pathlib import Path
from collections import defaultdict
from PySide6.QtCore import QObject, Signal, Qt, QModelIndex
from PySide6.QtGui import QUndoCommand, QUndoStack
from .domain_schema import IDENTITY, MERGED_MAPS, flattened, columns_for, armor_header
from ..io.domain_text import plain, dump, parser, patch_field

DOMAIN_PROJECT_PATCH_VERSION='1.30.0'
MISSING=object()

def get(node,path,default=MISSING):
    for key in path_parts(path):
        if isinstance(node, (list, tuple)):
            if not key.isdigit() or int(key)>=len(node):return default
            node=node[int(key)]
        else:
            if isinstance(node,dict) and key not in node and key.isdigit() and int(key) in node:key=int(key)
            if not isinstance(node,dict) or key not in node:return default
            node=node[key]
    return node

def put(node,path,value,remove=False):
    parts=path_parts(path);target=node
    for key in parts[:-1]:
        if not isinstance(target.get(key),dict): target[key]={}
        target=target[key]
    if remove: target.pop(parts[-1],None)
    else: target[parts[-1]]=deepcopy(value)

def merge_mapping(old,new):
    result=deepcopy(old) if isinstance(old,dict) else {}
    for k,v in new.items():result[k]=merge_mapping(result.get(k),v) if isinstance(v,dict) else deepcopy(v)
    return result

def prefix_overlay(old,new):
    if not isinstance(old,list):return deepcopy(new)
    result=deepcopy(old)
    for i,value in enumerate(new):
        if i<len(result):result[i]=deepcopy(value)
        else:result.append(deepcopy(value))
    return result

@dataclass(frozen=True)
class Record:
    path:str
    section:str
    ident:str
    occurrence:int
    position:int
    node:object
    info:object
    @property
    def key(self): return self.path,self.section,self.ident,self.occurrence
    @property
    def line(self): return int(getattr(getattr(self.node,'lc',None),'line',0))

@dataclass
class Change:
    section:str
    ident:str
    field:str
    value:object
    target:Record
    move_from:Record|None=None
    remove:bool=False
    original:object=MISSING

class DomainBatchCommand(QUndoCommand):
    def __init__(self,session,before,after,operation):
        super().__init__('Edit selected cells');self.session=session;self.before=before;self.after=after;self.operation=operation;self.performed=False
        if not hasattr(session,'_change_operations'):session._change_operations={}
        self.previous_operations={key:session._change_operations.get(key) for key in before}
    def _set(self,values,direction):
        from ..diagnostics import details
        entries=[]
        for key,value in values.items():
            previous=self.session.changes.get(key)
            if value is None:self.session.changes.pop(key,None)
            else:self.session.changes[key]=value
            previous_operation=self.previous_operations[key] if direction=='undo' else self.operation
            if value is None or previous_operation is None:self.session._change_operations.pop(key,None)
            else:self.session._change_operations[key]=previous_operation
            entries.append({'section':key[0],'entry_id':key[1],'field':key[2],
                            'old':previous.value if previous else (value.original if value else None),
                            'new':value.value if value else (previous.original if previous else None),
                            'target':list(value.target.key) if value else list(previous.target.key) if previous else None})
        self.session.notify_changed({key[:2] for key in values},fields=set(values))
        details('history_change',entries,operation_id=self.operation,direction=direction)
    def redo(self):
        self._set(self.after,'redo' if self.performed else 'apply');self.performed=True
    def undo(self):self._set(self.before,'undo')

class DomainCommand(QUndoCommand):
    def __init__(self,session,key,before,after):
        super().__init__(f'{key[0]} / {key[1]} / {key[2]}')
        self.session=session;self.key=key;self.before=before;self.after=after
        from ..diagnostics import operation_id
        self.operation=operation_id();self.performed=False
    def _set(self,value,direction):
        from ..diagnostics import details
        previous=self.session.changes.get(self.key)
        if value is None: self.session.changes.pop(self.key,None)
        else: self.session.changes[self.key]=value
        self.session.notify_changed({self.key[:2]},fields={self.key})
        details('history_change',[{'section':self.key[0],'entry_id':self.key[1],'field':self.key[2],
                                  'old':previous.value if previous else None,'new':value.value if value else None}],
                operation_id=self.operation,direction=direction)
    def redo(self):
        self._set(self.after,'redo' if self.performed else 'apply');self.performed=True
    def undo(self):self._set(self.before,'undo')

class RulesProject(QObject):
    changed=Signal()
    loaded=Signal()
    historyChanged=Signal()
    def __init__(self,units):
        super().__init__(units)
        self.units=units;self.changes={};self.records=defaultdict(list)
        self.infos=[];self.files={};self._cache={};self._stamp=None;self._columns_cache={};self._restore_pending=False
        self.updating_armor=False;self._recovery_conflict=False
        self._changed_definitions=None;self._dependants=defaultdict(set)
        self._ids_cache={};self._id_sets={};self._armor_display_cache={}
        self._histories={'units':units._undo_stack}
        for section in ('items','soldiers','alienRaces','research','manufacture'):
            self._histories[section]=QUndoStack(self)
        for stack in self._histories.values():
            stack.indexChanged.connect(self._history_changed)
        def invalidate_presentation():
            for name in ('_engine_presentation_cache','_source_yaml_cache','_soldier_armor_information'):
                cache=getattr(self,name,None)
                if cache is not None:cache.clear()
        self.changed.connect(invalidate_presentation)
        self.loaded.connect(invalidate_presentation)
        self.loaded.connect(lambda:setattr(self,'_engine_list_order',None))
        self.changed.connect(self.refresh_armor)
        self.changed.connect(units._update_change_action_buttons)
        self.changed.connect(units._project_visuals_changed)

    def history(self,section):
        return self._histories['units' if section=='armors' else section]

    def _history_changed(self,*_):
        self.units._update_undo_redo_buttons()
        self.historyChanged.emit()

    def clear_histories(self):
        for stack in self._histories.values():stack.clear()

    def load_if_changed(self):
        stamp=tuple(id(lf) for lf in self.units._loaded_files)
        if stamp!=self._stamp:
            self.changes.clear();self.reload();self._restore_pending=True;return True
        return False

    @timed_action('load.domain_index')
    def reload(self):
        self._stamp=tuple(id(lf) for lf in self.units._loaded_files)
        self.infos=list(self.units._source_target_file_infos())
        self.files={str(lf.path):lf for lf in self.units._loaded_files}
        self.records=defaultdict(list);self._cache.clear();self._columns_cache.clear();self._deletions={}
        self._ids_cache.clear();self._id_sets.clear();self._armor_display_cache.clear();self._dependants.clear()
        ordered=sorted(self.infos,key=lambda i:(-int(getattr(i['loaded'],'order',0)),int(i.get('load_order',0))))
        self._path_rank={str(info['path']):i for i,info in enumerate(ordered)}
        for info in ordered:
            lf=info['loaded']
            for section,identity in IDENTITY.items():
                seq=lf.doc.get(section,[])
                if not isinstance(seq,list): continue
                counts=defaultdict(int)
                for position,node in enumerate(seq):
                    if not isinstance(node,dict): continue
                    if node.get('delete'):
                        key=section,str(node['delete'])
                        self.records.pop(key,None);self._deletions[key]=(self._path_rank[str(lf.path)],position);continue
                    ident=str(node.get(identity,''))
                    if not ident: continue
                    occurrence=counts[ident];counts[ident]+=1
                    self.records[section,ident].append(Record(str(lf.path),section,ident,occurrence,position,node,info))
        # Identity/refNode changes require reload, so this graph is stable for
        # value edits. Include every physical layer and transitive templates.
        for key,records in self.records.items():
            for record in records:
                ref=record.node.get('refNode');seen=set()
                while isinstance(ref,(str,dict)):
                    if id(ref) in seen:break
                    seen.add(id(ref))
                    ident=ref if isinstance(ref,str) else str(ref.get(IDENTITY[record.section],''))
                    if ident:self._dependants[record.section,ident].add(key)
                    ref=ref.get('refNode') if isinstance(ref,dict) else None
        self.loaded.emit()
        # Models have just rebuilt on loaded. Other changed consumers still
        # need notification, without rebuilding every domain table twice.
        self._load_notification=True
        try:self.changed.emit()
        finally:self._load_notification=False

    def affected_definitions(self,keys):
        affected=set(keys);pending=list(keys)
        while pending:
            for child in self._dependants.get(pending.pop(),()):
                if child not in affected:affected.add(child);pending.append(child)
        return affected

    def invalidate(self,keys):
        affected=self.affected_definitions(keys)
        for section,ident in affected:
            self._cache.pop((section,ident),None)
            if section=='armors':self._armor_display_cache.pop(ident,None)
        return affected

    def notify_changed(self,keys,fields=None):
        if any(section=='@language' for section,_ in keys):
            from .name_edits import apply_pending_labels
            apply_pending_labels(self)
            keys=set(self.records)
            self._armor_display_cache.clear()
        affected=self.invalidate(keys)
        for section,_ in keys:self._ids_cache.pop(section,None);self._id_sets.pop(section,None)
        if fields is None or any(f=='tags' or f.startswith('tags.') for _,_,f in fields):
            for section,_ in keys:self._columns_cache.pop(section,None)
        # Keep the no-argument signal compatible with global presentation
        # refreshes, while synchronous consumers can inspect the precise scope.
        previous=self._changed_definitions;self._changed_definitions=affected
        previous_fields=getattr(self,'_changed_fields',None);self._changed_fields=fields
        try:self.changed.emit()
        finally:self._changed_definitions=previous;self._changed_fields=previous_fields

    def ids(self,section):
        if section not in self._ids_cache:
            self._ids_cache[section]=sorted({ident for sec,ident in self.records if sec==section}|
                      {c.ident for c in self.changes.values() if c.section==section},key=str.casefold)
        return self._ids_cache[section]

    def known_ids(self,section):
        if section=='units':return self.units._units_index
        if section not in self._id_sets:self._id_sets[section]=frozenset(self.ids(section))
        return self._id_sets[section]

    def _mutated(self,record):
        # Effective composition only reads unedited nodes. Copy containers on
        # the edited path rather than copying ruamel anchors and comment graphs.
        node=record.node or {}
        for c in self.changes.values():
            if c.field.startswith("_comment."):continue
            write=c.target.key==record.key
            erase=c.move_from and c.move_from.key==record.key and c.move_from.key!=c.target.key
            if not write and not erase:continue
            node=dict(node);dest=node
            for key in path_parts(c.field)[:-1]:
                dest[key]=dict(dest[key]) if isinstance(dest.get(key),dict) else {}
                dest=dest[key]
            if erase or c.remove:dest.pop(path_parts(c.field)[-1],None)
            else:dest[path_parts(c.field)[-1]]=deepcopy(c.value)
        return node

    def _expanded(self,node,record,seen=None):
        seen=set(seen or ())
        if id(node) in seen: raise ValueError('Cyclic refNode inheritance')
        seen.add(id(node));base={};origins={}
        ref=node.get('refNode');template=None
        if isinstance(ref,str):
            template=next((r for r in self.records.get((record.section,ref),[]) if r.path==record.path),None)
            ref=template.node if template else None
        if isinstance(ref,dict):
            template_id=str(ref.get(IDENTITY[record.section],''))
            template=template or next((r for r in self.records.get((record.section,template_id),[]) if r.path==record.path and r.key!=record.key and r.line==getattr(getattr(ref,'lc',None),'line',-1)),None)
            if template:
                token=('template',template.key)
                if token in seen:raise ValueError('Cyclic refNode inheritance')
                seen.add(token);ref=self._mutated(template)
            base,origins=self._expanded(ref,template or record,seen)
        # YAML merge fields are already exposed by ruamel; actual source
        # ownership remains the child record and edits insert a child override.
        for key,value in node.items():
            if key=='refNode': continue
            if key=='tags' and isinstance(value,dict):
                dest=base.setdefault('tags',{})
                if not isinstance(dest,dict):dest={};base['tags']=dest
                for name,leaf in value.items():dest[name]=plain(leaf);origins['tags.'+str(name)]=record
                origins['tags']=record
            elif key in MERGED_MAPS and isinstance(value,dict):
                dest=base.setdefault(key,{})
                if not isinstance(dest,dict): dest={};base[key]=dest
                for sub,leaf in value.items(): dest[sub]=merge_mapping(dest.get(sub),plain(leaf)) if isinstance(leaf,dict) else plain(leaf);origins[f'{key}.{sub}']=record
            elif record.section=='armors' and key=='damageModifier' and isinstance(value,list):
                base[key]=prefix_overlay(base.get(key),plain(value));origins[key]=record
                for i in range(len(value)):origins[f'damageModifier.{i}']=record
            elif record.section=='alienRaces' and key=='retaliationMissionWeights' and isinstance(value,dict):
                base[key]=merge_mapping(base.get(key),plain(value));origins[key]=record
            else:
                base[key]=plain(value);origins[str(key)]=record
        return base,origins

    def effective(self,section,ident):
        key=section,ident
        if key in self._cache: return self._cache[key]
        records=list(self.records.get(key,[]));known={r.key for r in records}
        for c in self.changes.values():
            if (c.section,c.ident)==key and c.target.key not in known:
                records.append(c.target);known.add(c.target.key)
        rank=self._path_rank
        records.sort(key=lambda r:(rank.get(r.path,10**9),r.position,r.occurrence))
        if section in ('alienMissions','missionScripts'):
            from .mission_rules import effective as mission_effective
            self._cache[key]=mission_effective(self,records,section);return self._cache[key]
        if section in ('research','soldierTransformation','manufacture','facilities','crafts','events','alienDeployments','eventScripts','missionScripts','arcScripts','weaponSets'):
            from .research_rules import effective as research_effective
            self._cache[key]=research_effective(self,records,section);return self._cache[key]
        effective={};origins={}
        for record in records:
            node=self._mutated(record)
            values,source=self._expanded(node,record)
            for field,value in values.items():
                if field=='tags' and isinstance(value,dict):
                    effective.setdefault('tags',{}).update(value)
                elif field in MERGED_MAPS and isinstance(value,dict):
                    if not isinstance(effective.get(field),dict): effective[field]={}
                    effective[field]=merge_mapping(effective[field],value)
                elif section=='armors' and field=='damageModifier' and isinstance(value,list):
                    effective[field]=prefix_overlay(effective.get(field),value)
                elif section=='alienRaces' and field=='retaliationMissionWeights' and isinstance(value,dict):
                    effective[field]=merge_mapping(effective.get(field),value)
                else:
                    effective[field]=value
                    for old in list(origins):
                        if old==field or old.startswith(field+'.'): origins.pop(old,None)
            origins.update(source)
        self._cache[key]=effective,origins
        return effective,origins

    def value(self,section,ident,field):
        if field.startswith('_comment.'):
            pending=self.changes.get((section,ident,field))
            if pending:return '' if pending.remove else pending.value
            from .units_mapper import _get_inline_comment
            record=self.comment_record(section,ident)
            return _get_inline_comment(record.node,IDENTITY[section]) if record else ''
        value=get(self.effective(section,ident)[0],field)
        if section=='armors' and field.startswith('damageModifier.') and value is MISSING:
            return 1.0
        return value

    def source(self,section,ident,field):
        if field.startswith('_comment.'):return self.comment_record(section,ident)
        origins=self.effective(section,ident)[1]
        if field.startswith('tags.') or section=='armors' and field.startswith('damageModifier.'):
            return origins.get(field)
        return origins.get(field) or origins.get(path_parts(field)[0])

    def comment_record(self,section,ident):
        from .units_mapper import _get_inline_comment
        records=self.records.get((section,ident),[])
        return next((record for record in reversed(records)
                     if _get_inline_comment(record.node,IDENTITY[section])),
                    records[-1] if records else None)

    def unresolved(self,field,value):
        section={'armor':'armors','compatibleAmmo':'items','corpseBattle':'items','corpseGeo':'items',
                 'storeItem':'items','dependencies':'research','requires':'research','requiresBuy':'research','unlocks':'research','disables':'research','reenables':'research','getOneFree':'research','lookup':'research','neededItem':'items','members':'units','membersRandom':'units','specialWeapon':'items'}.get(path_parts(field)[0])
        if not section or value is MISSING:return []
        known=self.known_ids(section)
        missing=[]
        def visit(v):
            if isinstance(v,list):
                for child in v:visit(child)
            elif isinstance(v,str) and v and v not in ('STR_NONE','NONE') and v not in known:missing.append(v)
        visit(value);return missing

    def field_line(self,record,field):
        if field.startswith("_comment."):field=IDENTITY[record.section]
        node=record.node;line=record.line
        for key in path_parts(field):
            if isinstance(node,list) and key.isdigit():
                n=int(key)
                if n>=len(node):break
                try:line=node.lc.item(n)[0]
                except (KeyError,AttributeError,TypeError):break
                node=node[n];continue
            if isinstance(node,dict) and key not in node and key.isdigit() and int(key) in node:key=int(key)
            if not isinstance(node,dict) or key not in node:break
            try:line=node.lc.key(key)[0]
            except (KeyError,AttributeError):break
            node=node[key]
        return line

    def physical_field_hunk(self,record,field):
        """No saved source link for a generated or not-yet-inserted field."""
        if record is None or get(record.node,field) is MISSING:return None
        line=self.field_line(record,field)
        return record.path,line,line

    def targets(self,section,ident):
        out=[]
        for info in self.infos:
            lf=info['loaded'];seq=lf.doc.get(section)
            if section in lf.doc and not isinstance(seq,list): continue
            found=[r for r in self.records.get((section,ident),[]) if r.path==str(lf.path)]
            if found: out.extend(found)
            elif not any(isinstance(n,dict) and str(n.get(IDENTITY[section],''))==ident for n in (seq or [])):
                if (self._path_rank[str(lf.path)],len(seq or []))>self._deletions.get((section,ident),(-1,-1)):
                    out.append(Record(str(lf.path),section,ident,0,len(seq or []),{},info))
        return out

    def default_target(self,section,ident,field):
        key=section,ident,field
        if key in self.changes: return self.changes[key].target
        origin=self.source(section,ident,field)
        if origin and origin.ident==ident: return origin
        records=self.records.get((section,ident),[])
        return records[-1] if records else None

    @timed_action('edit')
    def change(self,section,ident,field,value,target=None,*,move=False,remove=False,operation=None):
        from ..diagnostics import operation_id
        command=self._prepare_change(section,ident,field,value,target,move=move,remove=remove)
        if command is not None:
            key=command.key
            self.history(section).push(DomainBatchCommand(self,{key:command.before},{key:command.after},operation or operation_id()))

    @timed_action('edit_bulk')
    def change_many(self,requests,*,operation=None):
        command=self.prepare_many(requests,operation=operation)
        if command is not None:self.history(requests[0][0]).push(command)

    def prepare_many(self,requests,*,operation=None):
        from ..diagnostics import operation_id
        if not requests:return
        histories={id(self.history(section)) for section,_,_,_ in requests}
        if len(histories)!=1:raise ValueError('A bulk edit must use one shared history')
        original=self.changes;self.changes=dict(original);touched=set()
        try:
            for section,ident,field,value in requests:
                command=self._prepare_change(section,ident,field,value)
                if command is None:continue
                key=command.key;touched.add(key)
                if command.after is None:self.changes.pop(key,None)
                else:self.changes[key]=command.after
                self.invalidate({key[:2]})
            before={key:original.get(key) for key in touched};after={key:self.changes.get(key) for key in touched}
        finally:
            self.changes=original
            self.invalidate({(section,ident) for section,ident,_,_ in requests})
        if touched:return DomainBatchCommand(self,before,after,operation or operation_id())

    def _prepare_change(self,section,ident,field,value,target=None,*,move=False,remove=False):
        if field=='_label':
            from .name_edits import prepare_name
            return prepare_name(self,section,ident,value)
        if field.startswith('_') and not field.startswith('_comment.'):
            raise ValueError('Computed columns do not own ruleset fields')
        if not remove and not move and (section,ident,field) not in self.changes and get(self.effective(section,ident)[0],field) is MISSING:
            from .engine_defaults import resolve
            current,kind=resolve(self,section,ident,field)
            if kind in ('engine_default','compatibility') and type(current) is type(value) and current==value:return
        if section=='armors' and field.startswith('damageModifier.'):
            from .armor_stats import DAMAGE_COUNT
            n=int(path_parts(field)[1])
            if not 0<=n<DAMAGE_COUNT:raise ValueError('Unknown damage modifier index')
            if remove or move:raise ValueError('Move/remove the complete damageModifier field instead')
            target=target or self.default_target(section,ident,field)
            physical=self._mutated(target).get('damageModifier',[]) if target else []
            physical=list(physical) if isinstance(physical,list) else []
            effective=self.effective(section,ident)[0].get('damageModifier',[])
            effective=effective if isinstance(effective,list) else []
            while len(physical)<=n:
                i=len(physical);physical.append(effective[i] if i<len(effective) else 1.)
            physical[n]=value;field='damageModifier';value=physical
        if path_parts(field)[0] in (IDENTITY[section],'refNode','delete'):
            raise ValueError('Identity/refNode edits require a dedicated rename/inheritance operation')
        if not remove:
            from .advisory import text
            warning=text(section,field,value,self,ident=ident)
            if warning:
                from ..performance import monitor
                if monitor():monitor().record('edit_warning',tab=section,entry_id=ident,field=field,warning=warning)
        target=target or self.default_target(section,ident,field)
        if target is None: raise ValueError('Choose a loaded source destination first')
        if target.key not in {r.key for r in self.targets(section,ident)}: raise ValueError('Destination is not in the shared loaded-source registry')
        key=section,ident,field
        old=self.changes.get(key)
        source=self.source(section,ident,field)
        if move and (not source or source.ident!=ident or get(source.node,IDENTITY[section] if field.startswith('_comment.') else field) is MISSING):
            raise ValueError('An inherited/missing field can be overridden, but cannot be moved from its template')
        # Reverting the logical value at its original source removes the edit.
        saved=self.changes.pop(key,None)
        if saved:self.invalidate({key[:2]})
        try:
            original=self.value(section,ident,field);original_source=self.source(section,ident,field)
        finally:
            if saved:self.changes[key]=saved;self.invalidate({key[:2]})
        same=(original is not MISSING and type(original)==type(value) and original==value)
        if isinstance(original,(dict,list)) and type(original)==type(value):
            from .collection_text import same as same_collection
            same=same_collection(original,value)
        after=None if same and not remove and not move and original_source and target.key==original_source.key else Change(section,ident,field,deepcopy(value),target,original_source if move else None,remove,original)
        if old is None and after is None: return
        return DomainCommand(self,key,old,after)

    def pending_paths(self):
        return {r.path for c in self.changes.values() for r in (c.target,c.move_from) if r}

    def preflight(self):
        errors=[f'{section} / {ident} / {field}: resolve refreshed disk/editor conflict before saving' for section,ident,field in getattr(self,'_refresh_conflicts',{})]
        for path in self.pending_paths():
            lf=self.files.get(path)
            try:
                if lf is None or Path(path).suffix.lower() not in ('.rul','.yml','.yaml'): raise ValueError('not a loaded rules file')
                if getattr(lf,'has_duplicate_keys',False): raise ValueError('duplicate YAML keys need source repair')
                with open(path,encoding='utf-8',newline='') as f: disk=f.read()
                if disk.replace('\r\n','\n')!=lf.raw_text.replace('\r\n','\n'): raise ValueError('source changed on disk; reload before saving')
                self.render(path,lf.raw_text)
            except Exception as e: errors.append(f'{path}: {e}')
        return errors

    def render(self,path,text):
        for c in self.changes.values():
            if c.section=='@language':
                if c.target.path==path:
                    from .name_edits import patch
                    text=patch(text,c)
                continue
            if c.move_from and c.move_from.path==path and c.move_from.key!=c.target.key:
                text=patch_field(text,c.section,c.ident,IDENTITY[c.section],c.move_from.occurrence,c.field,None,remove=True)
            if c.target.path==path:
                text=patch_field(text,c.section,c.ident,IDENTITY[c.section],c.target.occurrence,c.field,c.value,remove=c.remove)
        # Validate values as well as syntax before any physical file is replaced.
        from ..io.yaml_io import _strict_yaml_value_equal
        root=parser().load(text)
        for c in self.changes.values():
            if c.target.path!=path:continue
            if c.section=='@language':
                if root.get(c.field,{}).get(c.ident)!=c.value:raise ValueError('Staged translation mismatch')
                continue
            seq=root.get(c.section,[])
            matches=[n for n in seq if isinstance(n,dict) and str(n.get(IDENTITY[c.section],''))==c.ident]
            if c.target.occurrence>=len(matches):raise ValueError('Target entry disappeared while staging')
            node=matches[c.target.occurrence]
            actual=get(node,c.field)
            if c.field.startswith('_comment.'):
                from .units_mapper import _get_inline_comment
                actual=_get_inline_comment(node,IDENTITY[c.section])
                if actual!=('' if c.remove else str(c.value)):
                    raise ValueError('Staged type comment mismatch')
                continue
            if c.remove:
                explicit=dict(node.non_merged_items()) if hasattr(node,'non_merged_items') else node
                if get(explicit,c.field) is not MISSING:raise ValueError('Field removal did not match the requested source operation')
            elif actual is MISSING or not _strict_yaml_value_equal(plain(actual),plain(c.value)):
                raise ValueError(f'Staged value mismatch: {c.section} / {c.ident} / {c.field}')
        return text

    def committed(self,paths,documents=None):
        from ..diagnostics import details,record
        operation=getattr(self,'_diagnostic_save_operation',None)
        details('save_targets',[{'section':c.section,'entry_id':c.ident,'field':c.field,'value':c.value,
                                'source_file':c.target.path,'origin_operation':getattr(self,'_change_operations',{}).get((c.section,c.ident,c.field))}
                               for c in self.changes.values()],operation_id=operation)
        record('save_domain_result',operation_id=operation,files=list(paths),changed_fields=len(self.changes),status='committed')
        for path,text in paths.items(): self.files[path].doc=documents[path] if documents else parser().load(text)
        from .name_edits import refresh_index
        refresh_index(self)
        self.changes.clear();self.clear_histories();self.remove_recovery();self.reload()

    def recovery_path(self): return self.units._app_data_dir()/'domain-recovery.json'

    def remove_recovery(self):
        import json
        path=self.recovery_path()
        if self._recovery_conflict:return
        if path.exists():
            try:
                if json.loads(path.read_text(encoding='utf-8')).get('root')!=str(self.units._project_root):return
            except (ValueError,OSError):return
        path.unlink(missing_ok=True)

    @timed_action('recovery_write')
    def write_recovery(self):
        import json,hashlib,os
        path=self.recovery_path()
        if not self.changes:
            self.remove_recovery();return
        if path.exists():
            previous=json.loads(path.read_text(encoding='utf-8'))
            if self._recovery_conflict or previous.get('root')!=str(self.units._project_root):
                import shutil,time
                shutil.copy2(path,path.with_name(f'domain-recovery-retained-{time.time_ns()}.json'))
                self._recovery_conflict=False
        payload={'version':DOMAIN_PROJECT_PATCH_VERSION,'root':str(self.units._project_root),
                 'sources':{p:hashlib.sha256(self.files[p].raw_text.encode('utf-8')).hexdigest() for p in self.pending_paths()},
                 'changes':[]}
        for c in self.changes.values():
            payload['changes'].append({'section':c.section,'ident':c.ident,'field':c.field,'yaml_value':dump(c.value),
                'target':c.target.key,'move':bool(c.move_from),'remove':c.remove})
        tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(payload,ensure_ascii=False),encoding='utf-8');os.replace(tmp,path)
        from ..diagnostics import record
        record('recovery_written',source_file=str(path),changed_fields=len(self.changes))

    def offer_recovery(self):
        import json,hashlib
        from PySide6.QtWidgets import QMessageBox
        path=self.recovery_path()
        if not path.exists():return
        try:
            payload=json.loads(path.read_text(encoding='utf-8'))
            if payload.get('root')!=str(self.units._project_root):return
            if any(p not in self.files or hashlib.sha256(self.files[p].raw_text.encode('utf-8')).hexdigest()!=digest for p,digest in payload['sources'].items()):
                self._recovery_conflict=True
                QMessageBox.warning(self.units,'Recovery needs source review','The saved domain recovery does not match the loaded source files. It has been retained without applying it.');return
            if QMessageBox.question(self.units,'Restore unsaved domain changes?','Restore unsaved Items, Soldiers, Alien Races and armor changes?',QMessageBox.Yes|QMessageBox.No,QMessageBox.Yes)!=QMessageBox.Yes:return
            for entry in payload['changes']:
                if entry['section']=='@language':
                    from .name_edits import prepare
                    command=prepare(self,entry['ident'],entry['field'],plain(parser().load(entry['yaml_value'])),entry['target'][0])
                    if command:self.history('units').push(command)
                    continue
                target=next(r for r in self.targets(entry['section'],entry['ident']) if list(r.key)==entry['target'])
                value=plain(parser().load(entry['yaml_value'])) if 'yaml_value' in entry else entry['value']
                self.change(entry['section'],entry['ident'],entry['field'],value,target,move=entry['move'],remove=entry['remove'])
            from ..diagnostics import record
            record('recovery_restored',source_file=str(path),changed_fields=len(payload['changes']))
        except Exception as exc:
            from ..diagnostics import record
            record('recovery_failed',source_file=str(path),error=str(exc))
            self._recovery_conflict=True
            QMessageBox.warning(self.units,'Recovery needs source review',f'Could not restore all domain changes: {exc}')

    def columns(self,section):
        if section not in self._columns_cache:
            from .tag_catalog import assigned
            nodes=[self.effective(section,i)[0] for i in self.ids(section)]
            from .engine_defaults import DEFAULTS,fields
            samples=dict(DEFAULTS.get(section,{}))
            for field,entry in fields(section).items():
                if entry['kind'] not in ('required','structural') and field not in samples:
                    typ=entry.get('cpp_type','')
                    samples[field]=False if typ=='bool' else 0 if typ in ('int','Sint8','Sint16','UnitFaction') else ''
            samples['tags']={key:None for key in assigned(self).get(section,())}
            nodes.append(samples)
            self._columns_cache[section]=columns_for(section,nodes)
        return self._columns_cache[section]

    def armor_columns(self):
        from .schema import Column, W_INT
        from .armor_stats import DAMAGE_NAMES, ARMOR_TOTALS
        columns=[Column('_armor._label','Armor Name',str,default_visible=True,default_width=128)]
        columns += [Column('_armor.'+c.key,armor_header(c.key),c.typ,default_visible=False,default_width=c.default_width)
                 for c in self.columns('armors') if c.key not in ('type','damageModifier') and not c.key.startswith('_')]
        columns += [Column(f'_armor.damageModifier.{i}',f'Resistance {i} — {name}',float,default_visible=False,default_width=W_INT)
                    for i,name in enumerate(DAMAGE_NAMES)]
        columns += [Column('_armor.'+key,title,float,default_visible=False,default_width=W_INT) for key,title in ARMOR_TOTALS.items()]
        return columns

    def augment_armor(self,rows):
        from .armor_stats import armor_metrics
        from .field_history import localized_name
        from .engine_defaults import resolve,presentation
        fields=[c.key[7:] for c in self.armor_columns()]
        tag_fields=[c.key for c in self.columns('units') if c.key.startswith('tags.')]
        for progress_number,row in enumerate(rows):
            if progress_number%25==0:
                from ..ui.loading import checkpoint
                checkpoint(self.units,'Preparing armor values…')
            ident=str(row.get('armor') or '')
            if ident not in self._armor_display_cache:
                node=self.effective('armors',ident)[0] if ident else {};values={}
                resolved_node=presentation(self,'armors',ident)[0] if ident else node
                metrics,bonuses,modifiers=armor_metrics(resolved_node)
                for field in fields:
                    value=(localized_name(self,'armors',ident)[0] if field=='_label' else metrics.get(field) if field.startswith('_') else
                           modifiers[int(path_parts(field)[1])] if field.startswith('damageModifier.') else resolve(self,'armors',ident,field)[0]) if node else MISSING
                    values['_armor.'+field]=('' if value is MISSING else 'null' if value is None else
                        dump(value).rstrip() if isinstance(value,(dict,list)) else '""' if value=='' else value)
                values['_armor_modifiers']=bonuses if node else {}
                self._armor_display_cache[ident]=values
            row.update(self._armor_display_cache[ident])
            for field in fields:
                if not field.startswith('_'):
                    _,kind=resolve(self,'armors',ident,field)
                    key='_armor.'+field
                    unresolved=row.setdefault('_unresolved_default_keys',set())
                    if kind in ('unresolved','required'):unresolved.add(key)
                    else:unresolved.discard(key)
                    from .default_policy import empty
                    hidden=row.setdefault('_hidden_default_keys',set())
                    if kind in ('engine_default','compatibility') and empty(resolve(self,'armors',ident,field)[0]):hidden.add(key)
                    else:hidden.discard(key)
                    if kind=='engine_default':row.setdefault('_engine_default_keys',set()).add(key)
                    elif kind=='compatibility':row.setdefault('_compatibility_fallback_keys',set()).add(key)
                    else:
                        row.setdefault('_engine_default_keys',set()).discard(key)
                        row.setdefault('_compatibility_fallback_keys',set()).discard(key)
            projected=set(tag_fields)|{field for field in self._armor_display_cache[ident] if field.startswith('_armor.tags.')}
            for field in projected:
                section='armors' if field.startswith('_armor.') else 'units'
                owner=ident if section=='armors' else str(row.get('type',''))
                source=self.source(section,owner,field[7:] if section=='armors' else field)
                inherited=row.setdefault('_inherited_keys',set())
                if source and source.ident!=owner:inherited.add(field)
                else:inherited.discard(field)
            for field in tag_fields:
                value=self.value('units',str(row.get('type','')),field)
                row[field]='' if value is MISSING else dump(value).rstrip() if isinstance(value,(dict,list)) else value
            self.units._update_synthetic_stat_scores(row)
            origins=self.effective('armors',ident)[1] if ident else {}
            row['_armor_sources']={field:(origins.get(field) or origins.get(path_parts(field)[0])).path
                for field in fields if origins.get(field) or origins.get(path_parts(field)[0])}

    def _sync_tag_columns(self):
        # Append new keys without resetting row identity or undo column indices.
        owner=self.units
        if not getattr(owner,'_model',None):return
        existing={c.key for c in owner._columns}
        candidates=[c for c in self.columns('units') if c.key.startswith('tags.')]
        candidates += [c for c in self.armor_columns() if c.key.startswith('_armor.tags.')]
        extra=[c for c in candidates if c.key not in existing]
        if not extra:return
        first=len(owner._columns);last=first+len(extra)-1
        models=[m for m in (owner._model,owner._ref_model) if m is not None]
        for model in models:model.beginInsertColumns(QModelIndex(),first,last)
        owner._columns=owner._columns+extra
        for model in models:model._cols=owner._columns
        for model in models:model.endInsertColumns()
        for table in (owner.table,owner.ref_table):
            for col in range(first,last+1):
                table.setColumnHidden(col,True);table.setColumnWidth(col,owner._columns[col].default_width)
        if hasattr(owner,'field_modes'):owner.field_modes.rebind()
        owner._build_columns_menu();owner._build_ref_columns_menu()

    def refresh_armor(self,rows=None):
        if getattr(self.units,'_rebuilding_project_rows',False):return
        fields=getattr(self,'_changed_fields',None)
        if fields is None or any(s in ('units','armors') and (f=='tags' or f.startswith('tags.')) for s,_,f in fields):self._sync_tag_columns()
        owner=self.units
        if not hasattr(owner,'_rows'): return
        affected=self._changed_definitions
        if rows is None:
            armor_ids=None if affected is None else {ident for section,ident in affected if section=='armors'}
            unit_ids=set() if affected is None else {ident for section,ident in affected if section=='units'}
            if armor_ids==set() and not unit_ids:return
            rows=[i for i,row in enumerate(owner._rows) if armor_ids is None or str(row.get('armor') or '') in armor_ids or str(row.get('type') or '') in unit_ids]
        rows=sorted({i for i in rows if 0<=i<len(owner._rows)})
        if not rows:return
        from ..performance import cache_event
        cache_event('armor.dependants',count=len(rows))
        ranges=[]
        for row in rows:
            if ranges and row==ranges[-1][1]+1:ranges[-1]=(ranges[-1][0],row)
            else:ranges.append((row,row))
        self.updating_armor=True
        try:
            from .armor_stats import numeric_value
            keys=[c.key for c in owner._columns if c.key.startswith(('_armor.','stats.','tags.')) or c.key in ('_label','_stats_avg','_stats_weighted')]
            old_values={row_idx:tuple(numeric_value(owner._rows[row_idx],key) for key in keys) for row_idx in rows}
            self.augment_armor(owner._rows[i] for i in rows)
            numeric_changes={key for row_idx in rows for n,key in enumerate(keys)
                             if old_values[row_idx][n]!=numeric_value(owner._rows[row_idx],key)}
            for row_idx in rows:
                for key in list(owner._detail_render_cache):
                    if key[1]==row_idx:owner._detail_render_cache.pop(key,None)
            if owner._detail_source_row in rows:owner._queue_detail_refresh(owner._detail_source_row)
            for model in (owner._model,owner._ref_model):
                if model and model.rowCount() and model.columnCount():
                    cols=[i for i,c in enumerate(model._cols) if c.key.startswith(('_armor.','stats.','tags.')) or c.key in ('_label','_stats_avg','_stats_weighted')]
                    if cols:
                        for first,last in ranges:
                            model.dataChanged.emit(model.index(first,min(cols)),model.index(last,max(cols)),[Qt.DisplayRole,Qt.FontRole,Qt.ToolTipRole])
                        # Invalidate only numeric armor/stat ranges accepted by the
                        # shared heatmap policy, including both footer means.
                        for col in cols:
                            if model._cols[col].key in numeric_changes:model._notify_numeric_gradient_source_changed(col)
        finally: self.updating_armor=False
