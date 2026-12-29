from __future__ import annotations
from .armor_stats import numeric_value
from ..performance import timed_action

from typing import Any
from ..diagnostics import operation_id, details
from functools import lru_cache
from collections import OrderedDict
from time import perf_counter
import copy
import math
import os

from PySide6.QtCore import QAbstractTableModel, Qt, QModelIndex, Signal, QRect, QTimer, QPoint
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QUndoStack, QUndoCommand, QBrush, QPalette
from PySide6.QtWidgets import (
    QStyledItemDelegate, QStyleOptionViewItem, QLineEdit, QStyle, QApplication, QFrame, QLabel, QHBoxLayout,
)

from .schema import ITEM_COLUMNS, ED_YAML, ED_COMMENT
from .validators import row_errors

TABLE_MODEL_PATCH_VERSION = '1.29.0'

# Subtle row-highlight tint (ARGB)
_ROW_TINT = QColor(180, 200, 255, 80)

# Foreground color for cells whose value is inherited from a refNode template
_INHERITED_FG = QColor(145, 45, 45)
_ENGINE_DEFAULT_FG = QColor(70, 170, 215)
_COMPATIBILITY_FALLBACK_FG = QColor(190, 120, 225)


def semantic_value_kind_for_row(row: dict, key: str, *, original: bool = False) -> str:
    """Return the shared semantic foreground category for one unit field.

    Preview/review surfaces use the original-state sets while the Datasheet uses
    the live sets. Keeping this resolver here prevents compatibility/default/
    inherited colours from drifting between those read-only views.
    """
    prefix = "_original_" if original else "_"
    if key in (row.get('_unresolved_default_keys') or set()):return 'unresolved'
    if key in (row.get(f"{prefix}compatibility_fallback_keys") or set()):
        return "compatibility"
    if key in (row.get(f"{prefix}engine_default_keys") or set()):
        return "engine_default"
    if key in (row.get(f"{prefix}inherited_keys") or set()):
        return "inherited"
    return "normal"


def semantic_value_foreground(kind: str) -> QColor | None:
    """Return the Datasheet foreground for a shared semantic value category."""
    kind = str(kind or "normal")
    if kind=='unresolved':return QColor('#c49a55')
    if kind == "compatibility":
        return _COMPATIBILITY_FALLBACK_FG
    if kind == "engine_default":
        return _ENGINE_DEFAULT_FG
    if kind == "inherited":
        return _INHERITED_FG
    return None
# Pending state is painted without replacing the cell background so heatmap
# colours remain readable. Resolved pending edits use bold text only;
# unresolved/invalid source state uses normal-weight bright-red text. When a
# heatmap is active, only the text receives a compact white backing square.
# Thick cell walls are reserved for the one change currently being navigated or
# reviewed through Preview Changes / Previous Dirty Cell / Next Dirty Cell.
PENDING_STATE_ROLE = int(Qt.ItemDataRole.UserRole) + 117
PREVIEW_FOCUS_ROLE = int(Qt.ItemDataRole.UserRole) + 118
PENDING_STATE_NONE = 0
PENDING_STATE_RESOLVED = 1
PENDING_STATE_UNRESOLVED = 2
_PENDING_UNRESOLVED_FG = QColor(255, 72, 72)
_PREVIEW_FOCUS_WALL = QColor(50, 50, 56)

# Background colors for optional numeric/stat heatmap.  These are deliberately
# translucent so error highlighting, selection tint, and inherited foreground
# colors remain readable.  Normal in-column values use a ten-band red -> green
# scale.  Outliers are excluded from that normal range and painted separately
# from dark blue (low) to dark purple (high) with extra transparency.
_NUMERIC_GRADIENT_BANDS = (
    QColor(250, 38, 38, 138),    # 1/10 lowest
    QColor(252, 78, 32, 146),
    QColor(255, 118, 24, 154),
    QColor(255, 166, 20, 166),
    QColor(255, 214, 18, 168),
    QColor(218, 235, 18, 166),
    QColor(168, 222, 22, 168),
    QColor(112, 210, 30, 172),
    QColor(58, 198, 45, 178),
    QColor(18, 186, 58, 185),    # 10/10 highest
)
_NUMERIC_BOOL_FALSE = QColor(250, 38, 38, 132)
_NUMERIC_BOOL_TRUE = QColor(18, 186, 58, 175)
_NUMERIC_OUTLIER_LOW = QColor(18, 34, 112, 44)
_NUMERIC_OUTLIER_HIGH = QColor(96, 28, 120, 48)
_HEATMAP_SUMMARY_BG = QColor(220, 225, 235, 70)
_HEATMAP_DEFAULT_SUMMARY_ROWS: tuple[tuple[str, str], ...] = ()


def _model_heatmap_enabled(index: QModelIndex) -> bool:
    """Return the attached source model's heatmap state without adding a role."""
    model = index.model()
    seen: set[int] = set()
    while model is not None and id(model) not in seen:
        seen.add(id(model))
        enabled = getattr(model, "numeric_gradient_enabled", None)
        if callable(enabled):
            try:
                return bool(enabled())
            except Exception:
                return False
        source_model = getattr(model, "sourceModel", None)
        model = source_model() if callable(source_model) else None
    return False


def _pending_state_from_index(index: QModelIndex) -> int:
    try:
        return int(index.data(PENDING_STATE_ROLE) or PENDING_STATE_NONE)
    except Exception:
        return PENDING_STATE_NONE


def _draw_inner_rect(painter: QPainter, rect, colour: QColor, inset: int, width: int = 1) -> None:
    adjusted = rect.adjusted(inset, inset, -inset - 1, -inset - 1)
    if adjusted.width() <= 2 or adjusted.height() <= 2:
        return
    painter.setPen(QPen(colour, max(1, int(width))))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRect(adjusted)


def _paint_pending_emphasis(painter: QPainter, option: QStyleOptionViewItem,
                             index: QModelIndex) -> None:
    """Paint empty pending markers, unresolved heatmap contrast, and preview wall."""
    state = getattr(option,'_pending_state',None)
    if state is None:state = _pending_state_from_index(index)
    previewed = getattr(option,'_previewed',None)
    if previewed is None:previewed = bool(index.data(PREVIEW_FOCUS_ROLE))
    if state == PENDING_STATE_NONE and not previewed:return
    text = option.text
    empty_resolved = state == PENDING_STATE_RESOLVED and not bool(text)
    if state != PENDING_STATE_UNRESOLVED and not empty_resolved and not previewed:
        return
    if option.rect.width() <= 5 or option.rect.height() <= 5:
        return
    painter.save()
    if state == PENDING_STATE_UNRESOLVED:
        # An unresolved source operation on a genuinely empty field otherwise
        # has no glyph to colour. Paint a display-only ! marker without changing
        # DisplayRole/EditRole, so copy/edit/save still see the real empty value.
        marker_only = not bool(text)
        shown_text = "!" if marker_only else text
        font = QFont(option.font)
        font.setBold(False)
        painter.setFont(font)
        text_rect = option.rect.adjusted(4, 0, -4, 0)
        align = (Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
                 if marker_only else
                 (option.displayAlignment or (
                     Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)))
        shown = QFontMetrics(font).elidedText(
            shown_text, Qt.TextElideMode.ElideRight, max(0, text_rect.width()))
        metrics = QFontMetrics(font)
        text_width = min(max(0, text_rect.width()), metrics.horizontalAdvance(shown))
        text_height = min(max(1, option.rect.height() - 4), metrics.height())
        if align & Qt.AlignmentFlag.AlignRight:
            text_left = text_rect.right() - text_width + 1
        elif align & Qt.AlignmentFlag.AlignHCenter:
            text_left = text_rect.center().x() - text_width // 2
        else:
            text_left = text_rect.left()
        if _model_heatmap_enabled(index):
            backing = QRect(
                text_left - 2,
                option.rect.center().y() - text_height // 2 - 1,
                text_width + 4,
                text_height + 2,
            )
            painter.fillRect(backing, QColor(255, 255, 255))
            painter.setPen(_PENDING_UNRESOLVED_FG)
            painter.drawText(text_rect, align, shown)
        elif marker_only:
            painter.setPen(_PENDING_UNRESOLVED_FG)
            painter.drawText(text_rect, align, shown)
    elif empty_resolved:
        # A resolved Source Locations operation on an otherwise empty field must
        # remain visible in the Datasheet. Use the same display-only ! marker as
        # unresolved state, but in the ordinary foreground and bold weight.
        font = QFont(option.font)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(option.palette.color(option.palette.ColorRole.Text))
        text_rect = option.rect.adjusted(4, 0, -4, 0)
        painter.drawText(text_rect,
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                         "!")
    if previewed:
        _draw_inner_rect(painter, option.rect, _PREVIEW_FOCUS_WALL, 1, 2)
    painter.restore()


def _paint_item_with_pending_style(delegate: QStyledItemDelegate, painter: QPainter,
                                    option: QStyleOptionViewItem, index: QModelIndex) -> QStyleOptionViewItem:
    """Paint the ordinary item while applying pending bold/red typography."""
    styled = QStyleOptionViewItem(option)
    # This model supplies scalar text/brush/font roles and no decorations or
    # check indicators. Resolve its source once rather than routing every role
    # (including unused roles) through Qt and the Python filter proxy again.
    proxy=index.model()
    source=proxy.mapToSource(index) if hasattr(proxy,'mapToSource') else index
    model=source.model()
    if isinstance(model,RowTableModel) and source.isValid() and not model.is_heatmap_summary_row(source.row()):
        styled.index=index
        display,foreground,background,font,pending,previewed=model.paint_values(source)
        if getattr(proxy,'_armor_allowed_paths',None) is not None:display=proxy.data(index,Qt.DisplayRole)
        styled.text='' if display is None else str(display)
        styled.features|=QStyleOptionViewItem.HasDisplay
        if foreground is not None:styled.palette.setBrush(QPalette.Text,QBrush(foreground))
        styled.backgroundBrush=QBrush(background) if background is not None else QBrush()
        if font is not None:styled.font=font.resolve(styled.font)
        styled._pending_state=pending
        styled._previewed=previewed
    else:
        delegate.initStyleOption(styled,index)
    hovered=bool(styled.state & QStyle.StateFlag.State_MouseOver)
    selected=bool(styled.state & QStyle.StateFlag.State_Selected)
    styled.state &= ~QStyle.StateFlag.State_MouseOver
    state = getattr(styled,'_pending_state',None)
    if state is None:state = _pending_state_from_index(index)
    styled._pending_state = state
    if state == PENDING_STATE_RESOLVED:
        styled.font.setBold(True)
    elif state == PENDING_STATE_UNRESOLVED:
        styled.font.setBold(False)
        styled.palette.setColor(styled.palette.ColorRole.Text, _PENDING_UNRESOLVED_FG)
        styled.palette.setColor(styled.palette.ColorRole.HighlightedText, _PENDING_UNRESOLVED_FG)
    style = styled.widget.style() if styled.widget is not None else QApplication.style()
    style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, styled.widget)
    if hovered and not selected:
        painter.save();painter.setPen(QColor(110,130,155,115));painter.drawRect(styled.rect.adjusted(1,1,-2,-2));painter.restore()
    return styled


def _lerp_color(low: QColor, high: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, float(t)))
    return QColor(
        round(low.red() + (high.red() - low.red()) * t),
        round(low.green() + (high.green() - low.green()) * t),
        round(low.blue() + (high.blue() - low.blue()) * t),
        round(low.alpha() + (high.alpha() - low.alpha()) * t),
    )


def _gradient_band_index(t: float) -> int:
    """Return a 0-based ten-band color index for normalized values."""
    t = max(0.0, min(1.0, float(t)))
    if t >= 1.0:
        return len(_NUMERIC_GRADIENT_BANDS) - 1
    return max(0, min(len(_NUMERIC_GRADIENT_BANDS) - 1, int(t * len(_NUMERIC_GRADIENT_BANDS))))


def _gradient_band_label(index: int) -> str:
    """Human-readable label that exactly follows the ten heatmap color bands."""
    index = max(0, min(len(_NUMERIC_GRADIENT_BANDS) - 1, int(index)))
    ordinal = index + 1
    if ordinal == 1:
        return "1st/10 range (lowest)"
    if ordinal == 2:
        return "2nd/10 range"
    if ordinal == 3:
        return "3rd/10 range"
    if ordinal == 10:
        return "10th/10 range (highest)"
    return f"{ordinal}th/10 range"


# ── Undo command ───────────────────────────────────────────────────────────────

