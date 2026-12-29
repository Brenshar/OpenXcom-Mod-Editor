"""v1.4.0 bounded shared preview storage and viewport-first background work.

The budget accounts for cached images and retained live preview pixels. Decoder
working buffers are transient and are measured separately from retained storage.
QPixmap creation and widget updates always remain on the application thread.
"""
from __future__ import annotations
from collections import OrderedDict
from threading import RLock
from weakref import WeakSet,ref
import math
from time import perf_counter
from ..performance import monitor
from PySide6.QtCore import QObject,Signal,Slot,QRunnable,QThreadPool,QTimer,QEvent,Qt,QSize
from PySide6.QtGui import QImage,QImageReader,QPainter
from PySide6.QtWidgets import QApplication

IMAGE_SERVICE_PATCH_VERSION='1.28.0'

def image_has_visible_pixels(image):
    if image.isNull():return False
    if not image.hasAlphaChannel():return True
    alpha=image.convertToFormat(QImage.Format_Alpha8)
    # Ignore row padding, which is not initialized pixel data.
    data=alpha.constBits();stride=alpha.bytesPerLine();width=alpha.width()
    return any(any(data[y*stride:y*stride+width]) for y in range(alpha.height()))

class ImageBudget:
    def __init__(self,limit=96*1024*1024):
        self.limit=limit;self.entries=OrderedDict();self.live={};self.lock=RLock();self.peak=0
    def _cost(self,value):
        if isinstance(value,QImage):return value.sizeInBytes()
        if isinstance(value,tuple):return sum(self._cost(v) for v in value)
        if hasattr(value,'width') and hasattr(value,'height'):return value.width()*value.height()*4
        return 0
    def _used(self):return sum(cost for _,cost in self.entries.values())+sum(self.live.values())
    def _trim(self):
        while self.entries and self._used()>self.limit:self.entries.popitem(last=False)
        self.peak=max(self.peak,self._used())
    def put(self,key,value):
        with self.lock:
            self.entries.pop(key,None);cost=self._cost(value)
            if cost<=self.limit:self.entries[key]=(value,cost)
            self._trim()
    def get(self,key,default=None):
        with self.lock:
            if key not in self.entries:return default
            self.entries.move_to_end(key);return self.entries[key][0]
    def retain(self,owner,cost):
        with self.lock:
            old=self.live.pop(owner,0)
            if sum(self.live.values())+cost>self.limit:
                if old:self.live[owner]=old
                return False
            if cost:self.live[owner]=cost
            self._trim();return True
    def release(self,owner):
        with self.lock:self.live.pop(owner,None)
    def stats(self):
        with self.lock:return {'limit':self.limit,'cached':sum(c for _,c in self.entries.values()),'live':sum(self.live.values()),'peak':self.peak,'entries':len(self.entries)}

IMAGE_BUDGET=ImageBudget()

class BudgetCache:
    """Mapping-like LRU view used by the existing image/composite renderers."""
    def __init__(self,namespace):self.namespace=namespace
    def get(self,key,default=None):return IMAGE_BUDGET.get((self.namespace,key),default)
    def __setitem__(self,key,value):IMAGE_BUDGET.put((self.namespace,key),value)
    def __contains__(self,key):return self.get(key) is not None
    def __getitem__(self,key):
        value=self.get(key)
        if value is None:raise KeyError(key)
        return value
    def __len__(self):
        with IMAGE_BUDGET.lock:return sum(k[0]==self.namespace for k in IMAGE_BUDGET.entries)
    def move_to_end(self,key):self.get(key)
    def popitem(self,last=True):
        with IMAGE_BUDGET.lock:
            keys=[k for k in IMAGE_BUDGET.entries if k[0]==self.namespace]
            if not keys:raise KeyError('empty cache')
            key=keys[-1] if last else keys[0];value=IMAGE_BUDGET.entries.pop(key)[0]
            return key[1],value
    def clear(self):
        with IMAGE_BUDGET.lock:
            for key in list(IMAGE_BUDGET.entries):
                if key[0]==self.namespace:IMAGE_BUDGET.entries.pop(key,None)

class _Result(QObject):done=Signal(object)

def resource_key(preview,size):
    from .unit_cosmetics_panel import _cache_key
    paths=(preview.path,)+tuple(preview.image_paths or ())
    signatures={p:_cache_key(p) for p in dict.fromkeys(paths) if p}
    return (tuple(signatures[p] for p in paths if p),preview.crop,preview.composite_layout,
            preview.composite_parts,tuple(preview.frame_parts),bool(preview.uses_green_transparency),getattr(preview,'inventory_mode',''),tuple(size))

