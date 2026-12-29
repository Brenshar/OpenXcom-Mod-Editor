from __future__ import annotations
from ..performance import timed_action, phase

from collections import OrderedDict
from .image_service import BudgetCache, IMAGE_BUDGET
from pathlib import Path
from typing import Any, Mapping
import html
import re

from PySide6.QtCore import Qt, QLoggingCategory, QUrl, QTimer, QRect, Signal, QObject, QEvent
from PySide6.QtGui import QImage, QPainter, QPixmap, QDesktopServices, QColor, QPen, QFont, QTextOption, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QTextEdit,
    QToolTip,
    QPushButton,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QDialog,
    QApplication,
)

# Suppress noisy libpng/Qt warnings from mod PNG metadata.
# The images generally load; the warning is usually an invalid/out-of-place ICC chunk.
QLoggingCategory.setFilterRules("qt.gui.imageio.warning=false")

UNIT_COSMETICS_PANEL_PATCH_VERSION = '1.30.0'

# Shared visual-card target sizes.  UFOpedia art is usually a full
# 320x200 game canvas, like inventory/codex pages in-game.  Do not force it
# through the tall inventory card shape: render the full canvas and overlay
# text on the displayed image's right half.
INVENTORY_PREVIEW_SIZE = (240, 300)
UFOPEDIA_PREVIEW_SIZE = (320, 200)

from ..model.cosmetics_index import (
    COSMETICS_PATCH_VERSION,
    CosmeticPreviewImage,
    CosmeticsIndex,
    current_cosmetics_language,
    cosmetics_previews_for_row,
    cosmetics_report_data_for_row,
    CosmeticsReport,
)
from ..io.yaml_io import ROUNDTRIP_PATCH_VERSION
from .provenance_legend import (
    LegendSource, PROVENANCE_COLOR_HEXES, grouped_legend_html,
    open_legend_source_link, SourceHunk, source_hunk_href,
    source_hunk_tooltip_from_href, open_source_hunk_link,
)
from .details_source_palette import allocate_details_source_colors
from .unit_sounds_player import UnitSoundsPlayer


# Visual Details has its own 25-colour source palette.  The first source now
# uses provenance palette colour 1; the former special main-source green is
# retained as the final colour. Shared YAML/AlienRaces allocation is intentionally
# untouched.
DETAILS_SOURCE_COLOR_HEXES: tuple[str, ...] = (
    *PROVENANCE_COLOR_HEXES,
    "#64dc64",
)
DETAILS_VANILLA_COLOR = DETAILS_SOURCE_COLOR_HEXES[-1]


def _tsv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return " ".join(text.replace("\t", " ").replace("\r", " ").replace("\n", " ").split())


def _size_text(size) -> str:
    try:
        return f"{size.width()}x{size.height()}"
    except Exception:
        return ""


def _rect_text(rect) -> str:
    try:
        return f"{rect.x()},{rect.y()},{rect.width()}x{rect.height()}"
    except Exception:
        return ""


def _wrap_label_text(text: str, *, max_chars: int = 96) -> str:
    """Keep labels narrow: add soft break points and cap diagnostic chatter."""
    text = " ".join((text or "").replace("\t", " ").replace("\r", " ").replace("\n", " ").split())
    if not text:
        return ""
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    # Long OpenXcom ids do not contain spaces, so give QLabel break points
    # without changing the visible text.
    for ch in ("_", "/", "\\", "[", "]", ":", "-"):
        text = text.replace(ch, ch + "\u200b")
    return text


def _short_preview_title(title: str) -> str:
    title = " ".join((title or "").split())
    aliases = {
        "Standing front": "Battlescape",
        "Standing south": "Battlescape",
        "Corpse item / BIGOB": "Bigob",
        "Flooritem": "Bigob",
        "Battlefield corpse / FLOOROB": "Floorob",
        "Sheet": "Spritesheet",
        "Battlescape sheet": "Spritesheet",
        "Gibs death animation": "Gibs death",
    }
    return aliases.get(title, title)


def _preview_visual_state(preview: CosmeticPreviewImage | None, *, fallback: str = "UNAVAILABLE") -> str:
    if preview is None:
        return fallback
    state = getattr(preview, "visual_state", "") or ""
    if state:
        return state
    if getattr(preview, "path", None) or getattr(preview, "image_paths", ()):
        return "IMAGE"
    msg = (getattr(preview, "message", "") or "").strip().lower()
    if msg in {"unavailable", "no source data"}:
        return "UNAVAILABLE"
    if msg in {"error", "unresolved metadata", "missing file"}:
        return "ERROR"
    return "METADATA"


def _is_unavailable(preview: CosmeticPreviewImage | None) -> bool:
    return _preview_visual_state(preview) == "UNAVAILABLE" and not getattr(preview, "path", None) and not getattr(preview, "image_paths", ())


def _has_direct_image(preview: CosmeticPreviewImage | None) -> bool:
    return bool(preview is not None and (getattr(preview, "path", None) or getattr(preview, "image_paths", ())))


def _is_spritesheet_preview(preview: CosmeticPreviewImage | None) -> bool:
    if preview is None:
        return False
    slot = str(getattr(preview, "slot", "") or "").lower()
    group = str(getattr(preview, "layout_group", "") or "").lower()
    title = str(getattr(preview, "title", "") or "").lower()
    return slot == "battlescape_sheet" or group == "sheet" or "spritesheet" in title


def _is_codex_preview(preview: CosmeticPreviewImage | None) -> bool:
    if preview is None:
        return False
    return str(getattr(preview, "layout_group", "") or "").lower() == "codex"


def _preview_base_display_scale(preview: CosmeticPreviewImage | None) -> float:
    """Base display scale before the panel zoom multiplier is applied.

    Spritesheets zoom from native 1x.  Inventory, Bigob/Floorob, Death/Gibs,
    Spawn, and item/weapon previews default to 1x.  Battlescape defaults to
    1.5x and projectiles to 2x; the header zoom scales everything from there.
    """
    if preview is None or _is_spritesheet_preview(preview):
        return 1.0
    slot = str(getattr(preview, "slot", "") or "").lower()
    if slot == "effect_bulletsprite":
        return 2.0
    group = str(getattr(preview, "layout_group", "") or "").lower()
    if group == "codex":
        return 1.0
    if slot == "standing":
        return 1.5
    if (slot == "inventory" or slot in {"corpse_bigob", "gib_bigob", "floor_object", "death_animation", "gib_death", "spawn_unit"}
            or slot == "melee_weapon" or slot.startswith("weapon_col_")
            or group in {"weapon", "sheet"}):
        return 1.0
    return 1.0


def _preview_display_scale(preview: CosmeticPreviewImage | None, ui_zoom: float = 1.0) -> float:
    if preview is None:
        return 1.0
    group = str(getattr(preview, "layout_group", "") or "").lower()
    if group == "codex":
        # UFOpedia art should scale with the same panel zoom as other visual
        # cards.  Only the overlaid article text stays at normal UI font size.
        pass
    try:
        z = float(ui_zoom)
    except Exception:
        z = 1.0
    return max(0.05, _preview_base_display_scale(preview) * z)


_RAW_IMAGE_CACHE_LIMIT = 256
_COMPOSITE_IMAGE_CACHE_LIMIT = 256
_RENDERED_PIXMAP_CACHE_LIMIT = 128

_RAW_IMAGE_CACHE = BudgetCache('raw')
_COMPOSITE_IMAGE_CACHE = BudgetCache('composite')
# Final cropped/transparency/scaled pixmaps.  QPixmap work must stay on the GUI
# thread; this cache is populated and consumed only by preview-card rendering.
_RENDERED_PIXMAP_CACHE: OrderedDict[
    tuple[Any, ...], tuple[QPixmap, QPixmap, dict[str, Any]]
] = BudgetCache('rendered')


def _cache_key(path: str | None) -> tuple[str, int, int] | None:
    if not path:
        return None
    try:
        p = Path(str(path)).resolve()
        st = p.stat()
        return (str(p), int(st.st_size), int(getattr(st, 'st_mtime_ns', int(st.st_mtime*1_000_000_000))), __import__('app.model.asset_revisions',fromlist=['revision']).revision(p))
    except Exception:
        return (str(path), -1, -1)


def _preview_render_cache_key(preview: CosmeticPreviewImage, ui_zoom: float,
                              base_image_size: tuple[int, int]) -> tuple[Any, ...]:
    paths = []
    if getattr(preview, "path", None):
        paths.append(_cache_key(preview.path))
    for path in tuple(getattr(preview, "image_paths", ()) or ()):
        paths.append(_cache_key(path))
    return (
        preview,
        round(float(ui_zoom or 1.0), 4),
        tuple(int(v) for v in base_image_size),
        tuple(paths),
    )


def _cache_rendered_pixmaps(key: tuple[Any, ...], popup: QPixmap,
                            shown: QPixmap, meta: dict[str, Any]) -> None:
    _RENDERED_PIXMAP_CACHE[key] = (
        QPixmap(popup), QPixmap(shown), dict(meta),
    )
    _RENDERED_PIXMAP_CACHE.move_to_end(key)
    while len(_RENDERED_PIXMAP_CACHE) > _RENDERED_PIXMAP_CACHE_LIMIT:
        _RENDERED_PIXMAP_CACHE.popitem(last=False)


def _cache_put_image(cache: OrderedDict, key: tuple[Any, ...], img: QImage,
                     *, limit: int) -> None:
    # Keep row switching fast without allowing unbounded growth when browsing
    # through large mods. QImage is implicitly shared, so storing copies is cheap
    # until modified. LRU eviction preserves recently viewed units instead of
    # discarding the complete cache at the capacity boundary.
    cache[key] = QImage(img)
    cache.move_to_end(key)
    while len(cache) > int(limit):
        cache.popitem(last=False)


def _cache_get_image(cache: OrderedDict, key: tuple[Any, ...]) -> QImage | None:
    cached = cache.get(key)
    if cached is None:
        return None
    cache.move_to_end(key)
    return QImage(cached)


def _apply_openxcom_green_transparency(img: QImage) -> QImage:
    """Convert OpenXcom green RGB 00ff00 to transparent.

    v43 callers deliberately restrict this to battlescape previews, 2x2
    FLOOROB composites, and spawn previews.  Inventory, spritesheets, BIGOB,
    single FLOOROB, weapons/items, and death/gib strips stay raw.
    """
    if img.isNull():
        return img
    out = img.convertToFormat(QImage.Format.Format_ARGB32)
    green = 0x0000FF00
    for y in range(out.height()):
        for x in range(out.width()):
            px = int(out.pixel(x, y))
            if (px & 0x00FFFFFF) == green:
                out.setPixel(x, y, 0)
    return out


def _apply_magenta_transparency(img: QImage) -> QImage:
    if img.isNull():return img
    # Qt multiplies the mask with existing alpha; other pinks remain intact.
    table=img.colorTable()
    if table:img.setColorTable([c & 0x00ffffff if c & 0x00ffffff==0xff00ff else c for c in table])
    else:
        img=img.convertToFormat(QImage.Format_ARGB32)
        mask=img.convertToFormat(QImage.Format_RGB32).createMaskFromColor(0xffff00ff,Qt.MaskOutColor)
        img.setAlphaChannel(mask)
    return img


def _load_raw_image(path: str | None) -> QImage:
    key = _cache_key(path)
    if key is None:
        return QImage()
    cached = _cache_get_image(_RAW_IMAGE_CACHE, key)
    if cached is not None:
        return cached
    img = _apply_magenta_transparency(QImage(str(path)))
    if not img.isNull():
        _cache_put_image(
            _RAW_IMAGE_CACHE, key, img, limit=_RAW_IMAGE_CACHE_LIMIT,
        )
    return img


def _crop_floorob_piece(img: QImage) -> QImage:
    """Return one 32x40 FLOOROB tile with 00ff00 already transparent."""
    if img.isNull():
        return QImage()
    tile = img.copy(0, 0, min(32, img.width()), min(40, img.height()))
    return _apply_openxcom_green_transparency(tile)


