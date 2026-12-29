"""Native frozen-bundle checks; this executable is excluded from distributions."""
if __name__=='__main__':
    from multiprocessing import freeze_support
    freeze_support()
    import os,sys,json,tempfile,traceback,threading,faulthandler
    from pathlib import Path
    output=Path(sys.argv[1]);checks=[];result={'status':'FAIL'}
    def check(name,value):
        checks.append({'name':name,'passed':bool(value)})
        assert value,name
    try:
        from app.runtime import data_directory,configure_diagnostics,record_error
        from app.version import VERSION
        from app.io.load_pipeline import load_sources,_format_token
        from app.io.mod_loader import ModInfo
        check('frozen executable',bool(getattr(sys,'frozen',False)))
        check('release cache key without loose sources',len(_format_token())==64 and not (Path(sys._MEIPASS)/'app/io/load_pipeline.py').exists())
        configure_diagnostics()
        check('fault handler active',faulthandler.is_enabled())
        record_error('package_check_failed',{'error':'intentional verification error'})
        check('error log retained','intentional verification error' in (data_directory()/'logs/startup.log').read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td);mod=ModInfo('CHECK','CHECK',folder,0);specs=[]
            for i in range(12):
                path=folder/f'item {i}.rul';path.write_text(f'items:\n  - type: ITEM_{i}\n    weight: {i}\n',encoding='utf-8');specs.append((path,mod))
            for n,mode in enumerate(('use','use','rebuild','off')):
                loaded=load_sources(specs,cache_dir=folder/'cache',workers=2,cache_mode=mode)
                check(f'parallel {mode} {n}',len(loaded)==12 and not loaded.failures and loaded.metrics['workers']==2 and loaded.metrics['fallbacks']==0)
                if n==1:check('warm cache reused',loaded.metrics['hits']==12)
            path=folder/'bad.rul';path.write_text('items: [broken',encoding='utf-8')
            loaded=load_sources(specs+[(path,mod)],workers=2)
            check('malformed source isolated',len(loaded)==12 and len(loaded.failures)==1)
        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QImageReader
        from app.ui.main_window import MainWindow
        app=QApplication([]);window=MainWindow();window.show();app.processEvents()
        check('application version',window.windowTitle()==f'OpenXcom Mod Editor — {VERSION}')
        check('six tabs present',window.tabs.count()==6)
        check('verbose logging defaults off',not window.performance.enabled and not window._performance_toggle.isChecked())
        check('profiling timers inactive',not window.performance.heartbeat.isActive() and not window.performance.readiness.isActive())
        formats={bytes(f).decode() for f in QImageReader.supportedImageFormats()}
        check('image plugins',{'png','gif','jpeg'}<=formats)
        from app.ui.unit_sounds_player import _media_capabilities
        media=_media_capabilities(refresh=True)
        check('multimedia backend',media['query_ok'])
        window.close();window.performance.close()
        check('no verbose log generated',not (data_directory()/'performance/editor-performance.jsonl').exists())
        result.update(status='PASS',version=VERSION,platform=sys.platform,executable=sys.executable,data_directory=str(data_directory()))
    except BaseException:result['error']=traceback.format_exc()
    result['checks']=checks;output.write_text(json.dumps(result,indent=2),encoding='utf-8')
