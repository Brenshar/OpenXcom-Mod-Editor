"""v1.5.0 low-overhead action timings, GUI stalls and visible preview readiness.

Action timings, bounded edit values/targets and scroll bursts are recorded. File writes and
rotation run on one bounded background queue; logging errors never break edits.
"""
from __future__ import annotations
from collections import defaultdict,deque
from contextlib import contextmanager
from datetime import datetime,timezone
from functools import wraps
from pathlib import Path
from queue import Queue,Empty,Full
from threading import Thread,Event,RLock
from time import perf_counter
from uuid import uuid4
from weakref import ref
import json,os,atexit
from .version import VERSION

PERFORMANCE_PATCH_VERSION='1.30.0'
_monitor=None

def monitor():return _monitor

def cache_event(name,**fields):
    current=monitor()
    if current is None or not current.enabled or current.closed:return
    if __import__('threading').get_ident()!=getattr(current,'_gui_thread',None):return
    probe=getattr(current.window(),'interaction_probe',None)
    if probe is not None:probe.decision(name,**fields)


class _Writer:
    def __init__(self,path,*,max_bytes=4*1024*1024,backups=4):
        self.path=Path(path);self.max_bytes=max_bytes;self.backups=backups
        self.queue=Queue(maxsize=2048);self.error='';self.dropped=0;self.stopping=Event()
        self.thread=Thread(target=self._run,name='editor-performance-log',daemon=True);self.thread.start()
    def put(self,item):
        try:self.queue.put_nowait(item)
        except Full:self.dropped+=1
    def _rotate(self):
        for n in range(self.backups,0,-1):
            source=self.path if n==1 else self.path.with_name(self.path.name+'.'+str(n-1))
            target=self.path.with_name(self.path.name+'.'+str(n))
            if source.exists():os.replace(source,target)
    def _run(self):
        stream=None
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            while not self.stopping.is_set() or not self.queue.empty():
                try:item=self.queue.get(timeout=1.)
                except Empty:
                    if stream:stream.flush()
                    continue
                if item is None:
                    self.queue.task_done();break
                try:
                    line=json.dumps(item,ensure_ascii=False,separators=(',',':'))+'\n'
                    if stream is None:stream=self.path.open('a',encoding='utf-8')
                    if stream.tell()+len(line.encode('utf-8'))>self.max_bytes:
                        stream.close();stream=None;self._rotate();stream=self.path.open('a',encoding='utf-8')
                    stream.write(line)
                finally:self.queue.task_done()
        except Exception as exc:self.error=str(exc)
        finally:
            if stream:stream.close()
    def close(self):
        # A bounded queue never makes the GUI wait for disk writes.
        self.stopping.set()
        self.put(None)