_inventory_layers=BudgetCache('inventory-keyed')
def inventory_layer(path):
    from .unit_cosmetics_panel import _load_raw_image,_cache_key,_apply_openxcom_green_transparency
    key=_cache_key(path)
    image=_inventory_layers.get(key)
    if image is None:
        from .inventory_framing import transparent_inventory
        image=transparent_inventory(_load_raw_image(path))
        _inventory_layers[key]=image
    return image

def render_image(preview,size):
    if preview.slot=='battlescape_sheet' and preview.crop is not None:
        from PySide6.QtGui import QImageReader
        from PySide6.QtCore import QRect
        reader=QImageReader(preview.path);reader.setClipRect(QRect(*preview.crop))
        from .unit_cosmetics_panel import _apply_magenta_transparency
        image=_apply_magenta_transparency(reader.read())
        if preview.uses_green_transparency and not image.isNull():
            from .unit_cosmetics_panel import _apply_openxcom_green_transparency
            image=_apply_openxcom_green_transparency(image)
        if size and not image.isNull() and max(size)<512:
            image=image.scaled(*size,Qt.KeepAspectRatio,Qt.FastTransformation)
        return image

    from .unit_cosmetics_panel import _PreviewCard,_apply_openxcom_green_transparency
    if preview.composite_layout in ('handStrip','frameStrip'):
        from .unit_cosmetics_panel import _load_raw_image
        frames=[];sources={};padded=0
        for path,crop in preview.frame_parts:
            if path not in sources:sources[path]=_load_raw_image(path)
            frame=sources[path]
            if frame.isNull():return QImage()
            if crop:
                x,y,w,h=crop
                if x>=frame.width() or y>=frame.height() or x+w<=0 or y+h<=0:padded+=1
                # ExtraSprites subdivides the declared canvas, including blank
                # padding outside a smaller source image. QImage.copy pads it.
                frame=frame.copy(x,y,w,h)
            frames.append(frame)
        if not frames:return QImage()
        image=QImage(sum(f.width() for f in frames),max(f.height() for f in frames),QImage.Format_ARGB32_Premultiplied);image.fill(Qt.transparent)
        painter=QPainter(image);x=0
        for frame in frames:painter.drawImage(x,0,frame);x+=frame.width()
        painter.end()
        if padded:image.setText('_editor_frame_padding',f'{padded} of {len(frames)} frames are blank padding outside the source image; check the declared sheet dimensions and animation index.')
    elif preview.composite_layout=='inventoryLayers':
        images=[]
        from .unit_cosmetics_panel import _load_raw_image
        for path in preview.image_paths:
            image=inventory_layer(path)
            if image.isNull():return QImage()
            images.append(image)
        if not images:return QImage()
        image=QImage(max(i.width() for i in images),max(i.height() for i in images),QImage.Format_ARGB32_Premultiplied);image.fill(Qt.transparent)
        painter=QPainter(image)
        for layer in images:painter.drawImage(0,0,layer)
        painter.end()
    elif getattr(preview,'inventory_mode','') or (preview.uses_green_transparency and preview.slot=='inventory'):image=inventory_layer(preview.path)
    else:image=_PreviewCard._image_for_preview(None,preview)
    if image.isNull():return image
    if getattr(preview,'inventory_mode',''):
        from .inventory_framing import frame_inventory
        if preview.reference_key=='customArmorPreviewIndex' and preview.crop is not None:
            image=image.copy(*preview.crop)
        else:image=frame_inventory(image,preview.inventory_mode)
    elif preview.crop is not None:
        x,y,w,h=preview.crop
        if not (w>0 and h>0 and 0<=x<image.width() and 0<=y<image.height()):return QImage()
        image=image.copy(x,y,min(w,image.width()-x),min(h,image.height()-y))
    if not getattr(preview,'inventory_mode','') and preview.uses_green_transparency and preview.slot!='inventory' and preview.composite_layout not in {'2x2','2x2_floorob','drawingRoutine0Front','drawingRoutine2x2Front'}:
        image=_apply_openxcom_green_transparency(image)
    if size and (image.width()>size[0] or image.height()>size[1]):
        image=image.scaled(QSize(*size),Qt.KeepAspectRatio,Qt.FastTransformation)
    return image

