"""Static vapor card; no animation timer or external image files."""
from PySide6.QtWidgets import QFrame,QVBoxLayout,QLabel
from PySide6.QtGui import QImage,QPixmap,QColor
from PySide6.QtCore import Qt
VAPOR_CARD_PATCH_VERSION='1.28.0'

def sample_image(plan):
    # Match the normal 40-pixel effect-card height. A 32-pixel sample area
    # holds one representative particle; the bounded static trail is to its right.
    image=QImage(212,40,QImage.Format_RGB32)
    for y in range(image.height()):
        for x in range(image.width()):image.setPixelColor(x,y,QColor(38,40,46) if (x//8+y//8)%2 else QColor(52,54,60))
    # OXCE 8.7.1 Map.cpp uses this 2x2 dither threshold mask, not solid
    # (size+1)-pixel squares. Particle.size is a threshold, not a rectangle size.
    mask=((0,2),(1,3));palette=getattr(plan,'palette',());cache={}
    def nearest(rgb):
        if not palette:return rgb
        key=tuple(rgb)
        if key not in cache:cache[key]=min(palette[1:],key=lambda p:sum((a-b)**2 for a,b in zip(p,key)))
        return cache[key]
    if palette:
        for y in range(image.height()):
            for x in range(image.width()):
                c=image.pixelColor(x,y);image.setPixelColor(x,y,QColor(*nearest((c.red(),c.green(),c.blue()))))
    def draw(x,y,size,color):
        r,g,b,co=color;opacity=round(co*255)
        for dy in range(2):
            for dx in range(2):
                if size>mask[dy][dx]:continue
                px,py=x+dx,y+dy
                if 0<=px<image.width() and 0<=py<image.height():
                    old=image.pixelColor(px,py)
                    rgb=(min(255,old.red()*opacity//255+r),min(255,old.green()*opacity//255+g),min(255,old.blue()*opacity//255+b))
                    if palette and opacity==0:continue  # Matches createTransparencyLUT.
                    image.setPixelColor(px,py,QColor(*nearest(rgb)))
    if plan.particles:
        particle=min(plan.particles,key=lambda p:(p[2],p[3][3]))
        size,color=particle[2:];draw(15,19,size,color)
        xmin=min(p[0] for p in plan.particles);xmax=max(p[0]+2 for p in plan.particles)
        ymin=min(p[1] for p in plan.particles);ymax=max(p[1]+2 for p in plan.particles)
        scale=min(1,168/max(1,xmax-xmin),32/max(1,ymax-ymin))
        for x,y,size,color in plan.particles:
            draw(round(38+(x-xmin)*scale),round(20+(y-(ymin+ymax)/2)*scale),size,color)
    return image

class VaporCard(QFrame):
    def __init__(self,plan,parent=None,zoom=1):
        super().__init__(parent);self.plan=plan;self.setObjectName('vaporPreviewCard')
        layout=QVBoxLayout(self);layout.setContentsMargins(3,3,3,3);layout.setSpacing(2)
        title=QLabel(plan.title);title.setAlignment(Qt.AlignCenter);title.setStyleSheet('font-weight:bold;');layout.addWidget(title)
        font=title.font();font.setPointSize(min(9,max(6,round(7*zoom))));title.setFont(font)
        if plan.error:
            status=QLabel('Preview unavailable: '+plan.error);status.setWordWrap(True);status.setFixedSize(round(212*zoom),round(40*zoom));status.setStyleSheet('background:#000;color:#fff;');layout.addWidget(status)
        else:
            image=QLabel();image.setPixmap(QPixmap.fromImage(sample_image(plan)).scaled(max(1,round(212*zoom)),max(1,round(40*zoom)),Qt.KeepAspectRatio,Qt.FastTransformation));layout.addWidget(image)


def loaded_palette(index):
    """Reuse a prepared original-game palette; no directory scan or game reload."""
    if hasattr(index,'_vapor_palette'):return index._vapor_palette
    from ..model.native_assets import ACTIVE
    colors=getattr(ACTIVE,'battle_palette',())
    index._vapor_palette=colors;return colors
