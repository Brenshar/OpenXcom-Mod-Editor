"""Shared explicit font choices and YAML folding toolbar control."""
from PySide6.QtWidgets import QPushButton
from PySide6.QtGui import QActionGroup
TEXT_CONTROLS_PATCH_VERSION='1.21.0'

def font_choices(menu,current,adjust,minimum=5,maximum=18):
    menu.clear();group=QActionGroup(menu);group.setExclusive(True);menu._font_choices_group=group
    for size in range(minimum,maximum+1):
        action=menu.addAction(str(size));action.setCheckable(True);group.addAction(action)
        action.triggered.connect(lambda _=False,size=size:adjust(size-current()))
        action.setData(size)
    def sync():
        for action in group.actions():action.setChecked(action.data()==current())
    menu.aboutToShow.connect(sync)

def fold_button(text,layout):
    button=QPushButton('▲',text.parentWidget());button.setFixedWidth(24);text.fold_all_button=button
    def sync():
        collapsed=bool(text._collapsed)
        button.setText('▼' if collapsed else '▲');button.setToolTip('Expand all' if collapsed else 'Collapse all')
        button.setEnabled(bool(text._folds))
    button.clicked.connect(lambda:text.set_all_expanded(bool(text._collapsed)))
    text.foldsChanged.connect(sync);layout.addWidget(button);sync();return button
