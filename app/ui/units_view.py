from __future__ import annotations
from ..performance import timed_action

import os
import json
import re
import copy
import time
from pathlib import Path
from collections import OrderedDict
from collections.abc import Mapping

from PySide6.QtCore import (Qt, QTimer, QEvent, QModelIndex, QRect, QSize, QPoint, QSortFilterProxyModel,
                            QItemSelectionModel, QItemSelection, Signal)
from PySide6.QtGui import (
    QAction, QActionGroup, QBrush, QColor, QFont, QTextCharFormat, QSyntaxHighlighter,
    QUndoStack, QUndoCommand, QKeySequence, QTextCursor, QPainter, QPen, QFontMetrics,
)
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableView, QToolBar,
    QFileDialog, QToolButton, QMenu, QMenuBar, QPushButton, QHeaderView,
    QMessageBox, QSizePolicy, QSplitter, QSplitterHandle, QStackedWidget, QPlainTextEdit, QLineEdit,
    QLabel, QAbstractItemDelegate, QDialog, QDialogButtonBox, QWidgetAction,
    QTableWidget, QTableWidgetItem, QScrollArea, QFrame, QApplication, QComboBox,
    QLayout, QScrollBar, QTextEdit, QProxyStyle,
    QStyle, QToolTip, QStyleOptionViewItem, QStyleOptionMenuItem, QStyledItemDelegate,
    QAbstractItemView, QTreeWidget, QTreeWidgetItem, QCheckBox,
)

from ..model.multi_sort_proxy import MultiSortProxyModel
from ..model.table_model import (
    RowTableModel, RowHighlightDelegate, NoSpinDelegate, CellEditCommand,
    PENDING_STATE_ROLE, PENDING_STATE_UNRESOLVED, PENDING_STATE_RESOLVED,
    semantic_value_kind_for_row, semantic_value_foreground,
)
from ..model.schema import (
    Column, UNIT_COLUMNS,
    DEFAULT_VISIBLE_KEYS, UNIT_COLUMN_GROUPS, UNIT_COLUMN_GROUP_BY_KEY,
    W_STR, W_BOOL, W_INT,
)
from ..model.units_mapper import (
    flatten_unit, expand_unit, ensure_unit_target_entry,
    YAML_FIELDS as UNIT_RAW_YAML_FIELDS,
)
from ..model.pending_changes import (
    filter_target_infos, grouped_target_summary, infer_unit_insertion_target,
    target_display_path,
)
from ..model.unit_defaults import (
    apply_unit_engine_defaults, effective_avoids_fire, live_alien_fallback,
    ENGINE_DEFAULT_LABEL, ENGINE_DEFAULT_NULL_DISPLAY,
    OXC_COMPATIBILITY_LABEL,
)
from ..model.cosmetics_index import (
    COSMETICS_PATCH_VERSION,
    build_cosmetics_index,
    cosmetics_resolution_log_for_rows,
    cosmetics_resolution_summary_for_rows,
    cosmetics_resolution_status_counts,
    cosmetics_selected_row_debug_for_row,
    available_cosmetics_languages, current_cosmetics_language,
    set_cosmetics_language,
)
from ..io.mod_loader import (
    resolve_mod_chain, collect_rules, mod_info_from_root, renumber_mod_chain,
)
from ..io.yaml_bundle import load_roundtrip_files
from .unit_cosmetics_panel import UnitCosmeticsPanel
from .editor_controls import (toolbar_group, search_control, configure_datasheet,
                              compact_numeric_width, sync_column_checks)
from .provenance_legend import (
    LegendSource, assign_provenance_qcolors,
    grouped_legend_html, order_provenance_sources,
    qcolor_to_hex, open_legend_source_link,
    SourceHunk, find_source_entry_hunk, find_source_hunk, open_source_hunk, source_hunk_tooltip,
)


from .editor_controls import CommandMenuBar as QMenuBar

UNITS_VIEW_PATCH_VERSION = '1.30.0'


# Keyboard shortcuts are defined once here and reused by both the live actions
# and the Hotkeys dialog so the documentation cannot silently drift.
SHORTCUT_DEFINITIONS = OrderedDict((
    ("undo", ("Ctrl+Z", "Undo last edit")),
    ("redo", ("Ctrl+Y", "Redo last undone edit")),
    ("focus_search", ("Ctrl+F", "Focus the filter / search box")),
    ("copy", ("Ctrl+C", "Copy the selected cells as tab-separated text")),
    ("add_source_locations", ("Ctrl+Alt+A", "Add the selected Datasheet cell(s) to Source Locations")),
    ("change_source_location", ("Ctrl+Alt+S", "Change source location for the selected Datasheet cell(s)")),
    ("lock_visible", ("Ctrl+Alt+L", "Lock all visible rows in the selected panel (or both panels); if all are locked, unlock them")),
    ("clear_selection", ("Ctrl+Shift+A", "Close an editor if needed and deselect the focused data panel")),
    ("unit_down", ("Ctrl+Down", "Move the active datasheet selection down one visible row")),
    ("unit_up", ("Ctrl+Up", "Move the active datasheet selection up one visible row")),
    ("visual_left", ("Ctrl+Left", "Advance the left visual mode when its toggle is visible")),
    ("visual_right", ("Ctrl+Right", "Advance the right visual mode when its toggle is visible")),
    ("previous_dirty", ("Ctrl+Alt+Up", "Move to the previous dirty Datasheet field")),
    ("next_dirty", ("Ctrl+Alt+Down", "Move to the next dirty Datasheet field")),
    ("preview_previous", ("Alt+Up", "Move to the previous field in Preview Changes")),
    ("preview_next", ("Alt+Down", "Move to the next field in Preview Changes")),
    ("commit_edit", ("Enter", "Commit edit using the active Qt editor")),
    ("cancel_edit", ("Escape", "Cancel edit using the active Qt editor")),
))

HOTKEY_INTERACTION_HELP = (
    ("Alt+Click row", "Lock the row so search/file filters cannot hide it; repeat to unlock"),
    ("Shift+Alt+Click row", "Lock or unlock every visible row between the anchor and clicked row"),
    ("Mouse wheel", "Normal vertical scrolling"),
    ("Ctrl + mouse wheel", "Fast vertical scrolling"),
    ("Shift + mouse wheel", "Horizontal scrolling"),
    ("Ctrl+Shift + mouse wheel", "Very fast vertical scrolling"),
    ("Ctrl+Click header", "Add column to multi-level sort (first clicked = primary)"),
    ("Shift+Click header", "Sort while placing empty cells last"),
    ("Ctrl+Shift+Click header", "Add empty-cells-last column to multi-level sort"),
    ("Alt+Click header", "Hide that column without sorting"),
    ("Click header", "Sort by column (clears previous sort levels)"),
    ("Click cell", "Open inline editor for editable cells"),
    ("Ctrl+Click cell", "Add/remove a cell from the current multi-cell selection"),
    ("Shift+Click cell", "Extend the current cell selection"),
    ("A+ / A-", "Increase / decrease table font size"),
)


def _shortcut_text(name: str) -> str:
    return SHORTCUT_DEFINITIONS[name][0]


def _shortcut_sequence(name: str) -> QKeySequence:
    return QKeySequence(_shortcut_text(name))


def _model_index_path(index: QModelIndex) -> tuple[int, ...]:
    """Stable row path for table/tree selections, independent of scroll position."""
    path: list[int] = []
    current = index
    while current is not None and current.isValid():
        path.append(int(current.row()))
        current = current.parent()
    return tuple(reversed(path))


def _copy_read_only_view_selection(view) -> bool:
    """Copy selected visible item-view cells as tab/newline separated text."""
    selection = view.selectionModel() if view is not None else None
    if selection is None:
        return False
    indexes = [index for index in selection.selectedIndexes()
               if index.isValid() and not view.isColumnHidden(index.column())]
    if not indexes:
        return False
    grouped: dict[tuple[int, ...], list[QModelIndex]] = {}
    for index in indexes:
        grouped.setdefault(_model_index_path(index), []).append(index)
    lines: list[str] = []
    for path in sorted(grouped):
        row_indexes = sorted(grouped[path], key=lambda index: int(index.column()))
        values = []
        for index in row_indexes:
            value = index.data(Qt.ItemDataRole.DisplayRole)
            values.append("" if value is None else str(value))
        lines.append("\t".join(values))
    QApplication.clipboard().setText("\n".join(lines))
    return True


class _CopyableTableWidget(QTableWidget):
    """Read-only table widget variant whose selected content is always copyable."""

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            _copy_read_only_view_selection(self)
            event.accept()
            return
        super().keyPressEvent(event)


class _ClickDismissPopup(QDialog):
    """Keyboard reference that dismisses on any application mouse press."""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)

    def showEvent(self, event):
        super().showEvent(event)
        QApplication.instance().installEventFilter(self)

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if self.isVisible() and event.type() in (
                QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self.close()
            return True
        return super().eventFilter(watched, event)


class _ColumnMenuList(QWidget):
    """Scrollable menu rows painted by the popup's own QMenu style."""

    def __init__(self, menu):
        super().__init__()
        self.menu = menu
        self.current = -1
        self.hover = -1
        self.pressed = -1
        self._drag_state=None;self._drag_seen=set();self._drag_last=-1;self._edge=0
        self._edge_timer=QTimer(self);self._edge_timer.setInterval(40);self._edge_timer.timeout.connect(self._edge_scroll)
        self.row_height = 1;self._row_tops=[0];self._row_heights=[]
        self.row_width = 1
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

    def event(self,event):
        if event.type()==QEvent.ToolTip:
            row=self.row_at(event.pos())
            action=self.menu._column_actions[row] if row>=0 else None
            if action and action.toolTip():QToolTip.showText(event.globalPos(),action.toolTip(),self)
            else:QToolTip.hideText()
            return True
        return super().event(event)

    def option(self, row, rect=None):
        option = QStyleOptionMenuItem()
        self.menu.initStyleOption(option, self.menu._column_actions[row])
        option.font = self.menu.font()
        option.fontMetrics = self.menu.fontMetrics()
        option.menuHasCheckableItems = True
        option.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_HasFocus)
        if row == self.hover or (self.hasFocus() and row == self.current):
            option.state |= QStyle.StateFlag.State_Selected
        if rect is not None:
            option.rect = rect
        return option

    def update_metrics(self):
        self.setFont(self.menu.font())
        sizes = [self.menu.style().sizeFromContents(
            QStyle.ContentsType.CT_MenuItem, self.option(i),
            QSize(self.fontMetrics().horizontalAdvance(action.text()), self.fontMetrics().height()), self.menu)
            for i, action in enumerate(self.menu._column_actions)]
        self.row_height = max((size.height() for size in sizes), default=self.fontMetrics().height() + 4)
        self.row_width = max((size.width() for size in sizes), default=120)
        self._row_heights=[3 if action.isSeparator() else self.row_height for action in self.menu._column_actions]
        self._row_tops=[0]
        for height in self._row_heights:self._row_tops.append(self._row_tops[-1]+height)
        self.setMinimumHeight(self._row_tops[-1])
        self.updateGeometry()

    def sizeHint(self):
        return QSize(self.row_width, self._row_tops[-1])

    def row_rect(self, row):
        return QRect(0,self._row_tops[row],self.width(),self._row_heights[row]) if 0<=row<len(self._row_heights) else QRect()

    def row_at(self, pos):
        from bisect import bisect_right
        row = bisect_right(self._row_tops,pos.y())-1
        return row if self.rect().contains(pos) and row < len(self.menu._column_actions) else -1

    def paintEvent(self, event):
        painter = QPainter(self)
        from bisect import bisect_right
        first=max(0,bisect_right(self._row_tops,event.rect().top())-1)
        last=min(len(self.menu._column_actions),bisect_right(self._row_tops,event.rect().bottom())+1)
        for row in range(first, last):
            self.menu.style().drawControl(QStyle.ControlElement.CE_MenuItem,
                self.option(row, self.row_rect(row)), painter, self.menu)

    def select_row(self, row):
        if not self.menu._column_actions:
            return
        self.hover = -1
        self.current = max(0, min(row, len(self.menu._column_actions) - 1))
        self.menu._scroll.ensureVisible(0, self.row_rect(self.current).y(), 0, self.row_height)
        self.update()

    def toggle(self, row):
        if 0 <= row < len(self.menu._column_actions):
            action = self.menu._column_actions[row]
            if action.isEnabled() and action.isCheckable() and not action.isSeparator():
                action.setChecked(not action.isChecked())

    def _paint_selection(self,row):
        if row<0 or row in self._drag_seen:return
        start=row if self._drag_last<0 else self._drag_last
        self._drag_last=row
        for crossed in range(min(start,row),max(start,row)+1):
            if crossed in self._drag_seen:continue
            action=self.menu._column_actions[crossed]
            if action.isSeparator() or not action.isEnabled() or not action.isCheckable():continue
            self._drag_seen.add(crossed);action.setChecked(self._drag_state)

    def _edge_scroll(self):
        if self._drag_state is None or not self._edge:self._edge_timer.stop();return
        bar=self.menu._scroll.verticalScrollBar();bar.setValue(bar.value()+self._edge*self.row_height)
        from PySide6.QtGui import QCursor
        self._paint_selection(self.row_at(self.mapFromGlobal(QCursor.pos())))

    def mouseMoveEvent(self,event):
        self.hover=self.row_at(event.position().toPoint())
        if self.hover>=0:self.current=self.hover
        if self._drag_state is not None:
            self._paint_selection(self.hover)
            viewport=self.menu._scroll.viewport();pos=viewport.mapFromGlobal(event.globalPosition().toPoint())
            self._edge=-1 if pos.y()<16 else 1 if pos.y()>viewport.height()-16 else 0
            if self._edge:self._edge_timer.start()
            else:self._edge_timer.stop()
        self.update()

    def leaveEvent(self,event):
        self.hover=-1;self.update();super().leaveEvent(event)

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            self.pressed=self.row_at(event.position().toPoint());self.setFocus()
            if self.pressed>=0:
                self.select_row(self.pressed);action=self.menu._column_actions[self.pressed]
                if action.isCheckable() and action.isEnabled() and not self.menu.property('_single_choice'):
                    self._drag_state=not action.isChecked();self._drag_seen=set();self._drag_last=-1;self._paint_selection(self.pressed)
        event.accept()

    def mouseReleaseEvent(self,event):
        row=self.row_at(event.position().toPoint())
        if event.button()==Qt.LeftButton and self._drag_state is None and row==self.pressed:self.toggle(row)
        self.pressed=-1;self._drag_state=None;self._drag_seen.clear();self._edge_timer.stop();event.accept()

    def hideEvent(self,event):
        self._drag_state=None;self._edge_timer.stop();super().hideEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.menu.close()
        elif key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.toggle(self.current)
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End,
                     Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            page = max(1, self.menu._scroll.viewport().height() // self.row_height)
            row = {Qt.Key.Key_Up: self.current - 1, Qt.Key.Key_Down: self.current + 1,
                   Qt.Key.Key_Home: 0, Qt.Key.Key_End: len(self.menu._column_actions) - 1,
                   Qt.Key.Key_PageUp: self.current - page, Qt.Key.Key_PageDown: self.current + page}[key]
            self.select_row(row)
        else:
            super().keyPressEvent(event)
            return
        event.accept()


class _ScrollableColumnsMenu(QMenu):
    """Native menu-painted rows with full-width targets and a real scrollbar."""

    def __init__(self, title, parent=None):
        super().__init__(title, parent)
        from .editor_controls import command_font
        self.setFont(command_font())
        self._column_actions = []
        # Rebuilt parent menus own their proxy styles. A scroll child must own
        # an independent style so deferred deletion cannot leave dangling style pointers.
        self._list_menu_style=_WrappedMenuStyle();self._list_menu_style.setParent(self);self.setStyle(self._list_menu_style)
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self._contents = _ColumnMenuList(self)
        self._scroll.setWidget(self._contents)
        container = QWidgetAction(self)
        container.setDefaultWidget(self._scroll)
        self.addAction(container)
        self._container_action=container
        self.aboutToShow.connect(self._prepare_list)

    def addAction(self,*args):
        action=super().addAction(*args)
        if hasattr(self,'_container_action'):self.insertAction(self._container_action,action)
        return action

    def addSeparator(self):
        action=super().addSeparator()
        if hasattr(self,'_container_action'):self.insertAction(self._container_action,action)
        return action

    def add_column_action(self, action):
        self._column_actions.append(action)
        action.changed.connect(self._contents.update)

    def add_column_separator(self):
        action=QAction(self);action.setSeparator(True);self.add_column_action(action)

    def sync_checks(self):
        self._contents.update()

    def _prepare_list(self):
        if not self.property('_preserve_choice_order'):
            self._column_actions.sort(key=lambda action:action.text().casefold())
        self.sync_checks()
        screen = self.screen()
        available = screen.availableGeometry().height() if screen is not None else 800
        self._contents.update_metrics()
        height = min(self._contents.sizeHint().height(), max(120, int(available * 0.65)))
        width = self._contents.sizeHint().width() + self._scroll.verticalScrollBar().sizeHint().width() + 8
        self._scroll.setFixedSize(width, height)
        self._scroll.verticalScrollBar().setSingleStep(self._contents.row_height)

    def showEvent(self, event):
        super().showEvent(event)
        self._contents.select_row(max(0, self._contents.current))
        self._contents.setFocus()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Left:
            super().keyPressEvent(event)
        else:
            self._contents.keyPressEvent(event)

    def mousePressEvent(self, event):
        if self.rect().contains(event.position().toPoint()):
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self.rect().contains(event.position().toPoint()):
            event.accept()
        else:
            super().mouseReleaseEvent(event)


# ── Compact adaptive toolbar layout ────────────────────────────────────────────

class _FlowLayout(QLayout):
    """Simple horizontal flow layout that creates as many rows as needed."""

    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 1, v_spacing: int = 1):
        super().__init__(parent)
        self._items = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, max(0, width), 0), test_only=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(),
                      margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(),
                                  -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            widget = item.widget()
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_spacing
            if line_height > 0 and next_x - self._h_spacing > effective.right() + 1:
                x = effective.x()
                y += line_height + self._v_spacing
                next_x = x + hint.width() + self._h_spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(x, y, hint.width(), hint.height()))
            x = next_x
            line_height = max(line_height, hint.height())

        return y + line_height - rect.y() + margins.bottom()


# ── Standard header with Alt+Click visibility shortcut ────────────────────────

class _ColumnHeaderView(QHeaderView):
    """Normal horizontal header; Alt+Click hides a column without sorting."""

    def __init__(self, orientation, parent=None, on_alt_click=None):
        super().__init__(orientation, parent)
        self._on_alt_click = on_alt_click
        self.setMinimumSectionSize(1)

    def mousePressEvent(self, event):
        if (self.orientation() == Qt.Orientation.Horizontal
                and event.button() == Qt.MouseButton.LeftButton
                and bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)):
            try:
                pos = event.position().toPoint()
            except Exception:
                pos = event.pos()
            logical_index = self.logicalIndexAt(pos)
            if logical_index >= 0 and callable(self._on_alt_click):
                self._on_alt_click(logical_index)
                event.accept()
                return
        super().mousePressEvent(event)


class _NoFocusItemDelegate(QStyledItemDelegate):
    """Paint item views without Qt's irregular per-cell focus outline."""

    def paint(self, painter, option, index):
        clean = QStyleOptionViewItem(option)
        clean.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, clean, index)


class _SourceLocationsDelegate(_NoFocusItemDelegate):
    """Paint Source Locations path transitions and unresolved state compactly."""

    LocationColumn = 3
    EntryLocationColumn = 4
    LocationColorRole = int(Qt.ItemDataRole.UserRole) + 70
    LocationOldTextRole = int(Qt.ItemDataRole.UserRole) + 71
    LocationNewTextRole = int(Qt.ItemDataRole.UserRole) + 72
    LocationCommittedRole = int(Qt.ItemDataRole.UserRole) + 73
    LocationUnresolvedRole = int(Qt.ItemDataRole.UserRole) + 74
    EntryUnresolvedRole = int(Qt.ItemDataRole.UserRole) + 75
    OperationCommittedRole = int(Qt.ItemDataRole.UserRole) + 76
    FieldUnsetRole = int(Qt.ItemDataRole.UserRole) + 77
    CommittedGreen = QColor("#55c878")
    UnresolvedRed = QColor("#ff4848")
    UnsetGrey = QColor("#9a9a9a")

    @staticmethod
    def _brush_color(value):
        if isinstance(value, QBrush):
            return value.color()
        if isinstance(value, QColor):
            return value
        return None

    def _paint_location(self, painter, clean, index, style) -> None:
        old_text = str(index.data(self.LocationOldTextRole) or "")
        new_text = str(index.data(self.LocationNewTextRole) or "")
        unresolved = bool(index.data(self.LocationUnresolvedRole))
        committed = bool(index.data(self.LocationCommittedRole))
        source_color = self._brush_color(index.data(self.LocationColorRole))

        # Let the native style draw selection/background/padding, but not its text.
        clean.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, clean, painter, clean.widget)
        rect = clean.rect.adjusted(5, 0, -4, 0)
        painter.save()
        painter.setClipRect(clean.rect)
        base_font = clean.font
        metrics = QFontMetrics(base_font)
        arrow = " → " if old_text and new_text else ""
        available = max(0, rect.width())

        if unresolved and not new_text:
            new_text = "Unresolved"
        full_width = metrics.horizontalAdvance(old_text + arrow + new_text)
        # Horizontal scrolling is enabled, so normally no elision is needed. Keep
        # a final safety elision for extremely narrow manual widths.
        if full_width > available and available > 0:
            if old_text and new_text:
                new_budget = max(20, available // 2)
                old_budget = max(20, available - new_budget - metrics.horizontalAdvance(arrow))
                old_text = metrics.elidedText(old_text, Qt.TextElideMode.ElideMiddle, old_budget)
                new_text = metrics.elidedText(new_text, Qt.TextElideMode.ElideMiddle, new_budget)
            else:
                new_text = metrics.elidedText(new_text, Qt.TextElideMode.ElideMiddle, available)

        x = rect.left()
        if old_text:
            old_font = QFont(base_font)
            old_font.setStrikeOut(committed)
            painter.setFont(old_font)
            old_colour = clean.palette.color(
                clean.palette.ColorRole.HighlightedText
                if clean.state & QStyle.StateFlag.State_Selected
                else clean.palette.ColorRole.Text)
            painter.setPen(old_colour)
            width = QFontMetrics(old_font).horizontalAdvance(old_text)
            painter.drawText(QRect(x, rect.top(), width, rect.height()),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             old_text)
            x += width
        if arrow:
            painter.setFont(base_font)
            painter.setPen(clean.palette.color(
                clean.palette.ColorRole.HighlightedText
                if clean.state & QStyle.StateFlag.State_Selected
                else clean.palette.ColorRole.Text))
            width = metrics.horizontalAdvance(arrow)
            painter.drawText(QRect(x, rect.top(), width, rect.height()),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             arrow)
            x += width
        if new_text:
            painter.setFont(base_font)
            if unresolved:
                colour = self.UnresolvedRed
            elif committed:
                colour = clean.palette.color(clean.palette.ColorRole.Text)
            elif source_color is not None and source_color.isValid():
                colour = source_color
            else:
                colour = clean.palette.color(
                    clean.palette.ColorRole.HighlightedText
                    if clean.state & QStyle.StateFlag.State_Selected
                    else clean.palette.ColorRole.Text)
            painter.setPen(colour)
            painter.drawText(QRect(x, rect.top(), max(0, rect.right() - x + 1), rect.height()),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             new_text)
        painter.restore()

    def paint(self, painter, option, index):
        clean = QStyleOptionViewItem(option)
        clean.state &= ~QStyle.StateFlag.State_HasFocus
        self.initStyleOption(clean, index)
        clean.state &= ~QStyle.StateFlag.State_HasFocus
        style = clean.widget.style() if clean.widget is not None else QApplication.style()
        if index.column() == self.LocationColumn:
            self._paint_location(painter, clean, index, style)
            return
        if index.column() == 1 and bool(index.data(self.FieldUnsetRole)):
            clean.palette.setColor(clean.palette.ColorRole.Text, self.UnsetGrey)
            clean.palette.setColor(clean.palette.ColorRole.HighlightedText, self.UnsetGrey)
        if index.column() == 2 and bool(index.data(self.OperationCommittedRole)):
            clean.palette.setColor(clean.palette.ColorRole.Text, clean.palette.color(clean.palette.ColorRole.Text))
        if index.column() == self.EntryLocationColumn and bool(index.data(self.EntryUnresolvedRole)):
            clean.palette.setColor(clean.palette.ColorRole.Text, self.UnresolvedRed)
            clean.palette.setColor(clean.palette.ColorRole.HighlightedText, self.UnresolvedRed)
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, clean, painter, clean.widget)


class _CandidateAppliedDelegate(_NoFocusItemDelegate):
    """Paint preview selection as outline-only and applied state as a fill."""

    def __init__(self, parent=None, *, applied_role: int):
        super().__init__(parent)
        self._applied_role = int(applied_role)

    def paint(self, painter, option, index):
        clean = QStyleOptionViewItem(option)
        candidate = bool(clean.state & QStyle.StateFlag.State_Selected)
        try:
            role_index = index.siblingAtColumn(0)
        except Exception:
            role_index = index
        applied = bool(role_index.data(self._applied_role))
        clean.state &= ~QStyle.StateFlag.State_HasFocus
        clean.state &= ~QStyle.StateFlag.State_Selected
        self.initStyleOption(clean, index)
        # Some platform styles may refresh option state during initialization;
        # enforce preview-as-outline-only after init as well.
        clean.state &= ~QStyle.StateFlag.State_HasFocus
        clean.state &= ~QStyle.StateFlag.State_Selected
        source_brush = index.data(Qt.ItemDataRole.ForegroundRole)
        source_color = source_brush.color() if isinstance(source_brush, QBrush) else None
        if source_color is not None and source_color.isValid() and not applied:
            clean.palette.setColor(clean.palette.ColorRole.Text, source_color)
        if applied:
            # Applied state is deliberately supplied as the item's background
            # brush rather than Qt's selected-item state. This keeps the current
            # uncommitted preview outline-only while the committed row retains a
            # stable fill across platform themes.
            clean.backgroundBrush = QBrush(QColor(180, 200, 255, 80))
            clean.palette.setColor(clean.palette.ColorRole.Text, QColor("#000000"))
        elif candidate:
            # Some Windows/Qt styles retain the active-selection fill even after
            # State_Selected is removed. Explicitly restore the ordinary viewport
            # base before drawing so preview selection is genuinely outline-only.
            painter.save()
            painter.fillRect(option.rect, clean.palette.brush(clean.palette.ColorRole.Base))
            painter.restore()
            clean.backgroundBrush = QBrush(Qt.BrushStyle.NoBrush)
        style = clean.widget.style() if clean.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, clean, painter, clean.widget)
        if candidate and index.column() == 0:
            painter.save()
            painter.setPen(QPen(QColor("#000000"), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            outline = QRect(option.rect)
            if clean.widget is not None and hasattr(clean.widget, "viewport"):
                outline.setRight(clean.widget.viewport().width() - 1)
            painter.drawRect(outline.adjusted(1, 1, -2, -2))
            painter.restore()


class _ChangeReviewDelegate(_NoFocusItemDelegate):
    """Paint semantic old/new segments and review warnings without colour drift."""

    SegmentsRole = int(Qt.ItemDataRole.UserRole) + 84
    WarningRole = int(Qt.ItemDataRole.UserRole) + 85
    FieldSegmentsRole = int(Qt.ItemDataRole.UserRole) + 86
    SemanticColumns = {1, 2}
    Green = QColor("#55c878")
    Red = QColor("#ff4848")
    Amber = QColor("#e0a84a")

    def _paint_segments(self, painter, clean, index, style, segments) -> None:
        clean.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, clean, painter, clean.widget)
        painter.save()
        painter.setClipRect(clean.rect)
        x = clean.rect.left() + 5
        baseline_rect = clean.rect.adjusted(5, 0, -4, 0)
        normal = clean.palette.color(clean.palette.ColorRole.Text)
        for segment in segments:
            if not isinstance(segment, (tuple, list)) or not segment:
                continue
            text = str(segment[0] or "")
            kind = str(segment[1] if len(segment) > 1 else "normal")
            if not text:
                continue
            font = QFont(clean.font)
            if kind == "bold":
                font.setBold(True)
            painter.setFont(font)
            metrics = QFontMetrics(font)
            width = metrics.horizontalAdvance(text)
            shared_colour = semantic_value_foreground(kind)
            if kind == "green":
                painter.setPen(self.Green)
            elif kind == "red":
                painter.setPen(self.Red)
            elif kind == "amber":
                painter.setPen(self.Amber)
            elif shared_colour is not None:
                painter.setPen(shared_colour)
            else:
                painter.setPen(normal)
            painter.drawText(QRect(x, baseline_rect.top(), width, baseline_rect.height()),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
            x += width
            if x > baseline_rect.right():
                break
        painter.restore()

    def paint(self, painter, option, index):
        clean = QStyleOptionViewItem(option)
        clean.state &= ~QStyle.StateFlag.State_HasFocus
        self.initStyleOption(clean, index)
        clean.state &= ~QStyle.StateFlag.State_HasFocus
        style = clean.widget.style() if clean.widget is not None else QApplication.style()

        if bool(index.data(self.WarningRole)) and index.column() == 0:
            self._paint_segments(painter, clean, index, style,
                                 [(str(index.data(Qt.ItemDataRole.DisplayRole) or ""), "amber")])
            return
        if index.column() == 0:
            field_segments = index.data(self.FieldSegmentsRole) or []
            if field_segments:
                self._paint_segments(painter, clean, index, style, field_segments)
                return
        if index.column() not in self.SemanticColumns:
            return super().paint(painter, option, index)
        segments = index.data(self.SegmentsRole) or []
        if not segments:
            return super().paint(painter, option, index)
        self._paint_segments(painter, clean, index, style, segments)


class _ChangeReviewTree(QTreeWidget):
    """Shared preview/save tree with permanently expanded unit groups."""

    @staticmethod
    def _is_navigable_item(item: QTreeWidgetItem | None) -> bool:
        if item is None:
            return False
        return (item.data(0, Qt.ItemDataRole.UserRole) is not None
                and item.data(0, Qt.ItemDataRole.UserRole + 1) is not None)

    def _leaf_items(self) -> list[QTreeWidgetItem]:
        leaves: list[QTreeWidgetItem] = []
        for top_index in range(self.topLevelItemCount()):
            group = self.topLevelItem(top_index)
            for child_index in range(group.childCount()):
                child = group.child(child_index)
                if self._is_navigable_item(child):
                    leaves.append(child)
        return leaves

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            _copy_read_only_view_selection(self)
            event.accept()
            return
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            leaves = self._leaf_items()
            if not leaves:
                event.accept()
                return
            current = self.currentItem()
            try:
                index = leaves.index(current)
            except ValueError:
                index = 0 if key == Qt.Key.Key_Down else len(leaves) - 1
            else:
                index = (index + (1 if key == Qt.Key.Key_Down else -1)) % len(leaves)
            item = leaves[index]
            self.setCurrentItem(item)
            self.scrollToItem(item)
            event.accept()
            return
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            # Unit groups are presentation-only headings and cannot collapse.
            event.accept()
            return
        super().keyPressEvent(event)


class _SourceFilesDelegate(_CandidateAppliedDelegate):
    """Render mod-coloured files with distinct candidate/applied states."""

    AppliedRole = int(Qt.ItemDataRole.UserRole) + 34

    def __init__(self, parent=None):
        super().__init__(parent, applied_role=self.AppliedRole)


class _SourceFilesTree(QTreeWidget):
    """Integrated cached source browser; browsing and assignment stay distinct."""

    PathRole = int(Qt.ItemDataRole.UserRole) + 31
    FolderRole = int(Qt.ItemDataRole.UserRole) + 32
    ModRole = int(Qt.ItemDataRole.UserRole) + 33
    AppliedRole = _SourceFilesDelegate.AppliedRole
    fileHighlighted = Signal(str)
    fileActivated = Signal(str)
    paneFocused = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(1)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(True)
        self.setIndentation(11)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setItemDelegate(_SourceFilesDelegate(self))
        self.currentItemChanged.connect(self._current_item_changed)
        self.itemClicked.connect(self._item_clicked)
        self.itemDoubleClicked.connect(self._item_double_clicked)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.paneFocused.emit()

    def _item_path(self, item) -> str:
        return str(item.data(0, self.PathRole) or "") if item is not None else ""

    def current_file_path(self) -> str:
        return self._item_path(self.currentItem())

    def _is_folder(self, item) -> bool:
        return bool(item is not None and item.data(0, self.FolderRole))

    def _current_item_changed(self, current, _previous) -> None:
        self.paneFocused.emit()
        self.fileHighlighted.emit(self._item_path(current))

    def _item_clicked(self, item, _column: int) -> None:
        if self._is_folder(item):
            # Folder browsing is single-click in the integrated explorer.
            item.setExpanded(True)

    def _item_double_clicked(self, item, _column: int) -> None:
        if self._is_folder(item):
            item.setExpanded(True)
            return
        self.activate_current_file()

    def activate_current_file(self) -> bool:
        path = self.current_file_path()
        if not path:
            return False
        self.fileActivated.emit(path)
        return True

    def set_applied_path(self, path: str) -> None:
        try:
            wanted = os.path.normcase(str(Path(str(path or "")).resolve())) if path else ""
        except Exception:
            wanted = os.path.normcase(os.path.abspath(str(path or ""))) if path else ""
        stack = [self.topLevelItem(i) for i in range(self.topLevelItemCount())]
        while stack:
            item = stack.pop(0)
            item_path = self._item_path(item)
            try:
                canonical = os.path.normcase(str(Path(item_path).resolve())) if item_path else ""
            except Exception:
                canonical = os.path.normcase(os.path.abspath(item_path)) if item_path else ""
            item.setData(0, self.AppliedRole, bool(wanted and canonical == wanted))
            stack[0:0] = [item.child(i) for i in range(item.childCount())]
        self.viewport().update()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            _copy_read_only_view_selection(self)
            event.accept()
            return
        item = self.currentItem()
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._is_folder(item):
                item.setExpanded(True)
                if item.childCount() > 0:
                    self.setCurrentItem(item.child(0))
            else:
                self.activate_current_file()
            event.accept()
            return
        if key == Qt.Key.Key_Right and self._is_folder(item):
            if not item.isExpanded():
                item.setExpanded(True)
            elif item.childCount() > 0:
                self.setCurrentItem(item.child(0))
            event.accept()
            return
        if key == Qt.Key.Key_Left and item is not None:
            if self._is_folder(item) and item.isExpanded():
                item.setExpanded(False)
            elif item.parent() is not None:
                self.setCurrentItem(item.parent())
            event.accept()
            return
        super().keyPressEvent(event)


class _SourcePlacementDelegate(_CandidateAppliedDelegate):
    """Paint the insertion row as applied and candidate anchors as outlined."""

    AppliedRole = int(Qt.ItemDataRole.UserRole) + 44

    def __init__(self, parent=None):
        super().__init__(parent, applied_role=self.AppliedRole)


class _SourcePlacementTree(QTreeWidget):
    """Compact placement preview with one insertion row and two-stage apply."""

    PlacementRole = int(Qt.ItemDataRole.UserRole) + 41
    PendingRole = int(Qt.ItemDataRole.UserRole) + 42
    GapRole = int(Qt.ItemDataRole.UserRole) + 43
    AppliedRole = _SourcePlacementDelegate.AppliedRole
    CandidateIndexRole = int(Qt.ItemDataRole.UserRole) + 45
    placementHighlighted = Signal(object)
    placementActivated = Signal(object)
    paneFocused = Signal()

    LINE_COLUMN_WIDTH = 60

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(2)
        self.setHeaderLabels(["Entry / key", "Line(s)"])
        self.setRootIsDecorated(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setItemDelegate(_SourcePlacementDelegate(self))
        self.header().setMinimumSectionSize(24)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self._column_widths_initialized = False
        self._last_viewport_width = 0
        self.apply_compact_widths()
        self.itemClicked.connect(self._item_clicked)
        self.itemDoubleClicked.connect(self._item_double_clicked)
        self._display_rows: list[dict] = []
        self._candidate_rows: list[int] = []
        self._candidate_placements: list[dict] = []
        self._candidate_lines: list[str] = []
        self._candidate_anchors: list[QTreeWidgetItem] = []
        self._pending_label = ""
        self._applied_candidate = -1
        self._selected_candidate = -1
        self._insertion_item: QTreeWidgetItem | None = None
        self._blank_item: QTreeWidgetItem | None = None
        self._blank_row_before_insertion = False

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.paneFocused.emit()

    def apply_compact_widths(self) -> None:
        if self._column_widths_initialized:
            return
        self._column_widths_initialized = True
        self.header().resizeSection(0, 220)
        self.header().resizeSection(1, self.LINE_COLUMN_WIDTH)

    def resizeEvent(self, event) -> None:
        previous = int(self._last_viewport_width or 0)
        super().resizeEvent(event)
        current = max(0, self.viewport().width())
        if self._column_widths_initialized and current > 0:
            if previous > 0:
                delta = current - previous
                if delta:
                    # Keep the line column at the user's chosen width and give
                    # panel growth/shrinkage to Entry / key, where identifiers
                    # commonly need substantially more room.
                    self.header().resizeSection(
                        0, max(self.header().minimumSectionSize(),
                               self.header().sectionSize(0) + delta))
            else:
                # The constructor's viewport width is not the real post-layout
                # pane width. On the first actual resize, fit the compact Line(s)
                # column and give all remaining width to Entry / key.
                self.header().resizeSection(
                    0, max(self.header().minimumSectionSize(),
                           current - self.header().sectionSize(1)))
        self._last_viewport_width = current

    @staticmethod
    def _same_placement(left, right) -> bool:
        if not isinstance(left, dict) or not isinstance(right, dict):
            return False
        keys = ("kind", "section_position", "unit_index", "unit_occurrence",
                "parent", "index", "before_key", "after_key")
        return all(left.get(key) == right.get(key) for key in keys)

    def clear_preview(self, message: str = "Select a Source Locations row.") -> None:
        self.clear()
        self._display_rows = []
        self._candidate_rows = []
        self._candidate_placements = []
        self._candidate_lines = []
        self._candidate_anchors = []
        self._pending_label = ""
        self._applied_candidate = -1
        self._selected_candidate = -1
        self._insertion_item = None
        self._blank_item = None
        self._blank_row_before_insertion = False
        item = QTreeWidgetItem([message, ""])
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.addTopLevelItem(item)
        self.apply_compact_widths()

    def set_plan(self, plan: dict, pending_label: str,
                 applied_placement: dict | None = None,
                 preferred_candidate: dict | None = None) -> None:
        """Load one placement plan while keeping preview and applied state distinct."""
        self.clear()
        self._blank_item = None
        self._blank_row_before_insertion = False
        self._display_rows = [dict(row) for row in list((plan or {}).get("rows") or [])]
        self._candidate_rows = [
            index for index, row in enumerate(self._display_rows)
            if isinstance(row.get("placement"), dict)]
        self._candidate_placements = [
            dict(self._display_rows[index].get("placement") or {})
            for index in self._candidate_rows]
        self._candidate_lines = [
            str(self._display_rows[index].get("line") or "")
            for index in self._candidate_rows]
        self._pending_label = str(pending_label or "pending entry")
        default = (plan or {}).get("default")

        def _match(choice) -> int:
            if not isinstance(choice, dict):
                return -1
            for candidate_index, placement in enumerate(self._candidate_placements):
                if self._same_placement(placement, choice):
                    return candidate_index
            return -1

        self._applied_candidate = _match(applied_placement)
        self._selected_candidate = _match(preferred_candidate)
        if self._selected_candidate < 0 and self._applied_candidate >= 0:
            self._selected_candidate = self._applied_candidate
        if self._selected_candidate < 0:
            self._selected_candidate = _match(default)
        if self._selected_candidate < 0 and self._candidate_rows:
            self._selected_candidate = 0
        if not self._candidate_rows:
            self.clear_preview(str((plan or {}).get("message") or
                                   "No valid placement is available."))
            return
        self._populate_items()

    @staticmethod
    def _is_visible_gap_label(text: str) -> bool:
        normalized = str(text or "").strip()
        return bool(normalized and normalized not in {"────────", "--------", "—"})

    def _populate_items(self) -> None:
        self.blockSignals(True)
        try:
            self.clear()
            self._candidate_anchors = []
            self._insertion_item = None
            candidate_by_display = {
                display_index: candidate_index
                for candidate_index, display_index in enumerate(self._candidate_rows)}
            last_visible: QTreeWidgetItem | None = None
            for display_index, row in enumerate(self._display_rows):
                candidate_index = candidate_by_display.get(display_index)
                if candidate_index is not None:
                    label = str(row.get("text") or "")
                    if self._is_visible_gap_label(label):
                        anchor = QTreeWidgetItem([label, str(row.get("line") or "")])
                        self.addTopLevelItem(anchor)
                        last_visible = anchor
                    else:
                        anchor = last_visible
                    if anchor is None:
                        anchor = QTreeWidgetItem(["placement", str(row.get("line") or "")])
                        self.addTopLevelItem(anchor)
                        last_visible = anchor
                    anchor.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    anchor.setData(0, self.CandidateIndexRole, candidate_index)
                    anchor.setData(0, self.PlacementRole,
                                   dict(self._candidate_placements[candidate_index]))
                    self._candidate_anchors.append(anchor)
                    continue

                line_text = str(row.get("line") or "")
                item = QTreeWidgetItem([str(row.get("text") or ""), line_text])
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                if line_text:
                    item.setToolTip(1, line_text)
                if bool(row.get("heading")):
                    font = item.font(0)
                    font.setBold(True)
                    item.setFont(0, font)
                tooltip = str(row.get("tooltip") or "")
                if tooltip:
                    item.setToolTip(0, tooltip)
                self.addTopLevelItem(item)
                last_visible = item
            self._reposition_insertion_row(scroll=True)
            self.apply_compact_widths()
        finally:
            self.blockSignals(False)

    def set_blank_row_preview(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._blank_row_before_insertion:
            return
        self._blank_row_before_insertion = enabled
        self._reposition_insertion_row(scroll=False)

    def _active_insertion_candidate(self) -> int:
        # The insertion row always follows the current candidate, so browsing a
        # new gap previews exactly where the field would land without applying it.
        if self._selected_candidate >= 0:
            return self._selected_candidate
        return self._applied_candidate

    def _reposition_insertion_row(self, *, scroll: bool = False) -> None:
        self.blockSignals(True)
        try:
            if self._insertion_item is not None:
                index = self.indexOfTopLevelItem(self._insertion_item)
                if index >= 0:
                    self.takeTopLevelItem(index)
                self._insertion_item = None
            if self._blank_item is not None:
                index = self.indexOfTopLevelItem(self._blank_item)
                if index >= 0:
                    self.takeTopLevelItem(index)
                self._blank_item = None
            candidate = self._active_insertion_candidate()
            if not (0 <= candidate < len(self._candidate_anchors)):
                return
            anchor = self._candidate_anchors[candidate]
            insert_at = self.indexOfTopLevelItem(anchor) + 1
            line_text = self._candidate_lines[candidate]
            if self._blank_row_before_insertion:
                blank = QTreeWidgetItem(["", ""])
                blank.setFlags(Qt.ItemFlag.NoItemFlags)
                self.insertTopLevelItem(max(0, insert_at), blank)
                self._blank_item = blank
                insert_at += 1
                try:
                    line_text = str(int(line_text) + 1) if line_text else line_text
                except (TypeError, ValueError):
                    pass
            insertion = QTreeWidgetItem([f"→ {self._pending_label}", line_text])
            insertion.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            insertion.setData(0, self.PendingRole, True)
            insertion.setData(0, self.CandidateIndexRole, candidate)
            insertion.setData(0, self.PlacementRole,
                              dict(self._candidate_placements[candidate]))
            insertion.setData(
                0, self.AppliedRole,
                bool(self._applied_candidate >= 0 and candidate == self._applied_candidate))
            if line_text:
                insertion.setToolTip(1, line_text)
            self.insertTopLevelItem(max(0, insert_at), insertion)
            self._insertion_item = insertion
            self._refresh_candidate_selection(scroll=scroll)
        finally:
            self.blockSignals(False)

    def _refresh_candidate_selection(self, *, scroll: bool = False) -> None:
        if not (0 <= self._selected_candidate < len(self._candidate_anchors)):
            return
        self.clearSelection()
        if (self._insertion_item is not None
                and self._selected_candidate == self._active_insertion_candidate()):
            current = self._insertion_item
        else:
            current = self._candidate_anchors[self._selected_candidate]
        self.setCurrentItem(current)
        current.setSelected(True)
        if scroll:
            self.scrollToItem(current)
        self.viewport().update()

    def current_placement(self) -> dict | None:
        if 0 <= self._applied_candidate < len(self._candidate_placements):
            return dict(self._candidate_placements[self._applied_candidate])
        return None

    def selected_placement(self) -> dict | None:
        if 0 <= self._selected_candidate < len(self._candidate_placements):
            return dict(self._candidate_placements[self._selected_candidate])
        return None

    def _set_selected_candidate(self, candidate_index: int, *, scroll: bool) -> bool:
        if not (0 <= int(candidate_index) < len(self._candidate_placements)):
            return False
        changed = int(candidate_index) != self._selected_candidate
        self._selected_candidate = int(candidate_index)
        self._reposition_insertion_row(scroll=scroll)
        placement = self.selected_placement()
        if placement is not None:
            self.placementHighlighted.emit(placement)
        return changed

    def _item_clicked(self, item, _column: int) -> None:
        candidate_index = item.data(0, self.CandidateIndexRole)
        if isinstance(candidate_index, int):
            self.paneFocused.emit()
            self._set_selected_candidate(candidate_index, scroll=False)
            # The projected Insert row is itself an activation surface. This
            # keeps downstream double-clicks working even when the first click
            # moves the Insert row beneath the pointer before the second click.
            if bool(item.data(0, self.PendingRole)):
                self.activate_current_candidate()

    def _item_double_clicked(self, item, _column: int) -> None:
        candidate_index = item.data(0, self.CandidateIndexRole)
        if isinstance(candidate_index, int):
            self._set_selected_candidate(candidate_index, scroll=False)
            self.activate_current_candidate()

    def activate_current_candidate(self) -> bool:
        if not (0 <= self._selected_candidate < len(self._candidate_placements)):
            return False
        self._applied_candidate = self._selected_candidate
        self._reposition_insertion_row(scroll=True)
        placement = self.current_placement()
        if placement is None:
            return False
        self.placementActivated.emit(placement)
        return True

    def _move_candidate(self, delta: int) -> bool:
        if not self._candidate_placements:
            return False
        if self._selected_candidate < 0:
            updated = 0 if int(delta) >= 0 else len(self._candidate_placements) - 1
        else:
            updated = (self._selected_candidate + int(delta)) % len(self._candidate_placements)
        self._set_selected_candidate(updated, scroll=True)
        return True

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            _copy_read_only_view_selection(self)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Up:
            self._move_candidate(-1)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Down:
            self._move_candidate(1)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.activate_current_candidate()
            event.accept()
            return
        super().keyPressEvent(event)


class _SourceLocationsTree(QTreeWidget):
    """Source Locations table with independent selection and continued grid."""

    EntryLocationColumn = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entry_location_default_floor = 180
        self._entry_location_content_floor = 180
        self._entry_location_user_width: int | None = None
        self._fitting_entry_location = False
        self.header().sectionResized.connect(self._source_section_resized)

    def set_entry_location_floor(self, width: int) -> None:
        floor = max(self.header().minimumSectionSize(), int(width))
        self._entry_location_default_floor = floor
        self._entry_location_content_floor = max(self._entry_location_content_floor, floor)
        # Setup/default changes are not user overrides. The user can still drag
        # Entry Location to a narrower or wider fixed baseline afterwards.
        self._entry_location_user_width = None
        self.fit_entry_location_to_viewport()

    def refresh_entry_location_content_width(self) -> None:
        """Measure actual Entry Location text so concealed text remains scrollable.

        When Placement narrows the Source Locations viewport, the logical Entry
        Location column must retain enough width for its content instead of being
        collapsed to the visible remainder. Horizontal scrolling can then reveal
        the clipped right side. A deliberate user resize remains authoritative.
        """
        header = self.header()
        minimum = max(header.minimumSectionSize(), int(self._entry_location_default_floor))
        metrics = self.fontMetrics()
        content = minimum
        stack = [self.topLevelItem(i) for i in range(self.topLevelItemCount())]
        while stack:
            item = stack.pop(0)
            text = str(item.text(self.EntryLocationColumn) or "")
            if text:
                content = max(content, metrics.horizontalAdvance(text) + 18)
            stack[0:0] = [item.child(i) for i in range(item.childCount())]
        self._entry_location_content_floor = content
        self.fit_entry_location_to_viewport()

    def _source_section_resized(self, logical: int, _old_size: int, new_size: int) -> None:
        if self._fitting_entry_location:
            return
        if int(logical) == self.EntryLocationColumn:
            # A direct header drag is an explicit user baseline. Pane/splitter
            # resizing may still expand beyond it when surplus space exists, but
            # will not force a content-derived minimum back over the user's choice.
            self._entry_location_user_width = max(
                self.header().minimumSectionSize(), int(new_size))
        self.fit_entry_location_to_viewport()

    def fit_entry_location_to_viewport(self) -> None:
        header = self.header()
        if header.count() <= self.EntryLocationColumn or self.viewport() is None:
            return
        available = max(0, int(self.viewport().width()))
        other_width = sum(header.sectionSize(i) for i in range(self.EntryLocationColumn))
        baseline = (int(self._entry_location_user_width)
                    if self._entry_location_user_width is not None
                    else max(int(self._entry_location_default_floor),
                             int(self._entry_location_content_floor)))
        desired = max(baseline, available - other_width)
        if desired <= 0 or header.sectionSize(self.EntryLocationColumn) == desired:
            return
        self._fitting_entry_location = True
        try:
            header.resizeSection(self.EntryLocationColumn, desired)
        finally:
            self._fitting_entry_location = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_entry_location_to_viewport()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_entry_location_to_viewport()

    def wheelEvent(self, event):
        # Match the Datasheet convention: Shift+wheel scrolls Source Locations
        # horizontally while plain wheel keeps native vertical scrolling.
        mods = event.modifiers()
        if not bool(mods & Qt.KeyboardModifier.ShiftModifier):
            super().wheelEvent(event)
            return
        delta = event.angleDelta()
        primary = delta.y() if delta.y() else delta.x()
        bar = self.horizontalScrollBar()
        if primary == 0 or bar is None or bar.maximum() <= bar.minimum():
            super().wheelEvent(event)
            return
        notches = primary / 120.0
        step = max(1, bar.singleStep())
        amount = int(round(notches * step * 3))
        if amount == 0:
            amount = 1 if primary > 0 else -1
        bar.setValue(bar.value() - amount)
        event.accept()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            _copy_read_only_view_selection(self)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        viewport = self.viewport()
        if viewport is None or viewport.height() <= 0:
            return
        if self.topLevelItemCount() > 0:
            last = self.topLevelItem(self.topLevelItemCount() - 1)
            rect = self.visualItemRect(last)
            y = rect.bottom() + 1 if rect.isValid() else 0
            row_height = max(1, rect.height() if rect.isValid() else self.fontMetrics().height() + 6)
        else:
            rect = QRect()
            y = 0
            row_height = max(1, self.fontMetrics().height() + 6)
        if y >= viewport.height():
            return
        painter = QPainter(viewport)
        painter.setPen(QPen(QColor(120, 120, 120, 55), 1))
        while y < viewport.height():
            painter.drawLine(0, y, viewport.width(), y)
            y += row_height
        header = self.header()
        offset = self.horizontalScrollBar().value() if self.horizontalScrollBar() else 0
        x = -offset
        for logical in range(header.count()):
            x += header.sectionSize(logical)
            if 0 < x < viewport.width():
                painter.drawLine(x, max(0, rect.bottom() + 1 if self.topLevelItemCount() else 0),
                                 x, viewport.height())
        painter.end()

    def mousePressEvent(self, event):
        try:
            pos = event.position().toPoint()
        except Exception:
            pos = event.pos()
        if not self.indexAt(pos).isValid():
            # Blank viewport space intentionally preserves Source Locations' own
            # selection; it never synchronizes or clears the Datasheet selection.
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        # Rows remain expanded; double-click has no hidden state to toggle.
        event.accept()


class _SourceLocationsSplitterHandle(QSplitterHandle):
    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.addStretch(1)
        self.toggle_button = QToolButton(self)
        self.toggle_button.setText("□")
        self.toggle_button.setFixedSize(22, 18)
        self.toggle_button.setToolTip("Maximize Source Locations")
        self.toggle_button.clicked.connect(parent.maximizeRequested.emit)
        layout.addWidget(self.toggle_button, 0)
        layout.addStretch(1)

    def set_maximized(self, maximized: bool) -> None:
        self.toggle_button.setText("↙" if maximized else "□")
        self.toggle_button.setToolTip(
            "Restore Datasheet and Source Locations split" if maximized
            else "Maximize Source Locations")


class _SourceLocationsSplitter(QSplitter):
    maximizeRequested = Signal()

    def createHandle(self):
        return _SourceLocationsSplitterHandle(self.orientation(), self)

    def set_handle_maximized(self, maximized: bool) -> None:
        handle = self.handle(1)
        if isinstance(handle, _SourceLocationsSplitterHandle):
            handle.set_maximized(maximized)


class _DiscardChangesUndoCommand(QUndoCommand):
    """Main-history command that makes a discard itself reversible."""

    def __init__(self, model, cells: list[tuple[int, str]], callback, text: str,
                 guard_callback=None):
        super().__init__(text)
        self._model = model
        self._before = model.pending_change_snapshot(cells)
        self._cells = list(self._before)
        self._rows = {row for row, _key in self._cells}
        self._callback = callback
        self._guard_callback = guard_callback

    def is_empty(self) -> bool:
        return not bool(self._cells)

    def _after(self) -> None:
        if callable(self._callback):
            self._callback(set(self._cells))

    def _apply(self, operation) -> None:
        if callable(self._guard_callback):
            self._guard_callback(True)
        try:
            operation()
        finally:
            if callable(self._guard_callback):
                self._guard_callback(False)
        self._after()

    def redo(self):
        self._apply(lambda: self._model.discard_pending_edits(self._cells))

    def undo(self):
        self._apply(lambda: self._model.restore_pending_change_snapshot(self._before))


class UnitsFilterProxy(MultiSortProxyModel):
    """
    Extends MultiSortProxyModel with:
      - regex text filtering across visible columns
      - path filtering (hides rows whose _source_path is not in _allowed_paths)
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._filter_regex:     re.Pattern | None = None
        self._visible_cols:     set[int]           = set()
        self._allowed_paths:    set[str]           = set()   # empty = show all
        self._paths_initialized: bool              = False   # True once set_allowed_paths called
        self._include_summary_rows: bool           = False
        self._forced_source_rows: set[int]         = set()
        self._armor_allowed_paths = None
        self._battle_types = None

    def set_armor_paths(self, paths):
        self._armor_allowed_paths = None if paths is None else set(paths)
        if self.rowCount() and self.columnCount():
            self.dataChanged.emit(self.index(0,0),self.index(self.rowCount()-1,self.columnCount()-1),[Qt.DisplayRole,Qt.EditRole])
        self.invalidateFilter()

    def set_battle_types(self, values):
        self._battle_types = None if values is None else set(values)
        self.invalidateFilter()

    def data(self,index,role=Qt.DisplayRole):
        if self._armor_allowed_paths is not None and index.isValid() and role in (Qt.DisplayRole,Qt.EditRole):
            source=self.mapToSource(index);model=self.sourceModel()
            if hasattr(model,'_cols') and hasattr(model,'_rows') and source.row()<len(model._rows):
                key=model._cols[source.column()].key
                if key.startswith('_armor.'):
                    path=model._rows[source.row()].get('_armor_sources',{}).get(key[7:])
                    if path and path not in self._armor_allowed_paths:return ''
        return super().data(index,role)

    def set_filter(self, pattern: str, visible_cols: set[int]) -> bool:
        self._navigation_row=-1
        self._visible_cols = visible_cols
        if not pattern:
            self._filter_regex = None
            self.invalidateFilter()
            return True
        try:
            self._filter_regex = re.compile(pattern, re.IGNORECASE)
            self.invalidateFilter()
            return True
        except re.error:
            return False

    def set_allowed_paths(self, paths: set[str]) -> None:
        if self._paths_initialized and self._allowed_paths==paths:return
        self._allowed_paths      = set(paths)
        self._paths_initialized  = True
        self.invalidateFilter()

    def set_include_summary_rows(self, include: bool) -> None:
        self._include_summary_rows = bool(include)
        self.invalidateFilter()

    def _accepts_regular_filters(self, source_row: int,
                                 source_parent: QModelIndex = QModelIndex()) -> bool:
        """Return visibility without the session-lock override.

        v94 uses this to decide whether changing a lock can alter proxy row
        membership.  Most Alt-clicks affect only the row decoration and no
        longer invalidate/filter/sort the whole table.
        """
        model = self.sourceModel()
        if model is None or source_row < 0:
            return False

        # Path filter — if initialized and nothing selected, hide all YAML rows.
        if self._paths_initialized:
            if not self._allowed_paths:
                return False
            row_data = model._rows[source_row] if hasattr(model, "_rows") and source_row < len(model._rows) else {}
            if row_data.get("_source_path", "") not in self._allowed_paths:
                return False

        if self._battle_types is not None:
            row_data=model._rows[source_row] if hasattr(model,'_rows') and source_row<len(model._rows) else {}
            value=row_data.get('battleType',0)
            try:value=int(value)
            except (TypeError,ValueError):value=0
            if value not in self._battle_types:return False

        # Text filter
        if self._filter_regex is not None:
            values=model.filter_values(source_row,self._visible_cols) if hasattr(model,'filter_values') else ((col,model.data(model.index(source_row,col,source_parent),Qt.DisplayRole)) for col in self._visible_cols)
            for col,text in values:
                key=model._cols[col].key if hasattr(model,'_cols') else ''
                sources=model._rows[source_row].get('_armor_sources',{}) if hasattr(model,'_rows') else {}
                masked=(key.startswith('_armor.') and self._armor_allowed_paths is not None
                    and sources.get(key[7:]) and sources[key[7:]] not in self._armor_allowed_paths)
                text = '' if masked else text
                if text and self._filter_regex.search(str(text)):
                    return True
            return False

        return True

    def set_forced_source_rows(self, rows: set[int], *,
                               changed_rows: set[int] | None = None,
                               force_refresh: bool = False) -> bool:
        """Update session-lock overrides and report whether visibility changed.

        A proxy rebuild is necessary only when an affected row fails the normal
        path/search filters.  Locking or unlocking an already-visible row now
        updates only its painted indicator.
        """
        new_rows = {int(row) for row in rows if int(row) >= 0}
        old_rows = self._forced_source_rows
        if new_rows == old_rows and not force_refresh:
            return False

        changed = set(changed_rows or (old_rows ^ new_rows))
        self._forced_source_rows = new_rows
        visibility_changed = bool(force_refresh)
        if not visibility_changed:
            for source_row in changed:
                if not self._accepts_regular_filters(source_row):
                    visibility_changed = True
                    break
        if visibility_changed:
            self.invalidateFilter()
        return visibility_changed

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()

        is_summary = bool(
            hasattr(model, "is_heatmap_summary_row")
            and model.is_heatmap_summary_row(source_row)
        )

        # Heatmap summary rows are no longer part of the scrolling datasheet.
        # The main/reference proxies hide them; a dedicated footer proxy shows
        # them in a pinned view above the shared horizontal scrollbar.
        if is_summary:
            return self._include_summary_rows

        # Session-locked rows remain visible even when path/file visibility or
        # the text search would otherwise hide them.  This is shared by the
        # main datasheet and comparison proxies.
        if source_row == getattr(self,'_navigation_row',-1):return True
        if source_row in self._forced_source_rows:
            return True

        return self._accepts_regular_filters(source_row, source_parent)

    def ensure_summary_rows_pinned(self) -> None:
        """Force a source-order proxy sort when heatmap summaries are visible.

        Without an active sort, appended synthetic summary rows would sit at
        the bottom of the source model.  This lightweight source-order sort
        lets lessThan pin them above YAML rows without creating a user-visible
        sort level or changing real-row order.
        """
        model = self.sourceModel()
        enabled = bool(
            hasattr(model, "numeric_gradient_enabled")
            and model.numeric_gradient_enabled()
        )
        if not enabled:
            self.invalidate()
            return
        if not getattr(self, "_sort_columns", []):
            QSortFilterProxyModel.sort(self, 0, Qt.SortOrder.AscendingOrder)
        self.invalidate()

    def lessThan(self, left, right):
        model = self.sourceModel()
        left_summary = bool(hasattr(model, "is_heatmap_summary_row") and model.is_heatmap_summary_row(left.row()))
        right_summary = bool(hasattr(model, "is_heatmap_summary_row") and model.is_heatmap_summary_row(right.row()))
        if left_summary or right_summary:
            descending = self.sortOrder() == Qt.SortOrder.DescendingOrder
            if left_summary and right_summary:
                # Qt reverses the lessThan comparator for descending sorts.
                # Invert the source-row comparison in that case so summary
                # row order stays fixed: all-loaded first, visible second.
                return left.row() > right.row() if descending else left.row() < right.row()
            # Pin summary rows above YAML rows under both ascending and
            # descending sort orders.
            return (right_summary and not left_summary) if descending else (left_summary and not right_summary)

        if not getattr(self, "_sort_columns", []):
            return left.row() < right.row()
        return super().lessThan(left, right)


class HeatmapSummaryProxy(QSortFilterProxyModel):
    """Proxy that exposes only the model's heatmap summary rows.

    The summary rows are rendered in a fixed footer view, not in the main
    scrolling datasheet, so they remain visible while the user scrolls rows.
    """

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        return bool(
            hasattr(model, "is_heatmap_summary_row")
            and model.is_heatmap_summary_row(source_row)
        )

    def lessThan(self, left, right):
        return left.row() < right.row()

# ── YAML syntax highlighter ────────────────────────────────────────────────────

# Dedicated value color for resolved names / fallback IDs in AlienRaces and
# spawn-source output. It is intentionally absent from the provenance palette
# so a highlighted result can never be mistaken for source provenance.
_DETAIL_RESULT_COLOR = QColor(125, 190, 250)


# Existing Source Locations semantic color is retained. YAML has a separate
# non-red inherited-key color, never reused by the source palette.
_REFNODE_COLOR = QColor(210, 90, 90)
_YAML_REFNODE_COLOR = QColor(130, 185, 190)
_ENGINE_DEFAULT_COLOR = QColor(70, 170, 215)
_COMPATIBILITY_FALLBACK_COLOR = QColor(150, 155, 225)
_PENDING_TARGET_COLOR = QColor(255, 184, 77)


class _YamlHighlighter(QSyntaxHighlighter):
    def __init__(self, doc, inherited_keys: set[str] | None = None,
                 key_color: QColor | None = None,
                 key_colors: dict | None = None,
                 key_line_colors: dict[int, QColor] | None = None,
                 refnode_keys: set[str] | None = None,
                 link_lines: set[int] | None = None):
        """Reusable YAML/provenance highlighter for the side-panel document."""
        # QSyntaxHighlighter can synchronously rehighlight an existing document
        # from its constructor.  Build all regex/format state while detached,
        # then attach only after configure() has completed.
        super().__init__(None)
        self._fmt_key = QTextCharFormat()
        self._fmt_comment = QTextCharFormat()
        self._fmt_comment.setForeground(QColor(120, 140, 120))
        self._fmt_anchor = QTextCharFormat()
        self._fmt_anchor.setForeground(QColor(220, 180, 100))
        self._fmt_inherited = QTextCharFormat()
        self._fmt_inherited.setForeground(QColor(140, 160, 200))
        self._fmt_refnode = QTextCharFormat()
        self._fmt_refnode.setForeground(_YAML_REFNODE_COLOR)
        self._re_comment = re.compile(r'#.*$')
        self._re_key = re.compile(r'^(\s*-?\s*)([^:#][^:]*?)(\s*:)')
        self._re_anchor = re.compile(r'[&*]\S+')
        self.configure(
            inherited_keys=inherited_keys,
            key_color=key_color,
            key_colors=key_colors,
            key_line_colors=key_line_colors,
            refnode_keys=refnode_keys,
            link_lines=link_lines,
        )
        self.setDocument(doc)

    def configure(self, *, inherited_keys: set[str] | None = None,
                  key_color: QColor | None = None,
                  key_colors: dict | None = None,
                  key_line_colors: dict[int, QColor] | None = None,
                  refnode_keys: set[str] | None = None,
                  link_lines: set[int] | None = None) -> None:
        """Replace per-entry state without allocating another highlighter."""
        self._inherited_keys = set(inherited_keys or ())
        self._key_colors = {
            str(key): QColor(color) for key, color in (key_colors or {}).items()
        }
        self._key_line_colors = {
            int(line): QColor(color)
            for line, color in (key_line_colors or {}).items()
        }
        self._link_lines = {int(line) for line in (link_lines or set())}
        self._refnode_keys = set(refnode_keys or ())
        self._fmt_key.setForeground(key_color or QColor(100, 220, 100))

    def setFormat(self,start,count,fmt):
        from .text_panel_theme import theme_color
        fmt=QTextCharFormat(fmt);fmt.setForeground(theme_color(fmt.foreground().color(),self.document()))
        super().setFormat(start,count,fmt)

    def highlightBlock(self, text: str):
        comment_match = self._re_comment.search(text)
        comment_start = comment_match.start() if comment_match else len(text)

        for match in self._re_anchor.finditer(text[:comment_start]):
            self.setFormat(match.start(), match.end() - match.start(), self._fmt_anchor)

        key_match = self._re_key.match(text)
        if key_match:
            key = key_match.group(2).strip()
            is_inherited = (key in self._inherited_keys or
                            any(key == ik.split(".")[-1]
                                for ik in self._inherited_keys if "." in ik))
            is_refnode = (key in self._refnode_keys or
                          any(key == rk.split(".")[-1]
                              for rk in self._refnode_keys if "." in rk))
            if is_refnode:
                fmt = self._fmt_refnode
            elif is_inherited:
                fmt = self._fmt_inherited
            elif self.currentBlock().blockNumber() in self._key_line_colors:
                fmt = QTextCharFormat()
                fmt.setForeground(
                    self._key_line_colors[self.currentBlock().blockNumber()])
            elif key in self._key_colors:
                fmt = QTextCharFormat()
                fmt.setForeground(self._key_colors[key])
            else:
                fmt = self._fmt_key
            if self.currentBlock().blockNumber() in self._link_lines:
                linked_fmt = QTextCharFormat(fmt)
                linked_fmt.setFontUnderline(False)
                fmt = linked_fmt
            self.setFormat(key_match.start(2), len(key_match.group(2)), fmt)

        if comment_match:
            self.setFormat(
                comment_match.start(),
                comment_match.end() - comment_match.start(),
                self._fmt_comment,
            )



class _AlienRacesHighlighter(QSyntaxHighlighter):
    """YAML-like highlighting for AlienRaces and spawn-source output.

    Every YAML key is colored.  A per-line source color can override the normal
    key color, while selected result/header values receive the alternate blue
    foreground.  Key matching deliberately accepts spaces (for example
    ``Terrorist 1`` and ``Terrorist 2``).
    """

    def __init__(self, doc, result_lines: set[int] | None = None,
                 key_line_colors: dict[int, QColor] | None = None,
                 link_lines: set[int] | None = None,
                 span_formats: dict[int, tuple] | None = None,
                 selected_unit_id: str = ""):
        # As above, keep the highlighter detached until every regex and format
        # used by highlightBlock() exists.  This prevents Qt from entering the
        # Python override during partially completed construction.
        super().__init__(None)
        self._fmt_key = QTextCharFormat()
        self._fmt_key.setForeground(QColor(100, 220, 100))
        self._fmt_result = QTextCharFormat()
        self._fmt_result.setForeground(_DETAIL_RESULT_COLOR)
        self._fmt_comment = QTextCharFormat()
        self._fmt_comment.setForeground(QColor(120, 140, 120))
        self._fmt_anchor = QTextCharFormat()
        self._fmt_anchor.setForeground(QColor(220, 180, 100))
        self._fmt_selected_unit = QTextCharFormat()
        self._fmt_selected_unit.setForeground(QColor(255, 244, 163))
        self._fmt_selected_unit.setBackground(QColor(92, 76, 0))
        self._selected_unit_pattern: re.Pattern | None = None
        # Any non-comment YAML-like key text before the first colon.  This is
        # intentionally broader than ``\w`` so rank labels with spaces retain
        # the same coloring as all other keys.
        self._re_key = re.compile(r'^(\s*-?\s*)([^:#][^:]*?)(\s*:)')
        self._re_comment = re.compile(r'#.*$')
        self._re_anchor = re.compile(r'[&*]\S+')
        self.configure(
            result_lines=result_lines,
            key_line_colors=key_line_colors,
            link_lines=link_lines,
            span_formats=span_formats,
            selected_unit_id=selected_unit_id,
        )
        self.setDocument(doc)

    def configure(self, *, result_lines: set[int] | None = None,
                  key_line_colors: dict[int, QColor] | None = None,
                  link_lines: set[int] | None = None,
                  span_formats: dict[int, tuple] | None = None,
                  selected_unit_id: str = "") -> None:
        """Replace per-entry state without allocating another highlighter."""
        self._result_lines = {int(line) for line in (result_lines or set())}
        self._key_line_colors = {
            int(line): QColor(color)
            for line, color in (key_line_colors or {}).items()
        }
        self._link_lines = {int(line) for line in (link_lines or set())}
        self._span_formats = {
            int(line): tuple(spans)
            for line, spans in (span_formats or {}).items()
        }
        selected = str(selected_unit_id or "").strip()
        self._selected_unit_pattern = (
            re.compile(
                rf"(?<![A-Za-z0-9_]){re.escape(selected)}(?![A-Za-z0-9_])"
            )
            if selected else None
        )

    def setFormat(self,start,count,fmt):
        from .text_panel_theme import theme_color
        fmt=QTextCharFormat(fmt);fmt.setForeground(theme_color(fmt.foreground().color(),self.document()))
        super().setFormat(start,count,fmt)

    def highlightBlock(self, text: str):
        # Reset the complete block before applying current key/result spans so
        # stale formats from a prior AlienRaces entry cannot survive repaint.
        default_fmt = QTextCharFormat()
        default_fmt.setForeground(QColor(205, 214, 244))
        if text:
            self.setFormat(0, len(text), default_fmt)

        comment_match = self._re_comment.search(text)
        comment_start = comment_match.start() if comment_match else len(text)

        for match in self._re_anchor.finditer(text[:comment_start]):
            self.setFormat(match.start(), match.end() - match.start(), self._fmt_anchor)

        key_match = self._re_key.match(text)
        if key_match:
            key_start = key_match.start(2)
            key_fmt = self._fmt_key
            source_color = self._key_line_colors.get(self.currentBlock().blockNumber())
            if source_color is not None:
                key_fmt = QTextCharFormat()
                key_fmt.setForeground(source_color)
            if self.currentBlock().blockNumber() in self._link_lines:
                linked_fmt = QTextCharFormat(key_fmt)
                linked_fmt.setFontUnderline(False)
                key_fmt = linked_fmt
            self.setFormat(key_start, len(key_match.group(2)), key_fmt)

            if self.currentBlock().blockNumber() in self._result_lines:
                value_start = key_match.end(3)
                while value_start < comment_start and text[value_start].isspace():
                    value_start += 1
                value_end = comment_start
                while value_end > value_start and text[value_end - 1].isspace():
                    value_end -= 1
                if value_end > value_start:
                    self.setFormat(value_start, value_end - value_start, self._fmt_result)

        for start, length, color, underlined in self._span_formats.get(
                self.currentBlock().blockNumber(), ()):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            fmt.setFontUnderline(False)
            self.setFormat(int(start), int(length), fmt)

        if self._selected_unit_pattern is not None:
            for match in self._selected_unit_pattern.finditer(text[:comment_start]):
                self.setFormat(
                    match.start(), match.end() - match.start(),
                    self._fmt_selected_unit,
                )

        if comment_match:
            self.setFormat(
                comment_match.start(),
                comment_match.end() - comment_match.start(),
                self._fmt_comment,
            )


class _WrappedMenuStyle(QProxyStyle):
    """Prefer QMenu's multi-column overflow instead of scroll arrows."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_Menu_Scrollable:
            return 0
        return super().styleHint(hint, option, widget, returnData)


# ── Undo command for YAML panel Apply ─────────────────────────────────────────

class _YamlApplyUndoCmd(QUndoCommand):
    def __init__(self, redo_fn, undo_fn, description="Apply YAML"):
        super().__init__(description)
        self._redo_fn = redo_fn
        self._undo_fn = undo_fn
        self._first   = True

    def redo(self):
        if self._first:
            self._first = False
            return
        self._redo_fn()

    def undo(self):
        self._undo_fn()


# ── Custom QTableView subclasses ───────────────────────────────────────────────

class _ScrollTableView(QTableView):
    """Table view with shared scrolling and session-row-lock gestures.

    Alt+click toggles the clicked row without changing the table selection.
    Shift+Alt+click applies the first Alt+click action across the visible sorted
    range. Ctrl+Alt+l is installed at UnitsView level so it can choose the panel
    from whichever table currently owns a selection.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # Long heatmap columns should update their visible strip rather than
        # triggering Qt's default full-viewport repaint above 200 changed cells.
        if hasattr(self,'setUpdateThreshold'):self.setUpdateThreshold(100000)
        self._toggle_row_lock = None
        self._locked_rows_provider = None
        self._lock_anchor_source_row: int | None = None
        self._lock_anchor_target_state: bool | None = None
        self._lock_anchor_order: tuple[int, ...] = ()
        self._navigate_unit_row = None

    def set_lock_shortcut_handlers(self, toggle_row=None, locked_rows_provider=None) -> None:
        self._toggle_row_lock = toggle_row
        self._locked_rows_provider = locked_rows_provider

    def set_row_navigation_handler(self, handler=None) -> None:
        self._navigate_unit_row = handler

    def clear_lock_anchor(self) -> None:
        self._lock_anchor_source_row = None
        self._lock_anchor_target_state = None
        self._lock_anchor_order = ()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            _copy_read_only_view_selection(self)
            event.accept()
            return
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)

        if event.key() == Qt.Key.Key_A and ctrl and shift and not alt:
            self.clearSelection()
            event.accept()
            return
        typing=bool(event.text() and event.text().isprintable() and not ctrl and not alt)
        self.setProperty('_typing_to_edit',typing)
        try:
            super().keyPressEvent(event)
        finally:
            self.setProperty('_typing_to_edit',False)
            self._inline_trigger=None

    def mouseMoveEvent(self,event):
        if event.buttons() & Qt.LeftButton and getattr(self,'_selection_press',None) is not None:
            if (event.position().toPoint()-self._selection_press).manhattanLength() >= QApplication.startDragDistance():self._selection_dragged=True
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        self._selection_modifiers=event.modifiers()
        if event.button()==Qt.LeftButton and getattr(self,'_selection_press',None) is not None:
            if (event.position().toPoint()-self._selection_press).manhattanLength() >= QApplication.startDragDistance():self._selection_dragged=True
        super().mouseReleaseEvent(event)

    def mousePressEvent(self, event):
        self._selection_press=event.position().toPoint() if event.button()==Qt.LeftButton else None
        self._selection_dragged=False
        mods = event.modifiers()
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if event.button() == Qt.MouseButton.LeftButton:
            try:
                pos = event.position().toPoint()
            except Exception:
                pos = event.pos()
            if not self.indexAt(pos).isValid():
                # Clicking blank viewport space must not discard the current
                # unit merely because the cursor is right of the last column or
                # below the final visible row. Explicit deselection shortcuts
                # remain available.
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton and alt:
            try:
                pos = event.position().toPoint()
            except Exception:
                pos = event.pos()
            index = self.indexAt(pos)
            if index.isValid() and callable(self._toggle_row_lock):
                self._toggle_row_lock(index.row(), shift)
            # Lock gestures never alter selection and never open an editor.
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        paint_started=time.perf_counter()
        super().paintEvent(event)
        self._paint_locked_rows()
        probe=getattr(self,'_interaction_probe',None)
        if probe is not None:
            probe.scroll_painted(self,(time.perf_counter()-paint_started)*1000)
            probe.painted(self,event.region())

    def _paint_locked_rows(self):
        if not callable(self._locked_rows_provider):
            return
        try:
            locked_rows = set(self._locked_rows_provider() or ())
        except Exception:
            locked_rows = set()
        model = self.model()
        if not locked_rows or model is None or model.rowCount() <= 0:
            return

        viewport = self.viewport()
        first = self.rowAt(0)
        if first < 0:
            first = 0
        last = self.rowAt(max(0, viewport.height() - 1))
        if last < 0:
            last = model.rowCount() - 1

        painter = QPainter(viewport)
        pen = QPen(QColor(76, 118, 186, 220))
        pen.setWidth(2)
        painter.setPen(pen)
        left = 4
        right = max(left, viewport.width() - 5)
        for proxy_row in range(first, min(last, model.rowCount() - 1) + 1):
            proxy_index = model.index(proxy_row, 0)
            try:
                source_index = model.mapToSource(proxy_index) if hasattr(model, "mapToSource") else proxy_index
            except Exception:
                source_index = proxy_index
            if not source_index.isValid() or source_index.row() not in locked_rows:
                continue
            top = self.rowViewportPosition(proxy_row)
            height = self.rowHeight(proxy_row)
            if height <= 0:
                continue
            # Inset lines are inside the row, not on its actual grid boundaries.
            # This keeps an unlocked row between two locked rows visibly separate.
            painter.drawLine(left, top + 2, right, top + 2)
            painter.drawLine(left, top + height - 3, right, top + height - 3)
        painter.end()

    def wheelEvent(self, event):
        probe=getattr(self,'_interaction_probe',None)
        if probe is not None:probe.scroll_input(self,event)
        mods = event.modifiers()
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)

        # Plain wheel remains native Qt behavior.
        if not shift and not ctrl:
            super().wheelEvent(event)
            return

        delta = event.angleDelta()
        primary = delta.y() if delta.y() else delta.x()
        pixels=event.pixelDelta()
        primary_pixels=pixels.y() if pixels.y() else pixels.x()
        if primary == 0 and primary_pixels == 0:
            super().wheelEvent(event)
            return

        if shift and not ctrl:
            bar = self.horizontalScrollBar()
            # If this widget has no useful horizontal scrollbar, fall back to
            # native handling so nested scroll areas can try.
            if bar.maximum() <= bar.minimum():
                super().wheelEvent(event)
                return
            multiplier = 3
        else:
            bar = self.verticalScrollBar()
            multiplier = 16 if (ctrl and shift) else 8
        # Qt wheel deltas are normally 120 per notch.  Fall back gracefully for
        # high-resolution wheels that report smaller values.
        if primary_pixels:
            bar.setValue(bar.value()-primary_pixels*(1 if shift and not ctrl else multiplier))
            event.accept();return
        notches = primary / 120.0
        step = max(1, bar.singleStep())
        amount = int(round(notches * step * multiplier))
        if amount == 0:
            amount = 1 if primary > 0 else -1
        bar.setValue(bar.value() - amount)
        event.accept()


class _PinnedSummaryView(_ScrollTableView):
    """Copyable footer whose horizontal geometry belongs to its data table."""

    def __init__(self, table, parent=None):
        super().__init__(parent)
        self._data_table = table
        self._units_view = parent
        self._following_offset = False
        self._scrolling_to_cell = False
        self._alignment_pending = False
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.horizontalHeader().setMinimumSectionSize(0)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.horizontalHeader().setStretchLastSection(False)
        self.horizontalScrollBar().valueChanged.connect(self._footer_offset_changed)
        self.horizontalScrollBar().rangeChanged.connect(lambda *_: self.follow_offset())
        table.horizontalScrollBar().valueChanged.connect(lambda *_: self.follow_offset())
        table.installEventFilter(self)
        table.viewport().installEventFilter(self)

    def _queue_alignment(self):
        if not self._alignment_pending:
            self._alignment_pending = True
            QTimer.singleShot(0, self._align_later)

    def _align_later(self):
        self._alignment_pending = False
        self._units_view._sync_footer_column_geometry(self._data_table, self)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.StyleChange):
            self._queue_alignment()
        return super().eventFilter(watched, event)

    def align_viewport(self):
        table = self._data_table
        self.setFrameShape(table.frameShape())
        self.setFrameShadow(table.frameShadow())
        self.setLineWidth(table.lineWidth())
        self.setMidLineWidth(table.midLineWidth())
        # Reserve exactly the body's vertical-scrollbar gutter. Matching frame
        # insets also avoids the old one-pixel shift at the left edge.
        width = table.viewport().width() + 2 * self.frameWidth()
        # A fixed width would also raise the layout's minimum width and prevent
        # the window from shrinking. Only cap the footer at the body viewport.
        if self.maximumWidth() != width:
            self.setMaximumWidth(max(0, width))

    def follow_offset(self):
        if self._following_offset:
            return
        offset=self._data_table.horizontalScrollBar().value()
        if self.horizontalScrollBar().value()==offset and self.horizontalHeader().offset()==self._data_table.horizontalHeader().offset():return
        self._following_offset = True
        try:
            self.horizontalScrollBar().setValue(self._data_table.horizontalScrollBar().value())
            self.horizontalHeader().setOffset(self._data_table.horizontalHeader().offset())
        finally:
            self._following_offset = False

    def _footer_offset_changed(self, value):
        if self._following_offset:
            return
        if self._scrolling_to_cell:
            self._data_table.horizontalScrollBar().setValue(value)
        self.follow_offset()

    def wheelEvent(self, event):
        # Includes Shift-wheel, native horizontal/trackpad deltas, and vertical
        # wheel gestures: the owning table always performs the actual scroll.
        self._data_table.wheelEvent(event)
        self.follow_offset()

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible):
        self._scrolling_to_cell = True
        try:
            super().scrollTo(index, hint)
        finally:
            self._scrolling_to_cell = False
        self.follow_offset()


class UnitsTableView(_ScrollTableView):
    """
    QTableView subclass that:
    - Opens an editor with existing content on single click (no erase-on-type)
    - Routes Ctrl+Z / Ctrl+Y to the parent UnitsView undo stack
    - Ctrl+Shift+A: close open editor then deselect all
    - Alt+click / Shift+Alt+click: inherited session-row lock gestures
    - ED_YAML cells: open the structured dialog instead of a line editor
    """

    def __init__(self, undo_stack: QUndoStack, parent=None):
        super().__init__(parent)
        self._undo_stack = undo_stack
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Undo):
            self._undo_stack.undo()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Redo):
            self._undo_stack.redo()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy):
            self._copy_selection_to_clipboard()
            event.accept()
            return
        # Ctrl+Shift+A — commit+close any open editor, then deselect all
        if (event.modifiers() == (Qt.KeyboardModifier.ControlModifier |
                                   Qt.KeyboardModifier.ShiftModifier)
                and event.key() == Qt.Key.Key_A):
            if self.state() == QTableView.State.EditingState:
                self.commitData(self.focusWidget())
                self.closeEditor(self.focusWidget(),
                                 QAbstractItemDelegate.EndEditHint.NoHint)
            self.clearSelection()
            event.accept()
            return
        super().keyPressEvent(event)

    def edit(self,index,trigger=None,event=None):
        if self.property('_typing_to_edit'):self._inline_trigger='typing'
        elif trigger==QAbstractItemView.EditKeyPressed:self._inline_trigger='edit_key'
        if trigger is not None and trigger not in (
                QAbstractItemView.AnyKeyPressed,QAbstractItemView.EditKeyPressed,
                QAbstractItemView.DoubleClicked,QAbstractItemView.SelectedClicked,
                QAbstractItemView.AllEditTriggers):
            return super().edit(index,trigger,event)
        if index.isValid():
            model=self.model()
            source=model.mapToSource(index) if hasattr(model,'mapToSource') else index
            owner=source.model()
            if hasattr(owner,'_cols'):
                col=owner._cols[source.column()]
                if not owner.flags(source)&Qt.ItemIsEditable:return False
                if col.editor=='yaml':
                    view=self.parentWidget()
                    while view is not None and not hasattr(view,'_open_yaml_dialog'):view=view.parentWidget()
                    if view is not None:
                        QTimer.singleShot(0,lambda:view._open_yaml_dialog(source.row(),source.column()))
                    return False
        if trigger is None:return super().edit(index)
        return super().edit(index,trigger,event)

    def _copy_selection_to_clipboard(self) -> None:
        sel = self.selectionModel()
        if sel is None:
            return
        indexes = sorted(sel.selectedIndexes(), key=lambda i: (i.row(), i.column()))
        if not indexes:
            return
        rows = sorted({i.row() for i in indexes})
        cols = sorted({i.column() for i in indexes})
        lookup = {(i.row(), i.column()): i for i in indexes}
        lines = []
        for r in rows:
            vals = []
            for c in cols:
                idx = lookup.get((r, c))
                if idx is None:
                    vals.append("")
                else:
                    value = idx.data(Qt.EditRole)
                    vals.append("" if value is None else str(value))
            lines.append("\t".join(vals))
        QApplication.clipboard().setText("\n".join(lines))

    def mousePressEvent(self, event):
        # Opening the Datasheet context menu must never replace the existing
        # multi-cell selection or current row. The customContextMenuRequested
        # event is delivered separately, so consume only the selection-producing
        # mouse press here.
        if event.button() == Qt.MouseButton.RightButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            event.accept()
            return
        # The base class consumes Alt+click locking before Qt selection/editing.
        if (event.button() == Qt.MouseButton.LeftButton
                and bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)):
            super().mousePressEvent(event)
            return
        super().mousePressEvent(event)
    def mouseReleaseEvent(self,event):
        super().mouseReleaseEvent(event)
        self._inline_trigger='mouse_click'
        if (event.button() == Qt.MouseButton.LeftButton and not getattr(self,'_selection_dragged',False)
                and not event.modifiers() & (Qt.ControlModifier|Qt.ShiftModifier|Qt.AltModifier)):
            idx = self.indexAt(event.pos())
            if idx.isValid():
                if (self.currentIndex() == idx and
                        not self.isPersistentEditorOpen(idx) and
                        self.state() != QTableView.State.EditingState):
                    # ED_YAML columns open the anchored collection editor.
                    proxy     = self.model()
                    src_idx   = proxy.mapToSource(idx) if hasattr(proxy, "mapToSource") else idx
                    src_model = proxy.sourceModel() if hasattr(proxy, "sourceModel") else proxy
                    if (hasattr(src_model, "_cols") and
                            src_idx.column() < len(src_model._cols)):
                        col_def = src_model._cols[src_idx.column()]
                        if col_def.editor == "yaml":
                            parent_view = self.parent()
                            if hasattr(parent_view, "_open_yaml_dialog"):
                                parent_view._open_yaml_dialog(src_idx.row(), src_idx.column())
                                return
                        if col_def.key.startswith("_armor.") and col_def.typ is str and not col_def.key.startswith("_armor._"):
                            view = self.parentWidget()
                            while view is not None and not hasattr(view, "_edit_linked_armor"):
                                view = view.parentWidget()
                            if view is not None:
                                view._edit_linked_armor(src_idx.row(), col_def.key[7:])
                            return
                        # Read-only synthetic columns — no editor.
                        # _comment.* remains editable; these leading-underscore
                        # data columns are display-only/editor metadata.
                        if (col_def.key in ("_source_file", "_row_num") or
                                (col_def.key.startswith("_") and
                                 not col_def.key.startswith("_comment."))):
                            return
                    self.edit(idx)


# ── Main view ─────────────────────────────────────────────────────────────────

class _MenuStateButton(QToolButton):
    """A menu displays its selected mode; opening it cannot toggle that mode."""
    def nextCheckState(self):
        pass


class UnitsView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._loaded_files  = []
        self._units_index   = {}
        self._cosmetics_index = None
        self._file_checks:  list[tuple[QAction, str]] = []
        self._file_filter_toolbar_actions: list[QAction] = []
        self._rows:         list[dict]   = []
        self._columns:      list[Column] = []
        self._model         = RowTableModel([], columns=[])
        self._ref_model:    RowTableModel | None = None
        self._proxy:        UnitsFilterProxy | None = None
        self._project_root: Path | None = None
        self._mod_chain:    list = []
        self._settings:     dict = {}
        self._mod_loaded:   bool = False
        self._apply_target_path: str = ""
        self._source_target_file_info_cache: list[dict] | None = None
        self._source_target_file_info_by_path: dict[str, dict] = {}
        self._source_target_picker_context_cells: list[tuple[int, str]] = []
        self._source_target_picker_mod_ids: set[str] = set()
        self._source_target_include_units: bool = True
        self._source_target_include_without_units: bool = False
        self._source_target_mod_buttons: dict[str, QToolButton] = {}
        self._source_target_filters_initialized: bool = False
        self._auto_assigning_source_targets: bool = False
        self._source_locations_show_all_edits: bool = False
        self._source_locations_full_dirty: bool = True
        self._source_locations_dirty_rows: set[int] = set()
        self._source_location_roots: dict[int, QTreeWidgetItem] = {}
        self._source_location_empty_item: QTreeWidgetItem | None = None
        self._source_target_picker_context_description: str = ""
        self._source_target_picker_local_scope: bool = False
        self._last_source_location_directory: str = ""
        self._source_preview_path: str = ""
        self._source_preview_placement: dict | None = None
        self._source_blank_row_preferences: dict[tuple[int, str, str], bool] = {}
        self._source_location_initial_states: dict[tuple[int, str], dict] = {}
        self._source_apply_context: str = "explorer"
        self._source_workspace_font_size: int = 9
        self._source_mod_colors: dict[str, QColor] = {}
        self._source_placement_profile_cache: dict | None = None
        self._source_locations_maximized: bool = False
        self._source_locations_restore_sizes: list[int] = []
        self._batch_selection_state: dict | None = None
        self._batch_edit_in_progress: bool = False
        self._batch_changed_rows: set[int] = set()
        self._batch_changed_keys: set[str] = set()
        self._processing_model_dependencies: bool = False
        self._sort_order_stale: bool = False
        self._side_panel_mode: str = "yaml"
        self._preferred_language: str = ""
        # Exact source rows locked for this application session.  The set is
        # shared by the datasheet and comparison proxies and is never persisted.
        self._locked_source_rows: set[int] = set()

        # Undo stack — shared across cell edits and YAML panel applies
        self._undo_stack = QUndoStack(self)
        self._undo_stack.setUndoLimit(200)
        self._changes_preview_dialog: QDialog | None = None
        self._preview_change_forced_row: int = -1
        self._preview_change_revealed_columns: set[int] = set()
        self._discard_history_applying: bool = False
        self._discard_history_changed_rows: set[int] = set()
        self._discard_history_changed_keys: set[str] = set()

        # Autosave timer
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(5 * 60 * 1000)
        self._autosave_timer.timeout.connect(self._autosave)

        # Filter debounce timer
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(300)
        self._filter_timer.timeout.connect(self._apply_filter)

        # Selection-driven Visuals updates are deferred and deduplicated. Closed
        # Visuals panels remember the pending row without doing image/layout work.
        self._cosmetics_refresh_timer = QTimer(self)
        self._cosmetics_refresh_timer.setSingleShot(True)
        # v94: retain rapid-keyboard-navigation coalescing without imposing the
        # old 60 ms minimum wait on every ordinary unit selection.
        self._cosmetics_refresh_timer.setInterval(15)
        self._cosmetics_refresh_timer.timeout.connect(self._flush_cosmetics_refresh)
        self._pending_cosmetics_row = -1
        self._pending_cosmetics_force = False
        self._last_cosmetics_source_row = -1

        # YAML/AlienRaces rendering is deferred to the next event-loop turn.
        # This collapses rapid selection changes into one render while remaining
        # effectively immediate for a normal click.
        self._detail_refresh_timer = QTimer(self)
        self._detail_refresh_timer.setSingleShot(True)
        self._detail_refresh_timer.setInterval(0)
        self._detail_refresh_timer.timeout.connect(self._flush_detail_refresh)
        self._pending_detail_source_row = -1
        self._detail_render_cache: OrderedDict[tuple, dict] = OrderedDict()
        self._spawn_location_index: dict[str, list[dict]] | None = None
        self._spawn_item_entries_cache: list[dict] | None = None
        self._item_spawn_source_index: dict[str, list[dict]] | None = None
        self._unit_spawn_source_index: dict[str, list[dict]] | None = None
        self._spawner_item_unit_usage_index: dict[str, list[dict]] | None = None
        self._terrain_civilian_source_index: dict[str, list[dict]] | None = None
        self._deployment_civilian_source_index: dict[str, list[dict]] | None = None
        self._deployment_custom_unit_source_index: dict[str, list[dict]] | None = None

        # Debounce settings writes while a header is being dragged/resized.
        self._settings_save_timer = QTimer(self)
        self._settings_save_timer.setSingleShot(True)
        self._settings_save_timer.setInterval(250)
        self._settings_save_timer.timeout.connect(self._save_settings)
        self._restoring_column_layout = False
        self._col_group_actions: dict[str, QAction] = {}
        self._ref_col_group_actions: dict[str, QAction] = {}
        self._col_individual_actions: dict[int, QAction] = {}
        self._ref_col_individual_actions: dict[int, QAction] = {}

        # ── Adaptive toolbar groups ──────────────────────────────────────────
        # Only frequent commands and search remain here. Other commands live
        # in the menu bar beside the Units tab.
        tb_file = toolbar_group(self)
        tb_edit = toolbar_group(self)
        tb_filter = toolbar_group(self)
        self._toolbar_groups = [tb_file, tb_edit, tb_filter]

        self._language_label = QLabel("Language:", self)
        self._language_label.setToolTip(
            "Language used for all resolved Language/*.yml and Language/*.yaml strings"
        )
        self._language_combo = QComboBox(self)
        self._language_combo.setMinimumWidth(72)
        self._language_combo.setMaximumWidth(120)
        self._language_combo.setEnabled(False)
        self._language_combo.setToolTip(
            "Language used by AlienRaces, Spawn locations, Visual Details, UFOpedia, and image names"
        )
        self._language_combo.currentTextChanged.connect(self._on_global_language_changed)
        self._language_label.hide()
        self._language_combo.hide()

        btn_load = QPushButton("Load Mod Folder")
        btn_load.clicked.connect(self.load_mod)
        btn_load.hide()

        self._btn_save = QPushButton("Save")
        self._btn_save.clicked.connect(self._save_units)
        self._btn_save.setEnabled(False)
        tb_file.addWidget(self._btn_save)

        self._btn_preview_changes = QPushButton("Preview Changes")
        self._btn_preview_changes.setEnabled(False)
        self._btn_preview_changes.setToolTip(
            "Review every pending field operation without starting a save.")
        self._btn_preview_changes.clicked.connect(self._show_changes_preview)
        self._btn_preview_changes.hide()

        self._source_target_btn = QToolButton(self)
        self._source_target_btn.setText("Source Locations [0]")
        self._source_target_btn.setCheckable(True)
        self._source_target_btn.setToolTip(
            "Open or close Source Locations. Normal edits retain their existing "
            "source; use this panel to insert, move, or resolve fields.")
        self._source_target_btn.clicked.connect(self._on_source_target_button_clicked)
        self._source_target_btn.setEnabled(False)
        self._source_target_btn.hide()

        self._btn_revert = QPushButton("Revert")
        self._btn_revert.clicked.connect(self._revert_changes)
        self._btn_revert.setEnabled(False)
        self._btn_revert.hide()

        self._btn_undo = QPushButton("Undo (0)")
        self._btn_undo.setEnabled(False)
        self._btn_undo.setToolTip("Undo  (Ctrl+Z)")
        self._btn_undo.clicked.connect(self._route_undo)
        tb_edit.addWidget(self._btn_undo)

        self._btn_redo = QPushButton("Redo (0)")
        self._btn_redo.setEnabled(False)
        self._btn_redo.setToolTip("Redo  (Ctrl+Y)")
        self._btn_redo.clicked.connect(self._route_redo)
        tb_edit.addWidget(self._btn_redo)

        self._undo_stack.indexChanged.connect(lambda _index: self._update_undo_redo_buttons())

        self._btn_discard_selected_main = QPushButton("Discard Selected")
        self._btn_discard_selected_main.setEnabled(False)
        self._btn_discard_selected_main.setToolTip(
            "Discard pending changes in the selected Datasheet cells. The discard can be undone.")
        self._btn_discard_selected_main.clicked.connect(
            self._discard_selected_datasheet_changes)
        self._btn_discard_selected_main.hide()

        self._btn_discard_all_main = QPushButton("Discard All")
        self._btn_discard_all_main.setEnabled(False)
        self._btn_discard_all_main.setToolTip(
            "Discard every pending change and source-placement operation. The discard can be undone.")
        self._btn_discard_all_main.clicked.connect(self._discard_all_changes)
        self._btn_discard_all_main.hide()

        self._update_undo_redo_buttons()

        btn_font_dec = QPushButton("A-")
        btn_font_inc = QPushButton("A+")
        btn_font_dec.clicked.connect(lambda: self._adjust_font_size(-1))
        btn_font_inc.clicked.connect(lambda: self._adjust_font_size(1))
        btn_font_dec.hide()
        btn_font_inc.hide()

        # Search box with inline clear button. Its low minimum width allows the
        # toolbar group itself to remain narrow when the window is minimized.
        search_container, self._search_box, self._search_clear_btn = search_control(
            self, self._on_filter_text_changed, _shortcut_text('focus_search'))
        tb_filter.addWidget(search_container)

        # Ctrl+F focuses the search box
        search_act = QAction(self)
        search_act.setShortcut(_shortcut_sequence("focus_search"))
        search_act.triggered.connect(lambda: (self._search_box.setFocus(),
                                               self._search_box.selectAll()))
        self.addAction(search_act)

        self._col_btn  = QToolButton(self)
        self._col_btn.setText("Columns")
        self._col_btn.setPopupMode(QToolButton.InstantPopup)
        self._col_btn.installEventFilter(self)
        self._col_menu = QMenu(self._col_btn)
        self._col_menu.installEventFilter(self)
        self._col_btn.setMenu(self._col_menu)
        self._col_btn.hide()

        checkable_toolbar_style = "QPushButton:checked,QToolButton:checked{background:#11111b; color:#f2f2f2; border:1px solid #585b70;}"
        self._btn_averages = _MenuStateButton(self)
        self._btn_averages.setText('Averages: Off')
        self._btn_averages.clicked.connect(lambda:self._set_averages_mode({'off':'simple','simple':'weighted','weighted':'off'}[self._averages_mode()]))
        from .context_controls import state_choices
        state_choices(self._btn_averages,[('Off','off'),('Simple average','simple'),('Weighted average','weighted')],self._averages_mode,self._set_averages_mode)
        self._btn_heatmap = _MenuStateButton(self)
        self._btn_heatmap.setText("Heatmap")
        self._btn_heatmap.setCheckable(True)
        self._btn_heatmap.clicked.connect(self._cycle_heatmap)
        self._heatmap_menu = QMenu(self._btn_heatmap)
        self._heatmap_menu.installEventFilter(self)
        self._heatmap_action_group = QActionGroup(self)
        self._heatmap_action_group.setExclusive(True)
        self._heatmap_actions: dict[str, QAction] = {}
        for mode, label in (
                ("off", "Off"),
                ("all", "All loaded rows"),
                ("visible", "Visible rows")):
            act = QAction(label, self._heatmap_menu)
            act.setCheckable(True)
            act.setData(mode)
            act.triggered.connect(lambda _checked=False, m=mode: self._on_heatmap_menu_selected(m))
            self._heatmap_action_group.addAction(act)
            self._heatmap_menu.addAction(act)
            self._heatmap_actions[mode] = act
        self._btn_heatmap.setMenu(None)
        self._btn_heatmap.hide()

        self._sort_refresh_btn = QPushButton("Refresh Rows", self)
        self._sort_refresh_btn.setEnabled(False)
        self._sort_refresh_btn.setToolTip(
            "Reapply the current sort after edits without changing the sort levels.")
        self._sort_refresh_btn.clicked.connect(self._refresh_sorted_rows)
        self._sort_refresh_btn.hide()

        self._sort_clear_btn = QPushButton("Clear Sort", self)
        self._sort_clear_btn.setEnabled(False)
        self._sort_clear_btn.setToolTip("Clear every active Datasheet sort level.")
        self._sort_clear_btn.clicked.connect(self._clear_sort)
        self._sort_clear_btn.hide()

        self._btn_panel = QPushButton("YAML", self)
        self._btn_panel.setCheckable(True)
        self._btn_panel.setChecked(False)
        self._btn_panel.setStyleSheet(checkable_toolbar_style)
        self._btn_panel.setToolTip("Show or hide the YAML/details side panel")
        self._btn_panel.clicked.connect(self._on_yaml_panel_button_clicked)
        self._btn_panel.hide()

        self._btn_compare = QPushButton("Compare ▼")
        self._btn_compare.setCheckable(True)
        self._btn_compare.setChecked(False)
        self._btn_compare.setStyleSheet(checkable_toolbar_style)
        self._btn_compare.clicked.connect(self._on_compare_btn_clicked)
        self._btn_compare.hide()

        self._btn_cosmetics = QPushButton("Visuals ▼")
        self._btn_cosmetics.setCheckable(True)
        self._btn_cosmetics.setChecked(False)
        self._btn_cosmetics.setStyleSheet(checkable_toolbar_style)
        self._btn_cosmetics.clicked.connect(self._on_cosmetics_btn_clicked)
        self._btn_cosmetics.hide()

        self._btn_cosmetics_log = QPushButton("Visual Log")
        self._btn_cosmetics_log.setToolTip("Export a versioned full TSV log plus a summary TSV for all loaded units")
        self._btn_cosmetics_log.setEnabled(False)
        self._btn_cosmetics_log.clicked.connect(self._export_cosmetics_log)
        self._btn_cosmetics_log.hide()

        self._btn_cosmetics_debug = QPushButton("Visual Debug")
        self._btn_cosmetics_debug.setToolTip("Export a versioned selected-row debug TSV with preview slots and resolver events")
        self._btn_cosmetics_debug.setEnabled(False)
        self._btn_cosmetics_debug.clicked.connect(self._export_selected_cosmetics_debug)
        self._btn_cosmetics_debug.hide()

        self._btn_hotkeys = QPushButton("Hotkeys")
        self._btn_hotkeys.setToolTip("Show keyboard shortcuts")
        self._btn_hotkeys.clicked.connect(self._show_hotkeys_dialog)
        self._btn_hotkeys.hide()

        self._build_command_menus(btn_load, btn_font_dec, btn_font_inc)

        # Keyboard shortcuts
        undo_act = QAction(self)
        undo_act.setShortcut(_shortcut_sequence("undo"))
        undo_act.triggered.connect(self._route_undo)
        self.addAction(undo_act)

        redo_act = QAction(self)
        redo_act.setShortcut(_shortcut_sequence("redo"))
        redo_act.triggered.connect(self._route_redo)
        self.addAction(redo_act)

        clear_selection_act = QAction(self)
        clear_selection_act.setShortcut(_shortcut_sequence("clear_selection"))
        clear_selection_act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        clear_selection_act.triggered.connect(self._clear_focused_panel_selection)
        self.addAction(clear_selection_act)

        lock_visible_act = QAction(self)
        lock_visible_act.setShortcut(_shortcut_sequence("lock_visible"))
        lock_visible_act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        lock_visible_act.triggered.connect(self._toggle_context_visible_row_locks)
        self.addAction(lock_visible_act)

        navigate_up_act = QAction(self)
        navigate_up_act.setShortcut(_shortcut_sequence("unit_up"))
        navigate_up_act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        navigate_up_act.triggered.connect(lambda: self._navigate_active_unit_selection(-1))
        self.addAction(navigate_up_act)

        navigate_down_act = QAction(self)
        navigate_down_act.setShortcut(_shortcut_sequence("unit_down"))
        navigate_down_act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        navigate_down_act.triggered.connect(lambda: self._navigate_active_unit_selection(1))
        self.addAction(navigate_down_act)

        previous_dirty_act = QAction(self)
        previous_dirty_act.setShortcut(_shortcut_sequence("previous_dirty"))
        previous_dirty_act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        previous_dirty_act.triggered.connect(lambda: self._navigate_dirty_change(-1))
        self.addAction(previous_dirty_act)

        next_dirty_act = QAction(self)
        next_dirty_act.setShortcut(_shortcut_sequence("next_dirty"))
        next_dirty_act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        next_dirty_act.triggered.connect(lambda: self._navigate_dirty_change(1))
        self.addAction(next_dirty_act)

        add_source_locations_act = QAction(self)
        add_source_locations_act.setShortcut(_shortcut_sequence("add_source_locations"))
        add_source_locations_act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        add_source_locations_act.triggered.connect(self._hotkey_add_to_source_locations)
        self.addAction(add_source_locations_act)

        change_source_location_act = QAction(self)
        change_source_location_act.setShortcut(_shortcut_sequence("change_source_location"))
        change_source_location_act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        change_source_location_act.triggered.connect(self._hotkey_change_source_location)
        self.addAction(change_source_location_act)

        # ── Table ─────────────────────────────────────────────────────────────
        self.table = UnitsTableView(self._undo_stack, self)
        self.table.setMinimumWidth(0)
        self.table.setModel(self._model)
        self.table.setSortingEnabled(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.setSelectionBehavior(QTableView.SelectItems)
        self.table.set_lock_shortcut_handlers(
            lambda proxy_row, extend: self._handle_alt_row_lock(self.table, proxy_row, extend),
            lambda: self._locked_source_rows,
        )
        self.table.set_row_navigation_handler(
            lambda delta: self._navigate_unit_selection(self.table, delta)
        )
        # NoEditTriggers — editing is handled entirely by UnitsTableView.mousePressEvent
        self.table.setEditTriggers(QTableView.EditTrigger.AnyKeyPressed | QTableView.EditTrigger.EditKeyPressed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(
            self._show_datasheet_source_location_menu)

        self._delegate      = RowHighlightDelegate(self.table)
        self._delegate.set_undo_stack(self._undo_stack)
        self._spin_delegate = NoSpinDelegate(self.table)
        self._spin_delegate.set_undo_stack(self._undo_stack)
        self.table.setItemDelegate(self._delegate)

        h = _ColumnHeaderView(
            Qt.Orientation.Horizontal, self.table,
            on_alt_click=lambda column: self._hide_column_from_header(
                self.table, column, save=True))
        self.table.setHorizontalHeader(h)
        configure_datasheet(self.table)
        h.sectionClicked.connect(self._on_header_clicked)
        h.sectionResized.connect(self._sync_resize_selected_columns)
        h.sectionMoved.connect(lambda *_: self._sync_footer_column_geometry(self.table, getattr(self, "summary_table", None)))

        # Heatmap footer: compact synthetic average rows pinned outside the
        # scrolling datasheet.  It shares column widths/visibility and
        # horizontal scroll position with the main table.
        self.summary_table = _PinnedSummaryView(self.table, self)
        self.summary_table.setMinimumWidth(0)
        self.summary_table.setSortingEnabled(False)
        self.summary_table.setAlternatingRowColors(False)
        self.summary_table.setSelectionMode(QTableView.ExtendedSelection)
        self.summary_table.setSelectionBehavior(QTableView.SelectItems)
        self.summary_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.summary_table.horizontalHeader().setVisible(False)
        self.summary_table.verticalHeader().setVisible(False)
        self.summary_table.verticalHeader().setDefaultSectionSize(10)
        self.summary_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.summary_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.summary_table.setFrameShape(self.table.frameShape())
        self.summary_table.setShowGrid(False)
        self.summary_table.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Fixed)
        self.summary_table.setViewportMargins(0, 0, 0, 0)
        self.summary_table.setContentsMargins(0, 0, 0, 0)
        self.summary_table.setMinimumHeight(0)
        self.summary_table.setFixedHeight(0)
        self.summary_table.setVisible(False)

        self._table_hscroll = QScrollBar(Qt.Orientation.Horizontal, self)
        self._table_hscroll.setVisible(False)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._syncing_horizontal_scroll = False
        self.table.horizontalScrollBar().rangeChanged.connect(self._sync_shared_hscroll_range)
        self.table.horizontalScrollBar().valueChanged.connect(self._sync_shared_hscroll_from_table)
        self._table_hscroll.valueChanged.connect(self._sync_shared_hscroll_to_tables)

        table_container = QWidget(self)
        table_container.setMinimumWidth(0)
        table_lay = QVBoxLayout(table_container)
        table_lay.setContentsMargins(0, 0, 0, 0)
        # Keep a small explicit gap between the pinned footer and the custom
        # horizontal scrollbar.  Some Qt/platform themes paint scrollbars with
        # an overhanging groove that can otherwise cover the footer text.
        table_lay.setSpacing(1)
        table_lay.addWidget(self.table, 1)
        table_lay.addWidget(self.summary_table, 0)
        table_lay.addWidget(self._table_hscroll, 0)
        self._table_container = table_container

        # ── Detail pane (single panel — refNode keys coloured inline) ──────────
        from .yaml_text import YamlText,install_wrap_button
        self._detail_pane = YamlText(self)
        from .yaml_panel import configure_yaml_text
        configure_yaml_text(self._detail_pane)
        self._detail_pane.setMinimumWidth(0)
        self._detail_pane.setReadOnly(True)
        self._detail_pane.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self._detail_pane.viewport().setMouseTracking(True)
        self._detail_pane.viewport().installEventFilter(self)
        self._detail_pane.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._detail_pane.customContextMenuRequested.connect(self._show_detail_source_target_menu)
        self._detail_pane.setPlaceholderText("Select a row to view composite YAML")

        self._source_legend = QLabel(self)
        self._source_legend.setWordWrap(True)
        self._source_legend.setTextFormat(Qt.RichText)
        self._source_legend.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._source_legend.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._source_legend.setMinimumSize(0, 0)
        self._source_legend.setStyleSheet("padding:2px; background:#1e1e2e; color:#cdd6f4;")
        self._source_legend.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
            | Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._source_legend.setOpenExternalLinks(False)
        self._source_legend.setToolTip(
            "Click a highlighted source file to open it; if unavailable, its folder is opened."
        )
        self._source_legend.linkActivated.connect(open_legend_source_link)
        from .source_navigation import legend_context
        legend_context(self._source_legend)
        self._set_source_legend("")

        self._panel_show_all = True  # compatibility only; Unit always shows all supported keys
        self._panel_toggle_btn = QPushButton("Unit")
        self._panel_toggle_btn.setCheckable(True)
        self._panel_toggle_btn.setChecked(True)
        self._panel_toggle_btn.clicked.connect(lambda: self._select_detail_mode("yaml"))
        self._panel_alienraces_btn = QPushButton("Armor")
        self._panel_alienraces_btn.setCheckable(True)
        self._panel_alienraces_btn.clicked.connect(lambda: self._select_detail_mode("armor"))
        self._panel_spawn_btn = QPushButton("Spawn locations")
        self._panel_spawn_btn.setCheckable(True)
        self._panel_spawn_btn.clicked.connect(lambda: self._select_detail_mode("spawnloc"))
        self._detail_mode_buttons = (
            self._panel_toggle_btn, self._panel_alienraces_btn, self._panel_spawn_btn
        )
        for button in self._detail_mode_buttons:
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setStyleSheet(checkable_toolbar_style)

        # ── Reference pane (comparison, read-only) ────────────────────────────
        self._ref_file_checks: list[tuple[QAction, str]] = []
        self._ref_proxy: UnitsFilterProxy | None = None

        # Reference pane toolbar
        ref_tb = QWidget(self)
        ref_tb_lay = QHBoxLayout(ref_tb)
        ref_tb_lay.setContentsMargins(2, 2, 2, 2)
        ref_tb_lay.setSpacing(6)

        ref_tb_lay.addWidget(QLabel("Reference:", ref_tb))

        self._ref_search_box = QLineEdit(ref_tb)
        self._ref_search_box.setPlaceholderText("Filter… (regex)")
        self._ref_search_box.setMaximumWidth(220)
        self._ref_search_box.textChanged.connect(self._on_ref_filter_changed)
        ref_tb_lay.addWidget(self._ref_search_box)

        self._ref_col_btn  = QToolButton(ref_tb)
        self._ref_col_btn.setText("Columns")
        self._ref_col_btn.setPopupMode(QToolButton.InstantPopup)
        self._ref_col_btn.installEventFilter(self)
        self._ref_col_menu = QMenu(self._ref_col_btn)
        self._ref_col_menu.installEventFilter(self)
        self._ref_col_btn.setMenu(self._ref_col_menu)
        # NOTE: no clicked.connect — InstantPopup handles natively
        ref_tb_lay.addWidget(self._ref_col_btn)

        ref_spacer = QWidget(ref_tb)
        ref_spacer.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Preferred)
        ref_tb_lay.addWidget(ref_spacer)

        # Reference file filter bar
        self._ref_files_bar_w = QWidget(self)
        self._ref_files_bar   = QHBoxLayout(self._ref_files_bar_w)
        self._ref_files_bar.setContentsMargins(0, 0, 0, 0)
        self._ref_files_bar.setSpacing(8)

        # Reference table — read-only, plain QTableView (no undo needed)
        self.ref_table = _ScrollTableView(self)
        self.ref_table.setMinimumWidth(0)
        self.ref_table.setSortingEnabled(True)
        self.ref_table.setAlternatingRowColors(True)
        self.ref_table.setSelectionMode(QTableView.ExtendedSelection)
        self.ref_table.setSelectionBehavior(QTableView.SelectRows)
        self.ref_table.set_lock_shortcut_handlers(
            lambda proxy_row, extend: self._handle_alt_row_lock(self.ref_table, proxy_row, extend),
            lambda: self._locked_source_rows,
        )
        self.ref_table.set_row_navigation_handler(
            lambda delta: self._navigate_unit_selection(self.ref_table, delta)
        )
        self.ref_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)

        self._ref_delegate = RowHighlightDelegate(self.ref_table)
        self.ref_table.setItemDelegate(self._ref_delegate)

        # Reference pane highlight palette — same blue as primary table
        ref_pal = self.ref_table.palette()
        ref_pal.setBrush(ref_pal.ColorRole.Highlight,       QBrush(QColor(200, 220, 255)))
        ref_pal.setBrush(ref_pal.ColorRole.HighlightedText, QBrush(QColor(0, 0, 0)))
        self.ref_table.setPalette(ref_pal)

        ref_h = _ColumnHeaderView(
            Qt.Orientation.Horizontal, self.ref_table,
            on_alt_click=lambda column: self._hide_column_from_header(
                self.ref_table, column, save=False))
        self.ref_table.setHorizontalHeader(ref_h)
        ref_h.setSectionsClickable(True)
        ref_h.setSectionResizeMode(QHeaderView.Interactive)
        ref_h.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        ref_h.setSortIndicatorShown(True)
        ref_h.setSectionsMovable(True)
        ref_h.sectionResized.connect(self._on_ref_column_resized)
        ref_h.sectionMoved.connect(lambda *_: self._sync_footer_column_geometry(self.ref_table, getattr(self, "ref_summary_table", None)))

        ref_v = self.ref_table.verticalHeader()
        ref_v.setDefaultAlignment(Qt.AlignRight | Qt.AlignVCenter)
        ref_v.setDefaultSectionSize(12)
        ref_v.setVisible(False)

        self.ref_summary_table = _PinnedSummaryView(self.ref_table, self)
        self.ref_summary_table.setMinimumWidth(0)
        self.ref_summary_table.setSortingEnabled(False)
        self.ref_summary_table.setAlternatingRowColors(False)
        self.ref_summary_table.setSelectionMode(QTableView.ExtendedSelection)
        self.ref_summary_table.setSelectionBehavior(QTableView.SelectItems)
        self.ref_summary_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.ref_summary_table.horizontalHeader().setVisible(False)
        self.ref_summary_table.verticalHeader().setVisible(False)
        self.ref_summary_table.verticalHeader().setDefaultSectionSize(10)
        self.ref_summary_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.ref_summary_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.ref_summary_table.setFrameShape(self.ref_table.frameShape())
        self.ref_summary_table.setShowGrid(False)
        self.ref_summary_table.setSizePolicy(QSizePolicy.Policy.Expanding,
                                             QSizePolicy.Policy.Fixed)
        self.ref_summary_table.setViewportMargins(0, 0, 0, 0)
        self.ref_summary_table.setContentsMargins(0, 0, 0, 0)
        self.ref_summary_table.setMinimumHeight(0)
        self.ref_summary_table.setFixedHeight(0)
        self.ref_summary_table.setVisible(False)

        self._ref_table_hscroll = QScrollBar(Qt.Orientation.Horizontal, self)
        self._ref_table_hscroll.setVisible(False)
        self.ref_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._syncing_ref_horizontal_scroll = False
        self.ref_table.horizontalScrollBar().rangeChanged.connect(self._sync_ref_hscroll_range)
        self.ref_table.horizontalScrollBar().valueChanged.connect(self._sync_ref_hscroll_from_table)
        self._ref_table_hscroll.valueChanged.connect(self._sync_ref_hscroll_to_tables)

        # Reference filter debounce timer
        self._ref_filter_timer = QTimer(self)
        self._ref_filter_timer.setSingleShot(True)
        self._ref_filter_timer.setInterval(300)
        self._ref_filter_timer.timeout.connect(self._apply_ref_filter)

        # Container for reference pane
        ref_container = QWidget(self)
        ref_lay = QVBoxLayout(ref_container)
        ref_lay.setContentsMargins(0, 0, 0, 0)
        ref_lay.setSpacing(1)
        ref_lay.addWidget(ref_tb)
        ref_lay.addWidget(self._ref_files_bar_w)
        ref_lay.addWidget(self.ref_table, 1)
        ref_lay.addWidget(self.ref_summary_table, 0)
        ref_lay.addWidget(self._ref_table_hscroll, 0)

        # Lower panel stack: comparison table or selected-unit cosmetics.
        from .unit_visual_modes import UnitVisualModes
        self._cosmetics_panel = UnitVisualModes(self)

        self._cosmetics_panel.codexTextSideChanged.connect(
            self._on_codex_text_side_changed
        )
        self._lower_panel_stack = QStackedWidget(self)
        self._lower_panel_stack.addWidget(ref_container)
        self._lower_panel_stack.addWidget(self._cosmetics_panel)
        self._lower_panel_stack.setMinimumWidth(0)
        self._lower_panel_stack.setMinimumHeight(0)
        self._lower_panel_stack.setSizePolicy(QSizePolicy.Policy.Ignored,
                                              QSizePolicy.Policy.Ignored)
        ref_container.setMinimumWidth(0)
        ref_container.setMinimumHeight(0)
        self._cosmetics_panel.setMinimumWidth(0)
        self._cosmetics_panel.setMinimumHeight(0)
        self._lower_panel_mode = ""

        detail_container = QWidget(self)
        detail_container.setMinimumWidth(0)
        detail_container.setSizePolicy(QSizePolicy.Policy.Ignored,
                                       QSizePolicy.Policy.Preferred)
        dl = QVBoxLayout(detail_container)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(2)

        detail_controls = QWidget(detail_container)
        from .yaml_defaults import YamlToolbar
        detail_controls_lay = YamlToolbar(detail_controls)
        detail_controls_lay.setContentsMargins(0, 0, 0, 0)
        detail_controls_lay.setSpacing(2)
        detail_controls_lay.addWidget(self._panel_toggle_btn, 1)
        detail_controls_lay.addWidget(self._panel_alienraces_btn, 1)
        detail_controls_lay.addWidget(self._panel_spawn_btn, 1)
        self._detail_font_dec_btn = QPushButton("−", detail_controls)
        self._detail_font_inc_btn = QPushButton("+", detail_controls)
        for button in (self._detail_font_dec_btn, self._detail_font_inc_btn):
            button.setFixedWidth(28)
        self._detail_font_dec_btn.setToolTip(
            "Decrease the shared YAML / AlienRaces panel font size.")
        self._detail_font_inc_btn.setToolTip(
            "Increase the shared YAML / AlienRaces panel font size.")
        self._detail_font_dec_btn.clicked.connect(
            lambda: self._adjust_detail_font_size(-1))
        self._detail_font_inc_btn.clicked.connect(
            lambda: self._adjust_detail_font_size(1))
        detail_controls_lay.addWidget(self._detail_font_dec_btn)
        detail_controls_lay.addWidget(self._detail_font_inc_btn)
        from .text_controls import fold_button
        fold_button(self._detail_pane,detail_controls_lay)
        from .yaml_defaults import install
        install(self._detail_pane,detail_controls_lay,self,self._refresh_yaml_defaults)
        self._detail_wrap_btn=install_wrap_button(self._detail_pane,detail_controls_lay,self)

        dl.addWidget(detail_controls)
        dl.addWidget(self._detail_pane, 1)
        dl.addWidget(self._source_legend, 0)
        from .yaml_defaults import status_label
        self._default_legend=status_label(detail_container);dl.addWidget(self._default_legend,0)

        # ── Horizontal splitter: table area | YAML panel ─────────────────────
        # _vert_splitter holds only the data table (top) and reference/compare
        # pane (bottom).  detail_container sits beside it at full height so
        # opening the compare pane never compresses the YAML panel.
        self._vert_splitter = QSplitter(Qt.Orientation.Vertical)
        self._vert_splitter.setMinimumWidth(0)
        self._vert_splitter.addWidget(self._table_container)
        self._vert_splitter.addWidget(self._lower_panel_stack)
        self._vert_splitter.setStretchFactor(0, 1)
        self._vert_splitter.setStretchFactor(1, 1)
        self._vert_splitter.setCollapsible(0, False)
        self._vert_splitter.setCollapsible(1, True)
        self._lower_panel_stack.setVisible(False)
        # Start with reference/visual pane closed; hiding the widget avoids
        # the splitter-handle snap-to-close behaviour during manual resizing.
        self._vert_splitter.setSizes([1, 0])

        # Outer horizontal splitter: left = table+compare, right = YAML panel
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setMinimumWidth(0)
        self._splitter.setHandleWidth(4)
        self._splitter.addWidget(self._vert_splitter)
        self._splitter.addWidget(detail_container)
        self._splitter.setStretchFactor(0, 3)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([1000, 0])
        self._splitter.setCollapsible(0, False)
        self._splitter.setCollapsible(1, True)
        self._splitter.splitterMoved.connect(self._on_detail_splitter_moved)

        self._toolbar_container = QWidget(self)
        self._toolbar_container.setMinimumWidth(0)
        self._toolbar_container.setSizePolicy(QSizePolicy.Policy.Expanding,
                                              QSizePolicy.Policy.Preferred)
        self._toolbar_flow = _FlowLayout(self._toolbar_container,
                                         margin=0, h_spacing=1, v_spacing=0)
        for toolbar in self._toolbar_groups:
            self._toolbar_flow.addWidget(toolbar)

        # Source Locations is the single persistent source-management workspace.
        # The old modal explorer is merged here so field, file and placement
        # navigation share the cached source registry. Source Locations itself
        # no longer owns an undo/redo history.
        self._source_target_drawer = QFrame(self)
        self._source_target_drawer.setObjectName("sourceLocationsFrame")
        self._source_target_drawer.setFrameShape(QFrame.Shape.StyledPanel)
        self._source_target_drawer.setStyleSheet(
            "QFrame#sourceLocationsFrame{border-top:2px solid #666873;}")
        self._source_target_drawer.setVisible(False)
        drawer_layout = QVBoxLayout(self._source_target_drawer)
        drawer_layout.setContentsMargins(4, 3, 4, 3)
        drawer_layout.setSpacing(3)

        source_controls = QHBoxLayout()
        source_controls.setContentsMargins(0, 0, 0, 0)
        source_controls.setSpacing(4)

        self._source_locations_show_all_btn = QToolButton(self._source_target_drawer)
        self._source_locations_show_all_btn.setText("Show all edits [0]")
        self._source_locations_show_all_btn.setCheckable(True)
        self._source_locations_show_all_btn.setChecked(False)
        self._source_locations_show_all_btn.setToolTip(
            "Also show ordinary value edits that remain in their existing source file.")
        self._source_locations_show_all_btn.toggled.connect(
            self._set_source_locations_show_all_edits)
        source_controls.addWidget(self._source_locations_show_all_btn, 0)

        self._source_locations_options_btn = QToolButton(self._source_target_drawer)
        self._source_locations_options_btn.setText("Options ▾")
        self._source_locations_options_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        options_menu = QMenu(self._source_locations_options_btn)
        options_menu.setToolTipsVisible(True)
        self._source_locations_remove_btn = options_menu.addAction("Remove selected")
        self._source_locations_remove_btn.setEnabled(False)
        self._source_locations_remove_btn.setToolTip(
            "Remove selected pinned fields that were added with Add to Source Locations. "
            "Actual edits and source moves are not discarded.")
        self._source_locations_remove_btn.triggered.connect(
            self._remove_selected_source_location_pins)
        clear_selection = options_menu.addAction("Clear selection")
        clear_selection.setToolTip(
            "Clear the active Source Locations row without changing any edit.")
        clear_selection.triggered.connect(self._clear_source_locations_selection)
        options_menu.addSeparator()
        clear_selected = options_menu.addAction("Clear target for selected edits")
        clear_selected.triggered.connect(self._clear_selected_source_targets)
        self._source_locations_options_btn.setMenu(options_menu)
        source_controls.addWidget(self._source_locations_options_btn, 0)

        self._source_target_filters_btn = QToolButton(self._source_target_drawer)
        self._source_target_filters_btn.setText("Filters")
        self._source_target_filters_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        self._source_target_filters_menu = QMenu(self._source_target_filters_btn)
        self._source_target_filters_menu.setToolTipsVisible(True)
        self._source_target_filters_menu.aboutToShow.connect(
            self._rebuild_source_target_filter_buttons)
        self._source_target_filters_btn.setMenu(self._source_target_filters_menu)
        self._source_target_filters_btn.setToolTip(
            "Choose loaded mods and whether files with or without units: are shown.")
        source_controls.addWidget(self._source_target_filters_btn, 0)

        self._source_locations_apply_btn = QToolButton(self._source_target_drawer)
        self._source_locations_apply_btn.setText("Apply changes")
        self._source_locations_apply_btn.setEnabled(False)
        self._source_locations_apply_btn.setToolTip(
            "Apply the selected source file or placement candidate.")
        self._source_locations_apply_btn.clicked.connect(
            self._apply_source_locations_candidate)
        source_controls.addWidget(self._source_locations_apply_btn, 0)

        self._source_locations_reset_selected_btn = QToolButton(self._source_target_drawer)
        self._source_locations_reset_selected_btn.setText("Reset Selected")
        self._source_locations_reset_selected_btn.setEnabled(False)
        self._source_locations_reset_selected_btn.setToolTip(
            "Return selected rows to the source and placement state they had when they first entered Source Locations. Value edits are retained.")
        self._source_locations_reset_selected_btn.clicked.connect(
            self._reset_selected_source_locations)
        source_controls.addWidget(self._source_locations_reset_selected_btn, 0)

        self._source_locations_reset_all_btn = QToolButton(self._source_target_drawer)
        self._source_locations_reset_all_btn.setText("Reset All")
        self._source_locations_reset_all_btn.setEnabled(False)
        self._source_locations_reset_all_btn.setToolTip(
            "Return every Source Locations row to its initial source and placement state while retaining Datasheet value edits.")
        self._source_locations_reset_all_btn.clicked.connect(
            self._reset_all_source_locations)
        source_controls.addWidget(self._source_locations_reset_all_btn, 0)

        self._source_locations_discard_selected_btn = QToolButton(self._source_target_drawer)
        self._source_locations_discard_selected_btn.setText("Discard Selected")
        self._source_locations_discard_selected_btn.setEnabled(False)
        self._source_locations_discard_selected_btn.setToolTip(
            "Discard changes represented by the selected Source Locations rows. "
            "The discard can be undone from the main Undo button.")
        self._source_locations_discard_selected_btn.clicked.connect(
            self._discard_selected_source_location_changes)
        source_controls.addWidget(self._source_locations_discard_selected_btn, 0)

        self._source_locations_discard_all_btn = QToolButton(self._source_target_drawer)
        self._source_locations_discard_all_btn.setText("Discard All")
        self._source_locations_discard_all_btn.setEnabled(False)
        self._source_locations_discard_all_btn.setToolTip(
            "Discard every pending change and source-placement operation. "
            "The discard can be undone from the main Undo button.")
        self._source_locations_discard_all_btn.clicked.connect(self._discard_all_changes)
        source_controls.addWidget(self._source_locations_discard_all_btn, 0)

        self._source_workspace_font_dec = QToolButton(self._source_target_drawer)
        self._source_workspace_font_dec.setText("A−")
        self._source_workspace_font_dec.setToolTip(
            "Reduce source explorer and placement font size.")
        self._source_workspace_font_dec.clicked.connect(
            lambda: self._adjust_source_workspace_font(-1))
        source_controls.addWidget(self._source_workspace_font_dec, 0)
        self._source_workspace_font_inc = QToolButton(self._source_target_drawer)
        self._source_workspace_font_inc.setText("A+")
        self._source_workspace_font_inc.setToolTip(
            "Increase source explorer and placement font size.")
        self._source_workspace_font_inc.clicked.connect(
            lambda: self._adjust_source_workspace_font(1))
        source_controls.addWidget(self._source_workspace_font_inc, 0)
        source_controls.addStretch(1)

        self._source_target_drawer_close = QPushButton(
            "Close", self._source_target_drawer)
        self._source_target_drawer_close.clicked.connect(
            self._hide_source_target_drawer)
        source_controls.addWidget(self._source_target_drawer_close, 0)
        source_text = options_menu.addMenu("Text size")
        from .text_controls import font_choices
        font_choices(source_text,lambda:self._source_workspace_font_size,self._adjust_source_workspace_font,6,20)
        for button in (self._source_workspace_font_dec,self._source_workspace_font_inc):
            source_controls.removeWidget(button)
            button.hide()
        clear_selection.setText("Clear selection\t" + _shortcut_text("clear_selection"))
        drawer_layout.addLayout(source_controls)

        self._source_locations_workspace = QSplitter(
            Qt.Orientation.Horizontal, self._source_target_drawer)
        self._source_locations_workspace.setHandleWidth(4)

        # Left: integrated folder/file explorer. Filters and font controls live
        # in the Source Locations toolbar; only search remains above the tree.
        self._source_browser_frame = QFrame(self._source_locations_workspace)
        source_browser_layout = QVBoxLayout(self._source_browser_frame)
        source_browser_layout.setContentsMargins(0, 0, 0, 0)
        source_browser_layout.setSpacing(3)

        self._source_target_filename_search = QLineEdit(self._source_browser_frame)
        self._source_target_filename_search.setPlaceholderText(
            "Search visible path/filename…")
        self._source_target_filename_search.setClearButtonEnabled(True)
        self._source_target_filename_search.setToolTip(
            "Filter by the filename and folder path visible in the explorer. Hidden mod and Ruleset layers are not searched.")
        self._source_target_filename_search.textChanged.connect(
            self._refresh_source_target_picker_results)
        explorer_search_row = QHBoxLayout()
        explorer_search_row.setContentsMargins(0, 0, 0, 0)
        explorer_search_row.setSpacing(3)
        explorer_search_row.addWidget(self._source_target_filename_search, 1)
        source_browser_layout.addLayout(explorer_search_row)

        self._source_files_tree = _SourceFilesTree(self._source_browser_frame)
        self._source_files_tree.setStyleSheet(
            "QTreeWidget::item:selected{background:transparent;}"
            "QTreeWidget::item:selected:!active{background:transparent;}"
        )
        self._source_files_tree.fileHighlighted.connect(
            self._on_integrated_source_file_highlighted)
        self._source_files_tree.fileActivated.connect(
            self._on_integrated_source_file_activated)
        self._source_files_tree.paneFocused.connect(
            lambda: self._set_source_apply_context("explorer"))
        source_browser_layout.addWidget(self._source_files_tree, 1)

        # Centre: authoritative Source Locations operation table.
        self._pending_changes_tree = _SourceLocationsTree(
            self._source_locations_workspace)
        self._pending_changes_tree.setColumnCount(5)
        self._pending_changes_tree.setHeaderLabels(
            ["Unit", "Field", "Operation", "Location", "Entry Location"])
        target_header = self._pending_changes_tree.header()
        target_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        target_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        target_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        target_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        target_header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        target_header.setStretchLastSection(False)
        # v1.1.13: use the confirmed wider defaults for the first four columns.
        # Entry Location still consumes only positive surplus viewport width; manual
        # overflow remains available through the horizontal scrollbar.
        self._pending_changes_tree.setColumnWidth(0, 180)
        self._pending_changes_tree.setColumnWidth(1, 100)
        self._pending_changes_tree.setColumnWidth(2, 100)
        self._pending_changes_tree.setColumnWidth(3, 100)
        self._pending_changes_tree.setColumnWidth(4, 180)
        self._pending_changes_tree.set_entry_location_floor(180)
        self._pending_changes_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self._pending_changes_tree.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._pending_changes_tree.setTextElideMode(Qt.TextElideMode.ElideNone)
        self._pending_changes_tree.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self._pending_changes_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self._pending_changes_tree.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self._pending_changes_tree.setRootIsDecorated(False)
        self._pending_changes_tree.setItemsExpandable(False)
        self._pending_changes_tree.setAlternatingRowColors(False)
        self._pending_changes_tree.setMinimumHeight(120)
        self._pending_changes_tree.setItemDelegate(
            _SourceLocationsDelegate(self._pending_changes_tree))
        self._pending_changes_tree.setStyleSheet(
            "QTreeWidget{border:0;}"
            "QTreeWidget::item{border:0;border-bottom:1px solid rgba(120,120,120,55);padding:3px;}"
            "QTreeWidget::item:selected{background:#dce8f7;color:black;border:0;}"
            "QTreeWidget::item:focus{border:0;outline:none;}"
        )
        self._pending_changes_tree.itemSelectionChanged.connect(
            self._on_source_target_drawer_selection_changed)
        self._pending_changes_tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self._pending_changes_tree.customContextMenuRequested.connect(
            self._show_source_locations_row_menu)

        # Right: direct placement preview for the active field and highlighted file.
        self._source_placement_frame = QFrame(self._source_locations_workspace)
        placement_layout = QVBoxLayout(self._source_placement_frame)
        placement_layout.setContentsMargins(0, 0, 0, 0)
        placement_layout.setSpacing(3)
        placement_header = QHBoxLayout()
        placement_header.setContentsMargins(0, 0, 0, 0)
        placement_header.setSpacing(6)
        placement_label = QLabel("Placement", self._source_placement_frame)
        placement_header.addWidget(placement_label, 0)
        placement_header.addStretch(1)
        self._source_blank_row_above_entry = QCheckBox(
            "Blank row above entry", self._source_placement_frame)
        self._source_blank_row_above_entry.setVisible(False)
        self._source_blank_row_above_entry.setToolTip(
            "Insert at most one blank YAML row immediately above this new unit entry.")
        self._source_blank_row_above_entry.toggled.connect(
            self._on_source_blank_row_above_entry_toggled)
        placement_header.addWidget(self._source_blank_row_above_entry, 0)
        placement_layout.addLayout(placement_header)
        self._source_placement_tree = _SourcePlacementTree(
            self._source_placement_frame)
        self._source_placement_tree.setStyleSheet(
            "QTreeWidget::item:selected{background:transparent;}"
            "QTreeWidget::item:selected:!active{background:transparent;}"
        )
        self._source_placement_tree.placementHighlighted.connect(
            self._on_integrated_source_placement_highlighted)
        self._source_placement_tree.placementActivated.connect(
            self._on_integrated_source_placement_activated)
        self._source_placement_tree.paneFocused.connect(
            lambda: self._set_source_apply_context("placement"))
        placement_layout.addWidget(self._source_placement_tree, 1)
        self._source_placement_tree.clear_preview()

        self._source_locations_workspace.addWidget(self._source_browser_frame)
        self._source_locations_workspace.addWidget(self._pending_changes_tree)
        self._source_locations_workspace.addWidget(self._source_placement_frame)
        self._source_locations_workspace.setStretchFactor(0, 0)
        self._source_locations_workspace.setStretchFactor(1, 1)
        self._source_locations_workspace.setStretchFactor(2, 0)
        self._source_browser_frame.setMinimumWidth(80)
        self._source_placement_frame.setMinimumWidth(120)
        self._source_workspace_defaults_applied = False
        self._source_locations_workspace.setSizes([160, 760, 240])
        drawer_layout.addWidget(self._source_locations_workspace, 1)

        self._source_target_drawer_title = "Source Locations"
        self._pending_changes_display_cells: list[tuple[int, str]] = []
        self._apply_source_workspace_font()

        self._source_locations_refresh_timer = QTimer(self)
        self._source_locations_refresh_timer.setSingleShot(True)
        self._source_locations_refresh_timer.setInterval(0)
        self._source_locations_refresh_timer.timeout.connect(
            self._flush_source_locations_refresh)

        self._source_target_snapshot_timer = QTimer(self)
        self._source_target_snapshot_timer.setSingleShot(True)
        self._source_target_snapshot_timer.setInterval(150)
        self._source_target_snapshot_timer.timeout.connect(self._autosave)

        self._source_placement_changed_rows: set[int] = set()
        self._source_placement_refresh_timer = QTimer(self)
        self._source_placement_refresh_timer.setSingleShot(True)
        self._source_placement_refresh_timer.setInterval(120)
        self._source_placement_refresh_timer.timeout.connect(
            self._flush_integrated_source_placement_refresh)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._toolbar_container)
        # Source Locations belongs to the Datasheet stack rather than wrapping
        # the entire editor. This gives its toolbar a clear boundary and keeps
        # Comparison/Visuals below it while the YAML/source-information pane
        # remains independently available at the right.
        self._source_target_splitter = _SourceLocationsSplitter(
            Qt.Orientation.Vertical, self)
        self._source_target_splitter.maximizeRequested.connect(
            self._toggle_source_locations_maximized)
        self._source_target_splitter.setHandleWidth(4)
        self._source_target_splitter.addWidget(self._table_container)
        self._source_target_splitter.addWidget(self._source_target_drawer)
        self._source_target_splitter.setStretchFactor(0, 1)
        self._source_target_splitter.setStretchFactor(1, 0)
        self._source_target_splitter.setCollapsible(0, False)
        self._source_target_splitter.setCollapsible(1, False)
        self._source_target_splitter.setSizes([1, 0])
        self._vert_splitter.insertWidget(0, self._source_target_splitter)
        self._vert_splitter.setStretchFactor(0, 1)
        self._vert_splitter.setStretchFactor(1, 1)
        lay.addWidget(self._splitter, 1)
        self.setLayout(lay)
        self._update_toolbar_wrapping(force=True)

        self._detail_source_row: int = -1
        self._detail_highlighter = None
        self._yaml_detail_highlighter: _YamlHighlighter | None = None
        self._alien_detail_highlighter: _AlienRacesHighlighter | None = None
        self._detail_line_hunks: dict[int, SourceHunk] = {}
        self._detail_span_hunks: dict[int, tuple[tuple[int, int, SourceHunk], ...]] = {}
        self._detail_span_formats: dict[int, tuple] = {}
        self._update_side_panel_button_state()

    def _add_button_command(self, menu, button, label=None, shortcut=None):
        """Expose an existing command without duplicating its state or hotkey."""
        if button.parentWidget() is None:
            button.setParent(self)
        action = menu.addAction("")

        def sync():
            text = label if label is not None else button.text().replace(" ▲", "").replace(" ▼", "")
            if shortcut:
                text += "\t" + _shortcut_text(shortcut)
            action.setText(text)
            action.setEnabled(button.isEnabled())
            action.setCheckable(button.isCheckable())
            action.setChecked(button.isChecked())
            action.setToolTip(button.toolTip())

        # Tab-separated shortcut labels render in Qt's right-hand shortcut
        # column; the existing widget actions remain the only key handlers.
        action.triggered.connect(lambda _checked=False: button.click())
        button.toggled.connect(lambda _checked: sync())
        menu.aboutToShow.connect(sync)
        sync()
        return action

    def _build_command_menus(self, load_button, font_dec, font_inc):
        self.command_menu_bar = QMenuBar(self)
        self.command_menu_bar.setNativeMenuBar(False)
        from .editor_controls import command_font
        self.command_menu_bar.setFont(command_font())
        menus = {name: self.command_menu_bar.addMenu(name)
                 for name in ("File", "Edit", "View", "Datasheet", "Mods", "Tools")}
        self._command_menus = menus
        self._command_menu_lifetimes = [menu.menuAction() for menu in menus.values()]
        self._mods_menu = menus["Mods"]
        self._mods_menu.addAction("No loaded unit files").setEnabled(False)
        for button in (load_button, self._btn_save, self._btn_preview_changes, self._btn_revert):
            self._add_button_command(menus["File"], button)
        for button, shortcut in ((self._btn_undo, "undo"), (self._btn_redo, "redo"),
                                 (self._btn_discard_selected_main, None),
                                 (self._btn_discard_all_main, None)):
            self._add_button_command(menus["Edit"], button, shortcut=shortcut)
        for button in (self._btn_compare,):
            self._add_button_command(menus["View"], button)
        text_menu = menus["View"].addMenu("Text size")
        from .text_controls import font_choices
        font_choices(text_menu,lambda:self.table.font().pointSize(),self._adjust_font_size)
        language = menus["View"].addMenu("Language")
        self._command_menu_lifetimes.extend([text_menu.menuAction(), language.menuAction()])
        language.aboutToShow.connect(lambda: self._populate_language_menu(language))
        menus["View"].aboutToShow.connect(
            lambda: language.setEnabled(self._language_combo.isEnabled()))
        self._col_menu.setTitle("Columns")
        self._heatmap_menu.setTitle("Heatmap")
        menus["Datasheet"].addMenu(self._col_menu)
        # Heatmap is a three-state toolbar action, not a menu.
        self._btn_panel.setText('YAML')
        self._add_button_command(menus['Datasheet'],self._btn_panel)
        self._add_button_command(menus['Datasheet'],self._source_target_btn)
        from .editor_controls import configure_menu_font
        for menu in menus.values():configure_menu_font(menu)
        self.command_menu_bar.removeAction(menus['Datasheet'].menuAction())
        for button in (self._col_btn,self._btn_heatmap,self._btn_averages,self._btn_cosmetics,self._btn_panel,self._source_target_btn):
            group=toolbar_group(self);self._toolbar_groups.append(group)
            action=group.addWidget(button);action.setVisible(True);button.show()
        for action in list(menus['View'].actions()):
            if action.text().split('\t')[0]==self._btn_cosmetics.text():menus['View'].removeAction(action)
        self._sort_refresh_btn.show();self._sort_clear_btn.show()
        self._toolbar_groups[1].addWidget(self._sort_refresh_btn)
        self._toolbar_groups[1].addWidget(self._sort_clear_btn)
        for button in (self._btn_cosmetics_log, self._btn_cosmetics_debug, self._btn_hotkeys):
            self._add_button_command(menus["Tools"], button)

    def _populate_language_menu(self, menu):
        menu.clear()
        group = QActionGroup(menu)
        group.setExclusive(True)
        # QMenu.clear deletes actions; explicitly dispose the previous group.
        old_group = getattr(self, "_language_menu_group", None)
        if old_group is not None:
            old_group.deleteLater()
        self._language_menu_group = group
        for index in range(self._language_combo.count()):
            action = menu.addAction(self._language_combo.itemText(index))
            action.setCheckable(True)
            action.setChecked(index == self._language_combo.currentIndex())
            group.addAction(action)
            action.triggered.connect(
                lambda _checked=False, i=index: self._language_combo.setCurrentIndex(i))

    @staticmethod
    def _widget_is_descendant(widget, ancestor) -> bool:
        current = widget
        while current is not None:
            if current is ancestor:
                return True
            try:
                current = current.parentWidget()
            except Exception:
                break
        return False

    def _source_locations_has_focus(self) -> bool:
        focus = QApplication.focusWidget()
        if focus is None:
            return False
        drawer = getattr(self, "_source_target_drawer", None)
        return bool(drawer is not None and self._widget_is_descendant(focus, drawer))

    def _update_undo_redo_buttons(self) -> None:
        from shiboken6 import isValid
        if not isValid(self):return
        window = self.window()
        stack = window.active_undo_stack() if hasattr(window,'project') and hasattr(window,'active_undo_stack') else self._undo_stack
        undo_count = max(0, int(stack.index()))
        redo_count = max(0, int(stack.count()) - int(stack.index()))
        if hasattr(self, "_btn_undo"):
            self._btn_undo.setText(f"Undo ({undo_count})")
            self._btn_undo.setEnabled(stack.canUndo())
            self._btn_undo.setToolTip("Undo last change  (Ctrl+Z)")
        if hasattr(self, "_btn_redo"):
            self._btn_redo.setText(f"Redo ({redo_count})")
            self._btn_redo.setEnabled(stack.canRedo())
            self._btn_redo.setToolTip("Redo last undone change  (Ctrl+Y)")

    def _edit_linked_armor(self, row_index, field):
        from .domain_view import FieldDialog
        session = getattr(self, "_project_session", None)
        if session is None or not (0 <= row_index < len(self._rows)):
            return
        ident = str(self._rows[row_index].get("armor") or "")
        if ident not in session.ids("armors"):
            QMessageBox.warning(self, "Unresolved armor", "This unit does not reference a loaded armor definition.")
            return
        value=session.value('armors',ident,field)
        if not isinstance(value,(dict,list)):
            from ..model.domain_schema import COMPLEX_FIELDS
            if field not in COMPLEX_FIELDS:
                FieldDialog(session,'armors',ident,field,self).exec()
                return
        from .collection_editor import open_units
        col=self._column_index_for_key('_armor.'+field)
        if col is not None:open_units(self,row_index,col)

    def _update_change_action_buttons(self) -> None:
        session = getattr(self, "_project_session", None)
        dirty = bool((self._model is not None and self._model.has_dirty()) or (session and session.changes))
        if hasattr(self.window(), "refresh_project_preview"):
            self.window().refresh_project_preview()
        if hasattr(self, "_btn_save"):
            self._btn_save.setEnabled(dirty or getattr(self.window(),'_collection_editor',None) is not None)
        if hasattr(self, "_btn_revert"):
            # Revert is a reload-from-disk action, not a dirty-only action.
            self._btn_revert.setEnabled(bool(self._project_root or self._loaded_files or self._rows))
        if hasattr(self, "_btn_preview_changes"):
            self._btn_preview_changes.setEnabled(dirty)
        self._update_discard_button_states()
        if self._changes_preview_dialog is not None and self._changes_preview_dialog.isVisible():
            self._refresh_changes_preview_dialog()

    @staticmethod
    def _row_pending_keys(row: dict) -> set[str]:
        keys: set[str] = set()
        for name in ("_edited_keys", "_deleted_keys", "_preferred_targets",
                     "_source_placements"):
            values = row.get(name) or {}
            if isinstance(values, Mapping):
                keys.update(str(key) for key in values)
        for name in ("_source_only_keys", "_source_location_pins",
                     "_source_committed_keys"):
            keys.update(str(key) for key in (row.get(name) or set()))
        return keys

    def _all_pending_change_cells(self) -> list[tuple[int, str]]:
        cells: list[tuple[int, str]] = []
        for row_idx, row in enumerate(self._rows):
            if not (row.get("_edited_keys") or row.get("_deleted_keys") or
                    row.get("_preferred_targets") or row.get("_source_placements") or
                    row.get("_source_only_keys") or row.get("_source_location_pins") or
                    row.get("_source_committed_keys")):
                continue
            for key in self._row_pending_keys(row):
                if self._model._cell_has_pending_change(row, key):
                    cells.append((row_idx, key))
        return sorted(set(cells), key=lambda pair: (pair[0], pair[1].casefold()))

    def _selected_datasheet_change_cells(self) -> list[tuple[int, str]]:
        selection = self.table.selectionModel() if self.table is not None else None
        proxy = self.table.model() if self.table is not None else None
        if selection is None or proxy is None:
            return []
        cells: list[tuple[int, str]] = []
        for proxy_index in selection.selectedIndexes():
            try:
                source_index = proxy.mapToSource(proxy_index)
            except Exception:
                source_index = proxy_index
            if not source_index.isValid():
                continue
            row_idx, col_idx = source_index.row(), source_index.column()
            if not (0 <= row_idx < len(self._rows) and 0 <= col_idx < len(self._columns)):
                continue
            key = self._columns[col_idx].key
            if key.startswith("_") and not key.startswith("_comment."):
                continue
            if self._model._cell_has_pending_change(self._rows[row_idx], key):
                cells.append((row_idx, key))
        return list(dict.fromkeys(cells))

    def _selected_source_location_change_cells(self) -> list[tuple[int, str]]:
        return [
            (row_idx, key) for row_idx, key in self._selected_source_target_drawer_cells()
            if 0 <= row_idx < len(self._rows)
            and self._model._cell_has_pending_change(self._rows[row_idx], key)
        ]

    def _update_discard_button_states(self) -> None:
        all_changes = bool(self._all_pending_change_cells())
        main_selected = bool(self._selected_datasheet_change_cells())
        source_selected_cells = self._selected_source_target_drawer_cells()
        source_selected = bool(self._selected_source_location_change_cells())
        reset_selected = any(cell in self._source_location_initial_states
                             for cell in source_selected_cells)
        reset_all = bool(self._source_location_initial_states and self._all_source_location_entries(include_all=True))
        for name, enabled in (("_btn_discard_selected_main", main_selected),
                              ("_btn_discard_all_main", all_changes),
                              ("_source_locations_reset_selected_btn", reset_selected),
                              ("_source_locations_reset_all_btn", reset_all),
                              ("_source_locations_discard_selected_btn", source_selected),
                              ("_source_locations_discard_all_btn", all_changes)):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setEnabled(enabled)

    def _set_discard_history_applying(self, applying: bool) -> None:
        self._discard_history_applying = bool(applying)
        if applying:
            self._discard_history_changed_rows.clear()
            self._discard_history_changed_keys.clear()

    def _after_discard_history_change(self, cells: set[tuple[int, str]]) -> None:
        rows = {int(row) for row, _key in cells}
        keys = {str(key) for _row, key in cells}
        rows.update(self._discard_history_changed_rows)
        keys.update(self._discard_history_changed_keys)
        self._discard_history_changed_rows.clear()
        self._discard_history_changed_keys.clear()
        if rows:
            self._process_model_change_dependencies(rows, keys)
            self._finalize_model_change_refresh(rows, keys)
            session = getattr(self, "_project_session", None)
            if session and "armor" in keys:
                session.refresh_armor(rows)
            self._mark_sort_order_stale()
        self._update_change_action_buttons()

    def _push_discard_command(self, cells: list[tuple[int, str]], text: str) -> int:
        command = _DiscardChangesUndoCommand(
            self._model, cells, self._after_discard_history_change, text,
            guard_callback=self._set_discard_history_applying)
        if command.is_empty():
            return 0
        count = len(command._cells)
        self._undo_stack.push(command)
        return count

    def _discard_selected_datasheet_changes(self) -> None:
        cells = self._selected_datasheet_change_cells()
        if not cells:
            return
        count = self._push_discard_command(cells, "Discard selected changes")
        if count:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage(f"Discarded {count} selected change(s). Undo is available.")

    def _discard_selected_source_location_changes(self) -> None:
        cells = self._selected_source_location_change_cells()
        if not cells:
            return
        count = self._push_discard_command(cells, "Discard Source Locations changes")
        if count:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage(f"Discarded {count} Source Locations change(s). Undo is available.")

    def _discard_all_changes(self):
        from ..model.domain_project import DomainCommand
        session = getattr(self, "_project_session", None)
        sections={('units' if key[0]=='armors' else key[0]) for key in session.changes} if session else set()
        if self._all_pending_change_cells():sections.add('units')
        stacks=[stack for section,stack in session._histories.items() if section in sections] if session else [self._undo_stack]
        if not stacks:return
        for stack in stacks:stack.beginMacro("Discard all project changes")
        try:
            self._discard_all_units_changes()
            if session:
                for key, before in list(session.changes.items()):
                    session.history(key[0]).push(DomainCommand(session, key, before, None))
        finally:
            for stack in reversed(stacks):stack.endMacro()

    def _discard_all_units_changes(self) -> None:
        cells = self._all_pending_change_cells()
        if not cells:
            return
        count = self._push_discard_command(cells, "Discard all changes")
        if count:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage(f"Discarded all {count} pending field change(s). Undo is available.")

    @timed_action('undo')
    def _route_undo(self) -> None:
        window=self.window()
        stack=window.active_undo_stack() if hasattr(window,'project') and hasattr(window,'active_undo_stack') else self._undo_stack
        stack.undo()

    @timed_action('redo')
    def _route_redo(self) -> None:
        window=self.window()
        stack=window.active_undo_stack() if hasattr(window,'project') and hasattr(window,'active_undo_stack') else self._undo_stack
        stack.redo()

    def _clear_source_locations_selection(self) -> None:
        self._pending_changes_tree.clearSelection()
        self._on_source_target_drawer_selection_changed()

    def _clear_focused_panel_selection(self) -> None:
        if self._source_locations_has_focus():
            self._clear_source_locations_selection()
            return
        focus = QApplication.focusWidget()
        for view in (getattr(self, "table", None), getattr(self, "ref_table", None)):
            if view is not None and self._widget_is_descendant(focus, view):
                view.clearSelection()
                return

    def _toggle_source_locations_maximized(self) -> None:
        if not self._source_target_drawer.isVisible():
            self._show_source_target_drawer()
        if not self._source_locations_maximized:
            self._source_locations_restore_sizes = list(self._source_target_splitter.sizes())
            total = max(2, self._source_target_splitter.height())
            self._table_container.setVisible(False)
            self._source_target_splitter.setSizes([0, total])
            self._source_locations_maximized = True
        else:
            self._table_container.setVisible(True)
            sizes = self._source_locations_restore_sizes or [
                max(160, self.height() * 2 // 3), max(260, self.height() // 3)]
            self._source_target_splitter.setSizes(sizes)
            self._source_locations_maximized = False
        self._source_target_splitter.set_handle_maximized(
            self._source_locations_maximized)

    def _sync_global_language_selector(self) -> None:
        index = self._cosmetics_index
        locales = available_cosmetics_languages(index)
        preferred = str(self._preferred_language or "").strip()
        current = current_cosmetics_language(index) if index is not None else ""
        if preferred and preferred in locales and preferred != current:
            current = set_cosmetics_language(index, preferred)
        elif current:
            self._preferred_language = current

        combo = self._language_combo
        combo.blockSignals(True)
        try:
            old_items = [combo.itemText(i) for i in range(combo.count())]
            if old_items != locales:
                combo.clear()
                combo.addItems(locales)
            if current:
                pos = combo.findText(current)
                if pos >= 0:
                    combo.setCurrentIndex(pos)
            combo.setEnabled(bool(locales))
            combo.setVisible(False)
            self._language_label.setEnabled(bool(locales))
        finally:
            combo.blockSignals(False)

    def _on_global_language_changed(self, locale: str) -> None:
        index = self._cosmetics_index
        locale = str(locale or "").strip()
        if index is None or not locale:
            return
        previous = current_cosmetics_language(index)
        selected = set_cosmetics_language(index, locale)
        if not selected:
            return
        self._preferred_language = selected
        session = getattr(self, "_project_session", None)
        if session:
            from ..model.name_edits import apply_pending_labels
            apply_pending_labels(session)
            session.changed.emit()
        if selected == previous:
            return

        for table_model in (self._model,self._ref_model):
            if table_model is not None:
                table_model._invalidate_paint_values()
                if table_model.rowCount() and table_model.columnCount():table_model.dataChanged.emit(table_model.index(0,0),table_model.index(table_model.rowCount()-1,table_model.columnCount()-1),[Qt.DisplayRole,Qt.ToolTipRole])
        # All language-aware consumers use the shared CosmeticsIndex selection.
        # Clear only presentation/resolution caches; loaded YAML data is unchanged.
        self._detail_render_cache.clear()
        self._cosmetics_panel.invalidate_resolution_cache()
        detail_row = int(getattr(self, "_detail_source_row", -1))
        if 0 <= detail_row < len(self._rows):
            self._queue_detail_refresh(detail_row)
        source_row = self._current_source_row()
        if 0 <= source_row < len(self._rows):
            self._queue_cosmetics_refresh(source_row, force=True)

        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(f"Language set to {selected}")

    def _update_toolbar_wrapping(self, force: bool = False) -> None:
        """Refresh the flow layout; row count is derived from available width."""
        flow = getattr(self, "_toolbar_flow", None)
        if flow is None:
            return
        flow.invalidate()
        self._toolbar_container.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_toolbar_wrapping()

    # ═══════════════════════════════════════════════════════════════════════════
    # Panel toggle
    # ═══════════════════════════════════════════════════════════════════════════

    def _detail_panel_is_open(self) -> bool:
        try:
            sizes = self._splitter.sizes()
            return len(sizes) > 1 and sizes[1] > 0
        except Exception:
            return bool(getattr(self, "_btn_panel", None) and self._btn_panel.isChecked())

    def _update_side_panel_button_state(self) -> None:
        mode = getattr(self, "_side_panel_mode", "yaml") or "yaml"
        open_ = self._detail_panel_is_open()
        self._btn_panel.blockSignals(True)
        try:
            self._btn_panel.setChecked(open_)
        finally:
            self._btn_panel.blockSignals(False)
        for button, button_mode in zip(
                getattr(self, "_detail_mode_buttons", ()),
                ("yaml", "armor", "spawnloc")):
            button.blockSignals(True)
            try:
                button.setChecked(mode == button_mode)
            finally:
                button.blockSignals(False)

    def _update_panel_toggle_text(self) -> None:
        # Compatibility hook retained for cached-detail code. Dedicated mode
        # buttons keep fixed labels; only checked state changes.
        self._update_side_panel_button_state()

    @timed_action('panel_open')
    def _open_detail_side_panel(self) -> None:
        w = self._splitter.width()
        if self._splitter.sizes()[-1] == 0:
            self._splitter.setSizes([max(200, w - 300), 300])
        self._update_side_panel_button_state()

    def _on_detail_splitter_moved(self, *_) -> None:
        self._update_side_panel_button_state()
        if self._detail_source_row >= 0:
            self._queue_detail_refresh(self._detail_source_row)

    def _close_detail_side_panel(self) -> None:
        self._splitter.setSizes([self._splitter.width(), 0])
        self._update_side_panel_button_state()

    def _on_yaml_panel_button_clicked(self, checked: bool) -> None:
        if checked:
            if getattr(self, "_side_panel_mode", "off") == "off":
                self._side_panel_mode = "yaml"
            self._open_detail_side_panel()
            if self._detail_source_row >= 0:
                self._queue_detail_refresh(self._detail_source_row)
        else:
            self._close_detail_side_panel()

    def _select_detail_mode(self, mode: str) -> None:
        mode = str(mode).lower()
        if mode=="alienraces":mode="armor"
        if mode not in {"yaml", "armor", "spawnloc"}:
            mode = "yaml"
        self._side_panel_mode = mode
        self._open_detail_side_panel()
        self._update_side_panel_button_state()
        if self._detail_source_row >= 0:
            self._queue_detail_refresh(self._detail_source_row)

    def _set_lower_button_state(self, compare: bool, cosmetics: bool) -> None:
        self._btn_compare.blockSignals(True)
        self._btn_cosmetics.blockSignals(True)
        self._btn_compare.setChecked(compare)
        self._btn_cosmetics.setChecked(cosmetics)
        self._btn_compare.setText("Compare ▲" if compare else "Compare ▼")
        self._btn_cosmetics.setText("Visuals ▲" if cosmetics else "Visuals ▼")
        self._btn_compare.blockSignals(False)
        self._btn_cosmetics.blockSignals(False)

    @timed_action('panel_open')
    def _open_lower_panel(self, mode: str) -> None:
        self._lower_panel_stack.setVisible(True)
        total = max(2, self._vert_splitter.height())
        self._vert_splitter.setSizes([total // 2, total // 2])
        self._lower_panel_mode = mode

        if mode == "compare":
            self._cosmetics_refresh_timer.stop()
            self._lower_panel_stack.setCurrentIndex(0)
            self._set_lower_button_state(compare=True, cosmetics=False)
        elif mode == "cosmetics":
            self._lower_panel_stack.setCurrentIndex(1)
            self._set_lower_button_state(compare=False, cosmetics=True)
            self._refresh_cosmetics_from_current_selection()

    def _close_lower_panel(self) -> None:
        self._vert_splitter.setSizes([1, 0])
        self._lower_panel_stack.setVisible(False)
        self._lower_panel_mode = ""
        self._cosmetics_refresh_timer.stop()
        self._set_lower_button_state(compare=False, cosmetics=False)

    def _on_compare_btn_clicked(self, checked: bool):
        if checked:
            self._open_lower_panel("compare")
        elif self._lower_panel_mode == "compare":
            self._close_lower_panel()

    def _on_cosmetics_btn_clicked(self, checked: bool):
        if checked:
            self._open_lower_panel("cosmetics")
        elif self._lower_panel_mode == "cosmetics":
            self._close_lower_panel()

    def _export_cosmetics_log(self) -> None:
        """Export complete selected-mod cosmetics resolution diagnostics as TSV.

        This is read-only. It walks the current in-memory unit rows and the
        sidecar CosmeticsIndex, but does not mutate rows, YAML nodes, dirty
        state, undo, or save state.  A compact summary TSV is written beside
        the full log so wrong/old logs are easier to spot and compare.
        """
        if not self._rows or self._cosmetics_index is None:
            QMessageBox.information(
                self,
                "No cosmetic log",
                "Load a mod before exporting the cosmetics resolution log.",
            )
            return

        default_dir = self._project_root if self._project_root else Path.cwd()
        default_path = str(default_dir / f"cosmetics_resolution_log_{COSMETICS_PATCH_VERSION}.tsv")
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Cosmetic Resolution Log",
            default_path,
            "TSV Log (*.tsv);;Text Files (*.txt);;All Files (*)",
        )
        if not path:
            return

        out_path = Path(path)
        summary_path = out_path.with_name(out_path.stem + "_summary.tsv")

        try:
            text = cosmetics_resolution_log_for_rows(self._cosmetics_index, self._rows)
            out_path.write_text(text, encoding="utf-8")

            summary_text = cosmetics_resolution_summary_for_rows(self._cosmetics_index, self._rows)
            summary_path.write_text(summary_text, encoding="utf-8")
        except Exception as e:
            QMessageBox.critical(
                self,
                "Cosmetic log failed",
                f"Could not write cosmetics resolution log.\n\n{e}",
            )
            return

        counts = cosmetics_resolution_status_counts(self._cosmetics_index, self._rows)
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(
                f"Exported cosmetic logs {COSMETICS_PATCH_VERSION}: "
                f"{out_path.name} + {summary_path.name}; {summary}"
            )

    def _current_source_row(self) -> int:
        sel = self.table.selectionModel()
        if sel is None:
            return -1
        indexes = sel.selectedIndexes()
        if not indexes:
            cur = self.table.currentIndex()
            if not cur.isValid():
                return -1
            indexes = [cur]
        proxy = self.table.model()
        if hasattr(proxy, "mapToSource"):
            src_idx = proxy.mapToSource(proxy.index(indexes[0].row(), 0))
        else:
            src_idx = indexes[0]
        return src_idx.row() if src_idx.isValid() else -1

    def _export_selected_cosmetics_debug(self) -> None:
        """Export selected-row preview-slot and resolver diagnostics as TSV."""
        if not self._rows or self._cosmetics_index is None:
            QMessageBox.information(
                self,
                "No cosmetic debug",
                "Load a mod before exporting selected-row cosmetic debug data.",
            )
            return

        source_row = self._current_source_row()
        if source_row < 0 or source_row >= len(self._rows):
            QMessageBox.information(
                self,
                "No selected row",
                "Select a unit row before exporting cosmetic debug data.",
            )
            return

        row = self._rows[source_row]
        unit_type = str(row.get("type") or "selected_unit")
        safe_unit = re.sub(r"[^A-Za-z0-9_.-]+", "_", unit_type).strip("_") or "selected_unit"

        default_dir = self._project_root if self._project_root else Path.cwd()
        default_path = str(default_dir / f"cosmetics_selected_debug_{safe_unit}_{COSMETICS_PATCH_VERSION}.tsv")
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Selected Cosmetic Debug",
            default_path,
            "TSV Log (*.tsv);;Text Files (*.txt);;All Files (*)",
        )
        if not path:
            return

        try:
            text = cosmetics_selected_row_debug_for_row(self._cosmetics_index, row)
            # Append actual Qt-card diagnostics from the currently displayed
            # cosmetics panel.  The resolver debug proves a resource was found;
            # these ui_card rows prove whether QLabel/QPixmap/layout displayed it.
            try:
                ui_text = self._cosmetics_panel.render_diagnostics_tsv_for_current(row)
                ui_lines = ui_text.splitlines()
                if len(ui_lines) > 1:
                    text = text.rstrip("\n") + "\n" + "\n".join(ui_lines[1:]) + "\n"
            except Exception as ui_e:
                text = text.rstrip("\n") + "\n" + "\t".join([
                    COSMETICS_PATCH_VERSION, "", str(row.get("type") or ""),
                    str(row.get("_source_file") or ""), str(row.get("armor") or ""),
                    "ui_card", "", "", "", "qt_card", "render_diagnostics", "",
                    "UNRESOLVED", "ERROR", "", "", "", "", "", "", "", "", "",
                    "", "", "", "UI_CARD_DIAGNOSTICS_FAILED", str(ui_e),
                ]) + "\n"
            Path(path).write_text(text, encoding="utf-8")
        except Exception as e:
            QMessageBox.critical(
                self,
                "Cosmetic debug failed",
                f"Could not write selected-row cosmetic debug log.\n\n{e}",
            )
            return

        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(
                f"Exported selected-row cosmetic debug {COSMETICS_PATCH_VERSION}: {Path(path).name}"
            )

    # ═══════════════════════════════════════════════════════════════════════════
    # Loading
    # ═══════════════════════════════════════════════════════════════════════════

    def _confirm_mod_chain(self, mods: list):
        """Show and optionally edit the mod load chain before parsing rulesets.

        The automatic resolver follows metadata.yml master links only.  OXCE
        mod setups can also depend on an enabled intermediate submod that is
        not in that master chain.  This dialog lets the user insert those
        dependencies explicitly without hardcoding a mod id such as Rosigma.
        """
        dlg = QDialog(self)
        dlg.setWindowTitle("Confirm Mod Load Chain")
        dlg.resize(900, 420)

        lay = QVBoxLayout(dlg)
        info = QLabel(
            "Detected metadata.yml master chain. Rules load from top to bottom.\n"
            "If the active OpenXcom mod stack includes another dependency "
            "between these entries, add it before the selected mod."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        table = _CopyableTableWidget(dlg)
        table.setColumnCount(4)
        table.setHorizontalHeaderLabels(["Role", "ID", "Name", "Path"])
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setVisible(False)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableView.SelectRows)
        table.setSelectionMode(QTableView.SingleSelection)
        pal = table.palette()
        pal.setBrush(pal.ColorRole.Highlight, QBrush(QColor(200, 220, 255)))
        pal.setBrush(pal.ColorRole.HighlightedText, QBrush(QColor(0, 0, 0)))
        table.setPalette(pal)
        lay.addWidget(table, 1)

        try:
            selected_root = Path(mods[-1].root).resolve() if mods else None
        except Exception:
            selected_root = None

        state = {"mods": list(mods)}

        def refresh(select_row: int | None = None) -> None:
            chain = renumber_mod_chain(state["mods"])
            state["mods"] = chain
            table.setRowCount(len(chain))
            for row, mod in enumerate(chain):
                is_selected_root = False
                try:
                    is_selected_root = selected_root is not None and Path(mod.root).resolve() == selected_root
                except Exception:
                    is_selected_root = False
                if is_selected_root:
                    role = "Selected mod"
                elif row == 0:
                    role = "Base mod"
                else:
                    role = "Dependency"
                values = [role, str(mod.id), str(mod.name), str(mod.root)]
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    table.setItem(row, col, item)
            table.resizeColumnsToContents()
            if table.columnWidth(3) < 360:
                table.setColumnWidth(3, 360)
            if state["mods"]:
                row = select_row if select_row is not None else min(len(state["mods"]) - 1, table.currentRow())
                if row < 0:
                    row = len(state["mods"]) - 1
                row = max(0, min(row, len(state["mods"]) - 1))
                table.selectRow(row)

        def selected_row(default_last: bool = True) -> int:
            rows = table.selectionModel().selectedRows() if table.selectionModel() else []
            if rows:
                return rows[0].row()
            return len(state["mods"]) - 1 if default_last else -1

        def add_before_selected() -> None:
            base_dir = state["mods"][-1].root.parent if state["mods"] else Path.cwd()
            folder = QFileDialog.getExistingDirectory(
                dlg,
                "Select Dependency Mod Folder",
                str(base_dir),
            )
            if not folder:
                return
            root = Path(folder)
            if any(Path(m.root).resolve() == root.resolve() for m in state["mods"]):
                QMessageBox.information(dlg, "Already in Chain", "That mod folder is already in the load chain.")
                return
            row = selected_row(default_last=True)
            if row < 0:
                row = len(state["mods"])
            state["mods"].insert(row, mod_info_from_root(root, 0))
            refresh(row)

        def remove_selected() -> None:
            row = selected_row(default_last=False)
            if row < 0 or row >= len(state["mods"]):
                return
            if len(state["mods"]) <= 1:
                return
            if row == len(state["mods"]) - 1:
                reply = QMessageBox.question(
                    dlg,
                    "Remove Selected Mod?",
                    "This is the selected child mod. Remove it from the load chain?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            del state["mods"][row]
            refresh(min(row, len(state["mods"]) - 1))

        def move_selected(delta: int) -> None:
            row = selected_row(default_last=False)
            if row < 0:
                return
            new_row = row + delta
            if new_row < 0 or new_row >= len(state["mods"]):
                return
            state["mods"][row], state["mods"][new_row] = state["mods"][new_row], state["mods"][row]
            refresh(new_row)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("Add Mod Before Selected…", dlg)
        remove_btn = QPushButton("Remove Selected", dlg)
        up_btn = QPushButton("Move Up", dlg)
        down_btn = QPushButton("Move Down", dlg)
        add_btn.clicked.connect(add_before_selected)
        remove_btn.clicked.connect(remove_selected)
        up_btn.clicked.connect(lambda: move_selected(-1))
        down_btn.clicked.connect(lambda: move_selected(1))
        btn_row.addWidget(add_btn)
        btn_row.addWidget(remove_btn)
        btn_row.addWidget(up_btn)
        btn_row.addWidget(down_btn)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        from .loading_options import LoadingOptions
        loading_options=LoadingOptions(self,dlg);lay.addWidget(loading_options)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            dlg,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Load")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setDefault(True)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)

        refresh(len(state["mods"]) - 1)
        if dlg.exec() != QDialog.Accepted:
            return None
        loading_options.commit()
        return renumber_mod_chain(state["mods"])

    def _resolved_mod_chain_for_project(self):
        if not self._project_root:
            return []
        mods = resolve_mod_chain(self._project_root)
        confirmed = self._confirm_mod_chain(mods)
        if confirmed is None:
            return None
        self._mod_chain = confirmed
        return confirmed

    @timed_action('load')
    def load_mod(self):
        if getattr(self,'_loading_mod',False):return
        from concurrent.futures import CancelledError
        self._loading_mod=True
        was_active=self._autosave_timer.isActive();self._autosave_timer.stop()
        try:self._load_mod_impl()
        except CancelledError:
            self.window().status_bar.showMessage('Loading cancelled. Current project retained.',6000)
            from ..performance import monitor
            if monitor():monitor().record('load_cancelled',tab='project')
        except Exception as exc:
            QMessageBox.warning(self,'Unable to load mod',str(exc))
            from ..diagnostics import record
            record('load_failed',error=str(exc))
        finally:
            progress=getattr(self,'_loading_progress',None)
            if progress is not None:progress.finish();self._loading_progress=None
            self._loading_mod=False
            if was_active:self._autosave_timer.start()

    def _load_mod_impl(self):
        from ..performance import dialog_wait
        session = getattr(self, "_project_session", None)
        if self._model.has_dirty() or (session and session.changes):
            answer = QMessageBox.question(self, "Unsaved project changes",
                "Save changes in all tabs before loading another project?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Cancel)
            if answer == QMessageBox.Cancel:
                return
            if answer == QMessageBox.Save:
                self._save_units()
                if self._model.has_dirty() or (session and session.changes):
                    return
        with dialog_wait():
            from .mod_folders import initial_mod_directory
            root = QFileDialog.getExistingDirectory(self, "Select Mod Root", initial_mod_directory(self._read_settings()))
        if not root:
            return

        from ..performance import phase,dialog_wait,monitor
        load_generation=object();self._load_timing_generation=load_generation
        load_start=time.perf_counter()
        timing=monitor();wait_start=timing._wait_clock() if timing else 0.
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage("Loading…")

        # Confirm dependencies without changing the current project's identity.
        previous_root,previous_chain=self._project_root,self._mod_chain
        try:
            self._project_root=Path(root)
            with dialog_wait():mods=self._resolved_mod_chain_for_project()
        finally:
            self._project_root,self._mod_chain=previous_root,previous_chain
        if mods is None:return
        from .loading import LoadingProgress,prepare_sources,checkpoint
        self._loading_progress=LoadingProgress(self)
        loaded_files,total_bytes=prepare_sources(self,mods)
        self._loading_progress.commit()
        self._project_root = Path(root)
        self._mod_chain=mods
        self._locked_source_rows.clear()
        for table in (getattr(self, "table", None), getattr(self, "ref_table", None)):
            if table is not None and hasattr(table, "clear_lock_anchor"):
                table.clear_lock_anchor()
        self._update_locked_row_visibility()
        self._load_settings()
        self._detail_wrap_btn.setChecked(bool(self._settings.get("yamlTextWrap",False)))
        self._cosmetics_panel.set_codex_text_side(
            str(self._settings.get("codexTextSide", "right")), emit=False,
        )
        self._apply_detail_font_size(
            int(self._settings.get("detailFontSize", 9)))
        with dialog_wait():
            self._check_autosave_restore()

        fs = int(self._settings.get("fontSize", 8))
        fs = max(5, min(18, fs))
        f  = self.table.font()
        f.setPointSize(fs)
        self.table.setFont(f)
        self.table.horizontalHeader().setFont(f)
        self.table.verticalHeader().setDefaultSectionSize(max(8, int(fs * 1.4)))
        for source_view in (getattr(self, "_pending_changes_tree", None),):
            if source_view is not None:
                source_view.setFont(f)
                header = getattr(source_view, "header", None)
                if callable(header):
                    hdr = header()
                    hdr.setFont(f)
                    hdr.setMinimumHeight(max(20, int(fs * 2.2)))

        self._source_target_filters_initialized = False
        self._source_target_picker_mod_ids.clear()
        self._loaded_files=loaded_files
        self.window()._load_failures=list(loaded_files.failures)
        from .project_resources import prepare_resources
        with phase('load.resources'):
            prepare_resources(self)
        checkpoint(self,'Preparing source locations…')
        self._invalidate_source_target_file_cache()
        # Build the shared loaded-source registry once as part of project load.
        # Source dropdowns and the explorer then open from cached records rather
        # than paying this enumeration cost on their first use.
        with phase('load.source_registry'):
            self._source_target_file_infos()
        with phase('load.placement_preparation'):
            self._build_source_placement_profiles()
        self._detail_render_cache.clear()
        self._spawn_location_index = None
        self._spawn_item_entries_cache = None
        self._item_spawn_source_index = None
        self._unit_spawn_source_index = None
        self._spawner_item_unit_usage_index = None
        self._terrain_civilian_source_index = None
        self._deployment_civilian_source_index = None
        self._deployment_custom_unit_source_index = None
        self._cosmetics_panel.invalidate_resolution_cache()
        with dialog_wait():
            self._warn_duplicate_key_files_on_load()

        from ..model.units_index import build_units_index
        with phase('load.units_index'):
            self._units_index = build_units_index(self._loaded_files)
        with phase('load.visual_index'):
            self._loading_progress.update_stage('Preparing images and sounds…')
            self._cosmetics_index = self._loading_progress.work(
                lambda progress,cancelled:build_cosmetics_index(self._loaded_files))
        self._sync_global_language_selector()

        self._mod_loaded = True
        self._btn_save.setEnabled(True)
        self._btn_revert.setEnabled(True)
        self._btn_cosmetics_log.setEnabled(True)
        self._btn_cosmetics_debug.setEnabled(True)

        with phase('load.source_menus'):
            self._rebuild_file_checks()

        # Full model rebuild — only happens on load
        with phase('load.datasheets'):
            checkpoint(self,'Preparing datasheets…')
            self._full_rebuild()
        QTimer.singleShot(0, lambda: self._update_toolbar_wrapping(force=True))
        QTimer.singleShot(100, lambda: self._update_toolbar_wrapping(force=True))

        self.window()._set_load_failures(getattr(self._loaded_files, 'failures', []))
        self._autosave_timer.start()

        total_units = len(self._rows)
        total_files = len({p for _, p in self._file_checks})
        mod_names   = ", ".join(dict.fromkeys(lf.mod_name for lf in self._loaded_files))
        size_str    = _fmt_bytes(total_bytes)
        def report_ready():
            if getattr(self,'_load_timing_generation',None) is not load_generation:return
            elapsed=time.perf_counter()-load_start-((timing._wait_clock()-wait_start) if timing else 0.)
            if timing:timing.record('load_ready',duration_ms=round(elapsed*1000,3),
                files=len(self._loaded_files),units=total_units,tab='project')
            if hasattr(mw,'status_bar'):
                mw._project_load_duration_ms=elapsed*1000
                mw.update_row_count()
                mw.status_bar.showMessage(f'Project ready · {size_str} · {elapsed:.1f}s',6000)
        # Include both queued toolbar/layout passes above. Image readiness is
        # recorded separately by the visible-preview tracker.
        from .mod_folders import remember_loaded_mod
        remember_loaded_mod(self, root)
        QTimer.singleShot(100,lambda:QTimer.singleShot(0,report_ready))

    # ═══════════════════════════════════════════════════════════════════════════
    # Full rebuild — called only on initial load and hard revert
    # Replaces the model, proxy, and all delegate wiring from scratch.
    # ═══════════════════════════════════════════════════════════════════════════

    @timed_action('load.rows_and_domains')
    def _full_rebuild(self):
        """
        Build rows from scratch, create a new model and proxy, wire everything.
        Clears the undo stack.  Should only be called on load or hard revert.
        """
        session = getattr(self, "_project_session", None)
        if session:
            self._rebuilding_project_rows=True
            try:session.load_if_changed()
            finally:self._rebuilding_project_rows=False
        paths = self._selected_paths()
        rows  = self._build_rows_for_paths(paths)
        if session:
            session.augment_armor(rows)

        self._rows    = rows
        self._columns = self._build_columns(rows)
        if session:
            from ..model.domain_schema import GROUPS
            for name, fields in GROUPS["armors"].items():
                from ..model.armor_stats import DAMAGE_COUNT
                UNIT_COLUMN_GROUPS[name] = tuple(key for field in fields.split() for key in
                    ([f'_armor.damageModifier.{n}' for n in range(DAMAGE_COUNT)]
                     if field=='damageModifier' else ['_armor.'+field]))
            armor_keys = {c.key for c in self._columns if c.key.startswith("_armor.")}
            known_armor_keys = set(self._settings.get("knownArmorColumns", []))
            if "hiddenColumns" in self._settings:
                self._settings["hiddenColumns"] = list(set(self._settings["hiddenColumns"]) | (armor_keys - known_armor_keys))
            self._settings["knownArmorColumns"] = sorted(armor_keys)
        self._source_location_roots.clear()
        self._source_location_empty_item = None
        self._source_location_initial_states.clear()
        self._source_blank_row_preferences.clear()
        self._source_locations_full_dirty = True
        self._source_locations_dirty_rows.clear()
        self._sort_order_stale = False
        self._model   = RowTableModel(rows, columns=self._columns,
                                      undo_stack=self._undo_stack)
        self._ref_model = RowTableModel(rows, columns=self._columns,
                                        undo_stack=None)
        if session:
            self._model._domain_session = session
            self._ref_model._domain_session = session
        self._sync_model_valid_source_targets()
        self._model.dataChanged.connect(self._on_model_data_changed)
        self._model.batchEditStarted.connect(self._on_batch_edit_started)
        self._model.batchEditFinished.connect(self._on_batch_edit_finished)

        self._proxy = UnitsFilterProxy(self)
        self._proxy.setSourceModel(self._model)
        # Row order changes only after an explicit sort action or Refresh Rows.
        self._proxy.setDynamicSortFilter(False)
        self._proxy.sortLevelsChanged.connect(self._on_sort_levels_changed)
        self._proxy.set_allowed_paths(paths)
        self._apply_armor_source_mask()
        self._armor_visibility_snapshots={}
        self.table.setModel(self._proxy)
        if hasattr(self._model, "set_sort_header_font"):
            self._model.set_sort_header_font(self.table.horizontalHeader().font())

        self._summary_proxy = HeatmapSummaryProxy(self)
        self._summary_proxy.setSourceModel(self._model)
        self.summary_table.setModel(self._summary_proxy)

        self._ref_summary_proxy = HeatmapSummaryProxy(self)
        self._ref_summary_proxy.setSourceModel(self._ref_model)
        self.ref_summary_table.setModel(self._ref_summary_proxy)

        self._install_int_delegates()
        self._delegate.install(self.table, self._spin_delegate)
        self.table.selectionModel().selectionChanged.connect(self._on_row_selected)
        self._update_source_target_button()

        # Reference pane — separate read-only model sharing the same row dicts.
        # This lets visible-row heatmap calculations be independent from the
        # main datasheet while avoiding a duplicate YAML data store.
        self._ref_proxy = UnitsFilterProxy(self)
        self._ref_proxy.setSourceModel(self._ref_model)
        self._ref_proxy.setDynamicSortFilter(False)
        self._ref_proxy.set_allowed_paths(self._ref_selected_paths())
        self.ref_table.setModel(self._ref_proxy)
        self._update_locked_row_visibility()
        self._apply_heatmap_mode_to_models()
        self._refresh_proxy_pins()
        self._ref_delegate.install(self.ref_table)
        self.ref_table.selectionModel().selectionChanged.connect(self._on_ref_row_selected)
        self._rebuild_ref_file_checks()
        self._apply_ref_column_widths()
        self._restore_ref_column_widths()
        self._restore_ref_column_visibility()
        self._build_ref_columns_menu()

        self._apply_sort_from_settings()
        self._apply_column_widths()
        self._restore_column_widths()
        self._restore_column_visibility()
        self._build_columns_menu()
        self._save_settings()
        self._update_sort_status()
        self._apply_autosave_restore()
        self._apply_filter()
        self._set_heatmap_score_columns_visible(self._heatmap_mode() != "off")
        self._sync_heatmap_visible_rows()

        self._clear_project_histories()
        if session and session._restore_pending:
            session._restore_pending = False
            session.offer_recovery()
        self._update_change_action_buttons()

    # ═══════════════════════════════════════════════════════════════════════════
    # Path filter update — called when file checkboxes change.
    # Does NOT replace the model — only updates the proxy filter.
    # ═══════════════════════════════════════════════════════════════════════════

    def _update_path_filter(self):
        """
        Update which rows are visible based on current file checkbox state.
        The model and its rows are untouched — dirty state and undo history
        are preserved.
        """
        if self._proxy is None:
            return
        paths = self._selected_paths()
        self._proxy.set_allowed_paths(paths)
        self._apply_filter()

    def _averages_mode(self):
        mode=self._settings.get('averagesMode','off')
        return mode if mode in ('off','simple','weighted') else 'off'

    def _set_averages_mode(self,mode):
        if mode not in ('off','simple','weighted'):return
        self._settings['averagesMode']=mode
        self._apply_heatmap_mode_to_models()
        if hasattr(self,'field_modes'):self.field_modes.set_mode(self.field_modes.mode,save=False)
        self._schedule_settings_save()

    def _heatmap_mode(self) -> str:
        mode = str(self._settings.get("numericHeatmapMode", "off") or "off").strip().lower()
        if mode not in {"off", "all", "visible"}:
            mode = "off"
        return mode

    def _set_heatmap_mode(self, mode: str) -> None:
        mode = str(mode or "off").strip().lower()
        if mode not in {"off", "all", "visible"}:
            mode = "off"
        self._settings["numericHeatmapMode"] = mode
        self._settings["numericHeatmapEnabled"] = (mode != "off")

    def _cycle_heatmap(self) -> None:
        modes=('off','visible','all')
        self._on_heatmap_menu_selected(modes[(modes.index(self._heatmap_mode())+1)%3])

    def _update_heatmap_button_label(self) -> None:
        mode = self._heatmap_mode()
        labels = {
            "off": "Heatmap: Off",
            "all": "Heatmap: All",
            "visible": "Heatmap: Visible",
        }
        tips = {
            "off": "Numeric/stat heatmap is off. Choose a mode from the menu.",
            "all": "Numeric/stat heatmap is using all loaded rows.",
            "visible": "Numeric/stat heatmap is using currently visible rows.",
        }
        if hasattr(self, "_btn_heatmap"):
            self._btn_heatmap.setChecked(mode != "off")
            self._btn_heatmap.setText(labels.get(mode, "Heatmap"))
            next_mode={'off':'visible','visible':'all','all':'off'}[mode]
            self._btn_heatmap.setToolTip(tips.get(mode, tips['off']).replace(' Choose a mode from the menu.','')+' Click: '+labels[next_mode]+'.')
        for key, act in getattr(self, "_heatmap_actions", {}).items():
            act.blockSignals(True)
            try:
                act.setChecked(key == mode)
            finally:
                act.blockSignals(False)

    @staticmethod
    def _footer_row_height() -> int:
        # Compact, but high enough for an 8–9pt font plus the viewport's text
        # baseline padding.
        return 14

    def _footer_scrollbar_clearance(self, table: QTableView | None, scrollbar: QScrollBar | None) -> int:
        """Reserve enough footer height that rows sit above the horizontal scrollbar.

        Different Qt themes report and paint scrollbar grooves differently.  v81
        added a small fixed safety pad, but some themes still let the scrollbar
        visually overlap the footer text.  Base the clearance on the actual
        scrollbar size hint and add a conservative pad so the visible average
        rows occupy the top of the footer table, with blank clearance below.
        """
        heights: list[int] = []
        for widget in (scrollbar, table.horizontalScrollBar() if table is not None else None):
            try:
                hint = widget.sizeHint()
                if hint.isValid():
                    heights.append(int(hint.height()))
            except Exception:
                pass
        return max(18, *(heights or [0])) + 8

    def _footer_height_for_rows(
        self,
        row_count: int,
        table: QTableView | None = None,
        scrollbar: QScrollBar | None = None,
    ) -> int:
        if row_count <= 0:
            return 0
        # Keep the rows compact, but make the widget tall enough to include a
        # real scrollbar-height clearance below the rows.  The rows remain at
        # the top of the footer table, so the horizontal scrollbar cannot cover
        # their text even on themes that overpaint adjacent widgets.
        return int(row_count) * self._footer_row_height() + self._footer_scrollbar_clearance(table, scrollbar)

    def _ordered_visible_source_rows_for_table(self, table: QTableView) -> list[int]:
        """Return real source rows in the table's current visible/sorted order."""
        proxy = table.model() if table is not None else None
        rows: list[int] = []
        seen: set[int] = set()
        if not isinstance(proxy, UnitsFilterProxy):
            return rows
        source_model = proxy.sourceModel()
        try:
            real_count = source_model.real_row_count()
        except Exception:
            real_count = len(self._rows)
        for proxy_row in range(proxy.rowCount()):
            try:
                src_idx = proxy.mapToSource(proxy.index(proxy_row, 0))
                source_row = src_idx.row()
                if (src_idx.isValid() and 0 <= source_row < real_count
                        and source_row not in seen):
                    seen.add(source_row)
                    rows.append(source_row)
            except Exception:
                continue
        return rows

    def _visible_source_rows_for_table(self, table: QTableView) -> set[int]:
        return set(self._ordered_visible_source_rows_for_table(table))

    def _visible_source_rows_for_heatmap(self) -> set[int]:
        return self._visible_source_rows_for_table(self.table)

    def _refresh_proxy_pins(self) -> None:
        for proxy in (self._proxy, self._ref_proxy):
            if hasattr(proxy, "ensure_summary_rows_pinned"):
                proxy.ensure_summary_rows_pinned()

    def _summary_rows_for_mode(self, *, reference: bool) -> tuple[tuple[str, str], ...]:
        mode = self._averages_mode()
        if mode == "off":
            return ()
        if reference:
            # Comparison footer stays visible-context only; the main datasheet
            # already shows the all-loaded average row.
            if mode in {"simple", "weighted"}:
                return (("visible", "Average — visible comparison rows"),)
            return ()
        # v92: keep the visible-average row available even while heatmap colors
        # are based on all loaded rows.  This preserves both local filtered
        # context and the global all-loaded baseline in the pinned footer.
        return (
            ("visible", "Average — visible rows"),
            ("all", "Average — all loaded rows"),
        )

    def _apply_heatmap_mode_to_models(self) -> None:
        mode = self._heatmap_mode()
        active = mode != "off"
        if self._model is not None and hasattr(self._model, "set_numeric_gradient_mode"):
            self._model.set_average_rows_enabled(self._averages_mode()!="off")
            self._model.set_numeric_gradient_summary_rows(self._summary_rows_for_mode(reference=False))
            self._model.set_numeric_gradient_shared_source(None)
            self._model.set_numeric_gradient_mode(mode)
        if self._ref_model is not None and hasattr(self._ref_model, "set_numeric_gradient_mode"):
            self._ref_model.set_average_rows_enabled(self._averages_mode()!="off")
            self._ref_model.set_numeric_gradient_summary_rows(self._summary_rows_for_mode(reference=True))
            self._ref_model.set_numeric_gradient_shared_source(self._model if mode == "all" else None)
            self._ref_model.set_numeric_gradient_mode(mode)
        self._set_heatmap_score_columns_visible(active)
        self._update_heatmap_button_label()
        self._sync_heatmap_visible_rows()
        self._update_heatmap_footer_visibility()

    def _sync_heatmap_visible_rows(self) -> None:
        mode = self._heatmap_mode()
        keep_visible_context = mode in {"visible", "all"} or self._averages_mode()!="off"
        if self._model is not None and hasattr(self._model, "set_numeric_gradient_visible_rows"):
            self._model.set_numeric_gradient_visible_rows(
                self._visible_source_rows_for_table(self.table) if keep_visible_context else None
            )
        if self._ref_model is not None and hasattr(self._ref_model, "set_numeric_gradient_visible_rows"):
            self._ref_model.set_numeric_gradient_visible_rows(
                self._visible_source_rows_for_table(self.ref_table) if keep_visible_context else None
            )
        self._refresh_proxy_pins()
        self._update_heatmap_footer_visibility()

    def _sync_footer_column_geometry(self, table: QTableView | None, footer: QTableView | None) -> None:
        from shiboken6 import isValid
        if table is None or footer is None or not isValid(table) or not isValid(footer):
            return
        if table.model() is None or footer.model() is None:
            return
        try:
            footer.align_viewport()
            src_header = table.horizontalHeader()
            dst_header = footer.horizontalHeader()
            count = min(table.model().columnCount(), footer.model().columnCount())
            for visual in range(count):
                logical = src_header.logicalIndex(visual)
                if 0 <= logical < count:
                    cur_visual = dst_header.visualIndex(logical)
                    if cur_visual >= 0 and cur_visual != visual:
                        dst_header.moveSection(cur_visual, visual)
            for col in range(count):
                footer.setColumnWidth(col, table.columnWidth(col))
                dst_header.setSectionHidden(col, src_header.isSectionHidden(col))
            footer.follow_offset()
        except Exception:
            pass

    def _sync_all_footer_column_geometry(self) -> None:
        self._sync_footer_column_geometry(self.table, getattr(self, "summary_table", None))
        self._sync_footer_column_geometry(self.ref_table, getattr(self, "ref_summary_table", None))

    def _sync_shared_hscroll_range(self, minimum: int, maximum: int) -> None:
        if not hasattr(self, "_table_hscroll"):
            return
        src = self.table.horizontalScrollBar()
        self._table_hscroll.setRange(minimum, maximum)
        self._table_hscroll.setPageStep(src.pageStep())
        self._table_hscroll.setSingleStep(src.singleStep())
        self._table_hscroll.setVisible(maximum > minimum)
        self._sync_footer_column_geometry(self.table, getattr(self, "summary_table", None))

    def _sync_shared_hscroll_from_table(self, value: int) -> None:
        if getattr(self, "_syncing_horizontal_scroll", False):
            return
        if not hasattr(self, "_table_hscroll"):
            return
        self._syncing_horizontal_scroll = True
        try:
            self._table_hscroll.setValue(value)
            if hasattr(self, "summary_table"):
                self.summary_table.horizontalScrollBar().setValue(value)
        finally:
            self._syncing_horizontal_scroll = False

    def _sync_shared_hscroll_to_tables(self, value: int) -> None:
        if getattr(self, "_syncing_horizontal_scroll", False):
            return
        self._syncing_horizontal_scroll = True
        try:
            self.table.horizontalScrollBar().setValue(value)
            if hasattr(self, "summary_table"):
                self.summary_table.horizontalScrollBar().setValue(value)
        finally:
            self._syncing_horizontal_scroll = False

    def _sync_ref_hscroll_range(self, minimum: int, maximum: int) -> None:
        if not hasattr(self, "_ref_table_hscroll"):
            return
        src = self.ref_table.horizontalScrollBar()
        self._ref_table_hscroll.setRange(minimum, maximum)
        self._ref_table_hscroll.setPageStep(src.pageStep())
        self._ref_table_hscroll.setSingleStep(src.singleStep())
        self._ref_table_hscroll.setVisible(maximum > minimum)
        self._sync_footer_column_geometry(self.ref_table, getattr(self, "ref_summary_table", None))

    def _sync_ref_hscroll_from_table(self, value: int) -> None:
        if getattr(self, "_syncing_ref_horizontal_scroll", False):
            return
        if not hasattr(self, "_ref_table_hscroll"):
            return
        self._syncing_ref_horizontal_scroll = True
        try:
            self._ref_table_hscroll.setValue(value)
            if hasattr(self, "ref_summary_table"):
                self.ref_summary_table.horizontalScrollBar().setValue(value)
        finally:
            self._syncing_ref_horizontal_scroll = False

    def _sync_ref_hscroll_to_tables(self, value: int) -> None:
        if getattr(self, "_syncing_ref_horizontal_scroll", False):
            return
        self._syncing_ref_horizontal_scroll = True
        try:
            self.ref_table.horizontalScrollBar().setValue(value)
            if hasattr(self, "ref_summary_table"):
                self.ref_summary_table.horizontalScrollBar().setValue(value)
        finally:
            self._syncing_ref_horizontal_scroll = False

    def _update_one_footer_visibility(self, table: QTableView, footer: QTableView, proxy) -> None:
        mode = self._heatmap_mode()
        rows = 0
        try:
            source_model = proxy.sourceModel() if proxy is not None else None
            rows = source_model.heatmap_summary_row_count() if source_model is not None else 0
        except Exception:
            rows = 0
        visible = self._averages_mode() != "off" and rows > 0
        scrollbar = None
        if footer is getattr(self, "summary_table", None):
            scrollbar = getattr(self, "_table_hscroll", None)
        elif footer is getattr(self, "ref_summary_table", None):
            scrollbar = getattr(self, "_ref_table_hscroll", None)
        height = self._footer_height_for_rows(rows, table, scrollbar) if visible else 0
        footer.setVisible(visible)
        footer.setMinimumHeight(height)
        footer.setMaximumHeight(height)
        footer.setFixedHeight(height)
        try:
            row_h = self._footer_row_height()
            footer.verticalHeader().setDefaultSectionSize(row_h)
            for r in range(footer.model().rowCount() if footer.model() is not None else 0):
                footer.setRowHeight(r, row_h)
        except Exception:
            pass
        if proxy is not None:
            proxy.invalidateFilter()
        self._sync_footer_column_geometry(table, footer)

    def _update_heatmap_footer_visibility(self) -> None:
        if hasattr(self, "summary_table"):
            self._update_one_footer_visibility(self.table, self.summary_table, getattr(self, "_summary_proxy", None))
        if hasattr(self, "ref_summary_table"):
            self._update_one_footer_visibility(self.ref_table, self.ref_summary_table, getattr(self, "_ref_summary_proxy", None))
        if hasattr(self, "_table_hscroll"):
            self._sync_shared_hscroll_range(
                self.table.horizontalScrollBar().minimum(),
                self.table.horizontalScrollBar().maximum(),
            )
        if hasattr(self, "_ref_table_hscroll"):
            self._sync_ref_hscroll_range(
                self.ref_table.horizontalScrollBar().minimum(),
                self.ref_table.horizontalScrollBar().maximum(),
            )
        if hasattr(self,'field_modes'):self.field_modes.sync_geometry()

    def _set_heatmap_score_columns_visible(self, visible: bool) -> None:
        mode=self._averages_mode()
        self._btn_averages.setText('Averages: '+{'off':'Off','simple':'Simple','weighted':'Weighted'}[mode])
        for table in (self.table,self.ref_table):
            for i,col in enumerate(self._columns):
                if col.key in ('_stats_avg','_stats_weighted'):
                    table.setColumnHidden(i,col.key!=({'simple':'_stats_avg','weighted':'_stats_weighted'}.get(mode)))
        self._refresh_column_action_states(self.table)
        self._refresh_column_action_states(self.ref_table)
        self._sync_all_footer_column_geometry()

    def _on_heatmap_menu_selected(self, mode: str) -> None:
        # Checkable actions can leave an InstantPopup menu visible on some Qt
        # styles.  Close it explicitly as soon as a mode is chosen.
        if hasattr(self, "_heatmap_menu"):
            self._heatmap_menu.close()
        mode = str(mode or "off").strip().lower()
        self._set_heatmap_mode(mode)
        self._apply_heatmap_mode_to_models()
        self.table.viewport().update()
        if self.ref_table is not None:
            self.ref_table.viewport().update()
        self._save_settings()
        mw = self.window()
        if hasattr(mw, "status_bar"):
            labels = {"off": "off", "all": "all loaded rows", "visible": "visible rows"}
            mw.status_bar.showMessage(
                f"Numeric/stat heatmap: {labels.get(self._heatmap_mode(), self._heatmap_mode())} [{UNITS_VIEW_PATCH_VERSION}]"
            )

    # ═══════════════════════════════════════════════════════════════════════════
    # Settings
    # ═══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _app_data_dir() -> Path:
        from ..runtime import data_directory
        return data_directory()

    def _autosave_path(self) -> Path | None:
        return self._app_data_dir() / "autosave.json"

    def _settings_path(self) -> Path | None:
        return self._app_data_dir() / "settings.units.json"

    def _backup_dir(self) -> Path | None:
        d = self._app_data_dir() / "backups"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _read_settings(self):
        sp = self._settings_path()
        if sp and sp.exists():
            import json
            try:
                data=json.loads(sp.read_text(encoding="utf-8"))
                return data if isinstance(data,dict) else {}
            except Exception:
                pass
        return {}

    def _load_settings(self):
        loading={k:self._settings[k] for k in ('loadCacheMode','loadWorkers') if k in self._settings}
        self._settings = self._read_settings()
        self._settings.update(loading)

        # v84: heatmap must be OFF by default whenever the editor loads.
        # Do not restore a saved ON state from older sessions. Users can still
        # choose All/Visible from the Heatmap menu after load.
        self._set_heatmap_mode("off")
        self._update_heatmap_button_label()

        # Keep hiddenColumns verbatim. Default-group columns may be hidden by
        # the user and must remain hidden across restarts.

    def _on_codex_text_side_changed(self, side: str) -> None:
        self._settings["codexTextSide"] = (
            "left" if str(side or "").strip().lower() == "left" else "right"
        )
        self._save_settings()

    def _save_settings(self):
        sp = self._settings_path()
        if not sp:
            return
        import json
        if not self._mod_loaded:
            # The logging toggle works before a mod is loaded. Do not replace
            # the saved table/file layout with an empty startup datasheet.
            data=self._read_settings()
            if 'performanceLogging' in self._settings:data['performanceLogging']=self._settings['performanceLogging']
            if 'yamlTextWrap' in self._settings:data['yamlTextWrap']=self._settings['yamlTextWrap']
            if 'yamlShowDefaults' in self._settings:data['yamlShowDefaults']=self._settings['yamlShowDefaults']
            if 'textPanelTheme' in self._settings:data['textPanelTheme']=self._settings['textPanelTheme']
            for key in ('loadCacheMode','loadWorkers'):
                if key in self._settings:data[key]=self._settings[key]
            sp.write_text(json.dumps(data,indent=2),encoding='utf-8')
            return
        data = dict(self._settings)
        data["selectedFiles"] = list(self._selected_paths())
        data.pop('selectedArmorFiles',None)
        mode = self._heatmap_mode()
        data["numericHeatmapMode"] = mode
        data["numericHeatmapEnabled"] = (mode != "off")

        hidden = []
        header = self.table.horizontalHeader()
        for i, col in enumerate(self._columns):
            saved_armor=getattr(self,'_armor_visibility_snapshots',{}).get(self.table,{})
            mode_hidden=getattr(getattr(self,"field_modes",None),"base_hidden",{})
            if mode_hidden.get(col.key,saved_armor.get(col.key,header.isSectionHidden(i))):
                hidden.append(col.key)
        data["hiddenColumns"] = hidden

        if self._columns:
            remembered_widths=getattr(getattr(self,'field_modes',None),'widths',{})
            data["columnWidths"] = {
                col.key: int(self.table.columnWidth(i) or remembered_widths.get(col.key,0) or data.get('columnWidths',{}).get(col.key,0))
                for i, col in enumerate(self._columns)
            }
            data["refColumnWidths"] = {
                col.key: int(self.ref_table.columnWidth(i))
                for i, col in enumerate(self._columns)
            }

        proxy = self.table.model()
        if self._columns:
            levels = []
            if hasattr(proxy, "getSortColumnsDetailed"):
                sort_levels = proxy.getSortColumnsDetailed()
            elif hasattr(proxy, "getSortColumns"):
                sort_levels = [(ci, order, False) for ci, order in proxy.getSortColumns()]
            else:
                sort_levels = []
            for level in sort_levels:
                ci, order = level[0], level[1]
                empty_last = bool(level[2]) if len(level) > 2 else False
                if 0 <= ci < len(self._columns):
                    levels.append({"columnKey": self._columns[ci].key,
                                   "order": order.value,
                                   "emptyLast": empty_last})
            if levels:
                data["sortLevels"] = levels
            else:
                data.pop("sortLevels", None)

        try:
            sp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            self._settings = data
        except Exception:
            pass

    def _sync_header_sort_indicator(self) -> None:
        proxy = self.table.model()
        if not hasattr(proxy, "getSortColumns"):
            return
        levels = (proxy.getSortColumnsDetailed()
                  if hasattr(proxy, "getSortColumnsDetailed")
                  else proxy.getSortColumns())
        header = self.table.horizontalHeader()
        header.blockSignals(True)
        try:
            if not levels:
                header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
                return
            ci, order = levels[-1][0], levels[-1][1]
            if 0 <= ci < len(self._columns):
                header.setSortIndicator(ci, order)
        finally:
            header.blockSignals(False)

    def _on_sort_levels_changed(self) -> None:
        # Header clicks are explicit sort actions, so the resulting order is fresh.
        self._sort_order_stale = False
        self._update_sort_status()
        self._schedule_settings_save()

    def _clear_sort(self) -> None:
        proxy = self.table.model()
        had_levels = bool(
            proxy.getSortColumns() if hasattr(proxy, "getSortColumns") else [])
        if hasattr(proxy, "sort"):
            proxy.sort(-1, Qt.SortOrder.AscendingOrder)
        self._sort_order_stale = False
        self._update_sort_status()
        if had_levels:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage("Sort cleared.", 4000)

    def _mark_sort_order_stale(self) -> None:
        proxy = self.table.model()
        levels = (proxy.getSortColumnsDetailed()
                  if hasattr(proxy, "getSortColumnsDetailed")
                  else proxy.getSortColumns() if hasattr(proxy, "getSortColumns") else [])
        if not levels:
            return
        self._sort_order_stale = True
        self._update_sort_status()

    @timed_action('refresh_rows')
    def _refresh_sorted_rows(self) -> None:
        proxy = self.table.model()
        state = self._capture_datasheet_selection_state()
        refreshed = False
        try:
            if hasattr(proxy, "refreshSort"):
                proxy.refreshSort()
                refreshed = True
            elif hasattr(proxy, "invalidate"):
                proxy.invalidate()
                refreshed = True
            self._sort_order_stale = False
            self._restore_datasheet_selection_state(state)
        finally:
            self._update_sort_status()
        if refreshed:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage("Rows refreshed using current sort.", 4000)

    def _update_sort_status(self):
        proxy = self.table.model()
        if not hasattr(proxy, "getSortColumns"):
            return
        self._sync_header_sort_indicator()
        sort_levels = (proxy.getSortColumnsDetailed()
                       if hasattr(proxy, "getSortColumnsDetailed")
                       else proxy.getSortColumns())
        if hasattr(self._model, "set_sort_header_levels"):
            self._model.set_sort_header_levels(sort_levels)
        active = bool(sort_levels)
        if not active:
            self._sort_order_stale = False
        self._sort_refresh_btn.setEnabled(active and bool(self._sort_order_stale))
        self._sort_refresh_btn.setStyleSheet(
            "font-weight:bold;" if active and self._sort_order_stale else "")
        self._sort_clear_btn.setEnabled(active)

    def _capture_datasheet_selection_state(self) -> dict:
        proxy = self.table.model()
        selection = self.table.selectionModel()
        cells: list[tuple[int, int]] = []
        if selection is not None:
            for proxy_index in selection.selectedIndexes():
                source_index = (proxy.mapToSource(proxy_index)
                                if hasattr(proxy, "mapToSource") else proxy_index)
                if source_index.isValid():
                    cells.append((source_index.row(), source_index.column()))
        current_cell = None
        current = self.table.currentIndex()
        if current.isValid():
            source_current = (proxy.mapToSource(current)
                              if hasattr(proxy, "mapToSource") else current)
            if source_current.isValid():
                current_cell = (source_current.row(), source_current.column())
        top_source_row = None
        top_index = self.table.indexAt(QPoint(1, 1))
        if top_index.isValid():
            source_top = (proxy.mapToSource(top_index)
                          if hasattr(proxy, "mapToSource") else top_index)
            if source_top.isValid():
                top_source_row = source_top.row()
        return {
            "cells": list(dict.fromkeys(cells)),
            "current": current_cell,
            "top_source_row": top_source_row,
        }

    def _restore_datasheet_selection_state(self, state: dict | None) -> None:
        if not state:
            return
        proxy = self.table.model()
        selection = self.table.selectionModel()
        if selection is None or proxy is None:
            return
        item_selection = QItemSelection()
        mapped_cells: list[QModelIndex] = []
        for source_row, source_col in state.get("cells", ()):
            if not (0 <= source_row < len(self._rows) and
                    0 <= source_col < len(self._columns)):
                continue
            source_index = self._model.index(source_row, source_col)
            proxy_index = (proxy.mapFromSource(source_index)
                           if hasattr(proxy, "mapFromSource") else source_index)
            if proxy_index.isValid():
                item_selection.select(proxy_index, proxy_index)
                mapped_cells.append(proxy_index)

        selection.blockSignals(True)
        try:
            selection.clearSelection()
            if not item_selection.isEmpty():
                selection.select(
                    item_selection, QItemSelectionModel.SelectionFlag.Select)
            current_cell = state.get("current")
            current_proxy = QModelIndex()
            if current_cell is not None:
                source_index = self._model.index(current_cell[0], current_cell[1])
                current_proxy = (proxy.mapFromSource(source_index)
                                 if hasattr(proxy, "mapFromSource") else source_index)
            if not current_proxy.isValid() and mapped_cells:
                current_proxy = mapped_cells[0]
            if current_proxy.isValid():
                selection.setCurrentIndex(
                    current_proxy, QItemSelectionModel.SelectionFlag.NoUpdate)
        finally:
            selection.blockSignals(False)

        top_source_row = state.get("top_source_row")
        if isinstance(top_source_row, int) and 0 <= top_source_row < len(self._rows):
            top_proxy = proxy.mapFromSource(self._model.index(top_source_row, 0))
            if top_proxy.isValid():
                self.table.scrollTo(top_proxy, QTableView.ScrollHint.PositionAtTop)
        current = self.table.currentIndex()
        if current.isValid():
            self.table.scrollTo(current, QTableView.ScrollHint.EnsureVisible)
        self._delegate.refresh_selection()
        self._on_row_selected(QItemSelection(), QItemSelection())

    def _on_batch_edit_started(self, _cells) -> None:
        if not self._batch_edit_in_progress:
            self._batch_selection_state = self._capture_datasheet_selection_state()
            self._batch_changed_rows.clear()
            self._batch_changed_keys.clear()
        self._batch_edit_in_progress = True
        proxy = self.table.model()
        if hasattr(proxy, "setDynamicSortFilter"):
            proxy.setDynamicSortFilter(False)

    def _on_batch_edit_finished(self, changed_cells) -> None:
        proxy = self.table.model()
        state = self._batch_selection_state
        try:
            changed_rows = set(self._batch_changed_rows)
            changed_rows.update(int(row) for row, _col in (changed_cells or ()))
            if changed_rows:
                # Resolve destinations and refresh derived/read-only consumers
                # once after every cell in the transaction has been written.
                self._auto_assign_unresolved_source_targets(changed_rows)
                changed_keys = set(self._batch_changed_keys)
                for _row, col_idx in (changed_cells or ()):
                    if 0 <= int(col_idx) < len(self._columns):
                        changed_keys.add(self._columns[int(col_idx)].key)
                self._process_model_change_dependencies(changed_rows, changed_keys)
                self._finalize_model_change_refresh(changed_rows, changed_keys)
                session = getattr(self, "_project_session", None)
                if session and "armor" in changed_keys:
                    session.refresh_armor(changed_rows)
                self._mark_sort_order_stale()
            if hasattr(proxy, "setDynamicSortFilter"):
                proxy.setDynamicSortFilter(False)
            self._restore_datasheet_selection_state(state)
        finally:
            if hasattr(proxy, "setDynamicSortFilter"):
                proxy.setDynamicSortFilter(False)
            self._batch_selection_state = None
            self._batch_edit_in_progress = False
            self._batch_changed_rows.clear()
            self._batch_changed_keys.clear()
        if (self._source_target_drawer.isVisible()
                and (self._source_locations_full_dirty or self._source_locations_dirty_rows)):
            self._source_locations_refresh_timer.start()

    # ═══════════════════════════════════════════════════════════════════════════
    # Duplicate-key safety
    # ═══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _lf_has_duplicate_keys(lf) -> bool:
        return bool(getattr(lf, "has_duplicate_keys", False))

    def _duplicate_key_files_for_paths(self, paths: set[str] | None = None) -> list:
        """Return loaded files marked unsafe because they had duplicate YAML keys.

        If *paths* is provided, only files in that path set are considered.
        """
        result = []
        for lf in self._loaded_files:
            if paths is not None and lf.path not in paths:
                continue
            if self._lf_has_duplicate_keys(lf):
                result.append(lf)
        return result

    @staticmethod
    def _short_duplicate_key_summary(lf) -> str:
        warning = getattr(lf, "duplicate_key_warning", "") or ""
        lines = [line.strip() for line in warning.splitlines() if line.strip()]

        # Prefer the most useful ruamel diagnostic lines if present.
        useful = []
        for line in lines:
            if ("found duplicate key" in line or
                    line.startswith("Line ") or
                    line.startswith("File:")):
                useful.append(line)
        detail = " — ".join(useful[:2]) if useful else "duplicate YAML key"
        return f"{Path(lf.path).name}: {detail}"

    def _warn_duplicate_key_files_on_load(self) -> None:
        dupes = self._duplicate_key_files_for_paths()
        if not dupes:
            return

        names = "\n".join(f"• {self._short_duplicate_key_summary(lf)}" for lf in dupes[:12])
        if len(dupes) > 12:
            names += f"\n• … and {len(dupes) - 12} more"

        from ..io.yaml_io import ROUNDTRIP_PATCH_VERSION

        QMessageBox.warning(
            self,
            "Duplicate YAML keys loaded",
            "Some ruleset files contain duplicate YAML keys. They were loaded so "
            "you can inspect the mod.\n\n"
            "TEMPORARY TESTING MODE: saves and force-saves are currently allowed "
            "even for files with duplicate keys, so you can stress-test YAML "
            f"round-trip formatting. {ROUNDTRIP_PATCH_VERSION} attempts to "
            "reinsert raw duplicate-key blocks after dump, but this should "
            "still be used only on disposable copies, not for normal editing.\n\n"
            "Full duplicate-key diagnostics were printed in the command shell.\n\n"
            f"{names}",
        )

    def _block_save_for_duplicate_key_files(self, files: list, action: str) -> bool:
        """Temporarily warn but do NOT cancel duplicate-key saves.

        TESTING MODE ONLY.  This lets force-save continue across malformed
        third-party mods so round-trip formatting issues can be found.
        The current round-trip save layer attempts to reinsert raw duplicate-key
        blocks that ruamel drops after loading with allow_duplicate_keys=True.
        This is a testing aid, not a guarantee for normal editing.  Full
        diagnostics are printed to the command shell.

        Return value remains False so existing call sites continue saving.
        """
        if not files:
            return False

        names = "\n".join(f"• {self._short_duplicate_key_summary(lf)}" for lf in files[:12])
        if len(files) > 12:
            names += f"\n• … and {len(files) - 12} more"

        print("\n" + "=" * 72)
        print("TEMPORARY SAVE ALLOWED DESPITE DUPLICATE YAML KEYS")
        print("=" * 72)
        print(f"Action: {action}")
        from ..io.yaml_io import ROUNDTRIP_PATCH_VERSION
        print(f"WARNING: {ROUNDTRIP_PATCH_VERSION} will attempt duplicate-key raw-block reinsertion, but this is still disposable-copy test mode.")
        print("Use this mode only for force-save formatting tests on disposable copies.")
        for lf in files:
            print(f"\nFile: {lf.path}")
            warning = getattr(lf, "duplicate_key_warning", "") or "duplicate YAML key"
            print(warning)
        print("=" * 72 + "\n")

        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(
                f"TEMPORARY TEST MODE: {action} allowed despite "
                f"duplicate YAML keys in {len(files)} file(s)."
            )

        return False

    def _selected_datasheet_source_location_cells(self) -> list[tuple[int, str]]:
        """Return applicable Source Locations targets from the persistent Datasheet selection."""
        return self._source_location_assignable_cells(self._selected_edit_cells())

    def _source_location_hotkey_empty_status(self) -> None:
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage("No applicable Datasheet cell is selected for Source Locations.")

    def _hotkey_add_to_source_locations(self) -> None:
        cells = self._selected_datasheet_source_location_cells()
        if not cells:
            self._source_location_hotkey_empty_status()
            return
        self._add_to_source_locations(cells)

    def _hotkey_change_source_location(self) -> None:
        cells = self._selected_datasheet_source_location_cells()
        if not cells:
            self._source_location_hotkey_empty_status()
            return
        self._change_source_location_now(cells)

    def _show_datasheet_source_location_menu(self, pos: QPoint) -> None:
        # Source-location commands use the field that was actually right-clicked
        # without changing the Datasheet's persistent selection. This keeps
        # repeated right-click Add/Change operations independent from the last
        # left-clicked cell instead of appearing to freeze after one use.
        source_cells: list[tuple[int, str]] = []
        index = self.table.indexAt(pos)
        if index.isValid():
            try:
                source_index = self.table.model().mapToSource(index)
            except Exception:
                source_index = index
            if (source_index.isValid()
                    and 0 <= source_index.column() < len(self._columns)):
                key = self._columns[source_index.column()].key
                source_cells = self._source_location_assignable_cells(
                    [(source_index.row(), key)])
        if not source_cells:
            source_cells = self._source_location_assignable_cells(self._selected_edit_cells())
        selected_changes = self._selected_datasheet_change_cells()
        all_changes = self._all_pending_change_cells()
        if not source_cells and not selected_changes and not all_changes and not index.isValid():
            return
        menu = QMenu(self.table)
        from .clipboard_actions import add_actions
        add_actions(menu,self.table,index)
        from .relationship_navigation import add_links
        at=self.table.indexAt(pos)
        if at.isValid() and hasattr(self,"_project_session"):
            src=self._proxy.mapToSource(at);r=self._rows[src.row()];key=self._columns[src.column()].key
            sec="armors" if key.startswith("_armor.") else "units"
            add_links(menu,self._project_session,self.window(),sec,str(r.get("armor" if sec=="armors" else "type","")),key[7:] if sec=="armors" else key)
        # Display the same registry-defined shortcuts used by the live keyboard
        # actions without registering duplicate context-menu shortcuts. The menu
        # command keeps its right-click-cell targeting semantics.
        change_now = menu.addAction(
            f"Change Source Location…\t{_shortcut_text('change_source_location')}")
        add_later = menu.addAction(
            f"Add to Source Locations\t{_shortcut_text('add_source_locations')}")
        change_now.setEnabled(bool(source_cells))
        add_later.setEnabled(bool(source_cells))
        menu.addSeparator()
        discard_selected = menu.addAction("Discard Selected Changes")
        discard_selected.setEnabled(bool(selected_changes))
        discard_all = menu.addAction("Discard All Changes")
        discard_all.setEnabled(bool(all_changes))
        menu.addSeparator()
        previous_dirty = menu.addAction("Previous Dirty Cell")
        next_dirty = menu.addAction("Next Dirty Cell")
        previous_dirty.setShortcut(_shortcut_sequence("previous_dirty"))
        next_dirty.setShortcut(_shortcut_sequence("next_dirty"))
        has_dirty = bool(self._dirty_change_cells())
        previous_dirty.setEnabled(has_dirty)
        next_dirty.setEnabled(has_dirty)
        for action,callback in ((change_now,lambda:self._change_source_location_now(source_cells)),(add_later,lambda:self._add_to_source_locations(source_cells)),(discard_selected,self._discard_selected_datasheet_changes),(discard_all,self._discard_all_changes),(previous_dirty,lambda:self._navigate_dirty_change(-1)),(next_dirty,lambda:self._navigate_dirty_change(1))):
            action.triggered.connect(lambda _=False,fn=callback:fn())
        menu.exec(self.table.viewport().mapToGlobal(pos));menu.deleteLater()

    def _add_to_source_locations(self, cells: list[tuple[int, str]]) -> None:
        cells = self._source_location_assignable_cells(cells)
        target_changed = self._ensure_source_location_default_targets(cells)
        changed_cells: list[tuple[int, int]] = []
        for row_idx, key in cells:
            row = self._rows[row_idx]
            pins = row.setdefault("_source_location_pins", set())
            was_pinned = key in pins
            if not was_pinned:
                pins.add(key)
            self._capture_source_location_initial_state(row_idx, key)
            col_idx = self._column_index_for_key(key)
            if col_idx is not None and (not was_pinned or target_changed):
                changed_cells.append((row_idx, col_idx))
        if not changed_cells:
            return
        self._processing_model_dependencies = True
        try:
            self._model._emit_target_batch(changed_cells)
        finally:
            self._processing_model_dependencies = False
        self._queue_source_locations_refresh({row for row, _col in changed_cells})
        self._update_change_action_buttons()
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(
                f"Added {len(changed_cells)} field(s) to Source Locations.")

    def _remove_selected_source_location_pins(self) -> None:
        selected = self._selected_source_target_drawer_cells()
        changed_cells: list[tuple[int, int]] = []
        affected_rows: set[int] = set()
        for row_idx, key in selected:
            if not (0 <= row_idx < len(self._rows)):
                continue
            pins = self._rows[row_idx].setdefault("_source_location_pins", set())
            if key not in pins:
                continue
            pins.discard(key)
            row = self._rows[row_idx]
            if not any((
                    key in (row.get("_edited_keys") or {}),
                    key in (row.get("_deleted_keys") or {}),
                    key in (row.get("_source_placements") or {}),
                    key in (row.get("_source_only_keys") or set()),
            )):
                # A commit marker / inferred pre-edit target has meaning only
                # while a field still has a visible pin or an actual operation.
                row.setdefault("_source_committed_keys", set()).discard(key)
                if not str((row.get("_original_field_sources") or {}).get(key) or ""):
                    row.setdefault("_preferred_targets", {}).pop(key, None)
            affected_rows.add(row_idx)
            col_idx = self._column_index_for_key(key)
            if col_idx is not None:
                changed_cells.append((row_idx, col_idx))
        if changed_cells:
            self._processing_model_dependencies = True
            try:
                self._model._emit_target_batch(changed_cells)
            finally:
                self._processing_model_dependencies = False
        if affected_rows:
            self._queue_source_locations_refresh(affected_rows)
            self._update_change_action_buttons()

    def _source_occurrence_display(self, path: str, node, base_display: str) -> tuple[str, int | None]:
        if not path or node is None:
            return base_display, None
        info = self._build_source_placement_profiles().get("occurrences", {}).get(
            (path, id(node)))
        if not isinstance(info, dict):
            return base_display, None
        occurrence = int(info.get("occurrence") or 0)
        if int(info.get("count") or 1) <= 1:
            return base_display, occurrence
        start = int(info.get("start") or 0)
        end = int(info.get("end") or start)
        line_text = f"lines {start}–{end}" if end != start else f"line {start}"
        return f"{base_display} · occurrence {occurrence + 1} · {line_text}", occurrence

    def _source_location_contexts(self, cells: list[tuple[int, str]]) -> list[dict]:
        contexts: list[dict] = []
        for row_idx, key in self._source_location_assignable_cells(cells):
            row = self._rows[row_idx]
            current_path = str((row.get("_original_field_sources") or {}).get(key)
                               or (row.get("_field_sources") or {}).get(key) or "")
            target_path = self._source_target_current_path(row_idx, key) or current_path
            source_node = ((row.get("_original_field_source_nodes") or {}).get(key)
                           or (row.get("_field_source_nodes") or {}).get(key))
            current_display = (self._target_path_display(current_path)
                               if current_path else "No explicit source")
            current_display, source_occurrence = self._source_occurrence_display(
                current_path, source_node, current_display)
            contexts.append({
                "row_idx": row_idx,
                "key": key,
                "unit_type": str(row.get("type") or ""),
                "current_path": current_path,
                "current_display": current_display,
                "source_occurrence": source_occurrence,
                "target_path": target_path,
                "target_display": (self._target_path_display(target_path)
                                   if target_path else "Unresolved"),
                "placement": dict((row.get("_source_placements") or {}).get(key) or {}),
                "source_node": source_node,
            })
        return contexts

    @staticmethod
    def _source_ruleset_relative(relative_path: str) -> str:
        parts = [part for part in str(relative_path or "").replace("\\", "/").split("/") if part]
        if parts and parts[0].casefold() == "ruleset":
            parts = parts[1:]
        return "/".join(parts)

    def _source_explorer_visible_relative(self, info: Mapping) -> str:
        parts = [part for part in str(
            info.get("relative_path") or info.get("filename") or ""
        ).replace("\\", "/").split("/") if part]
        hidden_roots = {
            str(info.get("mod_id") or "").casefold(),
            str(info.get("mod_name") or "").casefold(),
            "ruleset",
        }
        while parts and parts[0].casefold() in hidden_roots:
            parts.pop(0)
        return "/".join(parts)

    @staticmethod
    def _node_start_line(node) -> int:
        try:
            return int(node.lc.line) + 1
        except Exception:
            return 0

    @classmethod
    def _node_end_line(cls, node) -> int:
        end = cls._node_start_line(node)
        if isinstance(node, Mapping):
            for key, value in node.items():
                try:
                    end = max(end, int(node.lc.key(key)[0]) + 1)
                except Exception:
                    pass
                if isinstance(value, (Mapping, list, tuple)):
                    end = max(end, cls._node_end_line(value))
        elif isinstance(node, (list, tuple)):
            for index, value in enumerate(node):
                if isinstance(value, (Mapping, list, tuple)):
                    end = max(end, cls._node_end_line(value))
                else:
                    try:
                        end = max(end, int(node.lc.item(index)[0]) + 1)
                    except Exception:
                        pass
        return end

    @classmethod
    def _sequence_entry_line_range(cls, seq, index: int) -> tuple[int, int]:
        node = seq[index]
        start = cls._node_start_line(node)
        end = max(start, cls._node_end_line(node))
        for next_index in range(index + 1, len(seq)):
            next_start = cls._node_start_line(seq[next_index])
            if next_start:
                end = max(end, next_start - 1)
                break
        return start, end

    @staticmethod
    def _compact_yaml_value(value) -> str:
        if isinstance(value, Mapping):
            return "{…}" if value else "{}"
        if isinstance(value, (list, tuple)):
            return f"[{len(value)} item{'s' if len(value) != 1 else ''}]"
        text = "~" if value is None else str(value).replace("\n", " ↵ ")
        return text if len(text) <= 72 else text[:69] + "…"

    @timed_action('load.placement_profiles')
    def _build_source_placement_profiles(self) -> dict:
        if self._source_placement_profile_cache is not None:
            return self._source_placement_profile_cache
        profiles = {
            "file": {}, "folder": {}, "mod": {}, "global": {},
            "entries": {},
            "occurrences": {},
            "path_info": {str(info.get("path") or ""): info
                          for info in self._source_target_file_infos()},
        }

        def add(scope_map: dict, scope_key, parent_key: str, keys: list[str]) -> None:
            parent_map = scope_map.setdefault(scope_key, {}).setdefault(parent_key, {})
            for pos, key in enumerate(keys):
                record = parent_map.setdefault(key, {"before": {}, "after": {}})
                for prior_pos, prior in enumerate(keys[:pos]):
                    weight = 1.0 / max(1, pos - prior_pos)
                    record["before"][prior] = record["before"].get(prior, 0.0) + weight
                for later_pos, later in enumerate(keys[pos + 1:], start=pos + 1):
                    weight = 1.0 / max(1, later_pos - pos)
                    record["after"][later] = record["after"].get(later, 0.0) + weight

        for loaded in self._loaded_files:
            path = str(getattr(loaded, "path", "") or "")
            doc = getattr(loaded, "doc", None)
            units = doc.get("units") if isinstance(doc, Mapping) else None
            if not isinstance(units, list):
                continue
            info = profiles["path_info"].get(path, {})
            mod_id = str(info.get("mod_id") or getattr(loaded, "mod_id", "") or "")
            relative = self._source_ruleset_relative(str(info.get("relative_path") or ""))
            folder = Path(relative).parent.as_posix()
            if folder == ".":
                folder = ""
            type_totals: dict[str, int] = {}
            for candidate in units:
                if isinstance(candidate, Mapping):
                    candidate_type = str(candidate.get("type") or "")
                    type_totals[candidate_type] = type_totals.get(candidate_type, 0) + 1
            type_occurrences: dict[str, int] = {}
            for unit_index, node in enumerate(units):
                if not isinstance(node, Mapping):
                    continue
                node_type = str(node.get("type") or "")
                occurrence = type_occurrences.get(node_type, 0)
                type_occurrences[node_type] = occurrence + 1
                start, end = self._sequence_entry_line_range(units, unit_index)
                profiles["occurrences"][(path, id(node))] = {
                    "occurrence": occurrence,
                    "count": type_totals.get(node_type, 1),
                    "start": start,
                    "end": end,
                }
                keys = [str(key) for key in node.keys() if str(key) != "type"]
                stats = node.get("stats")
                stat_keys = [str(key) for key in stats.keys()] if isinstance(stats, Mapping) else []
                profiles["entries"].setdefault(path, []).append({
                    "": tuple(keys),
                    "stats": tuple(stat_keys),
                })
                scopes = (
                    (profiles["file"], path),
                    (profiles["folder"], (mod_id, folder)),
                    (profiles["mod"], mod_id),
                    (profiles["global"], "all"),
                )
                for scope_map, scope_key in scopes:
                    add(scope_map, scope_key, "", keys)
                if stat_keys:
                    for scope_map, scope_key in scopes:
                        add(scope_map, scope_key, "stats", stat_keys)
        self._source_placement_profile_cache = profiles
        return profiles

    def _automatic_source_key_placement(self, node, key: str, target_path: str,
                                        *, parent_key: str = "",
                                        unit_occurrence: int = 0) -> dict:
        container = node.get(parent_key) if parent_key else node
        if not isinstance(container, Mapping):
            existing: list[str] = []
        else:
            existing = [str(name) for name in container.keys() if str(name) != key]
        if not parent_key and "type" in existing:
            # type is not a legal predecessor choice; unit keys always remain after it.
            existing_without_type = [name for name in existing if name != "type"]
        else:
            existing_without_type = list(existing)
        current_keys = [str(name) for name in container.keys()] if isinstance(container, Mapping) else []
        if key in current_keys:
            current_index = current_keys.index(key)
            reduced = [name for name in current_keys if name != key]
            before = reduced[current_index] if current_index < len(reduced) else ""
            after = reduced[current_index - 1] if current_index > 0 else ""
            return {
                "kind": "key", "parent": parent_key, "index": current_index,
                "before_key": before, "after_key": after,
                "unit_occurrence": unit_occurrence, "automatic": True,
                "basis": "current physical position",
            }

        profiles = self._build_source_placement_profiles()

        # Prefer the layout of the closest comparable physical entry in the
        # destination file. Similarity is measured by shared physical keys; the
        # nearest usable predecessor/successor around the missing key breaks ties.
        target_keys = set(existing_without_type)
        similar_candidates: list[tuple[int, int, int, str, str]] = []
        for entry_index, entry in enumerate(profiles.get("entries", {}).get(target_path, [])):
            reference = [str(name) for name in entry.get(parent_key, ())]
            if key not in reference:
                continue
            shared_count = len(target_keys.intersection(name for name in reference if name != key))
            if shared_count <= 0:
                continue
            key_pos = reference.index(key)
            predecessor = next(
                ((key_pos - pos, name) for pos, name in reversed(list(enumerate(reference[:key_pos])))
                 if name in existing_without_type),
                None)
            successor = next(
                ((pos - key_pos, name) for pos, name in enumerate(reference[key_pos + 1:], start=key_pos + 1)
                 if name in existing_without_type),
                None)
            if predecessor is not None:
                distance, anchor = predecessor
                similar_candidates.append(
                    (shared_count, -distance, -entry_index, "after", anchor))
            if successor is not None:
                distance, anchor = successor
                similar_candidates.append(
                    (shared_count, -distance, -entry_index, "before", anchor))
        if similar_candidates:
            _shared, _distance, _entry, relation, anchor = max(similar_candidates)
            if relation == "after":
                index = existing.index(anchor) + 1
                before = existing[index] if index < len(existing) else ""
                after = anchor
            else:
                index = existing.index(anchor)
                if not parent_key and index == 0 and existing and existing[0] == "type":
                    index = 1
                before = existing[index] if index < len(existing) else ""
                after = existing[index - 1] if index > 0 else ""
            return {
                "kind": "key", "parent": parent_key, "index": index,
                "before_key": before, "after_key": after,
                "unit_occurrence": unit_occurrence, "automatic": True,
                "basis": "closest similar entry in this file",
            }

        info = profiles["path_info"].get(target_path, {})
        mod_id = str(info.get("mod_id") or "")
        relative = self._source_ruleset_relative(str(info.get("relative_path") or ""))
        folder = Path(relative).parent.as_posix()
        if folder == ".":
            folder = ""
        scopes = (
            (profiles["file"], target_path, "similar entries in this file"),
            (profiles["folder"], (mod_id, folder), "entries in this folder"),
            (profiles["mod"], mod_id, "entries in this mod"),
            (profiles["global"], "all", "loaded ruleset entries"),
        )
        for scope_map, scope_key, basis in scopes:
            record = scope_map.get(scope_key, {}).get(parent_key, {}).get(key)
            if not record:
                continue
            before_candidates = [(score, name) for name, score in record["before"].items()
                                 if name in existing_without_type]
            if before_candidates:
                _score, anchor = max(before_candidates)
                index = existing.index(anchor) + 1
                before = existing[index] if index < len(existing) else ""
                return {
                    "kind": "key", "parent": parent_key, "index": index,
                    "before_key": before, "after_key": anchor,
                    "unit_occurrence": unit_occurrence, "automatic": True,
                    "basis": basis,
                }
            after_candidates = [(score, name) for name, score in record["after"].items()
                                if name in existing_without_type]
            if after_candidates:
                _score, anchor = max(after_candidates)
                index = existing.index(anchor)
                after = existing[index - 1] if index > 0 else ""
                if not parent_key and index == 0 and existing and existing[0] == "type":
                    index = 1
                    after = "type"
                return {
                    "kind": "key", "parent": parent_key, "index": index,
                    "before_key": anchor, "after_key": after,
                    "unit_occurrence": unit_occurrence, "automatic": True,
                    "basis": basis,
                }

        if parent_key == "stats":
            order = ["tu", "stamina", "health", "bravery", "reactions", "firing",
                     "throwing", "strength", "psiStrength", "psiSkill", "melee", "mana"]
            rank = order.index(key) if key in order else len(order)
            index = next((pos for pos, name in enumerate(existing)
                          if name in order and order.index(name) > rank), len(existing))
        else:
            schema_order: list[str] = []
            for column in UNIT_COLUMNS:
                name = "stats" if column.key.startswith("stats.") else str(column.key)
                if name.startswith("_") or name in schema_order:
                    continue
                schema_order.append(name)
            rank = schema_order.index(key) if key in schema_order else len(schema_order)
            index = next((pos for pos, name in enumerate(existing)
                          if name in schema_order and schema_order.index(name) > rank), len(existing))
            if "type" in existing:
                index = max(1, index)
        return {
            "kind": "key", "parent": parent_key, "index": index,
            "before_key": existing[index] if index < len(existing) else "",
            "after_key": existing[index - 1] if index > 0 else "",
            "unit_occurrence": unit_occurrence, "automatic": True,
            "basis": "editor schema fallback",
        }

    def _projected_pending_entry_key_plan(
            self, row_idx: int, key: str, target_path: str,
            entry_placement: dict | None) -> dict:
        """Show later fields as key insertions inside a pending new unit entry.

        Projected rows carry line numbers even though the entry is not yet on
        disk. The projection is recomputed from the pending entry as keys are
        added/removed so Source Locations never shows blank Line(s) for these
        inner Insert Key operations.
        """
        pending_keys = self._pending_new_entry_keys(row_idx, target_path)
        if not pending_keys or key not in pending_keys:
            return {}
        creator = self._pending_new_entry_creator_key(row_idx, target_path)
        if not creator or key == creator:
            return {}
        entry_placement = dict(entry_placement or {})
        if not entry_placement:
            return {}

        parent_key = "stats" if key.startswith("stats.") else ""
        physical_key = key[6:] if parent_key else key

        def top_name(flat_key: str) -> str:
            return "stats" if flat_key.startswith("stats.") else str(flat_key)

        schema_order: list[str] = []
        for column in UNIT_COLUMNS:
            name = "stats" if column.key.startswith("stats.") else str(column.key)
            if name.startswith("_") or name in schema_order:
                continue
            schema_order.append(name)

        def canonical_index(existing: list[str], wanted: str, order: list[str]) -> int:
            rank = order.index(wanted) if wanted in order else len(order)
            for pos, name in enumerate(existing):
                if name == "type":
                    continue
                if name in order and order.index(name) > rank:
                    return max(1 if "type" in existing else 0, pos)
            return len(existing)

        def projected_entry_line() -> int:
            try:
                line = int(entry_placement.get("projected_line") or 1)
            except (TypeError, ValueError):
                line = 1
            if bool(entry_placement.get("blank_row_above_entry")):
                line += 1
            return max(1, line)

        entry_line = projected_entry_line()
        other_top: list[str] = ["type"]
        for pending_key in pending_keys:
            if pending_key == key or pending_key.startswith("_comment."):
                continue
            name = top_name(pending_key)
            if name not in other_top:
                other_top.append(name)

        stat_order = ["tu", "stamina", "health", "bravery", "reactions", "firing",
                      "throwing", "strength", "psiStrength", "psiSkill", "melee", "mana"]
        pending_stats = [pending[6:] for pending in pending_keys
                         if pending != key and pending.startswith("stats.")]
        pending_stats.sort(key=lambda name: (
            stat_order.index(name) if name in stat_order else len(stat_order), name.casefold()))

        def top_layout(existing_names: list[str]) -> tuple[dict[str, int], int]:
            """Return projected start line for each top key and line after entry."""
            lines: dict[str, int] = {}
            line = entry_line
            for name in existing_names:
                lines[name] = line
                line += 1
                if name == "stats":
                    line += len(pending_stats)
            return lines, line

        rows: list[dict] = []
        if parent_key:
            existing_stats = list(pending_stats)
            container_existing = [name for name in other_top if name != "stats"]
            container_index = canonical_index(container_existing, "stats", schema_order)
            top_with_stats = list(container_existing)
            top_with_stats.insert(container_index, "stats")
            top_lines, _end_line = top_layout(top_with_stats)
            stats_line = top_lines.get("stats", entry_line + max(1, container_index))
            rows.append({"text": "stats:", "line": str(stats_line), "placement": None,
                         "heading": True, "tooltip": "Projected pending mapping"})
            default_index = canonical_index(existing_stats, physical_key, stat_order)
            candidate_indices = list(range(0, len(existing_stats) + 1))
            container_placement = {
                "kind": "key", "parent": "", "index": container_index,
                "before_key": (container_existing[container_index]
                               if container_index < len(container_existing) else ""),
                "after_key": (container_existing[container_index - 1]
                              if container_index > 0 else ""),
                "unit_occurrence": 0, "entry_placement": dict(entry_placement),
                "automatic": True, "basis": "pending destination entry",
            }
            for gap_index in candidate_indices:
                projected_line = stats_line + 1 + gap_index
                placement = {
                    "kind": "key", "parent": "stats", "index": gap_index,
                    "before_key": (existing_stats[gap_index]
                                   if gap_index < len(existing_stats) else ""),
                    "after_key": (existing_stats[gap_index - 1]
                                  if gap_index > 0 else ""),
                    "unit_occurrence": 0,
                    "entry_placement": dict(entry_placement),
                    "container_placement": dict(container_placement),
                    "projected_line": str(projected_line),
                    "automatic": gap_index == default_index,
                    "basis": "pending destination entry",
                }
                rows.append({"text": "top of stats" if gap_index == 0 else "────────",
                             "line": str(projected_line), "placement": placement, "gap": True})
                if gap_index < len(existing_stats):
                    rows.append({"text": existing_stats[gap_index],
                                 "line": str(projected_line),
                                 "placement": None, "heading": False,
                                 "tooltip": "Projected pending key"})
            default = next((dict(row["placement"]) for row in rows
                            if isinstance(row.get("placement"), dict)
                            and row["placement"].get("automatic")), None)
            return {"default": default, "pending_text": f"stats: {physical_key}",
                    "rows": rows, "projected_entry": True}

        existing = list(other_top)
        top_lines, end_line = top_layout(existing)
        default_index = canonical_index(existing, physical_key, schema_order)
        for gap_index in range(1, len(existing) + 1):
            anchor = existing[gap_index - 1]
            anchor_line = top_lines.get(anchor, entry_line)
            rows.append({"text": anchor, "line": str(anchor_line), "placement": None,
                         "heading": anchor == "type",
                         "tooltip": "Projected pending entry"})
            if gap_index < len(existing):
                projected_line = top_lines.get(existing[gap_index], anchor_line + 1)
            else:
                projected_line = end_line
            placement = {
                "kind": "key", "parent": "", "index": gap_index,
                "before_key": existing[gap_index] if gap_index < len(existing) else "",
                "after_key": anchor,
                "unit_occurrence": 0,
                "entry_placement": dict(entry_placement),
                "projected_line": str(projected_line),
                "automatic": gap_index == default_index,
                "basis": "pending destination entry",
            }
            rows.append({"text": "────────", "line": str(projected_line),
                         "placement": placement, "gap": True})
        default = next((dict(row["placement"]) for row in rows
                        if isinstance(row.get("placement"), dict)
                        and row["placement"].get("automatic")), None)
        return {"default": default, "pending_text": physical_key,
                "rows": rows, "projected_entry": True}

    def _source_placement_plan(self, context: dict, target_path: str) -> dict:
        """Build a physical placement preview using true insertion gaps."""
        target_canonical = self._canonical_source_path(target_path)
        loaded = next((lf for lf in self._loaded_files
                       if self._canonical_source_path(
                           str(getattr(lf, "path", "") or "")) == target_canonical), None)
        if loaded is None or not isinstance(getattr(loaded, "doc", None), Mapping):
            return {"message": "The selected loaded file is unavailable."}
        doc = loaded.doc
        row_idx = int(context.get("row_idx", -1))
        key = str(context.get("key") or "")
        unit_type = str(context.get("unit_type") or "")
        if not (0 <= row_idx < len(self._rows)) or not key or not unit_type:
            return {"message": "The selected field is unavailable."}

        def physical(text: str, line: str = "", *, heading: bool = False,
                     tooltip: str = "") -> dict:
            return {"text": text, "line": line, "placement": None,
                    "heading": heading, "tooltip": tooltip}

        raw_lines = str(getattr(loaded, "raw_text", "") or "").splitlines()

        def gap(placement: dict, line: str = "", *, label: str = "────────") -> dict:
            enriched = dict(placement or {})
            if line:
                enriched["projected_line"] = str(line)
                try:
                    line_no = max(1, int(str(line).split("–", 1)[0]))
                except (TypeError, ValueError):
                    line_no = 0
                if line_no:
                    nearby = []
                    if line_no - 2 >= 0 and line_no - 2 < len(raw_lines):
                        nearby.append(raw_lines[line_no - 2])
                    if line_no - 1 >= 0 and line_no - 1 < len(raw_lines):
                        nearby.append(raw_lines[line_no - 1])
                    enriched["existing_blank_above"] = any(
                        not str(candidate).strip() for candidate in nearby)
            return {"text": label, "line": line, "placement": enriched, "gap": True}

        def key_line(container, key_name: str, fallback: int) -> int:
            try:
                return int(container.lc.key(key_name)[0]) + 1
            except Exception:
                return fallback

        units = doc.get("units")
        if units is not None and not isinstance(units, list):
            return {"message": "The selected file has a non-list units: section."}

        matches = [] if units is None else [
            (index, node) for index, node in enumerate(units)
            if isinstance(node, Mapping) and str(node.get("type") or "") == unit_type]
        if not matches:
            if units is None:
                try:
                    last_line = max(1, str(getattr(loaded, "raw_text", "") or "").count("\n") + 1)
                except Exception:
                    last_line = 1
                top = {
                    "kind": "section", "section_position": "top", "unit_index": 0,
                    "automatic": False, "basis": "top of file",
                }
                bottom = {
                    "kind": "section", "section_position": "bottom", "unit_index": 0,
                    "automatic": True, "basis": "bottom of file",
                }
                entry_plan = {
                    "default": bottom,
                    "pending_text": f"units: {unit_type}",
                    "rows": [
                        gap(top, "1", label="top of file"),
                        gap(bottom, str(last_line + 1), label="bottom of file"),
                    ],
                }
            else:
                new_rows: list[dict] = []
                try:
                    units_line = int(doc.lc.key("units")[0]) + 1
                except Exception:
                    units_line = 1
                new_rows.append(physical("units:", str(units_line), heading=True))
                first_type = (str(units[0].get("type") or "<unnamed>")
                              if units and isinstance(units[0], Mapping) else "")
                first = {
                    "kind": "unit", "unit_index": 0,
                    "before_type": first_type, "after_type": "", "automatic": not units,
                    "basis": "start of units sequence",
                }
                first_line = (self._sequence_entry_line_range(units, 0)[0]
                              if units else units_line + 1)
                new_rows.append(gap(first, str(first_line)))
                default = first if not units else None
                for index, node in enumerate(units):
                    start_line, end_line = self._sequence_entry_line_range(units, index)
                    name = (str(node.get("type") or "<unnamed>")
                            if isinstance(node, Mapping) else "<non-mapping>")
                    new_rows.append(physical(
                        name,
                        f"{start_line}–{end_line}" if end_line != start_line else str(start_line)))
                    next_type = ""
                    next_line = end_line + 1
                    if index + 1 < len(units):
                        next_node = units[index + 1]
                        if isinstance(next_node, Mapping):
                            next_type = str(next_node.get("type") or "<unnamed>")
                        next_line = self._sequence_entry_line_range(units, index + 1)[0]
                    placement = {
                        "kind": "unit", "unit_index": index + 1,
                        "before_type": next_type, "after_type": name,
                        "automatic": index == len(units) - 1,
                        "basis": "end of existing units sequence" if index == len(units) - 1
                                 else "selected unit gap",
                    }
                    new_rows.append(gap(placement, str(next_line)))
                    if index == len(units) - 1:
                        default = placement
                entry_plan = {"default": default, "pending_text": unit_type, "rows": new_rows}

            creator = self._pending_new_entry_creator_key(row_idx, target_path)
            if creator and key != creator:
                creator_placement = dict(
                    (self._rows[row_idx].get("_source_placements") or {}).get(creator) or {})
                if str(creator_placement.get("kind") or "") not in {"unit", "section"}:
                    creator_placement = dict(entry_plan.get("default") or {})
                projected = self._projected_pending_entry_key_plan(
                    row_idx, key, target_path, creator_placement)
                if projected:
                    return projected
            return entry_plan

        rows: list[dict] = []
        default = None
        original_node = context.get("source_node")
        original_occurrence = next(
            (occurrence for occurrence, (_unit_index, candidate) in enumerate(matches)
             if candidate is original_node), None)
        default_occurrence = (original_occurrence if original_occurrence is not None
                              else (0 if len(matches) == 1 else None))
        require_explicit = default_occurrence is None and len(matches) > 1
        parent_key = "stats" if key.startswith("stats.") else ""
        physical_key = key[6:] if parent_key else key

        for occurrence, (unit_index, node) in enumerate(matches):
            start_line, end_line = self._sequence_entry_line_range(units, unit_index)
            if len(matches) > 1:
                rows.append(physical(
                    f"Occurrence {occurrence + 1}",
                    f"{start_line}–{end_line}" if end_line != start_line else str(start_line),
                    heading=True))

            container = node.get(parent_key) if parent_key else node
            stats_missing = bool(parent_key and not isinstance(container, Mapping))
            exact_owner = bool(
                original_node is node
                and self._canonical_source_path(
                    str(context.get("current_path") or "")) == target_canonical)

            if stats_missing:
                top_existing = [str(name) for name in node.keys() if str(name) != parent_key]
                container_default = self._automatic_source_key_placement(
                    node, parent_key, target_path, parent_key="",
                    unit_occurrence=occurrence)
                type_seen = False
                for position, anchor in enumerate(top_existing):
                    line = key_line(node, anchor, start_line)
                    rows.append(physical(anchor, str(line)))
                    type_seen = type_seen or anchor == "type"
                    if not type_seen:
                        continue
                    gap_index = position + 1
                    before_top = top_existing[gap_index] if gap_index < len(top_existing) else ""
                    container_placement = {
                        "kind": "key", "parent": "", "index": gap_index,
                        "before_key": before_top, "after_key": anchor,
                        "unit_occurrence": occurrence,
                        "source_occurrence": original_occurrence,
                    }
                    placement = {
                        "kind": "key", "parent": parent_key, "index": 0,
                        "before_key": "", "after_key": "",
                        "unit_occurrence": occurrence,
                        "source_occurrence": original_occurrence,
                        "container_placement": container_placement,
                        "automatic": bool(
                            default_occurrence is not None
                            and occurrence == default_occurrence
                            and gap_index == container_default.get("index")),
                        "original_position": False,
                        "basis": str(container_default.get("basis") or ""),
                    }
                    insertion_line = (key_line(node, before_top, end_line + 1)
                                      if before_top else end_line + 1)
                    rows.append(gap(placement, str(insertion_line)))
                    if placement["automatic"]:
                        default = placement
                continue

            if not isinstance(container, Mapping):
                continue
            if physical_key in container and not exact_owner:
                collision_line = key_line(container, physical_key, start_line)
                rows.append(physical(
                    f"{physical_key} — destination collision", str(collision_line)))
                continue

            placement_default = self._automatic_source_key_placement(
                node, physical_key, target_path, parent_key=parent_key,
                unit_occurrence=occurrence)
            existing = [str(name) for name in container.keys() if str(name) != physical_key]

            if parent_key:
                parent_line = key_line(node, parent_key, start_line)
                rows.append(physical(f"{parent_key}:", str(parent_line), heading=True))
                placement = {
                    "kind": "key", "parent": parent_key, "index": 0,
                    "before_key": existing[0] if existing else "", "after_key": "",
                    "unit_occurrence": occurrence,
                    "source_occurrence": original_occurrence,
                    "automatic": bool(
                        default_occurrence is not None
                        and occurrence == default_occurrence
                        and int(placement_default.get("index") or 0) == 0),
                    "original_position": bool(
                        exact_owner and int(placement_default.get("index") or 0) == 0),
                    "basis": str(placement_default.get("basis") or ""),
                }
                first_line = (key_line(container, existing[0], end_line + 1)
                              if existing else end_line + 1)
                rows.append(gap(placement, str(first_line)))
                if placement["automatic"]:
                    default = placement

            type_seen = bool(parent_key)
            for position, anchor in enumerate(existing):
                line = key_line(container, anchor, start_line)
                rows.append(physical(anchor, str(line)))
                type_seen = type_seen or anchor == "type"
                if not type_seen:
                    continue
                gap_index = position + 1
                before = existing[gap_index] if gap_index < len(existing) else ""
                placement = {
                    "kind": "key", "parent": parent_key, "index": gap_index,
                    "before_key": before, "after_key": anchor,
                    "unit_occurrence": occurrence,
                    "source_occurrence": original_occurrence,
                    "automatic": bool(
                        default_occurrence is not None
                        and occurrence == default_occurrence
                        and gap_index == placement_default.get("index")),
                    "original_position": bool(
                        exact_owner and gap_index == placement_default.get("index")),
                    "basis": str(placement_default.get("basis") or ""),
                }
                insertion_line = (key_line(container, before, end_line + 1)
                                  if before else end_line + 1)
                rows.append(gap(placement, str(insertion_line)))
                if placement["automatic"]:
                    default = placement

        return {
            "default": default,
            "pending_text": (f"{parent_key}: {physical_key}" if parent_key else physical_key),
            "rows": rows,
            "require_explicit": require_explicit,
            "message": "No non-conflicting physical unit occurrence is available.",
        }

    def _set_source_cells_committed(self, cells: list[tuple[int, str]],
                                    committed: bool = True) -> int:
        changed = 0
        for row_idx, key in dict.fromkeys((int(r), str(k)) for r, k in cells):
            if not (0 <= row_idx < len(self._rows)):
                continue
            values = self._rows[row_idx].setdefault("_source_committed_keys", set())
            before = key in values
            (values.add if committed else values.discard)(key)
            changed += int(before != bool(committed))
        return changed

    def _normalize_new_entry_batch_placements(
            self, cells: list[tuple[int, str]], assignments: dict[tuple[int, str], dict],
            placement_map: dict[tuple[int, str], dict]) -> None:
        """Normalize shared entry placements into one creator plus projected key rows.

        A batch placement can intentionally use one entry-location template for
        several fields. Only the creator keeps the unit/section placement; later
        fields receive their own projected Insert Key placements carrying the
        shared entry_placement metadata.
        """
        groups: OrderedDict[tuple[int, str], list[tuple[int, str]]] = OrderedDict()
        for cell in cells:
            path = str(assignments.get(cell, {}).get("path") or "")
            if not path or self._source_target_physically_has_unit(cell[0], path):
                continue
            groups.setdefault((int(cell[0]), self._canonical_source_path(path)), []).append(cell)
        for (row_idx, _canonical), group_cells in groups.items():
            path = str(assignments.get(group_cells[0], {}).get("path") or "")
            creator_key = self._pending_new_entry_creator_key(row_idx, path)
            creator_cell = (row_idx, creator_key) if creator_key else None
            entry_placement = dict(
                placement_map.get(creator_cell, {}) if creator_cell is not None else {})
            if str(entry_placement.get("kind") or "") not in {"unit", "section"}:
                existing = dict((self._rows[row_idx].get("_source_placements") or {}).get(
                    creator_key, {}) if creator_key else {})
                if str(existing.get("kind") or "") in {"unit", "section"}:
                    entry_placement = existing
            if str(entry_placement.get("kind") or "") not in {"unit", "section"}:
                entry_placement = next((
                    dict(placement_map.get(cell) or {}) for cell in group_cells
                    if str((placement_map.get(cell) or {}).get("kind") or "")
                    in {"unit", "section"}), {})
            if not entry_placement:
                continue
            for cell in group_cells:
                if creator_cell is not None and cell == creator_cell:
                    placement_map[cell] = dict(entry_placement)
                    continue
                projected = self._projected_pending_entry_key_plan(
                    row_idx, cell[1], path, entry_placement)
                default = projected.get("default") if isinstance(projected, dict) else None
                if isinstance(default, dict) and default:
                    placement_map[cell] = dict(default)

    def _apply_source_explorer_assignments(self, assignments: dict[tuple[int, str], dict],
                                           *, description: str) -> None:
        if not assignments:
            return
        cells = self._source_location_assignable_cells(list(assignments))
        if not cells:
            return
        for row_idx, key in cells:
            self._capture_source_location_initial_state(row_idx, key)
        changed = 0
        for path, path_cells in OrderedDict(
                (path, [cell for cell in cells
                        if str(assignments.get(cell, {}).get("path") or "") == path])
                for path in dict.fromkeys(
                    str(assignments.get(cell, {}).get("path") or "") for cell in cells)
                if path).items():
            changed += self._model.stage_source_moves_bulk(path_cells, path)
        placement_map = {
            cell: dict(assignments[cell].get("placement") or {})
            for cell in cells if assignments.get(cell, {}).get("placement") is not None
        }
        self._normalize_new_entry_batch_placements(cells, assignments, placement_map)
        changed += self._model.set_source_placements_bulk(placement_map)
        committed_changed = self._set_source_cells_committed(cells, True)
        if not changed and not committed_changed:
            return
        affected_rows = {row_idx for row_idx, _key in cells}
        self._queue_source_locations_refresh(affected_rows)
        self._source_target_snapshot_timer.start()
        self._update_change_action_buttons()
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(
                f"Committed source location or placement for {len(cells)} field(s).")

    def _change_source_location_now(self, cells: list[tuple[int, str]]) -> None:
        cells = self._source_location_assignable_cells(cells)
        if not cells:
            return
        # Preserve every Datasheet-requested field in the workspace. The first
        # field becomes the active explorer/Placement context; panel selections
        # remain independent from the Datasheet selection.
        cell = cells[0]
        self._add_to_source_locations(cells)
        self._show_source_target_drawer()
        if self._source_locations_full_dirty or self._source_locations_dirty_rows:
            self._flush_source_locations_refresh()
        self._select_source_location_cell(cell)
        self._source_files_tree.setFocus(Qt.FocusReason.ShortcutFocusReason)

    # ═══════════════════════════════════════════════════════════════════════════
    # Per-cell source targeting
    # ═══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _canonical_source_path(path: str | Path) -> str:
        try:
            return os.path.normcase(str(Path(str(path or "")).resolve()))
        except Exception:
            return os.path.normcase(os.path.abspath(str(path or "")))

    def _invalidate_source_target_file_cache(self) -> None:
        """Invalidate shared source metadata only after structural file changes."""
        self._source_target_file_info_cache = None
        self._source_target_file_info_by_path.clear()
        self._source_placement_profile_cache = None
        self._source_mod_colors = {}
        self._source_locations_full_dirty = True
        self._sync_model_valid_source_targets()
        drawer = getattr(self, "_source_target_drawer", None)
        if drawer is not None and drawer.isVisible():
            self._rebuild_source_target_filter_buttons()
            self._source_locations_refresh_timer.start()

    def _sync_model_valid_source_targets(self) -> None:
        """Keep pending-cell validity paint aligned with the shared target registry."""
        try:
            paths = [str(getattr(loaded, "path", "") or "")
                     for loaded in self._ruleset_target_files()]
        except Exception:
            paths = []
        for model in (getattr(self, "_model", None), getattr(self, "_ref_model", None)):
            if model is None or not hasattr(model, "set_valid_source_targets"):
                continue
            model.set_valid_source_targets(paths)
            try:
                if model.rowCount() and model.columnCount():
                    model.dataChanged.emit(
                        model.index(0, 0),
                        model.index(model.rowCount() - 1, model.columnCount() - 1),
                        [Qt.ForegroundRole, PENDING_STATE_ROLE],
                    )
            except Exception:
                pass

    def _ruleset_target_files(self) -> list:
        """Writable loaded .rul files eligible as explicit unit targets."""
        out = []
        for loaded in self._loaded_files:
            path = Path(str(getattr(loaded, "path", "") or ""))
            if path.suffix.lower() != ".rul":
                continue
            if not path.exists() or not os.access(path, os.W_OK):
                continue
            if any(part.lower() == "language" for part in path.parts):
                continue
            if not isinstance(getattr(loaded, "doc", None), Mapping):
                continue
            out.append(loaded)
        return out

    def _source_target_file_infos(self) -> list[dict]:
        """Return cached writable-target metadata for filters and inference."""
        if self._source_target_file_info_cache is not None:
            return self._source_target_file_info_cache

        chain = list(self._mod_chain or [])
        base_id = str(getattr(chain[0], "id", "") or "") if chain else ""
        child_id = str(getattr(chain[-1], "id", "") or "") if chain else ""
        load_order_by_path = {
            str(Path(str(getattr(loaded, "path", "") or ""))): index
            for index, loaded in enumerate(self._loaded_files)
        }
        infos: list[dict] = []
        for progress_number,loaded in enumerate(self._ruleset_target_files()):
            if progress_number%25==0:
                from .loading import checkpoint
                checkpoint(self,'Preparing source locations…')
            path = Path(str(getattr(loaded, "path", "") or ""))
            doc = getattr(loaded, "doc", None)
            units_node = doc.get("units") if isinstance(doc, Mapping) else None
            has_units_section = isinstance(doc, Mapping) and "units" in doc
            # A malformed non-list units: value cannot safely receive a minimal
            # unit entry and must not be advertised as a writable destination.
            if has_units_section and units_node is not None and not isinstance(units_node, list):
                continue
            unit_types = frozenset(
                str(node.get("type") or "")
                for node in (units_node or [])
                if isinstance(node, Mapping) and str(node.get("type") or "")
            )
            mod_id = str(getattr(loaded, "mod_id", "") or "")
            mod_name = str(getattr(loaded, "mod_name", "") or mod_id or "Loaded mod")
            if mod_id and mod_id == child_id:
                role = "submod"
            elif mod_id and mod_id == base_id:
                role = "base"
            else:
                role = "dependency"

            root = self._mod_root_for_source_path(path)
            try:
                relative_path = (
                    path.resolve().relative_to(root.resolve()).as_posix()
                    if root else path.name
                )
            except Exception:
                relative_path = path.name
            info = {
                "loaded": loaded,
                "path": str(path),
                "filename": path.name,
                "mod_id": mod_id,
                "mod_name": mod_name,
                "role": role,
                "relative_path": relative_path,
                "has_units_section": has_units_section,
                "unit_types": unit_types,
                "load_order": load_order_by_path.get(str(path), 0),
            }
            info["display_path"] = target_display_path(info)
            infos.append(info)

        infos.sort(key=lambda info: (
            int(info.get("load_order") or 0),
            str(info.get("display_path") or "").casefold(),
        ))
        self._source_target_file_info_cache = infos
        self._source_target_file_info_by_path = {
            self._canonical_source_path(str(info.get("path") or "")): info
            for info in infos if str(info.get("path") or "")
        }
        return infos

    def _source_target_info_for_path(self, path: str | Path) -> dict | None:
        self._source_target_file_infos()
        return self._source_target_file_info_by_path.get(
            self._canonical_source_path(path))

    def _bottom_mod_id(self) -> str:
        chain = list(self._mod_chain or [])
        return str(getattr(chain[-1], "id", "") or "") if chain else ""

    def _default_source_target_mod_ids(self) -> set[str]:
        child_id = self._bottom_mod_id()
        if child_id:
            return {child_id}
        infos = self._source_target_file_infos()
        return {str(infos[-1].get("mod_id") or "")} if infos else set()

    def _target_path_display(self, path: str) -> str:
        target = str(path or "")
        if not target:
            return "Unresolved"
        for info in self._source_target_file_infos():
            if str(info.get("path") or "") == target:
                return str(info.get("display_path") or target_display_path(info))
        return self._source_display_label(target)

    def _selected_edit_cells(self) -> list[tuple[int, str]]:
        selection = self.table.selectionModel() if self.table is not None else None
        proxy = self.table.model() if self.table is not None else None
        if selection is None or proxy is None:
            return []
        out: list[tuple[int, str]] = []
        seen: set[tuple[int, str]] = set()
        for proxy_index in selection.selectedIndexes():
            try:
                source_index = proxy.mapToSource(proxy_index)
            except Exception:
                source_index = proxy_index
            if not source_index.isValid() or not (0 <= source_index.row() < len(self._rows)):
                continue
            if not (0 <= source_index.column() < len(self._columns)):
                continue
            key = self._columns[source_index.column()].key
            if key == "type":
                continue
            if key.startswith("_") and not key.startswith("_comment."):
                continue
            pair = (source_index.row(), key)
            if pair not in seen:
                seen.add(pair)
                out.append(pair)
        return out

    def _auto_assign_unresolved_source_targets(self, row_indices=None) -> int:
        """Apply conservative per-unit defaults without overriding user choices."""
        if self._auto_assigning_source_targets or self._model is None:
            return 0
        unresolved = list(self._model.unresolved_edits())
        if row_indices is not None:
            allowed = {int(row) for row in row_indices}
            unresolved = [(row, key) for row, key in unresolved if row in allowed]
        if not unresolved:
            return 0

        grouped: dict[int, list[str]] = {}
        for row_idx, key in unresolved:
            if not (0 <= row_idx < len(self._rows)):
                continue
            row = self._rows[row_idx]
            if key in (row.get("_target_auto_suppressed_keys") or set()):
                continue
            # Explicit keys keep their physical source; an intentionally cleared
            # retarget remains unresolved until the user selects a new file.
            if key in (row.get("_original_field_sources") or {}):
                continue
            grouped.setdefault(row_idx, []).append(key)

        changed = 0
        self._auto_assigning_source_targets = True
        try:
            infos = self._source_target_file_infos()
            bottom_mod_id = self._bottom_mod_id()
            for row_idx, keys in grouped.items():
                target_path, _reason = infer_unit_insertion_target(
                    self._rows[row_idx], infos, bottom_mod_id=bottom_mod_id)
                if not target_path:
                    continue
                cells = [(row_idx, key) for key in keys]
                changed += self._model.set_edit_targets_bulk(
                    cells, target_path, allow_retarget_existing=False)
                placement_map: dict[tuple[int, str], dict] = {}
                for context in self._source_location_contexts(cells):
                    plan = self._source_placement_plan(context, target_path)
                    default = plan.get("default") if isinstance(plan, dict) else None
                    if isinstance(default, dict):
                        placement_map[(int(context["row_idx"]), str(context["key"]))] = default
                changed += self._model.set_source_placements_bulk(placement_map)
        finally:
            self._auto_assigning_source_targets = False
        return changed

    def _on_source_target_button_clicked(self, checked: bool = False) -> None:
        if checked:
            self._show_source_target_drawer()
        else:
            self._hide_source_target_drawer()

    @timed_action('source_tracking')
    def _update_source_target_button(self) -> None:
        button = getattr(self, "_source_target_btn", None)
        if button is None:
            return
        button.setEnabled(bool(self._rows))
        visible = bool(getattr(self, "_source_target_drawer", None)
                       and self._source_target_drawer.isVisible())
        button.blockSignals(True)
        try:
            button.setChecked(visible)
            self._update_source_location_count_labels()
        finally:
            button.blockSignals(False)

    def _apply_source_workspace_default_sizes(self) -> None:
        if self._source_workspace_defaults_applied:
            return
        splitter = getattr(self, "_source_locations_workspace", None)
        placement = getattr(self, "_source_placement_tree", None)
        if splitter is None or splitter.width() < 480:
            return
        available = max(0, splitter.width() - splitter.handleWidth() * 2)
        explorer_width = 160
        placement_width = 240
        centre_width = max(260, available - explorer_width - placement_width)
        splitter.setSizes([explorer_width, centre_width, placement_width])
        if placement is not None:
            placement.apply_compact_widths()
        self._source_workspace_defaults_applied = True

    @timed_action('source_locations')
    def _show_source_target_drawer(self) -> None:
        if not self._rows:
            return
        self._source_target_drawer.setVisible(True)
        available = max(420, self._source_target_splitter.height() or self.height())
        preferred = min(max(260, available // 3), 620)
        self._source_target_splitter.setSizes(
            [max(160, available - preferred), preferred])
        self._source_target_drawer.raise_()
        if not self._source_workspace_defaults_applied:
            QTimer.singleShot(0, self._apply_source_workspace_default_sizes)
            QTimer.singleShot(80, self._apply_source_workspace_default_sizes)
        self._rebuild_source_target_filter_buttons()
        if self._source_locations_full_dirty or self._source_locations_dirty_rows:
            self._flush_source_locations_refresh()
        self._update_source_target_button()

    def _source_target_current_path(self, row_idx: int, key: str) -> str:
        if not (0 <= row_idx < len(self._rows)):
            return ""
        row = self._rows[row_idx]
        edited = row.get("_edited_keys") or {}
        if key in edited:
            return str(edited.get(key) or "")
        deleted = row.get("_deleted_keys") or {}
        if key in deleted:
            return str(deleted.get(key) or "")
        return str((row.get("_preferred_targets") or {}).get(key) or
                   (row.get("_field_sources") or {}).get(key) or "")

    def _source_location_original_is_implicit(self, row: dict, key: str) -> bool:
        original_source = str((row.get("_original_field_sources") or {}).get(key) or "")
        return (
            not original_source
            or key in (row.get("_original_inherited_keys") or set())
            or key in (row.get("_original_engine_default_keys") or set())
            or key in (row.get("_original_compatibility_fallback_keys") or set()))

    def _source_location_inferred_target(self, row_idx: int, key: str) -> str:
        """Return the deterministic proposed destination for an implicit/pinned field."""
        if not (0 <= int(row_idx) < len(self._rows)):
            return ""
        row = self._rows[int(row_idx)]
        current = self._source_target_current_path(int(row_idx), str(key))
        if current:
            return current
        if str(key) in (row.get("_target_auto_suppressed_keys") or set()):
            return ""
        target, _reason = infer_unit_insertion_target(
            row, self._source_target_file_infos(), bottom_mod_id=self._bottom_mod_id())
        return str(target or "")

    def _ensure_source_location_default_targets(self, cells: list[tuple[int, str]]) -> int:
        """Give empty/implicit Source Locations rows the normal inferred file preview."""
        changed = 0
        for row_idx, key in self._source_location_assignable_cells(cells):
            if self._source_target_current_path(row_idx, key):
                continue
            target = self._source_location_inferred_target(row_idx, key)
            if target and self._model.set_preferred_target(row_idx, key, target):
                changed += 1
        return changed

    def _capture_source_location_initial_state(self, row_idx: int, key: str) -> None:
        cell = (int(row_idx), str(key))
        if cell in self._source_location_initial_states or not (0 <= cell[0] < len(self._rows)):
            return
        row = self._rows[cell[0]]
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        preferred = row.get("_preferred_targets") or {}
        placements = row.get("_source_placements") or {}
        self._source_location_initial_states[cell] = {
            "edited_present": cell[1] in edited,
            "edited_target": str(edited.get(cell[1]) or ""),
            "deleted_present": cell[1] in deleted,
            "deleted_source": str(deleted.get(cell[1]) or ""),
            "preferred_present": cell[1] in preferred,
            "preferred_target": str(preferred.get(cell[1]) or ""),
            "placement_present": cell[1] in placements,
            "placement": copy.deepcopy(placements.get(cell[1])),
            "source_only": cell[1] in (row.get("_source_only_keys") or set()),
            "committed": cell[1] in (row.get("_source_committed_keys") or set()),
            "auto_suppressed": cell[1] in (row.get("_target_auto_suppressed_keys") or set()),
        }

    def _reset_source_location_cells(self, cells: list[tuple[int, str]]) -> int:
        """Restore source/placement state while preserving any Datasheet value edit."""
        changed_cells: list[tuple[int, int]] = []
        affected_rows: set[int] = set()
        for row_idx, key in self._source_location_assignable_cells(cells):
            cell = (int(row_idx), str(key))
            state = self._source_location_initial_states.get(cell)
            if state is None:
                continue
            row = self._rows[row_idx]
            edited = row.setdefault("_edited_keys", {})
            deleted = row.setdefault("_deleted_keys", {})
            preferred = row.setdefault("_preferred_targets", {})
            placements = row.setdefault("_source_placements", {})
            source_only = row.setdefault("_source_only_keys", set())
            committed = row.setdefault("_source_committed_keys", set())
            suppressed = row.setdefault("_target_auto_suppressed_keys", set())

            # A value edit is independent from Source Locations reset. Preserve
            # it even when the field originally entered the panel as a plain pin.
            value_pending = bool(
                key in edited and key not in source_only
                and not self._model._value_matches_original(row, key))

            if state.get("preferred_present"):
                preferred[key] = str(state.get("preferred_target") or "")
            else:
                preferred.pop(key, None)
            if state.get("placement_present"):
                placements[key] = copy.deepcopy(state.get("placement") or {})
            else:
                placements.pop(key, None)
            (committed.add if state.get("committed") else committed.discard)(key)
            (suppressed.add if state.get("auto_suppressed") else suppressed.discard)(key)
            (source_only.add if state.get("source_only") else source_only.discard)(key)

            initial_target = str(
                state.get("edited_target") if state.get("edited_present")
                else state.get("preferred_target") or
                (row.get("_original_field_sources") or {}).get(key) or "")
            if state.get("edited_present"):
                edited[key] = str(state.get("edited_target") or "")
            elif value_pending:
                edited[key] = initial_target
                source_only.discard(key)
            else:
                edited.pop(key, None)

            if state.get("deleted_present"):
                deleted[key] = str(state.get("deleted_source") or "")
            elif value_pending:
                original_source = str((row.get("_original_field_sources") or {}).get(key) or "")
                if original_source and initial_target and initial_target != original_source:
                    deleted[key] = original_source
                else:
                    deleted.pop(key, None)
            else:
                deleted.pop(key, None)

            # Reset any transient per-destination blank-row preview for this cell.
            for pref_key in [candidate for candidate in self._source_blank_row_preferences
                             if candidate[0] == row_idx and candidate[1] == key]:
                self._source_blank_row_preferences.pop(pref_key, None)
            initial_placement = state.get("placement") if state.get("placement_present") else None
            if isinstance(initial_placement, dict) and initial_placement.get("blank_row_above_entry"):
                path = initial_target or self._source_target_current_path(row_idx, key)
                if path:
                    self._source_blank_row_preferences[(
                        row_idx, key, self._canonical_source_path(path))] = True

            if (row.get("_edited_keys") or {}) or (row.get("_deleted_keys") or {}):
                self._model.mark_dirty(row_idx)
            else:
                self._model.unmark_dirty(row_idx)
            col_idx = self._column_index_for_key(key)
            if col_idx is not None:
                changed_cells.append((row_idx, col_idx))
            affected_rows.add(row_idx)

        if changed_cells:
            self._processing_model_dependencies = True
            try:
                self._model._emit_target_batch(changed_cells)
            finally:
                self._processing_model_dependencies = False
        if affected_rows:
            # If the active row is being reset, discard any pre-reset Explorer/Placement
            # preview before rebuilding its table presentation. Otherwise the refresh
            # can momentarily recompute Location from the restored model state while
            # still reading the old preview destination, leaving a stale old → new
            # filename transition until another Update/selection change occurs.
            active = self._active_source_target_drawer_cell(
                self._source_location_assignable_cells(
                    self._selected_source_target_drawer_cells()))
            if active is not None and int(active[0]) in affected_rows:
                self._source_preview_path = self._source_target_current_path(*active)
                self._source_preview_placement = None

            self._queue_source_locations_refresh(affected_rows)
            # Reset is an explicit visible command, not a deferred edit. Rebuild
            # the affected Source Locations rows and active Explorer/Placement
            # context immediately so restored source/location state never waits for
            # Update/timer work.
            if self._source_target_drawer.isVisible() and not self._batch_edit_in_progress:
                self._source_locations_refresh_timer.stop()
                self._flush_source_locations_refresh()
                self._refresh_active_source_location_preview_display()
            self._source_target_snapshot_timer.start()
            self._update_change_action_buttons()
        return len(changed_cells)

    def _reset_selected_source_locations(self) -> None:
        self._reset_source_location_cells(self._selected_source_target_drawer_cells())

    def _reset_all_source_locations(self) -> None:
        cells = [(row_idx, key) for row_idx, key, _target
                 in self._all_source_location_entries(include_all=True)]
        self._reset_source_location_cells(cells)

    def _source_blank_preference_key(self, row_idx: int, key: str, path: str) -> tuple[int, str, str] | None:
        if not path:
            return None
        return (int(row_idx), str(key), self._canonical_source_path(path))

    def _source_blank_row_preference(self, row_idx: int, key: str, path: str,
                                     placement: dict | None = None) -> bool:
        if isinstance(placement, dict):
            if placement.get("blank_row_above_entry"):
                return True
            nested = placement.get("entry_placement")
            if isinstance(nested, dict) and nested.get("blank_row_above_entry"):
                return True
        pref_key = self._source_blank_preference_key(row_idx, key, path)
        return bool(pref_key is not None and self._source_blank_row_preferences.get(pref_key))

    def _source_location_applied_file_path(self, row_idx: int, key: str) -> str:
        """File that should carry the explorer's committed/applied fill."""
        if not (0 <= int(row_idx) < len(self._rows)):
            return ""
        row = self._rows[int(row_idx)]
        target = self._source_target_current_path(int(row_idx), str(key))
        if not target:
            return ""
        if str(key) in (row.get("_source_committed_keys") or set()):
            return target
        original = str((row.get("_original_field_sources") or {}).get(str(key)) or "")
        if original and self._canonical_source_path(original) == self._canonical_source_path(target):
            return target
        return ""

    def _source_target_physically_has_unit(self, row_idx: int, target_path: str) -> bool:
        if not (0 <= int(row_idx) < len(self._rows)) or not target_path:
            return False
        info = self._source_target_info_for_path(target_path)
        if not info:
            return False
        unit_type = str(self._rows[int(row_idx)].get("type") or "")
        return bool(unit_type and unit_type in (info.get("unit_types") or frozenset()))

    def _pending_new_entry_keys(self, row_idx: int, target_path: str) -> list[str]:
        """Pending fields that share one destination unit entry not yet on disk."""
        if not (0 <= int(row_idx) < len(self._rows)) or not target_path:
            return []
        if self._source_target_physically_has_unit(row_idx, target_path):
            return []
        wanted = self._canonical_source_path(target_path)
        row = self._rows[int(row_idx)]
        out: list[str] = []
        for key, target in (row.get("_edited_keys") or {}).items():
            if target and self._canonical_source_path(str(target)) == wanted:
                out.append(str(key))
        return out

    def _pending_new_entry_creator_key(self, row_idx: int, target_path: str) -> str:
        keys = self._pending_new_entry_keys(row_idx, target_path)
        if not keys:
            return ""
        row = self._rows[int(row_idx)]
        placements = row.get("_source_placements") or {}
        for key in keys:
            kind = str((placements.get(key) or {}).get("kind") or "")
            if kind in {"unit", "section"}:
                return key
        return keys[0]

    def _source_target_operation(self, row_idx: int, key: str, current_target: str) -> str:
        row = self._rows[row_idx]
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        pins = row.get("_source_location_pins") or set()
        original_source = str((row.get("_original_field_sources") or {}).get(key) or "")
        implicit_original = self._source_location_original_is_implicit(row, key)
        placement = (row.get("_source_placements") or {}).get(key)
        if key in pins and key not in edited and key not in deleted:
            return "Source move pending"
        if key in deleted and key not in edited:
            return "Delete"
        if placement and original_source and current_target == original_source:
            source_occurrence = placement.get("source_occurrence")
            target_occurrence = placement.get("unit_occurrence")
            if (source_occurrence is not None and target_occurrence is not None
                    and int(source_occurrence) != int(target_occurrence)):
                return "Move"
            return "Reorder"
        if key in edited and not current_target:
            return "Unresolved target"
        if implicit_original and current_target:
            creator = self._pending_new_entry_creator_key(row_idx, current_target)
            if creator and creator == key:
                return "Insert Entry"
            return "Insert Key"
        if original_source and current_target and current_target != original_source:
            return "Move"
        if original_source:
            return "Update"
        if current_target:
            creator = self._pending_new_entry_creator_key(row_idx, current_target)
            return "Insert Entry" if creator and creator == key else "Insert Key"
        return "Source move pending" if key in pins else "Unresolved target"

    def _pending_change_paths(self, row_idx: int, key: str,
                              current_target: str) -> list[str]:
        """Return every physical file involved in one source-location operation."""
        row = self._rows[row_idx]
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        original_source = str((row.get("_original_field_sources") or {}).get(key) or "")
        implicit_original = self._source_location_original_is_implicit(row, key)
        paths: list[str] = []
        deleted_source = str(deleted.get(key) or "")
        if deleted_source:
            paths.append(deleted_source)
        elif key in edited and original_source and not implicit_original:
            paths.append(original_source)
        if current_target and current_target not in paths:
            paths.append(current_target)
        return paths

    def _source_location_display_path(self, row_idx: int, key: str,
                                      current_target: str) -> str:
        row = self._rows[row_idx]
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        if key in deleted and key not in edited:
            return str(deleted.get(key) or "")
        return str(current_target or
                   (row.get("_original_field_sources") or {}).get(key) or "")

    def _source_location_visible_path(self, path: str) -> str:
        """Compact Location-cell label; full identity remains in the tooltip."""
        if not path:
            return "Unresolved"
        info = self._source_target_info_for_path(path)
        filename = str((info or {}).get("filename") or "").strip()
        if filename:
            return Path(filename).name
        try:
            return Path(str(path)).name or str(path)
        except Exception:
            return str(path)

    def _source_location_preview_state(self, row_idx: int, key: str,
                                       current_target: str) -> tuple[str, dict | None, bool]:
        """Return (display target, placement override, previewing) for one row.

        Source Locations remains authoritative for committed metadata, but its
        Location / Entry Location columns also mirror the currently browsed file
        and placement candidate for the active field.
        """
        target = str(current_target or "")
        placement = None
        previewing = False
        active = self._active_source_target_drawer_cell()
        if active == (int(row_idx), str(key)) and self._source_preview_path:
            preview_target = str(self._source_preview_path or "")
            if preview_target:
                target = preview_target
                try:
                    previewing = self._canonical_source_path(preview_target) != self._canonical_source_path(current_target)
                except Exception:
                    previewing = preview_target != str(current_target or "")
            if isinstance(self._source_preview_placement, dict):
                placement = dict(self._source_preview_placement)
                stored = dict((self._rows[row_idx].get("_source_placements") or {}).get(key) or {})
                previewing = previewing or not _SourcePlacementTree._same_placement(placement, stored)
        return target, placement, previewing

    def _source_location_field_has_value(self, row_idx: int, key: str) -> bool:
        """Whether Source Locations should present this field as carrying a value.

        A source/placement target alone does not make an otherwise empty field
        populated. Explicit false/zero values and meaningful explicit empty-string
        fields remain real values.
        """
        if not (0 <= int(row_idx) < len(self._rows)):
            return False
        row = self._rows[int(row_idx)]
        value = row.get(str(key))
        if value is None:
            return False
        if value != "":
            return True
        key = str(key)
        return bool(
            key in (row.get("_field_sources") or {})
            or key in (row.get("_inherited_keys") or set())
            or key in (row.get("_engine_default_keys") or set())
            or key in (row.get("_compatibility_fallback_keys") or set())
            or (key in (row.get("_edited_keys") or {})
                and key not in (row.get("_deleted_keys") or {}))
        )

    def _source_location_cell_is_committed(self, row_idx: int, key: str,
                                           current_target: str, *,
                                           previewing: bool = False) -> bool:
        """Return the save-ready/committed presentation state for one row.

        Explicit Source Locations commits retain their marker. Ordinary Datasheet
        edits shown through Show all edits are also save-ready once their staged
        target is resolved; they should not look uncommitted merely because they
        entered this panel through the edit list rather than an Add pin.
        """
        if previewing or not (0 <= int(row_idx) < len(self._rows)):
            return False
        row = self._rows[int(row_idx)]
        key = str(key)
        if key in (row.get("_source_committed_keys") or set()):
            return True
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        if key not in edited and key not in deleted:
            return False
        return self._model.pending_state_for_cell(int(row_idx), key) == PENDING_STATE_RESOLVED

    def _source_location_location_parts(self, row_idx: int, key: str,
                                        current_target: str) -> dict:
        row = self._rows[row_idx]
        display_target, _placement, previewing = self._source_location_preview_state(
            row_idx, key, current_target)
        implicit_original = self._source_location_original_is_implicit(row, key)
        # A staged move/delete already records the physical old source in
        # _deleted_keys; prefer that durable transaction value so Location never
        # loses the left side of old.rul → new.rul after source commitment.
        deleted_source = str((row.get("_deleted_keys") or {}).get(key) or "")
        original = deleted_source or ("" if implicit_original else str(
            (row.get("_original_field_sources") or {}).get(key) or ""))
        committed = self._source_location_cell_is_committed(
            row_idx, key, current_target, previewing=previewing)
        explicit_committed = bool(
            key in (row.get("_source_committed_keys") or set()) and not previewing)
        unresolved = not bool(display_target)
        old_text = ""
        new_text = ("Unresolved" if unresolved
                    else self._source_location_visible_path(display_target))
        if original and display_target:
            try:
                changed_path = self._canonical_source_path(original) != self._canonical_source_path(display_target)
            except Exception:
                changed_path = original != display_target
            if changed_path:
                old_text = self._source_location_visible_path(original)
        elif original and unresolved:
            old_text = self._source_location_visible_path(original)
        return {
            "old": old_text,
            "new": new_text,
            "target": display_target,
            "committed": committed,
            "explicit_committed": explicit_committed,
            "previewing": previewing,
            "unresolved": unresolved,
        }

    def _pending_change_file_text(self, row_idx: int, key: str,
                                  current_target: str) -> str:
        parts = self._source_location_location_parts(row_idx, key, current_target)
        old_text = str(parts.get("old") or "")
        new_text = str(parts.get("new") or "")
        return f"{old_text} → {new_text}" if old_text else new_text

    def _source_location_path_tooltip(self, row_idx: int, key: str,
                                      current_target: str) -> str:
        parts = self._source_location_location_parts(row_idx, key, current_target)
        path = str(parts.get("target") or "")
        if not path:
            base = "Source target required"
        else:
            try:
                base = str(Path(path).resolve())
            except Exception:
                base = str(path)
        if parts.get("previewing"):
            return base + "\nPreviewed source/placement; not yet committed."
        if parts.get("explicit_committed"):
            return base + "\nSource and placement explicitly committed."
        if parts.get("committed"):
            return base + "\nResolved edit target; ready to save."
        if 0 <= row_idx < len(self._rows):
            row = self._rows[row_idx]
            original = ("" if self._source_location_original_is_implicit(row, key)
                        else str((row.get("_original_field_sources") or {}).get(key) or ""))
            placement = (row.get("_source_placements") or {}).get(key)
            source_sensitive = bool(
                self._source_location_original_is_implicit(row, key)
                or (original and current_target and current_target != original)
                or placement
                or key in (row.get("_source_only_keys") or set()))
            if source_sensitive:
                return base + "\nSource/placement is inferred or not explicitly committed."
        return base

    def _source_entry_location_text(self, row_idx: int, key: str,
                                    current_target: str, *, target_override: str = "",
                                    placement_override: dict | None = None) -> str:
        target_path = str(target_override or self._source_location_display_path(
            row_idx, key, current_target))
        if not target_path:
            return "Unresolved file"
        contexts = self._source_location_contexts([(row_idx, key)])
        row = self._rows[row_idx]
        if contexts:
            context = contexts[0]
        else:
            source_node = ((row.get("_original_field_source_nodes") or {}).get(key)
                           or (row.get("_field_source_nodes") or {}).get(key))
            context = {
                "row_idx": row_idx,
                "key": key,
                "unit_type": str(row.get("type") or ""),
                "current_path": target_path,
                "target_path": target_path,
                "source_node": source_node,
                "source_occurrence": None,
                "placement": dict((row.get("_source_placements") or {}).get(key) or {}),
            }
        context = dict(context)
        context["target_path"] = target_path
        plan = self._source_placement_plan(context, target_path)
        placement = (dict(placement_override)
                     if isinstance(placement_override, dict)
                     else dict((row.get("_source_placements") or {}).get(key) or {}))
        if not placement:
            default = plan.get("default") if isinstance(plan, dict) else None
            if isinstance(default, dict):
                placement = dict(default)
        if not placement:
            return "Unresolved placement"

        blank_above = self._source_blank_row_preference(
            row_idx, key, target_path, placement)
        line_text = str(placement.get("projected_line") or "")
        if line_text and blank_above:
            try:
                line_text = str(int(line_text) + 1)
            except (TypeError, ValueError):
                pass
        if not line_text:
            for candidate in list((plan or {}).get("rows") or []):
                candidate_placement = candidate.get("placement")
                if (_SourcePlacementTree._same_placement(candidate_placement, placement)):
                    line_text = str(
                        (candidate_placement or {}).get("projected_line")
                        or candidate.get("line") or "")
                    break
        kind = str(placement.get("kind") or "")
        if kind == "section":
            position = str(placement.get("section_position") or "").strip().lower()
            detail = position if position in {"top", "bottom"} else "section position"
        elif kind == "unit":
            before = str(placement.get("before_type") or "")
            after = str(placement.get("after_type") or "")
            if after and before:
                detail = f"between {after} and {before}"
            elif after:
                detail = "bottom" if not before else f"after {after}"
            elif before:
                detail = "top" if not after else f"before {before}"
            else:
                detail = "top"
        else:
            before = str(placement.get("before_key") or "")
            after = str(placement.get("after_key") or "")
            parent = str(placement.get("parent") or "")
            if after and before:
                detail = f"between {after} and {before}"
            elif after:
                detail = "bottom"
            elif before:
                detail = "top"
            elif parent:
                detail = f"inside {parent}"
            else:
                detail = "placement"
        suffix = " · blank row above" if blank_above else ""
        if line_text:
            return f"units: {detail} · line {line_text}{suffix}"
        return f"units: {detail}{suffix}"

    def _apply_source_location_item_presentation(self, item: QTreeWidgetItem,
                                                 row_idx: int, key: str,
                                                 current_target: str) -> None:
        parts = self._source_location_location_parts(row_idx, key, current_target)
        display_target, placement_override, previewing = self._source_location_preview_state(
            row_idx, key, current_target)
        operation = self._source_target_operation(row_idx, key, display_target)
        if (previewing and operation == "Insert Key" and display_target
                and not self._source_target_physically_has_unit(row_idx, display_target)
                and not self._pending_new_entry_keys(row_idx, display_target)):
            operation = "Insert Entry"
        location_text = self._pending_change_file_text(row_idx, key, current_target)
        entry_location = self._source_entry_location_text(
            row_idx, key, current_target, target_override=display_target,
            placement_override=placement_override)
        committed = bool(parts.get("committed"))
        unresolved = bool(parts.get("unresolved"))

        item.setText(2, operation + (" (pending)" if operation and "(pending)" not in operation else ""))
        item.setText(3, location_text)
        item.setText(4, entry_location)
        item.setData(3, _SourceLocationsDelegate.LocationOldTextRole,
                     str(parts.get("old") or ""))
        item.setData(3, _SourceLocationsDelegate.LocationNewTextRole,
                     str(parts.get("new") or ""))
        item.setData(3, _SourceLocationsDelegate.LocationCommittedRole, committed)
        item.setData(3, _SourceLocationsDelegate.LocationUnresolvedRole, unresolved)
        item.setData(4, _SourceLocationsDelegate.EntryUnresolvedRole,
                     entry_location.casefold().startswith("unresolved"))
        item.setData(2, _SourceLocationsDelegate.OperationCommittedRole, committed)
        item.setData(1, _SourceLocationsDelegate.FieldUnsetRole,
                     not self._source_location_field_has_value(row_idx, key))

        info = self._source_target_info_for_path(display_target) if display_target else None
        mod_id = str((info or {}).get("mod_id") or "")
        colour = self._source_mod_color_map().get(mod_id)
        item.setData(3, _SourceLocationsDelegate.LocationColorRole,
                     QBrush(colour) if isinstance(colour, QColor) else QBrush())

        op_font = item.font(2)
        op_font.setStrikeOut(False)
        item.setFont(2, op_font)
        item.setToolTip(3, self._source_location_path_tooltip(
            row_idx, key, current_target))
        item.setToolTip(4, entry_location)

    def _order_source_location_group_entries(
            self, row_idx: int, group_entries: list[tuple[int, str, str]]
    ) -> list[tuple[int, str, str]]:
        """Keep each projected new-entry operation directly above its inserted keys."""
        remaining = list(group_entries)
        ordered: list[tuple[int, str, str]] = []
        seen_targets: set[str] = set()
        for _row, _key, target in list(group_entries):
            target = str(target or "")
            if not target:
                continue
            canonical = self._canonical_source_path(target)
            if canonical in seen_targets or self._source_target_physically_has_unit(row_idx, target):
                continue
            seen_targets.add(canonical)
            block = [entry for entry in remaining
                     if str(entry[2] or "")
                     and self._canonical_source_path(str(entry[2])) == canonical
                     and str(entry[1]) in self._pending_new_entry_keys(row_idx, target)]
            if not block:
                continue
            creator = self._pending_new_entry_creator_key(row_idx, target)
            block.sort(key=lambda entry: (
                0 if str(entry[1]) == creator else 1,
                self._source_location_field_sort_key(str(entry[1]))))
            ordered.extend(block)
            for entry in block:
                if entry in remaining:
                    remaining.remove(entry)
        remaining.sort(key=lambda entry: self._source_location_field_sort_key(str(entry[1])))
        ordered.extend(remaining)
        return ordered

    def _source_location_field_sort_key(self, key: str) -> tuple[int, str]:
        for index, column in enumerate(self._columns):
            if column.key == key:
                return index, key.casefold()
        return len(self._columns) + 1, key.casefold()

    def _source_location_is_relevant(self, row_idx: int, key: str,
                                     target: str) -> bool:
        row = self._rows[row_idx]
        if key in (row.get("_source_location_pins") or set()):
            return True
        if key in (row.get("_source_placements") or {}):
            return True
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        if key in deleted and key not in edited:
            return True
        if key not in edited:
            return False
        original_source = str((row.get("_original_field_sources") or {}).get(key) or "")
        if self._source_location_original_is_implicit(row, key):
            return True
        if not target or not original_source:
            return True
        return str(target) != original_source

    def _source_location_entries_for_row(
            self, row_idx: int, *, include_all: bool | None = None
    ) -> list[tuple[int, str, str]]:
        if not (0 <= row_idx < len(self._rows)):
            return []
        row = self._rows[row_idx]
        entries: OrderedDict[str, str] = OrderedDict()
        edited = row.get("_edited_keys") or {}
        deleted = row.get("_deleted_keys") or {}
        if isinstance(edited, dict):
            for key, target in edited.items():
                entries[str(key)] = str(target or "")
        if isinstance(deleted, dict):
            for key, source in deleted.items():
                entries.setdefault(str(key), str(source or ""))
        for key in sorted(row.get("_source_location_pins") or set(),
                          key=self._source_location_field_sort_key):
            entries.setdefault(str(key), self._source_target_current_path(row_idx, str(key)))
        for key in sorted((row.get("_source_placements") or {}).keys(),
                          key=self._source_location_field_sort_key):
            entries.setdefault(str(key), self._source_target_current_path(row_idx, str(key)))

        show_all = (self._source_locations_show_all_edits
                    if include_all is None else bool(include_all))
        out = []
        for key, target in entries.items():
            if show_all or self._source_location_is_relevant(row_idx, key, target):
                self._capture_source_location_initial_state(row_idx, key)
                out.append((row_idx, key, target))
        out.sort(key=lambda entry: self._source_location_field_sort_key(entry[1]))
        return out

    def _source_location_candidate_rows(self) -> set[int]:
        rows = set(self._model.dirty_row_indices())
        rows.update(
            index for index, row in enumerate(self._rows)
            if row.get("_source_location_pins") or row.get("_source_placements"))
        return rows

    def _all_source_location_entries(
            self, *, include_all: bool | None = None
    ) -> list[tuple[int, str, str]]:
        entries: list[tuple[int, str, str]] = []
        for row_idx in sorted(self._source_location_candidate_rows()):
            entries.extend(self._source_location_entries_for_row(
                row_idx, include_all=include_all))
        return entries

    def _source_location_hidden_edit_count(self) -> int:
        if self._source_locations_show_all_edits:
            return 0
        all_count = len(self._all_source_location_entries(include_all=True))
        visible_count = len(self._all_source_location_entries(include_all=False))
        return max(0, all_count - visible_count)

    def _update_source_location_count_labels(self) -> None:
        visible_count = len(self._all_source_location_entries()) if self._rows else 0
        hidden_count = self._source_location_hidden_edit_count() if self._rows else 0
        source_button = getattr(self, "_source_target_btn", None)
        if source_button is not None:
            source_button.setText(f"Source Locations [{visible_count}]")
        show_all_button = getattr(self, "_source_locations_show_all_btn", None)
        if show_all_button is not None:
            action = "Hide all edits" if self._source_locations_show_all_edits else "Show all edits"
            show_all_button.setText(f"{action} [{hidden_count}]")

    def _selected_source_target_drawer_cells(self) -> list[tuple[int, str]]:
        tree = self._pending_changes_tree
        items = tree.selectedItems()
        cells: list[tuple[int, str]] = []
        seen: set[tuple[int, str]] = set()
        for item in items:
            raw_cells = item.data(0, Qt.ItemDataRole.UserRole) or []
            for row_idx, key in raw_cells:
                pair = (int(row_idx), str(key))
                if pair not in seen:
                    seen.add(pair)
                    cells.append(pair)
        return cells

    def _source_location_assignable_cells(
            self, cells: list[tuple[int, str]]) -> list[tuple[int, str]]:
        out: list[tuple[int, str]] = []
        valid_keys = {column.key for column in self._columns}
        for row_idx, key in cells:
            key = str(key)
            if not (0 <= int(row_idx) < len(self._rows)) or key == "type":
                continue
            if key.startswith("tags.") or key not in valid_keys or (key.startswith("_") and not key.startswith("_comment.")):
                continue
            row_idx = int(row_idx)
            row = self._rows[row_idx]
            if key in (row.get("_deleted_keys") or {}) and key not in (row.get("_edited_keys") or {}):
                continue
            out.append((row_idx, key))
        return list(dict.fromkeys(out))

    def _source_location_context_description(
            self, cells: list[tuple[int, str]], item: QTreeWidgetItem | None = None) -> str:
        if item is not None and item.parent() is None and cells:
            unit = str(self._rows[cells[0][0]].get("type") or "unit")
            return f"Applying to all {len(cells)} fields for {unit}"
        if len(cells) == 1:
            row_idx, key = cells[0]
            unit = str(self._rows[row_idx].get("type") or "unit")
            return f"Applying to {unit} — {key}"
        return f"Applying to {len(cells)} selected fields"

    def _update_source_location_root_display(self, root: QTreeWidgetItem) -> None:
        entries = root.data(0, Qt.ItemDataRole.UserRole + 2) or []
        if not entries:
            return
        row_idx, first_key, _target = entries[0]
        root.setText(0, str(self._rows[row_idx].get("type") or ""))
        root.setText(1, first_key)

    def _update_source_location_group(self, row_idx: int,
                                      group_entries: list[tuple[int, str, str]]) -> None:
        tree = self._pending_changes_tree
        root = self._source_location_roots.get(row_idx)
        selected_cells = set(self._selected_source_target_drawer_cells())
        root_selected = bool(root and root.isSelected())
        if not group_entries:
            if root is not None:
                index = tree.indexOfTopLevelItem(root)
                if index >= 0:
                    tree.takeTopLevelItem(index)
                self._source_location_roots.pop(row_idx, None)
            return

        group_entries = self._order_source_location_group_entries(row_idx, group_entries)
        if root is None:
            root = QTreeWidgetItem()
            insert_at = tree.topLevelItemCount()
            for index in range(tree.topLevelItemCount()):
                other = tree.topLevelItem(index)
                other_row = other.data(0, Qt.ItemDataRole.UserRole + 1)
                if isinstance(other_row, int) and other_row > row_idx:
                    insert_at = index
                    break
            tree.insertTopLevelItem(insert_at, root)
            self._source_location_roots[row_idx] = root

        first_row, first_key, first_target = group_entries[0]
        first_operation = self._source_target_operation(first_row, first_key, first_target)
        root.setText(0, str(self._rows[row_idx].get("type") or ""))
        root.setText(1, first_key)
        root.setData(0, Qt.ItemDataRole.UserRole, [(first_row, first_key)])
        root.setData(0, Qt.ItemDataRole.UserRole + 1, row_idx)
        root.setData(0, Qt.ItemDataRole.UserRole + 2, group_entries)
        self._apply_source_location_item_presentation(
            root, first_row, first_key, first_target)

        root.takeChildren()
        for child_row, key, target in group_entries[1:]:
            operation = self._source_target_operation(child_row, key, target)
            display_key = (f"    {key}"
                           if first_operation == "Insert Entry" and operation == "Insert Key"
                           else key)
            child = QTreeWidgetItem(["", display_key, "", "", ""])
            child.setData(0, Qt.ItemDataRole.UserRole, [(child_row, key)])
            self._apply_source_location_item_presentation(
                child, child_row, key, target)
            root.addChild(child)
            if (child_row, key) in selected_cells:
                child.setSelected(True)
        root.setExpanded(True)
        if root_selected:
            root.setSelected(True)
        self._update_source_location_root_display(root)

    def _sync_source_locations_empty_state(self) -> None:
        tree = self._pending_changes_tree
        if self._source_location_roots:
            if self._source_location_empty_item is not None:
                index = tree.indexOfTopLevelItem(self._source_location_empty_item)
                if index >= 0:
                    tree.takeTopLevelItem(index)
                self._source_location_empty_item = None
            return
        if self._source_location_empty_item is None:
            item = QTreeWidgetItem(["No pending changes", "", "", "", ""])
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            tree.addTopLevelItem(item)
            self._source_location_empty_item = item

    def _update_source_locations_header(self) -> None:
        self._pending_changes_display_cells = [
            (int(row), str(key))
            for row_idx in sorted(self._source_location_roots)
            for row, key, _target in (self._source_location_roots[row_idx].data(
                0, Qt.ItemDataRole.UserRole + 2) or [])]
        self._pending_changes_tree.refresh_entry_location_content_width()
        self._update_source_location_count_labels()

    def _restore_source_location_selection(
            self, cells: set[tuple[int, str]],
            current_cell: tuple[int, str] | None = None) -> None:
        tree = self._pending_changes_tree
        wanted = {(int(row), str(key)) for row, key in cells}
        current_item = None
        for top_index in range(tree.topLevelItemCount()):
            root = tree.topLevelItem(top_index)
            for item in [root] + [root.child(i) for i in range(root.childCount())]:
                raw = {(int(row), str(key))
                       for row, key in (item.data(0, Qt.ItemDataRole.UserRole) or [])}
                selected = bool(raw & wanted)
                item.setSelected(selected)
                if current_cell is not None and current_cell in raw:
                    current_item = item
        if current_item is not None:
            tree.setCurrentItem(current_item)

    def _populate_source_target_drawer(self, entries: list[tuple[int, str, str]],
                                       *, title: str = "Source Locations",
                                       select_all: bool = False) -> None:
        tree = self._pending_changes_tree
        selected_cells = set(self._selected_source_target_drawer_cells())
        current_cell = self._active_source_target_drawer_cell(list(selected_cells))
        groups: OrderedDict[int, list[tuple[int, str, str]]] = OrderedDict()
        for entry in entries:
            groups.setdefault(int(entry[0]), []).append(entry)
        tree.blockSignals(True)
        try:
            tree.clear()
            self._source_location_roots.clear()
            self._source_location_empty_item = None
            for row_idx, group_entries in groups.items():
                self._update_source_location_group(row_idx, group_entries)
                root = self._source_location_roots.get(row_idx)
                if root is not None:
                    root.setExpanded(True)
            self._sync_source_locations_empty_state()
            if select_all:
                selected_cells = {
                    (int(row), str(key)) for row, key, _target in entries
                }
            self._restore_source_location_selection(selected_cells, current_cell)
        finally:
            tree.blockSignals(False)
        self._source_locations_full_dirty = False
        self._source_locations_dirty_rows.clear()
        self._update_source_locations_header()
        self._on_source_target_drawer_selection_changed()

    def _queue_source_locations_refresh(self, rows=None, *, full: bool = False) -> None:
        if full:
            self._source_locations_full_dirty = True
        if rows is not None:
            self._source_locations_dirty_rows.update(
                int(row) for row in rows if isinstance(row, int) or str(row).isdigit())
        self._update_source_location_count_labels()
        if not self._source_target_drawer.isVisible() or self._batch_edit_in_progress:
            return
        self._source_locations_refresh_timer.start()

    def _flush_source_locations_refresh(self) -> None:
        if not self._source_target_drawer.isVisible():
            return
        if self._source_locations_full_dirty:
            self._populate_source_target_drawer(self._all_source_location_entries())
            return
        rows = sorted(self._source_locations_dirty_rows)
        self._source_locations_dirty_rows.clear()
        tree = self._pending_changes_tree
        selected_cells = set(self._selected_source_target_drawer_cells())
        current_cell = self._active_source_target_drawer_cell(list(selected_cells))
        tree.blockSignals(True)
        try:
            for row_idx in rows:
                self._update_source_location_group(
                    row_idx, self._source_location_entries_for_row(row_idx))
            self._sync_source_locations_empty_state()
            self._restore_source_location_selection(selected_cells, current_cell)
        finally:
            tree.blockSignals(False)
        self._update_source_locations_header()
        self._on_source_target_drawer_selection_changed()

    def _set_source_locations_show_all_edits(self, checked: bool) -> None:
        self._source_locations_show_all_edits = bool(checked)
        self._update_source_location_count_labels()
        self._queue_source_locations_refresh(full=True)

    def _source_location_item_for_cell(self, cell: tuple[int, str]):
        wanted = (int(cell[0]), str(cell[1]))
        tree = self._pending_changes_tree
        for top_index in range(tree.topLevelItemCount()):
            root = tree.topLevelItem(top_index)
            for item in [root] + [root.child(i) for i in range(root.childCount())]:
                raw = list(item.data(0, Qt.ItemDataRole.UserRole) or [])
                if wanted in [(int(row), str(key)) for row, key in raw]:
                    return item
        return None

    def _select_source_location_cell(self, cell: tuple[int, str]) -> bool:
        item = self._source_location_item_for_cell(cell)
        if item is None:
            return False
        tree = self._pending_changes_tree
        tree.blockSignals(True)
        try:
            tree.clearSelection()
            tree.setCurrentItem(item, 0)
            item.setSelected(True)
            tree.scrollToItem(item)
        finally:
            tree.blockSignals(False)
        self._on_source_target_drawer_selection_changed()
        return True

    def _show_source_locations_row_menu(self, pos: QPoint) -> None:
        tree = self._pending_changes_tree
        item = tree.itemAt(pos)
        if item is None or item is self._source_location_empty_item:
            return
        raw = list(item.data(0, Qt.ItemDataRole.UserRole) or [])
        clicked_cells = self._source_location_assignable_cells(
            [(int(row), str(key)) for row, key in raw])
        if not clicked_cells:
            return

        # Right-clicking inside an existing multi-selection preserves it and
        # merely changes the active Explorer/Placement context. Right-clicking
        # an unselected row establishes that row as the sole context target.
        tree.blockSignals(True)
        try:
            if not item.isSelected():
                tree.clearSelection()
                item.setSelected(True)
            tree.setCurrentItem(item)
        finally:
            tree.blockSignals(False)
        self._on_source_target_drawer_selection_changed()
        action_cells = self._source_location_assignable_cells(
            self._selected_source_target_drawer_cells())
        if not action_cells:
            action_cells = clicked_cells

        menu = QMenu(tree)
        apply_action = menu.addAction("Apply changes")
        apply_action.setEnabled(any(
            bool(self._source_target_current_path(row_idx, key))
            for row_idx, key in action_cells))
        apply_action.setToolTip(
            "Commit each selected row's own currently staged source and placement state.")
        reset_action = menu.addAction("Reset")
        reset_action.setEnabled(any(
            cell in self._source_location_initial_states for cell in action_cells))
        reset_action.setToolTip(
            "Restore each selected row's own initial Source Locations source and placement while retaining Datasheet value edits.")
        discard_action = menu.addAction("Discard")
        discard_action.setEnabled(any(
            self._model._cell_has_pending_change(self._rows[row_idx], key)
            for row_idx, key in action_cells))
        apply_action.triggered.connect(lambda:self._apply_selected_source_location_states(action_cells))
        reset_action.triggered.connect(lambda:self._reset_source_location_cells(action_cells))
        def discard():
            count = self._push_discard_command(
                action_cells, "Discard Source Locations changes")
            if count:
                mw = self.window()
                if hasattr(mw, "status_bar"):
                    mw.status_bar.showMessage(
                        f"Discarded {count} Source Locations change(s). Undo is available.")
        discard_action.triggered.connect(discard)
        menu.exec(tree.viewport().mapToGlobal(pos));menu.deleteLater()


    def _review_pending_targets(self, *, open_picker: bool = False) -> None:
        self._show_source_target_drawer()
        unresolved = list(self._model.unresolved_edits())
        if unresolved:
            self._select_source_location_cell(unresolved[0])
        if open_picker:
            self._source_files_tree.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _open_source_target_picker_for_cells(self, cells: list[tuple[int, str]],
                                             *, retarget_all: bool,
                                             title: str) -> None:
        clean_cells = self._source_location_assignable_cells(list(cells))
        if not clean_cells:
            QMessageBox.information(self, "Source Locations", "No applicable field is selected.")
            return
        self._show_source_target_drawer()
        if not self._select_source_location_cell(clean_cells[0]):
            # A normal explicit update may be hidden until Show all edits is enabled.
            self._source_locations_show_all_btn.setChecked(True)
            self._flush_source_locations_refresh()
            self._select_source_location_cell(clean_cells[0])
        self._source_files_tree.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _active_source_target_drawer_cell(
            self, cells: list[tuple[int, str]] | None = None
    ) -> tuple[int, str] | None:
        cells = list(cells if cells is not None else self._selected_source_target_drawer_cells())
        if not cells:
            return None
        current = self._pending_changes_tree.currentItem()
        if current is not None:
            raw = current.data(0, Qt.ItemDataRole.UserRole) or []
            for row_idx, key in raw:
                pair = (int(row_idx), str(key))
                if pair in cells:
                    return pair
        return cells[0]

    def _on_source_target_drawer_selection_changed(self) -> None:
        cells = self._source_location_assignable_cells(
            self._selected_source_target_drawer_cells())
        active = self._active_source_target_drawer_cell(cells)
        active_cells = [active] if active is not None else []
        self._source_target_picker_context_cells = active_cells
        self._source_target_picker_context_description = (
            self._source_location_context_description(active_cells) if active_cells else "")
        selected_pins = sum(
            1 for row_idx, key in cells
            if 0 <= row_idx < len(self._rows)
            and key in (self._rows[row_idx].get("_source_location_pins") or set()))
        self._source_locations_remove_btn.setEnabled(selected_pins > 0)
        self._update_discard_button_states()
        if active is None:
            self._source_preview_path = ""
            self._source_preview_placement = None
            self._source_files_tree.set_applied_path("")
            self._source_placement_tree.clear_preview()
            self._update_source_apply_button()
            return
        row_idx, key = active
        current_path = self._source_target_current_path(row_idx, key)
        self._source_preview_path = str(current_path or "")
        self._source_preview_placement = None
        self._sync_integrated_source_file_selection(self._source_preview_path)
        self._source_files_tree.set_applied_path(
            self._source_location_applied_file_path(row_idx, key))
        self._rebuild_integrated_source_placement()
        self._update_source_apply_button()

    def _source_mod_order(self, infos: list[dict] | None = None) -> list[str]:
        infos = list(infos if infos is not None else self._source_target_file_infos())
        first_order: dict[str, int] = {}
        for info in infos:
            mod_id = str(info.get("mod_id") or "")
            if not mod_id:
                continue
            load_order = int(info.get("load_order") or 0)
            first_order[mod_id] = min(load_order, first_order.get(mod_id, load_order))
        ordered = sorted(first_order, key=lambda mod_id: (first_order[mod_id], mod_id.casefold()))
        bottom_mod = self._bottom_mod_id()
        if bottom_mod in ordered:
            ordered.remove(bottom_mod)
            ordered.insert(0, bottom_mod)
        return ordered

    def _source_mod_color_map(self) -> dict[str, QColor]:
        infos = self._source_target_file_infos()
        mod_ids = self._source_mod_order(infos)
        if list(self._source_mod_colors) != mod_ids:
            # The bottom-most selected/submod is intentionally black even when
            # its physical files appear later in overall load order.
            palette = [
                QColor("#000000"),
                QColor(_REFNODE_COLOR),
                QColor("#24558f"),
                QColor("#2f6f45"),
                QColor("#6d4396"),
                QColor("#8a5a16"),
                QColor("#287275"),
                QColor("#80506a"),
                QColor("#74701f"),
                QColor("#4f568c"),
                QColor("#855334"),
                QColor("#3f7567"),
            ]
            colors: dict[str, QColor] = {}
            for index, mod_id in enumerate(mod_ids):
                colors[mod_id] = QColor(palette[index % len(palette)])
            self._source_mod_colors = colors
        return self._source_mod_colors


    def _update_source_mod_filter_face(self, _unique_mods: OrderedDict | None = None) -> None:
        # Keep the control name stable regardless of which mods are selected.
        self._source_target_filters_btn.setText("Filters")

    def _rebuild_source_target_filter_buttons(self) -> None:
        menu = getattr(self, "_source_target_filters_menu", None)
        if menu is None:
            return
        infos = self._source_target_file_infos()
        valid_mod_ids = {str(info.get("mod_id") or "") for info in infos}
        if not self._source_target_filters_initialized:
            self._source_target_picker_mod_ids = self._default_source_target_mod_ids()
            self._source_target_filters_initialized = True
        else:
            self._source_target_picker_mod_ids.intersection_update(valid_mod_ids)

        mod_records: dict[str, tuple[str, str, int]] = {}
        for info in infos:
            mod_id = str(info.get("mod_id") or "")
            mod_records.setdefault(mod_id, (
                str(info.get("mod_name") or mod_id or "Loaded mod"),
                str(info.get("role") or "dependency"),
                int(info.get("load_order") or 0),
            ))
        unique_mods: OrderedDict[str, tuple[str, str, int]] = OrderedDict(
            (mod_id, mod_records[mod_id])
            for mod_id in self._source_mod_order(infos)
            if mod_id in mod_records)
        colors = self._source_mod_color_map()
        menu.clear()
        self._source_target_mod_buttons = {}
        for mod_id, (mod_name, role, _order) in unique_mods.items():
            role_text = {
                "submod": "bottom-most selected/submod",
                "base": "base/master mod",
                "dependency": "loaded dependency",
            }.get(role, "loaded mod")
            toggle = QToolButton(menu)
            toggle.setText(mod_name)
            toggle.setCheckable(True)
            toggle.setChecked(mod_id in self._source_target_picker_mod_ids)
            toggle.setAutoRaise(True)
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            toggle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            toggle.setMinimumWidth(220)
            colour = colors.get(mod_id, QColor("#888888")).name()
            toggle.setStyleSheet(
                "QToolButton{border:0;text-align:left;padding:3px 12px 3px 7px;"
                f"color:{colour};background:transparent;}}"
                "QToolButton:hover{background:rgba(110,130,150,55);}"
                "QToolButton:checked{font-weight:bold;background:rgba(110,130,150,85);}")
            toggle.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            toggle.setToolTip(
                f"Show writable source files from {mod_name} ({role_text}). "
                "Mod filters combine with OR logic; the text colour is reused "
                "by that mod's explorer filenames.")
            toggle.toggled.connect(
                lambda checked, mid=mod_id:
                self._set_source_target_mod_filter(mid, checked))
            widget_action = QWidgetAction(menu)
            widget_action.setDefaultWidget(toggle)
            menu.addAction(widget_action)
            self._source_target_mod_buttons[mod_id] = toggle

        if unique_mods:
            menu.addSeparator()
        self._source_target_contains_units_action = menu.addAction("Contains units")
        self._source_target_contains_units_action.setCheckable(True)
        self._source_target_contains_units_action.setChecked(
            self._source_target_include_units)
        self._source_target_contains_units_action.setToolTip(
            "Show writable .rul files with a top-level units: section.")
        self._source_target_contains_units_action.toggled.connect(
            self._set_source_target_contains_units_filter)

        self._source_target_without_units_action = menu.addAction("No units")
        self._source_target_without_units_action.setCheckable(True)
        self._source_target_without_units_action.setChecked(
            self._source_target_include_without_units)
        self._source_target_without_units_action.setToolTip(
            "Show writable .rul files without units:. Assigning one creates a "
            "minimal section/entry as needed.")
        self._source_target_without_units_action.toggled.connect(
            self._set_source_target_without_units_filter)

        self._update_source_mod_filter_face(unique_mods)
        self._refresh_source_target_picker_results()

    def _set_source_target_mod_filter(self, mod_id: str, checked: bool) -> None:
        if checked:
            self._source_target_picker_mod_ids.add(mod_id)
        else:
            self._source_target_picker_mod_ids.discard(mod_id)
        self._update_source_mod_filter_face()
        self._refresh_source_target_picker_results()

    def _set_source_target_contains_units_filter(self, checked: bool) -> None:
        self._source_target_include_units = bool(checked)
        self._refresh_source_target_picker_results()

    def _set_source_target_without_units_filter(self, checked: bool) -> None:
        self._source_target_include_without_units = bool(checked)
        self._refresh_source_target_picker_results()

    def _filtered_source_target_infos(self) -> list[dict]:
        infos = filter_target_infos(
            self._source_target_file_infos(),
            selected_mod_ids=set(self._source_target_picker_mod_ids),
            include_contains_units=self._source_target_include_units,
            include_without_units=self._source_target_include_without_units,
            search_text="",
        )
        search = self._source_target_filename_search.text().strip().casefold()
        if not search:
            return infos
        return [
            info for info in infos
            if search in self._source_explorer_visible_relative(info).casefold()
        ]

    def _refresh_source_target_picker_results(self) -> None:
        tree = getattr(self, "_source_files_tree", None)
        if tree is None:
            return
        expanded = set()
        for iterator in range(tree.topLevelItemCount()):
            stack = [tree.topLevelItem(iterator)]
            while stack:
                item = stack.pop()
                folder = str(item.data(0, _SourceFilesTree.FolderRole) or "")
                if folder and item.isExpanded():
                    expanded.add(folder)
                stack.extend(item.child(i) for i in range(item.childCount()))
        selected_path = self._source_preview_path
        active_cells = self._source_location_assignable_cells(
            self._selected_source_target_drawer_cells())
        applied_path = (self._source_location_applied_file_path(*active_cells[0])
                        if active_cells else "")
        tree.blockSignals(True)
        try:
            tree.clear()
            folder_items: dict[str, QTreeWidgetItem] = {}
            infos = sorted(self._filtered_source_target_infos(), key=lambda info: (
                str(Path(self._source_explorer_visible_relative(info)).parent).casefold(),
                str(info.get("filename") or "").casefold(),
                str(info.get("mod_name") or "").casefold(),
                str(info.get("display_path") or "").casefold(),
            ))
            colors = self._source_mod_color_map()
            selected_item = None
            search_active = bool(self._source_target_filename_search.text().strip())
            for info in infos:
                relative = self._source_explorer_visible_relative(info)
                parts = [part for part in relative.replace("\\", "/").split("/") if part]
                filename = parts[-1] if parts else str(info.get("filename") or "")
                folders = parts[:-1]
                parent = None
                accumulated: list[str] = []
                for folder_name in folders:
                    accumulated.append(folder_name)
                    folder_path = "/".join(accumulated)
                    folder_item = folder_items.get(folder_path)
                    if folder_item is None:
                        folder_item = QTreeWidgetItem([folder_name])
                        folder_item.setData(0, _SourceFilesTree.FolderRole, folder_path)
                        if parent is None:
                            tree.addTopLevelItem(folder_item)
                        else:
                            parent.addChild(folder_item)
                        folder_items[folder_path] = folder_item
                    parent = folder_item
                file_item = QTreeWidgetItem([filename])
                path = str(info.get("path") or "")
                mod_id = str(info.get("mod_id") or "")
                file_item.setData(0, _SourceFilesTree.PathRole, path)
                file_item.setData(0, _SourceFilesTree.ModRole, mod_id)
                file_item.setData(
                    0, _SourceFilesTree.AppliedRole,
                    bool(applied_path and self._canonical_source_path(path)
                         == self._canonical_source_path(applied_path)))
                file_item.setForeground(
                    0, QBrush(colors.get(mod_id, QColor("#8da2b8"))))
                file_item.setToolTip(
                    0, f"{info.get('display_path') or target_display_path(info)}\n{Path(path).resolve()}")
                if parent is None:
                    tree.addTopLevelItem(file_item)
                else:
                    parent.addChild(file_item)
                if (selected_path and self._canonical_source_path(path)
                        == self._canonical_source_path(selected_path)):
                    selected_item = file_item
            for folder_path, item in folder_items.items():
                item.setExpanded(search_active or folder_path in expanded)
            if selected_item is not None:
                tree.setCurrentItem(selected_item)
                selected_item.setSelected(True)
                tree.scrollToItem(selected_item)
        finally:
            tree.blockSignals(False)
        self._rebuild_integrated_source_placement()
        self._update_source_apply_button()

    def _sync_integrated_source_file_selection(self, path: str) -> None:
        tree = getattr(self, "_source_files_tree", None)
        if tree is None:
            return
        tree.set_applied_path(path)
        tree.blockSignals(True)
        try:
            tree.clearSelection()
            tree.setCurrentItem(None)
            if not path:
                return
            wanted = self._canonical_source_path(path)
            stack = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
            while stack:
                item = stack.pop(0)
                item_path = str(item.data(0, _SourceFilesTree.PathRole) or "")
                if item_path and self._canonical_source_path(item_path) == wanted:
                    tree.clearSelection()
                    tree.setCurrentItem(item)
                    item.setSelected(True)
                    tree.scrollToItem(item)
                    return
                stack[0:0] = [item.child(i) for i in range(item.childCount())]
        finally:
            tree.blockSignals(False)

    def _set_source_apply_context(self, context: str) -> None:
        self._source_apply_context = (
            "placement" if str(context) == "placement" else "explorer")
        self._update_source_apply_button()

    @staticmethod
    def _source_placement_candidate_label(placement: dict | None) -> str:
        if not isinstance(placement, dict):
            return ""
        kind = str(placement.get("kind") or "")
        if kind == "section":
            return str(placement.get("section_position") or "section position")
        if kind == "unit":
            before = str(placement.get("before_type") or "")
            after = str(placement.get("after_type") or "")
        else:
            before = str(placement.get("before_key") or "")
            after = str(placement.get("after_key") or "")
        if after and before:
            return f"between {after} and {before}"
        if after:
            return f"after {after}"
        if before:
            return f"before {before}"
        return "selected position"

    @staticmethod
    def _source_placement_template_signature(placement: dict | None) -> tuple:
        placement = dict(placement or {})
        kind = str(placement.get("kind") or "")
        if kind == "section":
            return (kind, str(placement.get("section_position") or ""))
        if kind == "unit":
            return (kind, str(placement.get("before_type") or ""),
                    str(placement.get("after_type") or ""))
        if kind == "key":
            return (kind, str(placement.get("parent") or ""),
                    str(placement.get("before_key") or ""),
                    str(placement.get("after_key") or ""))
        return ()

    def _source_placement_for_template(self, cell: tuple[int, str], path: str,
                                       template: dict | None) -> dict | None:
        """Translate the active placement choice to one selected row when possible."""
        if not isinstance(template, dict) or not template:
            return None
        contexts = self._source_location_contexts([cell])
        if not contexts:
            return None
        plan = self._source_placement_plan(contexts[0], path)
        wanted = self._source_placement_template_signature(template)
        candidates: list[dict] = []
        default = plan.get("default") if isinstance(plan, dict) else None
        if isinstance(default, dict):
            candidates.append(dict(default))
        for row in list((plan or {}).get("rows") or []):
            placement = row.get("placement") if isinstance(row, dict) else None
            if isinstance(placement, dict):
                candidates.append(dict(placement))
        for candidate in candidates:
            if self._source_placement_template_signature(candidate) == wanted:
                # Blank-row choice belongs to the shared physical entry placement.
                # Preserve an explicit false as well as true so a batch template
                # can clear an older per-row spacing preference.
                template_nested = template.get("entry_placement")
                has_blank_setting = (
                    "blank_row_above_entry" in template
                    or (isinstance(template_nested, dict)
                        and "blank_row_above_entry" in template_nested))
                blank_row = bool(
                    template.get("blank_row_above_entry")
                    or (isinstance(template_nested, dict)
                        and template_nested.get("blank_row_above_entry")))
                if has_blank_setting:
                    if str(candidate.get("kind") or "") in {"unit", "section"}:
                        candidate["blank_row_above_entry"] = blank_row
                    elif isinstance(candidate.get("entry_placement"), dict):
                        nested = dict(candidate.get("entry_placement") or {})
                        nested["blank_row_above_entry"] = blank_row
                        candidate["entry_placement"] = nested
                return candidate
        return None

    def _apply_source_selection_template(self, cells: list[tuple[int, str]], path: str,
                                         placement: dict | None, *, description: str) -> int:
        """Apply an explicit Explorer/Placement choice to all compatible selected rows."""
        clean = self._source_location_assignable_cells(cells)
        if not clean or not path or not isinstance(placement, dict):
            return 0
        active = self._active_source_target_drawer_cell(clean)
        assignments: dict[tuple[int, str], dict] = {}
        for cell in clean:
            mapped = self._source_placement_for_template(cell, path, placement)
            if mapped is None and cell == active:
                mapped = dict(placement)
            if mapped is None:
                continue
            assignments[cell] = {"path": path, "placement": mapped}
        if not assignments:
            return 0
        template_nested = placement.get("entry_placement") if isinstance(placement, dict) else None
        has_blank_setting = (
            isinstance(placement, dict)
            and ("blank_row_above_entry" in placement
                 or (isinstance(template_nested, dict)
                     and "blank_row_above_entry" in template_nested)))
        if has_blank_setting:
            blank_row = bool(
                placement.get("blank_row_above_entry")
                or (isinstance(template_nested, dict)
                    and template_nested.get("blank_row_above_entry")))
            for row_idx, key in assignments:
                pref_key = self._source_blank_preference_key(row_idx, key, path)
                if pref_key is not None:
                    self._source_blank_row_preferences[pref_key] = blank_row
        self._apply_source_explorer_assignments(assignments, description=description)
        skipped = len(clean) - len(assignments)
        if skipped > 0:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage(
                    f"Committed {len(assignments)} selected field(s); skipped {skipped} incompatible placement target(s).")
        return len(assignments)

    def _apply_selected_source_location_states(
            self, cells: list[tuple[int, str]]) -> int:
        """Commit each selected row's own staged source/placement state.

        This is the right-click batch Apply behavior. It deliberately ignores the
        active row's uncommitted Explorer/Placement preview so that one row never
        becomes an accidental template for the rest of the selection.
        """
        clean = self._source_location_assignable_cells(cells)
        assignments: dict[tuple[int, str], dict] = {}
        for cell in clean:
            row_idx, key = cell
            path = self._source_target_current_path(row_idx, key)
            if not path:
                continue
            placement = dict((self._rows[row_idx].get("_source_placements") or {}).get(key) or {})
            if not placement:
                contexts = self._source_location_contexts([cell])
                plan = self._source_placement_plan(contexts[0], path) if contexts else {}
                default = plan.get("default") if isinstance(plan, dict) else None
                placement = dict(default or {})
            # A row's own staged blank-row preference is part of its individual
            # state for context-menu Apply. Preserve an explicit false as well as
            # true, and attach it to the physical entry placement when this row is
            # a projected inner key.
            pref_key = self._source_blank_preference_key(row_idx, key, path)
            if placement and pref_key is not None and pref_key in self._source_blank_row_preferences:
                blank_row = bool(self._source_blank_row_preferences[pref_key])
                if str(placement.get("kind") or "") in {"unit", "section"}:
                    placement["blank_row_above_entry"] = blank_row
                elif isinstance(placement.get("entry_placement"), dict):
                    nested = dict(placement.get("entry_placement") or {})
                    nested["blank_row_above_entry"] = blank_row
                    placement["entry_placement"] = nested
            assignments[cell] = {"path": path, "placement": placement if placement else None}
        if not assignments:
            return 0
        self._apply_source_explorer_assignments(
            assignments, description="Apply Source Locations selection")
        return len(assignments)

    def _update_source_apply_button(self) -> None:
        button = getattr(self, "_source_locations_apply_btn", None)
        if button is None:
            return
        cells = self._source_location_assignable_cells(
            self._selected_source_target_drawer_cells())
        if not cells:
            button.setEnabled(False)
            button.setToolTip("Select a Source Locations field first.")
            return
        count_text = f" to {len(cells)} selected fields" if len(cells) > 1 else ""
        if self._source_apply_context == "placement":
            tree = getattr(self, "_source_placement_tree", None)
            placement = tree.selected_placement() if tree is not None else None
            button.setEnabled(isinstance(placement, dict))
            label = self._source_placement_candidate_label(placement)
            button.setToolTip(
                f"Apply placement{count_text}: {label}" if label
                else "No valid placement candidate is selected.")
            return
        tree = getattr(self, "_source_files_tree", None)
        path = tree.current_file_path() if tree is not None else ""
        button.setEnabled(bool(path))
        button.setToolTip(
            f"Apply source{count_text}: {Path(path).name}" if path
            else "No source file candidate is selected.")

    def _refresh_active_source_location_preview_display(self) -> None:
        cells = self._source_location_assignable_cells(
            self._selected_source_target_drawer_cells())
        active = self._active_source_target_drawer_cell(cells)
        if active is None:
            return
        item = self._source_location_item_for_cell(active)
        if item is None:
            return
        row_idx, key = active
        target = self._source_target_current_path(row_idx, key)
        self._apply_source_location_item_presentation(item, row_idx, key, target)
        self._pending_changes_tree.viewport().update()

    def _on_source_blank_row_above_entry_toggled(self, checked: bool) -> None:
        tree = getattr(self, "_source_placement_tree", None)
        if tree is not None:
            tree.set_blank_row_preview(bool(checked))
        active = self._active_source_target_drawer_cell(
            self._source_location_assignable_cells(self._selected_source_target_drawer_cells()))
        pref_key = (self._source_blank_preference_key(active[0], active[1], self._source_preview_path)
                    if active is not None else None)
        if pref_key is not None:
            self._source_blank_row_preferences[pref_key] = bool(checked)
        if isinstance(self._source_preview_placement, dict):
            self._source_preview_placement = dict(self._source_preview_placement)
            self._source_preview_placement["blank_row_above_entry"] = bool(checked)
        self._refresh_active_source_location_preview_display()
        self._update_source_apply_button()

    def _apply_source_locations_candidate(self) -> None:
        if self._source_apply_context == "placement":
            tree = getattr(self, "_source_placement_tree", None)
            if tree is not None:
                tree.activate_current_candidate()
            return
        tree = getattr(self, "_source_files_tree", None)
        if tree is not None:
            tree.activate_current_file()

    def _on_integrated_source_file_highlighted(self, path: str) -> None:
        self._source_apply_context = "explorer"
        self._source_preview_path = str(path or "")
        self._source_preview_placement = None
        self._rebuild_integrated_source_placement()
        self._refresh_active_source_location_preview_display()
        self._update_source_apply_button()

    def _on_integrated_source_file_activated(self, path: str) -> None:
        cells = self._source_location_assignable_cells(
            self._selected_source_target_drawer_cells())
        if not cells:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage("Select a Source Locations field before assigning a file.")
            return
        same_preview = bool(
            self._source_preview_path
            and self._canonical_source_path(self._source_preview_path)
            == self._canonical_source_path(path))
        self._source_preview_path = str(path or "")
        if not same_preview or not isinstance(self._source_preview_placement, dict):
            self._rebuild_integrated_source_placement()
        placement = self._source_preview_placement
        if not isinstance(placement, dict):
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage(
                    "Apply a valid placement before assigning the highlighted file.")
            self._set_source_apply_context("placement")
            return
        self._last_source_location_directory = str(Path(path).parent)
        applied_count = self._apply_source_selection_template(
            cells, str(path), placement, description="Change source location")
        if applied_count <= 0:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage(
                    "The selected source/placement is not applicable to the selected fields.")
            return
        self._source_files_tree.set_applied_path(path)
        self._sync_integrated_source_file_selection(path)
        self._update_source_apply_button()

    def _rebuild_integrated_source_placement(self) -> None:
        placement_tree = getattr(self, "_source_placement_tree", None)
        if placement_tree is None:
            return
        cells = self._source_location_assignable_cells(
            self._selected_source_target_drawer_cells())
        active = self._active_source_target_drawer_cell(cells)
        if active is None:
            placement_tree.clear_preview()
            self._source_preview_placement = None
            checkbox = getattr(self, "_source_blank_row_above_entry", None)
            if checkbox is not None:
                checkbox.setVisible(False)
            self._update_source_apply_button()
            return
        if not self._source_preview_path:
            placement_tree.clear_preview("Select a source file.")
            self._source_preview_placement = None
            checkbox = getattr(self, "_source_blank_row_above_entry", None)
            if checkbox is not None:
                checkbox.setVisible(False)
            self._update_source_apply_button()
            return
        contexts = self._source_location_contexts([active])
        if not contexts:
            placement_tree.clear_preview("The selected field is unavailable.")
            self._source_preview_placement = None
            checkbox = getattr(self, "_source_blank_row_above_entry", None)
            if checkbox is not None:
                checkbox.setVisible(False)
            self._update_source_apply_button()
            return
        context = contexts[0]
        plan = self._source_placement_plan(context, self._source_preview_path)
        pending_label = str(plan.get("pending_text") or context.get("key") or "pending entry")

        preferred_candidate = (dict(self._source_preview_placement)
                               if isinstance(self._source_preview_placement, dict) else None)
        assigned_path = str(context.get("target_path") or context.get("current_path") or "")
        same_applied_file = bool(
            assigned_path and self._canonical_source_path(assigned_path)
            == self._canonical_source_path(self._source_preview_path))
        applied_placement = (
            dict(context.get("placement") or {})
            if same_applied_file and isinstance(context.get("placement"), dict)
            and context.get("placement") else None)
        # An existing explicit field has a real physical position even when no
        # pending placement metadata has been staged. Treat that exact current
        # position as applied in its own file. Implicit/default insertions have
        # no physical applied row until a destination/placement is accepted.
        if (applied_placement is None and same_applied_file
                and context.get("current_path")
                and self._canonical_source_path(str(context.get("current_path") or ""))
                    == self._canonical_source_path(self._source_preview_path)
                and isinstance(plan.get("default"), dict)):
            applied_placement = dict(plan.get("default") or {})

        # A stored/physical placement is a useful preferred candidate only in
        # its actual destination. In an alternate highlighted file the plan's
        # inferred default becomes the preview candidate, never a fabricated
        # applied row.
        if preferred_candidate is None and applied_placement is not None:
            preferred_candidate = dict(applied_placement)
        placement_tree.set_plan(
            plan, pending_label, applied_placement=applied_placement,
            preferred_candidate=preferred_candidate)
        self._source_preview_placement = placement_tree.selected_placement()

        row_idx, key = active
        pending_keys = self._pending_new_entry_keys(row_idx, self._source_preview_path)
        creator = self._pending_new_entry_creator_key(row_idx, self._source_preview_path)
        preview_operation = self._source_target_operation(
            row_idx, key, self._source_preview_path)
        if (preview_operation == "Insert Key"
                and not self._source_target_physically_has_unit(
                    row_idx, self._source_preview_path)
                and not pending_keys):
            # A merely previewed new destination is not in _edited_keys yet, so
            # operation inference initially sees no creator. Match the Source
            # Locations row presentation and treat this one field as the
            # prospective entry creator.
            preview_operation = "Insert Entry"
        physically_missing_entry = bool(
            self._source_preview_path
            and not self._source_target_physically_has_unit(row_idx, self._source_preview_path))
        creator_for_target = creator or (key if physically_missing_entry and not pending_keys else "")
        creates_entry = bool(
            physically_missing_entry
            and creator_for_target == key
            and preview_operation not in {"Delete", "Unresolved target"})
        checkbox = getattr(self, "_source_blank_row_above_entry", None)
        if checkbox is not None:
            state_source = preferred_candidate or applied_placement or self._source_preview_placement or {}
            blank_checked = self._source_blank_row_preference(
                row_idx, key, self._source_preview_path, state_source)
            checkbox.blockSignals(True)
            try:
                checkbox.setVisible(creates_entry)
                checkbox.setChecked(blank_checked if creates_entry else False)
            finally:
                checkbox.blockSignals(False)
            placement_tree.set_blank_row_preview(creates_entry and blank_checked)
            if isinstance(self._source_preview_placement, dict):
                if creates_entry:
                    self._source_preview_placement["blank_row_above_entry"] = blank_checked
                else:
                    self._source_preview_placement.pop("blank_row_above_entry", None)
        self._update_source_apply_button()

    def _on_integrated_source_placement_highlighted(self, placement) -> None:
        self._source_apply_context = "placement"
        self._source_preview_placement = (
            dict(placement) if isinstance(placement, dict) else None)
        checkbox = getattr(self, "_source_blank_row_above_entry", None)
        if isinstance(self._source_preview_placement, dict) and checkbox is not None and checkbox.isVisible():
            self._source_preview_placement["blank_row_above_entry"] = checkbox.isChecked()
        self._refresh_active_source_location_preview_display()
        self._update_source_apply_button()

    def _on_integrated_source_placement_activated(self, placement) -> None:
        if not isinstance(placement, dict):
            return
        self._source_apply_context = "placement"
        applied = dict(placement)
        checkbox = getattr(self, "_source_blank_row_above_entry", None)
        if checkbox is not None and checkbox.isVisible():
            applied["blank_row_above_entry"] = checkbox.isChecked()
        self._source_preview_placement = dict(applied)
        cells = self._source_location_assignable_cells(
            self._selected_source_target_drawer_cells())
        active = self._active_source_target_drawer_cell(cells)
        if active is not None and self._source_preview_path:
            pref_key = self._source_blank_preference_key(
                active[0], active[1], self._source_preview_path)
            if pref_key is not None:
                self._source_blank_row_preferences[pref_key] = bool(
                    applied.get("blank_row_above_entry"))
        if not cells or not self._source_preview_path:
            self._update_source_apply_button()
            return

        path = str(self._source_preview_path)
        self._last_source_location_directory = str(Path(path).parent)
        applied_count = self._apply_source_selection_template(
            cells, path, applied, description="Change source location and placement")
        if applied_count <= 0:
            self._update_source_apply_button()
            return
        self._source_files_tree.set_applied_path(path)
        self._sync_integrated_source_file_selection(path)
        self._source_placement_changed_rows.update(row for row, _key in cells)
        self._source_placement_refresh_timer.start()
        self._source_target_snapshot_timer.start()
        self._update_change_action_buttons()
        self._refresh_active_source_location_preview_display()
        self._update_source_apply_button()

    def _flush_integrated_source_placement_refresh(self) -> None:
        rows = set(self._source_placement_changed_rows)
        self._source_placement_changed_rows.clear()
        if rows:
            self._queue_source_locations_refresh(rows)

    def _adjust_source_workspace_font(self, delta: int) -> None:
        updated = max(6, min(20, int(self._source_workspace_font_size) + int(delta)))
        if updated == self._source_workspace_font_size:
            return
        self._source_workspace_font_size = updated
        self._apply_source_workspace_font()

    def _apply_source_workspace_font(self) -> None:
        for widget in (getattr(self, "_source_files_tree", None),
                       getattr(self, "_source_placement_tree", None)):
            if widget is None:
                continue
            font = widget.font()
            font.setPointSize(int(self._source_workspace_font_size))
            widget.setFont(font)
            widget.header().setFont(font)
            widget.header().setMinimumHeight(
                max(20, int(self._source_workspace_font_size * 2.2)))

    def _refresh_source_target_drawer_targets(self) -> None:
        """Compatibility wrapper for existing callers; the panel refresh is lazy."""
        rows = self._model.dirty_row_indices() if self._model is not None else set()
        rows.update(
            row_idx for row_idx, row in enumerate(self._rows)
            if row.get("_source_location_pins"))
        self._queue_source_locations_refresh(rows)

    def _clear_selected_source_targets(self) -> None:
        cells = self._selected_source_target_drawer_cells()
        changed = self._model.clear_edit_targets_bulk(cells)
        committed_changed = self._set_source_cells_committed(cells, False)
        if changed or committed_changed:
            rows = {row_idx for row_idx, _key in cells}
            self._queue_source_locations_refresh(rows or None, full=not bool(rows))
            self._source_target_snapshot_timer.start()
            self._update_change_action_buttons()
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage(
                    f"Cleared source target for {max(changed, committed_changed)} field(s).")

    def _hide_source_target_drawer(self) -> None:
        if self._source_locations_maximized:
            self._table_container.setVisible(True)
            self._source_locations_maximized = False
            self._source_target_splitter.set_handle_maximized(False)
        self._source_target_drawer.setVisible(False)
        self._source_target_splitter.setSizes([max(1, self._source_target_splitter.height()), 0])
        self._update_source_target_button()
        self._update_discard_button_states()

    def _unresolved_source_target_count(self) -> int:
        return len(self._model.unresolved_edits()) if hasattr(self._model, "unresolved_edits") else 0

    def _ensure_unit_target_entry(self, row: dict, target_path: str, loaded,
                                  placement: dict | None = None) -> object:
        """Return/create the exact physical unit node selected for one field."""
        return ensure_unit_target_entry(
            row, target_path, getattr(loaded, "doc", None), placement=placement)

    @staticmethod
    def _unit_node_has_flat_key(node, key: str) -> bool:
        """Check one flat datasheet key against an exact ruamel unit node."""
        if not isinstance(node, Mapping):
            return False
        if key.startswith("stats."):
            stats = node.get("stats") or {}
            return isinstance(stats, Mapping) and key[6:] in stats
        if key.startswith("_comment."):
            from ..model.units_mapper import _COMMENT_TARGET, _get_inline_comment
            target = _COMMENT_TARGET.get(key)
            return bool(target and _get_inline_comment(node, target))
        return key in node

    @staticmethod
    def _target_unit_node_in_loaded_file(loaded, unit_type: str,
                                         placement: dict | None = None):
        doc = getattr(loaded, "doc", None)
        if not isinstance(doc, Mapping):
            return None
        units = doc.get("units") or []
        if not isinstance(units, (list, tuple)):
            return None
        matches = [node for node in units
                   if isinstance(node, Mapping) and str(node.get("type") or "") == unit_type]
        if not matches:
            return None
        requested = (placement or {}).get("unit_occurrence")
        if requested is None:
            return matches[-1]
        try:
            occurrence = int(requested)
        except (TypeError, ValueError):
            return None
        return matches[occurrence] if 0 <= occurrence < len(matches) else None

    def _source_target_preflight_errors(self, dirty_indices: set[int], path_to_lf: dict[str, object]) -> list[str]:
        """Revalidate disk snapshots and exact source ownership before mutation."""
        errors: list[str] = []
        affected_paths: set[str] = set()
        for row_idx in dirty_indices:
            if not (0 <= row_idx < len(self._rows)):
                continue
            row = self._rows[row_idx]
            affected_paths.update(str(path or "") for path in (row.get("_edited_keys") or {}).values())
            affected_paths.update(str(path or "") for path in (row.get("_deleted_keys") or {}).values())

        for path_str in sorted(path for path in affected_paths if path):
            loaded = path_to_lf.get(path_str)
            if loaded is None:
                continue
            try:
                current_text = Path(path_str).read_text(encoding="utf-8")
            except Exception as exc:
                errors.append(f"{path_str}: could not re-read target ({exc})")
                continue
            if current_text != str(getattr(loaded, "raw_text", "") or ""):
                errors.append(
                    f"{path_str}: file changed on disk after it was loaded; reload before saving")

        for row_idx in sorted(dirty_indices):
            if not (0 <= row_idx < len(self._rows)):
                continue
            row = self._rows[row_idx]
            unit_type = str(row.get("type") or "<missing type>")
            original_sources = row.get("_original_field_sources") or {}
            original_nodes = row.get("_original_field_source_nodes") or {}
            edited = row.get("_edited_keys") or {}
            deleted = row.get("_deleted_keys") or {}

            # A previous staged transaction can leave the in-memory ruamel
            # nodes already mutated while disk remains unchanged. Those edits
            # are idempotent and must remain retryable; disk snapshot checks
            # above still prevent overwriting external changes.
            if row.get("_source_target_staged"):
                continue

            # Every field inserted into one newly-created physical unit shares
            # the same unit-entry/section placement. Conflicting per-field choices
            # are unsafe because only one minimal unit entry will be created.
            new_entry_placements: dict[str, set[tuple]] = {}
            for pending_key, pending_target in edited.items():
                pending_target = str(pending_target or "")
                loaded = path_to_lf.get(pending_target)
                if not pending_target or loaded is None:
                    continue
                existing_node = self._target_unit_node_in_loaded_file(
                    loaded, unit_type, (row.get("_source_placements") or {}).get(pending_key))
                if existing_node is not None:
                    continue
                placement = dict((row.get("_source_placements") or {}).get(pending_key) or {})
                entry_placement = placement
                if (str(placement.get("kind") or "") == "key"
                        and isinstance(placement.get("entry_placement"), dict)):
                    entry_placement = dict(placement.get("entry_placement") or {})
                signature = (
                    str(entry_placement.get("kind") or "unit"),
                    str(entry_placement.get("section_position") or "bottom"),
                    int(entry_placement.get("unit_index") or 0),
                )
                new_entry_placements.setdefault(pending_target, set()).add(signature)
            for pending_target, signatures in new_entry_placements.items():
                if len(signatures) > 1:
                    errors.append(
                        f"{unit_type}: fields targeting a new unit entry in {pending_target} "
                        "have conflicting unit/section placements")

            for key, source in deleted.items():
                source = str(source or "")
                source_node = original_nodes.get(key)
                if not source or not self._unit_node_has_flat_key(source_node, key):
                    errors.append(
                        f"{unit_type}.{key}: original source key is no longer available in {source}")

            for key, target in edited.items():
                target = str(target or "")
                original = ("" if self._source_location_original_is_implicit(row, key)
                            else str(original_sources.get(key) or ""))
                if original:
                    source_node = original_nodes.get(key)
                    if not self._unit_node_has_flat_key(source_node, key):
                        errors.append(
                            f"{unit_type}.{key}: expected update source key is no longer available in {original}")
                if not target:
                    continue
                placement = dict((row.get("_source_placements") or {}).get(key) or {})
                target_node = None
                occurrence = placement.get("unit_occurrence")
                if occurrence is not None:
                    target_node = (row.get("_target_nodes") or {}).get((target, int(occurrence)))
                if target_node is None and occurrence is None:
                    target_node = (row.get("_all_source_nodes") or {}).get(target)
                if target_node is None and target in path_to_lf:
                    target_node = self._target_unit_node_in_loaded_file(
                        path_to_lf[target], unit_type, placement)
                source_node = original_nodes.get(key)
                # Reordering the owning node is valid; insertion into any other
                # physical occurrence/file must not overwrite an existing key.
                if (target_node is not None and target_node is not source_node
                        and self._unit_node_has_flat_key(target_node, key)):
                    errors.append(
                        f"{unit_type}.{key}: selected target occurrence already contains this key")
        return list(dict.fromkeys(errors))

    @staticmethod
    def _change_review_value_text(value) -> str:
        # In the unit model an actual supported YAML null is represented by the
        # literal display string "~" (not Python None). None means no field value.
        if value is None:
            return "Not set"
        if isinstance(value, str):
            return '""' if value == "" else value
        if isinstance(value, Mapping):
            return "{…}" if value else "{}"
        if isinstance(value, (list, tuple)):
            return "[" + ", ".join(str(part) for part in value) + "]"
        return str(value)

    @staticmethod
    def _change_review_location_label(path: str) -> str:
        """Use compact filenames in review Location cells; full paths stay internal."""
        text = str(path or "")
        if not text:
            return ""
        try:
            return Path(text).name or text
        except Exception:
            return text

    def _change_review_semantic_value_state(
            self, row: dict, key: str, *, original: bool) -> tuple[str, str, bool]:
        """Return only the visible value, shared colour kind, and absence state.

        Provenance/default/fallback qualifiers belong in the tooltip, not in the
        compact Value column.
        """
        if original:
            values = row.get("_original_values") or {}
            value = values.get(key, row.get(key))
            sources = row.get("_original_field_sources") or {}
        else:
            value = row.get(key)
            sources = row.get("_field_sources") or {}
        kind = semantic_value_kind_for_row(row, key, original=original)
        source = str(sources.get(key) or "")
        if kind == "normal" and not source and (value is None or value == ""):
            return "Not set", "bold", True
        return self._change_review_value_text(value), kind, False

    def _change_review_semantic_value_tooltip(
            self, row: dict, key: str, *, original: bool) -> str:
        """Explain semantic value provenance without cluttering the Value cell."""
        kind = semantic_value_kind_for_row(row, key, original=original)
        if kind == "compatibility":
            label = OXC_COMPATIBILITY_LABEL
        elif kind == "engine_default":
            label = ENGINE_DEFAULT_LABEL
        elif kind == "inherited":
            label = "Inherited value"
        else:
            return ""
        sources = (row.get("_original_field_sources") or {}
                   if original else row.get("_field_sources") or {})
        source = str(sources.get(key) or "")
        if source:
            return f"{label}.\nSource: {source}"
        return f"{label}."

    @staticmethod
    def _change_review_field_will_write(row: dict, key: str) -> bool:
        """Mirror the current expand_unit value-emission rules for one field."""
        value = row.get(key)
        if key.startswith("stats."):
            return value is not None and value != ""
        if key.startswith("_comment."):
            return bool(str(value or ""))
        if value is None:
            return False
        if key in UNIT_RAW_YAML_FIELDS:
            return bool(str(value).strip())
        return True

    def _change_review_new_entry_has_supporting_field(
            self, row: dict, keys: list[str]) -> bool:
        """Whether a new unit entry will contain content beyond its mandatory type."""
        for key in keys:
            # expand_unit creates the stats mapping before testing individual
            # stat values, so a staged stat has a structural effect even when
            # its scalar is currently empty.
            if str(key).startswith("stats."):
                return True
            if str(key).startswith("_comment."):
                continue
            if self._change_review_field_will_write(row, str(key)):
                return True
        return False

    @staticmethod
    def _change_review_blank_row_from_placement(placement: dict | None) -> bool:
        placement = dict(placement or {})
        if bool(placement.get("blank_row_above_entry")):
            return True
        nested = placement.get("entry_placement")
        return bool(isinstance(nested, dict) and nested.get("blank_row_above_entry"))

    def _change_review_type_identity_tooltip(
            self, row: dict, unit_type: str, target: str, *, blank_row: bool) -> str:
        """Explain the generated structural - type row and its identity source."""
        sources = row.get("_original_field_sources") or row.get("_field_sources") or {}
        source = str(sources.get("type") or "")
        lines = [
            f"Entry identity comes from the selected unit's type value: {unit_type}.",
            "The destination does not currently contain this unit, so the editor will "
            "create a new '- type: …' entry before writing any applicable fields.",
        ]
        if source:
            lines.append(f"Type identity source: {source}")
        else:
            lines.append("Type identity source: the loaded composite unit identity.")
        if target:
            lines.append(f"Destination: {target}")
        if blank_row:
            lines.append("One blank YAML row will be inserted immediately above the new entry.")
        return "\n".join(lines)

    def _change_preview_entries(self, dirty_indices: set[int] | None = None) -> list[dict]:
        """Build canonical Field / Value / Location review records."""
        if dirty_indices is None:
            dirty_indices = set(self._model.dirty_row_indices())
        entries: list[dict] = []
        for row_idx in sorted(dirty_indices):
            if not (0 <= row_idx < len(self._rows)):
                continue
            row = self._rows[row_idx]
            unit_type = str(row.get("type") or "<missing type>")
            original_sources = row.get("_original_field_sources") or {}
            original_values = row.get("_original_values") or {}
            edited = row.get("_edited_keys") or {}
            deleted = row.get("_deleted_keys") or {}
            placements = row.get("_source_placements") or {}
            row_entries: list[dict] = []

            def value_changed(field_key: str, current_value) -> bool:
                if field_key not in original_values:
                    return False
                try:
                    from ..model.unit_defaults import values_equal
                    return not values_equal(original_values.get(field_key), current_value)
                except Exception:
                    return original_values.get(field_key) != current_value

            new_entry_targets: OrderedDict[str, str] = OrderedDict()
            for raw_key, raw_target in edited.items():
                target = str(raw_target or "")
                if not target or self._source_target_physically_has_unit(row_idx, target):
                    continue
                canonical = self._canonical_source_path(target)
                new_entry_targets.setdefault(canonical, target)

            for key, target in edited.items():
                key = str(key)
                target = str(target or "")
                implicit_original = self._source_location_original_is_implicit(row, key)
                original_source = "" if implicit_original else str(original_sources.get(key) or "")
                current_value = row.get(key)
                current_text = self._change_review_value_text(current_value)
                old_value_text, old_value_kind, old_missing = (
                    self._change_review_semantic_value_state(row, key, original=True))
                changed_value = value_changed(key, current_value)
                will_write = self._change_review_field_will_write(row, key)
                explicitizes_implicit = bool(implicit_original and will_write)

                if changed_value or explicitizes_implicit:
                    new_kind = "bold" if current_text == "Not set" else "green"
                    value_text = f"{old_value_text} → {current_text}"
                    value_segments = [
                        (old_value_text, old_value_kind), (" → ", "normal"),
                        (current_text, new_kind),
                    ]
                else:
                    value_text = old_value_text
                    value_segments = [(old_value_text, old_value_kind)]

                semantic_detail = self._change_review_semantic_value_tooltip(
                    row, key, original=True)
                value_detail = semantic_detail
                if old_missing and not will_write:
                    value_detail = (
                        "Not set — no explicit, inherited, engine-default, or compatibility "
                        "value. No field value will be written unless a value is entered.")
                elif explicitizes_implicit and not changed_value:
                    explicit_detail = (
                        "The effective value is unchanged, but it will be written explicitly "
                        "at the selected source location.")
                    value_detail = "\n".join(
                        part for part in (semantic_detail, explicit_detail) if part)

                placement = dict(placements.get(key) or {})
                occurrence_move = bool(
                    original_source and target == original_source and placement
                    and placement.get("source_occurrence") is not None
                    and placement.get("unit_occurrence") is not None
                    and int(placement.get("source_occurrence"))
                        != int(placement.get("unit_occurrence")))
                operation = "Update"
                operation_detail = "Update"
                if occurrence_move:
                    operation = "Move"
                    operation_detail = (
                        f"Move occurrence {int(placement.get('source_occurrence')) + 1} → "
                        f"{int(placement.get('unit_occurrence')) + 1}")
                elif original_source and target == original_source and placement:
                    operation = "Reorder"
                    operation_detail = f"Reorder — {placement.get('basis') or 'selected position'}"
                elif original_source and target != original_source:
                    operation = "Move"
                    operation_detail = "Move source location"
                elif not original_source:
                    operation = self._source_target_operation(row_idx, key, target)
                    operation_detail = operation

                is_new_entry = bool(
                    target and self._canonical_source_path(target) in new_entry_targets)
                if not will_write and operation in {"Insert Entry", "Insert Key"}:
                    operation = ""
                    operation_detail = "No field value will be written unless a value is entered."
                elif is_new_entry and operation == "Insert Entry":
                    # The real entry creation is represented once by the
                    # structural '- type' row. This field is an inner key.
                    operation = "Insert Key"
                    operation_detail = "Insert key into the new unit entry"

                if operation:
                    operation += " (pending)"
                    operation_detail += " (pending)"
                old_location = self._change_review_location_label(original_source)
                new_location = self._change_review_location_label(target)
                if original_source:
                    if target:
                        try:
                            moved_file = (self._canonical_source_path(original_source)
                                          != self._canonical_source_path(target))
                        except Exception:
                            moved_file = original_source != target
                        if moved_file:
                            location_text = f"{old_location} → {new_location}"
                            location_segments = [
                                (old_location, "normal"), (" → ", "normal"),
                                (new_location, "normal"),
                            ]
                        else:
                            location_text = old_location
                            location_segments = [(old_location, "normal")]
                    else:
                        location_text = f"{old_location} → Unresolved"
                        location_segments = [
                            (old_location, "normal"), (" → ", "normal"),
                            ("Unresolved", "red"),
                        ]
                elif target:
                    location_text = new_location
                    location_segments = [(new_location, "normal")]
                else:
                    location_text = "Unresolved"
                    location_segments = [("Unresolved", "red")]

                state = self._model.pending_state_for_cell(row_idx, key)
                incomplete = state == PENDING_STATE_UNRESOLVED
                if incomplete and not any(kind == "red" for _text, kind in location_segments):
                    location_text = f"{location_text} · Unresolved" if location_text else "Unresolved"
                    location_segments.extend([
                        ((" · " if location_segments else "") + "Unresolved", "red")
                    ])

                row_entries.append({
                    "row": row_idx, "key": key, "unit": unit_type,
                    "operation": operation, "operation_detail": operation_detail,
                    "value": value_text, "value_segments": value_segments,
                    "value_detail": value_detail,
                    "location": location_text, "location_segments": location_segments,
                    "location_detail": target or original_source,
                    "new_value": current_text,
                    "value_changed": bool(changed_value or explicitizes_implicit),
                    "incomplete": incomplete,
                    "target_path": target,
                    "navigable": True,
                })

            for key, source in deleted.items():
                key = str(key)
                if key in edited:
                    continue
                source = str(source or "")
                old_value_text, old_value_kind, _old_missing = (
                    self._change_review_semantic_value_state(row, key, original=True))
                current_text, current_kind, current_missing = (
                    self._change_review_semantic_value_state(row, key, original=False))
                value_text = f"{old_value_text} → {current_text}"
                value_segments = [
                    (old_value_text, old_value_kind), (" → ", "normal"),
                    (current_text, "bold" if current_missing else current_kind),
                ]
                old_location = self._change_review_location_label(source)
                if old_location:
                    location_text = old_location
                    location_segments = [(old_location, "normal")]
                else:
                    location_text = "Unresolved"
                    location_segments = [("Unresolved", "red")]
                state = self._model.pending_state_for_cell(row_idx, key)
                incomplete = state == PENDING_STATE_UNRESOLVED
                if incomplete and not any(kind == "red" for _text, kind in location_segments):
                    location_text += " · Unresolved"
                    location_segments.append((" · Unresolved", "red"))
                row_entries.append({
                    "row": row_idx, "key": key, "unit": unit_type,
                    "operation": "Remove", "operation_detail": "Remove field",
                    "value": value_text, "value_segments": value_segments,
                    "value_detail": self._change_review_semantic_value_tooltip(
                        row, key, original=True),
                    "location": location_text, "location_segments": location_segments,
                    "location_detail": source,
                    "new_value": current_text, "value_changed": True,
                    "incomplete": incomplete, "target_path": "", "navigable": True,
                })

            structural: dict[str, tuple[dict, dict | None]] = {}
            for canonical, target in new_entry_targets.items():
                pending_keys = self._pending_new_entry_keys(row_idx, target)
                blank_row = any(self._change_review_blank_row_from_placement(
                    dict(placements.get(key) or {})) for key in pending_keys)
                location_text = self._change_review_location_label(target)
                structural_field = "- type" + (" · blank row above" if blank_row else "")
                structural_entry = {
                    "row": row_idx, "key": "- type", "field": structural_field, "unit": unit_type,
                    "operation": "Insert Entry",
                    "operation_detail": "Create a new units entry" + (
                        " with one blank row above it" if blank_row else ""),
                    "field_segments": [("- type", "bold")] + (
                        [(" · blank row above", "normal")] if blank_row else []),
                    "field_detail": self._change_review_type_identity_tooltip(
                        row, unit_type, target, blank_row=blank_row),
                    "value": unit_type, "value_segments": [(unit_type, "green")],
                    "location": location_text,
                    "location_segments": [(location_text, "normal")],
                    "location_detail": target,
                    "new_value": unit_type, "value_changed": True,
                    "incomplete": False, "target_path": target,
                    "navigable": False, "structural": True,
                }
                warning_entry = None
                if not self._change_review_new_entry_has_supporting_field(row, pending_keys):
                    warning_entry = {
                        "row": row_idx, "key": "", "unit": unit_type,
                        "warning": True, "navigable": False,
                        "warning_text": (
                            "⚠ New entry contains only - type; no additional fields will be written."),
                        "target_path": target,
                    }
                structural[canonical] = (structural_entry, warning_entry)

            emitted_structural: set[str] = set()
            for entry in row_entries:
                target = str(entry.get("target_path") or "")
                canonical = self._canonical_source_path(target) if target else ""
                if canonical in structural and canonical not in emitted_structural:
                    entry_row, warning_row = structural[canonical]
                    entries.append(entry_row)
                    if warning_row is not None:
                        entries.append(warning_row)
                    emitted_structural.add(canonical)
                entries.append(entry)
            # Defensive fallback: every staged new target should still be shown
            # even if a future record filter removes all of its field rows.
            for canonical, (entry_row, warning_row) in structural.items():
                if canonical in emitted_structural:
                    continue
                entries.append(entry_row)
                if warning_row is not None:
                    entries.append(warning_row)
        return entries

    @staticmethod
    def _change_review_leaf_items(tree: QTreeWidget) -> list[QTreeWidgetItem]:
        """Navigable field rows only; structural/warning rows remain selectable/copyable."""
        items: list[QTreeWidgetItem] = []
        for top_index in range(tree.topLevelItemCount()):
            group = tree.topLevelItem(top_index)
            for child_index in range(group.childCount()):
                child = group.child(child_index)
                if (child.data(0, Qt.ItemDataRole.UserRole) is not None
                        and child.data(0, Qt.ItemDataRole.UserRole + 1) is not None):
                    items.append(child)
        return items

    @staticmethod
    def _size_change_review_columns(tree: QTreeWidget) -> None:
        """Size data columns from child content only; spanned headings/warnings do not push them."""
        items: list[QTreeWidgetItem] = []
        for top_index in range(tree.topLevelItemCount()):
            group = tree.topLevelItem(top_index)
            for child_index in range(group.childCount()):
                child = group.child(child_index)
                if not bool(child.data(0, _ChangeReviewDelegate.WarningRole)):
                    items.append(child)
        metrics = tree.fontMetrics()
        field_width = max([90] + [metrics.horizontalAdvance(item.text(0)) + 26 for item in items])
        value_width = max([180] + [metrics.horizontalAdvance(item.text(1)) + 20 for item in items])
        tree.setColumnWidth(0, field_width)
        tree.setColumnWidth(1, value_width)

    def _populate_change_review_tree(self, tree: QTreeWidget, entries: list[dict],
                                     preferred: tuple[int, str] | None = None) -> None:
        tree.blockSignals(True)
        try:
            tree.clear()
            selected_item = None
            groups: OrderedDict[tuple[int, str], list[dict]] = OrderedDict()
            for entry in entries:
                groups.setdefault((int(entry["row"]), str(entry["unit"])), []).append(entry)
            for (_row_idx, unit_name), group_entries in groups.items():
                group = QTreeWidgetItem([unit_name, "", ""])
                group_font = group.font(0)
                group_font.setBold(True)
                group.setFont(0, group_font)
                group.setFlags(Qt.ItemFlag.ItemIsEnabled)
                tree.addTopLevelItem(group)
                group.setFirstColumnSpanned(True)
                for entry in group_entries:
                    if bool(entry.get("warning")):
                        item = QTreeWidgetItem([str(entry.get("warning_text") or "Warning"), "", ""])
                        item.setData(0, _ChangeReviewDelegate.WarningRole, True)
                        group.addChild(item)
                        item.setFirstColumnSpanned(True)
                        item.setToolTip(0, str(entry.get("warning_text") or ""))
                        continue

                    item = QTreeWidgetItem([
                        str(entry.get("field") or entry.get("key") or ""),
                        str(entry.get("value") or ""), str(entry.get("location") or "")])
                    if bool(entry.get("navigable", True)):
                        item.setData(0, Qt.ItemDataRole.UserRole, int(entry["row"]))
                        item.setData(0, Qt.ItemDataRole.UserRole + 1, str(entry["key"]))
                    field_detail = str(entry.get("field_detail") or "")
                    operation_detail = str(entry.get("operation_detail") or entry.get("operation") or "")
                    if operation_detail:
                        field_detail = "\n".join(part for part in (field_detail, operation_detail) if part)
                    item.setToolTip(0, field_detail)
                    item.setToolTip(1, str(entry.get("value_detail") or ""))
                    item.setToolTip(2, str(entry.get("location_detail") or ""))
                    item.setData(0, _ChangeReviewDelegate.FieldSegmentsRole,
                                 list(entry.get("field_segments") or []))
                    item.setData(1, _ChangeReviewDelegate.SegmentsRole,
                                 list(entry.get("value_segments") or []))
                    item.setData(2, _ChangeReviewDelegate.SegmentsRole,
                                 list(entry.get("location_segments") or []))
                    group.addChild(item)
                    if (bool(entry.get("navigable", True))
                            and preferred == (int(entry["row"]), str(entry["key"]))):
                        selected_item = item
                group.setExpanded(True)
            leaves = self._change_review_leaf_items(tree)
            if selected_item is None and leaves:
                selected_item = leaves[0]
            if selected_item is not None:
                tree.setCurrentItem(selected_item)
                selected_item.setSelected(True)
            self._size_change_review_columns(tree)
        finally:
            tree.blockSignals(False)

    def _create_change_review_tree(self, parent, entries: list[dict]) -> QTreeWidget:
        tree = _ChangeReviewTree(parent)
        tree.setColumnCount(3)
        tree.setHeaderLabels(["Field", "Value", "Location"])
        tree.setRootIsDecorated(False)
        tree.setItemsExpandable(False)
        tree.setExpandsOnDoubleClick(False)
        tree.setIndentation(10)
        tree.setUniformRowHeights(True)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tree.setItemDelegate(_ChangeReviewDelegate(tree))
        tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        tree.header().setStretchLastSection(True)
        self._populate_change_review_tree(tree, entries)
        return tree

    def _confirm_source_target_save_preview(self, dirty_indices: set[int]) -> bool:
        """Review save using the exact grouped listing used by Preview Changes."""
        entries = self._change_preview_entries(dirty_indices)
        if not entries:
            return True
        dialog = QDialog(self)
        dialog.setWindowTitle("Review source-target save")
        dialog.resize(1040, min(760, 220 + len(entries) * 30))
        layout = QVBoxLayout(dialog)
        label = QLabel(
            "Review the complete pending change set. All files are staged together; "
            "rollback is attempted if commit fails.", dialog)
        label.setWordWrap(True)
        layout.addWidget(label)
        tree = self._create_change_review_tree(dialog, entries)
        layout.addWidget(tree, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _navigate_datasheet_cell(self, row_idx: int, key: str) -> str:
        col_idx = self._column_index_for_key(str(key))
        if col_idx is None or not (0 <= int(row_idx) < len(self._rows)):
            return "This field is no longer available in the Datasheet."
        source_index = self._model.index(int(row_idx), col_idx)
        proxy_index = self._proxy.mapFromSource(source_index)
        if not proxy_index.isValid():
            return "This field is not currently visible in the Datasheet."
        if self.table.isColumnHidden(col_idx):
            return "This field's column is currently hidden."
        selection = self.table.selectionModel()
        if selection is not None:
            selection.setCurrentIndex(proxy_index, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.table.scrollTo(proxy_index, QTableView.ScrollHint.PositionAtCenter)
        self.table.setFocus(Qt.FocusReason.ShortcutFocusReason)
        return f"Centered on {self._rows[int(row_idx)].get('type') or 'unit'} — {key}."

    def _restore_preview_change_column_overrides(self, *, except_column: int | None = None) -> None:
        keep = int(except_column) if except_column is not None else None
        for col_idx in list(self._preview_change_revealed_columns):
            if keep is not None and col_idx == keep:
                continue
            if 0 <= col_idx < len(self._columns):
                self.table.setColumnHidden(col_idx, True)
            self._preview_change_revealed_columns.discard(col_idx)

    def _prepare_change_preview_visibility(self, row_idx: int, key: str) -> None:
        col_idx = self._column_index_for_key(str(key))
        if col_idx is None:
            return
        self._restore_preview_change_column_overrides(except_column=col_idx)
        if self.table.isColumnHidden(col_idx):
            # Preview Changes temporarily exposes only the column currently
            # being reviewed. Persistent column settings are not modified.
            self.table.setColumnHidden(col_idx, False)
            self._preview_change_revealed_columns.add(col_idx)
        if self._preview_change_forced_row != int(row_idx):
            self._preview_change_forced_row = int(row_idx)
            self._update_locked_row_visibility()

    def _preview_current_item(self):
        dialog = self._changes_preview_dialog
        tree = getattr(dialog, "change_tree", None) if dialog is not None else None
        item = tree.currentItem() if tree is not None else None
        # Unit headings are grouping labels, not navigation targets. Structural
        # and warning rows may be current/selectable, but callers handle those
        # explicitly rather than silently redirecting to a different field.
        if item is not None and item.childCount() and item.data(0, Qt.ItemDataRole.UserRole) is None:
            return None
        return item

    def _navigate_change_preview_item(self, item=None) -> None:
        item = item or self._preview_current_item()
        dialog = self._changes_preview_dialog
        if item is None or dialog is None:
            return
        if item.childCount() and item.data(0, Qt.ItemDataRole.UserRole) is None:
            label = getattr(dialog, "change_status", None)
            if label is not None:
                label.setText("Unit heading; select a field row to navigate.")
            return
        row_idx = item.data(0, Qt.ItemDataRole.UserRole)
        key = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if row_idx is None or key is None:
            # Structural '- type' rows and warning rows describe the physical
            # save but do not correspond to an editable Datasheet field.
            label = getattr(dialog, "change_status", None)
            if label is not None:
                label.setText("Structural save information; no Datasheet field to navigate to.")
            return
        try:
            row_idx = int(row_idx)
            key = str(key)
            self._prepare_change_preview_visibility(row_idx, key)
            if hasattr(self._model, "set_preview_focus_cell"):
                self._model.set_preview_focus_cell((row_idx, key))
            status = self._navigate_datasheet_cell(row_idx, key)
        except Exception as exc:
            status = f"Could not navigate to this change: {exc}"
        label = getattr(dialog, "change_status", None)
        if label is not None:
            label.setText(status)

    def _step_change_preview(self, delta: int) -> None:
        dialog = self._changes_preview_dialog
        tree = getattr(dialog, "change_tree", None) if dialog is not None else None
        if tree is None:
            return
        leaves = self._change_review_leaf_items(tree)
        if not leaves:
            return
        current_item = tree.currentItem()
        try:
            current = leaves.index(current_item)
        except ValueError:
            current = -1
        if current < 0:
            current = 0 if delta >= 0 else len(leaves) - 1
        else:
            current = (current + int(delta)) % len(leaves)
        item = leaves[current]
        tree.setCurrentItem(item)
        tree.scrollToItem(item)
        self._navigate_change_preview_item(item)

    def _show_preview_change_in_source_locations(self) -> None:
        item = self._preview_current_item()
        dialog = self._changes_preview_dialog
        if item is None:
            return
        row_data = item.data(0, Qt.ItemDataRole.UserRole)
        key_data = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if row_data is None or key_data is None:
            if dialog is not None and hasattr(dialog, "change_status"):
                dialog.change_status.setText(
                    "Structural save information; select a field row to open Source Locations.")
            return
        cell = (int(row_data), str(key_data))
        self._show_source_target_drawer()
        if self._source_locations_full_dirty or self._source_locations_dirty_rows:
            self._flush_source_locations_refresh()
        found = self._select_source_location_cell(cell)
        status = getattr(dialog, "change_status", None) if dialog is not None else None
        if not found and status is not None:
            status.setText(
                "This ordinary edit is hidden from Source Locations. Enable Show all edits to display it.")

    def _changes_preview_closed(self) -> None:
        self._changes_preview_dialog = None
        self._restore_preview_change_column_overrides()
        if self._preview_change_forced_row >= 0:
            self._preview_change_forced_row = -1
            self._update_locked_row_visibility()
        if hasattr(self._model, "set_preview_focus_cell"):
            self._model.set_preview_focus_cell(None)

    def _populate_changes_preview_tree(self, tree: QTreeWidget, entries: list[dict],
                                       preferred: tuple[int, str] | None = None) -> None:
        self._populate_change_review_tree(tree, entries, preferred)

    def _refresh_changes_preview_dialog(self) -> None:
        dialog = self._changes_preview_dialog
        tree = getattr(dialog, "change_tree", None) if dialog is not None else None
        if dialog is None or tree is None:
            return
        current = tree.currentItem()
        preferred = None
        if current is not None:
            try:
                preferred = (int(current.data(0, Qt.ItemDataRole.UserRole)),
                             str(current.data(0, Qt.ItemDataRole.UserRole + 1)))
            except Exception:
                preferred = None
        entries = self._change_preview_entries()
        if not entries:
            dialog.close()
            return
        self._populate_changes_preview_tree(tree, entries, preferred)
        status = getattr(dialog, "change_status", None)
        if status is not None:
            field_count = sum(bool(entry.get("navigable", True)) for entry in entries)
            status.setText(f"{field_count} pending field operation(s).")

    def _show_changes_preview(self) -> None:
        window = self.window()
        if hasattr(window, "_show_project_preview"):
            window._show_project_preview()
        else:
            self._show_units_changes_preview()

    def _show_units_changes_preview(self) -> None:
        entries = self._change_preview_entries()
        if not entries:
            QMessageBox.information(self, "Preview Changes", "There are no pending changes to preview.")
            return
        if self._changes_preview_dialog is not None:
            try:
                self._changes_preview_dialog.raise_()
                self._changes_preview_dialog.activateWindow()
                return
            except Exception:
                self._changes_preview_dialog = None
        dialog = QDialog(self)
        dialog.setWindowTitle("Preview Changes")
        dialog.setModal(False)
        dialog.resize(980, min(760, 250 + len(entries) * 28))
        layout = QVBoxLayout(dialog)
        intro = QLabel(
            "Current unsaved change set. Selecting a row centers the corresponding dirty field; "
            "this window does not start a save.", dialog)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        tree = self._create_change_review_tree(dialog, entries)
        layout.addWidget(tree, 1)
        status = QLabel("Select a change to navigate to it.", dialog)
        status.setWordWrap(True)
        status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        layout.addWidget(status)
        nav = QHBoxLayout()
        prev_btn = QPushButton("Previous Change", dialog)
        next_btn = QPushButton("Next Change", dialog)
        prev_btn.setShortcut(_shortcut_sequence("preview_previous"))
        next_btn.setShortcut(_shortcut_sequence("preview_next"))
        prev_btn.setToolTip(f"Previous change ({_shortcut_text('preview_previous')}). Up/Down also navigates while the list has focus.")
        next_btn.setToolTip(f"Next change ({_shortcut_text('preview_next')}). Up/Down also navigates while the list has focus.")
        source_btn = QPushButton("Show in Source Locations", dialog)
        close_btn = QPushButton("Close", dialog)
        for button in (prev_btn, next_btn, source_btn):
            nav.addWidget(button)
        nav.addStretch(1)
        nav.addWidget(close_btn)
        layout.addLayout(nav)
        dialog.change_tree = tree
        dialog.change_status = status
        self._changes_preview_dialog = dialog
        tree.itemClicked.connect(lambda item, _column: self._navigate_change_preview_item(item))
        tree.currentItemChanged.connect(lambda item, _old: self._navigate_change_preview_item(item))
        prev_btn.clicked.connect(lambda: self._step_change_preview(-1))
        next_btn.clicked.connect(lambda: self._step_change_preview(1))
        source_btn.clicked.connect(self._show_preview_change_in_source_locations)
        close_btn.clicked.connect(dialog.close)
        dialog.finished.connect(lambda _result: self._changes_preview_closed())
        dialog.show()
        self._navigate_change_preview_item(tree.currentItem())

    def _dirty_change_cells(self) -> list[tuple[int, str]]:
        # Structural '- type' and warning rows describe the save result but are
        # deliberately excluded from Datasheet dirty-field navigation.
        return [(int(entry["row"]), str(entry["key"]))
                for entry in self._change_preview_entries()
                if bool(entry.get("navigable", True))]

    def _navigate_dirty_change(self, delta: int) -> None:
        candidates: list[tuple[int, str]] = []
        for row_idx, key in self._dirty_change_cells():
            col_idx = self._column_index_for_key(key)
            if col_idx is None or self.table.isColumnHidden(col_idx):
                continue
            proxy_idx = self._proxy.mapFromSource(self._model.index(row_idx, col_idx))
            if proxy_idx.isValid():
                candidates.append((row_idx, key))
        if not candidates:
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage("No currently visible dirty fields to navigate.")
            return
        current = self.table.currentIndex()
        current_pair = None
        if current.isValid():
            source = self._proxy.mapToSource(current)
            if source.isValid() and 0 <= source.column() < len(self._columns):
                current_pair = (source.row(), self._columns[source.column()].key)
        if current_pair in candidates:
            pos = candidates.index(current_pair)
            target = candidates[(pos + int(delta)) % len(candidates)]
        else:
            target = candidates[0 if delta >= 0 else -1]
        if hasattr(self._model, "set_preview_focus_cell"):
            self._model.set_preview_focus_cell(target)
        message = self._navigate_datasheet_cell(*target)
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(message)

    @timed_action('save')
    def _save_units(self):
        from .collection_editor import flush
        if not flush(self.window()):return
        session = getattr(self, "_project_session", None)
        domain_paths = session.pending_paths() if session else set()
        if not self._rows and not domain_paths:
            return
        from ..diagnostics import record as trace_record,details,operation_id
        save_operation=operation_id()
        trace_record('save_request',operation_id=save_operation,unit_rows=sorted(self._model.dirty_row_indices()),domain_files=sorted(domain_paths))
        if session:session._diagnostic_save_operation=save_operation
        unit_targets=[]
        for r in sorted(self._model.dirty_row_indices()):
            row=self._rows[r]
            for key,target in (row.get('_edited_keys') or {}).items():
                col=next((n for n,c in enumerate(self._model._cols) if c.key==key),None)
                unit_targets.append({'section':'units','entry_id':str(row.get('type','')),'field':key,
                                     'old':(row.get('_original_values') or {}).get(key),'new':row.get(key),
                                     'source_file':target,'origin_operation':getattr(self._model,'_edit_operations',{}).get((r,col))})
        details('save_unit_targets',unit_targets,operation_id=save_operation)
        if domain_paths:
            errors = session.preflight()
            if errors:
                trace_record('save_rejected',operation_id=save_operation,errors=errors)
                QMessageBox.critical(self, "Project save preflight failed", "\n".join(errors))
                return

        dirty_indices = self._model.dirty_row_indices()
        if not dirty_indices and not domain_paths:
            reply = QMessageBox.warning(
                self, "No changes",
                "No edits have been made.\n\n"
                "Force-save will re-serialize all loaded files through ruamel "
                "without any logical changes. This is useful for stress-testing "
                "round-trip fidelity but will touch every file on disk.\n\n"
                "Continue?",
                QMessageBox.Ok | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            if reply != QMessageBox.Ok:
                return
            # Force-save: re-serialize every file that has a units list.
            # dirty_row_map={} tells save_roundtrip no preserve-fields were
            # edited, so raw blocks are extracted from original text unchanged.
            path_to_lf = {lf.path: lf for lf in self._loaded_files}
            force_save_dupes = [
                lf for lf in self._loaded_files
                if isinstance(lf.doc.get("units"), list) and self._lf_has_duplicate_keys(lf)
            ]
            if self._block_save_for_duplicate_key_files(force_save_dupes, "Force-save"):
                return

            from ..io.yaml_io import save_roundtrip, build_entry_index, ROUNDTRIP_PATCH_VERSION
            backup_dir  = self._backup_dir()
            t0          = time.perf_counter()
            total_bytes = 0
            n_files     = 0
            for lf in self._loaded_files:
                if not isinstance(lf.doc.get("units"), list):
                    continue
                path = Path(lf.path)
                if backup_dir and path.exists():
                    self._do_backup(path, backup_dir)
                bytes_written, _, new_raw_text = save_roundtrip(
                    lf.doc, path, raw_text=lf.raw_text, dirty_row_map={},
                    entry_index=lf.entry_index)
                lf.raw_text  = new_raw_text
                lf.entry_index = build_entry_index(new_raw_text)
                total_bytes += bytes_written
                n_files     += 1
            elapsed  = time.perf_counter() - t0
            size_str = _fmt_bytes(total_bytes)
            time_str = f"{elapsed * 1000:.0f}ms"
            mw = self.window()
            if hasattr(mw, "status_bar"):
                mw.status_bar.showMessage(
                    f"Force-saved {n_files} file(s) — {size_str} in {time_str} [{UNITS_VIEW_PATCH_VERSION}/{ROUNDTRIP_PATCH_VERSION}]")
            return

        unresolved = self._unresolved_source_target_count()
        if unresolved:
            self._update_source_target_button()
            QMessageBox.warning(
                self, "Source targets required",
                f"{unresolved} pending edit(s) do not have a source target.\n\n"
                "Assign targets before saving; no destination will be chosen for them."
            )
            self._review_pending_targets()
            return

        path_to_lf = {lf.path: lf for lf in self._loaded_files}
        target_paths: set[str] = set(domain_paths)
        for idx in dirty_indices:
            if not (0 <= idx < len(self._rows)):
                continue
            row = self._rows[idx]
            target_paths.update(str(path or "") for path in (row.get("_edited_keys") or {}).values())
            target_paths.update(str(path or "") for path in (row.get("_deleted_keys") or {}).values())
        invalid_targets = [
            path for path in sorted(target_paths)
            if (not path or path not in path_to_lf or Path(path).suffix.lower() not in ('.rul','.yml','.yaml')
                or not Path(path).exists() or not os.access(path, os.W_OK))
        ]
        if invalid_targets:
            QMessageBox.critical(
                self, "Invalid source target",
                "One or more selected source targets are unavailable or not writable:\n\n"
                + "\n".join(invalid_targets)
            )
            return

        invalid_type_moves: list[str] = []
        for idx in dirty_indices:
            if not (0 <= idx < len(self._rows)):
                continue
            row = self._rows[idx]
            edited = row.get("_edited_keys") or {}
            if "type" not in edited:
                continue
            original = str((row.get("_original_field_sources") or {}).get("type") or "")
            target = str(edited.get("type") or "")
            if target != original:
                invalid_type_moves.append(str(row.get("type") or "<missing type>"))
        if invalid_type_moves:
            QMessageBox.critical(
                self, "Invalid identity move",
                "The required unit type key cannot be moved to another source. "
                "Edit it in its existing entry instead:\n\n" + "\n".join(invalid_type_moves),
            )
            return

        preflight_errors = self._source_target_preflight_errors(dirty_indices, path_to_lf)
        if preflight_errors:
            QMessageBox.critical(
                self, "Source-target preflight failed",
                "The pending transaction no longer matches the loaded source state:\n\n"
                + "\n".join(f"• {error}" for error in preflight_errors),
            )
            return

        orders = sorted({lf.order for lf in self._loaded_files})
        preliminary_base_paths = (
            {lf.path for lf in self._loaded_files if lf.order > 0}
            if len(orders) > 1 else set()
        )
        base_targets = target_paths & preliminary_base_paths
        if base_targets:
            names = "\n".join(str(Path(path)) for path in sorted(base_targets))
            reply = QMessageBox.warning(
                self, "Writing base mod files",
                f"Some edits target files in the base mod:\n{names}\n\nContinue?",
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            if reply != QMessageBox.Yes:
                return

        duplicate_targets = self._duplicate_key_files_for_paths(target_paths)
        if self._block_save_for_duplicate_key_files(duplicate_targets, "Save"):
            return

        if domain_paths and hasattr(self.window(), "confirm_project_save"):
            if not self.window().confirm_project_save():
                return
        elif not self._confirm_source_target_save_preview(dirty_indices):
            return

        # Materialise only the minimum unit entry in existing selected files.
        # No new physical ruleset file is created in v1.0.0.
        try:
            for idx in dirty_indices:
                if not (0 <= idx < len(self._rows)):
                    continue
                row = self._rows[idx]
                placements = row.get("_source_placements") or {}
                for key, target in (row.get("_edited_keys") or {}).items():
                    target = str(target or "")
                    if not target:
                        continue
                    self._ensure_unit_target_entry(
                        row, target, path_to_lf[target],
                        placement=dict(placements.get(key) or {}))
        except Exception as exc:
            QMessageBox.critical(self, "Could not prepare source target", str(exc))
            return

        # Determine base/current-mod paths for warnings and compatibility.

        if self._loaded_files:
            orders            = sorted({lf.order for lf in self._loaded_files})
            has_multiple_mods = len(orders) > 1
            base_paths        = (
                {lf.path for lf in self._loaded_files if lf.order > 0}
                if has_multiple_mods else set()
            )
            writable_paths = (
                {lf.path for lf in self._loaded_files if lf.order == 0}
                if has_multiple_mods else {lf.path for lf in self._loaded_files}
            )
        else:
            base_paths     = set()
            writable_paths = set()

        # Flush dirty rows back into their ruamel nodes with per-field routing
        for idx in dirty_indices:
            if 0 <= idx < len(self._rows):
                expand_unit(self._rows[idx], writable_paths=writable_paths)
                self._rows[idx]["_source_target_staged"] = True

        # Build dirty_row_map: unit_type -> set of edited flat keys.
        # This remains the whole-file fallback map used by save_roundtrip.
        dirty_row_map: dict[str, set[str]] = {}

        # Build a path-scoped dirty map for the splice fast path.  The global
        # dirty_row_map is too broad when one logical unit has source nodes in
        # multiple files; splice-save must only patch the keys routed to the
        # file currently being written.
        dirty_row_map_by_path: dict[str, dict[str, set[str]]] = {}

        for idx in dirty_indices:
            if idx >= len(self._rows):
                continue
            row = self._rows[idx]
            unit_type = row.get("type", "")
            if not unit_type:
                continue

            edited = row.get("_edited_keys") or {}
            deleted = row.get("_deleted_keys") or {}
            all_nodes = row.get("_all_source_nodes", {})
            src_path = row.get("_source_path", "")

            if isinstance(edited, dict):
                dirty_row_map.setdefault(unit_type, set()).update(edited.keys())
                for key, tgt in edited.items():
                    resolved = str(tgt or "")
                    if resolved:
                        dirty_row_map_by_path.setdefault(resolved, {}).setdefault(unit_type, set()).add(key)

            if isinstance(deleted, dict):
                dirty_row_map.setdefault(unit_type, set()).update(deleted.keys())
                for key, tgt in deleted.items():
                    resolved = str(tgt or "")
                    if resolved:
                        dirty_row_map_by_path.setdefault(resolved, {}).setdefault(unit_type, set()).add(key)

        # Collect which files need writing — check all source nodes per row
        files_to_write: dict[str, object] = {}
        base_mod_paths: set[str] = set()

        for idx in dirty_indices:
            if idx >= len(self._rows):
                continue
            row       = self._rows[idx]
            all_nodes = row.get("_all_source_nodes", {})
            src_path  = row.get("_source_path", "")

            # Gather all paths actually written to
            affected: set[str] = set()
            for tgt in (row.get("_edited_keys") or {}).values():
                resolved = str(tgt or "")
                affected.add(resolved)
            for tgt in (row.get("_deleted_keys") or {}).values():
                resolved = str(tgt or "")
                affected.add(resolved)
            if not affected and src_path:
                affected.add(src_path)

            for p in affected:
                if not p or p not in path_to_lf:
                    continue
                if p in base_paths:
                    base_mod_paths.add(p)
                if p not in files_to_write:
                    lf = path_to_lf[p]
                    files_to_write[p] = (lf.doc, lf.raw_text)

        for path in domain_paths:
            lf = path_to_lf[path]
            files_to_write[path] = (lf.doc, lf.raw_text)
        if not files_to_write:
            return

        from ..io.yaml_io import save_roundtrip, build_entry_index, try_save_units_splice, ROUNDTRIP_PATCH_VERSION
        backup_dir = self._backup_dir()

        t0          = time.perf_counter()
        total_bytes = 0
        n_files     = 0
        n_spliced   = 0
        n_fallback  = 0

        from datetime import datetime

        def _ms(seconds: float) -> float:
            return seconds * 1000.0

        def _dirty_summary(dmap: dict[str, set[str]]) -> tuple[int, int, str]:
            unit_count = len(dmap or {})
            key_count  = sum(len(v or set()) for v in (dmap or {}).values())
            key_names  = sorted({k for keys in (dmap or {}).values() for k in (keys or set())})
            preview    = ",".join(key_names[:12])
            if len(key_names) > 12:
                preview += f",+{len(key_names) - 12} more"
            return unit_count, key_count, preview

        import tempfile
        staged: list[dict] = []
        current_temporary_path: Path | None = None
        try:
            for path_str, (doc, raw_text) in files_to_write.items():
                file_t0 = time.perf_counter()
                path = Path(path_str)
                file_entry_index = path_to_lf[path_str].entry_index if path_str in path_to_lf else None
                file_dirty_map = dirty_row_map_by_path.get(path_str, {})
                dirty_units, dirty_keys, dirty_preview = _dirty_summary(file_dirty_map)

                fd, temporary_name = tempfile.mkstemp(
                    prefix=f".{path.name}.v1.0.0-", suffix=".tmp", dir=str(path.parent))
                os.close(fd)
                temporary_path = Path(temporary_name)
                current_temporary_path = temporary_path

                original_bytes = path.read_bytes()
                with path.open(encoding="utf-8", newline="") as original_handle:
                    disk_text = original_handle.read()
                if disk_text.replace("\r\n", "\n") != raw_text.replace("\r\n", "\n"):
                    raise RuntimeError(f"Source changed on disk: {path}")

                spliced, bytes_written, _splice_elapsed, new_raw_text, splice_reason, splice_report = try_save_units_splice(
                    doc, temporary_path, raw_text=raw_text, dirty_row_map=file_dirty_map,
                    entry_index=file_entry_index)

                fallback_ms = 0.0
                if not file_dirty_map and path_str in domain_paths:
                    spliced = True
                    new_raw_text = raw_text
                    splice_reason = "domain field splice"
                if spliced:
                    n_spliced += 1
                    mode = "splice"
                else:
                    n_fallback += 1
                    mode = "fallback"
                    fallback_t0 = time.perf_counter()
                    bytes_written, _, new_raw_text = save_roundtrip(
                        doc, temporary_path, raw_text=raw_text, dirty_row_map=file_dirty_map,
                        entry_index=file_entry_index)
                    fallback_ms = _ms(time.perf_counter() - fallback_t0)

                if path_str in domain_paths:
                    new_raw_text = session.render(path_str, new_raw_text)
                    # Preserve the physical file's original newline convention.
                    newline = "\r\n" if b"\r\n" in original_bytes else "\n"
                    new_raw_text = new_raw_text.replace("\r\n", "\n").replace("\n", newline)
                    temporary_path.write_bytes(new_raw_text.encode("utf-8"))
                    bytes_written = len(new_raw_text.encode("utf-8"))

                new_document = None
                if session:
                    from ..io.domain_text import parser
                    from ..io.yaml_bundle import _load_yaml_with_comment_overlap_retry
                    new_document, _parse_retry = _load_yaml_with_comment_overlap_retry(parser(), new_raw_text)

                try:
                    import shutil
                    shutil.copystat(path, temporary_path)
                except Exception:
                    pass

                staged.append({
                    "path_str": path_str,
                    "path": path,
                    "temporary_path": temporary_path,
                    "new_raw_text": new_raw_text,
                    "new_document": new_document,
                    "bytes_written": bytes_written,
                    "mode": mode,
                    "splice_reason": splice_reason,
                    "splice_report": splice_report or {},
                    "fallback_ms": fallback_ms,
                    "dirty_units": dirty_units,
                    "dirty_keys": dirty_keys,
                    "dirty_preview": dirty_preview,
                    "stage_ms": _ms(time.perf_counter() - file_t0),
                    "original_text": raw_text if raw_text != "" else path.read_text(encoding="utf-8"),
                    "original_bytes": original_bytes,
                })
                current_temporary_path = None
        except Exception as exc:
            if current_temporary_path is not None:
                try:
                    current_temporary_path.unlink(missing_ok=True)
                except Exception:
                    pass
            for record in staged:
                try:
                    record["temporary_path"].unlink(missing_ok=True)
                except Exception:
                    pass
            trace_record('save_failed',operation_id=save_operation,phase='stage',error=str(exc),replaced_files=[])
            QMessageBox.critical(
                self, "Save transaction failed",
                "No ruleset files were replaced because the complete transaction could not be staged.\n\n"
                + str(exc),
            )
            return

        backup_times: dict[str, float] = {}
        try:
            for record in staged:
                path = record["path"]
                backup_ms = 0.0
                if backup_dir and path.exists():
                    backup_t0 = time.perf_counter()
                    self._do_backup(path, backup_dir)
                    backup_ms = _ms(time.perf_counter() - backup_t0)
                backup_times[record["path_str"]] = backup_ms
        except Exception as exc:
            for record in staged:
                try:
                    record["temporary_path"].unlink(missing_ok=True)
                except Exception:
                    pass
            trace_record('save_failed',operation_id=save_operation,phase='backup',error=str(exc),replaced_files=[])
            QMessageBox.critical(
                self, "Save transaction failed",
                "No ruleset files were replaced because a requested backup could not be created.\n\n"
                + str(exc),
            )
            return

        replaced: list[dict] = []
        try:
            for record in staged:
                os.replace(record["temporary_path"], record["path"])
                replaced.append(record)
        except Exception as exc:
            rollback_errors: list[str] = []
            for record in replaced:
                try:
                    record["path"].write_bytes(record["original_bytes"])
                except Exception as rollback_exc:
                    rollback_errors.append(f"{record['path']}: {rollback_exc}")
            for record in staged:
                try:
                    record["temporary_path"].unlink(missing_ok=True)
                except Exception:
                    pass
            detail = str(exc)
            if rollback_errors:
                detail += "\n\nRollback errors:\n" + "\n".join(rollback_errors)
            trace_record('save_failed',operation_id=save_operation,phase='replace',error=str(exc),rollback_errors=rollback_errors,
                         replaced_files=[r['path_str'] for r in replaced])
            QMessageBox.critical(self, "Save transaction failed", detail)
            return

        for record in staged:
            path_str = record["path_str"]
            new_raw_text = record["new_raw_text"]
            index_t0 = time.perf_counter()
            if path_str in path_to_lf:
                # LoadedFile follows the loader's universal-newline text
                # contract; physical bytes are retained separately for rollback.
                path_to_lf[path_str].raw_text = new_raw_text.replace("\r\n", "\n")
                path_to_lf[path_str].entry_index = build_entry_index(new_raw_text)
            index_ms = _ms(time.perf_counter() - index_t0)
            total_bytes += int(record["bytes_written"])
            n_files += 1

            sr = record["splice_report"]
            msg = (
                f"SOURCE_TARGET_SAVE {record['mode'].upper()} "
                f"[{UNITS_VIEW_PATCH_VERSION}/{ROUNDTRIP_PATCH_VERSION}]: {record['path'].name}: "
                f"{record['splice_reason']}; dirty_units={record['dirty_units']} "
                f"dirty_keys={record['dirty_keys']} keys=[{record['dirty_preview']}] "
                f"backup={backup_times.get(path_str, 0.0):.1f}ms "
                f"splice_total={sr.get('total_ms', 0.0):.1f}ms "
                f"split={sr.get('split_ms', 0.0):.1f}ms "
                f"patch={sr.get('patch_ms', 0.0):.1f}ms "
                f"join={sr.get('join_ms', 0.0):.1f}ms "
                f"write={sr.get('write_ms', 0.0):.1f}ms "
                f"fallback={record['fallback_ms']:.1f}ms "
                f"reindex={index_ms:.1f}ms stage={record['stage_ms']:.1f}ms"
            )
            print(msg)
            try:
                perf_path = record["path"].parent / ".ruleset_editor_splice_perf.log"
                with perf_path.open("a", encoding="utf-8") as handle:
                    handle.write(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}\n")
            except Exception:
                pass

        elapsed = time.perf_counter() - t0

        # Rebuild effective unit composition from the now-committed loaded
        # documents. A cross-source move can expose another explicit layer above
        # the chosen destination, so simply assigning the target as provenance
        # would misrepresent both the effective value and its owning source.
        self._model.clear_dirty()
        if session:
            session.committed({record["path_str"]: record["new_raw_text"] for record in staged},
                              {record["path_str"]: record["new_document"] for record in staged})
        self._source_location_initial_states.clear()
        self._source_blank_row_preferences.clear()
        self._invalidate_source_target_file_cache()
        self._source_target_file_infos()
        self._build_source_placement_profiles()
        self._refresh_rows_after_source_target_save(set(range(len(self._rows))) if session else dirty_indices)
        if session:
            session.refresh_armor()
        self._clear_project_histories()
        if self._changes_preview_dialog is not None:
            self._changes_preview_dialog.close()
        self._update_change_action_buttons()
        self._update_source_target_button()

        ap = self._autosave_path()
        if ap:
            from ..io.autosave import delete_autosave
            delete_autosave(ap)

        trace_record('save_result',operation_id=save_operation,status='committed',files=[r['path_str'] for r in staged],remaining_unit_rows=len(self._model.dirty_row_indices()),remaining_domain_fields=len(session.changes) if session else 0)
        size_str = _fmt_bytes(total_bytes)
        time_str = f"{elapsed * 1000:.0f}ms"
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mode_bits = []
            if n_spliced:
                mode_bits.append(f"{n_spliced} spliced")
            if n_fallback:
                mode_bits.append(f"{n_fallback} fallback")
            mode_suffix = f" ({', '.join(mode_bits)})" if mode_bits else ""
            mw.status_bar.showMessage(
                f"Saved {n_files} file(s){mode_suffix} — {size_str} in {time_str} [{UNITS_VIEW_PATCH_VERSION}/{ROUNDTRIP_PATCH_VERSION}]")

    def _refresh_rows_after_source_target_save(self, dirty_indices: set[int]) -> None:
        """Recalculate committed composite rows in true engine load order."""
        from ..model.units_index import build_units_index

        try:
            self._units_index = build_units_index(self._loaded_files)
            self._cosmetics_index = build_cosmetics_index(self._loaded_files)
            item_types = self._loaded_item_types()
        except Exception as exc:
            print(f"WARNING [{UNITS_VIEW_PATCH_VERSION}] post-save composite refresh failed: {exc}")
            return
        changed_rows: list[int] = []

        for row_idx in sorted(dirty_indices):
            if not (0 <= row_idx < len(self._rows)):
                continue
            current = self._rows[row_idx]
            unit_type = str(current.get("type") or "")
            entry = self._units_index.get(unit_type)
            if entry is None:
                continue

            source_path = ""
            for _node, origin in entry.sources:
                source_path = str(origin.path or source_path)

            refreshed = flatten_unit(entry.node, sources=entry.sources)
            apply_unit_engine_defaults(refreshed, item_types=item_types)
            self._augment_row_living_weapon(refreshed)
            self._update_synthetic_stat_scores(refreshed)
            refreshed["_source_path"] = source_path
            refreshed["_source_file"] = self._source_display_label(source_path) if source_path else ""
            refreshed["_refNode"] = self._refnode_display_for_entry(entry)
            refreshed["_row_num"] = current.get("_row_num", row_idx + 1)

            current.clear()
            current.update(refreshed)
            changed_rows.append(row_idx)

        self._detail_render_cache.clear()
        self._spawn_location_index = None
        self._spawn_item_entries_cache = None
        self._item_spawn_source_index = None
        self._unit_spawn_source_index = None
        self._spawner_item_unit_usage_index = None
        self._terrain_civilian_source_index = None
        self._deployment_civilian_source_index = None
        self._deployment_custom_unit_source_index = None
        self._cosmetics_panel.invalidate_resolution_cache()

        for model in (self._model, self._ref_model):
            if model is None:
                continue
            model._invalidate_numeric_gradient()
            model._recompute_errors()
            for row_idx in changed_rows:
                if not self._columns:
                    continue
                model.dataChanged.emit(
                    model.index(row_idx, 0),
                    model.index(row_idx, len(self._columns) - 1),
                    [Qt.DisplayRole, Qt.EditRole, Qt.ForegroundRole,
                     Qt.BackgroundRole, Qt.ToolTipRole],
                )

        if self._detail_source_row in changed_rows:
            self._queue_detail_refresh(self._detail_source_row)
            self._queue_cosmetics_refresh(self._detail_source_row, force=True)

    def _revert_changes(self):
        reply = QMessageBox.question(
            self, "Revert changes",
            "Discard all unsaved changes and reload from disk?",
            QMessageBox.Yes | QMessageBox.Cancel,
            QMessageBox.Cancel,
        )
        if reply != QMessageBox.Yes:
            return

        session = getattr(self, "_project_session", None)
        if session:
            session.changes.clear()
            session._cache.clear()
            session._recovery_conflict = False
            session.remove_recovery()
        ap = self._autosave_path()
        if ap:
            from ..io.autosave import delete_autosave
            delete_autosave(ap)

        if self._project_root:
            mods = self._mod_chain or resolve_mod_chain(self._project_root)
            specs = collect_rules(mods)
            self._source_target_filters_initialized = False
            self._source_target_picker_mod_ids.clear()
            self._loaded_files = load_roundtrip_files(specs, tolerate_errors=True)
            self.window()._load_failures=list(getattr(self._loaded_files, "failures", []))
            from .project_resources import prepare_resources
            prepare_resources(self)
            self._invalidate_source_target_file_cache()
            self._source_target_file_infos()
            self._build_source_placement_profiles()
            self._detail_render_cache.clear()
            self._spawn_location_index = None
            self._spawn_item_entries_cache = None
            self._item_spawn_source_index = None
            self._unit_spawn_source_index = None
            self._spawner_item_unit_usage_index = None
            self._terrain_civilian_source_index = None
            self._deployment_civilian_source_index = None
            self._deployment_custom_unit_source_index = None
            self._cosmetics_panel.invalidate_resolution_cache()
            from ..model.units_index import build_units_index
            self._units_index = build_units_index(self._loaded_files)
            self._cosmetics_index = build_cosmetics_index(self._loaded_files)
            self._sync_global_language_selector()

        self._btn_cosmetics_log.setEnabled(True)
        self._btn_cosmetics_debug.setEnabled(True)
        self._full_rebuild()
        self.window()._set_load_failures(getattr(self._loaded_files, 'failures', []))
        QTimer.singleShot(0, lambda: self._update_toolbar_wrapping(force=True))
        QTimer.singleShot(100, lambda: self._update_toolbar_wrapping(force=True))

        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage("Reverted to last saved state.")

    def _do_backup(self, path: Path, backup_dir: Path) -> None:
        from datetime import datetime
        import shutil
        ts  = datetime.now().strftime("%Y%m%d_%H%M%S")
        bak = backup_dir / f"{path.name}.{ts}.bak"
        shutil.copy2(path, bak)
        pattern  = f"{path.name}.*.bak"
        existing = sorted(backup_dir.glob(pattern))
        for old in existing[:-10]:
            try:
                old.unlink()
            except Exception:
                pass

    # ═══════════════════════════════════════════════════════════════════════════
    # Autosave / crash recovery
    # ═══════════════════════════════════════════════════════════════════════════

    def _autosave(self):
        session = getattr(self, "_project_session", None)
        if session:
            session.write_recovery()
        ap = self._autosave_path()
        if not ap or not self._model.has_dirty():
            return
        dirty_rows = [self._rows[i] for i in self._model.dirty_row_indices()
                      if i < len(self._rows)]
        from ..io.autosave import write_autosave
        try:
            write_autosave(ap, dirty_rows)
            unresolved = self._unresolved_source_target_count()
            if unresolved:
                mw = self.window()
                if hasattr(mw, "status_bar"):
                    mw.status_bar.showMessage(
                        f"Recovery snapshot saved — source save paused: "
                        f"{unresolved} edit(s) need source targets.")
        except Exception as exc:
            from ..diagnostics import record as trace_record
            trace_record('recovery_failed',source_file=str(ap),error=str(exc),section='units')

    def _check_autosave_restore(self):
        ap = self._autosave_path()
        if not ap:
            return
        from ..io.autosave import read_autosave, delete_autosave
        entries = read_autosave(ap)
        if not entries:
            return

        unit_types: list[str] = []
        for entry in entries:
            unit_type = str(entry.get("unit_type") or "").strip()
            if unit_type and unit_type not in unit_types:
                unit_types.append(unit_type)

        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setWindowTitle("Restore unsaved changes?")
        msg.setText(
            f"Unsaved changes from a previous session were found "
            f"({len(entries)} unit(s)).")
        msg.setInformativeText(
            "Restore them? Affected unit types are listed under Show Details.")
        msg.setDetailedText("\n".join(unit_types) if unit_types else "(unit types unavailable)")
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.Yes)
        reply = msg.exec()
        if reply == QMessageBox.StandardButton.No:
            delete_autosave(ap)
            return

        self._pending_autosave_entries = entries

    def _apply_autosave_restore(self):
        entries = getattr(self, "_pending_autosave_entries", None)
        if not entries:
            return
        self._pending_autosave_entries = None

        type_to_idx = {row.get("type"): i for i, row in enumerate(self._rows)}
        key_to_col = {column.key: index for index, column in enumerate(self._columns)}
        restored = 0

        for entry in entries:
            unit_type = entry.get("unit_type")
            changes = entry.get("changes") or {}
            targets = entry.get("targets") or {}
            deletions = entry.get("deletions") or {}
            suppressed_targets = set(entry.get("target_auto_suppressed") or ())
            placements = entry.get("placements") or {}
            source_only = set(entry.get("source_only") or ())
            source_pins = set(entry.get("source_location_pins") or ())
            source_committed = set(entry.get("source_committed") or ())
            row_idx = type_to_idx.get(unit_type)
            if row_idx is None:
                continue
            row = self._rows[row_idx]
            applied = 0
            for key, value in changes.items():
                col_idx = key_to_col.get(key)
                if col_idx is None:
                    continue
                target = str(targets.get(key) or "")
                if target:
                    self._model.set_preferred_target(row_idx, key, target)
                if self._model._apply_value_no_emit(row_idx, col_idx, value):
                    edited = row.get("_edited_keys") or {}
                    if key in edited and target:
                        self._model.set_edit_target(
                            row_idx, key, target, allow_retarget_existing=True)
                    if key in suppressed_targets:
                        row.setdefault("_target_auto_suppressed_keys", set()).add(key)
                    applied += 1
            for key, source in deletions.items():
                source = str(source or "")
                if not source:
                    continue
                self._model._ensure_original_state(row, key)
                row.setdefault("_deleted_keys", {})[key] = source
                row.setdefault("_edited_keys", {}).pop(key, None)
                self._model._show_fallback_after_delete(row, key, source)
                self._model.mark_dirty(row_idx)
                applied += 1
            for key, placement in placements.items():
                if isinstance(placement, dict):
                    row.setdefault("_source_placements", {})[str(key)] = dict(placement)
                    self._model.mark_dirty(row_idx)
                    applied += 1
            row.setdefault("_source_only_keys", set()).update(str(key) for key in source_only)
            row.setdefault("_source_location_pins", set()).update(str(key) for key in source_pins)
            row.setdefault("_source_committed_keys", set()).update(str(key) for key in source_committed)
            if source_only or source_pins or source_committed:
                self._model.mark_dirty(row_idx)
                applied += 1
            if applied:
                restored += 1

        if restored:
            self._model._recompute_errors()
            if self._rows and self._columns:
                self._model.dataChanged.emit(
                    self._model.index(0, 0),
                    self._model.index(len(self._rows) - 1, len(self._columns) - 1),
                    [Qt.DisplayRole, Qt.EditRole, Qt.ForegroundRole,
                     Qt.BackgroundRole, Qt.ToolTipRole],
                )
            self._update_change_action_buttons()
            self._update_source_target_button()
            mw = self.window()
            if hasattr(mw, "status_bar"):
                unresolved = self._unresolved_source_target_count()
                suffix = f"; {unresolved} source target(s) still required" if unresolved else ""
                mw.status_bar.showMessage(
                    f"Restored {restored} unit(s) from autosave{suffix}.")

    # ═══════════════════════════════════════════════════════════════════════════
    # File-filter dropdowns
    # ═══════════════════════════════════════════════════════════════════════════

    def _source_filter_menus(self, root, *, reference=False):
        """Unit file filtering only; armor always uses the complete loaded chain."""
        root.clear();checks=[];refs=[]
        setattr(self,'_ref_file_checks' if reference else '_file_checks',checks)
        setattr(self,'_ref_armor_file_checks' if reference else '_armor_file_checks',[])
        self._source_filter_menu_refs=getattr(self,'_source_filter_menu_refs',{})
        self._source_filter_menu_refs[reference]=refs;by_mod={}
        for lf in self._loaded_files:
            if isinstance(lf.doc.get('units'),list) and lf.doc['units']:by_mod.setdefault(lf.mod_name,[]).append(lf)
        selected=None if reference else self._settings.get('selectedFiles')
        for name,files in by_mod.items():
            menu=_ScrollableColumnsMenu(name,root);root.addMenu(menu);actions=[]
            refs.extend((menu,menu.menuAction()))
            def set_group(state,actions=actions):
                for action in actions:action.blockSignals(True);action.setChecked(state);action.blockSignals(False)
                self._source_filter_changed('units',reference)
            menu.addAction('Select all',lambda _=False,fn=set_group:fn(True))
            menu.addAction('Deselect all',lambda _=False,fn=set_group:fn(False));menu.addSeparator()
            for lf in files:
                action=QAction(Path(lf.path).name,menu);action.setToolTip(str(lf.path));action.setData(lf.path);action.setCheckable(True)
                action.setChecked(False if reference else selected is None or lf.path in selected)
                action.toggled.connect(lambda _checked:self._source_filter_changed('units',reference))
                menu.add_column_action(action);actions.append(action);checks.append((action,lf.path));refs.append(action)
        if not by_mod:root.addAction('No loaded unit source files').setEnabled(False)
        self._apply_armor_source_mask(reference)

    @timed_action('source_filter')
    def _source_filter_changed(self,section,reference=False):
        if section=='armors':self._apply_armor_source_mask(reference)
        elif reference:self._update_ref_path_filter()
        else:self._update_path_filter()
        if not reference:self._update_mods_summary();self._save_settings()

    def _apply_armor_source_mask(self,reference=False):
        proxy=getattr(self,'_ref_proxy' if reference else '_proxy',None)
        if proxy is not None:proxy.set_armor_paths(None)

    def _rebuild_file_checks(self):
        self._file_filter_toolbar_actions.clear()
        self._source_filter_menus(self._mods_menu)
        self._update_mods_summary();self._update_toolbar_wrapping(force=True)

    def _update_mods_summary(self):
        selected = sum(action.isChecked() for action, _ in self._file_checks)
        total = len(self._file_checks)
        self._mods_menu.setTitle(f"Mods ({selected}/{total})" if total else "Mods")

    def _on_file_toggled(self, act: QAction) -> None:
        self._update_mods_summary()
        self._update_path_filter()
        self._save_settings()
        checked_count = sum(1 for a, _ in self._file_checks if a.isChecked())
        total_count   = len(self._file_checks)
        fname         = Path(act.data()).name
        state         = "shown" if act.isChecked() else "hidden"
        # Count visible rows via proxy
        visible = self._proxy.rowCount() if self._proxy else len(self._rows)
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(
                f"{fname} {state} — {checked_count}/{total_count} files visible, "
                f"{visible} units")

    def _keep_menu_open(self, btn, menu):
        # Reopen after the triggering mouse-release event has fully unwound;
        # reopening synchronously can let that same release hit the new popup.
        QTimer.singleShot(
            0,
            lambda b=btn, m=menu: m.popup(
                b.mapToGlobal(b.rect().bottomLeft())
            ),
        )

    def _set_all_checks(self, acts, state):
        for a in acts:
            a.blockSignals(True)
            a.setChecked(state)
            a.blockSignals(False)
        self._update_mods_summary()
        self._update_path_filter()
        self._save_settings()
        checked_count = sum(1 for a, _ in self._file_checks if a.isChecked())
        total_count   = len(self._file_checks)
        visible = self._proxy.rowCount() if self._proxy else len(self._rows)
        mw = self.window()
        if hasattr(mw, "status_bar"):
            mw.status_bar.showMessage(
                f"{'All' if state else 'No'} files selected — "
                f"{checked_count}/{total_count} files visible, "
                f"{visible} units")

    def _selected_paths(self) -> set[str]:
        return {p for act, p in self._file_checks if act.isChecked()}

    def _mod_root_for_source_path(self, src: Path) -> Path | None:
        """Return the loaded mod root containing *src*, if it can be inferred."""
        try:
            src_resolved = src.resolve()
        except Exception:
            src_resolved = src
        # Prefer the explicit confirmed chain over metadata names because users
        # can insert intermediate dependencies manually in v62+.
        for mod in sorted(self._mod_chain or [],
                          key=lambda m: len(str(getattr(m, "root", ""))),
                          reverse=True):
            try:
                root = Path(mod.root).resolve()
                if src_resolved == root or src_resolved.is_relative_to(root):
                    return root
            except Exception:
                continue
        return None

    def _selected_child_mod_root(self) -> Path | None:
        if not self._mod_chain:
            return None
        try:
            return Path(self._mod_chain[-1].root).resolve()
        except Exception:
            return None

    def _source_display_label(self, path: str) -> str:
        """Return a compact mod-aware label for a loaded ruleset path.

        Legend/file labels intentionally avoid full local paths.  The selected
        child-most mod shows only the .rul/.yaml filename; parent/dependency
        mods show "ModFolder/file.rul" so provenance remains clear without
        exposing the full Windows directory.
        """
        if not path:
            return ""
        try:
            src = Path(path).resolve()
        except Exception:
            return Path(str(path)).name

        file_name = src.name
        root = self._mod_root_for_source_path(src)
        child_root = self._selected_child_mod_root()
        try:
            if root is not None and child_root is not None and root.resolve() == child_root:
                return file_name
        except Exception:
            pass
        if root is not None:
            return f"{root.name}/{file_name}"

        # Fallback when a LoadedFile is known but the confirmed chain is absent.
        loaded = None
        for lf in self._loaded_files:
            try:
                if Path(getattr(lf, "path", "")).resolve() == src:
                    loaded = lf
                    break
            except Exception:
                continue
        mod_id = str(getattr(loaded, "mod_id", "") or "") if loaded is not None else ""
        return f"{mod_id}/{file_name}" if mod_id else file_name

    # ═══════════════════════════════════════════════════════════════════════════
    # Row / column building  (helpers — do not touch model)
    # ═══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _truthy_ruleset_value(value) -> bool:
        if isinstance(value, bool):
            return value
        if value is None:
            return False
        text = str(value).strip().lower()
        return text in {"1", "true", "t", "yes", "y"}

    @staticmethod
    def _living_weapon_id_from_race(race) -> str:
        race_s = str(race or "").strip()
        if not race_s:
            return ""
        if race_s.startswith("STR_"):
            race_s = race_s[4:]
        return f"{race_s}_WEAPON"

    @staticmethod
    def _parse_ruleset_cell_value(value):
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            return value
        from ruamel.yaml import YAML as _YAML
        y = _YAML(typ="safe")
        try:
            return y.load(value)
        except Exception:
            return value

    def _collect_weapon_item_ids_from_value(self, value, *, seen_sets: set[str] | None = None) -> list[str]:
        """Collect item ids from direct item refs and weaponSets refs."""
        idx = self._cosmetics_index
        if idx is None:
            return []
        if seen_sets is None:
            seen_sets = set()
        out: list[str] = []

        def add_item(item_id) -> None:
            item_s = str(item_id or "").strip()
            if item_s and item_s in idx.items and item_s not in out:
                out.append(item_s)

        def expand_set(set_id) -> None:
            set_s = str(set_id or "").strip()
            if not set_s or set_s in seen_sets:
                return
            if set_s not in idx.weapon_sets:
                return
            seen_sets.add(set_s)
            node = idx.weapon_sets[set_s].node
            if isinstance(node, Mapping):
                walk(node.get("weapons"))

        def add_scalar(scalar) -> None:
            text = str(scalar or "").strip()
            if not text:
                return
            if text in idx.items:
                add_item(text)
            elif text in idx.weapon_sets:
                expand_set(text)

        def walk(obj) -> None:
            if obj is None:
                return
            if isinstance(obj, Mapping):
                for k, v in obj.items():
                    add_scalar(k)
                    walk(v)
            elif isinstance(obj, (list, tuple, set)):
                for item in obj:
                    walk(item)
            else:
                add_scalar(obj)

        walk(value)
        return out

    def _augment_row_living_weapon(self, row: dict) -> None:
        """Keep livingWeapon as source data only; v65 removes derived UI columns."""
        row.pop("_livingWeaponDerivedWeapon", None)

    def _refresh_living_weapon_columns_for_rows(self, start_row: int, end_row: int) -> None:
        # No derived living-weapon datasheet columns remain in v65.
        return

    @staticmethod
    def _refnode_display_for_entry(unit_entry) -> str:
        """Return a stable read-only label for the effective refNode value."""
        ref_value = None
        for source_node, _origin in getattr(unit_entry, "sources", []) or []:
            try:
                if "refNode" in source_node:
                    ref_value = source_node.get("refNode")
            except Exception:
                continue
        if ref_value is None:
            try:
                ref_value = unit_entry.node.get("refNode")
            except Exception:
                return ""
        if ref_value is None:
            return ""
        if isinstance(ref_value, Mapping):
            for key in ("type", "id", "name"):
                value = ref_value.get(key)
                if value not in (None, ""):
                    return str(value)
            try:
                anchor = getattr(ref_value, "anchor", None)
                anchor_name = getattr(anchor, "value", None)
                if anchor_name:
                    return str(anchor_name)
            except Exception:
                pass
            return "<mapping>"
        return str(ref_value)

    _STAT_SCORE_KEYS = (
        "stats.tu", "stats.stamina", "stats.health", "stats.bravery",
        "stats.reactions", "stats.firing", "stats.throwing", "stats.strength",
        "stats.psiStrength", "stats.psiSkill", "stats.melee", "stats.mana",
    )

    _STAT_WEIGHT_TIERS = {
        # Tier 1
        "stats.tu": 4.0,
        "stats.firing": 4.0,
        "stats.health": 4.0,
        # Tier 2
        "stats.melee": 3.0,
        "stats.strength": 3.0,
        "stats.reactions": 3.0,
        # Tier 3
        "stats.stamina": 2.0,
        "stats.bravery": 2.0,
        # Tier 4.  OXCE unit stats use psiSkill as the practical psi-defense
        # counterpart available in the current table schema.
        "stats.throwing": 1.0,
        "stats.psiStrength": 1.0,
        "stats.psiSkill": 1.0,
        "stats.mana": 1.0,
    }

    @staticmethod
    def _row_numeric_stat(row: dict, key: str) -> float | None:
        from ..model.armor_stats import numeric_value
        value = numeric_value(row,key)
        if value in (None, "") or isinstance(value, bool):
            return None
        try:
            return float(value)
        except Exception:
            return None

    def _update_synthetic_stat_scores(self, row: dict) -> None:
        from ..model.armor_stats import update_effective_stats, number
        update_effective_stats(row)
        armor=row.get('_armor._effective')
        if armor=='Immune':
            row['_stats_avg']=row['_stats_weighted']='Immune'
            return
        values = [self._row_numeric_stat(row, key) for key in self._STAT_SCORE_KEYS]
        values = [v for v in values if v is not None]
        protection=number(armor)
        if protection is not None:values.append(protection)
        if values:
            avg = sum(values) / len(values)
            row["_stats_avg"] = int(round(avg))
        else:
            row["_stats_avg"] = ""

        weighted_sum = 0.0
        weight_total = 0.0
        for key, weight in self._STAT_WEIGHT_TIERS.items():
            value = self._row_numeric_stat(row, key)
            if value is None:
                continue
            weighted_sum += value * weight
            weight_total += weight
        if protection is not None:
            weighted_sum+=protection*4
            weight_total+=4
        row["_stats_weighted"] = int(round(weighted_sum / weight_total)) if weight_total else ""

    def _loaded_item_types(self) -> set[str]:
        """Return effective item IDs used by the dynamic liveAlien default."""
        if self._cosmetics_index is not None:
            return set(self._cosmetics_index.items)
        items: set[str] = set()
        for loaded in self._loaded_files:
            doc = getattr(loaded, "doc", None)
            if not isinstance(doc, Mapping):
                continue
            entries = doc.get("items") or []
            if isinstance(entries, Mapping):
                iterable = entries.items()
            elif isinstance(entries, (list, tuple)):
                iterable = (("", node) for node in entries)
            else:
                continue
            for mapping_id, node in iterable:
                if not isinstance(node, Mapping):
                    continue
                item_id = str(node.get("type") or node.get("id") or mapping_id or "").strip()
                if item_id:
                    items.add(item_id)
        return items

    def _build_rows_for_paths(self, paths: set[str]) -> list[dict]:
        """
        Build a flat row list from self._units_index for ALL units whose
        source file is in any loaded file (not filtered by paths here —
        path filtering is done by the proxy).  We include all rows so the
        model stays stable; the proxy hides non-selected-path rows.
        """
        rows = []
        path_to_lf = {lf.path: lf for lf in self._loaded_files}
        item_types = self._loaded_item_types()

        for progress_number,(uid, ue) in enumerate(self._units_index.items()):
            if progress_number%50==0:
                from .loading import checkpoint
                checkpoint(self,'Preparing Units…',progress_number,len(self._units_index))
            # Find the best source path for this unit (last override in load order)
            src_path = ""
            for node, origin in ue.sources:
                if origin.path in path_to_lf:
                    src_path = origin.path
            if not src_path:
                continue
            row = flatten_unit(ue.node, sources=ue.sources)
            apply_unit_engine_defaults(row, item_types=item_types)
            session=getattr(self,'_project_session',None)
            if session is not None:
                from ..model.engine_defaults import presentation,resolve
                from ..model.domain_schema import flattened
                from ..io.domain_text import dump
                presented,_,_=presentation(session,'units',str(uid))
                for field,value in flattened(presented).items():
                    if field in row:continue
                    row[field]=dump(value).rstrip() if isinstance(value,(dict,list)) else value
                    _,kind=resolve(session,'units',str(uid),field)
                    if kind=='engine_default':row['_engine_default_keys'].add(field)
                    elif kind=='compatibility':row['_compatibility_fallback_keys'].add(field)
            self._augment_row_living_weapon(row)
            self._update_synthetic_stat_scores(row)
            row["_source_path"] = src_path
            row["_source_file"] = self._source_display_label(src_path) if src_path else ""
            row["_refNode"] = self._refnode_display_for_entry(ue)
            rows.append(row)

        for i, row in enumerate(rows, 1):
            row["_row_num"] = i

        return rows

    def _build_columns(self, rows: list[dict]) -> list[Column]:
        seen: set[str] = set()
        cols: list[Column] = []

        cols.append(Column("_row_num", "#", int,
                            default_visible=True, default_width=W_INT))
        seen.add("_row_num")
        cols.append(Column("_label","Unit Name",str,default_visible=True,default_width=128))
        seen.add("_label")

        cols.append(Column("_source_file", "File", str,
                            default_visible=False, default_width=W_STR))
        seen.add("_source_file")

        cols.append(Column("_refNode", "refNode", str,
                           default_visible=False, default_width=W_STR))
        seen.add("_refNode")

        for c in UNIT_COLUMNS:
            if c.key == "stats.tu":
                cols.append(Column("_stats_avg", "Stat Avg", float,
                                   default_visible=False, default_width=W_INT))
                seen.add("_stats_avg")
                cols.append(Column("_stats_weighted", "Stat Score", float,
                                   default_visible=False, default_width=W_INT))
                seen.add("_stats_weighted")
            cols.append(c)
            seen.add(c.key)

        session = getattr(self, "_project_session", None)
        if session:
            for c in session.columns('units'):
                if c.key.startswith('tags.') and c.key not in seen:cols.append(c);seen.add(c.key)
            for c in session.armor_columns():
                cols.append(c)
                seen.add(c.key)

        for row in rows:
            for k, val in row.items():
                if k.startswith("_") or k in seen:
                    continue
                typ = (bool  if isinstance(val, bool)  else
                       int   if isinstance(val, int)   else
                       float if isinstance(val, float) else str)
                cols.append(Column(k, k.replace(".", " ").title(), typ,
                                   default_visible=False,
                                   default_width=W_STR))
                seen.add(k)
        from .editor_controls import is_computed_column
        additional=[c for c in cols if is_computed_column(c.key) and c.key not in ('_row_num','_source_file','_stats_avg','_stats_weighted','_label')]
        cols=[c for c in cols if c not in additional]
        anchor=next((i for i,c in enumerate(cols) if c.key=='_stats_avg'),len(cols))
        cols[anchor:anchor]=additional
        return cols

    def _install_int_delegates(self):
        for i, col in enumerate(self._columns):
            if col.typ in (int,float):
                self.table.setItemDelegateForColumn(i, self._spin_delegate)

    @timed_action('reference_and_scores')
    def _process_model_change_dependencies(self, changed_rows, changed_keys) -> None:
        """Refresh derived values and the comparison model once per transaction."""
        rows = sorted({int(row) for row in changed_rows if 0 <= int(row) < len(self._rows)})
        keys = {str(key) for key in changed_keys}
        if not rows:
            return
        extra_keys: set[str] = set()
        self._processing_model_dependencies = True
        try:
            if keys & {"race", "livingWeapon"}:
                self._refresh_living_weapon_columns_for_rows(rows[0], rows[-1])
            if keys & {"specab", "type"}:
                item_types = self._loaded_item_types()
                for row_idx in rows:
                    row = self._rows[row_idx]
                    candidates = row.setdefault("_engine_default_candidates", {})
                    if "specab" in keys:
                        candidates["avoidsFire"] = effective_avoids_fire(row)
                        if "avoidsFire" in (row.get("_engine_default_keys") or set()):
                            row["avoidsFire"] = candidates["avoidsFire"]
                            row.setdefault("_engine_default_values", {})["avoidsFire"] = candidates["avoidsFire"]
                            extra_keys.add("avoidsFire")
                    if "type" in keys:
                        live_value, live_origin = live_alien_fallback(row, item_types)
                        candidates["liveAlien"] = live_value
                        row.setdefault("_engine_default_candidate_origins", {})["liveAlien"] = live_origin
                        is_default_fallback = (
                            "liveAlien" in (row.get("_engine_default_keys") or set())
                            or "liveAlien" in (row.get("_compatibility_fallback_keys") or set()))
                        if is_default_fallback:
                            row["liveAlien"] = live_value
                            row.setdefault("_engine_default_values", {})["liveAlien"] = live_value
                            defaults = row.setdefault("_engine_default_keys", set())
                            compatibility = row.setdefault("_compatibility_fallback_keys", set())
                            if live_origin == "compatibility":
                                defaults.discard("liveAlien")
                                compatibility.add("liveAlien")
                            else:
                                compatibility.discard("liveAlien")
                                defaults.add("liveAlien")
                            extra_keys.add("liveAlien")
            if keys & set(self._STAT_SCORE_KEYS):
                for row_idx in rows:
                    self._update_synthetic_stat_scores(self._rows[row_idx])
                extra_keys.update({"_stats_avg", "_stats_weighted"})

            all_keys = keys | extra_keys
            changed_columns = sorted(
                col for key in all_keys
                for col in [self._column_index_for_key(key)] if col is not None)
            for col in changed_columns:
                self._model._notify_numeric_gradient_source_changed(col)
                if self._columns[col].key in extra_keys:
                    self._model.dataChanged.emit(
                        self._model.index(rows[0], col), self._model.index(rows[-1], col),
                        [Qt.DisplayRole, Qt.EditRole, Qt.ForegroundRole,
                         Qt.BackgroundRole, Qt.ToolTipRole, PENDING_STATE_ROLE])

            if self._ref_model is not None and changed_columns:
                for col in changed_columns:
                    if hasattr(self._ref_model, "_notify_numeric_gradient_source_changed"):
                        self._ref_model._notify_numeric_gradient_source_changed(col)
                    self._ref_model.dataChanged.emit(
                        self._ref_model.index(rows[0], col),
                        self._ref_model.index(rows[-1], col),
                        [Qt.DisplayRole, Qt.EditRole, Qt.ForegroundRole,
                         Qt.BackgroundRole, Qt.ToolTipRole, PENDING_STATE_ROLE])
        finally:
            self._processing_model_dependencies = False

    def _finalize_model_change_refresh(self, changed_rows, changed_keys=None) -> None:
        rows = {int(row) for row in changed_rows if 0 <= int(row) < len(self._rows)}
        self._update_change_action_buttons()
        keys = None if changed_keys is None else set(changed_keys)
        structural = keys is None or bool(keys & {"type", "refNode"})
        equipment = structural or bool(keys & {
            "meleeWeapon", "builtInWeapons", "builtinWeapons", "builtinweapons",
            "builtInWeaponSets", "weightedBuiltInWeaponSets"})
        # Unit stats/source assignments do not change terrain, item or mission
        # definitions. Retain those loaded-project indexes across value edits.
        if structural:
            self._spawn_location_index = None
            self._spawn_item_entries_cache = None
            self._item_spawn_source_index = None
            self._terrain_civilian_source_index = None
            self._deployment_civilian_source_index = None
            self._deployment_custom_unit_source_index = None
        if structural or (keys and "spawnUnit" in keys):
            self._unit_spawn_source_index = None
        if equipment:
            self._spawner_item_unit_usage_index = None
        for cache_key in list(self._detail_render_cache):
            if structural or cache_key[1] in rows or (equipment and cache_key[0] != "yaml"):
                self._detail_render_cache.pop(cache_key, None)
        from ..model.domain_visuals import affects_visuals
        visual_change=keys is None or any(affects_visuals('units',field) for field in keys)
        if visual_change:self._cosmetics_panel.invalidate_resolution_cache(self._rows[n] for n in rows)
        if self._detail_source_row in rows:
            self._queue_detail_refresh(self._detail_source_row)
            if visual_change:self._queue_cosmetics_refresh(self._detail_source_row,force=True)
            elif self._lower_panel_mode=='cosmetics' and getattr(self._cosmetics_panel,'right_mode','')=='Details':self._cosmetics_panel.refresh_report_only()
        self._queue_source_locations_refresh(rows)
        self._update_source_target_button()

        session=getattr(self,'_project_session',None)
        if session and (structural or (keys and 'armor' in keys)):
            session.notify_changed({('units',str(self._rows[row].get('type',''))) for row in rows})

    def _on_model_data_changed(self, top_left, bottom_right, roles=None):
        if getattr(self,'_refresh_publishing',False):return
        if roles and all(role in (Qt.BackgroundRole,Qt.ToolTipRole) for role in roles):
            # Heatmap repaint notifications do not mutate YAML values. Treating
            # a whole-column repaint as edits recalculated every loaded unit.
            return
        session = getattr(self, "_project_session", None)
        if session and session.updating_armor:
            return
        if self._processing_model_dependencies or self._auto_assigning_source_targets:
            return
        if self._discard_history_applying:
            try:
                self._discard_history_changed_rows.update(
                    range(top_left.row(), bottom_right.row() + 1))
                self._discard_history_changed_keys.update(
                    self._columns[i].key
                    for i in range(top_left.column(), bottom_right.column() + 1)
                    if 0 <= i < len(self._columns))
            except Exception:
                pass
            return
        try:
            changed_keys = {
                self._columns[i].key
                for i in range(top_left.column(), bottom_right.column() + 1)
                if 0 <= i < len(self._columns)}
        except Exception:
            changed_keys = set()
        changed_rows = set(range(top_left.row(), bottom_right.row() + 1))
        if self._batch_edit_in_progress:
            self._batch_changed_rows.update(changed_rows)
            self._batch_changed_keys.update(changed_keys)
            return
        self._process_model_change_dependencies(changed_rows, changed_keys)
        if not self._auto_assigning_source_targets:
            self._auto_assign_unresolved_source_targets(changed_rows)
        self._finalize_model_change_refresh(changed_rows, changed_keys)
        self._mark_sort_order_stale()
        if session and "armor" in changed_keys:
            session.refresh_armor(changed_rows)

    # ── Column visibility ──────────────────────────────────────────────────────

    def _configure_wrapped_menu(self, menu: QMenu) -> None:
        """Keep long menus compact and wrap overflow into menu columns."""
        from .editor_controls import configure_menu_font
        configure_menu_font(menu)
        menu.setSeparatorsCollapsible(True)
        menu.setToolTipsVisible(True)
        menu.installEventFilter(self)
        if not bool(menu.property("_wrapped_menu_configured")):
            # QProxyStyle owns its base. Passing the shared application style
            # lets a rebuilt/deleted menu destroy a style still used elsewhere.
            style = _WrappedMenuStyle()
            style.setParent(menu)
            # Retain the Python wrapper as well as Qt ownership. This keeps
            # stylesheet/proxy-style lifetimes stable across PySide versions.
            menu._wrapped_menu_style = style
            menu.setStyle(style)
            menu.setProperty("_wrapped_menu_configured", True)
            menu.aboutToShow.connect(lambda m=menu: self._prepare_wrapped_menu(m))
        menu.setStyleSheet(
            "QMenu{padding:2px;}"
            "QMenu::item{padding:2px 16px 2px 20px;margin:0px;}"
            "QMenu::separator{height:2px;margin:1px 4px;}"
        )
        self._prepare_wrapped_menu(menu)

    def _prepare_wrapped_menu(self, menu: QMenu) -> None:
        try:
            maximum = max(180, int(self.height() * 0.70))
            menu.setMaximumHeight(maximum)
            menu.setProperty("_wrapped_max_height", maximum)
        except Exception:
            pass

    def _configure_columns_menu(self, menu: QMenu) -> None:
        # Only the short command/group list is a native menu now. Its embedded
        # Individual columns list owns scrolling and must not inherit the
        # multi-column proxy style used by the file-filter menus.
        from .editor_controls import configure_menu_font
        configure_menu_font(menu)
        menu.setSeparatorsCollapsible(True)
        menu.setToolTipsVisible(True)
        menu.installEventFilter(self)
        menu.setStyleSheet(
            "QMenu{padding:2px;}"
            "QMenu::item{padding:2px 16px 2px 20px;margin:0px;}"
            "QMenu::separator{height:2px;margin:1px 4px;}"
        )

    def _column_index_for_key(self, key: str) -> int | None:
        for i, col in enumerate(self._columns):
            if col.key == key:
                return i
        return None

    def _mirror_main_column_hidden(self, column: int) -> None:
        """Keep the pinned heatmap footer aligned with the main datasheet."""
        if not hasattr(self, "summary_table"):
            return
        try:
            hidden = self.table.horizontalHeader().isSectionHidden(column)
            self.summary_table.horizontalHeader().setSectionHidden(column, hidden)
        except Exception:
            pass

    def _refresh_column_action_states(self, table: QTableView) -> None:
        header = table.horizontalHeader()
        group_actions = (self._col_group_actions if table is self.table
                         else self._ref_col_group_actions)
        individual_actions = (self._col_individual_actions if table is self.table
                              else self._ref_col_individual_actions)

        sync_column_checks(table, self._columns, individual_actions,
                           group_actions, UNIT_COLUMN_GROUPS)

    def _refresh_group_action_states(self, table: QTableView,
                                     action_map: dict[str, QAction]) -> None:
        # Compatibility wrapper for older call sites; refresh both group and
        # individual actions so menus always reflect the actual table state.
        self._refresh_column_action_states(table)

    def _set_group_visibility(self, table: QTableView, group_name: str,
                              visible: bool, *, save: bool) -> None:
        if table is self.table and hasattr(self,"field_modes"):
            indices=[i for i,c in enumerate(self._columns) if c.key in UNIT_COLUMN_GROUPS.get(group_name,())]
            self.field_modes.set_columns(indices,visible);return
        if any(self._is_armor_column(key) for key in UNIT_COLUMN_GROUPS.get(group_name,())):
            self._restore_armor_visibility_for_command(table)
        header = table.horizontalHeader()
        for key in UNIT_COLUMN_GROUPS.get(group_name, ()):
            index = self._column_index_for_key(key)
            if index is not None:
                header.setSectionHidden(index, not visible)
                if table is self.table:
                    self._mirror_main_column_hidden(index)
        self._refresh_column_action_states(table)
        self._sync_all_footer_column_geometry()
        if save:
            self._save_settings()

    @staticmethod
    def _column_menu_name(col: Column) -> str:
        """Exact YAML paths for game fields; descriptive names for editor projections."""
        from .editor_controls import is_computed_column
        key = str(col.key or '')
        if is_computed_column(key):
            return col.title if key not in ('_stats_avg','_stats_weighted','_row_num') else {
                '_stats_avg':'Stat Average','_stats_weighted':'Weighted Stat Score','_row_num':'Row Number'}[key]
        if key == '_refNode':return 'refNode'
        if key.startswith('_member.'):return 'members['+key.split('.',1)[1]+']'
        if key.startswith('_random.'):return 'membersRandom['+key.split('.',1)[1]+']'
        if key.startswith('_armor.'):key=key[7:]
        if key.startswith('tags.'):return key[5:]
        if key=='_label':return 'Name'
        return re.sub(r'\.(\d+)(?=\.|$)',r'[\1]',key)

    def _add_individual_column_action(self, menu: QMenu, table: QTableView,
                                      index: int, *, save: bool) -> QAction:
        col = self._columns[index]
        action = QAction(self._column_menu_name(col), menu)
        action.setCheckable(True)
        action.setChecked(not table.horizontalHeader().isSectionHidden(index))

        def _toggle(checked, i=index):
            if table is self.table and hasattr(self,"field_modes"):
                self.field_modes.set_columns([i],checked);return
            if self._is_armor_column(self._columns[i].key):self._restore_armor_visibility_for_command(table)
            table.horizontalHeader().setSectionHidden(i, not checked)
            if table is self.table:
                self._mirror_main_column_hidden(i)
            self._refresh_column_action_states(table)
            self._sync_all_footer_column_geometry()
            if save:
                self._save_settings()

        action.toggled.connect(_toggle)
        if isinstance(menu, _ScrollableColumnsMenu):
            menu.add_column_action(action)
        else:
            menu.addAction(action)
        return action

    def _inherit_ref_column_visibility_from_main(self) -> None:
        """Make the comparison pane use the main/top datasheet visibility."""
        if not self._columns:
            return
        main_header = self.table.horizontalHeader()
        ref_header = self.ref_table.horizontalHeader()
        for i in range(len(self._columns)):
            ref_header.setSectionHidden(i, main_header.isSectionHidden(i))
        self._refresh_column_action_states(self.ref_table)
        self._sync_all_footer_column_geometry()
        self._apply_ref_filter()
        self._build_ref_columns_menu()

    def _populate_columns_menu(self, menu: QMenu, table: QTableView,
                               *, save: bool) -> dict[str, QAction]:
        for old_action in menu.actions():
            if old_action.menu() is not None:
                old_action.menu().deleteLater()
        menu.clear()
        self._configure_columns_menu(menu)

        act_all = QAction("Select all", menu)
        act_none = QAction("Deselect all", menu)
        act_restore = QAction("Restore default layout", menu)
        act_all.triggered.connect(lambda: self._set_all_columns_visible(table, True, save=save))
        act_none.triggered.connect(lambda: self._set_all_columns_visible(table, False, save=save))
        act_restore.triggered.connect(lambda: self._restore_default_layout(table, save=save))
        menu.addAction(act_all)
        menu.addAction(act_none)
        menu.addAction(act_restore)
        if table is self.ref_table:
            act_inherit = QAction("Inherit from top", menu)
            act_inherit.triggered.connect(self._inherit_ref_column_visibility_from_main)
            menu.addAction(act_inherit)
        menu.addSeparator()
        individual_root = _ScrollableColumnsMenu("Individual columns", menu)
        menu.addMenu(individual_root)
        armor_root=_ScrollableColumnsMenu('Armor columns',menu);menu.addMenu(armor_root)
        armor_toggle=QAction('Show armor data',menu);armor_toggle.setCheckable(True)
        armor_toggle.setChecked(table not in getattr(self,'_armor_visibility_snapshots',{}))
        armor_toggle.toggled.connect(lambda checked:self._set_armor_data_visible(table,checked,save=save))
        menu.addAction(armor_toggle)
        # Retain the native menuAction wrappers on both supported Qt runtimes.
        menu._armor_menu_refs=[individual_root,individual_root.menuAction(),armor_root,armor_root.menuAction(),armor_toggle]
        menu.addSeparator()
        menu.addSection("Groups")

        group_actions: dict[str, QAction] = {}
        for group_name in UNIT_COLUMN_GROUPS:
            action = QAction(group_name, menu)
            action.setCheckable(True)
            action.toggled.connect(
                lambda checked, name=group_name:
                    self._set_group_visibility(table, name, checked, save=save)
            )
            menu.addAction(action)
            group_actions[group_name] = action

        seen_keys: set[str] = set()
        ordered_indices: list[int] = []
        for keys in UNIT_COLUMN_GROUPS.values():
            for key in keys:
                if key in seen_keys:
                    continue
                index = self._column_index_for_key(key)
                if index is None:
                    continue
                seen_keys.add(key)
                ordered_indices.append(index)
        for index, col in enumerate(self._columns):
            if col.key not in seen_keys:
                ordered_indices.append(index)

        from .editor_controls import is_computed_column
        individual_actions: dict[int, QAction] = {}
        ordered_indices.sort(key=lambda i:(not is_computed_column(self._columns[i].key),self._column_menu_name(self._columns[i]).casefold()))
        separated=set()
        for index in ordered_indices:
            target=armor_root if self._is_armor_column(self._columns[index].key) else individual_root
            computed=is_computed_column(self._columns[index].key)
            if not computed and target not in separated:
                if any(a.property('_computed') for a in target._column_actions):target.add_column_separator()
                separated.add(target)
            individual_actions[index] = self._add_individual_column_action(target,table,index,save=save)
            individual_actions[index].setProperty('_computed',computed)

        if table is self.table:
            self._col_individual_actions = individual_actions
            self._col_group_actions = group_actions
        else:
            self._ref_col_individual_actions = individual_actions
            self._ref_col_group_actions = group_actions
        for i,action in individual_actions.items():action.setProperty('_computed',is_computed_column(self._columns[i].key))
        for target in (individual_root,armor_root):target.setProperty('_preserve_choice_order',True)
        self._refresh_column_action_states(table)
        return group_actions

    @staticmethod
    def _is_armor_column(key):return key=='armor' or key.startswith('_armor.')

    def _restore_armor_visibility_for_command(self,table):
        if table is self.table and hasattr(self,'field_modes'):
            if self.field_modes.mode=='unit':self.field_modes.set_mode('split',save=False)
            return
        if table in getattr(self,'_armor_visibility_snapshots',{}):self._set_armor_data_visible(table,True,save=False)

    def _set_armor_data_visible(self,table,visible,*,save=True):
        if table is self.table and hasattr(self,'field_modes'):
            self.field_modes.set_mode('split' if visible else 'unit',save=save)
            return
        snapshots=getattr(self,'_armor_visibility_snapshots',{})
        self._armor_visibility_snapshots=snapshots
        if visible:
            snapshot=snapshots.pop(table,{})
            for i,col in enumerate(self._columns):
                if col.key in snapshot:table.setColumnHidden(i,snapshot[col.key])
        elif table not in snapshots:
            snapshots[table]={col.key:table.isColumnHidden(i) for i,col in enumerate(self._columns) if self._is_armor_column(col.key)}
            for i,col in enumerate(self._columns):
                if self._is_armor_column(col.key):table.setColumnHidden(i,True)
        for i in range(len(self._columns)):
            if table is self.table:self._mirror_main_column_hidden(i)
        self._refresh_column_action_states(table);self._sync_all_footer_column_geometry()
        menu=self._col_menu if table is self.table else self._ref_col_menu
        refs=getattr(menu,'_armor_menu_refs',[])
        if refs:
            action=refs[-1];action.blockSignals(True);action.setChecked(visible);action.blockSignals(False)
        if save:self._save_settings()

    def _hide_column_from_header(self, table: QTableView, logical_index: int,
                                 *, save: bool) -> None:
        if logical_index < 0 or logical_index >= len(self._columns):
            return
        if table is self.table and hasattr(self,"field_modes"):
            self.field_modes.set_columns([logical_index],False);return
        table.horizontalHeader().setSectionHidden(logical_index, True)
        if table is self.table:
            self._mirror_main_column_hidden(logical_index)
        self._refresh_column_action_states(table)
        if table is self.table:
            self._build_columns_menu()
            self._apply_filter()
        else:
            self._build_ref_columns_menu()
        self._sync_all_footer_column_geometry()
        if save:
            self._save_settings()

    def _build_columns_menu(self):
        self._col_group_actions = self._populate_columns_menu(
            self._col_menu, self.table, save=True)

    def _set_all_columns_visible(self, table: QTableView, visible: bool,
                                 *, save: bool) -> None:
        if table is self.table and hasattr(self,"field_modes"):
            self.field_modes.set_columns(list(range(len(self._columns))),visible);return
        self._restore_armor_visibility_for_command(table)
        header = table.horizontalHeader()
        for i in range(len(self._columns)):
            header.setSectionHidden(i, not visible)
            if table is self.table:
                self._mirror_main_column_hidden(i)
        self._refresh_column_action_states(table)
        self._sync_all_footer_column_geometry()
        if save:
            self._save_settings()

    def _restore_default_layout(self, table: QTableView, *, save: bool) -> None:
        if table is self.table and hasattr(self,"field_modes"):
            for col in self._columns:self.field_modes.base_hidden[col.key]=col.key not in DEFAULT_VISIBLE_KEYS
            self.field_modes.set_mode(self.field_modes.mode);return
        self._restore_armor_visibility_for_command(table)
        header = table.horizontalHeader()
        for i, col in enumerate(self._columns):
            header.setSectionHidden(i, col.key not in DEFAULT_VISIBLE_KEYS)
            if table is self.table:
                self._mirror_main_column_hidden(i)
        self._refresh_column_action_states(table)
        self._sync_all_footer_column_geometry()
        if save:
            self._save_settings()

    def _cols_select_all(self):
        self._set_all_columns_visible(self.table, True, save=True)
        self._build_columns_menu()

    def _cols_deselect_all(self):
        self._set_all_columns_visible(self.table, False, save=True)
        self._build_columns_menu()

    def _cols_restore_default(self):
        self._restore_default_layout(self.table, save=True)
        self._build_columns_menu()

    def _restore_column_visibility(self):
        saved_hidden = set(self._settings.get("hiddenColumns", []))
        has_saved = "hiddenColumns" in self._settings
        headers = [self.table.horizontalHeader()]
        if hasattr(self, "summary_table"):
            headers.append(self.summary_table.horizontalHeader())
        if hasattr(self, "ref_summary_table"):
            headers.append(self.ref_summary_table.horizontalHeader())
        for i, col in enumerate(self._columns):
            hide = col.key in saved_hidden if has_saved else col.key not in DEFAULT_VISIBLE_KEYS
            for header in headers:
                header.setSectionHidden(i, hide)
        self._build_columns_menu()

    # ═══════════════════════════════════════════════════════════════════════════
    # Column widths
    # ═══════════════════════════════════════════════════════════════════════════

    def _compact_numeric_column_width(self, table: QTableView) -> int:
        """One narrow shared width for integer, float, bool, and row-number columns."""
        return compact_numeric_width(table)

    def _apply_default_column_widths(self, table: QTableView) -> None:
        """Apply stable default widths without content/header autosizing.

        Numeric and boolean columns intentionally share one compact width so
        stat columns line up and do not fight the header text.  Wider string
        columns keep their schema defaults.  Font-size buttons remain the only
        automatic width-scaling path after these defaults are applied.
        """
        if table is None:
            return
        numeric_width = self._compact_numeric_column_width(table)
        self._restoring_column_layout = True
        try:
            for col_idx, col in enumerate(self._columns):
                if col_idx >= table.model().columnCount():
                    break
                if col.typ in (int, float, bool) or col.key == "_row_num":
                    width = numeric_width
                else:
                    width = max(1, int(col.default_width))
                table.setColumnWidth(col_idx, width)
        finally:
            self._restoring_column_layout = False
        table.verticalHeader().setDefaultSectionSize(12)

    def _apply_column_widths(self):
        self._apply_default_column_widths(self.table)
        if hasattr(self, "summary_table"):
            self._apply_default_column_widths(self.summary_table)
        if hasattr(self, "ref_summary_table"):
            self._apply_default_column_widths(self.ref_summary_table)
        self._sync_all_footer_column_geometry()

    def _restore_width_map(self, table: QTableView, setting_key: str) -> None:
        saved = self._settings.get(setting_key, {})
        if not isinstance(saved, dict):
            return
        numeric_width = self._compact_numeric_column_width(table)
        self._restoring_column_layout = True
        try:
            for i, col in enumerate(self._columns):
                if col.typ in (int, float, bool) or col.key == "_row_num":
                    # Numeric/boolean columns are normalized by design.  Ignore
                    # stale saved widths that came from older autosizing code.
                    table.setColumnWidth(i, numeric_width)
                    continue
                try:
                    width = int(saved.get(col.key, 0))
                except Exception:
                    continue
                if width > 0:
                    table.setColumnWidth(i, width)
        finally:
            self._restoring_column_layout = False

    def _restore_column_widths(self):
        self._restore_width_map(self.table, "columnWidths")
        if hasattr(self, "summary_table"):
            self._restore_width_map(self.summary_table, "columnWidths")
        self._sync_all_footer_column_geometry()

    def _restore_ref_column_widths(self):
        self._restore_width_map(self.ref_table, "refColumnWidths")
        if hasattr(self, "ref_summary_table"):
            self._restore_width_map(self.ref_summary_table, "refColumnWidths")
        self._sync_all_footer_column_geometry()

    def _schedule_settings_save(self) -> None:
        if not self._restoring_column_layout:
            self._settings_save_timer.start()

    # ═══════════════════════════════════════════════════════════════════════════
    # Search / filter
    # ═══════════════════════════════════════════════════════════════════════════

    def _on_filter_text_changed(self, _text: str):
        self._filter_timer.start()

    @timed_action('filter')
    def _apply_filter(self):
        proxy = self.table.model()
        if not isinstance(proxy, UnitsFilterProxy):
            return

        pattern     = self._search_box.text().strip()
        header      = self.table.horizontalHeader()
        visible_cols = {i for i in range(len(self._columns))
                        if not header.isSectionHidden(i) or (hasattr(self,"field_modes") and self.field_modes.mode=="split" and not self.field_modes.table.isColumnHidden(i))}

        ok = proxy.set_filter(pattern, visible_cols)
        self._sync_heatmap_visible_rows()
        if pattern:
            style = "" if ok else "QLineEdit{border:1px solid red;background:#ffe0e0;}"
            self._search_box.setStyleSheet(style)
        else:
            self._search_box.setStyleSheet("")

        window=self.window()
        if hasattr(window,'update_row_count'):window.update_row_count()

    # ═══════════════════════════════════════════════════════════════════════════
    # Font / Sort
    # ═══════════════════════════════════════════════════════════════════════════

    def _apply_detail_font_size(self, point_size: int) -> None:
        """Apply one shared font size to YAML and AlienRaces detail modes."""
        point_size = max(6, min(24, int(point_size)))
        pane_font = self._detail_pane.font()
        pane_font.setFamily("Courier New")
        pane_font.setPointSize(point_size)
        self._detail_pane.setFont(pane_font)

        legend_font = self._source_legend.font()
        legend_font.setPointSize(max(6, point_size - 1))
        self._source_legend.setFont(legend_font)
        self._source_legend.updateGeometry()

    def _adjust_detail_font_size(self, delta: int) -> None:
        current = self._detail_pane.font().pointSize()
        if current <= 0:
            current = int(self._settings.get("detailFontSize", 9))
        updated = max(6, min(24, current + int(delta)))
        if updated == current:
            return
        self._apply_detail_font_size(updated)
        self._settings["detailFontSize"] = updated
        self._save_settings()

    def _adjust_font_size(self, delta: int):
        f      = self.table.font()
        old_pt = f.pointSize()
        new_pt = max(5, min(18, old_pt + delta))
        if new_pt == old_pt:
            return

        scale = new_pt / max(1, old_pt)
        for view in (self.table, self.ref_table, getattr(self, "summary_table", None), getattr(self, "ref_summary_table", None)):
            if view is None:
                continue
            try:
                model = view.model()
                count = model.columnCount() if model is not None else 0
                old_widths = [view.columnWidth(c) for c in range(count)]
                vf = view.font()
                vf.setPointSize(new_pt)
                view.setFont(vf)
                try:
                    view.horizontalHeader().setFont(vf)
                except Exception:
                    pass
                row_h = self._footer_row_height() if view in (getattr(self, "summary_table", None), getattr(self, "ref_summary_table", None)) else max(8, int(new_pt * 1.4))
                view.verticalHeader().setDefaultSectionSize(row_h)
                for c, old_w in enumerate(old_widths):
                    if old_w > 0:
                        view.setColumnWidth(c, int(round(old_w * scale)))
            except Exception:
                pass

        if hasattr(self._model, "set_sort_header_font"):
            self._model.set_sort_header_font(self.table.horizontalHeader().font())

        # Source-location data rows share the Datasheet font controls.  Compact
        # toolbar/menu controls retain the normal application UI font.
        for view in (getattr(self, "_pending_changes_tree", None),):
            if view is None:
                continue
            try:
                vf = view.font()
                vf.setPointSize(new_pt)
                view.setFont(vf)
                header = getattr(view, "header", None)
                if callable(header):
                    hdr = header()
                    hdr.setFont(vf)
                    hdr.setMinimumHeight(max(20, int(new_pt * 2.2)))
            except Exception:
                pass

        self._settings["fontSize"] = new_pt
        self._sync_all_footer_column_geometry()
        self._update_heatmap_footer_visibility()
        self._save_settings()

    def _apply_sort_from_settings(self):
        levels = self._settings.get("sortLevels", [])
        if not levels or not self._columns:
            return
        proxy = self.table.model()
        if not hasattr(proxy, "setSortColumns"):
            return
        restored = []
        for lvl in levels:
            key = lvl.get("columnKey", "")
            try:
                ci = next(i for i, c in enumerate(self._columns) if c.key == key)
                restored.append((ci, Qt.SortOrder(lvl.get("order", 0)), bool(lvl.get("emptyLast", False))))
            except StopIteration:
                continue
        if restored:
            proxy.setSortColumns(restored)
            primary_col, primary_order = restored[-1][0], restored[-1][1]
            self.table.horizontalHeader().setSortIndicator(primary_col, primary_order)

    def _on_header_clicked(self, logical_index):
        QTimer.singleShot(0, self._update_sort_status)

    def _sync_resize_selected_columns(self, logicalIndex, _old, newSize):
        header    = self.table.horizontalHeader()
        sel_model = header.selectionModel()
        if hasattr(self, "summary_table"):
            self.summary_table.setColumnWidth(logicalIndex, newSize)
        self._sync_footer_column_geometry(self.table, getattr(self, "summary_table", None))
        if not sel_model:
            self._schedule_settings_save()
            return
        sel = sel_model.selectedColumns()
        if len(sel) <= 1:
            self._schedule_settings_save()
            return
        for mi in sel:
            c = mi.column()
            if c != logicalIndex:
                self.table.setColumnWidth(c, newSize)
                if hasattr(self, "summary_table"):
                    self.summary_table.setColumnWidth(c, newSize)
        self._sync_footer_column_geometry(self.table, getattr(self, "summary_table", None))
        self._schedule_settings_save()

    def _on_ref_column_resized(self, logical_index, _old_size, new_size):
        if hasattr(self, "ref_summary_table"):
            self.ref_summary_table.setColumnWidth(logical_index, new_size)
        self._sync_footer_column_geometry(self.ref_table, getattr(self, "ref_summary_table", None))
        self._schedule_settings_save()

    def _navigate_active_unit_selection(self, delta: int) -> None:
        """Move the current unit in the active data panel, defaulting to Datasheet.

        The shortcut is installed on UnitsView rather than the table itself so
        Ctrl+Up/Down continues to work when the table has no selected cells or
        focus currently sits elsewhere in the Units view.
        """
        table = self.table
        focus = QApplication.focusWidget()
        try:
            ref_focused = focus is self.ref_table or (
                focus is not None and self.ref_table.isAncestorOf(focus)
            )
        except Exception:
            ref_focused = False
        main_selection = self.table.selectionModel()
        ref_selection = self.ref_table.selectionModel()
        main_has_selection = bool(main_selection and main_selection.selectedIndexes())
        ref_has_selection = bool(ref_selection and ref_selection.selectedIndexes())
        if ref_focused or (ref_has_selection and not main_has_selection):
            table = self.ref_table
        self._navigate_unit_selection(table, delta)

    def _navigate_unit_selection(self, table: QTableView, delta: int) -> None:
        """Move the active unit selection by one visible row, retaining column."""
        if table is None or table.model() is None or table.model().rowCount() <= 0:
            return
        current = table.currentIndex()
        if current.isValid():
            row = current.row()
            column = current.column()
        else:
            selected = table.selectionModel().selectedIndexes() if table.selectionModel() else []
            if selected:
                row = selected[0].row()
                column = selected[0].column()
            else:
                # Treat no selection as being just outside the table so the
                # first Up/Down press selects the last/first visible row.
                row = -1 if delta >= 0 else table.model().rowCount()
                column = 0
        target_row = max(0, min(table.model().rowCount() - 1, row + int(delta)))
        target_column = max(0, min(table.model().columnCount() - 1, column))
        target = table.model().index(target_row, target_column)
        if not target.isValid():
            return
        selection = table.selectionModel()
        if selection is not None:
            selection.setCurrentIndex(
                target,
                QItemSelectionModel.SelectionFlag.ClearAndSelect,
            )
        table.scrollTo(target, QTableView.ScrollHint.EnsureVisible)
        table.setFocus(Qt.FocusReason.ShortcutFocusReason)

    # ═══════════════════════════════════════════════════════════════════════════
    # Detail pane
    # ═══════════════════════════════════════════════════════════════════════════

    def _selected_source_rows_for_table(self, table: QTableView) -> set[int]:
        """Return unique real source rows represented by the table selection."""
        selection = table.selectionModel() if table is not None else None
        proxy = table.model() if table is not None else None
        if selection is None or proxy is None:
            return set()
        proxy_rows = {index.row() for index in selection.selectedIndexes() if index.isValid()}
        source_rows: set[int] = set()
        for proxy_row in proxy_rows:
            try:
                source_index = proxy.mapToSource(proxy.index(proxy_row, 0))
            except Exception:
                source_index = proxy.index(proxy_row, 0)
            if source_index.isValid() and 0 <= source_index.row() < len(self._rows):
                source_rows.add(source_index.row())
        return source_rows

    def _forced_source_rows_for_visibility(self) -> set[int]:
        rows = {row for row in self._locked_source_rows if 0 <= row < len(self._rows)}
        if 0 <= int(self._preview_change_forced_row) < len(self._rows):
            rows.add(int(self._preview_change_forced_row))
        return rows

    def _update_locked_row_visibility(self, *, force_refresh: bool = True) -> None:
        """Synchronize lock and temporary change-preview visibility overrides."""
        self._locked_source_rows = {
            row for row in self._locked_source_rows if 0 <= row < len(self._rows)
        }
        forced_rows = self._forced_source_rows_for_visibility()
        visibility_changed = False
        for proxy in (self._proxy, self._ref_proxy):
            if proxy is not None:
                visibility_changed = proxy.set_forced_source_rows(
                    forced_rows,
                    force_refresh=force_refresh,
                ) or visibility_changed
        for table in (getattr(self, "table", None), getattr(self, "ref_table", None)):
            if table is not None:
                table.viewport().update()
        if visibility_changed:
            self._sync_heatmap_visible_rows()

    def _set_source_rows_locked(self, source_rows, locked: bool) -> None:
        rows = {int(row) for row in source_rows if 0 <= int(row) < len(self._rows)}
        if not rows:
            return
        before = set(self._locked_source_rows)
        if locked:
            self._locked_source_rows.update(rows)
        else:
            self._locked_source_rows.difference_update(rows)
        changed_rows = before ^ self._locked_source_rows
        if not changed_rows:
            return

        # Update both proxies once for the whole Alt/Shift+Alt/Ctrl+Alt+l action.
        # Keep any temporary Preview Changes row visible at the same time.
        visibility_changed = False
        forced_rows = self._forced_source_rows_for_visibility()
        for proxy in (self._proxy, self._ref_proxy):
            if proxy is not None:
                visibility_changed = proxy.set_forced_source_rows(
                    forced_rows,
                    changed_rows=changed_rows,
                ) or visibility_changed
        for table in (getattr(self, "table", None), getattr(self, "ref_table", None)):
            if table is not None:
                table.viewport().update()
        if visibility_changed:
            self._sync_heatmap_visible_rows()

    def _source_row_for_proxy_row(self, table: QTableView, proxy_row: int) -> int:
        proxy = table.model() if table is not None else None
        if proxy is None or proxy_row < 0 or proxy_row >= proxy.rowCount():
            return -1
        try:
            source_index = proxy.mapToSource(proxy.index(proxy_row, 0))
        except Exception:
            source_index = proxy.index(proxy_row, 0)
        source_row = source_index.row() if source_index.isValid() else -1
        return source_row if 0 <= source_row < len(self._rows) else -1

    def _handle_alt_row_lock(self, table: _ScrollTableView,
                             proxy_row: int, extend_range: bool) -> None:
        """Apply Alt-click or Shift+Alt-click without touching selection/editing."""
        source_row = self._source_row_for_proxy_row(table, proxy_row)
        if source_row < 0:
            return
        ordered_now = self._ordered_visible_source_rows_for_table(table)

        anchor = getattr(table, "_lock_anchor_source_row", None)
        target_state = getattr(table, "_lock_anchor_target_state", None)
        if not extend_range or anchor is None or target_state is None:
            target_state = source_row not in self._locked_source_rows
            table._lock_anchor_source_row = source_row
            table._lock_anchor_target_state = target_state
            table._lock_anchor_order = tuple(ordered_now)
            self._set_source_rows_locked({source_row}, target_state)
            return

        # Use current visible/sorted order whenever both endpoints remain visible.
        # If the first click unlocked a filter-forced row and it disappeared, use
        # the first-click order as the boundary reference, but still exclude every
        # row that is no longer visible at the second click.
        range_order = ordered_now
        if anchor not in range_order or source_row not in range_order:
            snapshot = list(getattr(table, "_lock_anchor_order", ()) or ())
            if anchor in snapshot and source_row in snapshot:
                range_order = snapshot
            else:
                # The sort/filter changed beyond a meaningful range; start a new
                # anchor rather than inventing an unexpected span.
                target_state = source_row not in self._locked_source_rows
                table._lock_anchor_source_row = source_row
                table._lock_anchor_target_state = target_state
                table._lock_anchor_order = tuple(ordered_now)
                self._set_source_rows_locked({source_row}, target_state)
                return

        start_pos = range_order.index(anchor)
        end_pos = range_order.index(source_row)
        lo, hi = sorted((start_pos, end_pos))
        currently_visible = set(ordered_now)
        range_rows = [row for row in range_order[lo:hi + 1] if row in currently_visible]
        self._set_source_rows_locked(range_rows, bool(target_state))

    def _toggle_context_visible_row_locks(self) -> None:
        """Ctrl+Alt+l: choose panel by active selection, otherwise both panels."""
        main_selected = bool(self._selected_source_rows_for_table(self.table))
        ref_selected = bool(self._selected_source_rows_for_table(self.ref_table))
        visible_rows: set[int] = set()
        if main_selected:
            visible_rows.update(self._visible_source_rows_for_table(self.table))
        if ref_selected:
            visible_rows.update(self._visible_source_rows_for_table(self.ref_table))
        if not main_selected and not ref_selected:
            visible_rows.update(self._visible_source_rows_for_table(self.table))
            visible_rows.update(self._visible_source_rows_for_table(self.ref_table))
        if not visible_rows:
            return
        lock_rows = not visible_rows.issubset(self._locked_source_rows)
        self._set_source_rows_locked(visible_rows, lock_rows)

    def _queue_detail_refresh(self, source_row: int) -> None:
        self._pending_detail_source_row = int(source_row)
        if self.isVisible() and self._detail_panel_is_open():
            self._detail_refresh_timer.start()
        else:
            from ..performance import cache_event
            cache_event('yaml.deferred',reason='closed_or_inactive')

    def _flush_detail_refresh(self) -> None:
        if not self.isVisible() or not self._detail_panel_is_open():
            return
        source_row = self._pending_detail_source_row
        if source_row < 0 or source_row >= len(self._rows):
            return
        if source_row != self._detail_source_row:
            return
        self._refresh_detail_pane(source_row)

    @timed_action('selection')
    def _on_row_selected(self, selected, deselected):
        selection = self.table.selectionModel()
        indexes = selection.selectedIndexes() if selection is not None else []
        if not indexes:
            self._update_source_target_button()
            self._update_discard_button_states()
            self._clear_detail_pane()
            self._pending_cosmetics_row = -1
            self._pending_cosmetics_force = False
            self._last_cosmetics_source_row = -1
            if self._lower_panel_mode == "cosmetics":
                self._cosmetics_panel.clear()
            return

        # Selection ownership is exclusive between the two data panels.
        self.ref_table.clearSelection()
        proxy = self.table.model()
        current = self.table.currentIndex()
        proxy_row = current.row() if current.isValid() else indexes[0].row()
        src_idx = proxy.mapToSource(proxy.index(proxy_row, 0))
        source_row = src_idx.row()
        if source_row != self._detail_source_row:
            self._detail_source_row = source_row
            self._queue_detail_refresh(source_row)
        self._queue_cosmetics_refresh(source_row)
        self._update_source_target_button()
        self._update_discard_button_states()
        window=self.window()
        if hasattr(window,'update_selection_status'):window.update_selection_status()

    @timed_action('selection')
    def _on_ref_row_selected(self, selected, deselected):
        """Show the selected comparison row and clear datasheet selection."""
        selection = self.ref_table.selectionModel()
        selected_rows = selection.selectedRows(0) if selection is not None else []
        if not selected_rows:
            return

        # Selection ownership is exclusive between the two data panels.
        self.table.clearSelection()
        ref_proxy = self.ref_table.model()
        current = self.ref_table.currentIndex()
        selected_index = current if current.isValid() else selected_rows[0]
        src_idx = ref_proxy.mapToSource(ref_proxy.index(selected_index.row(), 0))
        source_row = src_idx.row()
        self._detail_source_row = source_row
        self._queue_detail_refresh(source_row)

    def _detail_flat_key_at_line(self, line_number: int) -> str:
        lines = self._detail_pane.toPlainText().splitlines()
        if not (0 <= line_number < len(lines)):
            return ""
        stack: list[tuple[int, str]] = []
        for number, text in enumerate(lines[:line_number + 1]):
            key, _value = self._rendered_key_and_value(text)
            if not key:
                continue
            indent = len(text) - len(text.lstrip(" ")) + (2 if text.lstrip().startswith("- ") else 0)
            while stack and stack[-1][0] >= indent:
                stack.pop()
            stack.append((indent, key))
            if number == line_number:
                break
        if not stack:
            return ""
        if len(stack) >= 2 and stack[0][1] == "stats":
            return f"stats.{stack[-1][1]}"
        return stack[0][1]

    def _assign_detail_key_target(self, row_idx: int, key: str, target_path: str,
                                  *, retarget: bool) -> None:
        if not (0 <= row_idx < len(self._rows)) or not key:
            return
        row = self._rows[row_idx]
        edited = row.get("_edited_keys") or {}
        if key in edited:
            self._model.set_edit_target(
                row_idx, key, target_path, allow_retarget_existing=retarget)
        else:
            original_source = str((row.get("_original_field_sources") or row.get("_field_sources") or {}).get(key) or "")
            if retarget or not original_source:
                self._model.set_preferred_target(row_idx, key, target_path)
        self._update_source_target_button()
        self._detail_render_cache.clear()
        self._queue_detail_refresh(row_idx)

    def _show_detail_source_target_menu(self, pos) -> None:
        menu = self._detail_pane.createStandardContextMenu()
        from .source_navigation import add_source_actions
        cursor=self._detail_pane.cursorForPosition(pos)
        hunk=self._detail_hunk_at_position(pos) or self._detail_line_hunks.get(cursor.blockNumber())
        add_source_actions(menu,hunk,self,cursor.block().text())
        self._detail_pane.add_fold_actions(menu,cursor.blockNumber())
        owner=getattr(self,'_yaml_source_owners',{}).get(cursor.blockNumber()) if self._side_panel_mode in ('spawnloc','research') else None
        if owner is None and 0<=self._detail_source_row<len(self._rows):
            row=self._rows[self._detail_source_row];section='armors' if self._side_panel_mode=='armor' else 'units'
            ident=str(row.get('armor' if section=='armors' else 'type',''))
            from .source_yaml import line_fields
            field=line_fields(self._detail_pane.toPlainText().splitlines()).get(cursor.blockNumber(),'')
            owner=(section,ident,field)
        if owner:
            from .field_source_menu import add_history
            add_history(menu,self,self._project_session,*owner,hunk)
        if self._side_panel_mode in ('armor','alienraces'):
            menu.exec(self._detail_pane.mapToGlobal(pos))
            return
        context=getattr(self,'_detail_entry_context',{}).get(cursor.blockNumber())
        key,value=self._rendered_key_and_value(cursor.block().text())
        race_id_line=(key in ('id','type') and context and value.split(' #',1)[0].strip().strip("\"'")==context[1])
        if self._side_panel_mode=='alienraces' and context and context[0]=='alienRaces' and race_id_line:
            from .definition_navigation import add_definition_action
            add_definition_action(menu,self.window(),'alienRaces',context[1],self._selected_language_lookup(context[1]))
        if self._side_panel_mode != "yaml" or not (0 <= self._detail_source_row < len(self._rows)):
            menu.exec(self._detail_pane.mapToGlobal(pos))
            return
        cursor = self._detail_pane.cursorForPosition(pos)
        key = self._detail_flat_key_at_line(cursor.blockNumber())
        if not key or key in {"type", "refNode"}:
            menu.exec(self._detail_pane.mapToGlobal(pos))
            return
        if self._ruleset_target_files():
            menu.addSeparator()
            row_idx = self._detail_source_row
            row = self._rows[row_idx]
            edited = row.get("_edited_keys") or {}
            original_source = str((row.get("_original_field_sources") or
                                   row.get("_field_sources") or {}).get(key) or "")
            unresolved = key in edited and not edited.get(key)
            insertable = (
                not original_source
                or key in (row.get("_engine_default_keys") or set())
                or key in (row.get("_compatibility_fallback_keys") or set())
                or key in (row.get("_inherited_keys") or set())
            )
            if unresolved or insertable:
                choose = menu.addAction(f"Choose source target for {key}…")
                choose.triggered.connect(
                    lambda _checked=False, r=row_idx, k=key:
                    self._open_source_target_picker_for_cells(
                        [(r, k)], retarget_all=False,
                        title=f"Choose source target for {k}"))
            if original_source:
                move = menu.addAction(f"Move {key} to another source…")
                move.triggered.connect(
                    lambda _checked=False, r=row_idx, k=key:
                    self._open_source_target_picker_for_cells(
                        [(r, k)], retarget_all=True,
                        title=f"Move {k} to another source"))
        menu.exec(self._detail_pane.mapToGlobal(pos))

    def _clear_detail_pane(self):
        from .original_panels import source_notice
        source_notice(self._detail_pane,'')
        self._detail_refresh_timer.stop()
        self._pending_detail_source_row = -1
        self._clear_detail_highlighter()
        self._detail_line_hunks = {}
        self._detail_entry_context={}
        self._detail_pane.setExtraSelections([])
        if getattr(self, "_side_panel_mode", "yaml") in {"alienraces", "spawnloc"}:
            self._detail_pane.setPlainText("Select a row to view AlienRaces memberships")
        else:
            self._detail_pane.setPlainText("Select a row to view original YAML source")
        self._set_source_legend("")
        for button in getattr(self, "_detail_mode_buttons", (self._panel_toggle_btn,)):
            button.setEnabled(True)
        self._detail_source_row = -1

    def _legend_source_for_path(self, path: str) -> LegendSource:
        """Return compact mod/file metadata for grouped provenance legends."""
        raw = str(path or "")
        try:
            src = Path(raw).resolve()
        except Exception:
            src = Path(raw)

        info=self._source_target_info_for_path(raw)
        if info is not None:
            loaded=info['loaded']
            return LegendSource(raw,src.name,str(getattr(loaded,'mod_id','') or ''),
                str(getattr(loaded,'mod_name','') or ''),int(getattr(loaded,'order',0) or 0))

        root = self._mod_root_for_source_path(src)
        if root is not None:
            for mod in self._mod_chain or []:
                try:
                    if Path(mod.root).resolve() == root.resolve():
                        return LegendSource(
                            path=raw,
                            file_name=src.name,
                            mod_id=str(getattr(mod, "id", "") or ""),
                            mod_name=str(getattr(mod, "name", "") or ""),
                            order=int(getattr(mod, "order", 0) or 0),
                        )
                except Exception:
                    continue
            return LegendSource(raw, src.name, root.name, root.name, 0)

        return LegendSource(raw, src.name, "", "Unknown mod", 0)

    def _clear_detail_highlighter(self) -> None:
        """Detach the active highlighter while retaining it for later reuse."""
        highlighter = getattr(self, "_detail_highlighter", None)
        if highlighter is not None:
            try:
                highlighter.setDocument(None)
            except Exception:
                pass
        self._detail_highlighter = None

    def _attach_detail_highlighter(self, highlighter) -> None:
        """Make one reused highlighter active before the document text changes."""
        active = getattr(self, "_detail_highlighter", None)
        if active is not highlighter:
            if active is not None:
                try:
                    active.setDocument(None)
                except Exception:
                    pass
            try:
                if highlighter.document() != self._detail_pane.document():
                    highlighter.setDocument(self._detail_pane.document())
            except Exception:
                highlighter.setDocument(self._detail_pane.document())
        self._detail_highlighter = highlighter

    def _rehighlight_detail(self) -> None:
        """Synchronously apply the active maps to the complete hidden document."""
        highlighter = getattr(self, "_detail_highlighter", None)
        if highlighter is not None:
            self._detail_pane._presentation_highlighter=highlighter
            highlighter.rehighlight()

    def _activate_yaml_detail_highlighter(
            self, *, inherited_keys: set[str] | None = None,
            key_color: QColor | None = None,
            key_colors: dict | None = None,
            key_line_colors: dict[int, QColor] | None = None,
            refnode_keys: set[str] | None = None,
            link_lines: set[int] | None = None) -> None:
        """Configure and attach the reused YAML highlighter before text replacement."""
        highlighter = self._yaml_detail_highlighter
        if highlighter is None:
            # QSyntaxHighlighter instances must not overlap on one document.
            self._clear_detail_highlighter()
            highlighter = _YamlHighlighter(
                self._detail_pane.document(),
                inherited_keys=inherited_keys,
                key_color=key_color,
                key_colors=key_colors,
                key_line_colors=key_line_colors,
                refnode_keys=refnode_keys,
                link_lines=link_lines,
            )
            self._yaml_detail_highlighter = highlighter
        else:
            highlighter.configure(
                inherited_keys=inherited_keys,
                key_color=key_color,
                key_colors=key_colors,
                key_line_colors=key_line_colors,
                refnode_keys=refnode_keys,
                link_lines=link_lines,
            )
            self._attach_detail_highlighter(highlighter)
        self._detail_highlighter = highlighter

    def _activate_alien_detail_highlighter(
            self, *, result_lines: set[int] | None = None,
            key_line_colors: dict[int, QColor] | None = None,
            link_lines: set[int] | None = None,
            span_formats: dict[int, tuple] | None = None,
            selected_unit_id: str = "") -> None:
        """Configure and attach the reused AlienRaces/Spawn locations highlighter."""
        highlighter = self._alien_detail_highlighter
        if highlighter is None:
            # QSyntaxHighlighter instances must not overlap on one document.
            self._clear_detail_highlighter()
            highlighter = _AlienRacesHighlighter(
                self._detail_pane.document(),
                result_lines=result_lines,
                key_line_colors=key_line_colors,
                link_lines=link_lines,
                span_formats=span_formats,
                selected_unit_id=selected_unit_id,
            )
            self._alien_detail_highlighter = highlighter
        else:
            highlighter.configure(
                result_lines=result_lines,
                key_line_colors=key_line_colors,
                link_lines=link_lines,
                span_formats=span_formats,
                selected_unit_id=selected_unit_id,
            )
            self._attach_detail_highlighter(highlighter)
        self._detail_highlighter = highlighter

    def _refresh_yaml_defaults(self):
        if hasattr(self,'_detail_render_cache'):self._detail_render_cache.clear()
        row=getattr(self,'_detail_source_row',-1)
        if row>=0:self._refresh_detail_pane(row)

    def _set_source_legend(self, html: str) -> None:
        """Show all source entries and let the legend consume vertical space."""
        html = str(html or "")
        if hasattr(self,"_default_legend"):self._default_legend.clear();self._default_legend.hide()
        self._source_legend.setText(html)
        from .text_panel_theme import refresh
        refresh(self)
        self._source_legend.setVisible(bool(html))
        if html:
            self._source_legend.adjustSize()
            self._source_legend.updateGeometry()
        parent = self._source_legend.parentWidget()
        if parent is not None:
            parent.updateGeometry()

    def _detail_cache_key(self, source_row: int, mode: str) -> tuple:
        language = ""
        if self._cosmetics_index is not None:
            language = str(getattr(self._cosmetics_index, "selected_language", "") or "")
        if mode == "yaml":
            # Unit mode is based on the complete supported key set, independent
            # of datasheet column visibility.
            from .yaml_defaults import enabled
            return (mode, source_row, "all_keys",enabled(self))
        return (mode, source_row, language)

    def _apply_cached_detail(self, cached: dict) -> None:
        # Configure and attach the correct reused highlighter before replacing
        # the text, then synchronously rehighlight while painting is disabled.
        self._detail_pane.setUpdatesEnabled(False)
        try:
            self._detail_line_hunks = dict(cached.get("line_hunks", {}))
            self._detail_entry_context=dict(cached.get("entry_context",{}))
            self._detail_span_hunks = dict(cached.get("span_hunks", {}))
            self._detail_span_formats = dict(cached.get("span_formats", {}))
            if cached.get("mode") in {"alienraces", "spawnloc"}:
                self._color_detail_rows(
                    list(cached.get("colored_lines", ())),
                    dict(cached.get("key_line_colors", {})),
                    set(cached.get("link_lines", ())),
                    dict(cached.get("span_formats", {})),
                    selected_unit_id=str(cached.get("selected_unit_id", "") or ""),
                    rehighlight=False,
                )
            else:
                self._detail_pane.setExtraSelections([])
                self._activate_yaml_detail_highlighter(
                    inherited_keys=set(),
                    key_colors=dict(cached.get("key_colors", {})),
                    key_line_colors=dict(cached.get("key_line_colors", {})),
                    refnode_keys=set(cached.get("refnode_keys", ())),
                    link_lines=set(cached.get("link_lines", ())),
                )
            self._detail_pane.setPlainText(cached.get("text", ""))
            self._rehighlight_detail()
            self._set_source_legend(str(cached.get("legend", "") or ""))
            from .yaml_defaults import show_status
            show_status(self._default_legend,cached.get("default_status",()))
            enabled = bool(cached.get("toggle_enabled", True))
            for button in getattr(
                    self, "_detail_mode_buttons", (self._panel_toggle_btn,)):
                button.setEnabled(enabled)
            self._update_panel_toggle_text()
        finally:
            self._detail_pane.setUpdatesEnabled(True)
            self._detail_pane.viewport().update()

    def _cache_detail_result(self, key: tuple, result: dict) -> None:
        self._detail_render_cache[key] = result
        self._detail_render_cache.move_to_end(key)
        while len(self._detail_render_cache) > 512:
            self._detail_render_cache.popitem(last=False)

    def _color_detail_rows(self, line_numbers: list[int],
                           key_line_colors: dict[int, QColor] | None = None,
                           link_lines: set[int] | None = None,
                           span_formats: dict[int, tuple] | None = None,
                           selected_unit_id: str = "",
                           *, rehighlight: bool = True) -> None:
        """Configure AlienRaces/Spawn locations formats, optionally applying them now."""
        self._detail_pane.setExtraSelections([])
        self._activate_alien_detail_highlighter(
            result_lines={int(line) for line in line_numbers},
            key_line_colors={
                int(line): QColor(color)
                for line, color in (key_line_colors or {}).items()
            },
            link_lines={int(line) for line in (link_lines or set())},
            span_formats={
                int(line): tuple(spans)
                for line, spans in (span_formats or {}).items()
            },
            selected_unit_id=selected_unit_id,
        )
        if rehighlight:
            self._rehighlight_detail()

    def _legend_max_mod_order(self) -> int:
        orders = [int(getattr(mod, "order", 0) or 0) for mod in (self._mod_chain or [])]
        return max(orders, default=0)

    def _detail_source_style(self, paths: list[str]) -> tuple[dict[str, QColor], str]:
        """Return position-based colours and deterministically ordered legend HTML."""
        seen: list[str] = []
        for path in paths:
            path = str(path or "")
            if path and path not in seen:
                seen.append(path)
        main_path = seen[0] if seen else ""
        sources = order_provenance_sources(
            [self._legend_source_for_path(path) for path in seen],
            main_path=main_path,
        )
        ordered_paths = [source.path for source in sources]
        path_colors = assign_provenance_qcolors(ordered_paths, main_path=main_path)
        return path_colors, grouped_legend_html(
            sources, path_colors, max_mod_order=self._legend_max_mod_order(),
            main_path=main_path,
        )

    @staticmethod
    def _rendered_key_and_value(text: str) -> tuple[str, str]:
        match = re.match(r"^\s*(?:-\s*)?([^:#][^:]*?)\s*:(.*)$", str(text or ""))
        if not match:
            return "", ""
        return match.group(1).strip(), match.group(2).strip()

    def _detail_hunk_at_position(self, pos) -> SourceHunk | None:
        cursor = self._detail_pane.cursorForPosition(pos)
        block = cursor.block()
        position = cursor.positionInBlock()
        for start, end, span_hunk in self._detail_span_hunks.get(block.blockNumber(), ()):
            if int(start) <= position < int(end):
                return span_hunk
        hunk = self._detail_line_hunks.get(block.blockNumber())
        if hunk is None:
            return None
        text = block.text()
        match = re.match(r"^(\s*-?\s*)([^:#][^:]*?)(\s*:)", text)
        if not match:
            return None
        if match.start(2) <= position <= match.end(2):
            return hunk
        return None

    def _detail_source_target_tooltip_at_position(self, pos) -> str:
        """Return per-key default/pending target metadata for Unit YAML."""
        if self._side_panel_mode != "yaml" or not (0 <= self._detail_source_row < len(self._rows)):
            return ""
        cursor = self._detail_pane.cursorForPosition(pos)
        block = cursor.block()
        text = block.text()
        match = re.match(r"^(\s*-?\s*)([^:#][^:]*?)(\s*:)", text)
        if not match or not (match.start(2) <= cursor.positionInBlock() <= match.end(2)):
            return ""
        key = self._detail_flat_key_at_line(block.blockNumber())
        if not key:
            return ""
        row = self._rows[self._detail_source_row]
        edited = row.get("_edited_keys") or {}
        if key in edited:
            target = str(edited.get(key) or "")
            if target:
                return f"Pending insertion/move\nTarget: {self._source_display_label(target)}"
            return "Pending insertion/move\nTarget source required"
        value = row.get(key, "")
        if key in (row.get("_compatibility_fallback_keys") or set()):
            return (
                "OXC compatibility fallback — omitted liveAlien resolves to the "
                "unit type because a matching item exists; not present in YAML")
        if key in (row.get("_engine_default_keys") or set()):
            if key == "liveAlien" and value == ENGINE_DEFAULT_NULL_DISPLAY:
                return (
                    "Engine default: YAML null (~) — no matching item exists; "
                    "not present in YAML")
            return "Engine default — not present in YAML"
        if key in (row.get("_inherited_keys") or set()):
            if key == "liveAlien" and value == "":
                return 'Inherited explicit empty string ("") — live-alien recovery disabled'
            if key == "liveAlien" and value == ENGINE_DEFAULT_NULL_DISPLAY:
                return "Inherited explicit YAML null (~)"
            return "Inherited from refNode — not explicit in this unit entry"
        source = str((row.get("_field_sources") or {}).get(key) or "")
        if key == "liveAlien" and source:
            if value == "":
                return (f'Explicit empty string ("") — live-alien recovery disabled\n'
                        f"Source: {self._source_display_label(source)}")
            if value == ENGINE_DEFAULT_NULL_DISPLAY:
                return (f"Explicit YAML null (~)\n"
                        f"Source: {self._source_display_label(source)}")
        preferred = str((row.get("_preferred_targets") or {}).get(key) or "")
        if preferred:
            return f"Preferred source target: {self._source_display_label(preferred)}"
        return ""

    @staticmethod
    def _yaml_provenance_line_sources(
            text: str, field_sources: Mapping
    ) -> dict[int, tuple[str, str, str, str]]:
        """Return line -> (source path, flat key path, leaf key, value text)."""
        normalized_sources = {
            str(key): str(value or "")
            for key, value in (field_sources or {}).items()
            if str(value or "")
        }
        line_sources: dict[int, tuple[str, str, str, str]] = {}
        stack: list[tuple[int, str]] = []
        key_re = re.compile(r'^(\s*)(?:-\s*)?([^:#][^:]*?)(\s*:)(.*)$')
        for line_number, line in enumerate(str(text or "").splitlines()):
            match = key_re.match(line)
            if not match:
                continue
            indent = len(match.group(1).expandtabs(2))
            key = match.group(2).strip()
            if not key:
                continue
            while stack and stack[-1][0] >= indent:
                stack.pop()
            path_parts = [part for _level, part in stack] + [key]
            flat_path = ".".join(path_parts)
            source_path = normalized_sources.get(flat_path, "")
            if not source_path:
                descendant_sources = {
                    source
                    for source_key, source in normalized_sources.items()
                    if source_key.startswith(flat_path + ".")
                }
                if len(descendant_sources) == 1:
                    source_path = next(iter(descendant_sources))
            if not source_path:
                for path_end in range(len(path_parts) - 1, 0, -1):
                    source_path = normalized_sources.get(".".join(path_parts[:path_end]), "")
                    if source_path:
                        break
            if not source_path:
                source_path = normalized_sources.get(key, "")
            if key != "type" and source_path:
                line_sources[line_number] = (source_path, flat_path, key, match.group(4).strip())
            if not match.group(4).strip():
                stack.append((indent, key))
        return line_sources

    @staticmethod
    def _yaml_provenance_line_colors(
            text: str, field_sources: Mapping, path_colors: dict[str, QColor]) -> dict[int, QColor]:
        """Map every sourced YAML key/header line to its legend colour."""
        if len(path_colors) <= 1:
            return {}
        return {
            line_number: path_colors[source_path]
            for line_number, (source_path, _flat_path, _key, _value)
            in UnitsView._yaml_provenance_line_sources(text, field_sources).items()
            if source_path in path_colors
        }

    def _queue_cosmetics_refresh(self, source_row: int, *, force: bool = False) -> None:
        self._pending_cosmetics_row = source_row
        self._pending_cosmetics_force = self._pending_cosmetics_force or force
        if self._lower_panel_mode != "cosmetics" or not self.isVisible():
            from ..performance import cache_event
            cache_event('visuals.deferred',reason='closed_or_inactive')
            return
        from time import perf_counter
        from ..performance import cache_event
        if getattr(self,'_cosmetics_requested_at',None) is not None:cache_event('visuals.replaced',reason='newer_request')
        self._cosmetics_requested_at=perf_counter()
        self._cosmetics_refresh_timer.start()

    def _flush_cosmetics_refresh(self) -> None:
        if not self.isVisible():
            return
        source_row = self._pending_cosmetics_row
        from time import perf_counter
        from ..performance import monitor
        requested=getattr(self,'_cosmetics_requested_at',None);self._cosmetics_requested_at=None
        log=monitor()
        if requested is not None and log and log.enabled:log.record('refresh_queue_wait',panel='visuals',duration_ms=round((perf_counter()-requested)*1000,3),**log.context(self))
        force = self._pending_cosmetics_force
        self._pending_cosmetics_force = False
        self._refresh_cosmetics_panel(source_row, force=force)

    @timed_action('visual_plan')
    def _refresh_cosmetics_panel(self, source_row: int, *, force: bool = False) -> None:
        if self._lower_panel_mode != "cosmetics":
            self._pending_cosmetics_row = source_row
            self._pending_cosmetics_force = self._pending_cosmetics_force or force
            return
        if source_row < 0 or source_row >= len(self._rows):
            self._cosmetics_panel.clear()
            self._last_cosmetics_source_row = -1
            return
        if not force and source_row == self._last_cosmetics_source_row:
            from ..performance import cache_event
            cache_event('visuals.skipped',reason='same_entry')
            return
        self._last_cosmetics_source_row = source_row
        session=getattr(self,'_project_session',None)
        if session:
            from ..model.domain_visuals import visual_index
            index=visual_index(session)
        else:index=self._cosmetics_index
        self._cosmetics_panel.set_unit(self._rows[source_row], index)

    def _project_visuals_changed(self):
        session=getattr(self,'_project_session',None)
        if session is None:return
        from ..model.domain_visuals import affects_visuals
        fields=getattr(session,'_changed_fields',None)
        if fields is not None and not any(affects_visuals(section,field) for section,_,field in fields):
            if self._lower_panel_mode=='cosmetics' and getattr(self._cosmetics_panel,'right_mode','')=='Details':self._cosmetics_panel.refresh_report_only()
            from ..performance import cache_event
            cache_event('visuals.retained',reason='nonvisual_edit');return
        affected=session._changed_definitions
        if affected is not None and not any(section in ('items','armors') for section,_ in affected):return
        self._cosmetics_panel.invalidate_resolution_cache()
        row=getattr(self,'_detail_source_row',-1)
        if row>=0:self._queue_cosmetics_refresh(row,force=True)

    def _clear_project_histories(self):
        session=getattr(self,'_project_session',None)
        if session:session.clear_histories()
        else:self._undo_stack.clear()

    def _refresh_cosmetics_from_current_selection(self) -> None:
        sel = self.table.selectionModel()
        if sel is None or not sel.selectedIndexes():
            self._cosmetics_panel.clear()
            self._last_cosmetics_source_row = -1
            return
        proxy = self.table.model()
        src_idx = proxy.mapToSource(proxy.index(sel.selectedIndexes()[0].row(), 0))
        self._queue_cosmetics_refresh(src_idx.row(), force=True)

    _ALIENRACE_RANKS = (
        "Commander", "Leader", "Engineer", "Medic",
        "Navigator", "Soldier", "Terrorist 1", "Terrorist 2",
        "Special Guest 1", "Heavy Trooper / Underwater Terrorist 1",
        "Assault Trooper / Underwater Terrorist 2",
        "Special Guest 2 / Non-Combatant 1", "Non-Combatant 2",
    )

    @classmethod
    def _alienrace_rank_label(cls, index: int) -> str:
        if 0 <= int(index) < len(cls._ALIENRACE_RANKS):
            return cls._ALIENRACE_RANKS[int(index)]
        return f"Member slot {int(index)}"

    @staticmethod
    def _alienrace_scalar_ids(value) -> list[str]:
        """Flatten likely unit ids from alienRaces member rows."""
        out: list[str] = []

        def add(text) -> None:
            ident = "" if text is None else str(text).strip()
            if ident and not ident.lstrip("+-").isdigit() and ident not in out:
                out.append(ident)

        def walk(item) -> None:
            if item is None:
                return
            if isinstance(item, Mapping):
                # membersRandom sometimes uses weighted mappings.  Unit ids are
                # usually keys, but scan string-ish values too for odd mods.
                for k, v in item.items():
                    add(k)
                    if not isinstance(v, (int, float, bool)):
                        walk(v)
                return
            if isinstance(item, (list, tuple, set)):
                for child in item:
                    walk(child)
                return
            add(item)

        walk(value)
        return out

    def _selected_language_lookup(self, key) -> str:
        idx = getattr(self, "_cosmetics_index", None)
        ident = "" if key is None else str(key).strip()
        if not idx or not ident:
            return ""
        locales = getattr(idx, "language_strings_by_locale", {}) or {}
        selected = getattr(idx, "selected_language", "") or "en-US"
        search = []
        for locale in (selected, "en-US", "en-GB"):
            if locale and locale in locales and locale not in search:
                search.append(locale)
        for locale in sorted(locales):
            if locale not in search:
                search.append(locale)
        for locale in search:
            raw = locales.get(locale, {}).get(ident)
            if raw:
                text = str(raw)
                for token, repl in (("{NEWLINE}", "\n"), ("{SMALLLINE}", "\n"), ("{ALT}", "\n"), ("{TAB}", "\t")):
                    text = text.replace(token, repl)
                return re.sub(r"\n{3,}", "\n\n", text.replace("\\n", "\n")).strip()
        fallback = getattr(idx, "language_strings", {}) or {}
        raw = fallback.get(ident, "")
        return str(raw).strip() if raw else ""

    def _alienrace_effective_entries(self) -> list[tuple[str, str, object, str]]:
        """Return latest effective alienRaces entries in load order.

        Values are (id, name, node, source_path).  If a child mod replaces the
        same alienRaces id, the later child entry is what the panel shows.
        """
        latest: dict[str, tuple[str, str, object, str, int]] = {}
        order: list[str] = []
        for lf in getattr(self, "_loaded_files", []) or []:
            doc = getattr(lf, "doc", None)
            if not isinstance(doc, Mapping):
                continue
            for node in doc.get("alienRaces") or []:
                if not isinstance(node, Mapping):
                    continue
                rid = str(node.get("id") or node.get("type") or node.get("name") or "").strip()
                if not rid:
                    continue
                if rid not in order:
                    order.append(rid)
                latest[rid] = (rid, self._selected_language_lookup(rid), node, str(getattr(lf, "path", "") or ""), int(getattr(lf, "order", 0) or 0))
        return [(rid, name, node, path) for rid in order if rid in latest for (rid, name, node, path, _ord) in (latest[rid],)]

    def _alienrace_matches_for_unit(self, unit_id: str) -> list[dict]:
        matches: list[dict] = []
        if not unit_id:
            return matches
        for rid, name, node, path in self._alienrace_effective_entries():
            rank_hits: dict[str, list[str]] = {}
            for members_key in ("members", "membersRandom"):
                rows = node.get(members_key) if isinstance(node, Mapping) else None
                if isinstance(rows, Mapping):
                    indexed_rows: list[tuple[int, object]] = []
                    for fallback_index, (raw_index, rank_row) in enumerate(rows.items()):
                        try:
                            rank_index = int(raw_index)
                        except (TypeError, ValueError):
                            rank_index = fallback_index
                        indexed_rows.append((rank_index, rank_row))
                elif isinstance(rows, (list, tuple)):
                    indexed_rows = list(enumerate(rows))
                else:
                    indexed_rows = []
                for idx, rank_row in indexed_rows:
                    ids = self._alienrace_scalar_ids(rank_row)
                    if unit_id in ids:
                        rank = self._alienrace_rank_label(idx)
                        rank_hits.setdefault(rank, [])
                        for ident in ids:
                            if ident == unit_id and ident not in rank_hits[rank]:
                                rank_hits[rank].append(ident)
            if rank_hits:
                matches.append({"id": rid, "name": name, "node": node, "path": path, "ranks": rank_hits})
        return matches

    def _effective_ruleset_entries_with_sources(
            self, section: str,
            identity_keys: tuple[str, ...],
    ) -> list[tuple[str, dict, str, dict[str, str]]]:
        """Shallow-merge entries while retaining each effective field source."""
        effective: dict[str, tuple[dict, str, dict[str, str]]] = {}
        order: list[str] = []
        for loaded in getattr(self, "_loaded_files", []) or []:
            doc = getattr(loaded, "doc", None)
            if not isinstance(doc, Mapping):
                continue
            raw_entries = doc.get(section) or []
            if isinstance(raw_entries, Mapping):
                entries = list(raw_entries.items())
            elif isinstance(raw_entries, (list, tuple)):
                entries = [("", node) for node in raw_entries]
            else:
                continue
            source_path = str(getattr(loaded, "path", "") or "")
            for mapping_id, node in entries:
                if not isinstance(node, Mapping):
                    continue
                delete_id = str(node.get("delete") or "").strip()
                if delete_id:
                    effective.pop(delete_id, None)
                    continue
                ident = ""
                for key in identity_keys:
                    ident = str(node.get(key) or "").strip()
                    if ident:
                        break
                if not ident:
                    ident = str(mapping_id or "").strip()
                if not ident:
                    continue
                if ident not in order:
                    order.append(ident)
                previous_node, previous_path, previous_sources = effective.get(
                    ident, ({}, "", {})
                )
                merged = dict(previous_node)
                merged.update(dict(node))
                field_sources = dict(previous_sources)
                for key in node.keys():
                    field_sources[str(key)] = source_path
                effective[ident] = (merged, source_path or previous_path, field_sources)
        return [
            (ident, effective[ident][0], effective[ident][1], effective[ident][2])
            for ident in order if ident in effective
        ]

    def _effective_spawn_item_entries(self) -> list[dict]:
        if self._spawn_item_entries_cache is not None:
            return list(self._spawn_item_entries_cache)
        out: list[dict] = []
        for item_id, node, path, sources in self._effective_ruleset_entries_with_sources(
                "items", ("type", "id", "name")):
            spawned = self._alienrace_scalar_ids(node.get("spawnUnit"))
            if not spawned:
                continue
            out.append({
                "id": item_id,
                "name": self._selected_language_lookup(item_id),
                "spawned": spawned,
                "path": sources.get("spawnUnit") or path,
                "node": node,
            })
        self._spawn_item_entries_cache = out
        return list(out)

    def _ensure_item_spawn_source_index(self) -> dict[str, list[dict]]:
        if self._item_spawn_source_index is not None:
            return self._item_spawn_source_index
        reverse: dict[str, list[dict]] = {}
        for entry in self._effective_spawn_item_entries():
            for spawned_unit in entry["spawned"]:
                reverse.setdefault(spawned_unit, []).append(entry)
        self._item_spawn_source_index = reverse
        return reverse

    def _ensure_unit_spawn_source_index(self) -> dict[str, list[dict]]:
        if self._unit_spawn_source_index is not None:
            return self._unit_spawn_source_index
        reverse: dict[str, list[dict]] = {}
        for source_id, node, path, sources in self._effective_ruleset_entries_with_sources(
                "units", ("type", "id", "name")):
            spawn_path = sources.get("spawnUnit") or path
            for spawned_unit in self._alienrace_scalar_ids(node.get("spawnUnit")):
                reverse.setdefault(spawned_unit, []).append({
                    "id": source_id,
                    "name": self._selected_language_lookup(source_id),
                    "spawnUnit": spawned_unit,
                    "path": spawn_path,
                })
        self._unit_spawn_source_index = reverse
        return reverse

    def _unit_spawn_sources_for_unit(self, unit_id: str) -> list[dict]:
        if not unit_id:
            return []
        return list(self._ensure_unit_spawn_source_index().get(unit_id, ()))

    @staticmethod
    def _civilian_type_quantities(value) -> list[tuple[str, object | None]]:
        """Normalize civilian type declarations without treating counts as IDs.

        Supported forms include ``{TYPE: count}``, a list of such mappings,
        scalar TYPE values, and object-style mappings such as
        ``{type: TYPE, count: 4}``.  This intentionally accepts more than the
        canonical schema because large OXCE mods use several equivalent YAML
        shapes.
        """
        out: list[tuple[str, object | None]] = []
        seen: set[tuple[str, str]] = set()

        def add(unit, quantity=None) -> None:
            ident = "" if unit is None else str(unit).strip()
            if not ident or ident.lstrip("+-").isdigit():
                return
            key = (ident, repr(quantity))
            if key not in seen:
                seen.add(key)
                out.append((ident, quantity))

        def walk(item) -> None:
            if item is None or isinstance(item, bool):
                return
            if isinstance(item, Mapping):
                type_key = next(
                    (key for key in ("type", "unit", "id")
                     if str(item.get(key) or "").strip()),
                    None,
                )
                if type_key is not None:
                    quantity = next(
                        (item.get(key) for key in
                         ("count", "qty", "quantity", "max", "maximum", "number")
                         if key in item),
                        None,
                    )
                    add(item.get(type_key), quantity)
                    return
                for key, raw_quantity in item.items():
                    if isinstance(raw_quantity, Mapping):
                        quantity = next(
                            (raw_quantity.get(qkey) for qkey in
                             ("count", "qty", "quantity", "max", "maximum", "number")
                             if qkey in raw_quantity),
                            raw_quantity,
                        )
                    else:
                        quantity = raw_quantity
                    add(key, quantity)
                return
            if isinstance(item, (list, tuple, set)):
                for child in item:
                    walk(child)
                return
            if isinstance(item, (int, float)):
                return
            add(item, None)

        walk(value)
        return out

    @staticmethod
    def _civilian_quantity_text(value) -> str:
        if value is None or value == "":
            return ""
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)

    def _effective_terrain_civilian_entries(self) -> list[dict]:
        """Return effective terrain civilian types with field provenance."""
        entries: list[dict] = []
        for terrain_id, node, path, sources in self._effective_ruleset_entries_with_sources(
                "terrains", ("name", "type", "id")):
            identity_path = (
                sources.get("name") or sources.get("type")
                or sources.get("id") or path
            )
            # OXCE rulesets in the wild use both the requested ``civilians``
            # spelling and the canonical ``civilianTypes`` terrain field.
            for field in ("civilians", "civilianTypes"):
                field_path = sources.get(field) or path
                for unit_id, quantity in self._civilian_type_quantities(
                        node.get(field)):
                    entries.append({
                        "terrain": terrain_id,
                        "unit": unit_id,
                        "quantity": quantity,
                        "field": field,
                        "path": field_path,
                        "terrain_path": identity_path,
                    })
        return entries

    def _ensure_terrain_civilian_source_index(self) -> dict[str, list[dict]]:
        if self._terrain_civilian_source_index is not None:
            return self._terrain_civilian_source_index
        reverse: dict[str, list[dict]] = {}
        for entry in self._effective_terrain_civilian_entries():
            reverse.setdefault(entry["unit"], []).append(entry)
        self._terrain_civilian_source_index = reverse
        return reverse

    def _terrain_civilian_sources_for_unit(self, unit_id: str) -> list[dict]:
        if not unit_id:
            return []
        return list(self._ensure_terrain_civilian_source_index().get(unit_id, ()))

    def _ensure_deployment_civilian_source_index(self) -> dict[str, list[dict]]:
        """Build civilian sources from alienDeployments.

        ``civiliansByType`` directly names civilian types and maxima.
        ``civilians`` is a shared maximum; it applies to the civilian types of
        the deployment's referenced terrain(s), so those links are resolved via
        ``terrains[].civilians``.
        """
        if self._deployment_civilian_source_index is not None:
            return self._deployment_civilian_source_index

        terrain_units: dict[str, list[str]] = {}
        for entry in self._effective_terrain_civilian_entries():
            terrain_units.setdefault(entry["terrain"], [])
            if entry["unit"] not in terrain_units[entry["terrain"]]:
                terrain_units[entry["terrain"]].append(entry["unit"])

        grouped: dict[tuple[str, str, str, str, str], dict] = {}
        order: list[tuple[str, str, str, str, str]] = []

        def record(*, deployment_id: str, deployment_name: str,
                   unit_id: str, field: str, quantity,
                   field_path: str, identity_path: str,
                   terrain_id: str = "") -> None:
            if not unit_id:
                return
            quantity_text = self._civilian_quantity_text(quantity)
            key = (deployment_id, unit_id, field, quantity_text, field_path)
            if key not in grouped:
                grouped[key] = {
                    "id": deployment_id,
                    "name": deployment_name,
                    "unit": unit_id,
                    "field": field,
                    "quantity": quantity,
                    "path": field_path,
                    "identity_path": identity_path,
                    "terrains": [],
                }
                order.append(key)
            if terrain_id and terrain_id not in grouped[key]["terrains"]:
                grouped[key]["terrains"].append(terrain_id)

        for deployment_id, node, path, sources in self._effective_ruleset_entries_with_sources(
                "alienDeployments", ("type", "id", "name")):
            deployment_name = self._selected_language_lookup(deployment_id)
            identity_path = (
                sources.get("type") or sources.get("id")
                or sources.get("name") or path
            )

            by_type_path = sources.get("civiliansByType") or path
            for unit_id, quantity in self._civilian_type_quantities(
                    node.get("civiliansByType")):
                record(
                    deployment_id=deployment_id,
                    deployment_name=deployment_name,
                    unit_id=unit_id,
                    field="civiliansByType",
                    quantity=quantity,
                    field_path=by_type_path,
                    identity_path=identity_path,
                )

            raw_civilians = node.get("civilians")
            civilians_path = sources.get("civilians") or path
            explicit_civilians = self._civilian_type_quantities(raw_civilians)
            if explicit_civilians:
                for unit_id, quantity in explicit_civilians:
                    record(
                        deployment_id=deployment_id,
                        deployment_name=deployment_name,
                        unit_id=unit_id,
                        field="civilians",
                        quantity=quantity,
                        field_path=civilians_path,
                        identity_path=identity_path,
                    )
            elif isinstance(raw_civilians, (int, float)) and not isinstance(raw_civilians, bool):
                if raw_civilians > 0:
                    terrain_ids = self._alienrace_scalar_ids(node.get("terrains"))
                    if not terrain_ids:
                        terrain_ids = self._alienrace_scalar_ids(node.get("terrain"))
                    for terrain_id in terrain_ids:
                        for unit_id in terrain_units.get(terrain_id, ()):
                            record(
                                deployment_id=deployment_id,
                                deployment_name=deployment_name,
                                unit_id=unit_id,
                                field="civilians",
                                quantity=raw_civilians,
                                field_path=civilians_path,
                                identity_path=identity_path,
                                terrain_id=terrain_id,
                            )

        reverse: dict[str, list[dict]] = {}
        for key in order:
            entry = grouped[key]
            reverse.setdefault(entry["unit"], []).append(entry)
        self._deployment_civilian_source_index = reverse
        return reverse

    def _deployment_civilian_sources_for_unit(self, unit_id: str) -> list[dict]:
        if not unit_id:
            return []
        return list(self._ensure_deployment_civilian_source_index().get(unit_id, ()))

    def _ensure_deployment_custom_unit_source_index(self) -> dict[str, list[dict]]:
        """Build unit -> alienDeployment links from nested customUnitType keys."""
        if self._deployment_custom_unit_source_index is not None:
            return self._deployment_custom_unit_source_index

        reverse: dict[str, list[dict]] = {}
        seen: set[tuple[str, str]] = set()
        for deployment_id, node, path, sources in self._effective_ruleset_entries_with_sources(
                "alienDeployments", ("type", "id", "name")):
            deployment_name = self._selected_language_lookup(deployment_id)
            identity_path = (
                sources.get("type") or sources.get("id")
                or sources.get("name") or path
            )
            visited: set[int] = set()

            def walk(value, root_key: str = "") -> None:
                if isinstance(value, Mapping):
                    marker = id(value)
                    if marker in visited:
                        return
                    visited.add(marker)
                    for raw_key, child in value.items():
                        key = str(raw_key or "")
                        child_root = root_key or key
                        if key == "customUnitType":
                            field_path = sources.get(child_root) or path
                            for unit_id in self._alienrace_scalar_ids(child):
                                dedupe_key = (deployment_id, unit_id)
                                if dedupe_key in seen:
                                    continue
                                seen.add(dedupe_key)
                                reverse.setdefault(unit_id, []).append({
                                    "id": deployment_id,
                                    "name": deployment_name,
                                    "unit": unit_id,
                                    "field": "customUnitType",
                                    "path": field_path,
                                    "identity_path": identity_path,
                                })
                        else:
                            walk(child, child_root)
                    return
                if isinstance(value, (list, tuple, set)):
                    marker = id(value)
                    if marker in visited:
                        return
                    visited.add(marker)
                    for child in value:
                        walk(child, root_key)

            walk(node)

        self._deployment_custom_unit_source_index = reverse
        return reverse

    def _deployment_custom_unit_sources_for_unit(self, unit_id: str) -> list[dict]:
        if not unit_id:
            return []
        return list(self._ensure_deployment_custom_unit_source_index().get(unit_id, ()))

    def _ensure_spawn_location_index(self) -> dict[str, list[dict]]:
        """Build unit -> terrain/map-block/item spawn chains once per project."""
        if self._spawn_location_index is not None:
            return self._spawn_location_index

        item_entries = {entry["id"]: entry for entry in self._effective_spawn_item_entries()}
        reverse: dict[str, list[dict]] = {}
        seen_locations: set[tuple[str, str, str, str]] = set()

        for terrain_name, terrain_node, terrain_path, sources in                 self._effective_ruleset_entries_with_sources(
                    "terrains", ("name", "type", "id")):
            raw_blocks = terrain_node.get("mapBlocks")
            block_path = sources.get("mapBlocks") or terrain_path
            if isinstance(raw_blocks, Mapping):
                block_entries = list(raw_blocks.items())
            elif isinstance(raw_blocks, (list, tuple)):
                block_entries = [("", block) for block in raw_blocks]
            else:
                block_entries = []

            for mapping_name, block_node in block_entries:
                if not isinstance(block_node, Mapping):
                    continue
                block_name = str(block_node.get("name") or mapping_name or "").strip()
                if not block_name:
                    continue
                block_items = self._alienrace_scalar_ids(block_node.get("items"))
                by_unit: dict[str, list[dict]] = {}
                for item_id in block_items:
                    item_entry = item_entries.get(item_id)
                    if not item_entry:
                        continue
                    for spawned_unit in item_entry["spawned"]:
                        dedupe_key = (terrain_name, block_name, item_id, spawned_unit)
                        if dedupe_key in seen_locations:
                            continue
                        seen_locations.add(dedupe_key)
                        by_unit.setdefault(spawned_unit, []).append({
                            "item": item_id,
                            "unit": spawned_unit,
                            "item_path": item_entry["path"],
                        })
                for spawned_unit, chains in by_unit.items():
                    reverse.setdefault(spawned_unit, []).append({
                        "name": block_name,
                        "terrain": terrain_name,
                        "path": block_path,
                        "terrain_path": (
                            sources.get("name") or sources.get("type")
                            or sources.get("id") or terrain_path
                        ),
                        "chains": chains,
                    })

        self._spawn_location_index = reverse
        return reverse

    def _spawn_location_chains_for_unit(self, unit_id: str) -> list[dict]:
        if not unit_id:
            return []
        return list(self._ensure_spawn_location_index().get(unit_id, ()))

    def _direct_item_spawn_sources_for_unit(
            self, unit_id: str, terrain_locations: list[dict]) -> list[dict]:
        """Return item spawners not already represented by terrain placement."""
        terrain_items = {
            str(chain.get("item") or "")
            for location in terrain_locations
            for chain in location.get("chains", ())
        }
        return [
            entry for entry in self._ensure_item_spawn_source_index().get(unit_id, ())
            if entry["id"] not in terrain_items
        ]

    def _ensure_spawner_item_unit_usage_index(self) -> dict[str, list[dict]]:
        """Return item id -> effective units that equip/use that item.

        This reverse index powers the AlienRaces ``units:`` rows beneath item
        spawn sources.  Weapon-set references are expanded through the already
        built cosmetics index, while each unit keeps the provenance of the
        field that introduced the item.
        """
        if self._spawner_item_unit_usage_index is not None:
            return self._spawner_item_unit_usage_index

        reverse: dict[str, list[dict]] = {}
        source_fields = (
            "meleeWeapon",
            "builtInWeapons", "builtinWeapons", "builtinweapons",
            "builtInWeaponSets", "weightedBuiltInWeaponSets",
        )
        for row in self._rows:
            unit_id = str(row.get("type") or "").strip()
            if not unit_id:
                continue
            field_sources = row.get("_field_sources", {})
            if not isinstance(field_sources, Mapping):
                field_sources = {}
            default_path = str(row.get("_source_path") or "")
            unit_name = self._selected_language_lookup(unit_id)
            seen_items: set[str] = set()
            for field_name in source_fields:
                parsed = self._parse_ruleset_cell_value(row.get(field_name))
                for item_id in self._collect_weapon_item_ids_from_value(parsed):
                    item_id = str(item_id or "").strip()
                    if not item_id or item_id in seen_items:
                        continue
                    seen_items.add(item_id)
                    reverse.setdefault(item_id, []).append({
                        "id": unit_id,
                        "name": unit_name,
                        "path": str(field_sources.get(field_name) or default_path),
                    })

        self._spawner_item_unit_usage_index = reverse
        return reverse

    def _spawner_item_units(self, item_id: str) -> list[dict]:
        item_id = str(item_id or "").strip()
        if not item_id:
            return []
        return list(self._ensure_spawner_item_unit_usage_index().get(item_id, ()))

    @timed_action('relationship_panel')
    def _refresh_alienraces_pane(self,source_row):
        from .original_panels import show_units_source
        show_units_source(self,source_row,getattr(self,'_side_panel_mode','alienraces'))

    @staticmethod
    def _yaml_display_inline_comment(token, source_line: int | None = None) -> str:
        """Return only a comment physically on the owning key/value source row.

        ruamel can attach later standalone/header comments to the preceding key's
        end-comment slot.  Their token line differs from the key line (and their
        token text commonly begins with a newline).  The Unit YAML Panel must not
        display those comments, so require both an inline-shaped token and, when
        available, an exact source-line match.
        """
        raw = str(getattr(token, "value", "") or "")
        if not raw or not raw.startswith("#"):
            return ""
        if source_line is not None:
            token_line = getattr(getattr(token, "start_mark", None), "line", None)
            if token_line is None or int(token_line) != int(source_line):
                return ""
        first = raw.splitlines()[0].strip() if raw.splitlines() else ""
        return first if first.startswith("#") else ""

    def _yaml_display_comment_owner(self, row: dict, flat_key: str):
        owners = row.get("_field_source_nodes") or {}
        if flat_key == "stats":
            for stat_key in ("tu", "stamina", "health", "bravery", "reactions",
                             "firing", "throwing", "strength", "psiStrength",
                             "psiSkill", "melee", "mana"):
                owner = owners.get(f"stats.{stat_key}")
                if owner is not None:
                    return owner
        owner = owners.get(flat_key)
        if owner is not None:
            return owner
        node = row.get("_ref")
        if isinstance(node, Mapping):
            if flat_key == "stats" and isinstance(node.get("stats"), Mapping):
                return node
            if flat_key.startswith("stats."):
                stat_key = flat_key.split(".", 1)[1]
                if isinstance(node.get("stats"), Mapping) and stat_key in node.get("stats", {}):
                    return node
            elif flat_key in node:
                return node
        template = row.get("_ref_template")
        if isinstance(template, Mapping):
            if flat_key == "stats" and isinstance(template.get("stats"), Mapping):
                return template
            if flat_key.startswith("stats."):
                stat_key = flat_key.split(".", 1)[1]
                if (isinstance(template.get("stats"), Mapping)
                        and stat_key in template.get("stats", {})):
                    return template
            elif flat_key in template:
                return template
        return None

    def _unit_yaml_field_hunk(self,row,flat_key,path=''):
        inherited=row.get('_inherited_field_origins',{}).get(flat_key)
        if inherited and flat_key in (row.get('_inherited_keys') or set()):
            from .source_yaml import FieldSource,physical
            located=physical(FieldSource(inherited[0],inherited[1]),flat_key)
            if located and located[1] is not None:return SourceHunk(inherited[0],located[1],located[1])
        """Resolve against cached physical owners, including inline maps/aliases.

        Units has its own source-aware row model. It is deliberately not part
        of the domain RulesProject records used by Items/Soldiers/Armor.
        """
        owner=self._yaml_display_comment_owner(row,flat_key)
        if owner is None:return None
        if not path:
            path=(row.get('_field_sources') or {}).get(flat_key,'')
        if not path:
            for source_path,source_node in (row.get('_all_source_layers') or ()):
                candidate=source_node;seen=set()
                while isinstance(candidate,Mapping) and id(candidate) not in seen:
                    if candidate is owner:
                        path=source_path;break
                    seen.add(id(candidate));candidate=candidate.get('refNode')
                if path:break
        if not path:path=row.get('_source_path','')
        node=owner;line=None
        try:
            for key in flat_key.split('.'):
                if not isinstance(node,Mapping) or key not in node:return None
                line=int(node.lc.key(key)[0]);node=node[key]
        except (AttributeError,TypeError,KeyError):return None
        return SourceHunk(str(path),line,line) if path and line is not None else None

    def _yaml_display_inline_comment_for_key(self, row: dict, flat_key: str) -> str:
        owner = self._yaml_display_comment_owner(row, flat_key)
        if owner is None:
            return ""
        yaml_key = flat_key
        container = owner
        if flat_key.startswith("stats."):
            yaml_key = flat_key.split(".", 1)[1]
            try:
                container = owner.get("stats")
            except Exception:
                container = None
        ca = getattr(container, "ca", None)
        item = (getattr(ca, "items", {}) or {}).get(yaml_key) if ca is not None else None
        token = item[2] if item and len(item) > 2 else None
        source_line = None
        lc = getattr(container, "lc", None)
        if lc is not None:
            try:
                source_line = int(lc.key(yaml_key)[0])
            except Exception:
                source_line = None
        return self._yaml_display_inline_comment(token, source_line)

    def _inject_yaml_display_comments(self, text: str, row: dict) -> str:
        """Restore same-line source comments to synthesized Unit YAML only."""
        raw_lines = str(text or "").splitlines()
        if not raw_lines:
            return str(text or "")
        # Remove standalone YAML comments from the synthesized panel. Preserve
        # hash-prefixed text inside literal/folded block scalars because those
        # lines are data, not YAML comments.
        lines: list[str] = []
        block_scalar_indent: int | None = None
        block_scalar_re = re.compile(r"^(\s*)(?:-\s*)?[^:#][^:]*?:\s*[|>]([+-]?\d*)?\s*(?:#.*)?$")
        for raw_line in raw_lines:
            stripped = raw_line.lstrip()
            indent = len(raw_line) - len(stripped)
            if block_scalar_indent is not None:
                if stripped and indent <= block_scalar_indent:
                    block_scalar_indent = None
                else:
                    lines.append(raw_line)
                    continue
            scalar_match = block_scalar_re.match(raw_line)
            if scalar_match:
                block_scalar_indent = len(scalar_match.group(1).expandtabs(2))
                lines.append(raw_line)
                continue
            if stripped.startswith("#"):
                continue
            lines.append(raw_line)
        key_re = re.compile(r"^(\s*)(?:-\s*)?([^:#][^:]*?)\s*:(.*)$")
        stack: list[tuple[int, str]] = []
        for i, line in enumerate(lines):
            match = key_re.match(line)
            if not match:
                continue
            indent = len(match.group(1).expandtabs(2))
            key = match.group(2).strip()
            while stack and stack[-1][0] >= indent:
                stack.pop()
            parts = [part for _level, part in stack] + [key]
            flat_key = ".".join(parts)
            if not match.group(3).strip():
                stack.append((indent, key))
            inline = self._yaml_display_inline_comment_for_key(row, flat_key)
            if inline:
                # Avoid duplicating an inline comment already retained by raw
                # ruamel serialization of complex fields.
                existing = line.split("#", 1)[1].strip() if "#" in line else ""
                wanted = inline.lstrip("#").strip()
                if not existing or existing != wanted:
                    lines[i] = line.rstrip() + "  " + inline
        suffix = "\n" if str(text or "").endswith("\n") else ""
        return "\n".join(lines) + suffix

    def _refresh_armor_yaml(self, source_row):
        from .source_yaml import domain_yaml
        session=getattr(self,'_project_session',None)
        ident=str(self._rows[source_row].get('armor') or '')
        if session is None or ident not in session.known_ids('armors'):
            self._detail_pane.setPlainText('No linked armor definition loaded.')
            self._detail_line_hunks={};self._detail_entry_context={};self._set_source_legend('')
            return
        from .yaml_defaults import enabled,show_status
        text,fields,hunks=domain_yaml(session,'armors',ident,show_defaults=enabled(self))
        _,origins=session.effective('armors',ident)
        from ..model.engine_defaults import resolve,DEFAULT_COLOR,COMPATIBILITY_COLOR,UNRESOLVED_COLOR
        paths=list(dict.fromkeys(r.path for r in origins.values()))
        colors,legend=self._detail_source_style(paths)
        line_colors={n:colors[h[0]] for n,h in hunks.items() if h[0] in colors}
        self._detail_line_hunks={n:SourceHunk(*h) for n,h in hunks.items()}
        self._detail_entry_context={n:('armors',ident) for n in fields}
        semantic_kinds=set()
        for number,field in fields.items():
            if number not in hunks:
                _,kind=resolve(session,'armors',ident,field)
                semantic_kinds.add(kind)
                if kind in ('engine_default','compatibility','unresolved','required'):
                    line_colors[number]=DEFAULT_COLOR if kind=='engine_default' else COMPATIBILITY_COLOR if kind=='compatibility' else UNRESOLVED_COLOR
        self._activate_yaml_detail_highlighter(key_line_colors=line_colors,link_lines=set(hunks))
        self._yaml_source_owners={n:('armors',ident,fields.get(n,'')) for n in fields}
        self._detail_pane.setPlainText(text);self._detail_pane.set_selected_id(ident);self._rehighlight_detail();self._set_source_legend(legend);show_status(self._default_legend,semantic_kinds)

    @timed_action('yaml_panel')
    def _refresh_detail_pane(self, source_row: int):
        if source_row < 0 or source_row >= len(self._rows):
            self._clear_detail_pane()
            return

        row      = self._rows[source_row]
        node     = row.get("_ref")
        template = row.get("_ref_template")

        if not node:
            self._clear_detail_pane()
            return

        if getattr(self, "_side_panel_mode", "yaml") in {"armor","alienraces"}:
            self._refresh_armor_yaml(source_row)
            return
        if getattr(self, "_side_panel_mode", "yaml") == "spawnloc":
            self._refresh_alienraces_pane(source_row)
            return

        cache_key = self._detail_cache_key(source_row, "yaml")
        cached = self._detail_render_cache.get(cache_key)
        if cached is not None:
            self._detail_render_cache.move_to_end(cache_key)
            self._apply_cached_detail(cached)
            return

        from ruamel.yaml.comments import CommentedMap as _CM
        from ..model.units_mapper import _yaml_str_to_value, YAML_FIELDS as _YAML_FIELDS
        from ..model.schema import UNIT_COLUMNS as _UNIT_COLUMNS


        # ── Determine which keys to show ──────────────────────────────────────
        # Unit mode is the former Show all keys view. Datasheet visibility only
        # affects the table, never the YAML key set.
        show_keys: set[str] = set(row.get("_field_sources", {}).keys())
        for col in self._columns:
            if not col.key.startswith("_") and col.key != "_row_num":
                show_keys.add(col.key)

        # ── Build set of refNode-inherited YAML keys (semantic colour) ──────
        inherited_flat: set[str] = row.get("_inherited_keys", set())
        refnode_yaml_keys: set[str] = set()
        if template is not None and inherited_flat:
            for fk in inherited_flat:
                yaml_key = fk.split(".")[-1] if "." in fk else fk
                refnode_yaml_keys.add(yaml_key)

        # ── Synthesize merged YAML from flat row ──────────────────────────────
        synth = _CM()

        if row.get("type"):
            synth["type"] = row["type"]

        # ── refNode: show the template's type string if present ───────────────
        if template is not None:
            template_type = template.get("type", "") if isinstance(template, dict) else ""
            synth["refNode"] = template_type if template_type else "?"

        stats_block = _CM()
        for sk in ("tu", "stamina", "health", "bravery", "reactions",
                   "firing", "throwing", "strength", "psiStrength", "psiSkill", "melee", "mana"):
            fk = f"stats.{sk}"
            if fk in show_keys and row.get(fk) is not None:
                try:
                    stats_block[sk] = int(row[fk])
                except (ValueError, TypeError):
                    stats_block[sk] = row[fk]
        if stats_block:
            synth["stats"] = stats_block

        for col in _UNIT_COLUMNS:
            k = col.key
            if k.startswith("stats.") or k.startswith("_comment.") or k == "type":
                continue
            if k not in show_keys:
                continue
            val = row.get(k)
            explicit_empty_live_alien = (
                k == "liveAlien" and val == "" and (
                    k in (row.get("_field_sources") or {})
                    or k in (row.get("_edited_keys") or {})
                )
            )
            if val is None or (val == "" and not explicit_empty_live_alien):
                continue
            if k in _YAML_FIELDS:
                try:
                    synth[k] = _yaml_str_to_value(str(val))
                except Exception:
                    synth[k] = val
            elif col.typ is bool:
                synth[k] = val
            elif col.typ is int:
                try:
                    synth[k] = int(val)
                except (ValueError, TypeError):
                    synth[k] = val
            elif k == "liveAlien" and val == ENGINE_DEFAULT_NULL_DISPLAY:
                synth[k] = None
            else:
                synth[k] = val

        # ── Attach inline comments to synth via ruamel comment API ───────────
        from ..model.units_mapper import _set_inline_comment as _sic, _COMMENT_TARGET as _CT
        for ck, yaml_target in _CT.items():
            comment_text = row.get(ck, "")
            if comment_text and yaml_target in synth:
                _sic(synth, yaml_target, comment_text)

        from .source_yaml import render_yaml, FieldSource
        sources={}
        owners=row.get('_field_source_nodes',{})
        for field,path in row.get('_field_sources',{}).items():
            owner=owners.get(field) or row.get('_all_source_nodes',{}).get(path) or node
            sources[field]=FieldSource(str(path),owner)
        for field in inherited_flat:
            hunk=self._unit_yaml_field_hunk(row,field)
            if hunk:sources[field]=FieldSource(hunk.path,(row.get('_inherited_field_origins',{}).get(field) or ('',template or node))[1])
        primary=str(row.get('_source_path') or '')
        for field in ('type','refNode'):
            if field in synth:sources.setdefault(field,FieldSource(primary,node))
        schema_roots={c.key.split('.')[0] for c in _UNIT_COLUMNS if not c.key.startswith('_')}
        def add_physical_fields(owner,path,seen=None):
            seen=set(seen or ())
            if not isinstance(owner,dict) or id(owner) in seen:return
            seen.add(id(owner))
            parent=owner.get('refNode')
            if isinstance(parent,dict):add_physical_fields(parent,path,seen)
            for field,value in owner.items():
                if field=='refNode':continue
                if field not in schema_roots or field not in synth:
                    synth[field]=value;sources[field]=FieldSource(str(path),owner)
        for path,owner in row.get('_all_source_layers',()):
            add_physical_fields(owner,path)
        # Include actual fields beyond the legacy Units schema.
        for field,source in list(sources.items()):
            root=field.split('.')[0]
            if root.startswith('_') or root in synth:continue
            from .source_yaml import physical
            physical_value=physical(source,root)
            if physical_value:synth[root]=physical_value[0]
        comments={target:row.get(ck,'') for ck,target in _CT.items() if ck in row.get('_edited_keys',{})}
        dirty=set(row.get('_edited_keys',{}))
        session=getattr(self,'_project_session',None)
        if session is not None:
            # Tags use the shared per-key composition/edit path, including
            # pending leaves absent from the legacy native Units mapper.
            effective,origins=session.effective('units',str(row.get('type','')))
            if 'tags' in effective:synth['tags']=effective['tags']
            else:synth.pop('tags',None)
            for field,record in origins.items():
                if field=='tags' or field.startswith('tags.'):sources[field]=FieldSource(record.path,record.node)
            dirty.update(field for section,ident,field in session.changes if section=='units' and ident==str(row.get('type','')) and (field=='tags' or field.startswith('tags.')))
        from ..model.engine_defaults import presentation
        default_values,default_kinds,unresolved_defaults=presentation(session,'units',str(row.get('type','')))
        for field,value in default_values.items():
            if field not in synth or default_kinds.get(field) in ('engine_default','compatibility') and field not in effective:synth[field]=value
        from .yaml_defaults import enabled
        from ..model.default_policy import yaml_values
        synth=yaml_values(session,'units',str(row.get('type','')),synth,default_kinds)
        if not enabled(self):
            from .source_yaml import hide_engine_defaults
            authored_values=session.effective('units',str(row.get('type','')))[0] if session else {}
            synth=hide_engine_defaults(synth,authored_values,default_kinds,'units')
        detail_text,physical_fields,physical_hunks=render_yaml(
            synth,sources,{str(lf.path):lf.raw_text for lf in self._loaded_files},
            dirty=dirty,comments=comments,section='units')
        self._panel_toggle_btn.setEnabled(True)

        # ── Source provenance: file colours + refNode colour ──────────────────
        field_sources = row.get("_field_sources", {})

        seen_paths: list[str] = []
        for p in list(field_sources.values())+[h[0] for h in physical_hunks.values()]:
            if p and p not in seen_paths:
                seen_paths.append(p)
        cur_path = row.get("_source_path", "")
        if cur_path and cur_path not in seen_paths:
            seen_paths.append(cur_path)

        from collections import Counter
        primary_path = next(iter(Counter(h[0] for h in physical_hunks.values()).most_common()),(str(cur_path or ''),0))[0]
        legend_sources = order_provenance_sources(
            [self._legend_source_for_path(path) for path in seen_paths],
            main_path=primary_path,
        )
        seen_paths = [source.path for source in legend_sources]
        path_colors = assign_provenance_qcolors(seen_paths, main_path=primary_path)

        # Exact per-line provenance keeps nested/list headers and ordinary
        # keys under the same rules.  Single-source views retain normal key
        # colours throughout.
        key_colors: dict[str, QColor] = {}
        engine_default_keys = set(row.get("_engine_default_keys") or set())
        compatibility_fallback_keys = set(row.get("_compatibility_fallback_keys") or set())
        pending_edits = row.get("_edited_keys") or {}
        for flat_key in engine_default_keys:
            yaml_key = flat_key.split(".")[-1] if flat_key.startswith("stats.") else flat_key
            key_colors[yaml_key] = _ENGINE_DEFAULT_COLOR
        for flat_key in compatibility_fallback_keys:
            yaml_key = flat_key.split(".")[-1] if flat_key.startswith("stats.") else flat_key
            key_colors[yaml_key] = _COMPATIBILITY_FALLBACK_COLOR
        if isinstance(pending_edits, dict):
            for flat_key in pending_edits:
                yaml_key = flat_key.split(".")[-1] if flat_key.startswith("stats.") else flat_key
                key_colors[yaml_key] = _PENDING_TARGET_COLOR
        linked_sources=dict(field_sources)
        linked_sources.update({field:source.path for field,source in sources.items()})
        for flat_key in inherited_flat:
            hunk=self._unit_yaml_field_hunk(row,flat_key)
            if hunk:linked_sources.setdefault(flat_key,hunk.path)
        key_line_colors = self._yaml_provenance_line_colors(detail_text, linked_sources, path_colors)
        self._detail_line_hunks={n:SourceHunk(*h) for n,h in physical_hunks.items()}
        self._detail_span_hunks={}
        self._detail_span_formats={}
        link_lines = set(self._detail_line_hunks)

        self._detail_pane.setUpdatesEnabled(False)
        try:
            self._detail_pane.setExtraSelections([])
            self._activate_yaml_detail_highlighter(
                inherited_keys=set(),
                key_colors=key_colors,
                key_line_colors=key_line_colors,
                refnode_keys=refnode_yaml_keys,
                link_lines=link_lines,
            )
            self._detail_pane.setPlainText(detail_text)
            self._rehighlight_detail()
        finally:
            self._detail_pane.setUpdatesEnabled(True)
            self._detail_pane.viewport().update()

        # ── Legend ────────────────────────────────────────────────────────────
        source_legend = grouped_legend_html(
            legend_sources,
            path_colors,
            max_mod_order=self._legend_max_mod_order(),
            main_path=primary_path,
        )
        legend_parts: list[str] = []
        if refnode_yaml_keys:
            hex_ = qcolor_to_hex(_YAML_REFNODE_COLOR)
            template_type = (template.get("type", "") if isinstance(template, dict) else "") or "refNode"
            legend_parts.append(
                '<span style="white-space:nowrap;">'
                f'<span style="color:{hex_};font-size:8px;font-weight:bold;">■</span>'
                f'&nbsp;<span style="color:{hex_};">refNode: {template_type}</span>'
                '</span>'
            )
        if isinstance(pending_edits, dict) and pending_edits:
            hex_ = qcolor_to_hex(_PENDING_TARGET_COLOR)
            unresolved = sum(1 for target in pending_edits.values() if not target)
            pending_label = (
                f"Pending insertion/move ({unresolved} unresolved)"
                if unresolved else "Pending insertion/move"
            )
            legend_parts.append(
                '<span style="white-space:nowrap;">'
                f'<span style="color:{hex_};font-size:8px;font-weight:bold;">■</span>'
                f'&nbsp;<span style="color:{hex_};">{pending_label}</span>'
                '</span>'
            )
        if source_legend:
            legend_parts.append(source_legend)
        legend_html = "<br/>".join(legend_parts)
        if legend_html:
            self._set_source_legend(legend_html)
        else:
            self._set_source_legend("")

        from .yaml_defaults import show_status
        visible_kinds={default_kinds.get(field.split('.')[0]) for field in physical_fields.values() if default_kinds.get(field.split('.')[0]) in ('engine_default','compatibility')}
        if not enabled(self):visible_kinds.discard('engine_default')
        show_status(self._default_legend,visible_kinds)
        self._cache_detail_result(cache_key, {
            "default_status":tuple(visible_kinds),
            "mode": "yaml",
            "text": detail_text,
            "key_colors": dict(key_colors),
            "key_line_colors": dict(key_line_colors),
            "refnode_keys": tuple(refnode_yaml_keys),
            "line_hunks": dict(self._detail_line_hunks),
            "span_hunks": {},
            "span_formats": {},
            "link_lines": tuple(sorted(self._detail_line_hunks)),
            "legend": legend_html,
            "toggle_enabled": True,
        })

    def _apply_detail_pane(self):
        src_row = self._detail_source_row
        if src_row < 0 or src_row >= len(self._rows):
            return

        text = self._detail_pane.toPlainText().strip()
        if not text:
            return

        from ruamel.yaml import YAML as _YAML
        from ruamel.yaml.comments import CommentedMap
        y = _YAML()
        y.preserve_quotes = True
        y.width = 4096
        try:
            parsed = y.load(text)
        except Exception as exc:
            QMessageBox.warning(self, "YAML parse error", str(exc))
            return

        if isinstance(parsed,list) and len(parsed)==1 and isinstance(parsed[0],dict):parsed=parsed[0]
        if not isinstance(parsed, dict):
            QMessageBox.warning(self, "YAML error", "Top-level value must be a mapping.")
            return

        row  = self._rows[src_row]
        if parsed.get('type')!=row.get('type') or parsed.get('armor')!=row.get('armor'):
            QMessageBox.warning(self,'IDs are read-only','Unit ID and Armor ID editing is temporarily disabled.')
            return
        node = row.get("_ref")
        if node is None:
            return

        # If user picked a different target file, switch _ref to that node
        target_path = self._apply_target_path or row.get("_source_path", "")
        all_nodes   = row.get("_all_source_nodes", {})
        if target_path and target_path in all_nodes and all_nodes[target_path] is not node:
            node = all_nodes[target_path]
            row["_ref"]          = node
            row["_source_path"]  = target_path

        template = row.get("_ref_template")

        old_node_snapshot = {k: v for k, v in node.items()}
        old_row_snapshot  = {k: v for k, v in row.items()
                              if not callable(v) and k != "_ref"}

        def _do_apply(parsed=parsed):
            if template is not None:
                ref_node_val = node.get("refNode")
                for k in list(node.keys()):
                    if k != "refNode":
                        del node[k]
                for k, v in parsed.items():
                    node[k] = v
                    edited = row.setdefault("_edited_keys", {})
                    preferred = str((row.get("_preferred_targets") or {}).get(k) or target_path or "")
                    edited[k] = preferred
                    row.get("_inherited_keys", set()).discard(k)
                    row.get("_engine_default_keys", set()).discard(k)
                    row.get("_compatibility_fallback_keys", set()).discard(k)
                if ref_node_val is not None and "refNode" not in node:
                    node["refNode"] = ref_node_val
            else:
                for k in list(node.keys()):
                    if k not in parsed:
                        del node[k]
                for k, v in parsed.items():
                    node[k] = v

            from ..model.units_mapper import flatten_unit as _flatten
            updated = _flatten(node)
            # Preserve composite/source-target metadata lost by a legacy
            # single-node flatten. The pane remains read-only in normal v1.0.1 UI,
            # but keeping this path coherent prevents stale set-based state if
            # it is invoked programmatically.
            for meta_key in (
                    "_source_path", "_source_file", "_row_num", "_refNode",
                    "_all_source_nodes", "_field_sources", "_original_field_sources",
                    "_original_inherited_keys", "_ref_template",
                    "_engine_default_keys", "_compatibility_fallback_keys",
                    "_engine_default_values", "_engine_default_candidates",
                    "_engine_default_candidate_origins",
                    "_original_engine_default_keys",
                    "_original_compatibility_fallback_keys",
                    "_field_source_nodes", "_original_field_source_nodes", "_all_source_layers",
                    "_preferred_targets", "_deleted_keys", "_original_values"):
                if meta_key in row:
                    value = row[meta_key]
                    if isinstance(value, dict):
                        value = dict(value)
                    elif isinstance(value, set):
                        value = set(value)
                    updated[meta_key] = value
            updated["_source_path"] = row.get("_source_path", "")
            updated["_row_num"] = row.get("_row_num", src_row + 1)
            edited = dict(row.get("_edited_keys") or {})
            for key in parsed.keys():
                edited[key] = str((row.get("_preferred_targets") or {}).get(key) or target_path or "")
            updated["_edited_keys"] = edited
            self._rows[src_row] = updated
            self._rows[src_row]["_ref"] = node

            self._model.mark_dirty(src_row)
            self._update_change_action_buttons()

            self._model.dataChanged.emit(
                self._model.index(src_row, 0),
                self._model.index(src_row, len(self._columns) - 1),
                [Qt.DisplayRole, Qt.EditRole, Qt.ForegroundRole],
            )

        def _do_undo():
            for k in list(node.keys()):
                del node[k]
            for k, v in old_node_snapshot.items():
                node[k] = v
            for k in list(row.keys()):
                if k != "_ref":
                    del row[k]
            for k, v in old_row_snapshot.items():
                row[k] = v
            row["_ref"] = node

            self._model.dataChanged.emit(
                self._model.index(src_row, 0),
                self._model.index(src_row, len(self._columns) - 1),
                [Qt.DisplayRole, Qt.EditRole, Qt.ForegroundRole],
            )
            saved = self._detail_source_row
            self._detail_source_row = -1
            self._refresh_detail_pane(src_row)
            self._detail_source_row = saved

        _do_apply()

        cmd = _YamlApplyUndoCmd(_do_apply, _do_undo, "Apply YAML")
        self._undo_stack.push(cmd)

        saved = self._detail_source_row
        self._detail_source_row = -1
        self._refresh_detail_pane(src_row)
        self._detail_source_row = saved

    # ═══════════════════════════════════════════════════════════════════════════
    # Reference pane
    # ═══════════════════════════════════════════════════════════════════════════

    def _ref_selected_paths(self) -> set[str]:
        return {p for act, p in self._ref_file_checks if act.isChecked()}

    def _rebuild_ref_file_checks(self):
        """Rebuild the reference pane's independent file filter bar."""
        while self._ref_files_bar.count():
            item = self._ref_files_bar.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        mods_button = QToolButton(self._ref_files_bar_w)
        mods_button.setText("Mods")
        mods_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        mods_menu = QMenu(mods_button)
        mods_button.setMenu(mods_menu)
        self._ref_files_bar.addWidget(mods_button)
        self._ref_file_checks.clear()

        self._source_filter_menus(mods_menu,reference=True)

        spacer = QWidget(self)
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding,
                             QSizePolicy.Policy.Preferred)
        self._ref_files_bar.addWidget(spacer)
        self._ref_files_bar_w.setVisible(True)

    def _ref_set_all_checks(self, acts, state):
        for a in acts:
            a.blockSignals(True)
            a.setChecked(state)
            a.blockSignals(False)
        self._update_ref_path_filter()

    def _update_ref_path_filter(self):
        if self._ref_proxy is None:
            return
        self._ref_proxy.set_allowed_paths(self._ref_selected_paths())
        self._apply_ref_filter()

    def _on_ref_filter_changed(self, _text: str):
        self._ref_filter_timer.start()

    @timed_action('filter')
    def _apply_ref_filter(self):
        if self._ref_proxy is None:
            return
        pattern = self._ref_search_box.text().strip()
        header  = self.ref_table.horizontalHeader()
        visible_cols = {i for i in range(len(self._columns))
                        if not header.isSectionHidden(i) or (hasattr(self,"field_modes") and self.field_modes.mode=="split" and not self.field_modes.table.isColumnHidden(i))}
        ok = self._ref_proxy.set_filter(pattern, visible_cols)
        self._sync_heatmap_visible_rows()
        if pattern:
            style = "" if ok else "QLineEdit{border:1px solid red;background:#ffe0e0;}"
            self._ref_search_box.setStyleSheet(style)
        else:
            self._ref_search_box.setStyleSheet("")

    def _apply_ref_column_widths(self):
        self._apply_default_column_widths(self.ref_table)

    def _build_ref_columns_menu(self):
        self._ref_col_group_actions = self._populate_columns_menu(
            self._ref_col_menu, self.ref_table, save=False)

    def _ref_cols_select_all(self):
        self._set_all_columns_visible(self.ref_table, True, save=False)
        self._build_ref_columns_menu()

    def _ref_cols_deselect_all(self):
        self._set_all_columns_visible(self.ref_table, False, save=False)
        self._build_ref_columns_menu()

    def _ref_cols_restore_default(self):
        self._restore_default_layout(self.ref_table, save=False)
        self._build_ref_columns_menu()

    def _restore_ref_column_visibility(self):
        """Reference pane starts with the requested Default group visible."""
        headers = [self.ref_table.horizontalHeader()]
        if hasattr(self, "ref_summary_table"):
            headers.append(self.ref_summary_table.horizontalHeader())
        for i, col in enumerate(self._columns):
            hide = col.key not in DEFAULT_VISIBLE_KEYS
            for header in headers:
                header.setSectionHidden(i, hide)

    def _show_hotkeys_dialog(self):
        previous = getattr(self, "_hotkeys_dialog", None)
        if previous is not None:
            previous.close()
            previous.deleteLater()
        hotkeys = list(SHORTCUT_DEFINITIONS.values())
        dlg = _ClickDismissPopup(self)
        self._hotkeys_dialog = dlg
        dlg.setWindowTitle("Keyboard Shortcuts")
        dlg.resize(820, 520)
        tbl = _CopyableTableWidget(len(hotkeys), 2, dlg)
        tbl.setHorizontalHeaderLabels(["Shortcut", "Action"])
        tbl.horizontalHeader().setStretchLastSection(True)
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tbl.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        for r, (k, d) in enumerate(hotkeys):
            tbl.setItem(r, 0, QTableWidgetItem(k))
            tbl.setItem(r, 1, QTableWidgetItem(d))
        tbl.resizeColumnToContents(0)
        vl = QVBoxLayout(dlg)
        vl.addWidget(tbl)
        dlg.move(self.mapToGlobal(QPoint(20, 20)))
        dlg.show()


    # ═══════════════════════════════════════════════════════════════════════════
    # YAML / WeaponSets cell editor
    # ═══════════════════════════════════════════════════════════════════════════

    def _open_yaml_dialog(self, source_row: int, source_col: int):
        """Open the anchored simplified-text editor for an ED_YAML cell."""
        if source_row < 0 or source_row >= len(self._rows):
            return
        if source_col < 0 or source_col >= len(self._columns):
            return
        from .collection_editor import open_units
        return open_units(self,source_row,source_col)

    # ═══════════════════════════════════════════════════════════════════════════
    # Event filter / close
    # ═══════════════════════════════════════════════════════════════════════════

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QMouseEvent

        if isinstance(obj,QMenu) and hasattr(obj,'_drag_filter') and obj._drag_filter.eventFilter(obj,event):return True
        detail_viewport = getattr(getattr(self, "_detail_pane", None), "viewport", lambda: None)()
        if obj is detail_viewport:
            if event.type() == QEvent.Type.ToolTip:
                hunk = self._detail_hunk_at_position(event.pos())
                target_status = self._detail_source_target_tooltip_at_position(event.pos())
                tooltip_parts = []
                if hunk is not None:
                    tooltip_parts.append(source_hunk_tooltip(hunk))
                if target_status:
                    tooltip_parts.append(target_status)
                if tooltip_parts:
                    QToolTip.showText(event.globalPos(), "\n\n".join(tooltip_parts), self._detail_pane)
                    return True
                QToolTip.hideText()
                return False
            if event.type() == QEvent.Type.MouseMove:
                hunk = self._detail_hunk_at_position(event.pos())
                detail_viewport.setCursor(
                    Qt.CursorShape.IBeamCursor if hunk is not None
                    else Qt.CursorShape.IBeamCursor
                )
                return False
            if event.type() == QEvent.Type.Leave:
                detail_viewport.setCursor(Qt.CursorShape.IBeamCursor)
                return False
            if (event.type() == QEvent.Type.MouseButtonRelease
                    and isinstance(event, QMouseEvent)
                    and event.button() == Qt.MouseButton.LeftButton):
                hunk = self._detail_hunk_at_position(event.pos())
                if hunk is not None:
                    return False

        # Mark InstantPopup menus from the actual opening button press.  A time
        # threshold is unreliable: a slow mouse/touchpad release can arrive
        # well after the menu opens and still activate the item under it.
        if isinstance(obj, QToolButton) and obj.menu() is not None:
            if (event.type() == QEvent.Type.MouseButtonPress
                    and isinstance(event, QMouseEvent)
                    and event.button() == Qt.MouseButton.LeftButton):
                menu = obj.menu()
                menu.setProperty("_suppress_opening_release", True)
                try:
                    menu.setProperty("_opening_press_timestamp", int(event.timestamp()))
                except Exception:
                    menu.setProperty("_opening_press_timestamp", -1)
                menu.setProperty("_opening_press_monotonic", time.monotonic())
            return False

        if isinstance(obj, QMenu):
            if event.type() == QEvent.Type.Hide:
                obj.setProperty("_suppress_opening_release", False)
                obj.setProperty("_opening_press_timestamp", -1)
                obj.setProperty("_opening_press_monotonic", 0.0)
                return False

            # If the opening release was not delivered to the menu, a new
            # intentional press inside it cancels the stale guard so that the
            # user's first real click still works.
            if (event.type() == QEvent.Type.MouseButtonPress
                    and isinstance(event, QMouseEvent)
                    and event.button() == Qt.MouseButton.LeftButton):
                if bool(obj.property("_suppress_opening_release")):
                    # A replay of the button's opening press can retain the
                    # same Qt timestamp. Do not clear the guard for that event.
                    # A genuine later press clears it, even when a platform
                    # reports zero timestamps, by using press-to-press age.
                    try:
                        opening_stamp = int(obj.property("_opening_press_timestamp"))
                        current_stamp = int(event.timestamp())
                    except Exception:
                        opening_stamp = current_stamp = -1
                    try:
                        press_age = time.monotonic() - float(
                            obj.property("_opening_press_monotonic") or 0.0)
                    except Exception:
                        press_age = 1.0
                    same_opening_press = (
                        opening_stamp >= 0
                        and current_stamp >= 0
                        and opening_stamp == current_stamp
                        and press_age < 0.05
                    )
                    if not same_opening_press:
                        obj.setProperty("_suppress_opening_release", False)
                return False

            # Consume exactly the release belonging to the button press that
            # opened the menu.  This prevents click-through selection without
            # depending on how quickly the user releases the button.
            if event.type() == QEvent.Type.MouseButtonRelease:
                if bool(obj.property("_suppress_opening_release")):
                    obj.setProperty("_suppress_opening_release", False)
                    return True

                # Keep checkable menu actions open after an intentional click.
                if isinstance(event, QMouseEvent):
                    action = obj.actionAt(event.pos())
                    if action and action.isCheckable():
                        action.trigger()
                        return True

        return super().eventFilter(obj, event)

    def closeEvent(self, e):
        self._autosave_timer.stop()
        if self._model.has_dirty():
            self._autosave()
        self._save_settings()
        super().closeEvent(e)


# ── helpers ────────────────────────────────────────────────────────────────────

def _fmt_bytes(n: int) -> str:
    if n >= 1_048_576:
        return f"{n / 1_048_576:.1f} MB"
    if n >= 1_024:
        return f"{n / 1_024:.1f} KB"
    return f"{n} B"


# ── YAML cell editor dialogs ───────────────────────────────────────────────────

class _YamlTextDialog(QDialog):
    """Plain multi-line YAML editor for generic ED_YAML fields."""
    def __init__(self, field_key: str, current_yaml: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Edit: {field_key}")
        self.resize(500, 340)
        self._edit = QPlainTextEdit(self)
        self._edit.setPlainText(current_yaml)
        self._edit.setStyleSheet(
            "font-family:'Courier New',monospace;font-size:9pt;"
            "background:#1e1e2e;color:#cdd6f4;")
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._on_ok)
        bb.rejected.connect(self.reject)
        self._result = current_yaml
        lay = QVBoxLayout(self)
        field_label = QLabel(f"YAML value for  {field_key}:", self)
        field_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        lay.addWidget(field_label)
        lay.addWidget(self._edit, 1)
        lay.addWidget(bb)

    def _on_ok(self):
        from ruamel.yaml import YAML as _YAML
        text = self._edit.toPlainText().strip()
        y = _YAML()
        try:
            y.load(text)
        except Exception as exc:
            QMessageBox.warning(self, "YAML parse error", str(exc))
            return
        self._result = text
        self.accept()

    def result_yaml(self) -> str:
        return self._result


class _WeaponSetsDialog(QDialog):
    """Legacy compatibility dialog; cells now use the expanding text editor.

    builtInWeaponSets contains lists of item-ID lists.
    weightedBuiltInWeaponSets contains weight mappings, one per group.
    """
    def __init__(self, field_key: str, current_yaml: str, parent=None):
        super().__init__(parent)
        self._field_key = field_key
        self._weighted  = (field_key == "weightedBuiltInWeaponSets")
        self.setWindowTitle(f"Edit: {field_key}")
        self.resize(520, 480)
        self._tiers: list[QTableWidget] = []
        self._result = current_yaml

        parsed_tiers = self._parse(current_yaml)

        self._tables_widget = QWidget(self)
        self._tables_lay    = QVBoxLayout(self._tables_widget)
        self._tables_lay.setSpacing(8)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._tables_widget)

        btn_row = QWidget(self)
        btn_lay = QHBoxLayout(btn_row)
        btn_lay.setContentsMargins(0, 0, 0, 0)

        btn_add = QPushButton("Add Entry")
        btn_add.clicked.connect(self._add_entry)
        btn_lay.addWidget(btn_add)

        btn_del = QPushButton("Remove Selected")
        btn_del.clicked.connect(self._remove_selected)
        btn_lay.addWidget(btn_del)

        if self._weighted:
            btn_tier = QPushButton("Add Tier")
            btn_tier.clicked.connect(lambda: self._add_tier([]))
            btn_lay.addWidget(btn_tier)

        btn_lay.addStretch()

        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._on_ok)
        bb.rejected.connect(self.reject)

        outer = QVBoxLayout(self)
        outer.addWidget(scroll, 1)
        outer.addWidget(btn_row)
        outer.addWidget(bb)

        for tier_entries in parsed_tiers:
            self._add_tier(tier_entries)
        if not self._tiers:
            self._add_tier([])

    def _parse(self, yaml_text: str) -> list[list[tuple[str, int]]]:
        """Legacy compatibility path using the engine's actual collection shapes."""
        from ..io.domain_text import parser,plain
        from ..model.collection_text import CollectionText
        value=plain(parser().load(yaml_text)) if yaml_text.strip() else []
        codec=CollectionText(self._field_key,value);codec.encode()
        if self._weighted:return [list(group.items()) for group in value] or [[]]
        return [[(item,1) for item in group] for group in value] or [[]]

    def _add_tier(self, entries: list[tuple[str, int]]):
        tier_idx  = len(self._tiers)
        container = QWidget(self._tables_widget)
        c_lay     = QVBoxLayout(container)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(2)
        if self._weighted:
            lbl = QLabel(f"Tier {tier_idx + 1}", container)
            lbl.setStyleSheet("font-weight:bold; font-size:8pt;")
            c_lay.addWidget(lbl)
        tbl = QTableWidget(0, 2, container)
        tbl.setHorizontalHeaderLabels(["Weapon ID", "Weight"])
        tbl.horizontalHeader().setStretchLastSection(False)
        tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        tbl.setColumnWidth(1, 70)
        tbl.verticalHeader().setVisible(False)
        tbl.setAlternatingRowColors(True)
        tbl.setSelectionBehavior(QTableWidget.SelectRows)
        tbl.setMinimumHeight(80)
        for name, weight in entries:
            self._append_row(tbl, name, weight)
        c_lay.addWidget(tbl)
        line = QFrame(container)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        c_lay.addWidget(line)
        self._tables_lay.addWidget(container)
        self._tiers.append(tbl)

    def _append_row(self, tbl: QTableWidget, name: str = "", weight: int = 1):
        r = tbl.rowCount()
        tbl.insertRow(r)
        tbl.setItem(r, 0, QTableWidgetItem(name))
        tbl.setItem(r, 1, QTableWidgetItem(str(weight)))

    def _focused_table(self) -> QTableWidget | None:
        for tbl in self._tiers:
            if tbl.selectedIndexes():
                return tbl
        return self._tiers[-1] if self._tiers else None

    def _add_entry(self):
        tbl = self._focused_table()
        if tbl is not None:
            self._append_row(tbl)
            tbl.scrollToBottom()
            tbl.setCurrentCell(tbl.rowCount() - 1, 0)
            tbl.editItem(tbl.item(tbl.rowCount() - 1, 0))

    def _remove_selected(self):
        tbl = self._focused_table()
        if tbl is None:
            return
        rows = sorted({idx.row() for idx in tbl.selectedIndexes()}, reverse=True)
        for r in rows:
            tbl.removeRow(r)

    def _serialise(self) -> str:
        from io import StringIO
        from ..io.domain_text import parser
        groups=[]
        for table in self._tiers:
            group={} if self._weighted else []
            for row in range(table.rowCount()):
                item=table.item(row,0)
                if item is None or not item.text().strip():continue
                name=item.text().strip()
                if self._weighted:
                    weight=table.item(row,1)
                    if name in group:raise ValueError('Duplicate weapon-set ID: '+name)
                    value=int(weight.text()) if weight else 1
                    if value<0:raise ValueError('Weights must be nonnegative')
                    group[name]=value
                else:group.append(name)
            groups.append(group)
        y=parser();y.indent(mapping=2,sequence=2,offset=0);out=StringIO();y.dump(groups,out)
        return out.getvalue().rstrip('\n')

    def _on_ok(self):
        self._result = self._serialise()
        self.accept()

    def result_yaml(self) -> str:
        return self._result