class CellEditCommand(QUndoCommand):
    """
    Undoable command for one or more cell edits (multi-select propagation
    counts as a single command).

    cells: list of (row_idx, col_idx, old_value, new_value)
    """

    def __init__(self, model: "RowTableModel",
                 cells: list[tuple[int, int, Any, Any]],
                 description: str = "Edit", *, operation=None):
        super().__init__(description)
        self._model = model
        self._cells = cells   # (row, col, old, new)
        self.operation = operation or operation_id()
        self._audit = [{'entry_id': str(model._rows[r].get('type','')), 'field':model._cols[c].key,
                        'source_row':r, 'old':old, 'new':new} for r,c,old,new in cells]
        self._performed = False
        if not hasattr(model,'_edit_operations'):model._edit_operations={}
        self._previous_operations={(r,c):model._edit_operations.get((r,c)) for r,c,_,_ in cells}

    def redo(self):
        direction='redo' if self._performed else 'apply'
        if len(self._cells) > 1 and hasattr(self._model, "_apply_values_bulk"):
            self._model._apply_values_bulk(
                [(row, col, new) for row, col, _old, new in self._cells]
            )
        else:
            for row, col, _old, new in self._cells:
                self._model._apply_value(row, col, new)
        for row,col,_,_ in self._cells:self._model._edit_operations[row,col]=self.operation
        details('history_change',self._audit,operation_id=self.operation,direction=direction)
        self._performed = True

    def undo(self):
        if len(self._cells) > 1 and hasattr(self._model, "_apply_values_bulk"):
            self._model._apply_values_bulk(
                [(row_idx, col_idx, old) for row_idx, col_idx, old, _new in self._cells]
            )
        else:
            for row_idx, col_idx, old, _new in self._cells:
                self._model._apply_value(row_idx, col_idx, old)

        for row_idx, col_idx, old, _new in self._cells:
            if not (0 <= row_idx < len(self._model._rows)):
                continue
            if not (0 <= col_idx < len(self._model._cols)):
                continue
            row = self._model._rows[row_idx]
            key = self._model._cols[col_idx].key
            if self._model._value_matches_original(row, key):
                self._model._restore_original_state(row, key)
                self._model._prune_inferred_source_metadata_after_value_restore(row, key)
                self._model._restage_source_operation_after_value_restore(row, key)
                if self._model._row_has_file_changes(row):
                    self._model.mark_dirty(row_idx)
                else:
                    self._model.unmark_dirty(row_idx)
        for key,previous in self._previous_operations.items():
            if previous is None:self._model._edit_operations.pop(key,None)
            else:self._model._edit_operations[key]=previous
        details('history_change',self._audit,operation_id=self.operation,direction='undo')


# ── Editor undo interceptor ───────────────────────────────────────────────────

from PySide6.QtCore import QObject as _QObject, QEvent as _QEvent
from PySide6.QtGui import QKeySequence as _QKeySequence


class _EditorUndoFilter(_QObject):
    """
    QObject event filter installed on each QLineEdit editor created by
    NoSpinDelegate.  Intercepts Ctrl+Z / Ctrl+Y and routes them to the
    shared QUndoStack instead of the QLineEdit's internal undo stack.
    This is the only reliable interception point — the editor has focus
    when these keys are pressed, so view-level keyPressEvent never fires.
    """
    def __init__(self, undo_stack: QUndoStack, parent=None):
        super().__init__(parent)
        self._undo_stack = undo_stack

    def eventFilter(self, obj, event):
        if event.type() == _QEvent.Type.KeyPress:
            if event.matches(_QKeySequence.StandardKey.Undo):
                self._undo_stack.undo()
                return True
            if event.matches(_QKeySequence.StandardKey.Redo):
                self._undo_stack.redo()
                return True
        return False


# ── No-spinner delegate ────────────────────────────────────────────────────────

class _ArmorStatEditor(QLineEdit):
    """Base-value editor with a live read-only armor calculation beside it."""
    def __init__(self, modifier, parent=None):
        super().__init__(parent);self.modifier=modifier
        self.hint=QFrame(self,Qt.ToolTip)
        self.hint.setStyleSheet('QFrame {background:#ffffdc;border:1px solid #808080;} QLabel {border:0;padding:3px;}')
        layout=QHBoxLayout(self.hint);layout.setContentsMargins(3,1,3,1)
        self.label=QLabel(self.hint);layout.addWidget(self.label)
        self.textChanged.connect(self._update_hint)
    def _update_hint(self,*_):
        from .armor_stats import number
        base=number(self.text(),0 if not self.text().strip() else None)
        result=f'{base+self.modifier:g}' if base is not None else '—'
        self.label.setText(f'Editing base value   |   Armor: {self.modifier:+g}   |   Effective: {result}')
        self.hint.adjustSize()
        self.hint.move(self.mapToGlobal(QPoint(0,self.height())))
    def showEvent(self,event):
        super().showEvent(event)
        self._update_hint();self.hint.show()
    def hideEvent(self,event):
        self.hint.hide();super().hideEvent(event)


class NoSpinDelegate(QStyledItemDelegate):
    """
    Replaces the default QSpinBox editor for integer columns with a plain
    QLineEdit.  Also handles multi-cell propagation and row-highlight painting
    so it can be used on integer columns without losing the highlight tint.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected_rows: set[int] = set()
        self._undo_stack: QUndoStack | None = None

    def set_undo_stack(self, stack: QUndoStack) -> None:
        self._undo_stack = stack

    # ── row highlight support ─────────────────────────────────────────────────

    def set_selected_rows(self, rows: set[int]) -> None:
        self._selected_rows = rows

    def paint(self, painter: QPainter,
              option: QStyleOptionViewItem,
              index: QModelIndex) -> None:
        styled = _paint_item_with_pending_style(self, painter, option, index)
        if index.row() in self._selected_rows:
            painter.save()
            painter.fillRect(option.rect, _ROW_TINT)
            painter.restore()
        _paint_pending_emphasis(painter, styled, index)

    # ── editor ────────────────────────────────────────────────────────────────

    def createEditor(self, parent, option, index):
        source=index.model().mapToSource(index) if hasattr(index.model(),'mapToSource') else index
        model=source.model()
        key=model._cols[source.column()].key if hasattr(model,'_cols') else ''
        modifier=(model._rows[source.row()].get('_armor_modifiers',{}).get(key,0)
                  if hasattr(model,'_rows') else 0)
        editor = _ArmorStatEditor(modifier,parent) if modifier else QLineEdit(parent)
        if self._undo_stack is not None:
            editor.installEventFilter(_EditorUndoFilter(self._undo_stack, editor))
        from ..ui.datasheet_edit import capture_editor
        return capture_editor(editor,self.parent(),index)

    def setEditorData(self, editor, index):
        val = index.data(Qt.EditRole)
        editor.setText("" if val is None else str(val))
        editor.setCursorPosition(len(editor.text()))
        view=self.parent()
        if view is not None and view.property('_typing_to_edit'):editor.selectAll()
        from ..ui.datasheet_edit import editor_ready
        editor_ready(editor)

    def setModelData(self, editor, model, index):
        from ..ui.datasheet_edit import commit_editor
        if not commit_editor(editor,model,index):
            super().setModelData(editor,model,index)


# ── Row-highlight delegate ─────────────────────────────────────────────────────

class RowHighlightDelegate(QStyledItemDelegate):
    """
    Paints a full-row tint for selected rows.
    Used on non-integer columns.  Integer columns use NoSpinDelegate which
    mirrors the same tint logic so the highlight is seamless.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected_rows: set[int] = set()
        self._view = None
        self._spin_delegate: NoSpinDelegate | None = None
        self._undo_stack: QUndoStack | None = None

    def set_undo_stack(self, stack: QUndoStack) -> None:
        self._undo_stack = stack

    def install(self, view, spin_delegate: NoSpinDelegate | None = None) -> None:
        self._view = view
        self._spin_delegate = spin_delegate
        view.selectionModel().selectionChanged.connect(self._on_selection_changed)
        model = view.model()
        if model is not None:
            try:
                model.layoutChanged.connect(self.refresh_selection)
                model.modelReset.connect(self.refresh_selection)
            except Exception:
                pass
        self.refresh_selection()

    def refresh_selection(self, *_args, selection_only=False) -> None:
        """Rebuild proxy-row tint state after selection or proxy layout changes."""
        if self._view is None:
            return
        previous=self._selected_rows
        sel_model = self._view.selectionModel()
        self._selected_rows = {row for area in sel_model.selection() for row in range(area.top(),area.bottom()+1)} if sel_model is not None else set()
        if self._spin_delegate:
            self._spin_delegate.set_selected_rows(self._selected_rows)
        if not selection_only:
            self._view.viewport().update()
            return
        # Qt already repaints the changed selected cells. Only the old/new
        # row tint needs a wider dirty rectangle, not the entire datasheet.
        viewport=self._view.viewport();changed=previous^self._selected_rows
        first=self._view.rowAt(0);last=self._view.rowAt(max(0,viewport.height()-1))
        if first<0:first=0
        if last<0:last=self._view.model().rowCount()-1
        painted=0
        for row in sorted(changed.intersection(range(first,last+1))):
            top=self._view.rowViewportPosition(row);height=self._view.rowHeight(row)
            viewport.update(QRect(0,top,viewport.width(),height));painted+=1
        from ..performance import cache_event
        cache_event('selection.repaint',rows=painted,full_viewport=False)

    def _on_selection_changed(self, selected, deselected) -> None:
        self.refresh_selection(selection_only=True)

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        if editor is not None and self._undo_stack is not None:
            editor.installEventFilter(_EditorUndoFilter(self._undo_stack, editor))
        from ..ui.datasheet_edit import capture_editor
        return capture_editor(editor,self._view or self.parent(),index)

    def setEditorData(self, editor, index):
        super().setEditorData(editor,index)
        from ..ui.datasheet_edit import editor_ready
        if self._view is not None and self._view.property('_typing_to_edit') and isinstance(editor,QLineEdit):editor.selectAll()
        editor_ready(editor)

    def setModelData(self, editor, model, index):
        from ..ui.datasheet_edit import commit_editor
        if not commit_editor(editor,model,index):
            super().setModelData(editor,model,index)

    def paint(self, painter: QPainter,
              option: QStyleOptionViewItem,
              index: QModelIndex) -> None:
        styled = _paint_item_with_pending_style(self, painter, option, index)
        if index.row() in self._selected_rows:
            painter.save()
            painter.fillRect(option.rect, _ROW_TINT)
            painter.restore()
        _paint_pending_emphasis(painter, styled, index)


# ── Table model ────────────────────────────────────────────────────────────────

