"""v1.4.0 common compact controls and presentation for every editor tab."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush,QColor,QFont,QFontMetrics
from PySide6.QtWidgets import (QWidget,QToolBar,QSizePolicy,QHBoxLayout,QLineEdit,
                              QPushButton,QTableView,QHeaderView,QApplication,QMenu,QMenuBar)

EDITOR_CONTROLS_PATCH_VERSION='1.16.0_visual_controls_and_layouts'

def command_font():
    font=QFont(QApplication.font());font.setPointSize(max(6,font.pointSize()-1));return font

class CommandMenuBar(QMenuBar):
    """Keep native menu rendering while explicitly sizing its text option."""
    def initStyleOption(self,option,action):
        super().initStyleOption(option,action)
        option.font=command_font()
        option.fontMetrics=QFontMetrics(option.font)

def configure_menu_font(menu):
    if not menu.property('_single_choice'):install_menu_drag(menu)
    menu.setFont(command_font())
    if not getattr(menu,'_editor_hover_style',False):
        menu._editor_hover_style=True
        menu.setStyleSheet(menu.styleSheet()+'QMenu::item:selected{background:#e5e5e5;color:#000;}')
    for child in menu.findChildren(QMenu):child.setFont(command_font())

def configure_main_tabs(tabs):
    QApplication.setFont(command_font(),'QMenu')
    QApplication.setFont(command_font(),'QMenuBar')
    # Keep the bar and its actions aligned with the explicit native paint
    # option above; checking QWidget.font alone misses this Qt rendering path.
    for number in range(tabs.count()):
        bar=getattr(tabs.widget(number),'command_menu_bar',None)
        if bar is None:continue
        bar.setFont(command_font())
        for action in bar.actions():action.setFont(command_font())
    font=QFont(QApplication.font());font.setPointSize(max(6,font.pointSize()+1));tabs.tabBar().setFont(font)
    # Keep the platform's tab contours and selected-tab connection to the pane.
    # Stronger edge palette roles avoid replacing tabs with stylesheet boxes.
    tabs.tabBar().setStyleSheet('')
    palette=tabs.tabBar().palette()
    for role in (palette.ColorRole.Mid,palette.ColorRole.Dark,palette.ColorRole.Shadow):
        palette.setColor(role,palette.color(role).darker(115))
    tabs.tabBar().setPalette(palette)

def toolbar_group(parent):
    bar=QToolBar(parent)
    bar.setMovable(False);bar.setFloatable(False);bar.setMinimumWidth(0)
    bar.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
    bar.setStyleSheet('QToolBar{spacing:1px;border:0px;padding:0px;}'
                     'QPushButton,QToolButton{padding:2px 5px;margin:0px;}')
    return bar

def search_control(parent,callback,shortcut):
    container=QWidget(parent);container.setMinimumWidth(0);container.setMaximumWidth(330)
    container.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
    layout=QHBoxLayout(container);layout.setContentsMargins(0,0,0,0);layout.setSpacing(0)
    edit=QLineEdit(parent);edit.setPlaceholderText(f'Filter… (regex)  {shortcut}')
    edit.setFixedWidth(round(max(50,min(180,edit.sizeHint().width()))*1.5))
    edit.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
    edit.textChanged.connect(callback)
    clear=QPushButton('×',parent);clear.setFixedWidth(20);clear.setToolTip('Clear filter')
    clear.clicked.connect(edit.clear);layout.addWidget(edit);layout.addWidget(clear)
    return container,edit,clear

def compact_numeric_width(table):
    """Stable Units numeric width; deliberately avoids content autosizing."""
    try:return max(44,table.fontMetrics().horizontalAdvance('Psi Str')+10)
    except Exception:return 52

def configure_datasheet(table,reference=None):
    """Units' native table metrics and palette, shared by each rules editor."""
    table.setMinimumWidth(0);table.setAlternatingRowColors(True)
    table.setSelectionMode(QTableView.ExtendedSelection)
    table.setSelectionBehavior(QTableView.SelectItems)
    table.setShowGrid(reference.showGrid() if reference is not None else True)
    if reference is not None:
        table.setGridStyle(reference.gridStyle());table.setFrameShape(reference.frameShape())
        table.setFont(reference.font())
    palette=table.palette()
    palette.setBrush(palette.ColorRole.Highlight,QBrush(QColor(200,220,255)))
    palette.setBrush(palette.ColorRole.HighlightedText,QBrush(QColor(0,0,0)))
    table.setPalette(palette)
    header=table.horizontalHeader();header.setSectionsClickable(True)
    header.setSectionResizeMode(QHeaderView.Interactive)
    header.setDefaultAlignment(Qt.AlignLeft|Qt.AlignVCenter)
    header.setSortIndicatorShown(False);header.setSectionsMovable(True)
    header.setHighlightSections(False);header.setFont(table.font())
    vertical=table.verticalHeader();vertical.setDefaultAlignment(Qt.AlignRight|Qt.AlignVCenter)
    vertical.setDefaultSectionSize(reference.verticalHeader().defaultSectionSize() if reference is not None else 12)
    vertical.setVisible(False)

