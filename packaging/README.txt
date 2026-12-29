OpenXcom Mod Editor - desktop test build
======================================
Extract the complete ZIP before launching. Keep the supporting _internal folder
with the application. Python and separate package installation are not needed.
Windows: open OpenXcom Mod Editor.exe.
macOS: open OpenXcom Mod Editor.app.
Linux: open OpenXcom Mod Editor. Use an extractor that preserves executable
permissions and library symlinks. If an extractor drops the executable bit,
restore it with chmod +x 'OpenXcom Mod Editor'.
Only use the download built for your operating system and processor.

Choose the mod folder through the editor. Original game assets are optional;
Load mod starts in the last successfully used mods directory, or an existing
standard OpenXcom mods location on first use. Otherwise, browse normally.
the existing first-use setup can point to your own EU/TFTD game data or be skipped.
No game/mod files, personal configuration or prepared asset caches are bundled.

User data is separate from the program:
Windows: %LOCALAPPDATA%/OpenXcomModEditor
macOS: ~/Library/Application Support/OpenXcomModEditor
Linux: $XDG_DATA_HOME/OpenXcomModEditor (normally ~/.local/share/OpenXcomModEditor)

Updates are manual. Close the editor, extract the new release into a fresh
program folder, and launch that version. User data remains in the locations above.
Detailed performance logging is off by default; it can be enabled in Tools.
Error and supported crash traces remain available in the user-data logs folder.
Logs stay on your computer. The app has no automatic update checks or uploads.

This first build is unsigned and not notarized. Operating-system launch warnings
may occur. Native OS/architecture testing and release notices determine actual
support; having a build configuration alone does not establish compatibility.
