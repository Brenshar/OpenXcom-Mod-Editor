Native desktop direct-launch distribution
=========================================
Build with native 64-bit Python 3.12 in a fresh virtual environment on each
target OS. Install packaging/requirements.txt, then run packaging/build_app.py.
Windows output: dist/OpenXcom Mod Editor/OpenXcom Mod Editor.exe and _internal/.
Linux output: dist/OpenXcom Mod Editor/OpenXcom Mod Editor and _internal/.
macOS output: dist/OpenXcom Mod Editor.app.
Keep the complete native bundle together. A Windows build does not establish
macOS/Linux support. Architecture selection, native testing and distribution
archives must be verified separately on the corresponding build hosts.
Collect the licences of the exact bundled runtime dependencies for release.
Run packaging/verify_bundle.py, packaging/package_release.py and then
packaging/audit_release.py. Public app/source archives exclude internal backlog,
project instructions, developer patch logs and the formatting-debug helper.
The distribution uses public RELEASE_NOTES.txt instead of internal PATCH_LOG.txt.
No installer, Python installation on the recipient's machine, updater,
network update checking or extra launcher window is required.

The frozen app stores settings, recovery, backups, logs and disposable caches
in %LOCALAPPDATA%/OpenXcomModEditor. Replacing the program folder preserves
that data. Original game-folder choices retain their existing per-user settings.
macOS user data: ~/Library/Application Support/OpenXcomModEditor.
Linux user data: $XDG_DATA_HOME/OpenXcomModEditor or
~/.local/share/OpenXcomModEditor when XDG_DATA_HOME is not an absolute path.
Source/development runs retain their existing .ruleset_editor data directory.
Never include local settings, game/mod assets, logs, caches or backups in a ZIP.
Public-release licence/branding/signing decisions are separate from this build.
Detailed performance/interaction logging is off by default in frozen builds;
the existing Tools option can enable it. Concise failures, Python exceptions
and supported fatal fault traces remain recorded locally in the logs folder.
