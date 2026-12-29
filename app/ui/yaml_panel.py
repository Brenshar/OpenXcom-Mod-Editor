"""v1.4.0 shared read-only YAML presentation and source navigation."""
from __future__ import annotations
from ..performance import timed_action
import html,re
from pathlib import Path
from PySide6.QtCore import Qt,QEvent
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QPlainTextEdit,QToolTip
from ..io.domain_text import dump
from ..model.domain_schema import IDENTITY
from .provenance_legend import (LegendSource,SourceHunk,assign_provenance_qcolors,
    grouped_legend_html,source_hunk_href,source_hunk_tooltip,open_source_hunk,open_source_hunk_link,open_legend_source_link)

YAML_PANEL_PATCH_VERSION='1.26.0'

class _ArmorContext:
    """Typed context for the shared YAML pane; never routes edits to soldiers."""
    section='armors'
    def __init__(self,view,parent):
        self.parent_widget=parent;self.session=view.session;self.units=view.units;self.window=view.window;self.ident=''
    def current(self):return (self.ident,'type',None) if self.ident else None
    def edit_yaml_field(self,field):
        from .domain_view import FieldDialog
        if self.ident:FieldDialog(self.session,'armors',self.ident,field,self.parent_widget).exec()

def configure_yaml_text(text):
    text.setReadOnly(True)
    text.setLineWrapMode(type(text).LineWrapMode.NoWrap)
    text.setTextInteractionFlags(Qt.TextSelectableByMouse|Qt.TextSelectableByKeyboard)
    text.setStyleSheet("font-family:'Courier New',monospace;background:#1e1e2e;color:#cdd6f4;")
    font=QFont(text.font());font.setFamily('Courier New');font.setPointSize(9);text.setFont(font)

