"""v1.6.0 contextual source navigation shared by YAML, Details and legends."""
from pathlib import Path
import re
from PySide6.QtCore import Qt,QEvent,QObject,QUrl
from PySide6.QtGui import QDesktopServices,QTextDocument
from PySide6.QtWidgets import QMenu
from .provenance_legend import SourceHunk,source_hunk_from_href,open_source_hunk
SOURCE_NAVIGATION_PATCH_VERSION='1.18.0_yaml_presentation'

def owner_index(widget):
    current=widget
    while current is not None:
        units=getattr(current,'units_view',None) or getattr(current,'units',None)
        if units is not None and hasattr(units,'_cosmetics_index'):return units._cosmetics_index
        if hasattr(current,'_cosmetics_index'):return current._cosmetics_index
        current=current.parent() if hasattr(current,'parent') else None
    return None

def sprite_target(index,text,source_path=''):
    if index is None:return None
    from ..model import cosmetics_index as ci
    fields={'bigSprite':'BIGOBS.PCK','floorSprite':'FLOOROB.PCK','handSprite':'HANDOB.PCK','specialIconSprite':'SPICONS.DAT','customArmorPreviewIndex':'CustomArmorPreviews','customItemPreviewIndex':'CustomItemPreviews'}
    match=re.search(r'\b('+ '|'.join(fields)+r')\s*[:=]\s*(?:\{[^}]*?index\s*:\s*)?(-?\d+)',text)
    if match:
        field=match[1];number=int(match[2]);sheet=fields[field]
    else:
        resource=re.search(r'\b(BIGOBS\.PCK|FLOOROB\.PCK|HANDOB\.PCK|SPICONS\.DAT|CustomArmorPreviews|CustomItemPreviews)\[(-?\d+)\]',text,re.I)
        if not resource:return None
        sheet=next((name for name in fields.values() if name.casefold()==resource[1].casefold()),resource[1]);number=int(resource[2]);field=next(key for key,value in fields.items() if value==sheet)
    # Explicit source context uses the same field-origin mod lookup as rendering.
    lookup=None
    explicit=re.search(r'\bmod(?:Id|_id)?\s*:\s*["\']?([^,}\s"\']+)',text)
    if explicit:lookup=explicit[1]
    elif source_path:
        for entry in index.items.values():
            origin=ci._field_origin(entry,field)
            if origin and str(origin.path)==str(source_path):
                raw=ci._value(entry.node,field)
                try:value=int(raw.get('index') if isinstance(raw,dict) else raw)
                except (TypeError,ValueError):continue
                if value==number:lookup=ci._item_sprite_lookup_mod(entry,field)[0];break
    record=ci._item_sprite_record(index,number,sheet,lookup)
    if not record:return None
    entry,start,*_=record;files=entry.node.get('files',{})
    try:line=int(files.lc.key(start)[0])
    except (AttributeError,KeyError,TypeError):
        from .provenance_legend import find_source_hunk
        hunk=find_source_hunk(str(entry.origin.path),str(start),section='extraSprites',entry_id=sheet)
        if not hunk:return None
        return sheet,number,hunk
    return sheet,number,SourceHunk(str(entry.origin.path),line,line)

def add_source_actions(menu,hunk,parent,text=''):
    if hunk is not None:
        name=Path(hunk.path).name
        menu.addSeparator()
        menu.addAction(f'Open {name} at line {hunk.start_line+1}',lambda:open_source_hunk(hunk,parent))
    target=sprite_target(owner_index(parent),text,hunk.path if hunk else '')
    if target:
        sheet,number,dest=target
        menu.addAction(f'Open {sheet}[{number}] definition — {Path(dest.path).name}, line {dest.start_line+1}',lambda:open_source_hunk(dest,parent))

def legend_context(label):
    """Keep rich source colouring/selectability without one-click navigation."""
    label.setOpenExternalLinks(False)
    try:label.linkActivated.disconnect()
    except (RuntimeError,TypeError):pass
    label.setTextInteractionFlags(Qt.TextSelectableByMouse|Qt.TextSelectableByKeyboard)
    label.setContextMenuPolicy(Qt.CustomContextMenu)
    def show(pos):
        # QLabel has no public anchorAt. Its QTextDocument uses the same width,
        # font and wrapping; hit-test the document anchor at the context click.
        doc=QTextDocument();doc.setDefaultFont(label.font());doc.setHtml(label.text());doc.setTextWidth(label.contentsRect().width());doc.setDocumentMargin(label.margin())
        href=doc.documentLayout().anchorAt(pos)
        hunk=source_hunk_from_href(href)
        if not hunk:
            path=QUrl(href).toLocalFile()
            if path:hunk=SourceHunk(path,0,0)
        menu=QMenu(label)
        menu.addAction('Copy',lambda:__import__('PySide6.QtWidgets',fromlist=['QApplication']).QApplication.clipboard().setText(label.selectedText() or doc.toPlainText()))
        add_source_actions(menu,hunk,label)
        menu.exec(label.mapToGlobal(pos))
    label.customContextMenuRequested.connect(show)