class PerformanceMonitor:
    def __init__(self,path,window=None,*,enabled=True):
        from PySide6.QtCore import QTimer,QObject,QEvent
        from PySide6.QtWidgets import QApplication,QDialog,QProgressDialog,QMessageBox
        self.path=Path(path);self.window=ref(window) if window else lambda:None
        self.session=uuid4().hex;self.enabled=bool(enabled);self.closed=False;self.writer=_Writer(path)
        self.started=perf_counter();self.wait_seconds=0.;self._wait_depth=0;self._wait_started=None
        self.stats=defaultdict(lambda:[0,0.,0.]);self._stats_lock=RLock();self._serial=0;self._interaction={};self._panels={}
        self._inactive=False;self._reset_beat=False;self._busy_intervals=deque(maxlen=16)
        self._last_beat=perf_counter();self.heartbeat=QTimer(window);self.heartbeat.setInterval(100)
        self.heartbeat.timeout.connect(self._beat)
        if self.enabled:self.heartbeat.start()
        self.readiness=QTimer(window);self.readiness.setInterval(16);self.readiness.timeout.connect(self._check_panels)
        owner=self
        class ModalWaitFilter(QObject):
            def __init__(self):super().__init__(window);self.dialogs=set()
            def ended(self,token):
                if token in self.dialogs:self.dialogs.discard(token);owner._leave_wait()
            def eventFilter(self,watched,event):
                if not owner.enabled:return False
                if event.type()==QEvent.ApplicationStateChange:
                    from PySide6.QtCore import Qt
                    owner._inactive=QApplication.applicationState()!=Qt.ApplicationActive
                    owner._reset_beat=True
                if isinstance(watched,QDialog) and not isinstance(watched,QProgressDialog):
                    from shiboken6 import getCppPointer
                    token=getCppPointer(watched)[0]
                    if event.type()==QEvent.Show and watched.isModal() and token not in self.dialogs:
                        self.dialogs.add(token);owner._enter_wait()
                        if isinstance(watched,QMessageBox):
                            owner.record('dialog_message',title=watched.windowTitle(),message=watched.text()[:8192],
                                         icon=watched.icon().value,**owner.context(owner.window()))
                        watched.destroyed.connect(lambda _=None,t=token:self.ended(t))
                    elif event.type() in (QEvent.Hide,QEvent.Close) and token in self.dialogs:
                        self.ended(token)
                return False
        self.modal_filter=ModalWaitFilter();QApplication.instance().installEventFilter(self.modal_filter)
        import platform
        from PySide6.QtCore import qVersion,QThread
        self._gui_thread=__import__('threading').get_ident()
        self.record('session_start',python=__import__('sys').version.split()[0],qt=qVersion(),os=platform.platform(),
            cpu=platform.processor(),logical_cpus=os.cpu_count(),screen=QApplication.primaryScreen().size().toTuple() if QApplication.primaryScreen() else None)
        try:
            if os.name=='nt':
                import ctypes
                class MemoryStatus(ctypes.Structure):
                    _fields_=[('length',ctypes.c_ulong),('load',ctypes.c_ulong)]+[(n,ctypes.c_ulonglong) for n in ('total','available','page_total','page_available','virtual_total','virtual_available','extended')]
                memory=MemoryStatus();memory.length=ctypes.sizeof(memory)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):self.record('session_hardware',physical_memory_bytes=memory.total)
        except Exception:pass
    def record(self,action,**fields):
        if fields.get('status') in ('error','failed') or action.endswith('_failed'):
            from .runtime import record_error
            record_error(action,fields)
        if not self.enabled or self.closed:return
        if 'interaction_id' not in fields and __import__('threading').get_ident()==getattr(self,'_gui_thread',None):
            latest=getattr(self,'_latest_inputs',{}).get(fields.get('tab',''))
            if latest and perf_counter()-latest[1]<10:fields['interaction_id']=latest[0]
        duration=fields.get('duration_ms')
        if duration is not None:
            with self._stats_lock:
                stat=self.stats[(fields.get('tab',''),action)];stat[0]+=1;stat[1]+=duration;stat[2]=max(stat[2],duration)
        self.writer.put({'timestamp':datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
            'version':VERSION,'session':self.session,'action':action,
            'dropped_records':self.writer.dropped,**fields})
    def context(self,obj=None):
        if __import__('threading').get_ident()!=getattr(self,'_gui_thread',__import__('threading').get_ident()):return {'tab':'background'}
        context={};page=obj if obj is not None else self.window()
        try:
            if hasattr(page,'view'):page=page.view
            if hasattr(page,'sourceModel') and callable(getattr(page,'parent',None)):page=page.parent()
            if hasattr(page,'_domain_session'):page=page._domain_session.units
            if hasattr(page,'units_view') and hasattr(page,'tabs'):page=page.tabs.currentWidget()
            while page is not None and not hasattr(page,'table'):
                parent=getattr(page,'parentWidget',None)
                if not callable(parent):break
                page=parent()
            if page is None:return context
            context['tab']=str(getattr(page,'section','units'))
            if callable(getattr(page,'current',None)):
                current=page.current()
                if current:context.update(entry_id=str(current[0]),field=str(current[1]))
            elif hasattr(page,'table'):
                index=page.table.currentIndex();model=page.table.model()
                if index.isValid():
                    source=model.mapToSource(index) if hasattr(model,'mapToSource') else index
                    source_model=model.sourceModel() if hasattr(model,'sourceModel') else model
                    row=source_model._rows[source.row()]
                    context.update(entry_id=str(row.get('type',row.get('id',''))),field=source_model._cols[source.column()].key)
        except (AttributeError,RuntimeError,IndexError,TypeError):pass
        return context
    def _wait_clock(self):
        return self.wait_seconds+(perf_counter()-self._wait_started if self._wait_started is not None else 0.)
    @contextmanager
    def span(self,action,**fields):
        if not self.enabled or self.closed:yield;return
        start=perf_counter();wait_start=self._wait_clock();initial_wait_depth=self._wait_depth;self._serial+=1;action_id=self._serial
        status='ok'
        if action in ('selection','edit','undo','redo','tab_switch','filter','armor_selection','layer_selection'):
            self._interaction[fields.get('tab','')]=(start,action_id,fields.get('entry_id',''),None)
        try:yield action_id
        except BaseException as exc:
            status='error';fields['error_type']=type(exc).__name__;fields['error']=str(exc)[:8192]
            raise
        finally:
            interaction=self._interaction.get(fields.get('tab',''))
            if interaction and interaction[1]==action_id:self._interaction[fields.get('tab','')]=(*interaction[:3],perf_counter())
            wall=perf_counter()-start;waiting=0. if initial_wait_depth else min(wall,max(0.,self._wait_clock()-wait_start));active=max(0.,wall-waiting)
            if active>.25:self._busy_intervals.append((start,perf_counter(),action,fields.get('tab','')))
            if __import__('threading').get_ident()==self._gui_thread:
                probe=getattr(self.window(),'interaction_probe',None)
                if probe is not None:probe.phase(action,active*1000)
            self.record(action,action_id=action_id,duration_ms=round(active*1000,3),wall_ms=round(wall*1000,3),
                dialog_wait_ms=round(waiting*1000,3),status=status,**fields)
    @contextmanager
    def dialog_wait(self):
        self._enter_wait()
        try:yield
        finally:self._leave_wait()
    def _enter_wait(self):
        if self._wait_depth==0:self._wait_started=perf_counter()
        self._wait_depth+=1
    def _leave_wait(self):
        if self._wait_depth<=0:return
        self._wait_depth-=1
        if self._wait_depth==0:
            duration=perf_counter()-self._wait_started;self._wait_started=None;self.wait_seconds+=duration
            self.record('dialog_wait',duration_ms=round(duration*1000,3))
    def set_enabled(self,enabled):
        if not enabled:self.record('logging_disabled')
        self.enabled=bool(enabled);self._last_beat=perf_counter()
        if enabled:self.heartbeat.start();self.record('logging_enabled')
        else:
            self.heartbeat.stop();self.readiness.stop();self._panels.clear()
            probe=getattr(self.window(),'interaction_probe',None)
            if probe is not None:probe.pending.clear()
    def _beat(self):
        now=perf_counter();gap=now-self._last_beat;self._last_beat=now
        measured=next((action for start,end,action,tab in reversed(self._busy_intervals) if end>=now-gap and end-start>=gap*.5),None)
        if gap>.25 and measured:
            self.record('gui_stall',gap_ms=round(gap*1000,3),duration_ms=round((gap-.1)*1000,3),blocking_action=measured,**self.context(self.window()))
        elif gap>30 or self._inactive or self._reset_beat:
            if gap>.25:self.record('inactive_or_suspend_gap',gap_ms=round(gap*1000,3),suspected=True,inactive=self._inactive,**self.context(self.window()))
        elif gap>.25 and not self._wait_depth:
            self.record('gui_stall',gap_ms=round(gap*1000,3),duration_ms=round((gap-.1)*1000,3),**self.context(self.window()))
        self._reset_beat=False
    def watch_panel(self,panel,*,started=None,action_id=None):
        if not self.enabled or self.closed:return
        context=self.context(getattr(panel,'view',panel));entry=getattr(panel,'ident',None)
        if entry is None:entry=str((getattr(panel,'_current_row',None) or {}).get('type',''))
        if entry:context['entry_id']=entry
        now=perf_counter();interaction=self._interaction.get(context.get('tab',''))
        start=started if started is not None else now
        if (interaction and interaction[2]==context.get('entry_id')
                and (len(interaction)<4 or interaction[3] is None or now-interaction[3]<.5)):
            start=min(start,interaction[0]);action_id=interaction[1]
        prepared=now
        self._panels[id(panel)]=(ref(panel),start,action_id,context,prepared)
        self.readiness.start()
    def _check_panels(self):
        from shiboken6 import isValid
        for key,(weak,start,action_id,context,prepared) in list(self._panels.items()):
            panel=weak()
            if panel is None or not isValid(panel) or not panel.isVisible():self._panels.pop(key,None);continue
            cards=getattr(panel,'_cards',None)
            if cards is None:cards=[card for _,card in getattr(panel,'_visible_cards',())]+list(getattr(panel,'_codex_cards',()))
            visible=[c for c in cards if isValid(c) and c.isVisible() and not c.visibleRegion().isEmpty()]
            pending=[c for c in visible if getattr(c,'_last_preview',None) and (c._last_preview.path or c._last_preview.image_paths) and not getattr(c,'_ready',False)]
            if pending:continue
            self.record('preview_ready',action_id=action_id,duration_ms=round((perf_counter()-start)*1000,3),
                preparation_ms=round((prepared-start)*1000,3),post_preparation_ms=round((perf_counter()-prepared)*1000,3),visible_cards=len(visible),unavailable_cards=sum(c._image.pixmap() is None or c._image.pixmap().isNull() for c in visible),**context)
            interaction=self._interaction.get(context.get('tab',''))
            if interaction and interaction[1]==action_id:self._interaction.pop(context.get('tab',''),None)
            self._panels.pop(key,None)
        if not self._panels:self.readiness.stop()
    def summary(self):
        with self._stats_lock:stats=[(key,list(value)) for key,value in self.stats.items()]
        rows=[{'tab':tab,'action':name,'count':n,'total_ms':round(total,3),'max_ms':round(maximum,3),
            'mean_ms':round(total/n,3)} for (tab,name),(n,total,maximum) in stats if n]
        return sorted(rows,key=lambda row:row['max_ms'],reverse=True)
    def write_summary(self):
        self.record('session_summary',actions=self.summary(),dropped_records=self.writer.dropped,writer_error=self.writer.error)
    def close(self):
        if self.closed:return
        self.write_summary();self.record('session_end',wall_ms=round((perf_counter()-self.started)*1000,3))
        self.closed=True
        try:self.heartbeat.stop();self.readiness.stop()
        except RuntimeError:pass
        try:
            from PySide6.QtWidgets import QApplication
            app=QApplication.instance()
            if app:app.removeEventFilter(self.modal_filter)
        except RuntimeError:pass
        self._panels.clear();self.writer.close()
        # Closing the application is a deliberate flush point. Never wait
        # indefinitely if a storage device is unavailable.
        self.writer.thread.join(timeout=.25)

