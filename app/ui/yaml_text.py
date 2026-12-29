"""Native plain-text wrapping with one remembered preference for YAML panes."""
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import QPlainTextEdit,QPushButton,QApplication
from PySide6.QtCore import QPointF,Signal,Qt,QPoint,QRect
from PySide6.QtGui import QTextCursor,QTextCharFormat,QColor,QPainter,QPolygon
from PySide6.QtWidgets import QTextEdit
import re,os
YAML_TEXT_PATCH_VERSION='1.19.0_inline_collections'

class YamlText(QPlainTextEdit):
    foldsChanged=Signal()
    def __init__(self,parent=None):
        super().__init__(parent);self._yaml_wrap=False;self._compact_indent=''
        self._folds={};self._collapsed=set();self._selected_id='';self._fold_mode='';self._view_key=None;self._fold_states={};self._hidden_ends={}
        self._fold_hits={};self._fold_press=None
        from PySide6.QtWidgets import QStyle
        self._scrollbar_extent=max(4,round(self.style().pixelMetric(QStyle.PM_ScrollBarExtent,None,self)/2))
        self.setMouseTracking(True);self.viewport().setMouseTracking(True)

    def scrollContentsBy(self,dx,dy):
        # Folding can make Qt normalize the scrollbar while it is already
        # scrolling hidden blocks. Do not recursively enter that same layout.
        if getattr(self,'_yaml_scrolling',False):return
        self._yaml_scrolling=True
        try:super().scrollContentsBy(dx,dy)
        finally:self._yaml_scrolling=False

    def setStyleSheet(self,text):
        extent=getattr(self,'_scrollbar_extent',7)
        if '{' not in text:text='*{'+text+'}'
        # Scope dimensions only; leave the active style's handle/track colors.
        text+=f' QScrollBar:vertical{{width:{extent}px;}} QScrollBar:horizontal{{height:{extent}px;}} QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:{extent}px;}} QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal{{width:{extent}px;}}'
        super().setStyleSheet(text)
    def set_yaml_wrap(self,enabled):
        self._yaml_wrap=bool(enabled)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth if enabled else QPlainTextEdit.LineWrapMode.NoWrap)

    def setPlainText(self,text):
        super().setPlainText(text);self._compact_indent=''
        lines=text.splitlines()
        prefixes=[line[:len(line)-len(line.lstrip(' \t'))] for line in lines if line.strip()]
        self._compact_indent=os.path.commonprefix(prefixes) if prefixes else ''
        self._folds={};self._collapsed=set();self._fold_mode='';self._view_key=None
        self.configure_folding('collections')

    def set_selected_id(self,ident):
        self._selected_id=str(ident or '');self._highlight_selection()

    def clear(self):
        self._selected_id='';self.setPlainText('')

    def _highlight_selection(self):
        selections=[]
        for number in self._folds:
            block=self.document().findBlockByNumber(number)
            match=re.match(r'^(\s*(?:-\s+)?)([^:#]+):',block.text())
            if match:
                selection=QTextEdit.ExtraSelection();cursor=QTextCursor(block)
                cursor.setPosition(block.position()+len(match[1]));cursor.setPosition(block.position()+match.end(2),QTextCursor.KeepAnchor)
                selection.cursor=cursor;fmt=QTextCharFormat();fmt.setFontUnderline(True);selection.format=fmt;selections.append(selection)
        if self._selected_id:
            from .yaml_folding import comment_start
            pattern=re.compile(r'(?<![A-Za-z0-9_])'+re.escape(self._selected_id)+r'(?![A-Za-z0-9_])')
            block=self.document().firstBlock();collections=[];scalar_indent=None
            while block.isValid():
                text=block.text()
                code=text[:comment_start(text)];indent=len(code)-len(code.lstrip())
                if scalar_indent is not None:
                    if not code.strip() or indent>scalar_indent:block=block.next();continue
                    scalar_indent=None
                if code.strip():
                    while collections and collections[-1]>=indent:collections.pop()
                match=re.match(r'^(\s*(?:-\s+)?)([^:#]+):\s*(.*)$',code)
                own_identity=bool(match and match[2].strip() in ('type','id','name'))
                if match and re.fullmatch(r'[|>][+\-\d]*',match[3].strip()):scalar_indent=len(match[1])
                in_collection=bool(collections or match and match[3].lstrip().startswith(('[','{')) or code.lstrip().startswith('- ') and not match)
                if match and not match[3].strip():collections.append(len(match[1]))
                for m in pattern.finditer(code) if in_collection and not own_identity else ():
                    selection=QTextEdit.ExtraSelection();cursor=QTextCursor(block)
                    start=len(text[:m.start()].encode('utf-16-le'))//2;end=len(text[:m.end()].encode('utf-16-le'))//2
                    cursor.setPosition(block.position()+start);cursor.setPosition(block.position()+end,QTextCursor.KeepAnchor)
                    selection.cursor=cursor;fmt=QTextCharFormat();light=bool(self.property('textPanelLight'))
                    fmt.setForeground(QColor('#3d3000' if light else '#fff4a3'));fmt.setBackground(QColor('#fff0a0' if light else '#5c4c00'))
                    selection.format=fmt;selections.append(selection)
                block=block.next()
        self.setExtraSelections(selections)

    def configure_folding(self,mode='',key=None):
        from .yaml_folding import fold_ranges
        self._fold_mode=mode;self._view_key=key
        self._folds=fold_ranges(self.toPlainText().splitlines(),mode)
        self._collapsed=set(self._fold_states.get(key,self._folds if mode=='missions' else ())) & self._folds.keys()
        self._apply_visibility();self._highlight_selection();self.foldsChanged.emit()

    def _apply_visibility(self):
        hidden=set()
        for header in self._collapsed:
            for start,end in self._folds.get(header,()):hidden.update(range(start,end))
        self._hidden_ends={};end=-1
        for n in sorted(hidden,reverse=True):
            if n+1 not in hidden:end=n+1
            self._hidden_ends[n]=end
        block=self.document().firstBlock();leading=True
        while block.isValid():
            blank=not block.text().strip();visible=block.blockNumber() not in hidden and not (leading and blank)
            if not blank:leading=False
            block.setVisible(visible);block.setLineCount(max(1,block.layout().lineCount()) if visible else 0);block=block.next()
        self.document().markContentsDirty(0,self.document().characterCount());self.viewport().update()

    def toggle_fold(self,header):
        if header not in self._folds:return
        if header in self._collapsed:self._collapsed.remove(header)
        else:self._collapsed.add(header)
        self._save_folds()

    def set_all_expanded(self,expanded):
        self._collapsed=set() if expanded else set(self._folds);self._save_folds()

    def _save_folds(self):
        if self._view_key is not None:
            self._fold_states[self._view_key]=set(self._collapsed)
            while len(self._fold_states)>64:self._fold_states.pop(next(iter(self._fold_states)))
        self._apply_visibility();self._highlight_selection();self.foldsChanged.emit()

    def add_fold_actions(self,menu,line):
        headers=[n for n,ranges in self._folds.items() if n<=line<max(b for _,b in ranges)]
        if headers:
            header=max(headers);name='raceWeights' if self._fold_mode=='missions' else 'block'
            menu.addAction(('Expand ' if header in self._collapsed else 'Collapse ')+name,lambda:self.toggle_fold(header))
        if self._folds:
            menu.addAction('Expand all',lambda:self.set_all_expanded(True));menu.addAction('Collapse all',lambda:self.set_all_expanded(False))

    def mouseDoubleClickEvent(self,event):
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self,event):
        self._fold_dragged=False
        self._fold_press=(event.position().toPoint(),self._fold_at(event.position().toPoint())) if event.button()==Qt.LeftButton else None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self,event):
        press=self._fold_press;self._fold_press=None
        super().mouseReleaseEvent(event)
        if press and press[1] is not None and not self._fold_dragged and (event.position().toPoint()-press[0]).manhattanLength()<QApplication.startDragDistance():self.toggle_fold(press[1])

    def _fold_at(self,pos):
        return next((n for n,rect in self._fold_hits.items() if rect.contains(pos)),None)

    def mouseMoveEvent(self,event):
        if self._fold_press and (event.position().toPoint()-self._fold_press[0]).manhattanLength()>=QApplication.startDragDistance():self._fold_dragged=True
        super().mouseMoveEvent(event)
        self.viewport().setCursor(Qt.PointingHandCursor if self._fold_at(event.position().toPoint()) is not None else Qt.IBeamCursor)

    def _align_visible_lines(self):
        if not self._compact_indent:return
        shift=self.fontMetrics().horizontalAdvance(self._compact_indent.expandtabs(8))
        block=self.firstVisibleBlock();bottom=self.viewport().height()
        while block.isValid():
            if not block.isVisible() and block.blockNumber() in self._hidden_ends:
                block=self.document().findBlockByNumber(self._hidden_ends[block.blockNumber()]);continue
            bounds=self.blockBoundingGeometry(block).translated(self.contentOffset())
            if bounds.top()>bottom:break
            layout=block.layout()
            if block.isVisible() and layout.lineCount():
                line=layout.lineAt(0);line.setPosition(QPointF(self.document().documentMargin()-shift,line.y()))
            block=block.next()

    def paintEvent(self,event):
        self._align_visible_lines();super().paintEvent(event)
        self._fold_hits={};painter=QPainter(self.viewport());color=QColor('#4e6474' if self.property('textPanelLight') else '#9fb5c8')
        painter.setPen(Qt.NoPen);painter.setBrush(color)
        block=self.firstVisibleBlock()
        while block.isValid():
            if not block.isVisible() and block.blockNumber() in self._hidden_ends:
                block=self.document().findBlockByNumber(self._hidden_ends[block.blockNumber()]);continue
            if self.blockBoundingGeometry(block).translated(self.contentOffset()).top()>self.viewport().height():break
            if block.isVisible() and block.blockNumber() in self._folds:
                match=re.match(r'^(\s*(?:-\s+)?)([^:#]+):',block.text())
                if match:
                    cursor=QTextCursor(block);cursor.setPosition(block.position()+len(match[1]));rect=self.cursorRect(cursor)
                    x=max(3,rect.x()-10);y=rect.center().y()
                    points=[QPoint(x,y-4),QPoint(x,y+4),QPoint(x+5,y)] if block.blockNumber() in self._collapsed else [QPoint(x-1,y-3),QPoint(x+6,y-3),QPoint(x+3,y+2)]
                    painter.drawPolygon(QPolygon(points))
                    width=self.fontMetrics().horizontalAdvance(match[2])+14
                    self._fold_hits[block.blockNumber()]=QRect(x-2,rect.top(),width,rect.height())
            block=block.next()
        painter.end()

    def cursorForPosition(self,pos):
        self._align_visible_lines();return super().cursorForPosition(pos)

def install_wrap_button(text,bar,units):
    button=QPushButton('Wrap',text.parentWidget());button.setCheckable(True)
    button.setFixedWidth(44)
    button.setToolTip('Wrap long YAML lines to the panel width. Copying retains text and newlines.')
    bar.addWidget(button);text.wrap_button=button
    registry=getattr(units,'_yaml_wrap_controls',None)
    if registry is None:registry=[];units._yaml_wrap_controls=registry
    registry.append((text,button))
    def toggle(enabled):
        units._settings['yamlTextWrap']=bool(enabled)
        for pane,control in registry:
            control.blockSignals(True);control.setChecked(enabled);control.blockSignals(False)
            pane.set_yaml_wrap(enabled)
        units._schedule_settings_save()
    button.toggled.connect(toggle)
    if 'yamlTextWrap' not in units._settings:
        units._settings['yamlTextWrap']=bool(units._read_settings().get('yamlTextWrap',True))
    enabled=bool(units._settings['yamlTextWrap'])
    button.blockSignals(True);button.setChecked(enabled);button.blockSignals(False)
    text.set_yaml_wrap(enabled)
    text.fold_buttons=[]
    return button