def _compose_2x2_floorob(images: list[QImage]) -> QImage:
    """Compose four corpseBattle FLOOROB pieces into one 64x56 tile.

    corpseBattle raw order is raw[0], raw[1], raw[2], raw[3].
    User-confirmed placement for this editor preview is:
      raw[0] top    at (16, 0)
      raw[1] right  at (32, 8)
      raw[2] left   at (0, 8)
      raw[3] bottom at (16, 14)

    Each source image is cropped to one 32x40 tile and converted from
    00ff00-green to transparent before compositing.
    """
    valid = [_crop_floorob_piece(img) for img in images if not img.isNull()]
    if not valid:
        return QImage()
    out = QImage(64, 56, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    offsets = ((16, 0), (32, 8), (0, 8), (16, 14))
    ordered = valid[:4]

    painter = QPainter(out)
    try:
        for img, (x, y) in zip(ordered, offsets):
            painter.drawImage(x, y, img)
    finally:
        painter.end()
    return out

def _crop_tile(sheet: QImage, tile_index: int, tile_w: int = 32, tile_h: int = 40, *, green_to_transparent: bool = False) -> QImage:
    if sheet.isNull():
        return QImage()
    tiles_per_row = max(1, sheet.width() // tile_w)
    sx = (int(tile_index) % tiles_per_row) * tile_w
    sy = (int(tile_index) // tiles_per_row) * tile_h
    if sx >= sheet.width() or sy >= sheet.height():
        return QImage()
    tile = sheet.copy(sx, sy, min(tile_w, sheet.width() - sx), min(tile_h, sheet.height() - sy))
    if green_to_transparent:
        tile = _apply_openxcom_green_transparency(tile)
    return tile


def _compose_drawing_routine_2x2_front(sheet: QImage, parts: tuple[int, ...], *, green_to_transparent: bool = False) -> QImage:
    """Compose a 2x2 front frame plus optional top-position overlays.

    The first four parts use [top, right, left, bottom] offsets. Any additional
    parts (DR11's turret frame #260) are drawn last at the top tile position.
    """
    if sheet.isNull() or len(parts) < 4:
        return QImage()
    offsets = ((16, 0), (32, 8), (0, 8), (16, 16))
    out = QImage(64, 56, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    try:
        for tile_index, (off_x, off_y) in zip(parts[:4], offsets):
            try:
                idx = int(tile_index)
            except Exception:
                continue
            tile = _crop_tile(sheet, idx, 32, 40, green_to_transparent=green_to_transparent)
            if not tile.isNull():
                painter.drawImage(off_x, off_y, tile)
        for tile_index in parts[4:]:
            try:
                idx = int(tile_index)
            except Exception:
                continue
            tile = _crop_tile(sheet, idx, 32, 40, green_to_transparent=green_to_transparent)
            if not tile.isNull():
                painter.drawImage(16, 0, tile)
    finally:
        painter.end()
    return out


def _compose_drawing_routine_0_front(sheet: QImage, parts: tuple[int, ...], *, green_to_transparent: bool = False) -> QImage:
    """Compose a layered 32x40 front standing frame for DR0/DR1/DR10."""
    if sheet.isNull() or not parts:
        return QImage()
    out = QImage(32, 40, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    try:
        for part in parts:
            tile = _crop_tile(sheet, int(part), 32, 40, green_to_transparent=green_to_transparent)
            if not tile.isNull():
                painter.drawImage(0, 0, tile)
    finally:
        painter.end()
    return out


def _balanced_frame_rows(frame_count: int, max_per_row: int = 4) -> tuple[int, ...]:
    count = max(1, int(frame_count))
    rows = max(1, (count + max_per_row - 1) // max_per_row)
    base, extra = divmod(count, rows)
    return tuple(base + (1 if row < extra else 0) for row in range(rows))


def _compose_drawing_routine_0_death_strip(sheet: QImage, parts: tuple[int, ...]) -> QImage:
    """Compose death frames in balanced rows of at most four frames."""
    if sheet.isNull() or not parts:
        return QImage()
    tile_w, tile_h = 32, 40
    row_lengths = _balanced_frame_rows(len(parts))
    out = QImage(tile_w * max(row_lengths), tile_h * len(row_lengths),
                 QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    try:
        part_index = 0
        for row, row_len in enumerate(row_lengths):
            for col in range(row_len):
                part = parts[part_index]
                part_index += 1
                tile = _crop_tile(sheet, int(part), tile_w, tile_h)
                if not tile.isNull():
                    painter.drawImage(col * tile_w, row * tile_h, tile)
    finally:
        painter.end()
    return out

def _cache_composite_image(key: tuple[Any, ...], img: QImage) -> QImage:
    _cache_put_image(
        _COMPOSITE_IMAGE_CACHE, key, img, limit=_COMPOSITE_IMAGE_CACHE_LIMIT,
    )
    return img


def _preview_tooltip(preview: CosmeticPreviewImage | None) -> str:
    """Compact image metadata for hover cards.

    Resolver/debug notes belong in logs and Visual Details, not in the image
    tooltip.  Keep the user-facing identity, the actual sprite field/reference,
    and the full filesystem location only.
    """
    if preview is None:
        return ""
    title = _short_preview_title(getattr(preview, "title", "") or "")
    subject_id = str(getattr(preview, "subject_id", "") or "").strip()
    subject_text = str(getattr(preview, "subject_text", "") or "").strip()
    reference_key = str(getattr(preview, "reference_key", "") or "").strip()
    reference_value = str(getattr(preview, "reference_value", "") or "").strip()

    paths: list[str] = []
    single = getattr(preview, "path", None)
    if single:
        paths.append(str(single))
    for raw in (getattr(preview, "image_paths", ()) or ()):
        text = str(raw or "").strip()
        if text and text not in paths:
            paths.append(text)

    lines: list[str] = []
    if preview.loadout_name:
        lines.append(f'Loadout: {preview.loadout_name}')
        if subject_id:
            lines.append(f'Item: {subject_text or subject_id}')
            lines.append(f'Item ID: {subject_id}')
    elif subject_id:
        if subject_text:
            lines.append(f"name: {subject_text}")
        lines.append(f"id: {subject_id}")
    elif subject_text:
        lines.append(f"name: {subject_text}")
    else:
        lines.append(f"Preview: {title or 'Preview'}")

    if preview.sheet_info:
        frame,count,width,height,fw,fh=preview.sheet_info
        lines.append(f'Sprite sheet: {count} frames')
        lines.append(f'Showing frame {frame}: {fw}x{fh}. Full image: {width}x{height}.')
        lines.append('Use Open image to view the complete sheet.')
    if reference_key and reference_value:
        lines.append(f"{reference_key}: {reference_value}")
    resource_source = str(
        getattr(preview, "resource_source_label", "") or ""
    ).strip()
    location_status = str(
        getattr(preview, "resource_location_status", "") or ""
    ).strip()
    if resource_source:
        lines.append(f"Source: {resource_source}")
    for raw_path in paths[:8]:
        from ..model.native_assets import asset_source
        original=asset_source(raw_path)
        cache_name=bool(re.fullmatch(r'[0-9a-f]{64}(?:-frame-\d+|-\d+)?\.(?:png|wav)',Path(raw_path).name))
        if original!=raw_path or not cache_name:lines.append(f"Location: {original}")
        from ..model.native_assets import asset_label
        label=asset_label(raw_path)
        if label!=Path(raw_path).name:lines.append('Resource: '+label)
    if not paths and location_status:
        lines.append(f"Location: {location_status}")
    if len(paths) > 8:
        lines.append(f"+{len(paths) - 8} more location(s)")
    return "\n".join(lines)


class _ClickableImageLabel(QLabel):
    clicked = Signal()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _PopupClickBlocker(QObject):
    """Close an image popup and consume the first click outside it.

    Qt.Popup normally dismisses itself but then allows the same mouse press to
    reach the widget underneath.  That made clicking another preview close the
    old popup and immediately open a new one.  An application-level filter sees
    the press before dispatch, closes the popup, and consumes that one click.
    """

    def __init__(self, dialog: QDialog):
        super().__init__(dialog)
        self._dialog = dialog

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            try:
                global_pos = event.globalPosition().toPoint()
            except Exception:
                return False
            if not self._dialog.frameGeometry().contains(global_pos):
                self._dialog.close()
                event.accept()
                return True
        return False


class _PreviewCard(QFrame):
    previewReady=Signal()
    def __init__(self, title: str, image_size: tuple[int, int], *, primary: bool = False, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setObjectName("previewCard")
        self.destroyed.connect(lambda *_args, owner=id(self): IMAGE_BUDGET.release(owner))
        self._base_image_size = image_size
        self._slot_name = ""
        self._last_preview: CosmeticPreviewImage | None = None
        self._last_render_diag: dict[str, str] = {}
        self._ui_zoom: float = 1.0
        self._compact_title: bool = False
        self._codex_text_side: str = "right"
        self._popup_pixmap = QPixmap()
        self._image_popup: QDialog | None = None

        self._title = QLabel(title, self)
        self._title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title.setStyleSheet("font-weight: bold; font-size: 7pt;")
        self._title.setWordWrap(True)
        self._title.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
        self._title.setMaximumHeight(16777215)

        self._image = _ClickableImageLabel("Unavailable", self)
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image.setMinimumSize(1, 1)
        self._image.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._image.setStyleSheet("background:#11111b; color:#8b8b8b;")
        self._image.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._image.customContextMenuRequested.connect(self._show_image_context_menu)
        self._image.clicked.connect(self._show_image_popup)

        # v86: UFOpedia text is a real scrollable overlay over the right half
        # of the image.  Painting the text into the QImage made long text
        # unscrollable and encouraged resizing the art/text as a split panel.
        self._codex_overlay = QTextEdit(self._image)
        self._codex_overlay.setObjectName("codexOverlayText")
        self._codex_overlay.setReadOnly(True)
        self._codex_overlay.setAcceptRichText(False)
        self._codex_overlay.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self._codex_overlay.setFrameShape(QFrame.Shape.NoFrame)
        self._codex_overlay.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._codex_overlay.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._codex_overlay.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        overlay_font = QFont(self._codex_overlay.font())
        overlay_font.setPointSize(8)
        self._codex_overlay.setFont(overlay_font)
        self._codex_overlay.setStyleSheet(
            "QTextEdit#codexOverlayText {"
            " background-color: rgba(14, 14, 22, 185);"
            " color: #eeeeee;"
            " border: 0px;"
            " padding: 3px;"
            "}"
            "QTextEdit#codexOverlayText QScrollBar:vertical { width: 8px; }"
        )
        self._codex_overlay.hide()

        self._note = QLabel("", self)
        self._note.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self._note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._note.setWordWrap(True)
        self._note.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
        self._note.setMaximumHeight(16777215)
        self._note.setStyleSheet("font-size: 6pt; color:#444;")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)
        lay.addWidget(self._title)
        lay.addWidget(self._image, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._note)

        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setMinimumHeight(0)

    def _preview_file_paths(self) -> list[Path]:
        preview = self._last_preview
        if preview is None:
            return []
        paths: list[Path] = []
        for raw in (getattr(preview, "path", None), *(getattr(preview, "image_paths", ()) or ())):
            if not raw:
                continue
            try:
                path = Path(str(raw))
            except Exception:
                continue
            if path not in paths:
                paths.append(path)
        return paths

    def _show_image_context_menu(self, pos) -> None:
        paths = self._preview_file_paths()
        menu = QMenu(self)
        self._add_entry_navigation(menu)
        if menu.actions() and paths:menu.addSeparator()
        seen_folders: set[Path] = set()
        seen_images: set[Path] = set()
        for path in paths[:8]:
            try:
                folder = path.parent
            except Exception:
                continue
            if folder not in seen_folders:
                seen_folders.add(folder)
                from ..model.native_assets import asset_source,asset_label
                display_folder=Path(asset_source(str(path))).parent
                action = menu.addAction(f"Open file location: {display_folder}")
                action.triggered.connect(
                    lambda _checked=False, p=folder: QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
                )
            if path not in seen_images:
                seen_images.add(path)
                label=asset_label(str(path))
                if re.fullmatch(r'[0-9a-f]{64}(?:-frame-\d+)?\.png',label):label='Decoded '+(self._last_preview.reference_key or 'image')
                action = menu.addAction(f"Open image: {label}")
                action.triggered.connect(
                    lambda _checked=False, p=path: QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
                )
            if len(paths) > 1:
                menu.addSeparator()
        if menu.actions():menu.exec(self._image.mapToGlobal(pos))

    def _add_entry_navigation(self,menu):
        preview=self._last_preview
        if preview is None:return
        targets=getattr(preview,'navigation_targets',())
        if targets:
            owner=self
            while owner is not None and not callable(getattr(owner,'navigate_rule',None)):owner=owner.parentWidget()
            if owner is not None:
                from .definition_navigation import add_definition_action
                for section,ident,name in targets:add_definition_action(menu,owner,section,ident,name)
            return
        target=getattr(self,'entry_target',None)
        if target is None and preview.loadout_name and preview.subject_id:
            target=('items',preview.subject_id,preview.subject_text)
        if not target:return
        section,ident,name=target
        owner=self
        while owner is not None:
            if callable(getattr(owner,'navigate_rule',None)):break
            owner=owner.parentWidget()
        if owner is None:return
        from .definition_navigation import add_definition_action
        add_definition_action(menu,owner,section,ident,name)

    def _show_image_popup(self) -> None:
        self._request_image_popup()

    def _show_ready_image_popup(self) -> None:
        pix = self._popup_pixmap
        if pix.isNull():
            return

        dialog = QDialog(
            self,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint,
        )
        # Qt.Popup closes automatically when the user clicks anywhere outside
        # the popup, while clicking the image itself still closes it explicitly.
        dialog.setModal(False)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setStyleSheet(
            "QDialog { background:#11111b; border:1px solid #b8b8b8; }"
        )

        layout = QVBoxLayout(dialog)
        edge = 2
        layout.setContentsMargins(edge, edge, edge, edge)
        layout.setSpacing(0)
        viewer = _ClickableImageLabel(dialog)
        viewer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        viewer.setStyleSheet("background:#11111b; border:0px;")

        screen = dialog.screen() or QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 800)
        preview = self._last_preview
        is_standing = str(getattr(preview, "slot", "") or "").lower() == "standing"
        if is_standing:
            # Open Battlescape/front-standing art at twice its current display
            # scale, capped to 80% of the available screen.
            max_side = max(1, int(min(available.width(), available.height()) * 0.80) - edge * 2)
            desired_scale = max(3.0, 2.0 * _preview_display_scale(preview, self._ui_zoom))
        else:
            max_side = max(1, min(available.width(), available.height()) - 24 - edge * 2)
            desired_scale = 3.0
        scale = min(
            max_side / max(1, pix.width()),
            max_side / max(1, pix.height()),
            desired_scale,
        )
        scale = max(0.05, scale)
        target_w = max(1, int(round(pix.width() * scale)))
        target_h = max(1, int(round(pix.height() * scale)))
        shown = pix if (target_w == pix.width() and target_h == pix.height()) else pix.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        owner=('popup',id(dialog))
        while not IMAGE_BUDGET.retain(owner,shown.width()*shown.height()*4):
            if shown.width()<16 or shown.height()<16:
                dialog.deleteLater();return
            shown=shown.scaled(max(1,shown.width()//2),max(1,shown.height()//2),Qt.KeepAspectRatio,Qt.FastTransformation)
        dialog.destroyed.connect(lambda *_:IMAGE_BUDGET.release(owner))
        dialog.finished.connect(lambda *_:(viewer.clear(),IMAGE_BUDGET.release(owner)))

        # Keep the pop-out square even for non-square source art.  The image is
        # centered at its preserved aspect ratio and the remaining area uses the
        # same dark backdrop as the Visuals panel.
        side = max(shown.width(), shown.height())
        viewer.setPixmap(shown)
        viewer.setFixedSize(side, side)
        viewer.clicked.connect(dialog.accept)
        layout.addWidget(viewer)
        popup_side = side + edge * 2
        dialog.setFixedSize(popup_side, popup_side)
        dialog.move(
            max(available.left(),min(self.window().frameGeometry().center().x()-popup_side//2,available.right()-popup_side+1)),
            max(available.top(),min(self.window().frameGeometry().center().y()-popup_side//2,available.bottom()-popup_side+1)),
        )

        previous = self._image_popup
        if previous is not None and previous is not dialog:
            previous.close()
        self._image_popup = dialog

        def _clear_popup(_result=0, popup=dialog):
            if self._image_popup is popup:
                self._image_popup = None

        app = QApplication.instance()
        popup_click_blocker = _PopupClickBlocker(dialog)
        if app is not None:
            app.installEventFilter(popup_click_blocker)

        def _remove_popup_filter(_result=0, blocker=popup_click_blocker):
            current_app = QApplication.instance()
            if current_app is not None:
                current_app.removeEventFilter(blocker)

        dialog.finished.connect(_clear_popup)
        dialog.finished.connect(_remove_popup_filter)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _apply_quantity_overlay(self, pix: QPixmap, preview: CosmeticPreviewImage) -> QPixmap:
        try:
            quantity = int(getattr(preview, "quantity", 1) or 1)
        except Exception:
            quantity = 1
        if quantity <= 1 or pix.isNull():
            return pix

        out = QPixmap(pix)
        painter = QPainter(out)
        try:
            text = f"×{quantity}"
            font = QFont(self._image.font())
            font.setBold(True)
            font.setPixelSize(max(9, min(18, out.height() // 4)))
            painter.setFont(font)
            metrics = painter.fontMetrics()
            x = max(1, out.width() - metrics.horizontalAdvance(text) - 2)
            y = max(metrics.ascent() + 1, out.height() - 3)
            # Small dark outline keeps the white count readable on light sprites.
            painter.setPen(QPen(QColor(0, 0, 0), 2))
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                painter.drawText(x + dx, y + dy, text)
            painter.setPen(QPen(QColor(255, 255, 255), 1))
            painter.drawText(x, y, text)
        finally:
            painter.end()
        return out

    def _apply_title_style(self) -> None:
        # Generic headers share one zoom-aware font; resolved captions wrap below.
        title_pt = min(9,max(6,round(7*self._ui_zoom)))
        note_pt = 7
        weight = "normal" if self._compact_title else "bold"
        self._title.setStyleSheet(f"font-weight: {weight}; font-size: {title_pt}pt;")
        self._note.setStyleSheet(f"font-size: {note_pt}pt; color:#444;")

    def set_compact_title(self, compact: bool) -> None:
        self._compact_title = bool(compact)
        self._apply_title_style()

    def set_ui_zoom(self, zoom: float) -> None:
        try:
            self._ui_zoom = max(0.05, float(zoom))
        except Exception:
            self._ui_zoom = 1.0
        self._apply_title_style()

    def set_codex_text_side(self, side: str) -> None:
        """Place image-backed UFOpedia text on the selected half of the card."""
        normalized = "left" if str(side or "").strip().lower() == "left" else "right"
        if normalized == self._codex_text_side:
            return
        self._codex_text_side = normalized
        preview = self._last_preview
        if preview is not None and _is_codex_preview(preview):
            has_path = bool(preview.path) or bool(getattr(preview, "image_paths", ()))
            self._apply_codex_overlay(
                preview,
                max(1, self._image.width()),
                max(1, self._image.height()),
                text_only=not has_path,
            )

    def _base_diag(self, state: str, title: str, preview: CosmeticPreviewImage | None = None) -> dict[str, str]:
        slot = getattr(preview, "slot", "") if preview is not None else self._slot_name
        crop = getattr(preview, "crop", None) if preview is not None else None
        display_parts: list[str] = []
        if preview is not None:
            if getattr(preview, "display_size", None) is not None:
                display_parts.append(f"display_size={preview.display_size}")
            if getattr(preview, "display_scale", None) is not None:
                display_parts.append(f"display_scale={preview.display_scale}")
            if getattr(preview, "box_size", None) is not None:
                display_parts.append(f"box_size={preview.box_size}")
            if getattr(preview, "image_paths", ()):
                display_parts.append(f"composite_paths={len(preview.image_paths)}")
            if getattr(preview, "composite_layout", ""):
                display_parts.append(f"composite_layout={preview.composite_layout}")
            if getattr(preview, "composite_parts", ()):
                display_parts.append(f"composite_parts={list(preview.composite_parts)}")
            if getattr(preview, "renderer_name", ""):
                display_parts.append(f"renderer={preview.renderer_name}")
            if getattr(preview, "uses_green_transparency", False):
                display_parts.append("green00ff00=targeted")
        if preview is not None:
            display_parts.append(f"ui_scale={_preview_display_scale(preview, self._ui_zoom):g}x")
        if not display_parts:
            display_parts.append("natural_pixels")
        return {
            "state": state,
            "slot": slot or "",
            "title": title or "",
            "preview_title": getattr(preview, "title", "") if preview is not None else "",
            "preview_path": getattr(preview, "path", "") or "" if preview is not None else "",
            "preview_message": getattr(preview, "message", "") or "" if preview is not None else "",
            "preview_note": getattr(preview, "note", "") or "" if preview is not None else "",
            "visual_state": _preview_visual_state(preview),
            "layout_group": getattr(preview, "layout_group", "") if preview is not None else "",
            "layout_col": str(getattr(preview, "layout_col", "")) if preview is not None else "",
            "layout_row": str(getattr(preview, "layout_row", "")) if preview is not None else "",
            "image_path_exists": "",
            "image_file_size": "",
            "qimage_available": "YES",
            "qimage_is_null": "",
            "image_width": "",
            "image_height": "",
            "crop_rect": str(crop) if crop is not None else "",
            "crop_valid": "",
            "display_hint": "; ".join(display_parts),
            "card_decision": "",
            "pixmap_assigned": "NO",
            "pixmap_width": "",
            "pixmap_height": "",
            "scaled_width": "",
            "scaled_height": "",
            "label_text": "",
        }

    def _finalize_diag(self) -> None:
        d = self._last_render_diag
        d.update({
            "card_visible": "YES" if self.isVisible() else "NO",
            "image_visible": "YES" if self._image.isVisible() else "NO",
            "note_visible": "YES" if self._note.isVisible() else "NO",
            "card_geometry": _rect_text(self.geometry()),
            "image_geometry": _rect_text(self._image.geometry()),
            "note_geometry": _rect_text(self._note.geometry()),
            "card_minimum": _size_text(self.minimumSize()),
            "image_minimum": _size_text(self._image.minimumSize()),
            "card_sizehint": _size_text(self.sizeHint()),
            "image_sizehint": _size_text(self._image.sizeHint()),
            "label_text": self._image.text() or d.get("label_text", ""),
            "note_text": self._note.text() or "",
            "pixmap_assigned": "YES" if self._image.pixmap() is not None and not self._image.pixmap().isNull() else "NO",
        })
        pix = self._image.pixmap()
        if pix is not None and not pix.isNull():
            d["pixmap_width"] = str(pix.width())
            d["pixmap_height"] = str(pix.height())

    def _hide_codex_overlay(self) -> None:
        self._codex_overlay.clear()
        self._codex_overlay.hide()

    def _apply_codex_overlay(
            self, preview: CosmeticPreviewImage, box_w: int, box_h: int, *,
            text_only: bool = False) -> None:
        text = str(getattr(preview, "detail_text", "") or "").strip()
        if not _is_codex_preview(preview) or not text or box_w < 32 or box_h < 32:
            self._hide_codex_overlay()
            return

        if text_only:
            # A valid article without image art is still a real UFOpedia card.
            # Give its resolved text the full page instead of displaying the
            # previous empty METADATA placeholder.
            overlay_x = 0
            overlay_w = max(24, int(box_w))
        else:
            half = max(1, int(box_w) // 2)
            if self._codex_text_side == "left":
                overlay_x = 0
                overlay_w = half
            else:
                overlay_x = half
                overlay_w = max(24, int(box_w) - half)
        self._codex_overlay.setPlainText(text)
        self._codex_overlay.setGeometry(overlay_x, 0, overlay_w, int(box_h))
        self._codex_overlay.show()
        self._codex_overlay.raise_()

    def _apply_text_width(self, box_w: int) -> int:
        # Text must never drive horizontal spacing.  Wrap/crop text inside the
        # image box width so adjacent art can stay as close as possible.
        if getattr(getattr(self,'_last_preview',None),'slot','')=='carrier':
            text_w=max(24,int(box_w));self._title.setFixedWidth(text_w);self._note.setFixedWidth(text_w);return text_w
        if self.property("sharedCompatibilityHeader"):
            self._title.setFixedWidth(max(24,int(box_w)));self._note.setFixedWidth(max(24,int(box_w)));return max(24,int(box_w))
        longest=max((self._title.fontMetrics().horizontalAdvance(word) for word in self._title.text().split()),default=0) if not self._title.isHidden() else 0
        text_w = max(24, int(box_w),longest+2)
        self._title.setFixedWidth(text_w)
        self._note.setFixedWidth(text_w)
        return text_w

    def _apply_card_size(self, box_w: int, box_h: int) -> None:
        # Reused cards must measure text without the previous fixed height.
        for label in (self._title, self._note):
            label.setMinimumHeight(0)
            label.setMaximumHeight(16777215)
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)
        text_w = self._apply_text_width(box_w)
        card_w = int(box_w) + 2
        card_h = int(box_h) + 4
        if not self._title.isHidden():
            height=max(self._title.fontMetrics().height(),self._title.heightForWidth(text_w));self._title.setFixedHeight(height);card_h+=height
        if not self._note.isHidden() and self._note.text():
            height=max(self._note.fontMetrics().height(),self._note.heightForWidth(text_w));self._note.setFixedHeight(height);card_h+=height
        final_w = max(card_w, text_w + 2)
        final_h = max(int(box_h) + 14, card_h)
        if _is_codex_preview(getattr(self, "_last_preview", None)):
            # v90: fix UFOpedia sizing inside the card itself instead of moving
            # the card between layout lanes.  Lock both dimensions so the outer
            # frame, image label, pixmap target, and right-half overlay agree.
            self.setFixedSize(final_w, final_h)
        else:
            self.setFixedWidth(final_w)
            self.setMaximumHeight(16777215)
            self.setMinimumHeight(final_h)
            self.setMaximumWidth(final_w)
            self.resize(final_w,final_h)
        self._image.updateGeometry()
        self._title.updateGeometry()
        self._note.updateGeometry()
        self.updateGeometry()

    def _unavailable_box_size(self, preview: CosmeticPreviewImage | None = None) -> tuple[int,int]:
        if getattr(preview,'inventory_mode','')=='normal':
            size=getattr(self,'_nominal_native_size',None) or (200,200)
            return max(1,round(size[0]*self._ui_zoom)),max(1,round(size[1]*self._ui_zoom))
        if getattr(preview,'inventory_mode','')=='reduced':
            width,height=getattr(self,'_nominal_native_size',None) or (80,80)
            return max(1,round(max(80,width)*self._ui_zoom)),max(1,round(max(80,height)*self._ui_zoom))
        if getattr(preview,'slot','')=='carrier':return max(1,round(80*self._ui_zoom)),max(1,round(100*self._ui_zoom))
        from .visual_placeholders import NATIVE_SIZES
        slot=str(getattr(preview,'slot','') or '')
        if _is_codex_preview(preview):slot='codex'
        if preview is not None and preview.reference_key=='bigSprite':slot='corpse_bigob'
        size=getattr(self,'_nominal_native_size',None)
        if size is None:
            crop=getattr(preview,'crop',None)
            size=getattr(preview,'display_size',None) or (crop[2:] if crop else None) or getattr(preview,'box_size',None) or NATIVE_SIZES.get(slot,self._base_image_size)
        scale=_preview_display_scale(preview,self._ui_zoom) if preview is not None else self._ui_zoom
        return max(1,round(size[0]*scale)),max(1,round(size[1]*scale))

    def _placeholder_state(self,text):
        self._image.setPixmap(QPixmap())
        preview=getattr(self,'_last_preview',None)
        try:quantity=int(getattr(preview,'quantity',1) or 1)
        except (TypeError,ValueError):quantity=1
        self._image.setText(text+(f'\n×{quantity}' if quantity>1 else ''))
        self._image.setStyleSheet('border:1px solid #000;background:#000;color:#fff;')
        self._image.setWordWrap(True)

    def set_empty(self, title: str, note: str = "") -> None:
        self._render_token = getattr(self,"_render_token",0)+1
        self._ready=False;self._requesting=False
        IMAGE_BUDGET.release(id(self))
        if hasattr(self,'_atlas_canvas'):self._atlas_canvas.reset()
        self._last_preview = None
        self._popup_pixmap = QPixmap()
        self._last_render_diag = self._base_diag("empty", title, None)
        self._last_render_diag["visual_state"] = "UNAVAILABLE"
        self._last_render_diag["card_decision"] = "UNAVAILABLE: set_empty"
        clean_title = _short_preview_title(title)
        self._title.setText(_wrap_label_text(clean_title, max_chars=48))
        self._image.setPixmap(QPixmap())
        self._placeholder_state("Nothing defined")
        self._hide_codex_overlay()
        empty_size = self._unavailable_box_size()
        self._image.setFixedSize(*empty_size)
        compact_note = _wrap_label_text(note, max_chars=48) if note else ""
        self._note.setText(compact_note)
        self._note.setVisible(bool(compact_note))
        self.setToolTip("")
        self._image.setToolTip("")
        self._apply_card_size(empty_size[0], empty_size[1])
        self.setVisible(True)
        self._finalize_diag()

    def _display_pixmap(self, pix: QPixmap, preview: CosmeticPreviewImage) -> QPixmap:
        if preview.slot=='carrier' and preview.reference_key=='customArmorPreviewIndex':
            return pix.scaled(max(1,round(80*self._ui_zoom)),max(1,round(100*self._ui_zoom)),Qt.KeepAspectRatio,Qt.FastTransformation)
        if getattr(preview,'inventory_mode','')=='reduced':
            return pix.scaled(max(1,round(pix.width()*.5*self._ui_zoom)),max(1,round(pix.height()*.5*self._ui_zoom)),Qt.KeepAspectRatio,Qt.FastTransformation)
        if preview.slot=='carrier':
            return pix.scaled(max(1,round(80*self._ui_zoom)),max(1,round(100*self._ui_zoom)),Qt.KeepAspectRatio,Qt.FastTransformation)
        scale = _preview_display_scale(preview, self._ui_zoom)

        if _is_codex_preview(preview):
            # v91: UFOpedia art is a complete page/canvas.  Display the
            # full source image uniformly, exactly like a full 320x200 page, and
            # never crop/expand it into an arbitrary tall card.  The article
            # text is a floating overlay over the displayed image's right half.
            z = max(0.05, float(self._ui_zoom or 1.0))
            target_w = max(1, int(round(pix.width() * z)))
            target_h = max(1, int(round(pix.height() * z)))
            if target_w == pix.width() and target_h == pix.height():
                return pix
            return pix.scaled(
                target_w,
                target_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )

        if _is_spritesheet_preview(preview):
            return pix.scaled(max(1,round(pix.width()*self._ui_zoom)),max(1,round(pix.height()*self._ui_zoom)),Qt.KeepAspectRatio,Qt.FastTransformation)

        if scale == 1.0:
            return pix

        target_w = max(1, int(round(pix.width() * scale)))
        target_h = max(1, int(round(pix.height() * scale)))
        return pix.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )

    def _image_for_preview(self, preview: CosmeticPreviewImage) -> QImage:
        paths = tuple(getattr(preview, "image_paths", ()) or ())
        if paths and getattr(preview, "composite_layout", "") in {"2x2", "2x2_floorob"}:
            parts=getattr(preview,'frame_parts',()) or tuple((path,None) for path in paths)
            images=[]
            for path,crop in parts:
                image=_load_raw_image(path)
                if crop:image=image.copy(*crop)
                images.append(image)
            return _compose_2x2_floorob(images)

        layout = getattr(preview, "composite_layout", "") or ""
        parts = tuple(getattr(preview, "composite_parts", ()) or ())
        if layout in {"drawingRoutine0Front", "drawingRoutine0DeathStrip", "drawingRoutineDeathStrip"} and preview.path and parts:
            raw_key = _cache_key(preview.path)
            comp_key = (raw_key, layout, parts, bool(getattr(preview, "uses_green_transparency", False)))
            cached = _cache_get_image(_COMPOSITE_IMAGE_CACHE, comp_key)
            if cached is not None:
                return cached
            sheet = _load_raw_image(preview.path)
            if layout == "drawingRoutine0Front":
                out = _compose_drawing_routine_0_front(
                    sheet, parts, green_to_transparent=bool(getattr(preview, "uses_green_transparency", False))
                )
            else:
                out = _compose_drawing_routine_0_death_strip(sheet, parts)
            return _cache_composite_image(comp_key, out)

        if layout == "drawingRoutine2x2Front" and preview.path and parts:
            raw_key = _cache_key(preview.path)
            comp_key = (raw_key, layout, parts, bool(getattr(preview, "uses_green_transparency", False)))
            cached = _cache_get_image(_COMPOSITE_IMAGE_CACHE, comp_key)
            if cached is not None:
                return cached
            sheet = _load_raw_image(preview.path)
            out = _compose_drawing_routine_2x2_front(
                sheet, parts, green_to_transparent=bool(getattr(preview, "uses_green_transparency", False))
            )
            return _cache_composite_image(comp_key, out)

        # Magenta is keyed by the shared loader. Targeted 00ff00 conversion
        # remains conditional and follows any small battlescape crop.
        return _load_raw_image(preview.path)

    def _box_size_for_preview(self, preview: CosmeticPreviewImage, pix: QPixmap) -> tuple[int, int]:
        if getattr(preview,'inventory_mode','')=='normal':return max(1,pix.width()),max(1,pix.height())
        if getattr(preview,'inventory_mode','')=='reduced':return max(1,round(80*self._ui_zoom),pix.width()),max(1,round(80*self._ui_zoom),pix.height())
        if preview.slot=='carrier':return max(1,round(80*self._ui_zoom)),max(1,round(100*self._ui_zoom))
        box = getattr(preview, "box_size", None)
        if _is_codex_preview(preview):
            # Keep the image box exactly the size of the displayed full canvas.
            # The overlay is positioned inside this rect; it must never create
            # side-by-side layout space or force a different aspect ratio.
            return max(1, pix.width()), max(1, pix.height())
        if box is None:
            return max(1, pix.width()), max(1, pix.height())
        try:
            bw, bh = int(box[0]), int(box[1])
        except Exception:
            return max(1, pix.width()), max(1, pix.height())
        if self._ui_zoom < 1.0:
            # At reduced zoom the image box follows the rendered pixels instead
            # of retaining the preview's normal-size minimum footprint.
            return max(1, pix.width()), max(1, pix.height())
        return max(1, bw, pix.width()), max(1, bh, pix.height())

    def _compact_note(self, preview: CosmeticPreviewImage) -> str:
        """Show only the image subject's resolved language string beneath art."""
        if str(preview.slot).startswith("effect_"):return ""
        subject_text = str(getattr(preview, "subject_text", "") or "").strip()
        text=_wrap_label_text(subject_text, max_chars=max(56,len(subject_text))) if subject_text else ""
        if preview.sheet_info:text+=('\n' if text else '')+f'Sprite sheet - {preview.sheet_info[1]} frames'
        return text

    def set_preview(self, preview: CosmeticPreviewImage | None, *, fallback_title: str = "") -> None:
        from .image_service import image_service,IMAGE_BUDGET
        from ..model.asset_revisions import revision
        paths=((preview.path,) if preview and preview.path else ())+tuple(preview.image_paths if preview else ())
        asset_stamp=tuple((path,revision(path)) for path in dict.fromkeys(paths))
        if (preview is not None and self._last_preview==preview and getattr(self,'_ready',False)
                and getattr(self,'_preview_asset_stamp',None)==asset_stamp
                and getattr(self,'_ready_zoom',None)==self._ui_zoom and not self._image.pixmap().isNull()):
            return
        self._preview_asset_stamp=asset_stamp
        self._render_token=getattr(self,'_render_token',0)+1
        self._requesting=False;self._ready=False;self._popup_request_pending=False
        IMAGE_BUDGET.release(id(self))
        if self._image_popup is not None:self._image_popup.close()
        if preview is None:
            self.set_empty(fallback_title or 'Preview','');return
        if self._last_preview!=preview:self._nominal_native_size=None
        if hasattr(self,'_atlas_canvas'):self._atlas_canvas.reset()
        self._last_preview=preview
        tooltip=_preview_tooltip(preview)
        self.setToolTip(tooltip+'\n\nClick image to enlarge.');self._image.setToolTip(self.toolTip())
        self._last_render_diag=self._base_diag('preview',preview.title,preview)
        generic={'standing':'Battlescape','inventory':'Inventory','corpse_bigob':'Bigob','floor_object':'Floorob','handheld':'Hand sprite','gib_floor_object':'Gib Floorob','gib_bigob':'Gib Bigob','death_animation':'Death animation','gib_death':'Gibs death','battlescape_sheet':'Spritesheet'}
        title=generic.get(preview.slot,'')
        # Items BIGOB uses the inventory slot; preserve its generic identity.
        if preview.slot=='inventory' and preview.reference_key=='bigSprite':title='Bigob'
        if _is_codex_preview(preview):title='UFOpedia'
        if str(preview.slot).startswith('effect_'):title=preview.title
        if preview.slot=='carrier' and preview.title.startswith('Corpse of:'):title='Corpse of'
        self._title.setText(title);self._title.setVisible(bool(title));self._apply_title_style()
        note=self._compact_note(preview);self._note.setText(note);self._note.setVisible(bool(note))
        self._image.setPixmap(QPixmap());self._popup_pixmap=QPixmap();self._hide_codex_overlay()
        width,height=self._unavailable_box_size(preview)
        if _is_spritesheet_preview(preview) and preview.path:
            from .sprite_canvas import dimensions
            native=dimensions(preview.path)
            if min(native)>0:width,height=(max(1,round(n*self._ui_zoom)) for n in native)
        self._image.setFixedSize(width,height);self._apply_card_size(width,height)
        if not preview.path and not preview.image_paths:
            state=_preview_visual_state(preview)
            self._placeholder_state(preview.message if preview.slot=='gib_death' and preview.message else ('No image defined' if state=='UNAVAILABLE' else 'Preview not supported' if state=='METADATA' else 'Image reference unresolved'))
            if _is_codex_preview(preview) and preview.detail_text:
                self._image.setText('');self._apply_codex_overlay(preview,width,height,text_only=True)
            self._last_render_diag['card_decision']=state;self._finalize_diag();return
        self._placeholder_state('Waiting to load')
        image_service().watch(self)

    def _viewport_changed(self):
        from .image_service import image_service,IMAGE_BUDGET
        from weakref import ref
        from shiboken6 import isValid
        if self._last_preview is None:return
        visible=self.isVisible() and not self.visibleRegion().isEmpty()
        if not visible:
            if hasattr(self,'_atlas_canvas'):
                self._atlas_canvas.reset();self._atlas_configured=None
            if getattr(self,'_ready',False) or getattr(self,'_requesting',False):
                self._render_token=getattr(self,'_render_token',0)+1;self._ready=False;self._requesting=False;self._popup_request_pending=False
                self._image.setPixmap(QPixmap());self._popup_pixmap=QPixmap();IMAGE_BUDGET.release(id(self))
            return
        if _is_spritesheet_preview(self._last_preview) and self._last_preview.path:
            if not hasattr(self,'_atlas_canvas'):
                from .sprite_canvas import SpriteCanvas
                self._atlas_canvas=SpriteCanvas(self)
            if not getattr(self,'_atlas_configured',None)==(self._render_token,self._ui_zoom):
                if self._atlas_canvas.configure(self._last_preview,self._ui_zoom):
                    self._atlas_configured=(self._render_token,self._ui_zoom)
                    width,height=self._atlas_canvas.width(),self._atlas_canvas.height()
                    self._image.setFixedSize(width,height);self._image.setText('')
                    self._apply_card_size(width,height);self.adjustSize()
                    self._last_render_diag.update(image_width=str(self._atlas_canvas.native[0]),image_height=str(self._atlas_canvas.native[1]),scaled_width=str(width),scaled_height=str(height),card_decision='IMAGE: VISIBLE_ATLAS_TILES')
                    self.previewReady.emit()
            self._atlas_canvas.update();return
        if getattr(self,'_ready',False) or getattr(self,'_requesting',False):return
        preview=self._last_preview
        if not preview.path and not preview.image_paths:return
        token=self._render_token;weak=ref(self);self._requesting=True;self._placeholder_state('Loading…')
        def valid():
            card=weak()
            return card is not None and isValid(card) and card._render_token==token and card.isVisible() and not card.visibleRegion().isEmpty()
        def done(image,error):
            card=weak()
            if card is not None and isValid(card) and valid():card._finish_image(preview,image,error)
        # Source decoding/cropping/compositing runs off the interface thread.
        # Large atlas display is bounded; full popup work is requested on click.
        size=(2048,2048) if _is_spritesheet_preview(preview) else (1024,1024)
        if not image_service().request(preview,size,done,valid):self._requesting=False

    def _finish_image(self,preview,image,error):
        from .image_service import IMAGE_BUDGET
        self._requesting=False;self._ready=True;self._ready_zoom=self._ui_zoom
        if image.isNull():
            self._placeholder_state('Image file missing' if preview.path and not Path(preview.path).is_file() else 'Could not load image');self._image.setToolTip(error or self.toolTip());self._last_render_diag['card_decision']='UNAVAILABLE: '+error
            self._finalize_diag();return
        pix=QPixmap.fromImage(image);shown=self._display_pixmap(pix,preview)
        if shown.width()*shown.height()>1024*1024:
            shown=shown.scaled(1024,1024,Qt.KeepAspectRatio,Qt.FastTransformation)
        shown=self._apply_quantity_overlay(shown,preview)
        while not IMAGE_BUDGET.retain(id(self),shown.width()*shown.height()*4):
            if shown.width()<16 or shown.height()<16:
                self._image.setText('Preview memory limit');return
            shown=shown.scaled(max(1,shown.width()//2),max(1,shown.height()//2),Qt.KeepAspectRatio,Qt.FastTransformation)
        width,height=self._box_size_for_preview(preview,shown)
        scale=_preview_display_scale(preview,self._ui_zoom);self._nominal_native_size=(width/scale,height/scale)
        self._image.setStyleSheet('background:#11111b;color:#cdd6f4;border:0px;')
        self._image.setFixedSize(width,height);self._image.setPixmap(shown);self._image.setText('')
        self._apply_codex_overlay(preview,width,height);self._apply_card_size(width,height);self.adjustSize()
        padding=image.text('_editor_frame_padding')
        if padding:
            self._image.setToolTip(self.toolTip()+'\n\n'+padding)
            self._last_render_diag['frame_padding']=padding
        # An authored transparent image follows the normal ready/image path.
        self._last_render_diag.update(qimage_is_null='NO',image_width=str(image.width()),image_height=str(image.height()),scaled_width=str(shown.width()),scaled_height=str(shown.height()),card_decision='IMAGE: ASYNC_VIEWPORT_PREVIEW')
        self._finalize_diag()
        self.previewReady.emit()
        panel=self.parentWidget()
        while panel is not None:
            if isinstance(panel,UnitCosmeticsPanel):
                panel._finalize_visual_size();break
            panel=panel.parentWidget()

    def _request_image_popup(self):
        from .image_service import image_service,IMAGE_BUDGET
        from weakref import ref
        from shiboken6 import isValid
        preview=self._last_preview
        if preview is None or (not preview.path and not preview.image_paths):return
        if getattr(self,'_popup_request_pending',False):return
        if self._image_popup is not None and self._image_popup.isVisible():
            self._image_popup.raise_();return
        self._popup_request_pending=True
        token=getattr(self,'_render_token',0);weak=ref(self)
        def valid():
            card=weak();return card is not None and isValid(card) and card._render_token==token and card.isVisible()
        def done(image,error):
            card=weak()
            if card is not None and isValid(card) and card._render_token==token:card._popup_request_pending=False
            if not valid() or image.isNull():return
            pix=card._apply_quantity_overlay(QPixmap.fromImage(image),preview)
            card._popup_pixmap=pix;card._show_ready_image_popup()
            card._popup_pixmap=QPixmap()
        image_service().popup(preview,done,valid)

    def render_diag(self) -> dict[str, str]:
        self._finalize_diag()
        return dict(self._last_render_diag)


def _pop_first_matching(previews: list[CosmeticPreviewImage], *needles: str) -> CosmeticPreviewImage | None:
    lowered = [n.lower() for n in needles]
    for i, preview in enumerate(previews):
        title = preview.title.lower()
        if any(n in title for n in lowered):
            return previews.pop(i)
    return None


def _pop_first_by_slot(previews: list[CosmeticPreviewImage], slot: str, *fallback_needles: str) -> CosmeticPreviewImage | None:
    matching = [(i, p) for i, p in enumerate(previews) if getattr(p, "slot", "") == slot]
    if matching:
        for i, preview in matching:
            if getattr(preview, "path", None) or getattr(preview, "image_paths", ()):
                return previews.pop(i)
        for i, preview in matching:
            if _preview_visual_state(preview) != "UNAVAILABLE":
                return previews.pop(i)
        return previews.pop(matching[0][0])
    return _pop_first_matching(previews, *fallback_needles)



def _details_source_style(report: CosmeticsReport) -> tuple[dict[str, str], str]:
    """Build the Details-only stable-position source palette and legend."""
    path_colors, visible_paths = allocate_details_source_colors(
        report, DETAILS_SOURCE_COLOR_HEXES[:-1],
    )
    main_path = str(getattr(report, "main_source_path", "") or "")
    if main_path not in visible_paths:
        main_path = visible_paths[0] if visible_paths else ""
    source_by_path = {str(source.path or ""): source for source in report.sources}
    sources: list[LegendSource] = []
    for path in visible_paths:
        source = source_by_path.get(path)
        if source is None:
            continue
        sources.append(LegendSource(
            path=path,
            file_name=str(source.file_name or ""),
            mod_id=str(source.mod_id or ""),
            mod_name=str(source.mod_name or ""),
            order=int(source.order or 0),
        ))
    legend = grouped_legend_html(
        sources, path_colors, max_mod_order=int(report.max_mod_order),
        main_path=main_path,
    )
    if any(getattr(segment, "source_kind", "") == "vanilla"
           for line in report.lines for segment in line.segments):
        legend += ('<br/>' if legend else '') + (
            f'<span style="color:{DETAILS_VANILLA_COLOR};white-space:nowrap;">'
            '■&nbsp;Vanilla game</span>')
    return path_colors, legend


def _report_hunk(value) -> SourceHunk | None:
    try:
        if value and len(value) == 3:
            return SourceHunk(str(value[0]), int(value[1]), int(value[2])).normalized()
    except Exception:
        pass
    return None


def _details_segment_html(segment, path_colors: dict[str, str]) -> str:
    text = str(getattr(segment, "text", "") or "")
    source_path = str(getattr(segment, "source_path", "") or "")
    hunk = _report_hunk(getattr(segment, "source_hunk", None))
    role = str(getattr(segment, "role", "value") or "value")
    from ..model.native_assets import humanize
    escaped = html.escape(humanize(text))
    vanilla = getattr(segment, "source_kind", "") == "vanilla"
    if not source_path or hunk is None:
        return f'<span style="color:{DETAILS_VANILLA_COLOR};">{escaped}</span>' if vanilla else escaped
    color = DETAILS_VANILLA_COLOR if vanilla else path_colors.get(source_path, "#cdd6f4")
    bold = role in {"key", "identifier"}
    weight = "font-weight:bold;" if bold else ""
    return (
        f'<a href="{html.escape(source_hunk_href(hunk), quote=True)}" '
        f'style="color:{color};{weight}text-decoration:none;">'
        f'{escaped}</a>'
    )


def _cosmetics_report_to_html(report: CosmeticsReport) -> tuple[str, str]:
    """Render structured segments without guessing where source boundaries lie."""
    path_colors, legend = _details_source_style(report)
    from .details_groups import field_groups, group_href
    groups = field_groups(report)
    rendered_lines: list[str] = []
    for row, line in enumerate(report.lines):
        segments = tuple(getattr(line, "segments", ()))
        prefix = ''
        if row in groups:
            from dataclasses import replace
            key, end = groups[row]
            indent = len(line.text)-len(line.text.lstrip())
            remaining = indent; trimmed = []
            for segment in segments:
                take = min(remaining, len(segment.text)-len(segment.text.lstrip()))
                trimmed.append(replace(segment, text=segment.text[take:])); remaining -= take
            segments = tuple(trimmed)
            prefix = ' '*indent + f'<a href="{html.escape(group_href(key,row,end),quote=True)}" style="color:#cdd6f4;text-decoration:none;">▾</a> '
        content = "".join(_details_segment_html(segment, path_colors) for segment in segments)
        # Each displayed row must be a QTextBlock. A document joined only with
        # <br> is one block: right-clicking whitespace can then select the first
        # source link or sprite index from an entirely different report row.
        rendered_lines.append('<p style="margin:0;white-space:pre;">' + (prefix+content or '<br/>') + '</p>')
    body = "".join(rendered_lines)
    return (
        "<div style=\"font-family:'Courier New',monospace; "
        "white-space:pre; color:#cdd6f4; background:#1e1e2e;\">"
        + body
        + "</div>",
        _details_without_underlines(legend),
    )

def _details_without_underlines(text):
    """Keep source anchors clickable while using colour as their visual cue."""
    def anchor(match):
        tag=match.group(0)
        if 'style=' in tag:
            tag=re.sub(r'(style=[\"\'])',r'\1text-decoration:none;',tag,count=1)
        else:tag=tag[:-1]+' style="text-decoration:none;">'
        return tag.replace('text-decoration:underline','text-decoration:none')
    return re.sub(r'<a\b[^>]*>',anchor,text).replace('<u>','').replace('</u>','')


class _NoWheelTextEdit(QTextEdit):
    """Fixed-width Details card; long rows use an internal horizontal scrollbar."""

    DETAILS_PANEL_WIDTH = 850
    FIXED_REPORT_WIDTH = DETAILS_PANEL_WIDTH - 4
    MIN_REPORT_WIDTH = FIXED_REPORT_WIDTH
    MAX_REPORT_WIDTH = FIXED_REPORT_WIDTH

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fitting_document = False
        self._details_html = None
        self._details_groups = {}
        self._group_marker_states = {}
        self._collapsed_groups = set()
        self.setUndoRedoEnabled(False)
        self.viewport().setMouseTracking(True)
        self.viewport().installEventFilter(self)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
            | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.setWordWrapMode(QTextOption.WrapMode.NoWrap)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)


    def eventFilter(self, watched, event):
        if watched is self.viewport():
            href = ""
            try:
                href = self.anchorAt(event.pos())
            except Exception:
                href = ""
            is_hunk = str(href or "").startswith("sourcehunk:")
            from .details_groups import group_target
            group = group_target(href)
            if group and event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                self.toggle_group(group[0])
                return True
            if event.type() == QEvent.Type.ToolTip:
                if is_hunk:
                    QToolTip.showText(
                        event.globalPos(), source_hunk_tooltip_from_href(href), self
                    )
                    return True
                QToolTip.hideText()
                return False
            if event.type() == QEvent.Type.MouseMove:
                self.viewport().setCursor(
                    Qt.CursorShape.PointingHandCursor if group
                    else Qt.CursorShape.IBeamCursor
                )
                return False
            if event.type() == QEvent.Type.Leave:
                self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
                return False
            if event.type() == QEvent.Type.MouseButtonRelease and is_hunk:
                try:
                    from PySide6.QtGui import QMouseEvent
                    if isinstance(event, QMouseEvent) and event.button() == Qt.MouseButton.LeftButton:
                        return False
                except Exception:
                    return False
        return super().eventFilter(watched, event)

    def _context_source(self,pos):
        from .provenance_legend import source_hunk_from_href
        cursor=self.cursorForPosition(pos);href=self.anchorAt(pos)
        # Right-click anywhere on a source-coloured line still finds its hunk.
        if source_hunk_from_href(href) is None:
            block=cursor.block();iterator=block.begin()
            while not iterator.atEnd():
                fragment=iterator.fragment()
                if fragment.isValid() and source_hunk_from_href(fragment.charFormat().anchorHref()) is not None:
                    href=fragment.charFormat().anchorHref();break
                iterator+=1
        return source_hunk_from_href(href),cursor.block().text()

    def contextMenuEvent(self,event):
        from .source_navigation import add_source_actions
        hunk,text=self._context_source(event.pos())
        menu=self.createStandardContextMenu()
        add_source_actions(menu,hunk,self,text)
        menu.exec(event.globalPos())

    def wheelEvent(self, event):
        mods=event.modifiers();bar=self.horizontalScrollBar()
        if mods & Qt.KeyboardModifier.ShiftModifier and not mods & Qt.KeyboardModifier.ControlModifier and bar.maximum()>bar.minimum():
            delta=event.angleDelta();primary=delta.y() or delta.x()
            if primary:
                amount=int(round(primary/120.0*max(1,bar.singleStep())*3))
                bar.setValue(bar.value()-(amount or (1 if primary>0 else -1)))
                event.accept();return
        event.ignore()

    def setHtml(self, text: str) -> None:
        from .text_panel_theme import apply_html,style_panel,is_light
        if text == self._details_html and self.property('textPanelLight') == is_light(self):
            return
        with phase('details.render', characters=len(text)):
            self._details_html = text
            style_panel(self,is_light(self));apply_html(self,text)
            self.restore_group_state()

    def clear(self):
        self._details_html = None
        self._details_groups = {}
        super().clear()

    def restore_group_state(self):
        from .details_groups import group_target
        groups = {}; block = self.document().begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                target = group_target(fragment.charFormat().anchorHref()) if fragment.isValid() else None
                if target:
                    key, row, end = target
                    groups[key] = (block.blockNumber(), end, fragment.position())
                    break
                iterator += 1
            block = block.next()
        self._details_groups = groups
        self._group_marker_states = {}
        self._apply_group_visibility()

    def toggle_group(self,key):
        if key not in self._details_groups:
            return
        with phase('details.fold', collapsed=key not in self._collapsed_groups):
            if key in self._collapsed_groups:self._collapsed_groups.remove(key)
            else:self._collapsed_groups.add(key)
            self._apply_group_visibility()

    def _apply_group_visibility(self):
        doc = self.document(); differences = [0]*(doc.blockCount()+1)
        for key,(row,end,position) in self._details_groups.items():
            collapsed = key in self._collapsed_groups
            if self._group_marker_states.get(key,False)!=collapsed:
                cursor = QTextCursor(doc);cursor.setPosition(position)
                cursor.movePosition(QTextCursor.MoveOperation.NextCharacter,QTextCursor.MoveMode.KeepAnchor)
                cursor.insertText('▸' if collapsed else '▾',cursor.charFormat())
            self._group_marker_states[key]=collapsed
            if collapsed:
                differences[min(row+1,len(differences)-1)] += 1
                differences[min(end,len(differences)-1)] -= 1
        block = doc.begin(); depth = 0; dirty_start=None;dirty_end=0
        while block.isValid():
            depth += differences[block.blockNumber()]
            visible = depth == 0
            if block.isVisible()!=visible:
                if dirty_start is None:dirty_start=block.position()
                dirty_end=block.position()+block.length()
                block.setVisible(visible);block.setLineCount(1 if visible else 0)
            block = block.next()
        if dirty_start is not None:doc.markContentsDirty(dirty_start,dirty_end-dirty_start)
        self.fit_height_to_document()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not self._fitting_document:
            self.fit_height_to_document()

    def fit_height_to_document(self) -> None:
        if self._fitting_document:
            return
        self._fitting_document = True
        try:
            doc = self.document()
            w = int(self.FIXED_REPORT_WIDTH)
            self.setFixedWidth(w)
            doc.setTextWidth(-1)
            layout_size = doc.documentLayout().documentSize()
            h = int(layout_size.height()) + 18
            if layout_size.width() > self.viewport().width():
                h += self.horizontalScrollBar().sizeHint().height()
            self.setFixedHeight(max(120, h))
            self.updateGeometry()
        except Exception:
            self.setFixedSize(self.FIXED_REPORT_WIDTH, 340)
        finally:
            self._fitting_document = False



class _WheelScrollArea(QScrollArea):
    """Scroll area with the same modifier-wheel policy as the table.

    Shift+wheel scrolls horizontally when a horizontal scrollbar exists.
    Ctrl+wheel scrolls vertically faster. Ctrl+Shift+wheel scrolls vertically
    even faster.
    """

    def wheelEvent(self, event):
        mods = event.modifiers()
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        if not shift and not ctrl:
            super().wheelEvent(event)
            return
        delta = event.angleDelta()
        primary = delta.y() if delta.y() else delta.x()
        if primary == 0:
            super().wheelEvent(event)
            return
        if shift and not ctrl:
            bar = self.horizontalScrollBar()
            if bar.maximum() <= bar.minimum():
                super().wheelEvent(event)
                return
            multiplier = 3
        else:
            bar = self.verticalScrollBar()
            multiplier = 16 if (ctrl and shift) else 8
        notches = primary / 120.0
        step = max(1, bar.singleStep())
        amount = int(round(notches * step * multiplier))
        if amount == 0:
            amount = 1 if primary > 0 else -1
        bar.setValue(bar.value() - amount)
        event.accept()



class UnitCosmeticsPanel(QWidget):
    """Read-only selected-unit cosmetics metadata and variable-size preview panel."""

    codexTextSideChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        # The panel is horizontally scrollable; its content size hint must not
        # impose a large minimum width on the outer YAML/data splitter.
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self._ui_zoom_steps = [0.125, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0]
        self._ui_zoom_index = 7
        self._current_row: Mapping[str, Any] | None = None
        self._current_index: CosmeticsIndex | None = None
        self._codex_mode = False
        self._codex_text_side = "right"
        # Resolver results are immutable preview plans/report strings and can be
        # reused while revisiting rows. UnitsView invalidates edited row objects.
        self._resolution_cache: OrderedDict[
            tuple[Any, ...], tuple[CosmeticsReport, tuple[CosmeticPreviewImage, ...]]
        ] = OrderedDict()
        self._last_finalized_layout_signature: tuple | None = None
        self._layout_finalize_timer = QTimer(self)
        self._layout_finalize_timer.setSingleShot(True)
        self._layout_finalize_timer.setInterval(0)
        self._layout_finalize_timer.timeout.connect(self._finalize_visual_size_now)

        self._title = QLabel(self._version_title(), self)
        self._title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._title.setMinimumWidth(0)
        self._title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._title.setStyleSheet("font-weight: bold; padding: 3px;")

        self._zoom_out_btn = QPushButton("−", self)
        self._zoom_out_btn.setFixedWidth(24)
        self._zoom_out_btn.setToolTip("Decrease cosmetic preview image resolution")
        self._zoom_out_btn.clicked.connect(self._zoom_out)
        self._zoom_reset_btn = QPushButton("200%", self)
        self._zoom_reset_btn.setFixedWidth(52)
        self._zoom_reset_btn.setToolTip("Reset cosmetic preview image resolution to 200%")
        self._zoom_reset_btn.clicked.connect(self._zoom_reset)
        self._zoom_in_btn = QPushButton("+", self)
        self._zoom_in_btn.setFixedWidth(24)
        self._zoom_in_btn.setToolTip("Increase cosmetic preview image resolution")
        self._zoom_in_btn.clicked.connect(self._zoom_in)

        checkable_style = "QPushButton:checked{background:#11111b; color:#f2f2f2; border:1px solid #585b70;}"
        self._swap_top_btn = QPushButton("Full view", self)
        self._swap_top_btn.setCheckable(True)
        self._swap_top_btn.setChecked(False)
        self._swap_top_btn.setStyleSheet(checkable_style)
        self._swap_top_btn.setToolTip("Reduced view: show only the selected spritesheet/UFOpedia area and details box")
        self._swap_top_btn.toggled.connect(self._on_swap_top_toggled)

        self._codex_toggle_btn = QPushButton("Spritesheet", self)
        self._codex_toggle_btn.setCheckable(True)
        self._codex_toggle_btn.setChecked(False)
        self._codex_toggle_btn.setStyleSheet(checkable_style)
        self._codex_toggle_btn.setToolTip("Toggle the bottom art area between spritesheet and UFOpedia entries")
        self._codex_toggle_btn.toggled.connect(self._on_codex_toggled)

        self._codex_side_btn = QPushButton("UFO Text: Right", self)
        self._codex_side_btn.setToolTip(
            "Switch image-backed UFOpedia text between the left and right half"
        )
        self._codex_side_btn.clicked.connect(self._toggle_codex_text_side)
        # This control is meaningful only while the UFOpedia view is active.
        # Its selected side remains stored while hidden.
        self._codex_side_btn.hide()

        self._sounds_toggle_btn = QPushButton("Sounds", self)
        self._sounds_toggle_btn.setCheckable(True)
        self._sounds_toggle_btn.setChecked(False)
        self._sounds_toggle_btn.setStyleSheet(checkable_style)
        self._sounds_toggle_btn.setToolTip("Show or hide the selected unit's Move, Aggro, and Death sound player")
        self._sounds_toggle_btn.toggled.connect(self._on_sounds_toggled)

        self._header_wrap = QWidget(self)
        self._header_wrap.setMinimumWidth(0)
        self._header_lay = QHBoxLayout(self._header_wrap)
        self._header_lay.setContentsMargins(0, 0, 0, 0)
        self._header_lay.setSpacing(2)
        self._header_lay.addWidget(self._title, 1)
        self._header_lay.addWidget(self._zoom_out_btn)
        self._header_lay.addWidget(self._zoom_reset_btn)
        self._header_lay.addWidget(self._zoom_in_btn)
        self._header_lay.addWidget(self._codex_toggle_btn)
        self._header_lay.addWidget(self._codex_side_btn)
        self._header_lay.addWidget(self._sounds_toggle_btn)
        self._header_lay.addWidget(self._swap_top_btn)
        self._update_zoom_label()

        self._visual_wrap = QWidget(self)
        self._visual_outer = QVBoxLayout(self._visual_wrap)
        self._visual_outer.setContentsMargins(1, 1, 1, 1)
        self._visual_outer.setSpacing(1)

        self._swap_top_row = QWidget(self._visual_wrap)
        self._swap_top_layout = QHBoxLayout(self._swap_top_row)
        self._swap_top_layout.setContentsMargins(0, 0, 0, 0)
        self._swap_top_layout.setSpacing(1)
        self._swap_top_row.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._swap_top_row.hide()
        self._visual_outer.addWidget(self._swap_top_row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        # Shared player is placed above the artwork viewport after layout creation.
        self._sounds_player = self._make_sounds_player(self._visual_wrap)
        self._sounds_player.hide()
        self._visual_outer.addWidget(
            self._sounds_player, 0,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
        )

        # Primary visual area is intentionally built from nested fixed layout
        # columns instead of a row/column-spanned QGridLayout.  The old grid
        # used Inventory as a multi-row span beside Death/Floorob/Gibs/Spawn.
        # During splitter resize/zoom Qt could temporarily reuse stale cell
        # geometry and paint Death/Floorob over the Inventory card.  Separate
        # sibling columns make that state impossible: the Inventory column and
        # the effect stack never share layout cells.
        self._top_visual_row = QWidget(self._visual_wrap)
        self._top_visual_outer = QHBoxLayout(self._top_visual_row)
        self._top_visual_outer.setContentsMargins(0, 0, 0, 0)
        self._top_visual_outer.setSpacing(4)

        self._left_primary_wrap = QWidget(self._top_visual_row)
        self._left_primary_outer = QVBoxLayout(self._left_primary_wrap)
        self._left_primary_outer.setContentsMargins(0, 0, 0, 0)
        self._left_primary_outer.setSpacing(1)
        self._left_primary_wrap.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._primary_top_row = QWidget(self._left_primary_wrap)
        self._primary_top_outer = QHBoxLayout(self._primary_top_row)
        self._primary_top_outer.setContentsMargins(0, 0, 0, 0)
        self._primary_top_outer.setSpacing(1)
        self._primary_top_row.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        # A/B: Battlescape, Bigob, and optional Gibs bigob vertical stack.
        self._sheet_panel = QWidget(self._primary_top_row)
        self._sheet_layout = QVBoxLayout(self._sheet_panel)
        self._sheet_layout.setContentsMargins(0, 0, 0, 0)
        self._sheet_layout.setSpacing(1)
        self._sheet_panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        # D + E/F/G/H: Inventory column and a completely separate visual-effect
        # stack.  No spanning grid cells are used here.
        self._middle_primary_wrap = QWidget(self._primary_top_row)
        self._middle_primary_outer = QHBoxLayout(self._middle_primary_wrap)
        self._middle_primary_outer.setContentsMargins(0, 0, 0, 0)
        self._middle_primary_outer.setSpacing(1)
        self._middle_primary_wrap.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._inventory_column = QWidget(self._middle_primary_wrap)
        self._inventory_layout = QVBoxLayout(self._inventory_column)
        self._inventory_layout.setContentsMargins(0, 0, 0, 0)
        self._inventory_layout.setSpacing(1)
        self._inventory_column.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._effects_column = QWidget(self._middle_primary_wrap)
        self._effects_layout = QVBoxLayout(self._effects_column)
        self._effects_layout.setContentsMargins(0, 0, 0, 0)
        self._effects_layout.setSpacing(1)
        self._effects_column.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._floor_spawn_row = QWidget(self._effects_column)
        self._floor_spawn_layout = QHBoxLayout(self._floor_spawn_row)
        self._floor_spawn_layout.setContentsMargins(0, 0, 0, 0)
        self._floor_spawn_layout.setSpacing(1)
        self._floor_spawn_row.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._primary_top_outer.addWidget(self._sheet_panel, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._primary_top_outer.addWidget(self._middle_primary_wrap, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._primary_top_outer.addStretch(1)
        self._left_primary_outer.addWidget(self._primary_top_row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        # J: Spritesheet directly under the primary visual block.  It stays in
        # the left primary block, not the weapon/details grid.
        self._sheet_bottom_panel = QWidget(self._left_primary_wrap)
        self._sheet_bottom_layout = QVBoxLayout(self._sheet_bottom_panel)
        self._sheet_bottom_layout.setContentsMargins(0, 0, 0, 0)
        self._sheet_bottom_layout.setSpacing(1)
        self._sheet_bottom_panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._left_primary_outer.addWidget(self._sheet_bottom_panel, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._sheet_bottom_panel.hide()

        # I/K: weapon/item columns and details remain a separate right-side
        # lane so tall weapon lists cannot affect the primary visual stack.
        # Keep the report out of the weapon QGridLayout; a spanning QTextEdit
        # inside that grid forces Qt to distribute its minimum width across the
        # item columns, creating large artificial gaps between weapon cards.
        self._weapon_wrap = QWidget(self._top_visual_row)
        self._weapon_outer = QVBoxLayout(self._weapon_wrap)
        self._weapon_outer.setContentsMargins(0, 0, 0, 0)
        self._weapon_outer.setSpacing(0)
        self._weapon_outer.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self._weapon_grid_host = QWidget(self._weapon_wrap)
        self._weapon_grid = QGridLayout(self._weapon_grid_host)
        self._weapon_grid.setContentsMargins(0, 0, 0, 0)
        self._weapon_grid.setHorizontalSpacing(0)
        self._weapon_grid.setVerticalSpacing(0)
        self._weapon_grid.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        self._weapon_grid_host.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._weapon_outer.addWidget(self._weapon_grid_host, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._weapon_wrap.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._top_visual_outer.addWidget(self._left_primary_wrap, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._top_visual_outer.addWidget(self._weapon_wrap, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._top_visual_outer.addStretch(1)
        self._visual_outer.addWidget(self._top_visual_row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        self._standing_card = _PreviewCard("Battlescape", (64, 80), primary=True, parent=self._sheet_panel)
        self._bigob_card = _PreviewCard("Bigob", (48, 72), parent=self._sheet_panel)
        self._gib_bigob_card = _PreviewCard("Gibs bigob", (48, 72), parent=self._sheet_panel)
        self._sheet_card = _PreviewCard("Spritesheet", (384, 320), parent=self._sheet_bottom_panel)
        # UFOpedia cards live in the bottom visual lane with the spritesheet.
        # v88/v89 tried moving this panel into the Inventory and Battlescape
        # lanes; that displaced existing art and broke Reduced View.  Keep the
        # layout lane stable and fix sizing inside the UFOpedia card itself.
        self._codex_panel = QWidget(self._sheet_bottom_panel)
        self._codex_layout = QVBoxLayout(self._codex_panel)
        self._codex_layout.setContentsMargins(0, 0, 0, 0)
        self._codex_layout.setSpacing(4)
        self._codex_panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # v83: UFOpedia entries are dynamic and article-based.  More than two
        # articles can be connected to a unit, and duplicate image_id values are
        # allowed because each article can resolve different language text.
        self._codex_cards: list[_PreviewCard] = []
        self._codex_texts: list[QTextEdit] = []
        self._codex_panel.hide()
        self._inventory_card = _PreviewCard("Inventory", INVENTORY_PREVIEW_SIZE, primary=True, parent=self._inventory_column)
        self._death_card = _PreviewCard("Death animation", (384, 160), parent=self._effects_column)
        self._floor_card = _PreviewCard("Floorob", (48, 60), parent=self._floor_spawn_row)
        self._gib_floor_card = _PreviewCard("Gibs", (48, 60), parent=self._floor_spawn_row)
        self._spawn_card = _PreviewCard("Spawn", (64, 80), parent=self._floor_spawn_row)
        self._gib_card = _PreviewCard("Gibs death", (384, 160), parent=self._effects_column)

        self._sheet_layout.addWidget(self._standing_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._sheet_layout.addWidget(self._bigob_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._sheet_layout.addWidget(self._gib_bigob_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._sheet_layout.addStretch(1)
        self._inventory_layout.addWidget(self._inventory_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._inventory_layout.addStretch(1)
        self._effects_layout.addWidget(self._death_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._floor_spawn_layout.addWidget(self._floor_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._floor_spawn_layout.addWidget(self._gib_floor_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._floor_spawn_layout.addWidget(self._spawn_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._floor_spawn_layout.addStretch(1)
        self._effects_layout.addWidget(self._floor_spawn_row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._effects_layout.addWidget(self._gib_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._effects_layout.addStretch(1)
        self._middle_primary_outer.addWidget(self._inventory_column, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._middle_primary_outer.addWidget(self._effects_column, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._middle_primary_outer.addStretch(1)
        self._sheet_bottom_layout.addWidget(self._sheet_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._sheet_bottom_layout.addWidget(self._codex_panel, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        self._static_cards = [
            self._standing_card, self._bigob_card, self._gib_bigob_card, self._sheet_card,
            self._inventory_card, self._death_card, self._floor_card,
            self._gib_floor_card, self._spawn_card, self._gib_card,
        ]

        self._dynamic_cards: list[_PreviewCard] = []
        self._weapon_header_labels: list[QLabel] = []
        self._visible_cards: list[tuple[str, _PreviewCard]] = []

        self._visual_scroll = _WheelScrollArea(self)
        self._visual_scroll.setWidget(self._visual_wrap)
        self._visual_scroll.setWidgetResizable(False)
        self._visual_scroll.setMinimumHeight(320)
        self._visual_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._visual_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._visual_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        # Details uses the same bordered-card treatment as image previews and
        # keeps a small gap from adjacent weapon/image boxes.
        self._weapon_outer.setSpacing(4)
        self._details_card = QFrame(self._weapon_wrap)
        self._details_card.setFixedWidth(_NoWheelTextEdit.DETAILS_PANEL_WIDTH)
        self._details_card.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._details_card.setObjectName("detailsCard")
        self._details_card.setFrameShape(QFrame.Shape.StyledPanel)
        self._details_card.setStyleSheet(
            "QFrame#detailsCard { background:#1e1e2e; border:1px solid #b8b8b8; }"
        )
        self._details_layout = QVBoxLayout(self._details_card)
        self._details_layout.setContentsMargins(1, 1, 1, 1)
        self._details_layout.setSpacing(1)
        self._details_header = QWidget(self._details_card)
        self._details_header.setFixedWidth(_NoWheelTextEdit.FIXED_REPORT_WIDTH)
        self._details_header_layout = QHBoxLayout(self._details_header)
        self._details_header_layout.setContentsMargins(0, 0, 0, 0)
        self._details_header_layout.setSpacing(2)
        self._details_title = QLabel("Details", self._details_header)
        self._details_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._details_title.setStyleSheet("font-weight:bold; font-size:7pt; color:#f2f2f2; background:#1e1e2e;")
        self._details_font_dec_btn = QPushButton("−", self._details_header)
        self._details_font_inc_btn = QPushButton("+", self._details_header)
        for button in (self._details_font_dec_btn, self._details_font_inc_btn):
            button.setFixedSize(24, 22)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._details_font_dec_btn.setToolTip("Decrease Details font size")
        self._details_font_inc_btn.setToolTip("Increase Details font size")
        self._details_font_dec_btn.clicked.connect(lambda: self._adjust_details_font_size(-1))
        self._details_font_inc_btn.clicked.connect(lambda: self._adjust_details_font_size(1))
        self._details_header_layout.addWidget(self._details_title, 1)
        self._details_header_layout.addWidget(self._details_font_dec_btn)
        self._details_header_layout.addWidget(self._details_font_inc_btn)
        self._details_header_bar = QFrame(self._details_card)
        self._details_header_bar.setFrameShape(QFrame.Shape.NoFrame)
        self._details_header_bar.setFixedHeight(1)
        self._details_header_bar.setStyleSheet("background:#d0d0d0; border:0px;")
        self._report = _NoWheelTextEdit(self._details_card)
        self._report.setReadOnly(True)
        self._report.setAcceptRichText(True)
        self._report.setMinimumHeight(120)
        self._report.setFixedWidth(_NoWheelTextEdit.FIXED_REPORT_WIDTH)
        self._report.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._report.setStyleSheet("background:#1e1e2e; color:#cdd6f4; font-family:'Courier New',monospace; border:0px;")
        self._details_legend = QLabel("", self._details_card)
        self._details_legend.setTextFormat(Qt.TextFormat.RichText)
        self._details_legend.setWordWrap(True)
        self._details_legend.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._details_legend.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        self._details_legend.setFixedWidth(_NoWheelTextEdit.FIXED_REPORT_WIDTH)
        self._details_legend.setStyleSheet("padding:2px; background:#1e1e2e; color:#cdd6f4;")
        self._details_legend.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
            | Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._details_legend.setOpenExternalLinks(False)
        self._details_legend.setToolTip(
            "Click a source file to open it; if unavailable, its folder is opened."
        )
        self._details_legend.linkActivated.connect(open_legend_source_link)
        from .source_navigation import legend_context
        legend_context(self._details_legend)
        self._details_legend.hide()
        report_font = self._report.font()
        report_font.setFamily("Courier New")
        report_font.setPointSize(9)
        self._report.setFont(report_font)
        legend_font = self._details_legend.font()
        legend_font.setPointSize(8)
        self._details_legend.setFont(legend_font)
        self._details_layout.addWidget(self._details_header)
        self._details_layout.addWidget(self._details_header_bar)
        self._details_layout.addWidget(self._report)
        self._details_layout.addWidget(self._details_legend)
        self._details_card.hide()
        self._weapon_outer.addWidget(self._details_card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self._visual_outer.removeWidget(self._sounds_player)
        from .floating_sounds import FloatingSounds
        self._floating_sounds=FloatingSounds(self,self._sounds_player,lambda:self._sounds_toggle_btn.isChecked())
        lay.addWidget(self._header_wrap)
        lay.addWidget(self._visual_scroll, 1)
        self.setLayout(lay)

        self.clear()

    def _apply_details_font_size(self, point_size: int) -> None:
        try:
            previous_horizontal = self._visual_scroll.horizontalScrollBar().value()
            previous_vertical = self._visual_scroll.verticalScrollBar().value()
        except Exception:
            previous_horizontal = 0
            previous_vertical = 0
        point_size = max(6, min(18, int(point_size)))
        font = self._report.font()
        font.setFamily("Courier New")
        font.setPointSize(point_size)
        self._report.setFont(font)
        legend_font = self._details_legend.font()
        legend_font.setPointSize(max(6, point_size - 1))
        self._details_legend.setFont(legend_font)
        self._fit_report_height_to_contents()
        if self._details_legend.isVisible():
            self._details_legend.setFixedWidth(_NoWheelTextEdit.FIXED_REPORT_WIDTH)
            self._details_legend.adjustSize()
        self._details_header.setVisible(True)
        self._details_font_dec_btn.setVisible(True)
        self._details_font_inc_btn.setVisible(True)
        self._details_font_dec_btn.raise_()
        self._details_font_inc_btn.raise_()
        self._refresh_details_geometry_after_font_change()
        self._restore_visual_scroll_soon(previous_horizontal, previous_vertical)

    def _refresh_details_geometry_after_font_change(self) -> None:
        """Reflow only the fixed-width Details lane after a font change.

        A font change alters the report's content height, but must not invalidate
        every image-card layout or allow Details to contribute a new width hint.
        Keeping the existing canvas width prevents neighboring image boxes from
        shifting while the right-hand lane grows or shrinks vertically.
        """
        self._details_card.setFixedWidth(_NoWheelTextEdit.DETAILS_PANEL_WIDTH)
        self._details_header.setFixedWidth(_NoWheelTextEdit.FIXED_REPORT_WIDTH)
        self._details_header_bar.setFixedWidth(_NoWheelTextEdit.FIXED_REPORT_WIDTH)
        self._report.setFixedWidth(_NoWheelTextEdit.FIXED_REPORT_WIDTH)
        self._details_legend.setFixedWidth(_NoWheelTextEdit.FIXED_REPORT_WIDTH)
        for layout in (self._details_layout, self._weapon_outer, self._visual_outer):
            layout.invalidate()
            layout.activate()
        for widget in (
            self._details_header,
            self._details_header_bar,
            self._report,
            self._details_legend,
            self._details_card,
            self._weapon_wrap,
            self._top_visual_row,
            self._visual_wrap,
        ):
            widget.updateGeometry()
        current_width = max(1, self._visual_wrap.width())
        height_hint = max(180, self._visual_outer.sizeHint().height() + 8)
        self._visual_wrap.setMinimumHeight(height_hint)
        self._visual_wrap.resize(current_width, height_hint)
        self._visual_scroll.widget().updateGeometry()
        self._last_finalized_layout_signature = self._visual_layout_signature()

    def _adjust_details_font_size(self, delta: int) -> None:
        current = self._report.font().pointSize()
        if current <= 0:
            current = 9
        self._apply_details_font_size(current + int(delta))

    def _ui_zoom(self) -> float:
        return float(self._ui_zoom_steps[self._ui_zoom_index])

    def _update_zoom_label(self) -> None:
        pct = int(round(self._ui_zoom() * 100))
        self._zoom_reset_btn.setText(f"{pct}%")

    def _zoom_out(self) -> None:
        if self._ui_zoom_index > 0:
            self._ui_zoom_index -= 1
            self._update_zoom_label()
            self._refresh_current_unit_after_zoom()

    def _zoom_in(self) -> None:
        if self._ui_zoom_index < len(self._ui_zoom_steps) - 1:
            self._ui_zoom_index += 1
            self._update_zoom_label()
            self._refresh_current_unit_after_zoom()

    def _zoom_reset(self) -> None:
        if self._ui_zoom_index != 7:
            self._ui_zoom_index = 7
            self._update_zoom_label()
            self._refresh_current_unit_after_zoom()

    def _refresh_current_unit_after_zoom(self) -> None:
        if self._current_row is not None and self._current_index is not None:
            self.set_unit(self._current_row, self._current_index)

    def invalidate_resolution_cache(self, rows=None) -> None:
        """Invalidate all or selected row-object Visuals resolver entries."""
        if rows is None:
            self._resolution_cache.clear()
            self._last_finalized_layout_signature = None
            return
        row_ids = {id(row) for row in rows if row is not None}
        if not row_ids:
            return
        self._resolution_cache = OrderedDict(
            (key, value) for key, value in self._resolution_cache.items()
            if key[1] not in row_ids
        )

    def _resolution_cache_key(self, row: Mapping[str, Any],
                              index: CosmeticsIndex) -> tuple[Any, ...]:
        return (
            id(index),
            id(row),
            bool(self._codex_mode),
            str(current_cosmetics_language(index) or ""),
        )

    def _resolved_content_for_row(self, row: Mapping[str, Any],
                                  index: CosmeticsIndex) -> tuple[CosmeticsReport, list[CosmeticPreviewImage]]:
        key = self._resolution_cache_key(row, index)
        cached = self._resolution_cache.get(key)
        if cached is not None:
            self._resolution_cache.move_to_end(key)
            return cached[0], list(cached[1])
        report_data = cosmetics_report_data_for_row(index, row)
        previews = tuple(cosmetics_previews_for_row(
            index, row,
            include_sheet=not self._codex_mode,
            include_codex=self._codex_mode,
        ))
        self._resolution_cache[key] = (report_data, previews)
        self._resolution_cache.move_to_end(key)
        while len(self._resolution_cache) > 512:
            self._resolution_cache.popitem(last=False)
        return report_data, list(previews)

    def _on_swap_top_toggled(self, checked: bool) -> None:
        self._swap_top_btn.setText('Reduced view' if checked else 'Full view')
        self._apply_swap_top_layout()
        self._finalize_visual_size()

    def _on_sounds_toggled(self, checked: bool) -> None:
        self._sounds_player.setVisible(bool(checked))
        self._sounds_player.set_panel_active(bool(checked))
        if not checked:
            self._sounds_player.stop()
        elif self._current_row is not None and self._current_index is not None:
            self._sounds_player.set_unit(self._current_row, self._current_index)
        self._finalize_visual_size()

    def codex_text_side(self) -> str:
        return self._codex_text_side

    def set_codex_text_side(self, side: str, *, emit: bool = False) -> None:
        normalized = "left" if str(side or "").strip().lower() == "left" else "right"
        changed = normalized != self._codex_text_side
        self._codex_text_side = normalized
        self._codex_side_btn.setText(f"UFO Text: {normalized.title()}")
        for card in getattr(self, "_codex_cards", []):
            card.set_codex_text_side(normalized)
        if changed:
            self._finalize_visual_size()
            if emit:
                self.codexTextSideChanged.emit(normalized)

    def _toggle_codex_text_side(self) -> None:
        target = "left" if self._codex_text_side == "right" else "right"
        self.set_codex_text_side(target, emit=True)

    def _on_codex_toggled(self, checked: bool) -> None:
        self._codex_mode = bool(checked)
        self._codex_side_btn.setVisible(bool(checked))
        self._codex_toggle_btn.setText("UFOpedia" if checked else "Spritesheet")
        if self._current_row is not None and self._current_index is not None:
            self.set_unit(self._current_row, self._current_index)

    def _apply_swap_top_layout(self) -> None:
        # Keep widgets in their normal layout locations. The toggle hides every
        # non-sheet/details preview instead of moving widgets between layouts.
        self._apply_sheet_details_only_visibility()

    def _card_is_normally_shown(self, card: _PreviewCard | None) -> bool:
        """Return the card's own intended visibility, ignoring hidden parents.

        QWidget.isVisible() becomes False when a parent container is hidden.
        The Sheet/Details toggle hides whole containers, so using isVisible()
        while toggling back off makes cards such as Bigob/Inventory/Floorob
        look unavailable and keeps their parent containers hidden.  isHidden()
        tracks only whether that specific card was explicitly hidden by
        _reset_visual_grid()/set_unit(), which is the visibility state we need
        to restore.
        """
        return card is not None and not card.isHidden()

    def _apply_sheet_details_only_visibility(self) -> None:
        details_only = bool(getattr(self, "_swap_top_btn", None) and self._swap_top_btn.isChecked())
        if hasattr(self, "_swap_top_row"):
            self._swap_top_row.hide()

        # UFOpedia is a bottom-lane page, like the spritesheet.  Reduced View
        # should not keep the Battlescape/Bigob lane alive just because
        # UFOpedia is visible; that was the v89 regression that left those
        # images showing in Reduced View.
        codex_was_shown = any(self._card_is_normally_shown(card) for card in getattr(self, "_codex_cards", []))
        sheet_was_shown = (
            self._card_is_normally_shown(getattr(self, "_sheet_card", None))
            or codex_was_shown
        )
        primary_stack_was_shown = (
            self._card_is_normally_shown(getattr(self, "_standing_card", None))
            or self._card_is_normally_shown(getattr(self, "_bigob_card", None))
            or self._card_is_normally_shown(getattr(self, "_gib_bigob_card", None))
        )
        middle_stack_was_shown = (
            self._card_is_normally_shown(getattr(self, "_inventory_card", None))
            or self._card_is_normally_shown(getattr(self, "_death_card", None))
            or self._card_is_normally_shown(getattr(self, "_floor_card", None))
            or self._card_is_normally_shown(getattr(self, "_spawn_card", None))
            or self._card_is_normally_shown(getattr(self, "_gib_card", None))
        )
        floor_spawn_was_shown = (
            self._card_is_normally_shown(getattr(self, "_floor_card", None))
            or self._card_is_normally_shown(getattr(self, "_spawn_card", None))
        )
        details_was_shown = bool(getattr(self, "_report", None) and self._report.toPlainText().strip())

        if not details_only:
            # Normal mode: restore every container from the cards' explicit
            # visibility state.  Do not use card.isVisible() here because a
            # hidden parent container would make the restoration self-locking.
            if hasattr(self, "_sheet_panel"):
                self._sheet_panel.setVisible(primary_stack_was_shown)
            if hasattr(self, "_middle_primary_wrap"):
                self._middle_primary_wrap.setVisible(middle_stack_was_shown)
            if hasattr(self, "_floor_spawn_row"):
                self._floor_spawn_row.setVisible(floor_spawn_was_shown)
            if hasattr(self, "_weapon_grid_host"):
                self._weapon_grid_host.setVisible(True)
            if hasattr(self, "_sounds_player"):
                self._sounds_player.setVisible(bool(self._sounds_toggle_btn.isChecked()))
            if hasattr(self, "_sheet_bottom_panel"):
                self._sheet_bottom_panel.setVisible(sheet_was_shown)
            if hasattr(self, "_details_card"):
                self._details_card.setVisible(details_was_shown)
            return

        # Reduced View: leave the active spritesheet/UFOpedia bottom page and
        # details report visible, hide every other preview container.  The
        # individual cards are not hidden, so normal-mode state can be restored
        # exactly.
        if hasattr(self, "_sheet_panel"):
            self._sheet_panel.hide()
        if hasattr(self, "_middle_primary_wrap"):
            self._middle_primary_wrap.hide()
        if hasattr(self, "_floor_spawn_row"):
            self._floor_spawn_row.hide()
        if hasattr(self, "_weapon_grid_host"):
            self._weapon_grid_host.hide()
        if hasattr(self, "_sounds_player"):
            # Reduced View never changes the Sounds toggle or playback state.
            self._sounds_player.setVisible(bool(self._sounds_toggle_btn.isChecked()))
        if hasattr(self, "_sheet_bottom_panel"):
            self._sheet_bottom_panel.setVisible(sheet_was_shown)
        if hasattr(self, "_details_card"):
            self._details_card.setVisible(details_was_shown)

    def _make_sounds_player(self,parent):
        return UnitSoundsPlayer(parent)

    def _version_title(self) -> str:
        return (
            f"Visuals  | resolver {COSMETICS_PATCH_VERSION}"
            f" | panel {UNIT_COSMETICS_PANEL_PATCH_VERSION}"
            f" | save {ROUNDTRIP_PATCH_VERSION}"
        )

    def _reset_visual_grid(self) -> None:
        for card in getattr(self, "_static_cards", []):
            card.hide()
        for card in getattr(self, "_dynamic_cards", []):
            card.hide()
        for card in getattr(self, "_codex_cards", []):
            card.hide()
        for text in getattr(self, "_codex_texts", []):
            text.hide()
        while self._weapon_grid.count():
            item = self._weapon_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
        for label in getattr(self, "_weapon_header_labels", []):
            label.hide()
        self._visible_cards = []
        if hasattr(self, "_sheet_bottom_panel"):
            self._sheet_bottom_panel.hide()
        if hasattr(self, "_codex_panel"):
            self._codex_panel.hide()
        if hasattr(self, "_floor_spawn_row"):
            self._floor_spawn_row.hide()
        if hasattr(self, "_details_card"):
            self._details_card.hide()
        if hasattr(self, "_swap_top_row"):
            self._swap_top_row.hide()

    def _add_card(self, card: _PreviewCard, preview: CosmeticPreviewImage | None, row: int, col: int,
                  rowspan: int = 1, colspan: int = 1, *, fallback_title: str = "") -> None:
        # The row/column arguments are retained for call-site compatibility, but
        # primary cards are no longer inserted into a QGridLayout.  They already
        # live in fixed sibling columns created in __init__.
        card.set_ui_zoom(self._ui_zoom())
        card.set_compact_title(False)
        card.set_preview(preview, fallback_title=fallback_title)
        card.setVisible(True)
        if card in (getattr(self, "_floor_card", None), getattr(self, "_gib_floor_card", None),
                    getattr(self, "_spawn_card", None)):
            self._floor_spawn_row.setVisible(True)
        slot = getattr(preview, "slot", "") if preview is not None else fallback_title.lower().replace(" ", "_")
        self._visible_cards.append((slot or fallback_title, card))

    def _add_weapon_card(self, card: _PreviewCard, preview: CosmeticPreviewImage | None, row: int, col: int,
                         *, fallback_title: str = "") -> None:
        card.set_ui_zoom(self._ui_zoom())
        card.set_compact_title(True)
        card.set_preview(preview, fallback_title=fallback_title)
        card.setVisible(True)
        self._weapon_grid.addWidget(card, row, col, 1, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        slot = getattr(preview, "slot", "") if preview is not None else fallback_title.lower().replace(" ", "_")
        self._visible_cards.append((slot or fallback_title, card))

    def _ensure_weapon_header_count(self, count: int) -> None:
        while len(self._weapon_header_labels) < count:
            label = QLabel("", self._weapon_grid_host)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            label.setWordWrap(True)
            label.setContentsMargins(0, 0, 0, 0)
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.TextSelectableByKeyboard)
            label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
            self._weapon_header_labels.append(label)

    def _add_weapon_header(self, col: int, text: str) -> None:
        if not text:
            return
        self._ensure_weapon_header_count(col + 1)
        label = self._weapon_header_labels[col]
        pt = 6
        label.setStyleSheet(f"font-weight: normal; font-size: {pt}pt; padding:0px; margin:0px; border:0px;")
        # Keep headers as close as possible to the native 32px item cards.  The
        # text wraps inside this width instead of widening weapon columns.
        header_w = 51
        label.setFixedWidth(header_w)
        label.setMaximumWidth(header_w)
        wrapped = _wrap_label_text(text, max_chars=56)
        label.setText(wrapped)
        label.adjustSize()
        line_h = max(8, label.fontMetrics().height())
        # If the header is a simple one-line label, keep row 0 short so there
        # is not a visible gap above the first item image.  Longer labels still
        # get room to wrap inside the narrow column.
        if "\u200b" not in wrapped and " " not in (text or "") and len(text or "") <= 14:
            label.setFixedHeight(line_h + 1)
        else:
            label.setMinimumHeight(max(line_h + 1, min(label.sizeHint().height(), line_h * 3)))
        label.setVisible(True)
        self._weapon_grid.setColumnMinimumWidth(col, 0)
        self._weapon_grid.setColumnStretch(col, 0)
        self._weapon_grid.addWidget(label, 0, col, 1, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

    def _show_left_card(self, card: _PreviewCard, preview: CosmeticPreviewImage | None, *, fallback_title: str = "") -> None:
        card.set_ui_zoom(self._ui_zoom())
        card.set_compact_title(False)
        card.set_preview(preview, fallback_title=fallback_title)
        card.setVisible(True)
        slot = getattr(preview, "slot", "") if preview is not None else fallback_title.lower().replace(" ", "_")
        self._visible_cards.append((slot or fallback_title, card))

    def _show_bottom_sheet_card(self, preview: CosmeticPreviewImage | None, *, fallback_title: str = "Spritesheet") -> None:
        self._sheet_bottom_panel.setVisible(True)
        self._codex_panel.hide()
        self._sheet_card.set_ui_zoom(self._ui_zoom())
        self._sheet_card.set_compact_title(False)
        self._sheet_card.set_preview(preview, fallback_title=fallback_title)
        self._sheet_card.setVisible(True)
        slot = getattr(preview, "slot", "") if preview is not None else fallback_title.lower().replace(" ", "_")
        self._visible_cards.append((slot or fallback_title, self._sheet_card))

    def _ensure_codex_card_count(self, count: int) -> None:
        while len(self._codex_cards) < count:
            card = _PreviewCard("UFOpedia", UFOPEDIA_PREVIEW_SIZE, parent=self._codex_panel)
            card.set_ui_zoom(self._ui_zoom())
            card.set_codex_text_side(self._codex_text_side)
            text = QTextEdit(self._codex_panel)
            text.setReadOnly(True)
            text.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.TextSelectableByKeyboard)
            text.setAcceptRichText(False)
            text.hide()
            # Do not cap UFOpedia card width here.  set_preview/_apply_card_size
            # fixes the real rendered size after zoom and pixmap scaling.
            self._codex_cards.append(card)
            self._codex_texts.append(text)
            self._codex_layout.addWidget(card, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self._codex_layout.setAlignment(card, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

    def _restore_visual_scroll_soon(self, horizontal: int, vertical: int) -> None:
        """Restore both Visuals scroll axes after the rebuilt layout settles."""
        def restore() -> None:
            try:
                hbar = self._visual_scroll.horizontalScrollBar()
                vbar = self._visual_scroll.verticalScrollBar()
                hbar.setValue(max(hbar.minimum(), min(int(horizontal), hbar.maximum())))
                vbar.setValue(max(vbar.minimum(), min(int(vertical), vbar.maximum())))
            except Exception:
                pass

        QTimer.singleShot(0, restore)
        QTimer.singleShot(25, restore)

    def _show_bottom_codex_cards(self, codex_previews: list[CosmeticPreviewImage]) -> None:
        self._sheet_card.hide()
        previews = [p for p in codex_previews if p is not None]
        self._ensure_codex_card_count(len(previews))
        shown = False
        for idx, (card, text) in enumerate(zip(self._codex_cards, self._codex_texts)):
            text.hide()
            if idx >= len(previews):
                card.hide()
                continue
            preview = previews[idx]
            card.set_ui_zoom(self._ui_zoom())
            card.set_codex_text_side(self._codex_text_side)
            card.set_compact_title(False)
            card.set_preview(preview, fallback_title=f"UFOpedia {idx + 1}")
            card.show()
            shown = True
            slot = getattr(preview, "slot", "") if preview is not None else f"codex_{idx + 1}"
            self._visible_cards.append((slot or f"codex_{idx + 1}", card))
        self._codex_panel.setVisible(shown)
        self._sheet_bottom_panel.setVisible(shown)
        if shown:
            # Keep UFOpedia in the bottom page lane without the v88/v89 width
            # caps or lane moves.  The generated cards now own their final size.
            self._codex_panel.setMinimumWidth(0)
            self._codex_panel.setMaximumWidth(16777215)
            self._codex_layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self._sheet_bottom_panel.updateGeometry()


    def _ensure_dynamic_card_count(self, count: int) -> None:
        while len(self._dynamic_cards) < count:
            card = _PreviewCard("", (64, 96), parent=self._weapon_grid_host)
            card.set_ui_zoom(self._ui_zoom())
            self._dynamic_cards.append(card)

    def _fit_report_height_to_contents(self) -> None:
        if hasattr(self, "_report") and hasattr(self._report, "fit_height_to_document"):
            self._report.fit_height_to_document()

    def _visual_layout_signature(self) -> tuple:
        visible_cards = tuple(
            (slot, card.width(), card.height())
            for slot, card in self._visible_cards
            if card.isVisible()
        )
        return (
            visible_cards,
            bool(self._details_card.isVisible()),
            self._details_card.width() if self._details_card.isVisible() else 0,
            self._details_card.height() if self._details_card.isVisible() else 0,
            bool(self._codex_panel.isVisible()),
            bool(self._sheet_bottom_panel.isVisible()),
            bool(self._swap_top_btn.isChecked()),
        )

    def _finalize_visual_size(self) -> None:
        """Coalesce geometry work and skip identical layout structures."""
        signature = self._visual_layout_signature()
        if signature == self._last_finalized_layout_signature:
            # Card contents changed but their visible structure and dimensions
            # did not. Avoid invalidating/activating every nested layout.
            self._visual_scroll.widget().updateGeometry()
            return
        self._layout_finalize_timer.start()

    def _finalize_visual_size_now(self) -> None:
        # Activate every nested layout explicitly after row/zoom changes.  This
        # prevents stale child geometries during splitter resize, and because
        # the primary cards are now in separate sibling columns there are no
        # overlapping grid cells to reuse.
        layouts = [
            self._sheet_layout,
            self._inventory_layout,
            self._floor_spawn_layout,
            self._effects_layout,
            self._middle_primary_outer,
            self._primary_top_outer,
            self._sheet_bottom_layout,
            self._codex_layout,
            self._details_layout,
            self._swap_top_layout,
            self._left_primary_outer,
            self._sounds_player.layout(),
            self._weapon_grid,
            self._weapon_outer,
            self._top_visual_outer,
            self._visual_outer,
        ]
        for layout in layouts:
            layout.invalidate()
        for layout in layouts:
            layout.activate()
        for widget in (
            self._sheet_panel,
            self._inventory_column,
            self._floor_spawn_row,
            self._effects_column,
            self._middle_primary_wrap,
            self._primary_top_row,
            self._sheet_bottom_panel,
            self._codex_panel,
            self._details_card,
            self._swap_top_row,
            self._left_primary_wrap,
            self._sounds_player,
            self._weapon_grid_host,
            self._weapon_wrap,
            self._top_visual_row,
            self._visual_wrap,
        ):
            widget.updateGeometry()
        hint = self._visual_wrap.sizeHint()
        self._visual_wrap.setMinimumSize(max(1, hint.width() + 8), max(180, hint.height() + 8))
        self._visual_wrap.resize(max(1, hint.width() + 8), max(180, hint.height() + 8))
        self._visual_wrap.adjustSize()
        self._visual_scroll.widget().updateGeometry()
        self._last_finalized_layout_signature = self._visual_layout_signature()

    def clear(self) -> None:
        self._title.setText(self._version_title())
        self._report.clear()
        self._sounds_player.clear()
        self._reset_visual_grid()
        self._show_left_card(self._standing_card, None, fallback_title="Battlescape")
        self._add_card(self._inventory_card, None, 0, 0, 3, 1, fallback_title="Inventory")
        self._add_card(self._death_card, None, 0, 1, 1, 2, fallback_title="Death animation")
        self._add_card(self._floor_card, None, 1, 1, 1, 1, fallback_title="Floorob")
        self._add_card(self._spawn_card, None, 1, 2, 1, 1, fallback_title="Spawn")
        self._add_card(self._gib_card, None, 2, 1, 1, 2, fallback_title="Gibs death")
        self._apply_swap_top_layout()
        self._finalize_visual_size()

    @timed_action('visual_panel',ready=True)
    def set_unit(self, row: Mapping[str, Any] | None, index: CosmeticsIndex | None) -> None:
        try:
            previous_horizontal = self._visual_scroll.horizontalScrollBar().value()
            previous_vertical = self._visual_scroll.verticalScrollBar().value()
        except Exception:
            previous_horizontal = 0
            previous_vertical = 0
        self._current_row = row
        self._current_index = index
        self._title.setText(self._version_title())
        if row and index is not None:
            report_data, previews = self._resolved_content_for_row(row, index)
        else:
            report_data, previews = CosmeticsReport(), []
        sounds_open = bool(self._sounds_toggle_btn.isChecked())
        self._sounds_player.setVisible(sounds_open)
        self._sounds_player.set_panel_active(sounds_open)
        if sounds_open:self._sounds_player.set_unit(row, index)
        self._reset_visual_grid()

        standing = _pop_first_by_slot(previews, "standing", "standing")
        inventory = _pop_first_by_slot(previews, "inventory", "inventory", "armor preview")
        death_anim = _pop_first_by_slot(previews, "death_animation", "death animation")
        gib_death = _pop_first_by_slot(previews, "gib_death", "gibs death", "gib death")
        # Backward-compatible fallback if an older resolver still emits one combined death slot.
        if death_anim is None:
            death_anim = _pop_first_by_slot(previews, "death", "death")
        sheet = _pop_first_by_slot(previews, "battlescape_sheet", "battlescape")
        codex_previews = [
            p for p in previews
            if getattr(p, "layout_group", "") == "codex"
            or str(getattr(p, "slot", "")).startswith("codex_")
        ]
        previews = [p for p in previews if p not in codex_previews]
        bigob = _pop_first_by_slot(previews, "corpse_bigob", "bigob", "corpse item")
        gib_bigob = _pop_first_by_slot(previews, "gib_bigob", "gibs bigob", "gib bigob")
        floorob = _pop_first_by_slot(previews, "floor_object", "floorob", "battlefield corpse")
        gib_floorob = _pop_first_by_slot(previews, "gib_floor_object", "gibs floorob", "gib floorob")
        spawn = _pop_first_by_slot(previews, "spawn_unit", "spawn")

        # v34 A-K layout:
        #   A/B = Battlescape/Bigob/Gibs-bigob left stack.
        #   D = Inventory spanning the E/F/G/H stack height.
        #   E/F/G/H = Death, Floorob, Gibs, Spawn to the right of Inventory.
        #   J = Spritesheet directly below the primary block, never below I/K.
        #   I/K = weapon/item columns and graphical details in a separate right grid.
        self._show_left_card(self._standing_card, standing, fallback_title="Battlescape")

        if _has_direct_image(bigob):
            self._show_left_card(self._bigob_card, bigob, fallback_title="Bigob")
        if _has_direct_image(gib_bigob):
            # The regular corpse gibs BIGOB sits directly beneath Bigob.
            self._show_left_card(self._gib_bigob_card, gib_bigob, fallback_title="Gibs bigob")

        # Only the active bottom-art page is rendered. This avoids loading a
        # large spritesheet while the UFOpedia page is selected, and vice versa.
        if self._codex_mode:
            self._show_bottom_codex_cards(codex_previews)
        elif sheet is not None and _has_direct_image(sheet):
            self._show_bottom_sheet_card(sheet, fallback_title="Spritesheet")

        self._add_card(self._inventory_card, inventory, 0, 0, 3, 1, fallback_title="Inventory")
        if _has_direct_image(death_anim):
            self._add_card(self._death_card, death_anim, 0, 1, 1, 2, fallback_title="Death animation")

        floor_shown = _has_direct_image(floorob)
        gib_floor_shown = _has_direct_image(gib_floorob)
        spawn_shown = _has_direct_image(spawn)
        under_death_col = 1
        if floor_shown:
            self._add_card(self._floor_card, floorob, 1, under_death_col, fallback_title="Floorob")
            under_death_col += 1
        if gib_floor_shown:
            # The regular gibs FLOOROB sits immediately to the right of Floorob.
            self._add_card(self._gib_floor_card, gib_floorob, 1, under_death_col, fallback_title="Gibs")
            under_death_col += 1
        if spawn_shown:
            self._add_card(self._spawn_card, spawn, 1, under_death_col, fallback_title="Spawn")

        if gib_death is not None:
            self._add_card(self._gib_card, gib_death, 2, 1, 1, 2, fallback_title="Gibs death")

        weapon_previews = [
            p for p in previews
            if getattr(p, "layout_group", "") == "weapon"
            or str(getattr(p, "slot", "")).startswith(("weapon_col_", "builtin_weapons", "melee_weapon"))
        ]
        leftover = [p for p in previews if p not in weapon_previews]

        weapon_previews = [p for p in weapon_previews if not _is_unavailable(p) or getattr(self,'_retain_unavailable_references',False)]
        weapon_previews.sort(key=lambda p: (
            getattr(p, "layout_col", 99) if getattr(p, "layout_col", -1) >= 0 else 99,
            getattr(p, "layout_row", 99) if getattr(p, "layout_row", -1) >= 0 else 99,
            getattr(p, "title", ""),
        ))
        self._ensure_dynamic_card_count(len(weapon_previews) + len(leftover))

        # Weapon/item columns live in a separate grid to the right of the
        # primary/spritesheet lane.  Column headers are rendered once, and item
        # cards use item names as their own titles.
        used_dynamic = 0
        header_seen: set[int] = set()
        max_weapon_row = 0
        max_weapon_col = 0
        for preview in weapon_previews:
            card = self._dynamic_cards[used_dynamic]
            used_dynamic += 1
            col = getattr(preview, "layout_col", -1)
            row_i = getattr(preview, "layout_row", -1)
            if col < 0:
                col = used_dynamic - 1
            if row_i < 0:
                row_i = 0
            header = getattr(preview, "column_header", "") or ""
            if col not in header_seen and header:
                self._add_weapon_header(col, header)
                header_seen.add(col)
            # Row 0 is reserved for headers when present.
            grid_row = row_i + 1
            self._add_weapon_card(card, preview, grid_row, col, fallback_title=preview.title)
            max_weapon_row = max(max_weapon_row, grid_row)
            max_weapon_col = max(max_weapon_col, col)

        for preview in leftover:
            if _is_unavailable(preview) or _is_spritesheet_preview(preview):
                continue
            card = self._dynamic_cards[used_dynamic]
            used_dynamic += 1
            grid_row = max_weapon_row + 1 + used_dynamic
            self._add_weapon_card(card, preview, grid_row, 0, fallback_title=preview.title)
            max_weapon_row = max(max_weapon_row, grid_row)

        if report_data.text:
            report_row = max_weapon_row + 1
            report_span = max(1, max_weapon_col + 1)
            report_html, legend_html = _cosmetics_report_to_html(report_data)
            self._report.setHtml(report_html)
            self._details_legend.setText(legend_html)
            from .text_panel_theme import refresh
            refresh(self)
            self._details_legend.setVisible(bool(legend_html))
            self._fit_report_height_to_contents()
            if legend_html:
                # Match the report width so source entries remain in sequence
                # horizontally and add legend rows only when that width is full.
                self._details_legend.setFixedWidth(self._report.width())
                self._details_legend.adjustSize()
            self._details_legend.updateGeometry()
            self._details_card.setVisible(True)
            # The report is owned by _weapon_outer, not _weapon_grid.
            # Leaving it out of the grid prevents its wide minimum size from
            # stretching item columns apart.
            self._details_card.updateGeometry()

        for card in self._dynamic_cards[used_dynamic:]:
            card.hide()

        self._apply_swap_top_layout()
        self._weapon_grid.invalidate()
        self._weapon_wrap.updateGeometry()
        self._finalize_visual_size()
        self._restore_visual_scroll_soon(previous_horizontal, previous_vertical)

    def render_diagnostics_tsv_for_current(self, row: Mapping[str, Any] | None = None) -> str:
        """Return TSV rows for the actual Qt cards currently on screen."""
        from datetime import datetime
        generated_at = datetime.now().isoformat(timespec="seconds")
        unit_type = "" if row is None else str(row.get("type") or "")
        source_file = "" if row is None else str(row.get("_source_file") or Path(str(row.get("_source_path") or "")).name)
        armor_id = "" if row is None else str(row.get("armor") or "")

        header = [
            "log_version", "generated_at", "unit_type", "source_file", "armor_id",
            "debug_section", "slot", "slot_index", "slot_count",
            "category", "key", "reference", "status", "visual_state", "result", "origin_file", "resource_path",
            "image_path_exists", "image_file_size", "qimage_available", "qimage_is_null",
            "image_width", "image_height", "crop_rect", "crop_valid", "display_hint",
            "card_decision", "detail",
        ]

        visible_cards = [(name, card) for name, card in self._visible_cards if card.isVisible()]
        slot_count: dict[str, int] = {}
        for fallback_slot, card in visible_cards:
            d = card.render_diag()
            slot = d.get("slot") or fallback_slot
            slot_count[slot] = slot_count.get(slot, 0) + 1
        slot_seen: dict[str, int] = {}

        out = ["\t".join(header)]
        for fallback_slot, card in visible_cards:
            d = card.render_diag()
            slot = d.get("slot") or fallback_slot
            slot_seen[slot] = slot_seen.get(slot, 0) + 1
            visual_state = d.get("visual_state", "") or ("IMAGE" if d.get("pixmap_assigned") == "YES" else "METADATA")
            status = "OK" if d.get("pixmap_assigned") == "YES" else ("MISSING_FILE" if d.get("image_path_exists") == "NO" else ("MISSING_DATA" if visual_state == "UNAVAILABLE" else "NOT_IMPLEMENTED"))
            detail_bits = [
                f"card_visible={d.get('card_visible','')}",
                f"image_visible={d.get('image_visible','')}",
                f"card_geometry={d.get('card_geometry','')}",
                f"image_geometry={d.get('image_geometry','')}",
                f"card_minimum={d.get('card_minimum','')}",
                f"image_minimum={d.get('image_minimum','')}",
                f"card_sizehint={d.get('card_sizehint','')}",
                f"image_sizehint={d.get('image_sizehint','')}",
                f"layout_group={d.get('layout_group','')}",
                f"layout_col={d.get('layout_col','')}",
                f"layout_row={d.get('layout_row','')}",
                f"pixmap_assigned={d.get('pixmap_assigned','')}",
                f"pixmap_size={d.get('pixmap_width','')}x{d.get('pixmap_height','')}",
                f"box_size={d.get('box_width','')}x{d.get('box_height','')}",
                f"label_text={d.get('label_text','')}",
                f"note_text={d.get('note_text','')}",
            ]
            row_values = [
                UNIT_COSMETICS_PANEL_PATCH_VERSION, generated_at, unit_type, source_file, armor_id,
                "ui_card", slot, slot_seen[slot], slot_count.get(slot, 1),
                "qt_card", d.get("title") or d.get("preview_title"), d.get("preview_message", ""),
                status, visual_state, d.get("state", ""), "", d.get("preview_path", ""),
                d.get("image_path_exists", ""), d.get("image_file_size", ""), d.get("qimage_available", ""), d.get("qimage_is_null", ""),
                d.get("image_width", ""), d.get("image_height", ""), d.get("crop_rect", ""), d.get("crop_valid", ""), d.get("display_hint", ""),
                d.get("card_decision", ""), "; ".join(detail_bits),
            ]
            out.append("\t".join(_tsv_cell(v) for v in row_values))
        return "\n".join(out) + "\n"
