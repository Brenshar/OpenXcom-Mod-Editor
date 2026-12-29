"""Native-size atlas canvas; only visible source tiles are decoded and painted."""
from dataclasses import replace
from collections import OrderedDict
from math import floor,ceil
from weakref import ref
from PySide6.QtCore import Qt,QRect,QRectF,QTimer
from PySide6.QtGui import QImageReader,QPainter
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid
SPRITE_CANVAS_PATCH_VERSION='1.20.0_tags_manufacturing'
_sizes=OrderedDict()

def dimensions(path):
    from .unit_cosmetics_panel import _cache_key
    key=_cache_key(path)
    if key not in _sizes:
        size=QImageReader(str(path)).size();_sizes[key]=(size.width(),size.height())
        while len(_sizes)>128:_sizes.popitem(last=False)
    return _sizes[key]

class SpriteCanvas(QWidget):
    TILE=512
    def __init__(self,card):
        super().__init__(card._image);self.card=card;self.tiles=OrderedDict();self.pending=set();self.failed=set();self.visible_keys=set();self.generation=0
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.retry=QTimer(self);self.retry.setSingleShot(True);self.retry.setInterval(45);self.retry.timeout.connect(self.update)
        self.destroyed.connect(lambda *_:self.release())
    def release(self):
        from .image_service import IMAGE_BUDGET
        for key in self.tiles:IMAGE_BUDGET.release(('atlas',id(self),key))
        self.tiles.clear()
    def reset(self):
        self.generation+=1;self.pending.clear();self.failed.clear();self.visible_keys.clear();self.release();self.hide()
    def configure(self,preview,zoom):
        self.reset();self.preview=preview;self.zoom=zoom;self.native=dimensions(preview.path)
        if min(self.native)<=0:return False
        size=tuple(max(1,round(n*zoom)) for n in self.native)
        self.setFixedSize(*size);self.move(0,0);self.show();return True
    def request(self,key):
        from .image_service import image_service,IMAGE_BUDGET
        if key in self.pending or key in self.failed:return
        generation=self.generation;weak=ref(self);x,y=key
        crop=(x*self.TILE,y*self.TILE,min(self.TILE,self.native[0]-x*self.TILE),min(self.TILE,self.native[1]-y*self.TILE))
        preview=replace(self.preview,crop=crop,inventory_mode='')
        def valid():
            canvas=weak()
            return canvas is not None and isValid(canvas) and canvas.generation==generation and canvas.isVisible() and not canvas.visibleRegion().isEmpty()
        def done(image,error):
            canvas=weak()
            if canvas is None or not isValid(canvas) or not valid():return
            canvas.pending.discard(key)
            if image.isNull():
                canvas.failed.add(key);canvas.setToolTip(error or 'Could not load spritesheet tile');return
            # Downscaled tiles cost only the pixels actually painted. Keep all
            # visible tiles, evicting old offscreen tiles before reserving more.
            limit=max(16,len(canvas.visible_keys)+8)
            while len(canvas.tiles)>=limit:
                old=next((k for k in canvas.tiles if k not in canvas.visible_keys),None)
                if old is None:break
                canvas.tiles.pop(old);IMAGE_BUDGET.release(('atlas',id(canvas),old))
            cost=image.sizeInBytes()
            while not IMAGE_BUDGET.retain(('atlas',id(canvas),key),cost):
                old=next((k for k in canvas.tiles if k not in canvas.visible_keys),None)
                if old is None:
                    canvas.failed.add(key);canvas.setToolTip('Image memory budget is occupied; reopen this preview to retry.');return
                canvas.tiles.pop(old);IMAGE_BUDGET.release(('atlas',id(canvas),old))
            canvas.tiles[key]=image
            canvas.update()
            if not canvas.card._ready:
                canvas.card._ready=True;canvas.card._ready_zoom=canvas.zoom;canvas.card.previewReady.emit()
        self.pending.add(key)
        pixels=max(1,ceil(self.TILE*min(1.,self.zoom)))
        if not image_service().request(preview,(pixels,pixels),done,valid):
            self.pending.discard(key);self.retry.start()
    def paintEvent(self,event):
        if not hasattr(self,'preview'):return
        visible=event.rect().intersected(self.visibleRegion().boundingRect())
        if visible.isEmpty():return
        painter=QPainter(self);painter.fillRect(visible,Qt.transparent);painter.setRenderHint(QPainter.SmoothPixmapTransform,False)
        z=self.zoom;step=self.TILE*z
        viewport=self.visibleRegion().boundingRect()
        xs=range(max(0,floor(viewport.left()/step)),min(ceil(self.native[0]/self.TILE),ceil((viewport.right()+1)/step)))
        ys=range(max(0,floor(viewport.top()/step)),min(ceil(self.native[1]/self.TILE),ceil((viewport.bottom()+1)/step)))
        self.visible_keys={(x,y) for y in ys for x in xs}
        for y in ys:
            for x in xs:
                key=(x,y);tile=self.tiles.get(key)
                if tile is None:self.request(key);continue
                self.tiles.move_to_end(key)
                painter.drawImage(QRectF(x*step,y*step,min(self.TILE,self.native[0]-x*self.TILE)*z,min(self.TILE,self.native[1]-y*self.TILE)*z),tile)
        painter.end()