class YamlPanel(QWidget):
    def __init__(self,view):
        super().__init__(view);self.view=view;self._presentation_section=view.section;self._hunks={};self._fields={};self._unsourced={}
        lay=QVBoxLayout(self);lay.setContentsMargins(0,0,0,0);lay.setSpacing(2)
        from .yaml_defaults import YamlToolbar
        bar=YamlToolbar();bar.setContentsMargins(0,0,0,0);bar.setSpacing(2)
        self.heading=QLabel('YAML');bar.addWidget(self.heading,1)
        for title,delta in (('−',-1),('+',1)):
            button=QPushButton(title);button.setFixedWidth(28);button.clicked.connect(lambda _=False,d=delta:self.adjust_font(d));bar.addWidget(button)
        lay.addLayout(bar)
        from .yaml_text import YamlText,install_wrap_button
        self.text=YamlText();configure_yaml_text(self.text)
        from .text_controls import fold_button
        fold_button(self.text,bar)
        from .yaml_defaults import install
        install(self.text,bar,view.units,self.refresh_defaults)
        install_wrap_button(self.text,bar,view.units)
        self.text.setPlaceholderText('Select a row to view YAML')
        self.text.setMouseTracking(True);self.text.viewport().setMouseTracking(True);self.text.viewport().installEventFilter(self)
        self.text.setContextMenuPolicy(Qt.CustomContextMenu);self.text.customContextMenuRequested.connect(self.context_menu)
        lay.addWidget(self.text,1)
        self.legend=QLabel();self.legend.setWordWrap(True);self.legend.setTextFormat(Qt.RichText)
        self.legend.setTextInteractionFlags(Qt.LinksAccessibleByMouse|Qt.TextSelectableByMouse|Qt.TextSelectableByKeyboard)
        self.legend.setStyleSheet('padding:2px;background:#1e1e2e;color:#cdd6f4;')
        self.legend.setOpenExternalLinks(False);self.legend.linkActivated.connect(open_legend_source_link)
        from .source_navigation import legend_context
        legend_context(self.legend)
        lay.addWidget(self.legend)
        from .yaml_defaults import status_label
        self.default_legend=status_label(self);lay.addWidget(self.default_legend)
        from .units_view import _YamlHighlighter
        self.highlighter=_YamlHighlighter(self.text.document());self.text._presentation_highlighter=self.highlighter

    def refresh_defaults(self):
        ident=getattr(self,'_definition_ident',None)
        if ident is None:return
        node=self._definition_node;origins=self._definition_origins
        self._definition_ident=None
        YamlPanel.set_definition(self,ident,node,origins)

    def adjust_font(self,delta):
        font=self.text.font();font.setPointSize(max(5,min(24,font.pointSize()+delta)))
        self.text.setFont(font);self.legend.setFont(font)
        self.view.units._settings['domain_'+self._presentation_section+'_yaml_font']=font.pointSize()
        self.view.units._schedule_settings_save()

    @timed_action('yaml_render')
    def set_definition(self,ident,node,origins):
        if (getattr(self,'_definition_ident',None)==ident
                and getattr(self,'_definition_node',None) is node
                and getattr(self,'_definition_origins',None) is origins):
            return
        self._definition_ident=ident;self._definition_node=node;self._definition_origins=origins
        self.heading.setText(ident);self._hunks={};self._fields={};self._unsourced={}
        record=self.view.session.default_target(self.view.section,ident,IDENTITY[self.view.section])
        definition_record=record
        refnode=record.node.get('refNode') if record else None
        if refnode:
            refname=refnode.get(IDENTITY[self.view.section],'?') if isinstance(refnode,dict) else str(refnode)
            node=dict(node);node['refNode']=refname
        from collections import Counter
        from .source_yaml import domain_yaml
        from .yaml_defaults import enabled
        text,rendered_fields,rendered_hunks=domain_yaml(self.view.session,self.view.section,ident,show_defaults=enabled(self.view.units))
        paths=[p for p,_ in Counter(h[0] for h in rendered_hunks.values()).most_common()]
        colors=assign_provenance_qcolors(paths,main_path=paths[0] if paths else '')
        from ..model.engine_defaults import resolve,origin_text,DEFAULT_COLOR,COMPATIBILITY_COLOR,UNRESOLVED_COLOR
        lines=text.splitlines();line_colors={};inherited=set();stack=[];semantic_kinds=set()
        for number,line in enumerate(lines):
            field=rendered_fields.get(number,'')
            record=origins.get(field) or origins.get(field.split('.')[0])
            physical=rendered_hunks.get(number)
            self._fields[number]=field
            if physical:self._hunks[number]=SourceHunk(*physical)
            else:
                _,kind=resolve(self.view.session,self.view.section,ident,field)
                semantic_kinds.add(kind)
                self._unsourced[number]=origin_text(self.view.session,self.view.section,ident,field,kind) or 'Pending value — this field has no saved source hunk yet.'
                if kind in ('engine_default','compatibility','unresolved','required'):
                    line_colors[number]=DEFAULT_COLOR if kind=='engine_default' else COMPATIBILITY_COLOR if kind=='compatibility' else UNRESOLVED_COLOR
            if record and physical:
                if record.ident!=ident:inherited.add(field.split('.')[-1])
                elif record.path in colors:line_colors[number]=colors[record.path]
        self.highlighter.configure(key_line_colors=line_colors,refnode_keys=inherited,link_lines=set(self._hunks))
        scroll=self.text.verticalScrollBar().value()
        self.text.setPlainText(text);self.text.set_selected_id(ident);self.highlighter.rehighlight();self.text.verticalScrollBar().setValue(scroll)
        entries=[];seen=set()
        for record in origins.values():
            if record.path in seen:continue
            seen.add(record.path)
            entries.append(LegendSource(record.path,Path(record.path).name,str(record.info.get('mod_id','')),str(record.info.get('mod_name','')),int(getattr(record.info['loaded'],'order',0))))
        legend=grouped_legend_html(entries,colors,max_mod_order=max((r.order for r in entries),default=0),main_path=paths[0] if paths else '')
        from .yaml_defaults import show_status
        show_status(self.default_legend,semantic_kinds)
        self.legend.setText(legend);self.legend.setVisible(bool(legend))
        from .text_panel_theme import refresh
        refresh(self)
        size=self.view.units._settings.get('domain_'+self._presentation_section+'_yaml_font')
        if size:
            font=self.text.font();font.setPointSize(max(5,min(24,int(size))));self.text.setFont(font);self.legend.setFont(font)

    def clear(self):
        self._definition_ident=None;self._definition_node=None;self._definition_origins=None
        self.text.clear();self.legend.clear();self.default_legend.clear();self.default_legend.hide();self._hunks={};self._fields={};self._unsourced={}
        from .original_panels import source_notice
        source_notice(self.text,'')
    def toPlainText(self):return self.text.toPlainText()

    def set_armor_context(self,ident):
        self._selected_armor_id=ident
        if getattr(self,'context_mode','')=='Armor' and hasattr(self,'_render_armor'):
            self._render_armor()

    def context_menu(self,pos):
        menu=self.text.createStandardContextMenu();line=self.text.cursorForPosition(pos).blockNumber()
        if line in self._hunks:
            from .source_navigation import add_source_actions
            field=self._fields.get(line,'');text=self.text.document().findBlockByNumber(line).text()
            if field.endswith('.index'):text=field.rsplit('.',1)[0]+': '+text.split(':',1)[-1]
            add_source_actions(menu,self._hunks[line],self,text)
            field=self._fields[line]
            if field not in (IDENTITY[self.view.section],'refNode'):
                menu.addAction('Choose / move source…',lambda:self.view.edit_yaml_field(field))
            current=self.view.current()
            if current:
                from .relationship_navigation import add_links
                add_links(menu,self.view.session,self.view.window,self.view.section,current[0],field)
        self.text.add_fold_actions(menu,line)
        current=self.view.current()
        if current:
            from .field_source_menu import add_history
            add_history(menu,self,self.view.session,self.view.section,current[0],self._fields.get(line,''),self._hunks.get(line))
        menu.exec(self.text.mapToGlobal(pos))

    def eventFilter(self,watched,event):
        if watched is self.text.viewport() and event.type() in (QEvent.MouseMove,QEvent.MouseButtonRelease):
            line=self.text.cursorForPosition(event.position().toPoint()).blockNumber();hunk=self._hunks.get(line)
            if event.type()==QEvent.MouseMove:
                match=re.match(r'^(\s*)([^\s#:\-][^:]*):',self.text.document().findBlockByNumber(line).text())
                on_key=bool(match and match.start(2)<=self.text.cursorForPosition(event.position().toPoint()).positionInBlock()<=match.end(2))
                self.text.viewport().setCursor(Qt.IBeamCursor if hunk and on_key else Qt.IBeamCursor)
                if hunk and on_key:QToolTip.showText(event.globalPosition().toPoint(),source_hunk_tooltip(hunk),self.text)
                elif on_key and line in self._unsourced:QToolTip.showText(event.globalPosition().toPoint(),self._unsourced[line],self.text)
            elif hunk and event.button()==Qt.LeftButton and self._on_source_key(event.position().toPoint()):
                return False
        return super().eventFilter(watched,event)

    def _on_source_key(self,pos):
        cursor=self.text.cursorForPosition(pos)
        match=re.match(r'^(\s*)([^\s#:\-][^:]*):',cursor.block().text())
        return bool(match and match.start(2)<=cursor.positionInBlock()<=match.end(2))
