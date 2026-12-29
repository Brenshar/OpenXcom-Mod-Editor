from ..performance import timed_action
from PySide6.QtCore import QSortFilterProxyModel, Qt, Signal


MULTI_SORT_PROXY_PATCH_VERSION = "1.7.1_selection_layout_and_performance"


class MultiSortProxyModel(QSortFilterProxyModel):
    sortLevelsChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        # List of (column, order, empty_last).  empty_last is true for the new
        # Shift/Ctrl+Shift header sort mode and false for normal sorting.
        self._sort_columns = []
        self._sort_value_cache={}
        self.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    def setSourceModel(self,model):
        old=self.sourceModel()
        if old is not None:
            for signal in (old.dataChanged,old.modelReset,old.rowsInserted,old.rowsRemoved):
                try:signal.disconnect(self._clear_sort_values)
                except (RuntimeError,TypeError):pass
        self._clear_sort_values()
        if model is not None:
            for signal in (model.dataChanged,model.modelReset,model.rowsInserted,model.rowsRemoved):signal.connect(self._clear_sort_values)
        # Invalidate before Qt's own dynamic-sort slots can compare changed data.
        super().setSourceModel(model)

    def _clear_sort_values(self,*_):self._sort_value_cache={}

    def _sort_value(self,model,row,column):
        key=(row,column)
        if key not in self._sort_value_cache:
            accessor=getattr(model,'display_value',None)
            value=accessor(row,column) if accessor is not None else model.data(model.index(row,column),Qt.ItemDataRole.DisplayRole)
            self._sort_value_cache[key]=(value,self._is_empty(value),self._coerce_number(value),str(value).lower())
        return self._sort_value_cache[key]

    @staticmethod
    def _opposite_order(order):
        return (Qt.SortOrder.DescendingOrder
                if order == Qt.SortOrder.AscendingOrder
                else Qt.SortOrder.AscendingOrder)

    def _default_order_for_column(self, column):
        """First explicit click sorts from high/significant to low."""
        return Qt.SortOrder.DescendingOrder

    @staticmethod
    def _normalize_sort_level(level):
        """Accept old 2-tuples and new 3-tuples for settings compatibility."""
        if len(level) >= 3:
            column, order, empty_last = level[0], level[1], bool(level[2])
        else:
            column, order = level[0], level[1]
            empty_last = False
        return (column, order, empty_last)

    @timed_action('sort')
    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        """Override to support multi-level sorting and Shift empty-last mode.

        Normal click clears other sort levels. Ctrl+Click adds a sort level.
        Shift+Click keeps empty cells last in either direction. Ctrl+Shift+Click
        combines both behaviours.  A first click on a column starts high-to-low;
        repeating the same mode toggles low-to-high.
        """
        if column < 0:
            self._sort_columns = []
            super().sort(column, order)
            self.invalidate()
            self.sortLevelsChanged.emit()
            return

        from PySide6.QtWidgets import QApplication
        modifiers = QApplication.keyboardModifiers()
        ctrl_sort = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        empty_last = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)

        existing = None
        for level in self._sort_columns:
            c, o, e = self._normalize_sort_level(level)
            if c == column:
                existing = (o, e)
                break

        if existing is None or existing[1] != empty_last:
            order = self._default_order_for_column(column)
        else:
            order = self._opposite_order(existing[0])

        new_level = (column, order, empty_last)
        if ctrl_sort:
            self._sort_columns = [
                self._normalize_sort_level(level)
                for level in self._sort_columns
                if self._normalize_sort_level(level)[0] != column
            ]
            self._sort_columns.append(new_level)
        else:
            self._sort_columns = [new_level]

        if self._sort_columns:
            primary_col, _primary_order, _empty_last = self._sort_columns[-1]
            # A new physical column already makes Qt sort once. Invalidating
            # first would sort the same logical levels a second time.
            if self.sortColumn()==primary_col:self.invalidate()
            super().sort(primary_col, Qt.SortOrder.AscendingOrder)
        self.sortLevelsChanged.emit()

    def refreshSort(self) -> None:
        """Reapply the current logical sort once without toggling its state."""
        self.invalidate()
        if self._sort_columns:
            primary_col, _primary_order, _empty_last = self._normalize_sort_level(
                self._sort_columns[-1])
            super().sort(primary_col, Qt.SortOrder.AscendingOrder)
        else:
            super().sort(-1, Qt.SortOrder.AscendingOrder)

    @staticmethod
    def _is_empty(value) -> bool:
        return value is None or str(value).strip() == ""

    def _column_key(self, column):
        try:
            cols = getattr(self.sourceModel(), "_cols", [])
            if 0 <= column < len(cols):
                return cols[column].key
        except Exception:
            pass
        return ""

    _RANK_ORDER = (
        "commander", "leader", "engineer", "medic",
        "navigator", "soldier", "terrorist",
    )

    @classmethod
    def _rank_key(cls, value):
        text = str(value or "").strip().lower()
        normalized = " ".join(
            "".join(ch if ch.isalnum() else " " for ch in text).split()
        )
        tokens = set(normalized.split())
        for index, rank_name in enumerate(cls._RANK_ORDER):
            if rank_name in tokens or rank_name in normalized:
                return (0, index, text)
        return (1, len(cls._RANK_ORDER), text)

    @classmethod
    def _rank_less_than(cls, left_value, right_value, order):
        left_group, left_rank, left_text = cls._rank_key(left_value)
        right_group, right_rank, right_text = cls._rank_key(right_value)

        # Recognized tactical ranks remain ahead of unknown/custom ranks in
        # both directions. Within each bucket, respect the requested direction.
        if left_group != right_group:
            return left_group < right_group
        if left_group == 0 and left_rank != right_rank:
            # _RANK_ORDER is highest-to-lowest, so descending means
            # Commander -> Leader -> ... -> Terrorist.
            if order == Qt.SortOrder.DescendingOrder:
                return left_rank < right_rank
            return left_rank > right_rank
        if left_text != right_text:
            if order == Qt.SortOrder.DescendingOrder:
                return left_text > right_text
            return left_text < right_text
        return None

    @staticmethod
    def _coerce_number(value):
        try:
            if value is None or str(value).strip() == "":
                return None
            return float(str(value).strip())
        except Exception:
            return None

    def lessThan(self, left, right):
        """Compare rows using all sort levels in priority order."""
        if not self._sort_columns:
            return left.row() < right.row()

        model = self.sourceModel()
        for raw_level in self._sort_columns:
            column, order, empty_last = self._normalize_sort_level(raw_level)
            left_data,left_empty,left_num,left_str=self._sort_value(model,left.row(),column)
            right_data,right_empty,right_num,right_str=self._sort_value(model,right.row(),column)
            if empty_last:
                if left_empty and right_empty:
                    continue
                if left_empty:
                    return False
                if right_empty:
                    return True

            if self._column_key(column) == "rank":
                rank_result = self._rank_less_than(left_data, right_data, order)
                if rank_result is not None:
                    return rank_result
                continue

            if left_num is not None and right_num is not None:
                if left_num != right_num:
                    return (left_num < right_num
                            if order == Qt.SortOrder.AscendingOrder
                            else left_num > right_num)
                continue

            if left_str != right_str:
                return (left_str < right_str
                        if order == Qt.SortOrder.AscendingOrder
                        else left_str > right_str)

        return False

    def getSortColumns(self):
        """Return current sort levels as legacy (column, order) pairs."""
        return [(c, o) for c, o, _empty_last in map(self._normalize_sort_level, self._sort_columns)]

    def getSortColumnsDetailed(self):
        """Return current sort levels as (column, order, empty_last)."""
        return [self._normalize_sort_level(level) for level in self._sort_columns]

    def setSortColumns(self, sort_columns):
        """Restore sort levels from settings; accepts 2- or 3-tuples."""
        self._sort_columns = [self._normalize_sort_level(level) for level in (sort_columns or [])]
        self.refreshSort()
        self.sortLevelsChanged.emit()