def sync_column_checks(table,columns,individual_actions,group_actions,groups):
    """Keep all entry points to column visibility synchronized without callbacks."""
    header=table.horizontalHeader();by_key={c.key:i for i,c in enumerate(columns)}
    for i,action in individual_actions.items():
        action.blockSignals(True);action.setChecked(not header.isSectionHidden(i));action.blockSignals(False)
    for name,action in group_actions.items():
        fields=groups.get(name,())
        if isinstance(fields,str):fields=fields.split()
        indices=[by_key[key] for key in fields if key in by_key]
        count=sum(not header.isSectionHidden(i) for i in indices)
        partial=0<count<len(indices)
        action.blockSignals(True);action.setChecked(bool(indices) and count==len(indices))
        action.setEnabled(bool(indices));action.setProperty('partial',partial)
        action.setText(f'◐ {name}' if partial else name);action.blockSignals(False)


def is_computed_column(key):
    # Linked armor fields and refNode are actual game fields; comment columns are editor projections.
    return key.startswith('_armor._') or (key.startswith('_') and not key.startswith(('_armor.','_member.','_random.')) and key!='_refNode')

def action_button(action,parent):
    from PySide6.QtWidgets import QToolButton
    button=QToolButton(parent);button.setDefaultAction(action);button.setText(action.text().split('\t')[0]);return button

def menu_button(menu,parent):
    from PySide6.QtWidgets import QToolButton
    button=QToolButton(parent);button.setText(menu.title());button.setPopupMode(QToolButton.InstantPopup);button.setMenu(menu)
    return button

from PySide6.QtCore import QObject,QEvent,Qt,QTimer
from PySide6.QtGui import QCursor
class _MenuDrag(QObject):
    def __init__(self,menu):
        super().__init__(menu);self.menu=menu;self.state=None;self.seen=set();self.last=None
    def eventFilter(self,obj,event):
        kind=event.type()
        if kind==QEvent.Hide:self.state=None;self.seen.clear()
        if kind not in (QEvent.MouseButtonPress,QEvent.MouseMove,QEvent.MouseButtonRelease):return False
        action=obj.actionAt(event.position().toPoint())
        eligible=action and not action.menu() and action.isCheckable() and action.isEnabled() and not (action.actionGroup() and action.actionGroup().isExclusive())
        if kind==QEvent.MouseButtonPress and event.button()==Qt.LeftButton and eligible:
            obj.setProperty('_suppress_opening_release',False)
            self.state=not action.isChecked();self.seen=set();self.last=None;self.paint(action);return True
        if self.state is not None:
            if kind==QEvent.MouseMove:
                if eligible:self.paint(action)
                return True
            if kind==QEvent.MouseButtonRelease and event.button()==Qt.LeftButton:
                self.state=None;self.seen.clear();return True
        return False
    def paint(self,action):
        actions=self.menu.actions();end=actions.index(action);start=actions.index(self.last) if self.last in actions else end
        self.last=action
        for crossed in actions[min(start,end):max(start,end)+1]:
            if crossed in self.seen or not crossed.isCheckable() or not crossed.isEnabled() or crossed.menu() or (crossed.actionGroup() and crossed.actionGroup().isExclusive()):continue
            self.seen.add(crossed);crossed.setChecked(self.state)

def install_menu_drag(menu):
    if not hasattr(menu,'_drag_filter'):
        menu._drag_filter=_MenuDrag(menu);menu.installEventFilter(menu._drag_filter)
