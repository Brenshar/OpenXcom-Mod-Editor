"""Legacy single-file items-sheet prototype.

The active app currently opens UnitsView from main_window.py; this view is kept
only as reference/scaffolding for a future item editor.
"""

SHEET_VIEW_PATCH_VERSION = "1.28.0"

from PySide6.QtWidgets import QWidget, QVBoxLayout, QTableView, QToolBar, QFileDialog, QMessageBox
from PySide6.QtGui import QAction
from ..model.table_model import RowTableModel
from ..model.mapper import flatten_item, expand_item
from ..io.yaml_io import load_roundtrip, save_roundtrip

class SheetView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._yaml_root = None
        self._items_yaml_list = None
        self._model = RowTableModel([])

        self.table = QTableView(self)
        self.table.setModel(self._model)
        self.table.setSortingEnabled(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectRows)

        tb = QToolBar(self)
        open_act = QAction("Open .rul", self); open_act.triggered.connect(self.open_file)
        save_act = QAction("Save As…", self); save_act.triggered.connect(self.save_file)
        add_act = QAction("Add Row", self); add_act.triggered.connect(self.add_row)
        del_act = QAction("Delete Row", self); del_act.triggered.connect(self.del_row)
        tb.addActions([open_act, save_act, add_act, del_act])

        lay = QVBoxLayout(self)
        lay.addWidget(tb)
        lay.addWidget(self.table)
        self.setLayout(lay)

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open Ruleset", filter="Ruleset (*.rul *.yaml);;All (*.*)")
        if not path: return
        root = load_roundtrip(path)
        items = root.get("items", [])
        if not isinstance(items, list):
            QMessageBox.warning(self, "Invalid", "items: must be a list.")
            return
        rows = [flatten_item(n) for n in items]
        self._yaml_root = root
        self._items_yaml_list = items
        self._model = RowTableModel(rows)
        self.table.setModel(self._model)

    def save_file(self):
        if self._yaml_root is None:
            QMessageBox.information(self, "Nothing to save", "Load a ruleset first.")
            return
        # Push edits back into YAML nodes
        for row in self._model.rows():
            expand_item(row)
        # Rebuild items list order to match table order (optional)
        ordered_nodes = [r["_ref"] for r in self._model.rows()]
        while self._items_yaml_list:
            self._items_yaml_list.pop(0)
        for n in ordered_nodes:
            self._items_yaml_list.append(n)

        path, _ = QFileDialog.getSaveFileName(self, "Save Ruleset As", filter="Ruleset (*.rul *.yaml)")
        if not path: return
        save_roundtrip(self._yaml_root, path)

    def add_row(self):
        # Create a new YAML node compatible with ruamel’s CommentedMap
        from ruamel.yaml.comments import CommentedMap
        node = CommentedMap()
        node["type"] = ""
        node["name"] = ""
        self._items_yaml_list.append(node)
        flat = flatten_item(node)
        self._model.insertRow(self._model.rowCount())
        self._model.rows()[-1].update(flat)

    def del_row(self):
        sel = self.table.selectionModel().selectedRows()
        if not sel: return
        rows = sorted((i.row() for i in sel), reverse=True)
        for r in rows:
            # Remove YAML node
            yaml_node = self._model.rows()[r]["_ref"]
            self._items_yaml_list.remove(yaml_node)
            # Remove row
            self._model.removeRow(r)
