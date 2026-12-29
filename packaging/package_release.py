"""Build public ZIPs from an explicit runtime/source allowlist and fresh staging."""
import importlib.metadata as metadata
import json,os,platform,shutil,ssl,stat,subprocess,sys,zipfile
from pathlib import Path
from release_contents import stage_application,archive_source
root=Path(__file__).resolve().parents[1];sys.path.insert(0,str(root))
from app.version import VERSION

def add_notices(folder):
    notices=folder/'LICENSES';notices.mkdir()
    summary=['Bundled dependency notices','==========================']
    for name in ('PySide6','PySide6-Essentials','PySide6-Addons','shiboken6','ruamel.yaml','PyInstaller'):
        d=metadata.distribution(name)
        summary.append(f'{name} {d.version}: {d.metadata.get("License-Expression") or d.metadata.get("License") or "see supplied licence"}')
        for file in d.files or ():
            if 'licen' in str(file).lower() or str(file).lower().endswith(('copying','copying.txt')):
                source=Path(d.locate_file(file))
                if source.is_file():
                    target=notices/name/Path(str(file)).name;target.parent.mkdir(exist_ok=True);shutil.copyfile(source,target)
    required=('attributions.json','qt/qtbase.txt','qt/qtmultimedia.txt','qt/qtsvg.txt','qt/qtimageformats.txt','Mesa.txt','LLVM.txt','OpenSSL.txt','Microsoft-Visual-C++-Runtime.txt','Python.txt','LGPL-3.0-only.txt','GPL-3.0-only.txt')
    for rel in required:assert (root/'packaging/licenses'/rel).is_file(),f'Missing required notice: {rel}'
    for source in (root/'packaging/licenses').rglob('*'):
        if source.is_file():
            target=notices/source.relative_to(root/'packaging/licenses');target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,target)
    summary+=['',f'Python {platform.python_version()}: Python Software Foundation; see LICENSES/Python.txt.',f'Python SSL runtime: {ssl.OPENSSL_VERSION}; see LICENSES/OpenSSL.txt.',
        'Qt LGPLv3 option and third-party copyright/licence texts are supplied locally.',
        'Qt 6.12.0 attribution catalogues include optional platform configurations; only shipped binaries form part of the application.',
        'FFmpeg 9.0.1 attribution and LGPLv2.1-or-later/BSD/ISC/MIT/MPL notices: LICENSES/qt/qtmultimedia.txt.',
        'Software OpenGL fallback: Mesa 11.2.2 (Windows), see LICENSES/Mesa.txt.',
        'The software renderer embeds LLVM 3.6.2; see LICENSES/LLVM.txt.',
        'Microsoft Visual C++ runtime (Windows): see LICENSES/Microsoft-Visual-C++-Runtime.txt.',
        'PyInstaller is used under its application-distribution exception.',
        '', 'Corresponding upstream source:',
        'https://github.com/qt/qtbase/tree/v6.12.0',
        'https://github.com/qt/qtmultimedia/tree/v6.12.0',
        'https://github.com/qt/qtsvg/tree/v6.12.0',
        'https://github.com/qt/qtimageformats/tree/v6.12.0',
        'https://ffmpeg.org/releases/ffmpeg-9.0.1.tar.gz',
        'https://github.com/openssl/openssl',
        'https://archive.mesa3d.org/older-versions/11.x/11.2.2/',
        'https://github.com/llvm/llvm-project/tree/llvmorg-3.6.2/llvm',
        '', 'Qt and the other runtime libraries are dynamically linked and remain replaceable.',
        'These dependency notices do not assign a licence to the editor source.']
    (folder/'THIRD_PARTY.txt').write_text('\n'.join(summary)+'\n',encoding='utf-8')

def main():
    system={'win32':'windows','darwin':'macos','linux':'linux'}[sys.platform]
    arch='arm64' if platform.machine().lower() in ('arm64','aarch64') else 'x64'
    release=root/'release';release.mkdir(exist_ok=True)
    archive=release/f'OpenXcom-Mod-Editor-{VERSION}-{system}-{arch}.zip'
    temporary=archive.with_suffix('.zip.tmp');assert not temporary.exists()
    try:
        with stage_application(root/'dist',sys.platform) as folder:
            for rel in ('README.txt','RELEASE_NOTES.txt'):shutil.copyfile(root/'packaging'/rel,folder/rel)
            add_notices(folder)
            if sys.platform=='darwin':
                subprocess.run(['ditto','-c','-k','--sequesterRsrc','--keepParent',str(folder),str(temporary)],check=True)
            else:
                with zipfile.ZipFile(temporary,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
                    for path in sorted(folder.rglob('*')):
                        relative=Path('OpenXcom Mod Editor')/path.relative_to(folder)
                        if path.is_symlink():
                            info=zipfile.ZipInfo(relative.as_posix());info.create_system=3
                            info.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(info,os.readlink(path))
                        elif path.is_file():z.write(path,relative.as_posix())
        with zipfile.ZipFile(temporary) as z:assert z.testzip() is None
        os.replace(temporary,archive)
    finally:
        if temporary.exists():temporary.unlink()
    source=release/f'OpenXcom-Mod-Editor-{VERSION}-build-source.zip';archive_source(root,source)
    print(json.dumps({'archive':str(archive),'bytes':archive.stat().st_size,'source':str(source),'source_bytes':source.stat().st_size}))

if __name__=='__main__':main()