class RowTableModel(QAbstractTableModel):
    batchEditStarted = Signal(object)
    batchEditFinished = Signal(object)

    def __init__(self, rows: list[dict], columns=ITEM_COLUMNS,
                 undo_stack: QUndoStack | None = None, parent=None):
        super().__init__(parent)
        self._rows       = rows
        self._cols       = columns
        self._errors: dict[tuple[int, int], str] = {}
        self._dirty:  set[int] = set()
        self._preview_focus_cell: tuple[int, str] | None = None
        self._undo_stack = undo_stack
        self._numeric_gradient_dirty=False
        self._numeric_gradient_dirty_columns=None
        self._numeric_gradient_enabled = False
        self._numeric_gradient_mode = "off"
        self._numeric_gradient_ranges: dict[int, dict[str, Any]] = {}
        self._numeric_gradient_visible_rows: set[int] | None = None
        self._invalidate_numeric_gradient()
        self._numeric_gradient_summary_rows: tuple[tuple[str, str], ...] = _HEATMAP_DEFAULT_SUMMARY_ROWS
        self._numeric_gradient_shared_source: "RowTableModel | None" = None
        self._sort_header_levels: dict[int, tuple[int, object, bool]] = {}
        self._sort_header_font = QFont()
        self._valid_source_targets: set[str] | None = None
        self._recompute_errors()

    # ── internal ──────────────────────────────────────────────────────────────

    def _recompute_errors(self):
        self._errors.clear()
        for r_idx, row in enumerate(self._rows):
            errs = row_errors(r_idx, row, self._rows)
            for e in errs:
                for c_idx, col in enumerate(self._cols):
                    if col.key == e.key:
                        self._errors[(r_idx, c_idx)] = e.message
                        break

    def _recompute_errors_for_rows(self, row_indices: set[int] | list[int]) -> None:
        """Refresh validation messages for only the supplied real rows.

        Most mass edits touch stat/AI columns, where validation is row-local.
        Revalidating every row for every edited cell was the main source of
        multi-cell edit latency.  The unique ``type`` rule still requests a
        full recompute from the caller when needed.
        """
        rows = {int(r) for r in row_indices if 0 <= int(r) < len(self._rows)}
        if not rows:
            return
        for key in list(self._errors.keys()):
            if key[0] in rows:
                self._errors.pop(key, None)
        for r_idx in sorted(rows):
            errs = row_errors(r_idx, self._rows[r_idx], self._rows)
            for e in errs:
                for c_idx, col in enumerate(self._cols):
                    if col.key == e.key:
                        self._errors[(r_idx, c_idx)] = e.message
                        break

    # ── optional numeric/stat heatmap ────────────────────────────────────────

    def set_numeric_gradient_enabled(self, enabled: bool) -> None:
        """Backward-compatible wrapper for older callers.

        True maps to the all-loaded heatmap mode; new code should call
        set_numeric_gradient_mode().
        """
        self.set_numeric_gradient_mode("all" if enabled else "off")

    def set_numeric_gradient_mode(self, mode: str) -> None:
        mode = str(mode or "off").strip().lower()
        if mode not in {"off", "all", "visible"}:
            mode = "off"
        enabled = mode != "off"
        if self._numeric_gradient_mode == mode and self._numeric_gradient_enabled == enabled:
            return
        # Heatmap mode can add/remove read-only footer rows in attached footer
        # proxies. Resetting the model keeps proxy row counts synchronized.
        managed=hasattr(self,'_average_rows_enabled')
        if not managed:self.beginResetModel()
        self._numeric_gradient_mode = mode
        self._numeric_gradient_enabled = enabled
        self._invalidate_numeric_gradient()
        if not managed:self.endResetModel()
        else:self._emit_all_background_changed()

    def numeric_gradient_mode(self) -> str:
        return self._numeric_gradient_mode if self._numeric_gradient_enabled else "off"

    def numeric_gradient_enabled(self) -> bool:
        return bool(self._numeric_gradient_enabled)

    def set_numeric_gradient_summary_rows(self, rows: tuple[tuple[str, str], ...] | list[tuple[str, str]]) -> None:
        clean = tuple((str(kind), str(label)) for kind, label in (rows or ()))
        if self._numeric_gradient_summary_rows == clean:
            return
        previous=self.heatmap_summary_row_count();new=len(clean) if self._averages_enabled() else 0
        start=len(self._rows)
        if new<previous:self.beginRemoveRows(QModelIndex(),start+new,start+previous-1)
        elif new>previous:self.beginInsertRows(QModelIndex(),start+previous,start+new-1)
        self._numeric_gradient_summary_rows = clean
        if new<previous:self.endRemoveRows()
        elif new>previous:self.endInsertRows()
        self._invalidate_numeric_gradient()

    def _averages_enabled(self):
        return getattr(self,'_average_rows_enabled',self._numeric_gradient_enabled)

    def set_average_rows_enabled(self,enabled):
        if self._averages_enabled()==bool(enabled) and hasattr(self,'_average_rows_enabled'):return
        previous=self.heatmap_summary_row_count();new=len(self._numeric_gradient_summary_rows) if enabled else 0
        start=len(self._rows)
        if new<previous:self.beginRemoveRows(QModelIndex(),start+new,start+previous-1)
        elif new>previous:self.beginInsertRows(QModelIndex(),start+previous,start+new-1)
        self._average_rows_enabled=bool(enabled);self._invalidate_numeric_gradient()
        if new<previous:self.endRemoveRows()
        elif new>previous:self.endInsertRows()

    def heatmap_summary_row_count(self) -> int:
        return len(self._numeric_gradient_summary_rows) if self._averages_enabled() else 0

    def set_numeric_gradient_shared_source(self, model: "RowTableModel | None") -> None:
        self._numeric_gradient_shared_source = model if model is not self else None
        self._invalidate_numeric_gradient()

    def real_row_count(self) -> int:
        """Return the number of YAML-backed rows, excluding heatmap summaries."""
        return len(self._rows)

    def _summary_row_offset(self, row_idx: int) -> int | None:
        if not self._averages_enabled():
            return None
        offset = row_idx - len(self._rows)
        if 0 <= offset < len(self._numeric_gradient_summary_rows):
            return offset
        return None

    def is_heatmap_summary_row(self, row_idx: int) -> bool:
        return self._summary_row_offset(row_idx) is not None

    def _summary_row_kind(self, row_idx: int) -> str | None:
        offset = self._summary_row_offset(row_idx)
        if offset is None:
            return None
        return self._numeric_gradient_summary_rows[offset][0]

    def _summary_row_label(self, row_idx: int) -> str:
        offset = self._summary_row_offset(row_idx)
        if offset is None:
            return ""
        return self._numeric_gradient_summary_rows[offset][1]

    def _summary_row_unit_count(self, row_idx: int) -> int:
        """Number shown in the leading average-footer column.

        v92 replaces the vague ``Avg`` marker with the unit count represented
        by that footer row: current visible rows for visible summaries, and all
        loaded rows for all-loaded summaries.
        """
        kind = self._summary_row_kind(row_idx)
        if kind == "visible":
            if self._numeric_gradient_visible_rows is not None:
                return len([r for r in self._numeric_gradient_visible_rows if 0 <= r < len(self._rows)])
            return len(self._rows)
        if kind == "all":
            provider = self._numeric_gradient_shared_source
            if provider is not None:
                try:
                    return len(provider._rows)
                except Exception:
                    pass
            return len(self._rows)
        return len(self._rows)

    def set_numeric_gradient_visible_rows(self, rows: set[int] | None) -> None:
        """Limit heatmap calculations to currently visible source rows.

        The model never asks the proxy during paint; UnitsView pushes the
        source-row set after file/search filters change.  When heatmap is off,
        this only stores the row set and does not recompute anything.
        """
        clean = None if rows is None else {int(r) for r in rows if isinstance(r, int) or str(r).isdigit()}
        if self._numeric_gradient_visible_rows == clean:
            return
        self._numeric_gradient_visible_rows = clean
        if not self._numeric_gradient_enabled and not self._averages_enabled():
            return
        self._invalidate_numeric_gradient()
        self._emit_all_background_changed()

    def _emit_all_background_changed(self) -> None:
        if not self._cols or self.rowCount() <= 0:
            return
        top_left = self.index(0, 0)
        bottom_right = self.index(self.rowCount() - 1, len(self._cols) - 1)
        self.dataChanged.emit(top_left, bottom_right, [Qt.DisplayRole, Qt.BackgroundRole, Qt.ToolTipRole])

    def _invalidate_numeric_gradient(self, columns=None):
        if columns is None:
            self._numeric_gradient_dirty_columns=None
        elif not self._numeric_gradient_dirty:
            self._numeric_gradient_dirty_columns=set(columns)
        elif self._numeric_gradient_dirty_columns is not None:
            self._numeric_gradient_dirty_columns.update(columns)
        self._numeric_gradient_dirty=True

    def _numeric_gradient_column_allowed(self, col_idx: int) -> bool:
        if col_idx < 0 or col_idx >= len(self._cols):
            return False
        col = self._cols[col_idx]
        if col.typ not in (int, float, bool):
            return False
        if col.editor is not None:
            return False
        key = col.key
        # Synthetic row/file metadata is numeric but should not be heatmapped,
        # except for deliberate read-only stat score columns.
        if key.startswith("_") and not key.startswith("_armor.") and key not in {"_stats_avg", "_stats_weighted"}:
            return False
        if key.startswith('_armor.') and not (
                key.startswith(('_armor.stats.','_armor.damageModifier.','_armor._'))
                or key[7:] in {'frontArmor','sideArmor','leftArmorDiff','rearArmor','underArmor'}):
            # Sprite indices, drawing routines and movement enums are not stats.
            return False
        # These AI helper columns are intentionally excluded; their numeric
        # scales are too sparse/semantic for useful gradient comparisons.
        if key in {"spotter", "specab"}:
            return False
        return True

    @staticmethod
    def _coerce_numeric_value(value: Any) -> float | None:
        if value in (None, "") or isinstance(value, bool):
            return None
        try:
            num = float(str(value).strip())
        except Exception:
            return None
        if not math.isfinite(num):
            return None
        return num

    @staticmethod
    def _coerce_bool_value(value: Any) -> bool | None:
        """Return a bool for explicit boolean/0/1 values, None for empty cells."""
        if value is True or value is False:
            return bool(value)
        if value is None:
            return None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value == 0:
                return False
            if value == 1:
                return True
            return None
        if isinstance(value, str):
            text = value.strip().lower()
            if text == "":
                return None
            if text in {"0", "false", "f", "no"}:
                return False
            if text in {"1", "true", "t", "yes"}:
                return True
        return None

    @staticmethod
    def _median_sorted(values: list[float]) -> float:
        n = len(values)
        if n <= 0:
            return 0.0
        mid = n // 2
        if n % 2:
            return values[mid]
        return (values[mid - 1] + values[mid]) / 2.0

    @classmethod
    def _outlier_fences(cls, values: list[float]) -> tuple[float | None, float | None]:
        """Return conservative outlier fences for one column.

        Normal heatmap colors are based only on values inside these fences.
        Values outside them are considered outliers and get the
        separate dark blue -> dark purple outlier ramp.  The main path uses
        Tukey's 3*IQR far-out rule.  A conservative median-majority fallback
        catches columns where most values are identical, so the IQR collapses
        to zero and a single very distant value would otherwise dominate the
        normal red->green range.
        """
        if len(values) < 4:
            return None, None

        vals = sorted(values)
        n = len(vals)
        mid = n // 2
        if n % 2:
            lower_half = vals[:mid]
            upper_half = vals[mid + 1:]
        else:
            lower_half = vals[:mid]
            upper_half = vals[mid:]

        if not lower_half or not upper_half:
            return None, None

        q1 = cls._median_sorted(lower_half)
        q3 = cls._median_sorted(upper_half)
        iqr = q3 - q1
        iqr_fences: tuple[float, float] | None = None
        if iqr > 0:
            iqr_fences = (q1 - (3.0 * iqr), q3 + (3.0 * iqr))

        median = cls._median_sorted(vals)
        deviations = sorted(abs(v - median) for v in vals)
        mad = cls._median_sorted(deviations)
        if mad > 0:
            # Modified-z-score threshold of roughly 3.5, converted back into
            # raw value units.  Combine it with the 3*IQR fence by using the
            # stricter bound on each side; this prevents a small sample with
            # one huge value from stretching Q3 so far that the outlier stops
            # being detected.
            spread = 3.5 * mad / 0.6745
            mad_fences = (median - spread, median + spread)
            if iqr_fences is not None:
                lower = max(iqr_fences[0], mad_fences[0])
                upper = min(iqr_fences[1], mad_fences[1])
                if lower < upper:
                    return lower, upper
            return mad_fences

        # If >=75% of the column is the exact same value, treat distant rare
        # values as outliers without letting tiny flag-like differences such as
        # 0 vs 1 become outliers.  This check intentionally runs before the
        # IQR fallback, because a one-sided rare value can stretch Q3/Q1 enough
        # that the 3*IQR fence becomes too permissive.
        median_count = sum(1 for v in vals if v == median)
        if median_count >= max(3, math.ceil(0.75 * n)) and vals[0] != vals[-1]:
            deadband = max(5.0, abs(median) * 1.5)
            return median - deadband, median + deadband

        if iqr_fences is not None:
            return iqr_fences

        return None, None

    @staticmethod
    def _value_is_outlier(value: float, lower_fence: float | None, upper_fence: float | None) -> bool:
        if lower_fence is not None and value < lower_fence:
            return True
        if upper_fence is not None and value > upper_fence:
            return True
        return False

    def _numeric_gradient_row_indices(self) -> list[int]:
        if self._numeric_gradient_visible_rows is None:
            return list(range(len(self._rows)))
        return [r for r in sorted(self._numeric_gradient_visible_rows)
                if 0 <= r < len(self._rows)]

    def _all_real_row_indices(self) -> list[int]:
        return list(range(len(self._rows)))

    @staticmethod
    def _numeric_value_key(value: float) -> float:
        # Keep exact integer-looking values exact for frequency reporting, while
        # grouping floating-point noise from derived stat averages.
        if float(value).is_integer():
            return float(int(value))
        return round(float(value), 6)

    @staticmethod
    def _format_count(n: int) -> str:
        return f"{n} time" if n == 1 else f"{n} times"

    @staticmethod
    def _range_band(value: float, lo: float, hi: float, lower_fence, upper_fence) -> str:
        if lower_fence is not None and value < lower_fence:
            return "outlier"
        if upper_fence is not None and value > upper_fence:
            return "outlier"
        if lo == hi:
            return "single-value range"
        t = max(0.0, min(1.0, (value - lo) / (hi - lo)))
        return _gradient_band_label(_gradient_band_index(t))

    def _numeric_stats_for_rows(self, col, row_indices: list[int]) -> dict[str, Any] | None:
        """Collect numeric stats for one column over the supplied real rows."""
        values: list[float] = []
        counts: dict[float, int] = {}
        for row_idx in row_indices:
            if not (0 <= row_idx < len(self._rows)):
                continue
            num = self._coerce_numeric_value(numeric_value(self._rows[row_idx], col.key))
            if num is not None:
                values.append(num)
                k = self._numeric_value_key(num)
                counts[k] = counts.get(k, 0) + 1
        if not values:
            return None
        return {
            "values": values,
            "count": len(values),
            "counts": counts,
            "avg": sum(values) / len(values),
            "avg_rounded": int(round(sum(values) / len(values))),
            "full_lo": min(values),
            "full_hi": max(values),
        }

    def _summary_average_value(self, row_idx: int, col_idx: int) -> int | None:
        kind = self._summary_row_kind(row_idx)
        if kind is None:
            return None
        if self._numeric_gradient_dirty:
            self._recompute_numeric_gradient_ranges()
        span = self._gradient_ranges_for_paint().get(col_idx) or {}
        fractional=self._cols[col_idx].key.startswith('_armor.') and self._cols[col_idx].typ is float
        key = ("all_avg" if kind == "all" else "visible_avg") if fractional else ("all_avg_rounded" if kind == "all" else "visible_avg_rounded")
        value = span.get(key)
        return (round(value,3) if fractional else int(value)) if isinstance(value, (int, float)) else None

    @timed_action('heatmap_ranges')
    def _recompute_numeric_gradient_ranges(self) -> None:
        dirty_columns=self._numeric_gradient_dirty_columns
        if dirty_columns is None:self._numeric_gradient_ranges.clear()
        else:
            for column in dirty_columns:self._numeric_gradient_ranges.pop(column,None)
        if not self._numeric_gradient_enabled and not self._averages_enabled():
            self._numeric_gradient_dirty = False
            return

        visible_rows = self._numeric_gradient_row_indices()
        all_rows = self._all_real_row_indices()

        for c_idx, col in enumerate(self._cols):
            if dirty_columns is not None and c_idx not in dirty_columns:continue
            if not self._numeric_gradient_column_allowed(c_idx):
                continue

            if col.typ is bool:
                visible_values_bool: list[bool] = []
                all_values_bool: list[bool] = []
                for row_idx in visible_rows:
                    val = self._coerce_bool_value(numeric_value(self._rows[row_idx], col.key))
                    if val is not None:
                        visible_values_bool.append(val)
                for row_idx in all_rows:
                    val = self._coerce_bool_value(numeric_value(self._rows[row_idx], col.key))
                    if val is not None:
                        all_values_bool.append(val)
                if visible_values_bool or all_values_bool:
                    active_values_bool = all_values_bool if self.numeric_gradient_mode() == "all" else visible_values_bool
                    true_count = sum(1 for v in active_values_bool if v is True)
                    false_count = sum(1 for v in active_values_bool if v is False)
                    all_true_count = sum(1 for v in all_values_bool if v is True)
                    all_false_count = sum(1 for v in all_values_bool if v is False)
                    visible_true_count = sum(1 for v in visible_values_bool if v is True)
                    visible_false_count = sum(1 for v in visible_values_bool if v is False)
                    self._numeric_gradient_ranges[c_idx] = {
                        "kind": "bool",
                        "true_count": true_count,
                        "false_count": false_count,
                        "count": len(active_values_bool),
                        "all_true_count": all_true_count,
                        "all_false_count": all_false_count,
                        "all_count": len(all_values_bool),
                        "visible_true_count": visible_true_count,
                        "visible_false_count": visible_false_count,
                        "visible_count": len(visible_values_bool),
                    }
                continue

            visible_stats = self._numeric_stats_for_rows(col, visible_rows)
            all_stats = self._numeric_stats_for_rows(col, all_rows)
            if visible_stats is None and all_stats is None:
                continue

            # Normal cell heatmap ranges follow the active mode.
            # Heatmap: All uses all real rows; Heatmap: Visible uses the
            # view-specific visible-row set.
            if self.numeric_gradient_mode() == "all":
                stats_for_heatmap = all_stats or visible_stats
            else:
                stats_for_heatmap = visible_stats or all_stats
            values = list(stats_for_heatmap["values"])
            full_lo = stats_for_heatmap["full_lo"]
            full_hi = stats_for_heatmap["full_hi"]

            if full_lo == full_hi:
                general_lo = full_lo
                general_hi = full_hi
                lower_fence = None
                upper_fence = None
                outlier_count = 0
            else:
                lower_fence, upper_fence = self._outlier_fences(values)
                general_values = [
                    v for v in values
                    if not self._value_is_outlier(v, lower_fence, upper_fence)
                ]
                outlier_count = len(values) - len(general_values)

                if len(general_values) >= 2:
                    general_lo = min(general_values)
                    general_hi = max(general_values)
                else:
                    general_lo = full_lo
                    general_hi = full_hi

            span = {
                "kind": "numeric",
                "general_lo": general_lo,
                "general_hi": general_hi,
                "full_lo": full_lo,
                "full_hi": full_hi,
                "lower_fence": lower_fence,
                "upper_fence": upper_fence,
                "outlier_count": outlier_count,
                "count": int(stats_for_heatmap["count"]),
                "counts": stats_for_heatmap["counts"],
            }
            if all_stats is not None:
                span.update({
                    "all_avg": all_stats["avg"],
                    "all_avg_rounded": all_stats["avg_rounded"],
                    "all_count": all_stats["count"],
                    "all_full_lo": all_stats["full_lo"],
                    "all_full_hi": all_stats["full_hi"],
                })
            if visible_stats is not None:
                span.update({
                    "visible_avg": visible_stats["avg"],
                    "visible_avg_rounded": visible_stats["avg_rounded"],
                    "visible_count": visible_stats["count"],
                    "visible_full_lo": visible_stats["full_lo"],
                    "visible_full_hi": visible_stats["full_hi"],
                })
            self._numeric_gradient_ranges[c_idx] = span
        self._numeric_gradient_dirty = False
        self._numeric_gradient_dirty_columns=None

    def _gradient_ranges_for_paint(self) -> dict[int, dict[str, Any]]:
        """Return the active heatmap ranges, sharing all-loaded ranges when possible.

        The comparison model uses this in Heatmap: All so it does not build a
        duplicate all-loaded range table. Heatmap: Visible remains per-view.
        """
        provider = self._numeric_gradient_shared_source
        if (provider is not None
                and self.numeric_gradient_mode() == "all"
                and provider.numeric_gradient_mode() == "all"):
            if provider._numeric_gradient_dirty:
                provider._recompute_numeric_gradient_ranges()
            return provider._numeric_gradient_ranges
        if self._numeric_gradient_dirty:
            self._recompute_numeric_gradient_ranges()
        return self._numeric_gradient_ranges

    def _numeric_gradient_color(self, row_idx: int, col_idx: int) -> QColor | None:
        if not self._numeric_gradient_enabled:
            return None
        ranges = self._gradient_ranges_for_paint()
        span = ranges.get(col_idx)
        if span is None:
            return None
        if span.get("kind") == "bool":
            raw = self._coerce_bool_value(numeric_value(self._rows[row_idx], self._cols[col_idx].key))
            if raw is True:
                return _NUMERIC_BOOL_TRUE
            if raw is False:
                return _NUMERIC_BOOL_FALSE
            return None

        try:
            value = self._coerce_numeric_value(numeric_value(self._rows[row_idx], self._cols[col_idx].key))
        except Exception:
            value = None
        if value is None:
            return None

        lower_fence = span.get("lower_fence")
        upper_fence = span.get("upper_fence")
        if self._value_is_outlier(value, lower_fence, upper_fence):
            full_lo = span["full_lo"]
            full_hi = span["full_hi"]
            fraction=(value-full_lo)/(full_hi-full_lo)
            if self._cols[col_idx].key.startswith('_armor.damageModifier.') or self._cols[col_idx].key=='_armor._resistance_total':
                fraction=1-fraction
            return _lerp_color(_NUMERIC_OUTLIER_LOW, _NUMERIC_OUTLIER_HIGH, fraction)

        lo = span["general_lo"]
        hi = span["general_hi"]
        if lo == hi:
            return None
        fraction=(value-lo)/(hi-lo)
        if self._cols[col_idx].key.startswith('_armor.damageModifier.') or self._cols[col_idx].key=='_armor._resistance_total':
            fraction=1-fraction
        band_idx = _gradient_band_index(fraction)
        return _NUMERIC_GRADIENT_BANDS[band_idx]

    def _numeric_gradient_tooltip(self, row_idx: int, col_idx: int) -> str:
        if not self._numeric_gradient_enabled:
            return ""
        ranges = self._gradient_ranges_for_paint()
        span = ranges.get(col_idx)
        if span is None or self.is_heatmap_summary_row(row_idx):
            return ""
        col = self._cols[col_idx]
        if span.get("kind") == "bool":
            raw = self._coerce_bool_value(numeric_value(self._rows[row_idx], col.key))
            if raw not in (True, False):
                return ""
            count = int(span.get("true_count" if raw is True else "false_count") or 0)
            band = "true / green range" if raw is True else "false / red range"
            return (
                "Full range: false–true. "
                f"Range band: {band}. This value appears {self._format_count(count)}."
            )

        value = self._coerce_numeric_value(numeric_value(self._rows[row_idx], col.key))
        if value is None:
            return ""

        lower_fence = span.get("lower_fence")
        upper_fence = span.get("upper_fence")
        general_lo = span["general_lo"]
        general_hi = span["general_hi"]
        full_lo = span["full_lo"]
        full_hi = span["full_hi"]
        outlier_count = int(span.get("outlier_count") or 0)
        counts = span.get("counts") or {}
        value_count = int(counts.get(self._numeric_value_key(value), 0))
        band = self._range_band(value, general_lo, general_hi, lower_fence, upper_fence)
        if (col.key.startswith('_armor.damageModifier.') or col.key=='_armor._resistance_total') and band not in ('outlier','single-value range'):
            band=_gradient_band_label(_gradient_band_index(1-(value-general_lo)/(general_hi-general_lo)))

        return (
            f"Full range: {full_lo:g}–{full_hi:g}. "
            f"Normal range: {general_lo:g}–{general_hi:g}. "
            f"{outlier_count} outlier(s). "
            f"Range band: {band}. This value appears {self._format_count(value_count)}."
        )

    def _summary_row_tooltip(self, row_idx: int, col_idx: int) -> str:
        if not self.is_heatmap_summary_row(row_idx):
            return ""
        if self._numeric_gradient_dirty:
            self._recompute_numeric_gradient_ranges()
        col = self._cols[col_idx]
        label = self._summary_row_label(row_idx)
        span = self._gradient_ranges_for_paint().get(col_idx) or {}
        kind = self._summary_row_kind(row_idx)
        if col.key == "type":
            return label
        if span.get("kind") != "numeric":
            return ""
        prefix = "all" if kind == "all" else "visible"
        avg = self._summary_average_value(row_idx,col_idx)
        count = int(span.get(f"{prefix}_count") or 0)
        lo = span.get(f"{prefix}_full_lo")
        hi = span.get(f"{prefix}_full_hi")
        if avg is None or count <= 0:
            return ""
        range_text = f" Full range: {lo:g}–{hi:g}." if lo is not None and hi is not None else ""
        return f"{label} for {col.title}: {avg:g} from {count} finite value(s).{range_text}"

    def _notify_numeric_gradient_source_changed(self, col_idx: int) -> None:
        if not self._numeric_gradient_enabled and not self._averages_enabled():
            return
        if not self._numeric_gradient_column_allowed(col_idx):
            return
        self._invalidate_numeric_gradient((col_idx,))
        if self.rowCount() <= 0:
            return
        top = self.index(0, col_idx)
        bottom = self.index(self.rowCount() - 1, col_idx)
        self.dataChanged.emit(top, bottom, [Qt.DisplayRole, Qt.BackgroundRole, Qt.ToolTipRole])

    def _emit_changed_cells(self, changed: list[tuple[int, int]], *, roles=None) -> None:
        if not changed:
            return
        if roles is None:
            roles = [
                Qt.DisplayRole, Qt.EditRole, Qt.BackgroundRole,
                Qt.ToolTipRole, Qt.ForegroundRole, PENDING_STATE_ROLE,
            ]
        rows_by_column: dict[int, list[int]] = {}
        for row_idx, col_idx in changed:
            rows_by_column.setdefault(col_idx, []).append(row_idx)
        # Emit one bounded range per changed column rather than one signal per
        # cell. During a batch the proxy's dynamic sorting is suspended, so all
        # ranges are applied before one final re-sort without falsely marking
        # unrelated columns in a wide rectangular selection as changed.
        for col_idx, rows in rows_by_column.items():
            self.dataChanged.emit(
                self.index(min(rows), col_idx),
                self.index(max(rows), col_idx),
                roles,
            )

    @staticmethod
    def _is_source_targeted_row(row: dict) -> bool:
        return any(marker in row for marker in (
            "_field_sources", "_all_source_nodes", "_engine_default_candidates"))

    @staticmethod
    def _ensure_original_state(row: dict, key: str) -> None:
        original_values = row.setdefault("_original_values", {})
        if key not in original_values:
            original_values[key] = row.get(key)
        if RowTableModel._is_source_targeted_row(row):
            row.setdefault("_original_field_sources", dict(row.get("_field_sources") or {}))
            row.setdefault("_original_field_source_nodes", dict(row.get("_field_source_nodes") or {}))
            row.setdefault("_original_inherited_keys", set(row.get("_inherited_keys") or set()))
            row.setdefault("_original_engine_default_keys", set(row.get("_engine_default_keys") or set()))
            row.setdefault("_original_compatibility_fallback_keys",
                           set(row.get("_compatibility_fallback_keys") or set()))

    @staticmethod
    def _value_matches_original(row: dict, key: str) -> bool:
        from .unit_defaults import values_equal
        original_values = row.get("_original_values") or {}
        return key in original_values and values_equal(row.get(key), original_values.get(key))

    @staticmethod
    def _restore_original_state(row: dict, key: str) -> None:
        original_values = row.get("_original_values") or {}
        if key in original_values:
            row[key] = original_values[key]
        if not RowTableModel._is_source_targeted_row(row):
            return
        edited = row.get("_edited_keys")
        if isinstance(edited, dict):
            edited.pop(key, None)
        deleted = row.get("_deleted_keys")
        if isinstance(deleted, dict):
            deleted.pop(key, None)

        field_sources = row.setdefault("_field_sources", {})
        field_source_nodes = row.setdefault("_field_source_nodes", {})
        original_sources = row.get("_original_field_sources") or {}
        original_source_nodes = row.get("_original_field_source_nodes") or {}
        if key in original_sources:
            field_sources[key] = original_sources[key]
            if key in original_source_nodes:
                field_source_nodes[key] = original_source_nodes[key]
            else:
                field_source_nodes.pop(key, None)
        else:
            field_sources.pop(key, None)
            field_source_nodes.pop(key, None)

        inherited = row.setdefault("_inherited_keys", set())
        if key in (row.get("_original_inherited_keys") or set()):
            inherited.add(key)
        else:
            inherited.discard(key)

        defaults = row.setdefault("_engine_default_keys", set())
        compatibility = row.setdefault("_compatibility_fallback_keys", set())
        default_values = row.setdefault("_engine_default_values", {})
        candidates = row.get("_engine_default_candidates") or {}
        if key in (row.get("_original_engine_default_keys") or set()):
            defaults.add(key)
            compatibility.discard(key)
            default_values[key] = original_values.get(key, candidates.get(key))
        elif key in (row.get("_original_compatibility_fallback_keys") or set()):
            compatibility.add(key)
            defaults.discard(key)
            default_values[key] = original_values.get(key, candidates.get(key))
        else:
            defaults.discard(key)
            compatibility.discard(key)
            default_values.pop(key, None)
        row.setdefault("_target_auto_suppressed_keys", set()).discard(key)

    @staticmethod
    def _prune_inferred_source_metadata_after_value_restore(row: dict, key: str) -> None:
        """Drop auto/inferred source state when a value edit returns to baseline.

        Explicitly committed Source Locations choices and true source-only
        operations remain intact. They are independent of Datasheet value undo.
        """
        committed = key in (row.get("_source_committed_keys") or set())
        source_only = key in (row.get("_source_only_keys") or set())
        if committed or source_only:
            return
        row.setdefault("_preferred_targets", {}).pop(key, None)
        row.setdefault("_source_placements", {}).pop(key, None)

    @staticmethod
    def _restage_source_operation_after_value_restore(row: dict, key: str) -> None:
        """Keep only an independent explicit-source move/reorder after value undo."""
        placements = row.get("_source_placements") or {}
        source_only = key in (row.get("_source_only_keys") or set())
        committed = key in (row.get("_source_committed_keys") or set())
        original_source = str((row.get("_original_field_sources") or {}).get(key) or "")
        target = str((row.get("_preferred_targets") or {}).get(key) or original_source)
        placement = placements.get(key) or {}
        source_occurrence = placement.get("source_occurrence") if isinstance(placement, dict) else None
        target_occurrence = placement.get("unit_occurrence") if isinstance(placement, dict) else None
        occurrence_move = bool(
            original_source and target == original_source
            and source_occurrence is not None and target_occurrence is not None
            and int(source_occurrence) != int(target_occurrence))
        placement_move = bool(
            original_source and isinstance(placement, dict) and placement
            and not bool(placement.get("original_position")))
        structural_move = bool(
            original_source and target
            and (target != original_source or occurrence_move or placement_move))
        if not source_only and not (committed and structural_move):
            return
        if not target:
            return
        row.setdefault("_edited_keys", {})[key] = target
        row.setdefault("_source_only_keys", set()).add(key)
        deleted = row.setdefault("_deleted_keys", {})
        if original_source and (target != original_source or occurrence_move):
            deleted[key] = original_source
        else:
            deleted.pop(key, None)
        row.setdefault("_inherited_keys", set()).discard(key)
        row.setdefault("_engine_default_keys", set()).discard(key)
        row.setdefault("_compatibility_fallback_keys", set()).discard(key)
        row.setdefault("_engine_default_values", {}).pop(key, None)

    @staticmethod
    def _row_has_file_changes(row: dict) -> bool:
        return bool((row.get("_edited_keys") or {}) or (row.get("_deleted_keys") or {}))

    def _finish_edit_state(self, row_idx: int, row: dict, key: str) -> None:
        # Effective values can match while the requested source operation still
        # differs (for example deleting a redundant explicit key or moving a
        # key to another file).  Do not collapse those operations into a no-op.
        deleted = row.get("_deleted_keys") or {}
        if key not in deleted and self._value_matches_original(row, key):
            self._restore_original_state(row, key)
            self._prune_inferred_source_metadata_after_value_restore(row, key)
            self._restage_source_operation_after_value_restore(row, key)
        if self._row_has_file_changes(row):
            self.mark_dirty(row_idx)
        else:
            self.unmark_dirty(row_idx)

    @staticmethod
    def _show_fallback_after_delete(row: dict, key: str, deleted_source: str) -> None:
        from .units_mapper import fallback_value_for_key
        excluded_node = (row.get("_original_field_source_nodes") or {}).get(key)
        value, source_path, origin, source_node = fallback_value_for_key(
            row, key, deleted_source, excluded_node)
        row[key] = value
        field_sources = row.setdefault("_field_sources", {})
        field_source_nodes = row.setdefault("_field_source_nodes", {})
        inherited = row.setdefault("_inherited_keys", set())
        defaults = row.setdefault("_engine_default_keys", set())
        compatibility = row.setdefault("_compatibility_fallback_keys", set())
        default_values = row.setdefault("_engine_default_values", {})
        if origin == "explicit":
            field_sources[key] = source_path
            if source_node is not None:
                field_source_nodes[key] = source_node
            else:
                field_source_nodes.pop(key, None)
            inherited.discard(key)
            defaults.discard(key)
            compatibility.discard(key)
            default_values.pop(key, None)
        elif origin == "inherited":
            field_sources.pop(key, None)
            field_source_nodes.pop(key, None)
            inherited.add(key)
            defaults.discard(key)
            compatibility.discard(key)
            default_values.pop(key, None)
        elif origin == "engine_default":
            field_sources.pop(key, None)
            field_source_nodes.pop(key, None)
            inherited.discard(key)
            defaults.add(key)
            compatibility.discard(key)
            default_values[key] = value
        elif origin == "compatibility":
            field_sources.pop(key, None)
            field_source_nodes.pop(key, None)
            inherited.discard(key)
            defaults.discard(key)
            compatibility.add(key)
            default_values[key] = value
        else:
            field_sources.pop(key, None)
            field_source_nodes.pop(key, None)
            inherited.discard(key)
            defaults.discard(key)
            compatibility.discard(key)
            default_values.pop(key, None)

    def _apply_legacy_value_no_emit(self, row_idx: int, col_idx: int, value: Any) -> bool:
        """Preserve the legacy item-sheet model path outside source-targeted units."""
        col = self._cols[col_idx]
        row = self._rows[row_idx]
        key = col.key
        parsed = value
        self._ensure_original_state(row, key)

        if col.editor == ED_COMMENT:
            from .units_mapper import _set_inline_comment, _COMMENT_TARGET
            node = row.get("_ref")
            target = _COMMENT_TARGET.get(key)
            if node is not None and target is not None:
                _set_inline_comment(node, target, str(parsed))
            row[key] = str(parsed)
        elif col.editor == ED_YAML:
            row[key] = str(parsed)
        else:
            row[key]=parsed

        if self._value_matches_original(row, key):
            self._restore_original_state(row, key)
            self.unmark_dirty(row_idx)
        else:
            self.mark_dirty(row_idx)
        return True

    def _apply_value_no_emit(self, row_idx: int, col_idx: int, value: Any) -> bool:
        """Apply a value while retaining exact source-target/origin metadata."""
        if not (0 <= row_idx < len(self._rows)) or not (0 <= col_idx < len(self._cols)):
            return False

        col = self._cols[col_idx]
        row = self._rows[row_idx]
        if not self._is_source_targeted_row(row):
            return self._apply_legacy_value_no_emit(row_idx, col_idx, value)
        key = col.key
        if key in ('type','armor'):return False
        if key in ('_label','_armor._label'):return self.setData(self.index(row_idx,col_idx),value)
        explicit_empty_string = key == "liveAlien" and value in ('""', "''")
        if explicit_empty_string:
            value = ""
        self._ensure_original_state(row, key)

        if col.editor == ED_COMMENT:
            row[key] = str(value)
            self._record_edit(row, key)
            self._finish_edit_state(row_idx, row, key)
            return True

        if col.editor == ED_YAML:
            text = str(value)
            if text == "":
                original_sources = row.get("_original_field_sources") or {}
                if key not in original_sources:
                    self._restore_original_state(row, key)
                    self._finish_edit_state(row_idx, row, key)
                    return True
                deleted_source = str(original_sources.get(key) or "")
                self._record_delete(row, key)
                self._show_fallback_after_delete(row, key, deleted_source)
            else:
                row[key] = text
                self._record_edit(row, key)
            self._finish_edit_state(row_idx, row, key)
            return True

        parsed=value

        # Clearing a value that originated only from inheritance/default simply
        # restores that effective fallback and creates no YAML deletion.
        from ruamel.yaml.scalarstring import ScalarString
        if (parsed is None or parsed == "" and not isinstance(parsed,ScalarString)) and not explicit_empty_string:
            original_sources = row.get("_original_field_sources") or {}
            if key not in original_sources:
                self._restore_original_state(row, key)
                self._finish_edit_state(row_idx, row, key)
                return True
            deleted_source = str(original_sources.get(key) or "")
            self._record_delete(row, key)
            self._show_fallback_after_delete(row, key, deleted_source)
        else:
            row[key] = parsed
            self._record_edit(row, key)

        self._finish_edit_state(row_idx, row, key)
        return True

    @timed_action('edit_bulk')
    def _apply_values_bulk(self, cells: list[tuple[int, int, Any]]) -> None:
        """Apply many edits as one transaction and one primary model update."""
        transaction_cells = [(int(row), int(col)) for row, col, _value in cells]
        self.batchEditStarted.emit(transaction_cells)
        changed: list[tuple[int, int]] = []
        try:
            changed_rows: set[int] = set()
            changed_cols: set[int] = set()
            changed_keys: set[str] = set()

            for row_idx, col_idx, value in cells:
                if not (0 <= col_idx < len(self._cols)):
                    continue
                if self._apply_value_no_emit(row_idx, col_idx, value):
                    changed.append((row_idx, col_idx))
                    changed_rows.add(row_idx)
                    changed_cols.add(col_idx)
                    changed_keys.add(self._cols[col_idx].key)

            if not changed:
                return

            if "type" in changed_keys:
                self._recompute_errors()
            else:
                self._recompute_errors_for_rows(changed_rows)

            gradient_cols = []
            if self._numeric_gradient_enabled or self._averages_enabled():
                gradient_cols = [c for c in changed_cols if self._numeric_gradient_column_allowed(c)]
                if gradient_cols:
                    self._invalidate_numeric_gradient(gradient_cols)

            self._emit_changed_cells(changed)

            for col_idx in sorted(gradient_cols):
                self.dataChanged.emit(
                    self.index(0, col_idx),
                    self.index(self.rowCount() - 1, col_idx),
                    [Qt.BackgroundRole, Qt.ToolTipRole],
                )
        finally:
            self.batchEditFinished.emit(list(changed))

    @timed_action('edit')
    def _apply_value(self, row_idx: int, col_idx: int, value: Any) -> None:
        """
        Low-level write of *value* into one cell.
        Called by CellEditCommand.redo/undo for single-cell edits.
        """
        if not (0 <= col_idx < len(self._cols)):
            return
        if not self._apply_value_no_emit(row_idx, col_idx, value):
            return

        if self._cols[col_idx].key == "type":
            self._recompute_errors()
        else:
            self._recompute_errors_for_rows({row_idx})

        self._emit_changed_cells([(row_idx, col_idx)])
        self._notify_numeric_gradient_source_changed(col_idx)

    def set_preview_focus_cell(self, cell: tuple[int, str] | None) -> None:
        """Set the one Datasheet cell highlighted by Preview Changes navigation."""
        normalized = None
        if cell is not None:
            row_idx, key = int(cell[0]), str(cell[1])
            if 0 <= row_idx < len(self._rows):
                normalized = (row_idx, key)
        if normalized == self._preview_focus_cell:
            return
        old = self._preview_focus_cell
        self._preview_focus_cell = normalized
        for candidate in (old, normalized):
            if candidate is None:
                continue
            row_idx, key = candidate
            try:
                col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
            except StopIteration:
                continue
            idx = self.index(row_idx, col_idx)
            self.dataChanged.emit(idx, idx, [PREVIEW_FOCUS_ROLE])

    # ── dirty tracking ────────────────────────────────────────────────────────

    def mark_dirty(self, row: int) -> None:
        self._dirty.add(row)

    def unmark_dirty(self, row: int) -> None:
        self._dirty.discard(row)

    def clear_dirty(self) -> None:
        self._dirty.clear()
        self.set_preview_focus_cell(None)
        for row in self._rows:
            if not self._is_source_targeted_row(row):
                if isinstance(row.get("_original_values"), dict):
                    row["_original_values"].clear()
                continue
            edited = row.get("_edited_keys") if isinstance(row.get("_edited_keys"), dict) else {}
            deleted = row.get("_deleted_keys") if isinstance(row.get("_deleted_keys"), dict) else {}
            field_sources = row.setdefault("_field_sources", {})
            field_source_nodes = row.setdefault("_field_source_nodes", {})
            all_nodes = row.get("_all_source_nodes") or {}
            original_sources = row.get("_original_field_sources") or {}
            original_source_nodes = row.get("_original_field_source_nodes") or {}
            for key, target in list(edited.items()):
                if target:
                    field_sources[key] = target
                    if target == original_sources.get(key) and key in original_source_nodes:
                        target_node = original_source_nodes.get(key)
                    else:
                        target_node = all_nodes.get(target)
                    if target_node is not None:
                        field_source_nodes[key] = target_node
            for key, deleted_source in list(deleted.items()):
                if key in edited or field_sources.get(key) != deleted_source:
                    continue
                current_node = field_source_nodes.get(key)
                deleted_node = original_source_nodes.get(key)
                if current_node is None or current_node is deleted_node:
                    field_sources.pop(key, None)
                    field_source_nodes.pop(key, None)
            edited.clear()
            deleted.clear()
            row.setdefault("_preferred_targets", {}).clear()
            row.setdefault("_target_auto_suppressed_keys", set()).clear()
            row.setdefault("_source_only_keys", set()).clear()
            row.setdefault("_source_placements", {}).clear()
            row.setdefault("_source_location_pins", set()).clear()
            row.setdefault("_source_committed_keys", set()).clear()
            row.pop("_source_target_staged", None)
            row["_original_field_sources"] = dict(field_sources)
            row["_original_field_source_nodes"] = dict(field_source_nodes)
            row["_original_inherited_keys"] = set(row.get("_inherited_keys") or set())
            row["_original_engine_default_keys"] = set(row.get("_engine_default_keys") or set())
            row["_original_compatibility_fallback_keys"] = set(
                row.get("_compatibility_fallback_keys") or set())
            row.setdefault("_original_values", {}).clear()

    def is_dirty(self, row: int) -> bool:
        return row in self._dirty

    def dirty_row_indices(self) -> set[int]:
        return set(self._dirty)

    def has_dirty(self) -> bool:
        return bool(self._dirty)

    # ── Qt overrides ──────────────────────────────────────────────────────────

    def has_errors(self) -> bool:
        return bool(self._errors)

    def rowCount(self, parent=QModelIndex()):
        extra = self.heatmap_summary_row_count()
        return len(self._rows) + extra

    def columnCount(self, parent=QModelIndex()): return len(self._cols)

    def set_sort_header_font(self, font: QFont) -> None:
        updated = QFont(font)
        if updated == self._sort_header_font:
            return
        self._sort_header_font = updated
        if self._cols:
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self._cols) - 1)

    def set_sort_header_levels(self, levels) -> None:
        """Expose active multi-sort priorities directly in datasheet headers."""
        updated: dict[int, tuple[int, object, bool]] = {}
        for priority, level in enumerate(levels or (), start=1):
            if len(level) < 2:
                continue
            column, order = int(level[0]), level[1]
            empty_last = bool(level[2]) if len(level) > 2 else False
            if 0 <= column < len(self._cols):
                updated[column] = (priority, order, empty_last)
        if updated == self._sort_header_levels:
            return
        self._sort_header_levels = updated
        if self._cols:
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self._cols) - 1)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        # Qt can query an old header section while a model is being replaced.
        if orientation == Qt.Horizontal and not 0<=section<len(self._cols):return None
        if orientation == Qt.Horizontal:
            if role == Qt.DisplayRole:
                title = self._cols[section].title
                sort_info = self._sort_header_levels.get(section)
                if sort_info is not None:
                    priority, order, _empty_last = sort_info
                    arrow = "↑" if order == Qt.SortOrder.AscendingOrder else "↓"
                    return f"{title} {arrow}{priority}"
                return title
            if role == Qt.FontRole:
                if section in self._sort_header_levels:
                    font = QFont(self._sort_header_font)
                    font.setBold(True)
                    return font
                return None
            if role == Qt.ToolTipRole:
                col = self._cols[section]
                if col.key == "_stats_avg":
                    base_tip = (
                        "Stat Avg  [_stats_avg]\n"
                        "Read-only computed column; selectable independently of the heatmap. Rounded average of all available unit stat columns "
                        "for this row: TU, Stamina, Health, Bravery, Reactions, Firing, Throwing, "
                        "Strength, Psi Strength, Psi Skill, Melee, and Mana when present. "
                        "Includes armor stat bonuses/penalties and Effective armor as one additional stat. "
                        "Immune is excluded from finite footer averages."
                    )
                elif col.key == "_stats_weighted":
                    base_tip = (
                        "Stat Score  [_stats_weighted]\n"
                        "Read-only computed column; selectable independently of the heatmap. Rounded weighted stat average for this row. "
                        "Includes armor stat bonuses/penalties. Tier 1 (weight 4): TU, Firing, Health, Effective armor. Tier 2: Melee, Strength, Reactions. "
                        "Tier 3: Stamina, Bravery. Tier 4: Throwing, Psi Strength, Psi Skill/Psi Defense, Mana."
                    )
                else:
                    base_tip = f"{col.title}  [{col.key}]"
                sort_info = self._sort_header_levels.get(section)
                if sort_info is None:
                    return base_tip
                priority, order, empty_last = sort_info
                direction = ("ascending / low to high"
                             if order == Qt.SortOrder.AscendingOrder
                             else "descending / high to low")
                empty_text = "empty values last" if empty_last else "normal empty-value ordering"
                return f"{base_tip}\nSort priority {priority}: {direction}; {empty_text}."
        elif orientation == Qt.Vertical:
            if role == Qt.DisplayRole:
                return "" if self.is_heatmap_summary_row(section) else section + 1
        return None

    def _summary_row_data(self, index, role=Qt.DisplayRole):
        row_idx = index.row()
        col = self._cols[index.column()]
        key = col.key

        if role in (Qt.DisplayRole, Qt.EditRole):
            if key == "type":
                return self._summary_row_label(row_idx)
            if key == "_source_file":
                return "Heatmap"
            if key == "_row_num":
                return ""
            if col.typ in (int, float) and self._numeric_gradient_column_allowed(index.column()):
                value = self._summary_average_value(row_idx, index.column())
                if value is None:
                    return ""
                return value if role == Qt.EditRole else str(value)
            return ""

        if role == Qt.BackgroundRole:
            return _HEATMAP_SUMMARY_BG

        if role == Qt.ToolTipRole:
            return self._summary_row_tooltip(row_idx, index.column())

        return None

    @staticmethod
    @lru_cache(maxsize=4096)
    def _canonical_target_path(path: str) -> str:
        return os.path.normcase(os.path.abspath(str(path or "")))

    def set_valid_source_targets(self, paths) -> None:
        """Supply the loaded writable source registry used by pending-state paint."""
        self._valid_source_targets = {
            self._canonical_target_path(str(path)) for path in (paths or ()) if str(path or "")
        }

    def _source_target_is_valid(self, path: str) -> bool:
        path = str(path or "")
        if not path:
            return False
        if self._valid_source_targets is None:
            return True
        return self._canonical_target_path(path) in self._valid_source_targets

    def pending_state_for_cell(self, row_idx: int, key: str) -> int:
        if not (0 <= int(row_idx) < len(self._rows)):
            return PENDING_STATE_NONE
        row = self._rows[int(row_idx)]
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        pins = row.get("_source_location_pins") or set()
        if isinstance(edited, dict) and key in edited:
            return (PENDING_STATE_RESOLVED
                    if self._source_target_is_valid(str(edited.get(key) or ""))
                    else PENDING_STATE_UNRESOLVED)
        if isinstance(deleted, dict) and key in deleted:
            return (PENDING_STATE_RESOLVED
                    if self._source_target_is_valid(str(deleted.get(key) or ""))
                    else PENDING_STATE_UNRESOLVED)
        if key in pins:
            current = str((row.get("_preferred_targets") or {}).get(key)
                          or (row.get("_field_sources") or {}).get(key) or "")
            return (PENDING_STATE_RESOLVED
                    if self._source_target_is_valid(current)
                    else PENDING_STATE_UNRESOLVED)
        return PENDING_STATE_NONE

    def _invalidate_paint_values(self,top=None,bottom=None,*_):
        cached=getattr(self,'_paint_values_cache',None)
        if not cached:return
        if top is None or bottom is None:
            cached.clear();return
        r0,r1,c0,c1=top.row(),bottom.row(),top.column(),bottom.column()
        for row,col in list(cached):
            if r0<=row<=r1 and c0<=col<=c1:cached.pop((row,col),None)

    def paint_values(self,index):
        """Bounded scalar role reuse, invalidated by the model's own notifications."""
        cached=getattr(self,'_paint_values_cache',None)
        if cached is None:
            cached=self._paint_values_cache=OrderedDict()
            self._paint_stats=[0,0,0.]
            self.dataChanged.connect(self._invalidate_paint_values)
            self.modelReset.connect(self._invalidate_paint_values)
        key=index.row(),index.column()
        self._paint_stats[0]+=1
        if key in cached:
            self._paint_stats[1]+=1
            cached.move_to_end(key);return cached[key]
        started=perf_counter()
        field=self._cols[index.column()].key
        result=(self.data(index,Qt.DisplayRole),self.data(index,Qt.ForegroundRole),
                self.data(index,Qt.BackgroundRole),self.data(index,Qt.FontRole),
                self.pending_state_for_cell(index.row(),field),self._preview_focus_cell==(index.row(),field))
        cached[key]=result
        self._paint_stats[2]+=(perf_counter()-started)*1000
        while len(cached)>4096:cached.popitem(last=False)
        return result

    def display_value(self,row,column):
        return next(self.filter_values(row,(column,)))[1]

    def filter_values(self, row_number, columns):
        row=self._rows[row_number]
        for column in columns:
            col=self._cols[column];key=col.key;value=numeric_value(row,key)
            if key in ('_label','_armor._label'):
                session=getattr(self,'_domain_session',None)
                from .field_history import localized_name
                yield column,localized_name(session,'armors' if key=='_armor._label' else 'units',str(row.get('armor' if key=='_armor._label' else 'type','')))[0] if session else str(row.get('type',''))
                continue
            if key=='liveAlien' and value=='' and (key in (row.get('_field_sources') or {}) or key in (row.get('_inherited_keys') or set()) or key in (row.get('_edited_keys') or {})):
                yield column,'""'
            elif value is None or value=='':yield column,''
            elif col.typ is bool and isinstance(value,bool):yield column,'T' if value else 'F'
            else:yield column,str(value)

    def data(self,index,role=Qt.DisplayRole):
        result=self._data_value(index,role)
        if role==Qt.ToolTipRole and index.isValid() and not self.is_heatmap_summary_row(index.row()):
            col=self._cols[index.column()];field=col.key;session=getattr(self,'_domain_session',None)
            section='armors' if field.startswith('_armor.') else 'units'
            field=field[7:] if section=='armors' else field
            value=self._rows[index.row()].get(col.key,'')
            if col.editor==ED_YAML and isinstance(value,str):
                try:
                    from ..io.domain_text import parser,plain
                    value=plain(parser().load(value))
                except Exception:pass
            from .advisory import text
            note=text(section,field,value,session,ident=str(self._rows[index.row()].get('armor' if section=='armors' else 'type','')))
            if note:result=note+('\n'+str(result) if result else '')
        return result

    def _data_value(self, index, role=Qt.DisplayRole):
        if role in (Qt.DecorationRole,Qt.CheckStateRole,Qt.TextAlignmentRole,Qt.SizeHintRole):return None
        if not index.isValid():
            return None
        if self.is_heatmap_summary_row(index.row()):
            return self._summary_row_data(index, role)

        row = self._rows[index.row()]
        col = self._cols[index.column()]
        key = col.key

        session = getattr(self, "_domain_session", None)
        if key in ('_label','_armor._label'):
            from .field_history import localized_name,name_tooltip
            if role in (Qt.DisplayRole,Qt.EditRole):return localized_name(session,'armors' if key=='_armor._label' else 'units',str(row.get('armor' if key=='_armor._label' else 'type','')))[0] if session else str(row.get('type',''))
            if role==Qt.FontRole and session is not None:
                _,name_key,_,_=localized_name(session,'armors' if key=='_armor._label' else 'units',str(row.get('armor' if key=='_armor._label' else 'type','')))
                if ('@language',name_key,str(getattr(session.units._cosmetics_index,'selected_language',''))) in session.changes:
                    font=QFont();font.setBold(True);return font
            if role==Qt.ToolTipRole:return name_tooltip(session,'armors' if key=='_armor._label' else 'units',str(row.get('armor' if key=='_armor._label' else 'type',''))) if session else str(row.get('type',''))
            return None
        if session is not None and key.startswith('tags.'):
            if role==Qt.ToolTipRole:
                from .tag_catalog import tooltip
                origin=session.source('units',str(row.get('type','')),key)
                return tooltip(session,key)+'\n'+str(origin.path if origin else '')
            if role==Qt.FontRole and ('units',str(row.get('type','')),key) in session.changes:
                font=QFont();font.setBold(True);return font
        if session is not None and key.startswith("_armor."):
            armor_id = str(row.get("armor") or "")
            field = key[7:]
            pending = session.changes.get(("armors", armor_id, field))
            if field.startswith('damageModifier.'):
                pending=session.changes.get(("armors",armor_id,'damageModifier'))
            if role == Qt.FontRole and pending is not None:
                font = QFont()
                font.setBold(True)
                return font
            if role == Qt.ToolTipRole:
                if field.startswith('tags.'):
                    from .tag_catalog import tooltip
                    origin=session.source('armors',armor_id,field)
                    return tooltip(session,key)+'\n'+str(origin.path if origin else '')
                if field.startswith('_'):
                    meanings={
                        '_protection_total':'Front + left (side + left difference) + right (side) + rear + under.',
                        '_resistance_total':'Sum of all 20 effective damage modifiers; missing entries default to 1. Lower is better.',
                        '_stat_total':'Sum of the armor stat bonuses and penalties. These also adjust the individual unit stats.',
                        '_effective':'Total protection / mean of all 20 effective damage modifiers. All-zero modifiers: Immune; omitted from finite averages.',
                    }
                    return meanings.get(field,'Computed armor value')
                origin = session.source("armors", armor_id, field)
                details = f"Shared armor: {armor_id}\narmors: / {field}"
                if field.startswith('damageModifier.'):
                    details += "\nLower is better: damage multiplier; 1 = normal, 0 = immune to this resistance type."
                    if origin is None:details += "\nEngine default: 1.0"
                if origin:
                    details += f"\n{origin.path}\nOccurrence {origin.occurrence+1}, line {session.field_line(origin, field)+1}"
                else:
                    from .engine_defaults import resolve,origin_text
                    _,kind=resolve(session,'armors',armor_id,field)
                    details += '\n'+(origin_text(session,'armors',armor_id,field,kind) or 'No explicit loaded value')
                if pending is not None:
                    details += f"\nPending destination: {pending.target.path}"
                return details

        if role == Qt.EditRole:
            val = row.get(key, "")
            if key == "liveAlien" and val == "" and (
                    key in (row.get("_field_sources") or {})
                    or key in (row.get("_inherited_keys") or set())
                    or key in (row.get("_edited_keys") or {})):
                return '""'
            return "" if val is None else val

        if role == Qt.DisplayRole:
            if key in row.get('_unresolved_default_keys',()):return ''
            if key in row.get('_hidden_default_keys',()) and key in row.get('_engine_default_keys',()):return ''
            val = numeric_value(row,key)
            if key in row.get('_effective_stats',{}):
                return f'{val:g}*' 
            # Explicit/inherited liveAlien empty strings are meaningful and
            # must not look like missing cells.  Show the YAML spelling.
            if key == "liveAlien" and val == "" and (
                    key in (row.get("_field_sources") or {})
                    or key in (row.get("_inherited_keys") or set())
                    or key in (row.get("_edited_keys") or {})):
                return '""'
            # Only missing/None/empty-string are visually empty.  Explicit
            # numeric zero, string "0", and boolean false are real source
            # values and must be rendered, not collapsed through falsy tests.
            if val is None or val == "":
                from ruamel.yaml.scalarstring import ScalarString
                if isinstance(val,ScalarString):return '""'
                return ""
            if col.typ is bool:
                if val is True:  return "T"
                if val is False: return "F"
                # Some rulesets use literal 0/1 numeric sentinel values in
                # boolean-like fields. Show those explicit values rather than
                # making them look like truly empty/missing cells.
                return str(val)
            from .cell_text import single_line,yaml_cell
            return yaml_cell(val) if isinstance(val,str) and col.editor==ED_YAML else single_line(val)

        if role == Qt.ForegroundRole:
            semantic_colour = semantic_value_foreground(
                semantic_value_kind_for_row(row, key))
            if semantic_colour is not None:
                return semantic_colour

        if role == PENDING_STATE_ROLE:
            return self.pending_state_for_cell(index.row(), key)

        if role == PREVIEW_FOCUS_ROLE:
            return self._preview_focus_cell == (index.row(), key)

        if role == Qt.BackgroundRole:
            if (index.row(), index.column()) in self._errors:
                return QColor(255, 220, 220)
            gradient = self._numeric_gradient_color(index.row(), index.column())
            if gradient is not None:
                return gradient

        if role == Qt.ToolTipRole:
            msg = self._errors.get((index.row(), index.column()))
            if msg:
                return msg
            heat = self._numeric_gradient_tooltip(index.row(), index.column())
            parts: list[str] = []
            val = row.get(key, "")
            if key in row.get('_effective_stats',{}):
                modifier=row.get('_armor_modifiers',{}).get(key,0)
                effective=row['_effective_stats'][key]
                base_label=val if val not in (None,'') else '0 (not explicitly set)'
                parts.append(f'* Armor modifier applied\nBase: {base_label}\nArmor: {modifier:+g}\nEffective: {effective:g}\nEditing changes the base value only.')
            field_source = str((row.get("_field_sources") or {}).get(key) or "")
            if key in (row.get("_compatibility_fallback_keys") or set()):
                parts.append(
                    "OXC compatibility fallback — omitted liveAlien resolves to "
                    "the unit type because a matching item exists; not present in YAML")
            elif key in (row.get("_engine_default_keys") or set()):
                if key == "liveAlien" and val == "~":
                    parts.append(
                        "Engine default: YAML null (~) — no matching item exists; "
                        "not present in YAML")
                else:
                    parts.append("Engine default — not present in YAML")
            elif key in (row.get("_inherited_keys") or set()):
                if key == "liveAlien" and val == "":
                    parts.append('Inherited explicit empty string ("") — live-alien recovery disabled')
                elif key == "liveAlien" and val == "~":
                    parts.append("Inherited explicit YAML null (~)")
                else:
                    parts.append("Value inherited from refNode template")
            elif key == "liveAlien" and field_source:
                if val == "":
                    parts.append('Explicit empty string ("") — live-alien recovery disabled')
                elif val == "~":
                    parts.append("Explicit YAML null (~)")
                else:
                    parts.append("Explicit liveAlien string")
                parts.append(f"Source: {field_source}")
            semantic_kind = semantic_value_kind_for_row(row, key)
            genuinely_unset = (
                semantic_kind == "normal"
                and not field_source
                and (val is None or (val == "" and col.editor in (ED_YAML, ED_COMMENT))))
            if genuinely_unset:
                parts.append(
                    "Not set — no explicit, inherited, engine-default, or compatibility value.")
            edited = row.get("_edited_keys") or {}
            if isinstance(edited, dict) and key in edited:
                target = str(edited.get(key) or "")
                parts.append(f"Pending insertion/move → {target}" if target else "Pending edit — source target required")
                if genuinely_unset:
                    parts.append("No field value will be written unless a value is entered.")
            preferred = (row.get("_preferred_targets") or {}).get(key)
            if preferred and key not in edited:
                parts.append(f"Preferred source target: {preferred}")
            if key in (row.get("_source_location_pins") or set()) and key not in edited:
                preferred_path = str((row.get("_preferred_targets") or {}).get(key) or "")
                if field_source:
                    parts.append(
                        "Source move pending — the current source is retained until "
                        "another source location is selected")
                elif preferred_path and self._source_target_is_valid(preferred_path):
                    parts.append(f"Pending Source Location → {preferred_path}")
                else:
                    parts.append(
                        "Unresolved source location — choose a source location for this field")
            if heat:
                parts.append(heat)
            if not parts and val is not None and val != "":
                parts.append(str(val))
            return "\n".join(parts) if parts else None

        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.NoItemFlags
        flags = Qt.ItemIsSelectable | Qt.ItemIsEnabled
        if self.is_heatmap_summary_row(index.row()):
            return flags
        try:
            col = self._cols[index.column()]
            key = col.key
            # Synthetic metadata/read-only columns should still be selectable
            # so their text can be copied, but they should not open editors.
            if key in ('_label','_armor._label') or (key not in ('type','armor') and not (key.startswith("_") and not key.startswith(("_comment.","_armor."))) and not key.startswith("_armor._")):
                flags |= Qt.ItemIsEditable
        except Exception:
            flags |= Qt.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.EditRole):
        """
        Public entry point called by Qt delegates.
        For the units sheet, CellEditCommand is pushed via NoSpinDelegate
        (which calls _apply_value directly).  This method handles the items
        sheet / any caller that bypasses the delegate.
        """
        if role != Qt.EditRole or not index.isValid():
            return False
        if self.is_heatmap_summary_row(index.row()):
            return False
        key=self._cols[index.column()].key
        if key in ('type','armor'):return False
        if key in ('_label','_armor._label'):
            session=getattr(self,'_domain_session',None)
            if session is None:return False
            row=self._rows[index.row()]
            session.change('armors' if key=='_armor._label' else 'units',str(row.get('armor' if key=='_armor._label' else 'type') or ''),'_label',str(value))
            return True
        if key.startswith(('_armor.','tags.')):
            if key.startswith('_armor._'):return False
            session=getattr(self,'_domain_session',None)
            if session is None:return False
            row=self._rows[index.row()]
            typ=self._cols[index.column()].typ
            try:
                from .advisory import parse_edit
                if self._cols[index.column()].editor==ED_YAML and isinstance(value,str):
                    from .collection_text import CollectionText
                    from .domain_project import MISSING
                    old=session.value('armors' if key.startswith('_armor.') else 'units',str(row.get('armor' if key.startswith('_armor.') else 'type') or ''),key[7:] if key.startswith('_armor.') else key)
                    parsed=CollectionText(key,{} if old is MISSING else old).decode(value)
                else:parsed=parse_edit(value,typ)
                session.change('armors' if key.startswith('_armor.') else 'units',str(row.get('armor' if key.startswith('_armor.') else 'type') or ''),key[7:] if key.startswith('_armor.') else key,parsed)
                return True
            except (ValueError,TypeError):
                return False
        try:
            column=self._cols[index.column()]
            if column.editor==ED_YAML and isinstance(value,str) and value.strip():
                from .collection_text import CollectionText
                CollectionText(key,{}).decode(value)
            elif column.editor not in (ED_YAML,ED_COMMENT):
                from .advisory import parse_edit
                value=parse_edit(value,column.typ)
            self._apply_value(index.row(), index.column(), value)
        except (ValueError,TypeError):return False
        return True

    @staticmethod
    def _record_edit(row: dict, key: str) -> None:
        edited = row.setdefault("_edited_keys", {})
        if not isinstance(edited, dict):
            row["_edited_keys"] = {}
            edited = row["_edited_keys"]
        original_sources = row.get("_original_field_sources") or row.get("_field_sources") or {}
        original_source = str(original_sources.get(key) or "")
        if not original_source and key.startswith("_comment."):
            from .units_mapper import _COMMENT_TARGET
            target_key = _COMMENT_TARGET.get(key)
            original_source = str(original_sources.get(target_key) or row.get("_source_path") or "")
        preferred = str((row.get("_preferred_targets") or {}).get(key) or "")
        target = preferred or original_source
        edited[key] = target
        # A later value edit supersedes the source-only marker while retaining
        # the selected destination and placement.
        row.setdefault("_source_only_keys", set()).discard(key)

        deleted = row.setdefault("_deleted_keys", {})
        if original_source and target and target != original_source:
            deleted[key] = original_source
        else:
            deleted.pop(key, None)
        row.setdefault("_inherited_keys", set()).discard(key)
        row.setdefault("_engine_default_keys", set()).discard(key)
        row.setdefault("_compatibility_fallback_keys", set()).discard(key)
        row.setdefault("_engine_default_values", {}).pop(key, None)

    @staticmethod
    def _record_delete(row: dict, key: str) -> None:
        original_sources = row.get("_original_field_sources") or row.get("_field_sources") or {}
        source = str(original_sources.get(key) or "")
        if not source:
            return
        deleted = row.setdefault("_deleted_keys", {})
        deleted[key] = source
        edited = row.setdefault("_edited_keys", {})
        edited.pop(key, None)

    def set_preferred_target(self, row_idx: int, key: str, target_path: str) -> bool:
        if not (0 <= row_idx < len(self._rows)) or not target_path or key == "type":
            return False
        row = self._rows[row_idx]
        row.setdefault("_preferred_targets", {})[key] = target_path
        row.setdefault("_target_auto_suppressed_keys", set()).discard(key)
        return True

    def set_preferred_targets_bulk(self, cells: list[tuple[int, str]], target_path: str) -> int:
        """Assign one pre-edit target and emit a single bounded refresh."""
        if not target_path:
            return 0
        changed: list[tuple[int, int]] = []
        for row_idx, key in cells:
            if not (0 <= row_idx < len(self._rows)) or key == "type":
                continue
            preferred = self._rows[row_idx].setdefault("_preferred_targets", {})
            if str(preferred.get(key) or "") == target_path:
                continue
            preferred[key] = target_path
            self._rows[row_idx].setdefault("_target_auto_suppressed_keys", set()).discard(key)
            try:
                col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
                changed.append((row_idx, col_idx))
            except StopIteration:
                pass
        self._emit_target_batch(changed)
        return len(changed)

    def _set_edit_target_no_emit(self, row_idx: int, key: str, target_path: str,
                                 *, allow_retarget_existing: bool = False) -> bool:
        if not (0 <= row_idx < len(self._rows)) or not target_path:
            return False
        row = self._rows[row_idx]
        original_source = str((row.get("_original_field_sources") or {}).get(key) or "")
        if key == "type" and target_path != original_source:
            return False
        edited = row.get("_edited_keys") or {}
        if key not in edited:
            return self.set_preferred_target(row_idx, key, target_path)
        current_target = str(edited.get(key) or "")
        if current_target == target_path:
            return False
        if original_source and current_target and current_target != original_source and not allow_retarget_existing:
            return False
        if original_source and target_path != original_source and not allow_retarget_existing and current_target:
            return False
        edited[key] = target_path
        row.setdefault("_preferred_targets", {})[key] = target_path
        row.setdefault("_target_auto_suppressed_keys", set()).discard(key)
        deleted = row.setdefault("_deleted_keys", {})
        if original_source and target_path != original_source:
            deleted[key] = original_source
        else:
            deleted.pop(key, None)
        if key not in deleted and self._value_matches_original(row, key):
            self._restore_original_state(row, key)
            if not (row.get("_edited_keys") or {}) and not (row.get("_deleted_keys") or {}):
                self.unmark_dirty(row_idx)
        else:
            self.mark_dirty(row_idx)
        return True

    def _emit_target_batch(self, changed: list[tuple[int, int]]) -> None:
        """Refresh many target changes once per affected field/column."""
        if not changed:
            return
        rows_by_column: dict[int, list[int]] = {}
        for row_idx, col_idx in changed:
            rows_by_column.setdefault(col_idx, []).append(row_idx)
        roles = [Qt.BackgroundRole, Qt.ToolTipRole, Qt.ForegroundRole,
                 Qt.DisplayRole, Qt.EditRole, PENDING_STATE_ROLE, PREVIEW_FOCUS_ROLE]
        for col_idx, rows in rows_by_column.items():
            self.dataChanged.emit(
                self.index(min(rows), col_idx),
                self.index(max(rows), col_idx),
                roles,
            )

    def set_edit_target(self, row_idx: int, key: str, target_path: str,
                        *, allow_retarget_existing: bool = False) -> bool:
        changed = self._set_edit_target_no_emit(
            row_idx, key, target_path,
            allow_retarget_existing=allow_retarget_existing)
        if not changed:
            return False
        try:
            col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
            self._emit_target_batch([(row_idx, col_idx)])
        except StopIteration:
            pass
        return True

    def set_edit_targets_bulk(self, cells: list[tuple[int, str]], target_path: str,
                              *, allow_retarget_existing: bool = False) -> int:
        """Assign one target to many edits without per-cell signal storms."""
        if not target_path:
            return 0
        changed: list[tuple[int, int]] = []
        for row_idx, key in cells:
            if self._set_edit_target_no_emit(
                    row_idx, key, target_path,
                    allow_retarget_existing=allow_retarget_existing):
                try:
                    col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
                    changed.append((row_idx, col_idx))
                except StopIteration:
                    pass
        self._emit_target_batch(changed)
        return len(changed)

    def stage_source_moves_bulk(self, cells: list[tuple[int, str]],
                                target_path: str) -> int:
        """Stage source-only moves while preserving each cell's current value.

        Existing value edits retain their pending value and only change target.
        Unedited explicit fields become move operations.  Inherited/default or
        otherwise implicit fields become explicit insertions at the destination.
        Selecting the original source cancels a source-only move but preserves a
        separate value edit.
        """
        if not target_path:
            return 0
        clean_cells = list(dict.fromkeys(
            (int(row_idx), str(key)) for row_idx, key in cells if str(key) != "type"))
        if not clean_cells:
            return 0
        self.batchEditStarted.emit(list(clean_cells))
        changed: list[tuple[int, int]] = []
        try:
            for row_idx, key in clean_cells:
                if not (0 <= row_idx < len(self._rows)):
                    continue
                row = self._rows[row_idx]
                self._ensure_original_state(row, key)
                original_source = str(
                    (row.get("_original_field_sources") or {}).get(key) or "")
                implicit_original = (
                    not original_source
                    or key in (row.get("_original_inherited_keys") or set())
                    or key in (row.get("_original_engine_default_keys") or set())
                    or key in (row.get("_original_compatibility_fallback_keys") or set()))
                edited = row.setdefault("_edited_keys", {})
                value_was_edited = key in edited

                if value_was_edited and implicit_original:
                    if str(edited.get(key) or "") == target_path:
                        did_change = False
                    else:
                        edited[key] = target_path
                        row.setdefault("_preferred_targets", {})[key] = target_path
                        row.setdefault("_target_auto_suppressed_keys", set()).discard(key)
                        row.setdefault("_deleted_keys", {}).pop(key, None)
                        row.setdefault("_inherited_keys", set()).discard(key)
                        row.setdefault("_engine_default_keys", set()).discard(key)
                        row.setdefault("_compatibility_fallback_keys", set()).discard(key)
                        row.setdefault("_engine_default_values", {}).pop(key, None)
                        row.setdefault("_source_only_keys", set()).discard(key)
                        self.mark_dirty(row_idx)
                        did_change = True
                elif value_was_edited:
                    did_change = self._set_edit_target_no_emit(
                        row_idx, key, target_path, allow_retarget_existing=True)
                    if key not in (row.get("_source_only_keys") or set()):
                        row.setdefault("_source_only_keys", set()).discard(key)
                elif not implicit_original and original_source and target_path == original_source:
                    did_change = False
                else:
                    # Record an explicit write even when the effective value is
                    # unchanged.  This is the structural operation requested by
                    # Change Source Location.
                    edited[key] = target_path
                    row.setdefault("_preferred_targets", {})[key] = target_path
                    row.setdefault("_target_auto_suppressed_keys", set()).discard(key)
                    deleted = row.setdefault("_deleted_keys", {})
                    if (not implicit_original and original_source
                            and target_path != original_source):
                        deleted[key] = original_source
                    else:
                        deleted.pop(key, None)
                    row.setdefault("_inherited_keys", set()).discard(key)
                    row.setdefault("_engine_default_keys", set()).discard(key)
                    row.setdefault("_compatibility_fallback_keys", set()).discard(key)
                    row.setdefault("_engine_default_values", {}).pop(key, None)
                    row.setdefault("_source_only_keys", set()).add(key)
                    self.mark_dirty(row_idx)
                    did_change = True

                if not did_change:
                    continue
                try:
                    col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
                    changed.append((row_idx, col_idx))
                except StopIteration:
                    pass
            self._emit_target_batch(changed)
            return len(changed)
        finally:
            self.batchEditFinished.emit(list(changed))

    def clear_edit_targets_bulk(self, cells: list[tuple[int, str]]) -> int:
        """Keep pending values but return selected edits to unresolved state."""
        changed: list[tuple[int, int]] = []
        for row_idx, key in cells:
            if not (0 <= row_idx < len(self._rows)):
                continue
            row = self._rows[row_idx]
            edited = row.get("_edited_keys") or {}
            if key not in edited or not str(edited.get(key) or ""):
                continue
            edited[key] = ""
            row.setdefault("_preferred_targets", {}).pop(key, None)
            row.setdefault("_target_auto_suppressed_keys", set()).add(key)
            self.mark_dirty(row_idx)
            try:
                col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
                changed.append((row_idx, col_idx))
            except StopIteration:
                pass
        self._emit_target_batch(changed)
        return len(changed)

    @staticmethod
    def _cell_has_pending_change(row: dict, key: str) -> bool:
        return any((
            key in (row.get("_edited_keys") or {}),
            key in (row.get("_deleted_keys") or {}),
            key in (row.get("_preferred_targets") or {}),
            key in (row.get("_source_placements") or {}),
            key in (row.get("_source_only_keys") or set()),
            key in (row.get("_source_location_pins") or set()),
            key in (row.get("_source_committed_keys") or set()),
        ))

    def pending_change_snapshot(self, cells: list[tuple[int, str]]) -> dict[tuple[int, str], dict]:
        """Capture complete per-field pending state so discard itself is undoable."""
        snapshot: dict[tuple[int, str], dict] = {}
        for row_idx, key in dict.fromkeys((int(r), str(k)) for r, k in cells):
            if not (0 <= row_idx < len(self._rows)):
                continue
            row = self._rows[row_idx]
            if not self._cell_has_pending_change(row, key):
                continue
            state = {
                "value_present": key in row,
                "value": copy.deepcopy(row.get(key)),
                "dirty": row_idx in self._dirty,
            }
            for name in (
                    "_edited_keys", "_deleted_keys", "_preferred_targets",
                    "_field_sources", "_field_source_nodes", "_engine_default_values"):
                mapping = row.get(name) or {}
                state[name] = (key in mapping, mapping.get(key))
            placement_map = row.get("_source_placements") or {}
            state["_source_placements"] = (
                key in placement_map, copy.deepcopy(placement_map.get(key)))
            for name in (
                    "_target_auto_suppressed_keys", "_source_only_keys",
                    "_source_location_pins", "_source_committed_keys",
                    "_inherited_keys", "_engine_default_keys",
                    "_compatibility_fallback_keys"):
                state[name] = key in (row.get(name) or set())
            snapshot[(row_idx, key)] = state
        return snapshot

    def restore_pending_change_snapshot(self, snapshot: dict[tuple[int, str], dict]) -> None:
        changed: list[tuple[int, int]] = []
        touched_rows: set[int] = set()
        for (row_idx, key), state in (snapshot or {}).items():
            if not (0 <= int(row_idx) < len(self._rows)):
                continue
            row = self._rows[int(row_idx)]
            touched_rows.add(int(row_idx))
            if state.get("value_present"):
                row[key] = copy.deepcopy(state.get("value"))
            else:
                row.pop(key, None)
            for name in (
                    "_edited_keys", "_deleted_keys", "_preferred_targets",
                    "_field_sources", "_field_source_nodes", "_engine_default_values"):
                present, value = state.get(name, (False, None))
                mapping = row.setdefault(name, {})
                if present:
                    mapping[key] = value
                else:
                    mapping.pop(key, None)
            present, value = state.get("_source_placements", (False, None))
            placements = row.setdefault("_source_placements", {})
            if present:
                placements[key] = copy.deepcopy(value)
            else:
                placements.pop(key, None)
            for name in (
                    "_target_auto_suppressed_keys", "_source_only_keys",
                    "_source_location_pins", "_source_committed_keys",
                    "_inherited_keys", "_engine_default_keys",
                    "_compatibility_fallback_keys"):
                values = row.setdefault(name, set())
                (values.add if state.get(name) else values.discard)(key)
            try:
                col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
                changed.append((int(row_idx), col_idx))
            except StopIteration:
                pass

        for row_idx in touched_rows:
            row = self._rows[row_idx]
            has_pending = self._row_has_file_changes(row)
            if has_pending:
                self.mark_dirty(row_idx)
            else:
                self.unmark_dirty(row_idx)
        if touched_rows:
            self._recompute_errors_for_rows(touched_rows)
            if self._numeric_gradient_enabled:
                self._invalidate_numeric_gradient()
        self._emit_target_batch(changed)

    def discard_pending_edits(self, cells: list[tuple[int, str]]) -> int:
        """Restore selected pending values/provenance without touching disk."""
        changed: list[tuple[int, int]] = []
        touched_rows: set[int] = set()
        for row_idx, key in dict.fromkeys((int(r), str(k)) for r, k in cells):
            if not (0 <= row_idx < len(self._rows)):
                continue
            row = self._rows[row_idx]
            if not self._cell_has_pending_change(row, key):
                continue
            self._restore_original_state(row, key)
            row.setdefault("_preferred_targets", {}).pop(key, None)
            row.setdefault("_target_auto_suppressed_keys", set()).discard(key)
            row.setdefault("_source_placements", {}).pop(key, None)
            row.setdefault("_source_only_keys", set()).discard(key)
            row.setdefault("_source_location_pins", set()).discard(key)
            row.setdefault("_source_committed_keys", set()).discard(key)
            touched_rows.add(row_idx)
            try:
                col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
                changed.append((row_idx, col_idx))
            except StopIteration:
                pass
        for row_idx in touched_rows:
            row = self._rows[row_idx]
            if self._row_has_file_changes(row):
                self.mark_dirty(row_idx)
            else:
                self.unmark_dirty(row_idx)
        if touched_rows:
            self._recompute_errors_for_rows(touched_rows)
            if self._numeric_gradient_enabled:
                self._invalidate_numeric_gradient()
        self._emit_target_batch(changed)
        return len(changed)

    def set_source_placements_bulk(self, placements: dict[tuple[int, str], dict], *,
                                   notify: bool = True) -> int:
        """Stage per-field insertion/reorder placement without changing values."""
        if not placements:
            return 0
        cells = [(int(r), str(k)) for r, k in placements]
        if notify:
            self.batchEditStarted.emit(cells)
        changed: list[tuple[int, int]] = []
        try:
            for (row_idx, key), placement in placements.items():
                if not (0 <= row_idx < len(self._rows)) or key == "type":
                    continue
                row = self._rows[row_idx]
                target = str((row.get("_edited_keys") or {}).get(key)
                             or (row.get("_preferred_targets") or {}).get(key)
                             or (row.get("_original_field_sources") or {}).get(key) or "")
                if not target:
                    continue
                current = (row.get("_source_placements") or {}).get(key)
                if current == placement:
                    continue
                self._ensure_original_state(row, key)
                original_source = str((row.get("_original_field_sources") or {}).get(key) or "")
                source_occurrence = (placement or {}).get("source_occurrence")
                target_occurrence = (placement or {}).get("unit_occurrence")
                occurrence_move = bool(
                    original_source and target == original_source
                    and source_occurrence is not None and target_occurrence is not None
                    and int(source_occurrence) != int(target_occurrence))
                if (bool((placement or {}).get("original_position"))
                        and original_source and target == original_source
                        and not occurrence_move):
                    row.setdefault("_source_placements", {}).pop(key, None)
                    if key in (row.get("_source_only_keys") or set()):
                        row.setdefault("_source_only_keys", set()).discard(key)
                        self._restore_original_state(row, key)
                        row.setdefault("_preferred_targets", {}).pop(key, None)
                    if ((row.get("_edited_keys") or {}) or (row.get("_deleted_keys") or {})
                            or (row.get("_source_location_pins") or set())
                            or (row.get("_source_placements") or {})):
                        self.mark_dirty(row_idx)
                    else:
                        self.unmark_dirty(row_idx)
                else:
                    if key not in (row.get("_edited_keys") or {}):
                        row.setdefault("_edited_keys", {})[key] = target
                        row.setdefault("_source_only_keys", set()).add(key)
                    row.setdefault("_preferred_targets", {})[key] = target
                    row.setdefault("_source_placements", {})[key] = copy.deepcopy(placement)
                    if occurrence_move:
                        row.setdefault("_deleted_keys", {})[key] = original_source
                    elif original_source and target == original_source:
                        row.setdefault("_deleted_keys", {}).pop(key, None)
                row.setdefault("_target_auto_suppressed_keys", set()).discard(key)
                if ((row.get("_edited_keys") or {}) or (row.get("_deleted_keys") or {})
                        or (row.get("_source_location_pins") or set())
                        or (row.get("_source_placements") or {})):
                    self.mark_dirty(row_idx)
                else:
                    self.unmark_dirty(row_idx)
                try:
                    col_idx = next(i for i, col in enumerate(self._cols) if col.key == key)
                    changed.append((row_idx, col_idx))
                except StopIteration:
                    pass
            if notify:
                self._emit_target_batch(changed)
            return len(changed)
        finally:
            if notify:
                self.batchEditFinished.emit(list(changed))

    def unresolved_edits(self) -> list[tuple[int, str]]:
        out: list[tuple[int, str]] = []
        for row_idx in sorted(self._dirty):
            if not (0 <= row_idx < len(self._rows)):
                continue
            edited = self._rows[row_idx].get("_edited_keys") or {}
            if isinstance(edited, dict):
                out.extend((row_idx, key) for key, target in edited.items() if not target)
        return out

    def pending_edits(self) -> list[tuple[int, str, str]]:
        """Return every unsaved field operation, including deletion-only edits."""
        out: list[tuple[int, str, str]] = []
        for row_idx in sorted(self._dirty):
            if not (0 <= row_idx < len(self._rows)):
                continue
            row = self._rows[row_idx]
            edited = row.get("_edited_keys") or {}
            deleted = row.get("_deleted_keys") or {}
            seen: set[str] = set()
            if isinstance(edited, dict):
                for key, target in edited.items():
                    seen.add(str(key))
                    out.append((row_idx, str(key), str(target or "")))
            if isinstance(deleted, dict):
                for key, source in deleted.items():
                    if str(key) in seen:
                        continue
                    out.append((row_idx, str(key), str(source or "")))
        return out

    # ── row insert / remove ───────────────────────────────────────────────────

    def insertRow(self, row: int, parent=QModelIndex()):
        self.beginInsertRows(QModelIndex(), row, row)
        self._rows.insert(row, {})
        self.endInsertRows()
        self._recompute_errors()
        return True

    def removeRow(self, row: int, parent=QModelIndex()):
        self.beginRemoveRows(QModelIndex(), row, row)
        self._rows.pop(row)
        self.endRemoveRows()
        self._recompute_errors()
        return True

    def rows(self):
        return self._rows
