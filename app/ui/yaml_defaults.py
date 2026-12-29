"""Shared defaults visibility, responsive YAML toolbars and semantic keys."""
import html
from PySide6.QtWidgets import QHBoxLayout,QLayout,QPushButton,QWidget,QLabel
from PySide6.QtCore import Qt,QRect,QSize
from PySide6.QtGui import QTextCursor
YAML_DEFAULTS_PATCH_VERSION='1.26.0'

def enabled(units):return bool(units._settings.get('yamlShowDefaults',False))

class YamlToolbar(QHBoxLayout):
    """Retain QBoxLayout insertion APIs; flow complete controls onto new rows."""
    def hasHeightForWidth(self):return True
    def minimumSize(self):
        items=[self.itemAt(i) for i in range(self.count()) if self.itemAt(i).widget() and not self.itemAt(i).widget().isHidden()]
        return QSize(max((i.minimumSize().width() for i in items),default=0),max((i.sizeHint().height() for i in items),default=0))
    def heightForWidth(self,width):return self._flow(QRect(0,0,width,0),True)
    def setGeometry(self,rect):QLayout.setGeometry(self,rect);self._flow(rect,False)
    def _flow(self,rect,test):
        x=rect.x();y=rect.y();height=0;spacing=max(2,self.spacing())
        for n in range(self.count()):
            item=self.itemAt(n);widget=item.widget()
            if widget is None or widget.isHidden():continue
            hint=item.sizeHint();width=min(max(0,rect.width()),hint.width())
            if x>rect.x() and x+width>rect.right()+1:x=rect.x();y+=height+spacing;height=0
            if not test:item.setGeometry(QRect(x,y,width,hint.height()))
            x+=width+spacing;height=max(height,hint.height())
        return y+height-rect.y()

def install(text,bar,units,refresh):
    if 'yamlShowDefaults' not in units._settings:
        units._settings['yamlShowDefaults']=bool(units._read_settings().get('yamlShowDefaults',False))
    group=QWidget(text.parentWidget());row=QHBoxLayout(group);row.setContentsMargins(0,0,0,0);row.setSpacing(2)
    fold=text.fold_all_button;bar.removeWidget(fold);row.addWidget(fold)
    button=QPushButton('Defaults',group);button.setCheckable(True)
    button.setToolTip('Show engine-supplied default values in all YAML panels. Authored and inherited values stay visible.')
    row.addWidget(button);bar.addWidget(group);text.defaults_button=button
    registry=getattr(units,'_yaml_default_controls',None)
    if registry is None:registry=[];units._yaml_default_controls=registry
    registry.append((text,button,refresh))
    button.setChecked(enabled(units))
    def toggle(value):
        units._settings['yamlShowDefaults']=bool(value)
        for pane,control,render in tuple(registry):
            control.blockSignals(True);control.setChecked(value);control.blockSignals(False)
            preserve_view(pane,render)
        units._schedule_settings_save()
    button.toggled.connect(toggle)
    return button

def preserve_view(pane,render):
    from .source_yaml import line_fields
    old=pane.toPlainText().splitlines();fields=line_fields(old)
    def keys(lines,paths):
        seen={};result={}
        for n,line in enumerate(lines):
            key=(paths.get(n,''),line.strip());count=seen.get(key,0);seen[key]=count+1;result[n]=(*key,count)
        return result
    before=keys(old,fields);cursor=pane.textCursor();block=cursor.blockNumber();column=cursor.positionInBlock()
    end=pane.document().findBlock(cursor.anchor());end_col=cursor.anchor()-end.position()
    anchor=before.get(end.blockNumber());selected=before.get(block)
    first=before.get(pane.firstVisibleBlock().blockNumber())
    collapsed={before[n] for n in pane._collapsed if n in before}
    h=pane.horizontalScrollBar().value()
    render()
    after=keys(pane.toPlainText().splitlines(),line_fields(pane.toPlainText().splitlines()));lookup={key:n for n,key in after.items()}
    pane._collapsed={lookup[k] for k in collapsed if k in lookup and lookup[k] in pane._folds}
    pane._apply_visibility();pane._highlight_selection();pane.foldsChanged.emit()
    if selected in lookup:
        target=pane.document().findBlockByNumber(lookup[selected]);position=target.position()+min(column,max(0,target.length()-1))
        restored=QTextCursor(pane.document())
        if anchor in lookup:
            target=pane.document().findBlockByNumber(lookup[anchor]);restored.setPosition(target.position()+min(end_col,max(0,target.length()-1)));restored.setPosition(position,QTextCursor.KeepAnchor)
        else:restored.setPosition(position)
        pane.setTextCursor(restored)
    if first in lookup:pane.verticalScrollBar().setValue(lookup[first])
    pane.horizontalScrollBar().setValue(h)

def status_label(parent):
    label=QLabel(parent);label.setWordWrap(True);label.setTextFormat(Qt.RichText);label.hide()
    label.setStyleSheet('padding:2px;background:#1e1e2e;color:#cdd6f4;')
    return label

def status_html(kinds):
    from ..model.engine_defaults import DEFAULT_COLOR,COMPATIBILITY_COLOR,UNRESOLVED_COLOR
    choices=(('engine_default','Engine default',DEFAULT_COLOR),('compatibility','Compatibility fallback',COMPATIBILITY_COLOR),('unresolved','Context-dependent',UNRESOLVED_COLOR),('required','Required value',UNRESOLVED_COLOR))
    return '&nbsp;&nbsp; '.join('<span style="color:'+color+';">■&nbsp;'+html.escape(label)+'</span>' for kind,label,color in choices if kind in kinds)

def show_status(label,kinds):
    text=status_html(kinds)
    from .text_panel_theme import themed_html,is_light
    shown=themed_html(text,is_light(label))
    label._original_theme_text=text;label._themed_text=shown
    label.setText(shown);label.setVisible(bool(text))
