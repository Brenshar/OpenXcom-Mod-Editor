"""One checked-button presentation for native push and tool buttons."""
from PySide6.QtCore import QObject,QEvent
from PySide6.QtWidgets import QApplication,QPushButton,QToolButton

BUTTON_STATES_PATCH_VERSION='1.27.0'
STATES='''
QPushButton:checked:enabled,QToolButton:checked:enabled {
 background:#313244;color:#f2f2f2;border:1px solid #6c7086;border-radius:3px;
}
QPushButton:checked:enabled:hover,QToolButton:checked:enabled:hover {
 background:#45475a;color:#f2f2f2;border:1px solid #6c7086;
}
QPushButton:checked:enabled:pressed,QToolButton:checked:enabled:pressed {
 background:#585b70;color:#ffffff;border:1px solid #6c7086;
}
QPushButton:checked:enabled:focus,QToolButton:checked:enabled:focus {
 border:1px dashed #a6adc8;
}
'''

class ButtonStates(QObject):
    def __init__(self,window):
        super().__init__(window);self.window=window;self.busy=False
        QApplication.instance().installEventFilter(self)
        for button in window.findChildren(QPushButton)+window.findChildren(QToolButton):self.apply(button)
    def apply(self,button):
        if self.busy or not isinstance(button,(QPushButton,QToolButton)):return
        if button.window() is not self.window:return
        style=button.styleSheet()
        if style.endswith(STATES):return
        self.busy=True
        try:button.setStyleSheet(style+STATES)
        finally:self.busy=False
    def eventFilter(self,obj,event):
        if event.type() in (QEvent.Polish,QEvent.StyleChange):self.apply(obj)
        return False

def install(window):window._button_states=ButtonStates(window)