class _Job(QRunnable):
    def __init__(self,key,preview,size):
        super().__init__();self.key=key;self.preview=preview;self.size=size;self.result=_Result()
        self.enqueued=perf_counter();log=monitor();self.context=log.context() if log else {}
        latest=getattr(log,'_latest_inputs',{}).get(self.context.get('tab','')) if log else None
        if latest:self.context['interaction_id']=latest[0]
    def run(self):
        start=perf_counter()
        try:
            image=render_image(self.preview,self.size);error=''
            if not image.isNull() and not image_has_visible_pixels(image):image.setText('_editor_transparent','1')
        except Exception as exc:image=QImage();error=str(exc)
        current=monitor()
        if current:current.record('preview_decode_compose',duration_ms=round((perf_counter()-start)*1000,3),
            queue_wait_ms=round((start-self.enqueued)*1000,3),asset_entry_id=self.preview.subject_id,slot=self.preview.slot,
            status='error' if error or image.isNull() else 'ok',**self.context)
        self.result.done.emit((self.key,image,error))

class ImageService(QObject):
    def __init__(self,parent=None):
        super().__init__(parent);self.cards=WeakSet();self.jobs={};self.cache=BudgetCache('thumbnails')
        self.pool=QThreadPool(self);self.pool.setMaxThreadCount(2)
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.setInterval(0);self.timer.timeout.connect(self.scan)
        self.decoded=0;self.hits=0;self.stale=0;self.max_inflight=0;self._popups=[];self._probes=[]
        QApplication.instance().installEventFilter(self)
    def watch(self,card):self.cards.add(card);self.wake()
    def wake(self):
        if not self.timer.isActive():self.timer.start()
    def eventFilter(self,watched,event):
        if event.type() in (QEvent.Show,QEvent.Hide,QEvent.Move,QEvent.Resize,QEvent.Wheel):self.wake()
        return False
    def scan(self):
        from shiboken6 import isValid
        for preview,size,callback,valid in list(self._popups):
            if not valid():self._popups.remove((preview,size,callback,valid));continue
            if self.request(preview,size,callback,valid):self._popups.remove((preview,size,callback,valid))
        for card in list(self.cards):
            if not isValid(card):self.cards.discard(card);continue
            card._viewport_changed()
        for preview,size,callback,valid in list(self._probes):
            if not valid() or self.request(preview,size,callback,valid):self._probes.remove((preview,size,callback,valid))
    def request(self,preview,size,callback,valid):
        key=resource_key(preview,size);cached=self.cache.get(key)
        from ..performance import cache_event
        if cached is not None:
            cache_event('thumbnail.hit');self.hits+=1
            if valid():callback(QImage(cached),'')
            return True
        if key in self.jobs:
            cache_event('thumbnail.coalesced');self.jobs[key][1].append((callback,valid));return True
        cache_event('thumbnail.miss')
        if len(self.jobs)>=2:return False
        job=_Job(key,preview,size);self.jobs[key]=(job,[(callback,valid)])
        job.result.done.connect(self.complete,Qt.QueuedConnection);self.max_inflight=max(self.max_inflight,len(self.jobs));self.pool.start(job)
        return True
    @Slot(object)
    def complete(self,result):
        key,image,error=result;item=self.jobs.pop(key,None)
        if item is None:return
        self.decoded+=1
        callbacks=item[1];live=[(cb,valid) for cb,valid in callbacks if valid()]
        if live and not image.isNull():self.cache[key]=QImage(image)
        self.stale+=len(callbacks)-len(live)
        for callback,valid in live:
            if valid():callback(QImage(image),error)
        self.wake()
    def popup(self,preview,callback,valid):
        self._popups=[(p,s,cb,v) for p,s,cb,v in self._popups if v()]
        # A popup is screen-bounded; no native full atlas is retained eagerly.
        screen=QApplication.primaryScreen();rect=screen.availableGeometry() if screen else None
        size=(max(1,rect.width()-40),max(1,rect.height()-40)) if rect else (1280,800)
        self._popups.append((preview,size,callback,valid));self.wake()
    def probe(self,preview,size,callback,valid):
        self._probes.append((preview,size,callback,valid));self.wake()
    def stats(self):return dict(IMAGE_BUDGET.stats(),decoded=self.decoded,hits=self.hits,stale=self.stale,inflight=len(self.jobs),max_inflight=self.max_inflight,queued=len(self._popups))

_service=None
def image_service():
    global _service
    if _service is None:_service=ImageService(QApplication.instance())
    return _service
