"""Writable user data and bounded diagnostics for source and bundled launches."""
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
_fault_file = None

def performance_logging_default():
    return not getattr(sys, 'frozen', False)

def data_directory():
    if getattr(sys, 'frozen', False):
        if sys.platform == 'win32':
            base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
        elif sys.platform == 'darwin':
            base = Path.home() / 'Library' / 'Application Support'
        else:
            configured = os.environ.get('XDG_DATA_HOME', '')
            base = Path(configured) if configured and Path(configured).is_absolute() else Path.home() / '.local' / 'share'
        target = base / 'OpenXcomModEditor'
    else:
        target = Path(__file__).resolve().parents[1] / '.ruleset_editor'
    target.mkdir(parents=True, exist_ok=True)
    return target

def configure_diagnostics():
    global _fault_file
    logger = logging.getLogger('qt')
    if any(getattr(h, '_editor_launch_log', False) for h in logger.handlers):
        return
    folder = data_directory() / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(folder / 'startup.log', maxBytes=256*1024,
                                  backupCount=2, encoding='utf-8')
    handler._editor_launch_log = True
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    logger.propagate = False
    errors = logging.getLogger('editor.errors')
    errors.addHandler(handler)
    errors.setLevel(logging.ERROR)
    errors.propagate = False
    # Retain fault traces without enabling profiling or verbose interaction logs.
    import faulthandler,time,threading
    for old in sorted(folder.glob('crash-*.log'),key=lambda p:p.stat().st_mtime)[:-4]:
        try:old.unlink()
        except OSError:pass
    _fault_file = (folder / f'crash-{time.time_ns()}-{os.getpid()}.log').open('a',encoding='utf-8')
    faulthandler.enable(file=_fault_file,all_threads=True)
    def thread_report(args):
        errors.error('Unhandled background-thread exception',exc_info=(args.exc_type,args.exc_value,args.exc_traceback))
    threading.excepthook = thread_report
    previous = sys.excepthook
    def report(kind, value, traceback):
        logger.critical('Unhandled exception', exc_info=(kind, value, traceback))
        previous(kind, value, traceback)
    sys.excepthook = report

def record_error(action, fields):
    """Keep concise failures even when detailed diagnostic tracing is off."""
    useful = {key:str(value)[:8192] for key,value in fields.items()
              if key in ('error','error_type','errors','phase','source_file','status')}
    logging.getLogger('editor.errors').error('%s %s',action,useful)
