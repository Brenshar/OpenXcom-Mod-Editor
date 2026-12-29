"""v1.9.0: audio controls overlay the datasheet without owning layout space."""
from PySide6.QtCore import QObject,QEvent,QPoint,QTimer

FLOATING_SOUNDS_PATCH_VERSION='1.9.0_visual_modes_and_shared_panels'

class FloatingSounds(QObject):
    def __init__(self,anchor,player,enabled):
        super().__init__(anchor)
        self.anchor=anchor;self.player=player;self.enabled=enabled;self._placing=False
        self.window=anchor.window()
        # A child overlay stays with this editor, never creates an OS window,
        # and is deliberately absent from every splitter/layout.
        player.setParent(self.window)
        current=anchor
        while current is not None:
            current.installEventFilter(self)
            current=current.parentWidget()
        player.installEventFilter(self)
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.timeout.connect(self.place)
        self.timer.start(0)

    def eventFilter(self,watched,event):
        if event.type() in (QEvent.Show,QEvent.Hide,QEvent.Resize,QEvent.Move,QEvent.LayoutRequest):
            if not self._placing:self.timer.start(0)
        return False

    def place(self):
        from shiboken6 import isValid
        if not isValid(self.anchor) or not isValid(self.player) or not isValid(self.window):return
        self._placing=True
        try:
            visible=self.anchor.isVisible() and self.enabled()
            if not visible:
                if not self.player.isHidden():self.player.stop()
                if self.player._duration_probing_enabled:self.player.set_panel_active(False)
                self.player.hide();return
            if not self.player._duration_probing_enabled:self.player.set_panel_active(True)
            width=min(self.window.width(),max(360,self.player.sizeHint().width()))
            self.player.resize(width,self.player.sizeHint().height())
            self.player.layout().activate();self.player.adjustSize()
            height=self.player.sizeHint().height()
            point=self.anchor.mapTo(self.window,QPoint(self.anchor.width(),0))
            self.player.setGeometry(max(0,min(self.window.width()-width,point.x()-width)),max(0,point.y()-height-2),width,height)
            self.player.show();self.player.raise_()
        finally:self._placing=False
