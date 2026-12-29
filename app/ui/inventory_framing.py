"""Inventory canvas framing, performed on decoded pixels in the image worker."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage,QPainter

INVENTORY_FRAMING_PATCH_VERSION='1.15.1_inventory_and_visual_refinements'

def transparent_inventory(image):
    if image.isNull():return image
    image=image.convertToFormat(QImage.Format_ARGB32)
    # Qt performs the colour-mask work in native code, preserving existing alpha.
    for green in (0xff00ff00,0xff00fc00):
        image.setAlphaChannel(image.createMaskFromColor(green,Qt.MaskOutColor))
    return image

def artwork_bounds(image):
    """Bounds of nontransparent pixels; ignore Alpha8 scanline padding."""
    alpha=image.convertToFormat(QImage.Format_Alpha8)
    data=alpha.constBits();stride=alpha.bytesPerLine();width=alpha.width()
    left=width;top=alpha.height();right=bottom=0
    for y in range(alpha.height()):
        row=bytes(data[y*stride:y*stride+width]);trimmed=row.strip(b'\0')
        if not trimmed:continue
        left=min(left,len(row)-len(row.lstrip(b'\0')))
        right=max(right,len(row.rstrip(b'\0')));top=min(top,y);bottom=y+1
    return None if right<=left else (left,top,right,bottom)

def frame_inventory(image,mode):
    bounds=artwork_bounds(image)
    # Normal art retains its source origin. Reduced art trims more canvas around
    # the conventional left-side inventory area, without identifying a figure.
    x,y,right,bottom=(0,20,160,180) if mode=='reduced' else (0,0,200,200)
    if bounds:
        l,t,r,b=bounds
        x=min(x,l);y=min(y,t);right=max(right,r);bottom=max(bottom,b)
    width=right-x;height=bottom-y
    if mode=='reduced':
        side=max(width,height);right=x+side;bottom=y+side
    canvas=QImage(right-x,bottom-y,QImage.Format_ARGB32_Premultiplied);canvas.fill(Qt.transparent)
    painter=QPainter(canvas);painter.drawImage(-x,-y,image);painter.end()
    return canvas
