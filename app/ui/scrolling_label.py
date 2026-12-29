"""Bounded selectable sound names with delayed overflow scrolling, v1.13.0."""
from PySide6.QtCore import Qt,QTimer,QSize
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QLabel,QSizePolicy

SCROLLING_LABEL_PATCH_VERSION='1.13.0_research_and_relationships'

class ScrollingLabel(QLabel):
    def __init__(self,text='',parent=None):
        super().__init__(text,parent);self.offset=0;self.pause=0
        self.setMinimumWidth(120);self.setMaximumWidth(320);self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.timer=QTimer(self);self.timer.setInterval(40);self.timer.timeout.connect(self.advance)
    def sizeHint(self):return QSize(220,super().sizeHint().height())
    def minimumSizeHint(self):return QSize(120,super().minimumSizeHint().height())
    def setText(self,text):
        super().setText(text);self.offset=0;self.pause=25;self.update_timer()
    def update_timer(self):
        if self.isVisible() and self.fontMetrics().horizontalAdvance(self.text())>self.width()-4:self.timer.start()
        else:self.timer.stop();self.offset=0
    def showEvent(self,event):super().showEvent(event);self.update_timer()
    def hideEvent(self,event):self.timer.stop();super().hideEvent(event)
    def resizeEvent(self,event):super().resizeEvent(event);self.update_timer()
    def advance(self):
        if self.pause:self.pause-=1;return
        limit=max(0,self.fontMetrics().horizontalAdvance(self.text())-self.width()+8)
        self.offset+=1
        if self.offset>limit:self.offset=0;self.pause=25
        self.update()
    def paintEvent(self,event):
        if not self.offset:return super().paintEvent(event)
        painter=QPainter(self);painter.setPen(self.palette().color(self.foregroundRole()))
        painter.setClipRect(self.rect());painter.drawText(self.rect().adjusted(-self.offset,0,0,0),Qt.AlignLeft|Qt.AlignVCenter,self.text())
