"""Remembered text-panel theme, shared by native YAML and rich Details views."""
import re
from PySide6.QtGui import QColor,QAction,QActionGroup
from PySide6.QtWidgets import QLabel
TEXT_PANEL_THEME_PATCH_VERSION='1.30.0'

def owner_units(widget):
    while widget is not None:
        units=getattr(widget,'units_view',None) or getattr(widget,'units',None)
        if units is not None:return units
        if hasattr(widget,'_settings'):return widget
        widget=widget.parentWidget() if hasattr(widget,'parentWidget') else None
    return None

def is_light(widget):
    units=owner_units(widget)
    return bool(units and units._settings.get('textPanelTheme','Dark')=='Light')

def theme_color(color,document):
    color=QColor(color)
    if document is not None and document.property('textPanelLight'):
        h,s,l,a=color.getHslF()
        color.setHslF(h,min(1.,max(.35,s)),min(.25,l),a)
    return color

def themed_html(text,light):
    if not light:return text
    def replace(match):
        value=match[0].lower()
        if value in ('#1e1e2e','#11111b'):return '#ffffff'
        if value in ('#cdd6f4','#f2f2f2','#ffffff'):return '#202030'
        color=QColor(value);h,s,l,a=color.getHslF();color.setHslF(h,min(1.,max(.35,s)),min(.25,l),a)
        return color.name()
    def css(value):return re.sub(r'#[0-9a-fA-F]{6}\b',replace,value)
    if '<' not in text:return css(text)
    # Change presentation attributes, never visible source values or URLs that
    # happen to contain a hexadecimal color literal.
    return re.sub(r'''(\bstyle\s*=\s*)(["'])(.*?)\2''',lambda m:m[1]+m[2]+css(m[3])+m[2],text,flags=re.I|re.S)

def apply_html(widget,text):
    widget._text_panel_original_html=text
    from PySide6.QtWidgets import QTextEdit
    QTextEdit.setHtml(widget,themed_html(text,is_light(widget)))

def style_panel(widget,light):
    original=getattr(widget,'_text_panel_original_style',None)
    if original is None:original=widget.styleSheet();widget._text_panel_original_style=original
    widget.setProperty('textPanelLight',light)
    if hasattr(widget,'document'):widget.document().setProperty('textPanelLight',light)
    bg,fg=('#ffffff','#202030') if light else ('#1e1e2e','#cdd6f4')
    if original:widget.setStyleSheet(themed_html(original,light))
    else:widget.setStyleSheet('background:'+bg+';color:'+fg+';')

def apply(window):
    from .yaml_text import YamlText
    from .unit_cosmetics_panel import _NoWheelTextEdit
    light=is_light(window)
    panes=window.findChildren(YamlText)+window.findChildren(_NoWheelTextEdit)
    for pane in panes:
        if pane.property('textPanelLight') is not None and bool(pane.property('textPanelLight'))==light:continue
        style_panel(pane,light)
        highlighter=getattr(pane,'_presentation_highlighter',None)
        if highlighter:highlighter.rehighlight()
        if isinstance(pane,YamlText):pane._highlight_selection()
        elif hasattr(pane,'_text_panel_original_html'):
            apply_html(pane,pane._text_panel_original_html);pane.restore_group_state()
    labels=[window.units_view._source_legend,window.units_view._default_legend]
    for view in window.domain_views.values():
        labels.extend((view.details.legend,view.details.default_legend))
        visual=getattr(view,'visuals',None)
        if visual is not None and hasattr(visual,'legend'):labels.append(visual.legend)
    panels=[window.units_view._cosmetics_panel]+[getattr(view,'visuals',None) for view in window.domain_views.values()]
    for panel in panels:
        for name in ('_details_legend','_details_title','_details_card'):
            item=getattr(panel,name,None)
            if item is not None:labels.append(item)
    for label in labels:
        # Recover the canonical dark HTML on every refresh, not a repeatedly
        # transformed light copy. Text set by renderers replaces this cache.
        current=label.text() if isinstance(label,QLabel) else None
        if current is not None:
            previous=getattr(label,'_themed_text',None)
            if current!=previous:label._original_theme_text=current
            themed=themed_html(getattr(label,'_original_theme_text',current),light)
            label.setText(themed);label._themed_text=themed
        style_panel(label,light)

def install(window):
    units=window.units_view
    units._settings['textPanelTheme']=units._read_settings().get('textPanelTheme','Dark')
    menus=[units._command_menus['View']] if hasattr(units,'_command_menus') else []
    # Use the existing View menu so no top-level menu or toolbar is introduced.
    from PySide6.QtWidgets import QMenu
    if not menus:
        menus=[m for m in units.findChildren(QMenu) if m.title().replace('&','')=='View'][:1]
    menus.extend(view.menus['View'] for view in window.domain_views.values())
    actions=[];retained=[]
    for menu in menus:
        submenu=menu.addMenu('Text panel theme');group=QActionGroup(submenu);group.setExclusive(True)
        retained.extend((submenu,group,submenu.menuAction()))
        for name in ('Dark','Light'):
            action=QAction(name,submenu);action.setCheckable(True);group.addAction(action);submenu.addAction(action);actions.append((name,action))
            def choose(_=False,name=name):
                units._settings['textPanelTheme']=name
                for value,item in actions:item.setChecked(value==name)
                apply(window);units._schedule_settings_save()
            action.triggered.connect(choose)
            action.setChecked(units._settings['textPanelTheme']==name)
    window._text_theme_actions=actions
    window._text_theme_menus=retained
    apply(window)

def refresh(widget):
    window=widget.window()
    if hasattr(window,'domain_views'):apply(window)
