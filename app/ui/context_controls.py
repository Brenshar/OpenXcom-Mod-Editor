"""Shared toggle choices, persistent command menus and column controls."""
from types import MethodType
from PySide6.QtCore import Qt,QObject,QEvent,QTimer,QPoint
from PySide6.QtGui import QAction,QCursor
from PySide6.QtWidgets import QApplication,QAbstractButton,QMenu,QToolButton,QPushButton,QDialog

CONTEXT_CONTROLS_PATCH_VERSION='1.30.0'

def state_choices(button,choices,current,select):
    button._state_choices=(choices,current,select)

def cycle_choices(button,choices,current,select):
    state_choices(button,choices,current,select)
    def cycle():
        values=[value for _,value in choices];value=current()
        select(values[(values.index(value)+1)%len(values)] if value in values else values[0])
    button.clicked.connect(cycle)

class EditorMenus(QObject):
    def __init__(self,window):super().__init__(window);self.window=window;self.pressed=None;self.group_drag=None
    def eventFilter(self,obj,event):
        kind=event.type()
        if isinstance(obj,QMenu) and kind==QEvent.Show:
            from .editor_controls import configure_menu_font
            configure_menu_font(obj)
        drag=self.group_drag
        if drag is not None:
            menu,state,seen=drag
            if kind==QEvent.Hide and obj is menu:self.group_drag=None
            elif kind==QEvent.MouseMove and obj is menu:
                action=menu.actionAt(event.position().toPoint())
                if action and action.menu() and action.isCheckable() and action.isEnabled() and action not in seen:
                    actions=menu.actions();last=getattr(self,'_group_last',action)
                    a=actions.index(last) if last in actions else actions.index(action);b=actions.index(action)
                    for crossed in actions[min(a,b):max(a,b)+1]:
                        if crossed.menu() and crossed.isCheckable() and crossed.isEnabled() and crossed not in seen:
                            seen.add(crossed);crossed.setChecked(state)
                    self._group_last=action
                return True
            elif kind==QEvent.MouseButtonRelease:
                self.group_drag=None
                if obj is menu:return True
        if kind==QEvent.Show and isinstance(obj,QDialog) and obj.isModal():
            for menu in self.window.findChildren(QMenu):
                if menu.isVisible():menu.close()
        if isinstance(obj,QAbstractButton) and kind==QEvent.ContextMenu and (hasattr(obj,'_state_choices') or obj.isCheckable()):
            if not obj.isEnabled():return False
            if hasattr(obj,'_open_choice_menu'):
                obj._open_choice_menu();return True
            choices,current,select=getattr(obj,'_state_choices',([('Off',False),('On',True)],obj.isChecked,lambda value:obj.click() if obj.isChecked()!=value else None))
            old=getattr(obj,'_state_menu',None)
            if old is not None:
                from shiboken6 import isValid
                if isValid(old):old.close();old.deleteLater()
            menu=QMenu(self.window);menu.setAttribute(Qt.WA_DeleteOnClose);menu.setProperty('_close_on_select',getattr(obj,'_close_state_menu',False));obj._state_menu=menu
            menu.setProperty('_single_choice',True)
            for label,value in choices:
                if label is None:menu.addSeparator();continue
                action=menu.addAction(label);action.setCheckable(True);action.setChecked(current()==value)
                def choose(_=False,value=value):
                    select(value)
                    for a,(_,v) in zip(menu.actions(),choices):a.blockSignals(True);a.setChecked(current()==v);a.blockSignals(False)
                action.triggered.connect(choose)
            menu.popup(obj.mapToGlobal(QPoint(0,obj.height())));return True
        if isinstance(obj,QMenu) and kind==QEvent.Paint and any(a.property('partial') for a in obj.actions()):
            from PySide6.QtGui import QPainter,QPen
            QMenu.paintEvent(obj,event)
            painter=QPainter(obj);painter.setPen(QPen(obj.palette().text().color(),2))
            for action in obj.actions():
                if action.property('partial'):
                    rect=obj.actionGeometry(action);x=rect.left()+10;y=rect.center().y();painter.drawLine(x-3,y,x+3,y)
            painter.end();return True
        if isinstance(obj,QMenu) and not obj.property('_close_on_select'):
            if kind in (QEvent.MouseButtonPress,QEvent.MouseButtonRelease):
                action=obj.actionAt(event.position().toPoint())
                if action and action.isEnabled() and not action.isSeparator():
                    if action.menu():
                        rect=obj.actionGeometry(action)
                        if action.isCheckable() and event.position().x()>=rect.right()-22:
                            if kind==QEvent.MouseButtonPress and event.button()==Qt.LeftButton:
                                action.menu().popup(obj.mapToGlobal(QPoint(rect.right(),rect.top())))
                            return True
                        if action.isCheckable() and event.position().x()<obj.actionGeometry(action).right()-22:
                            if kind==QEvent.MouseButtonPress and event.button()==Qt.LeftButton:
                                state=not action.isChecked();self.group_drag=(obj,state,{action});self._group_last=action;action.menu().hide();action.setChecked(state)
                            return True
                        return False
                    # Existing check/drag handlers retain multi-row drag behavior.
                    if action.isCheckable() and not (action.actionGroup() and action.actionGroup().isExclusive()) and hasattr(obj,'_drag_filter'):return False
                    if event.button()==Qt.LeftButton:
                        if kind==QEvent.MouseButtonPress:self.pressed=(obj,action)
                        elif self.pressed==(obj,action):self.pressed=None;action.trigger()
                        return True
            if kind==QEvent.KeyPress and event.key() in (Qt.Key_Return,Qt.Key_Enter,Qt.Key_Space):
                action=obj.activeAction()
                if action and action.isEnabled() and not action.isSeparator() and not action.menu():action.trigger();return True
        if kind==QEvent.KeyPress and event.modifiers()==Qt.ControlModifier and event.key() in (Qt.Key_Left,Qt.Key_Right):
            page=self.window.tabs.currentWidget()
            visual=page._cosmetics_panel if page is self.window.units_view and page._lower_panel_mode=='cosmetics' else getattr(page,'visuals',None)
            if visual is not None and visual.isVisible():
                button=getattr(visual,'left_button' if event.key()==Qt.Key_Left else 'right_button',None)
                if button is None and event.key()==Qt.Key_Right:button=getattr(visual,'details_toggle',None)
                if button is not None and button.isVisible() and button.isEnabled():button.click();return True
        return False

