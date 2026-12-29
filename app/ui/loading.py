"""v1.22.0 modal loading progress with cancellable source preparation."""
from concurrent.futures import CancelledError
from threading import Event
from time import perf_counter
from PySide6.QtCore import QThread,Signal,QEventLoop,Qt
from PySide6.QtWidgets import QProgressDialog,QApplication

LOADING_PATCH_VERSION='1.24.0'


class _Worker(QThread):
    progress=Signal(int,int,str)
    def __init__(self,fn,event,parent):
        super().__init__(parent);self.fn=fn;self.cancel_event=event;self.result=None;self.error=None
    def run(self):
        try:self.result=self.fn(self.progress.emit,self.cancel_event.is_set)
        except BaseException as exc:self.error=exc


class LoadingProgress(QProgressDialog):
    def __init__(self,owner):
        super().__init__('Finding source files…','Cancel',0,100,owner.window())
        self.setWindowTitle('Loading mod');self.setWindowModality(Qt.ApplicationModal)
        self.setMinimumWidth(440);self.setMinimumDuration(0)
        self.setAutoClose(False);self.setAutoReset(False)
        self.cancel_event=Event();self.last_update=0.;self.cancellable=True
        self.canceled.connect(self._cancel)
        self.show()
    def _cancel(self):
        if self.cancellable:
            self.cancel_event.set();self.setLabelText('Cancelling loading…');self.setCancelButton(None)
            # QProgressDialog hides itself on cancel. Keep the application modal
            # until this load's workers have exited and the old project is safe.
            self.show()
    def reject(self):
        if self.cancellable:self._cancel()
    def closeEvent(self,event):
        event.ignore()
        if self.cancellable:self._cancel()
    def update_stage(self,label,done=0,total=0):
        if self.cancel_event.is_set():return
        self.setLabelText(label+(f'\n{done} / {total}' if total else ''))
        self.setRange(0,total or 0);self.setValue(done)
    def commit(self):
        self.cancellable=False;self.setCancelButton(None)
        self.update_stage('Preparing project…')
        QApplication.processEvents()
    def work(self,fn):
        worker=_Worker(fn,self.cancel_event,self);loop=QEventLoop(self)
        worker.progress.connect(lambda n,total,name:self.update_stage('Loading '+name,n,total))
        worker.finished.connect(loop.quit)
        worker.start();loop.exec();worker.wait()
        result,error=worker.result,worker.error;worker.deleteLater();loop.deleteLater()
        if error is not None:raise error
        if self.cancellable and self.cancel_event.is_set():raise CancelledError('Mod loading cancelled')
        return result
    def finish(self):
        self.hide();self.deleteLater()


def checkpoint(owner,label,done=0,total=0):
    dialog=getattr(owner,'_loading_progress',None)
    if dialog is not None and perf_counter()-dialog.last_update>.06:
        dialog.last_update=perf_counter()
        dialog.update_stage(label,done,total)
        QApplication.processEvents()


def prepare_sources(owner,mods):
    from ..io.mod_loader import collect_rules
    from ..io.load_pipeline import load_sources
    from .loading_options import preferences
    cache_mode,workers=preferences(owner)
    cache=owner._app_data_dir()/'parsed-sources' if cache_mode!='off' else None
    def work(progress,cancelled):
        start=perf_counter();specs=collect_rules(mods);discovery=(perf_counter()-start)*1000
        progress(0,len(specs),'source files…')
        files=load_sources(specs,cache_dir=cache,cache_mode=cache_mode,workers=None if workers=="auto" else workers,progress=progress,cancelled=cancelled)
        return files,sum(len(lf.raw_text.encode('utf-8')) for lf in files),discovery
    files,size,discovery=owner._loading_progress.work(work)
    from ..performance import monitor
    timing=monitor()
    if timing:
        timing.record('load.collect_rules',duration_ms=round(discovery,3),tab='project')
        timing.record('load.parse_yaml',duration_ms=round(files.metrics['wall_ms'],3),tab='project')
        timing.record('load.source_cache',**files.metrics,tab='project')
        for path,error in files.failures:timing.record('load_file_failed',source_file=path,error=error)
    return files,size