def install(path,window,*,enabled=True):
    global _monitor
    if _monitor is not None:_monitor.close()
    _monitor=PerformanceMonitor(path,window,enabled=enabled);atexit.register(_monitor.close)
    return _monitor

@contextmanager
def phase(name,**fields):
    current=monitor()
    if current is None:yield
    else:
        with current.span(name,**(current.context()|fields)):yield

@contextmanager
def dialog_wait():
    current=monitor()
    if current is None:yield
    else:
        with current.dialog_wait():yield

def timed_action(name,*,ready=False):
    def decorate(fn):
        @wraps(fn)
        def measured(self,*args,**kwargs):
            current=monitor()
            if current is None or not current.enabled or current.closed:return fn(self,*args,**kwargs)
            context=current.context(self)
            if name=='edit' and fn.__name__=='change' and len(args)>=3:
                context.update(tab=str(args[0]),entry_id=str(args[1]),field=str(args[2]))
            elif name=='edit' and fn.__name__=='_apply_value' and len(args)>=2:
                row,col=args[:2]
                if 0<=row<len(self._rows) and 0<=col<len(self._cols):
                    context.update(tab='units',entry_id=str(self._rows[row].get('type','')),field=self._cols[col].key)
            if name in ('undo','redo') and hasattr(self,'window'):
                context=current.context(self.window())
            if name=='source_open' and hasattr(self,'path') and hasattr(self,'start_line'):
                context.update(source_file=str(self.path),source_line=int(self.start_line)+1)
            if name=='sort' and args:
                context['sort_column']=int(args[0])
                model=self.sourceModel() if hasattr(self,'sourceModel') else None
                if model is not None and 0<=int(args[0])<len(getattr(model,'_cols',())):context['sort_field']=model._cols[int(args[0])].key
            if name=='reference_and_scores' and len(args)>1:
                context.update(affected_rows=len(args[0]),changed_fields=sorted(args[1]))
            if name in ('edit','edit_bulk','edit_commit'):
                window=current.window();probe=getattr(window,'interaction_probe',None)
                if probe is not None and window.tabs.currentWidget() is not None:probe.commit(window.tabs.currentWidget().table)
            started=perf_counter()
            with current.span(name,**context) as action_id:result=fn(self,*args,**kwargs)
            if ready:current.watch_panel(self,started=started,action_id=action_id)
            return result
        return measured
    return decorate
