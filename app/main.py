import os
import sys

# Keep Qt/libpng ICC-profile warnings out of the command shell.
# This must be set before QApplication is constructed.
os.environ.setdefault("QT_LOGGING_RULES", "qt.gui.imageio.warning=false")

from PySide6.QtCore import QLoggingCategory, qInstallMessageHandler
from PySide6.QtWidgets import QApplication
try:
    import qdarktheme
except ImportError:
    qdarktheme = None
from app.ui.main_window import MainWindow

from app.version import VERSION
APP_PATCH_VERSION = VERSION

_SUPPRESSED_QT_MESSAGE_PARTS = (
    "libpng warning: iCCP: out of place",
    "libpng warning: iCCP: known incorrect sRGB profile",
)


def _qt_message_handler(mode, context, message):
    """Filter noisy third-party image metadata warnings, keep other Qt output."""
    msg = str(message)
    if any(part in msg for part in _SUPPRESSED_QT_MESSAGE_PARTS):
        return

    category = getattr(context, "category", "") or ""
    rendered = f"{category}: {msg}" if category else msg
    if sys.stderr is not None:
        try:
            sys.stderr.write(rendered + "\n")
            return
        except (OSError, ValueError):
            pass
    import logging
    if getattr(mode, 'value', mode) in (0, 4):
        return
    logging.getLogger("qt").warning(rendered)


def main():
    from app.runtime import configure_diagnostics
    configure_diagnostics()
    # QLoggingCategory alone does not catch every imageio warning on all Qt
    # builds, so install a message handler as the authoritative filter.
    QLoggingCategory.setFilterRules("qt.gui.imageio.warning=false")
    qInstallMessageHandler(_qt_message_handler)

    app = QApplication(sys.argv)
    try:
        if qdarktheme is not None:
            qdarktheme.setup_theme("auto")
    except Exception:
        pass
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    from multiprocessing import freeze_support
    freeze_support()
    main()
