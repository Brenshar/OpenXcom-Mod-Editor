"""Interactive field-layer navigation over loaded source records only."""
from pathlib import Path
import html
from PySide6.QtCore import Qt,QObject,QEvent,QTimer
from PySide6.QtWidgets import QFrame,QVBoxLayout,QTextBrowser,QToolTip
from .provenance_legend import SourceHunk,open_source_hunk
from ..model.field_history import history,localized_name
from ..model.domain_project import MISSING
FIELD_HOVER_PATCH_VERSION='1.17.2_composite_yaml'

def preview(value,depth=0):
    if depth>2:return '…'
    if isinstance(value,dict):
        from itertools import islice
        text='{'+', '.join(str(k)+': '+preview(v,depth+1) for k,v in islice(value.items(),6))+(' …' if len(value)>6 else '')+'}'
    elif isinstance(value,(list,tuple)):text='['+', '.join(preview(v,depth+1) for v in value[:6])+(' …' if len(value)>6 else '')+']'
    elif value is None:text='null'
    elif isinstance(value,bool):text='true' if value else 'false'
    else:text=str(value)
    return text[:180]+('…' if len(text)>180 else '')

class FieldHover(QObject):
    def __init__(self,viewport,session,context):
        super().__init__(viewport);self.viewport=viewport;self.session=session;self.context=context
        self.popup=QFrame(viewport.window(),Qt.ToolTip);self.popup.setAttribute(Qt.WA_ShowWithoutActivating)
        layout=QVBoxLayout(self.popup);layout.setContentsMargins(3,3,3,3)
        self.browser=QTextBrowser(self.popup);self.browser.setOpenLinks(False);layout.addWidget(self.browser)
        self.browser.anchorClicked.connect(self.navigate);self.targets={}
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.timeout.connect(self.hide_if_outside)
        viewport.installEventFilter(self);self.popup.installEventFilter(self);self.browser.viewport().installEventFilter(self)
        editor=viewport.parentWidget()
        if hasattr(editor,'verticalScrollBar'):editor.verticalScrollBar().valueChanged.connect(self.popup.hide)
        session.changed.connect(self.popup.hide)
    def hide_if_outside(self):
        if not any(w.underMouse() for w in (self.viewport,self.popup,self.browser,self.browser.viewport())):self.popup.hide()
    def navigate(self,url):
        target=self.targets.get(url.toString())
        if target:open_source_hunk(target,self.viewport.window())
        self.popup.hide()
    def show(self,section,ident,field,position):
        self.targets={}
        if field=='_label':
            name,key,origin,hunk=localized_name(self.session,section,ident)
            rows=[f'<b>{html.escape(name)}</b>',html.escape('Language key: '+key)]
            if origin:
                label=html.escape(str(origin.path))
                if hunk:
                    target=SourceHunk(hunk[0],hunk[1],hunk[2]);self.targets['source:0']=target
                    label=f'<a href="source:0">{label} — line {target.start_line+1}</a>'
                rows.append(label)
            else:rows.append('No translation loaded for the selected language.')
        else:
            layers=history(self.session,section,ident,field)
            if not layers:self.popup.hide();return False
            value=self.session.value(section,ident,field)
            if section=='units':
                from ..model.domain_visuals import unit_row
                value=unit_row(self.session,ident).get(field,value)
            if value is MISSING:value=layers[0].value
            rows=[f'<b>{html.escape(field)}</b><br>Current value: {html.escape(preview(value))}']
            for n,layer in enumerate(layers):
                label=('Effective source' if layer.effective else 'Earlier layer')+': '+preview(layer.value)
                href='source:'+str(n);self.targets[href]=SourceHunk(layer.path,layer.line,layer.line)
                rows.append(f'{html.escape(label)}<br><a href="{href}">{html.escape(layer.mod)} — {html.escape(Path(layer.path).name)} — line {layer.line+1}</a>')
        QToolTip.hideText();self.browser.setHtml('<br><br>'.join(rows))
        self.popup.resize(500,min(350,max(90,len(rows)*50)))
        screen=self.viewport.screen();area=screen.availableGeometry()
        position.setX(min(position.x(),area.right()-self.popup.width()));position.setY(min(position.y(),area.bottom()-self.popup.height()))
        self.popup.move(position);self.popup.show();return True
    def eventFilter(self,watched,event):
        if watched is self.viewport:
            if event.type()==QEvent.ToolTip:
                context=self.context(event.pos())
                if context and self.show(*context,event.globalPos()):return True
            elif event.type() in (QEvent.Wheel,QEvent.MouseButtonPress,QEvent.KeyPress):self.popup.hide()
            elif event.type()==QEvent.Leave:self.timer.start(350)
        elif event.type()==QEvent.Leave:self.timer.start(350)
        return False

def install_text(text,session,context):text._field_hover=FieldHover(text.viewport(),session,context)

def install_table(view,session):
    def context(pos):
        index=view.table.indexAt(pos)
        if not index.isValid():return None
        model=view.table.model()
        while hasattr(model,'mapToSource'):
            index=model.mapToSource(index);model=model.sourceModel()
        if not index.isValid() or index.column()>=len(model._cols):return None
        if index.row()>=len(model.ids if hasattr(model,'ids') else model._rows):return None
        section=getattr(view,'section','units')
        ident=model.ids[index.row()] if hasattr(model,'ids') else str(model._rows[index.row()].get('type',''))
        field=model._cols[index.column()].key
        if field.startswith('_armor.'):
            section='armors';ident=str(model._rows[index.row()].get('armor',''));field=field[7:]
        if field.startswith('_') and field!='_label':return None
        return section,ident,field
    view._field_hover=FieldHover(view.table.viewport(),session,context)

def install_units(units,session):
    install_table(units,session)
    def context(pos):
        row=units._current_source_row()
        if row<0 or row>=len(units._rows):return None
        mode=units._side_panel_mode
        if mode not in ('yaml','armor','alienraces'):return None
        section='armors' if mode in ('armor','alienraces') else 'units'
        ident=str(units._rows[row].get('armor' if section=='armors' else 'type',''))
        pane=units._detail_pane;revision=pane.document().revision()
        if getattr(pane,'_hover_revision',None)!=revision:
            from .source_yaml import line_fields
            pane._hover_fields=line_fields(pane.toPlainText().splitlines());pane._hover_revision=revision
        field=pane._hover_fields.get(pane.cursorForPosition(pos).blockNumber(),'')
        return (section,ident,field) if field else None
    install_text(units._detail_pane,session,context)