def register_visual_toggles(visual):
    if hasattr(visual,'LEFT'):
        for side in ('left','right'):
            modes=getattr(visual,side.upper());button=getattr(visual,side+'_button')
            def select(value,side=side,modes=modes):
                current=getattr(visual,side+'_mode');visual.cycle_mode(side,(modes.index(value)-modes.index(current))%len(modes))
            state_choices(button,[(m,m) for m in modes],lambda side=side:getattr(visual,side+'_mode'),select)
    elif hasattr(visual,'inventory_toggle'):
        state_choices(visual.inventory_toggle,[('Battlescape art',False),('Inventory art',True)],visual.inventory_toggle.isChecked,visual.inventory_toggle.setChecked)
    elif hasattr(visual,'right_mode'):
        def select(value):
            if visual.right_mode!=value:
                visual.right_mode=value;visual._update_right_label();visual._last_soldier_signature=None
                if visual.ident:visual._preserve_scroll(visual.rebuild)
        state_choices(visual.details_toggle,[('Off','off'),('Spritesheet','spritesheet'),('Details','details')],lambda:visual.right_mode,select)

def install_column_controls(units):
    from .column_choices import populate
    from ..model.schema import UNIT_COLUMN_GROUPS,DEFAULT_VISIBLE_KEYS
    from .unit_field_modes import ARMOR_DEFAULT_KEYS
    units._col_btn.setText('Columns Units');units._col_menu.setTitle('Columns Units')
    units._armor_col_menu=QMenu('Columns Armor',units);units._armor_col_menu._armor_only=True
    units._armor_col_btn=QToolButton(units);units._armor_col_btn.setText('Columns Armor');units._armor_col_btn.setMenu(units._armor_col_menu);units._armor_col_btn.setPopupMode(QToolButton.InstantPopup)
    units._toolbar_groups[3].addWidget(units._armor_col_btn)
    def build(owner,menu,table,*,save):
        armor_only=getattr(menu,'_armor_only',False)
        allowed=[i for i,c in enumerate(owner._columns) if c.key not in ('_stats_avg','_stats_weighted') and (table is not owner.table or owner._is_armor_column(c.key)==armor_only)]
        def change(indices,show):
            if table is owner.table:owner.field_modes.set_columns(indices,show)
            else:
                for i in indices:table.setColumnHidden(i,not show)
                menu._sync_choices();owner._sync_all_footer_column_geometry();owner._save_settings()
        actions,groups=populate(owner,menu,table,owner._columns,UNIT_COLUMN_GROUPS,change,owner._column_menu_name,allowed=allowed,is_visible=(lambda i:i<len(owner._columns) and owner.field_modes.displayed(i)) if table is owner.table else None)
        first=menu.actions()[0] if menu.actions() else None
        for title,show in [('Select all',True),('Deselect all',False)]:
            a=QAction(title,menu);a.triggered.connect(lambda _=False,show=show:change(allowed,show));menu.insertAction(first,a)
        def defaults():
            if table is owner.table:
                owner.field_modes.presets['armor' if armor_only else 'unit']='custom'
                for i in allowed:owner.field_modes.base_hidden[owner._columns[i].key]=owner._columns[i].key not in (ARMOR_DEFAULT_KEYS if armor_only else DEFAULT_VISIBLE_KEYS)
                owner.field_modes.set_mode('split' if armor_only else owner.field_modes.mode);owner._refresh_column_action_states(table)
            else:
                for i in allowed:table.setColumnHidden(i,owner._columns[i].key not in (ARMOR_DEFAULT_KEYS if armor_only else DEFAULT_VISIBLE_KEYS))
                menu._sync_choices();owner._sync_all_footer_column_geometry();owner._save_settings()
        a=QAction('Restore default layout',menu);a.triggered.connect(defaults);menu.insertAction(first,a)
        if table is owner.table:
            from PySide6.QtGui import QActionGroup
            group=QActionGroup(menu);group.setExclusive(True)
            kind='armor' if armor_only else 'unit'
            anchor=next(a for a in menu.actions() if a.text()=='Restore default layout')
            for label,value in (('YAML fields — all loaded rows','all'),('YAML fields — currently listed rows','listed')):
                action=QAction(label,menu);action.setCheckable(True);group.addAction(action);menu.insertAction(anchor,action)
                action.setChecked((kind!='armor' or owner.field_modes.mode=='split') and owner.field_modes.presets[kind]==value)
                action.triggered.connect(lambda _=False,k=kind,v=value:owner.field_modes.set_preset(k,v))
            menu._view_choices=group
        if table is owner.table:
            if armor_only:owner._armor_col_individual_actions=actions;owner._armor_col_group_actions=groups
            else:owner._col_individual_actions=actions;owner._col_group_actions=groups
        else:owner._ref_col_individual_actions=actions;owner._ref_col_group_actions=groups
        return groups
    units._populate_columns_menu=MethodType(build,units)
    def sync(owner,table):
        menus=(owner._col_menu,owner._armor_col_menu) if table is owner.table else (owner._ref_col_menu,)
        for menu in menus:
            if hasattr(menu,'_sync_choices'):menu._sync_choices()
            if table is owner.table and hasattr(menu,'_view_choices'):
                kind='armor' if getattr(menu,'_armor_only',False) else 'unit'
                menu._view_choices.setExclusive(False)
                for action,value in zip(menu._view_choices.actions(),('all','listed')):
                    action.blockSignals(True)
                    action.setChecked((kind!='armor' or owner.field_modes.mode=='split') and owner.field_modes.presets[kind]==value)
                    action.blockSignals(False)
                menu._view_choices.setExclusive(True)
    units._refresh_column_action_states=MethodType(sync,units)
    units._armor_col_menu.aboutToShow.connect(lambda:build(units,units._armor_col_menu,units.table,save=True))
    units._build_columns_menu();units._build_ref_columns_menu()

def install_editor_context(window):
    units=window.units_view
    window._editor_menus=EditorMenus(window);QApplication.instance().installEventFilter(window._editor_menus)
    install_column_controls(units);register_visual_toggles(units._cosmetics_panel)
    state_choices(units._btn_heatmap,[('Off','off'),('Visible rows','visible'),('All rows','all')],units._heatmap_mode,units._on_heatmap_menu_selected)
    from .reference_views import install_units,install_domain
    install_units(units,window)
    for view in window.domain_views.values():install_domain(view)
