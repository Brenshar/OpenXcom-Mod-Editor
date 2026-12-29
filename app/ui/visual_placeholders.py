"""Nominal empty visual slots. No asset lookup, file reads or image service."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame,QVBoxLayout,QLabel

VISUAL_PLACEHOLDERS_PATCH_VERSION='1.13.0_research_and_relationships'

NATIVE_SIZES={'standing':(32,40),'inventory':(240,300),'corpse_bigob':(32,48),
    'floor_object':(32,40),'handheld':(256,40),'death_animation':(96,40),
    'gib_bigob':(32,48),'gib_floor_object':(32,40),'gib_death':(96,40),
    'codex':(320,200),'battlescape_sheet':(384,320),'weapon':(32,48)}

def empty_preview(title,slot):
    from ..model.cosmetics_index import CosmeticPreviewImage
    return CosmeticPreviewImage(title,None,slot=slot,box_size=NATIVE_SIZES[slot],visual_state='UNAVAILABLE')

class PhantomCard(QFrame):
    def __init__(self,title,slot,message,parent=None):
        super().__init__(parent);self.slot=slot;self.body=QLabel(message,self)
        self.body.setAlignment(Qt.AlignCenter);self.body.setWordWrap(True)
        self.body.setStyleSheet('border:1px dashed #9198a0;background:rgba(128,140,150,10);color:#858b93;')
        self.title=QLabel(title,self);self.title.setAlignment(Qt.AlignCenter)
        layout=QVBoxLayout(self);layout.setContentsMargins(1,1,1,1);layout.setSpacing(1)
        layout.addWidget(self.title);layout.addWidget(self.body)
        self.setToolTip(message);self.set_zoom(1.)
    def set_zoom(self,zoom):
        width,height=NATIVE_SIZES[self.slot];scale=zoom*(1.5 if self.slot=='standing' else 1.)
        self.body.setFixedSize(max(1,round(width*scale)),max(1,round(height*scale)))
        self.setFixedWidth(self.body.width()+2);self.adjustSize()

def freeze_layout(layout):
    """Refresh child minimum geometry before an ancestor measures its lane."""
    from PySide6.QtWidgets import QWidget,QLayout
    layout.invalidate();layout.activate()
    widget=layout.parentWidget()
    if widget is not None:
        minimum=layout.minimumSize();hint=layout.sizeHint()
        widget.setMinimumSize(minimum);widget.resize(hint.expandedTo(minimum));widget.updateGeometry()

def install_unit_phantoms(panel):
    panel._mode_phantoms={}
    for key,title,slot,message in [('codex','UFOpedia','codex','No UFOpedia entries for this unit'),
            ('weapons','Weapons/items','weapon','No weapons/items assigned'),
            ('sheet','Spritesheet','battlescape_sheet','No spritesheet defined')]:
        card=PhantomCard(title,slot,message,panel._mode_row);card.hide()
        panel._mode_layout.addWidget(card,0,Qt.AlignLeft|Qt.AlignTop);panel._mode_phantoms[key]=card

def apply_unit_phantoms(panel):
    if not hasattr(panel,'_mode_phantoms'):return
    for card in panel._mode_phantoms.values():card.hide();card.set_zoom(panel._ui_zoom())
    if panel._current_row is None:
        panel._mode_phantoms['codex'].body.setText('Select an entry to view visuals')
        panel._mode_phantoms['codex'].show();return
    panel._mode_phantoms['codex'].body.setText('No UFOpedia entries for this unit')
    if panel.left_mode!='Image group' and not any(not c.isHidden() for c in panel._codex_cards):panel._mode_phantoms['codex'].show()
    if panel.right_mode=='Weapons/items' and not any(slot.startswith('weapon_col_') and not card.isHidden() for slot,card in panel._visible_cards):panel._mode_phantoms['weapons'].show()
    if panel.right_mode=='Spritesheet' and not panel._active_sheet:panel._mode_phantoms['sheet'].show()
    # The intentional None right lane never has a phantom, including expanded UFOpedia.
