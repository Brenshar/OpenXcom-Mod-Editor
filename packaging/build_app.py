"""Build a native desktop bundle from an isolated pinned Python environment."""
from pathlib import Path
import os,platform,subprocess,sys
root = Path(__file__).resolve().parents[1]
if sys.platform not in ('win32','darwin','linux') or platform.architecture()[0] != '64bit':
    raise SystemExit('Build on a supported 64-bit target OS with native Python.')
arch='arm64' if platform.machine().lower() in ('arm64','aarch64') else 'x64'
if os.environ.get('EDITOR_TARGET_ARCH',arch)!=arch:
    raise SystemExit('Python/runner architecture does not match the requested target.')
env=os.environ.copy();env['EDITOR_BUILD_CHECK']='1'
subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm',
    '--distpath', str(root / 'dist'), '--workpath', str(root / 'build'),
    str(root / 'packaging/app.spec')], cwd=root, env=env,check=True)
