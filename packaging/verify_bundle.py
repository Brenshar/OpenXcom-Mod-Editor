"""Run the native test-only executable with disposable user data and no dev path."""
import os,subprocess,sys,tempfile,json
from pathlib import Path
root=Path(__file__).resolve().parents[1]
exe=root/'dist/PackageCheck'/('PackageCheck.exe' if sys.platform=='win32' else 'PackageCheck')
env=os.environ.copy()
for key in ('PYTHONPATH','PYTHONHOME','QT_PLUGIN_PATH','QT_QPA_PLATFORM_PLUGIN_PATH'):env.pop(key,None)
with tempfile.TemporaryDirectory(prefix='editor-native-check-') as td:
    env.update(LOCALAPPDATA=td,HOME=td,USERPROFILE=td,XDG_DATA_HOME=str(Path(td)/'data'),QT_QPA_PLATFORM='offscreen')
    report=Path(td)/'report.json'
    # Spawned workers are test-owned; the harness always exits after its checks.
    process=subprocess.Popen([str(exe),str(report)],cwd=td,env=env)
    try:code=process.wait(timeout=60)
    except subprocess.TimeoutExpired:
        process.kill();process.wait();raise
    assert code==0 and report.exists(),'native verification did not complete'
    result=json.loads(report.read_text(encoding='utf-8'))
    (root/'build/native-verification.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    assert result['status']=='PASS',result
    print(json.dumps({'status':result['status'],'checks':len(result['checks']),'platform':result['platform']}))
