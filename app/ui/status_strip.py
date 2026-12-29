"""A persistent left status group beside transient QStatusBar messages."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget,QHBoxLayout,QLabel,QStatusBar

STATUS_STRIP_PATCH_VERSION='1.10.0_selected_reload_and_interaction'

class PersistentStatusBar(QStatusBar):
    """Native API, separate text channel, permanent information never hidden."""
    def __init__(self,parent=None):
        super().__init__(parent);self._text='';self._message_timer=QTimer(self)
        self._message_timer.setSingleShot(True);self._message_timer.timeout.connect(self.clearMessage)
    def showMessage(self,text,timeout=0):
        self._message_timer.stop();self._text=str(text);self.messageChanged.emit(self._text)
        if timeout:self._message_timer.start(timeout)
    def clearMessage(self):
        self._message_timer.stop();self._text='';self.messageChanged.emit('')
    def currentMessage(self):return self._text

class StatusStrip(QWidget):
    def __init__(self,bar,count,summary):
        super().__init__(bar);self.bar=bar
        bar.removeWidget(count);bar.removeWidget(summary)
        layout=QHBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(6)
        layout.addWidget(count);layout.addWidget(summary)
        count.show();summary.show()
        self.message=QLabel(self);layout.addWidget(self.message,1)
        # One permanent group at the left survives native transient messages.
        bar.insertPermanentWidget(0,self,1)

    def message_changed(self,text):
        self.message.setText(text)
