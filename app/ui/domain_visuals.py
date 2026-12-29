"""v1.4.0 Items, Soldiers and Alien Races reuse shared preview cards and services."""
from __future__ import annotations
from ..performance import timed_action,phase
from dataclasses import replace
from PySide6.QtCore import Qt,QTimer,QPoint,QEvent
from PySide6.QtGui import QAction,QFont,QFontMetrics
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,QComboBox,
    QPushButton,QScrollArea,QSizePolicy,QFrame)
from ..model import cosmetics_index as ci
from ..model.domain_schema import race_member_name
from ..model.domain_visuals import (visual_index,domain_report,item_previews,item_sounds,
    ITEM_SOUND_FIELDS,unit_row,unit_inventory,armor_options,armor_appearances,appearance_preview)
from .unit_cosmetics_panel import (UnitCosmeticsPanel,_PreviewCard,_NoWheelTextEdit,
    _cosmetics_report_to_html,_WheelScrollArea)
from .unit_sounds_player import UnitSoundsPlayer
from .units_view import _ScrollableColumnsMenu
from .editor_controls import configure_menu_font

DOMAIN_VISUALS_PATCH_VERSION='1.28.0'

class _SelectorButton(QPushButton):
    """Keep the selector's prefix readable instead of centre-clipping long ids."""
    def __init__(self,text,parent=None):
        super().__init__(text,parent);self._full_text=text
        self.setMinimumWidth(0);self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self._full_text,Qt.ElideRight,max(1,self.width()-12)))

class ItemVisuals(UnitCosmeticsPanel):
    def __init__(self,view):
        self.view=view;super().__init__(view)
        # Reuse the existing cards, source interactions, zoom and sound player.
        # Only their layout ownership differs from the Units arrangement.
        while self._top_visual_outer.count():
            item=self._top_visual_outer.takeAt(0)
            if item.widget():item.widget().hide()
        self._item_hand_row=QWidget(self._visual_wrap);self._item_hand_layout=QHBoxLayout(self._item_hand_row)
        self._item_bottom_row=QWidget(self._visual_wrap);self._item_bottom_layout=QHBoxLayout(self._item_bottom_row)
        for layout in (self._item_hand_layout,self._item_bottom_layout):
            layout.setContentsMargins(0,0,0,0);layout.setSpacing(1)
        self._item_bottom_layout.addWidget(self._codex_panel,0,Qt.AlignLeft|Qt.AlignTop)
        self._item_bottom_layout.addWidget(self._details_card,0,Qt.AlignLeft|Qt.AlignTop);self._item_bottom_layout.addStretch(1)
        self._visual_outer.addWidget(self._item_hand_row,0,Qt.AlignLeft|Qt.AlignTop)
        self._visual_outer.addWidget(self._item_bottom_row,0,Qt.AlignLeft|Qt.AlignTop)
    def _version_title(self):return 'Visuals — Items'
    def _make_sounds_player(self,parent):
        return UnitSoundsPlayer(parent,categories=tuple(ITEM_SOUND_FIELDS),resolver=item_sounds)
    def _resolved_content_for_row(self,row,index):
        ident=str(row['type'])
        from ..model.asset_reports import item_asset_report
        return item_asset_report(self.view.session,index,ident),item_previews(index,ident,self._codex_mode)
    def set_definition(self,ident):
        if ident is None:self.clear();return
        self.set_unit({'type':ident},visual_index(self.view.session))
    def set_unit(self,row,index):
        super().set_unit(row,index)
        for layout in (self._top_visual_outer,self._item_hand_layout):
            while layout.count():layout.takeAt(0)
        self._standing_card.hide()
        cards=[(slot,card) for slot,card in self._visible_cards if slot!='standing']
        top=[card for slot,card in cards if slot in ('inventory','floor_object')]
        top.extend(card for slot,card in cards if slot.startswith('weapon_col_'))
        for card in top:self._top_visual_outer.addWidget(card,0,Qt.AlignLeft|Qt.AlignTop);card.show()
        for slot,card in cards:
            if slot=='handheld':self._item_hand_layout.addWidget(card,0,Qt.AlignLeft|Qt.AlignTop);card.show()
        self._top_visual_outer.addStretch(1);self._item_hand_layout.addStretch(1)
        self._apply_sheet_details_only_visibility();self._finalize_visual_size()
    def _apply_sheet_details_only_visibility(self):
        if not hasattr(self,'_item_hand_row'):return super()._apply_sheet_details_only_visibility()
        reduced=self._swap_top_btn.isChecked()
        self._top_visual_row.setVisible(not reduced);self._item_hand_row.setVisible(not reduced)
        self._codex_panel.setVisible(self._codex_mode and any(not card.isHidden() for card in self._codex_cards))
        self._details_card.setVisible(bool(self._report.toPlainText().strip()))
        self._sounds_player.setVisible(self._sounds_toggle_btn.isChecked())
    def _finalize_visual_size_now(self):
        for layout in (self._item_hand_layout,self._item_bottom_layout):layout.invalidate();layout.activate()
        super()._finalize_visual_size_now()

class _ChoiceMenu(_ScrollableColumnsMenu):
    def __init__(self,title,choices,current,callback,parent):
        super().__init__(title,parent);self.setProperty('_preserve_choice_order',True);self.setProperty('_single_choice',True)
        configure_menu_font(self);self._action_lifetimes=[]
        self.setProperty('_close_on_select',title=='Armor')
        for n,(label,value) in enumerate(choices):
            if label is None:self.add_column_separator();continue
            action=QAction(label,self);action.setCheckable(True);action.setChecked(value==current)
            action.setData(value)
            action.toggled.connect(lambda _checked,v=value:self._choose(v,callback))
            self.add_column_action(action);self._action_lifetimes.append(action)
        self._menu_action_lifetime=self.menuAction()
    def _choose(self,value,callback):
        if self.property('_close_on_select'):self.close()
        callback(value)
        for action in self._column_actions:
            action.blockSignals(True);action.setChecked(action.data()==value);action.blockSignals(False)

class _GridVisuals(QWidget):
    def __init__(self,view):
        super().__init__(view);self.view=view;self.ident=None;self._cards=[];self._choice_menu=None;self._card_pool=[]
        self._pool_host=QWidget(self);self._pool_host.hide()
        self._zoom_steps=[.125,.25,.5,.75,1.,1.25,1.5,2.,3.,4.];self._zoom_index=7;self._zoom=2.
        lay=QVBoxLayout(self);lay.setContentsMargins(0,0,0,0);lay.setSpacing(2)
        self.header=QHBoxLayout();lay.addLayout(self.header)
        self.title=QLabel('Visuals');self.title.setStyleSheet('font-weight:bold;padding:3px;');self.header.addWidget(self.title,1)
        self.zoom_out=QPushButton('−');self.zoom_out.clicked.connect(lambda:self._step_zoom(-1));self.header.addWidget(self.zoom_out)
        self.zoom_reset=QPushButton('200%');self.zoom_reset.clicked.connect(lambda:self.set_zoom(2.));self.header.addWidget(self.zoom_reset)
        self.zoom_in=QPushButton('+');self.zoom_in.clicked.connect(lambda:self._step_zoom(1));self.header.addWidget(self.zoom_in)
        self.zoom_out.setFixedWidth(24);self.zoom_reset.setFixedWidth(52);self.zoom_in.setFixedWidth(24)
        self.details_toggle=QPushButton('Details');self.details_toggle.setCheckable(True);self.header.addWidget(self.details_toggle)
        self.details_font_buttons=[]
        for label,delta in (('−',-1),('+',1)):
            button=QPushButton(label);button.setFixedSize(24,22);button.setToolTip('Details text size')
            button.clicked.connect(lambda _=False,d=delta:self._details_font_size(d));button.hide()
            self.details_toggle.toggled.connect(button.setVisible);self.header.addWidget(button);self.details_font_buttons.append(button)
        self.scroll=_WheelScrollArea();self.scroll.setWidgetResizable(True);lay.addWidget(self.scroll,1)
        self.host=QWidget();self.content_layout=QVBoxLayout(self.host);self.content_layout.setContentsMargins(0,0,0,0);self.content_layout.setSpacing(2)
        self.art_host=QWidget();self.art_host.setSizePolicy(QSizePolicy.Minimum,QSizePolicy.Maximum)
        self.grid=QGridLayout(self.art_host);self.grid.setContentsMargins(2,2,2,2);self.grid.setSpacing(2)
        self.content_layout.addWidget(self.art_host,0,Qt.AlignLeft|Qt.AlignTop)
        self.scroll.setWidget(self.host)
        self.details_scroll=QWidget(self.host);self.details_scroll.hide()
        details_layout=QVBoxLayout(self.details_scroll);details_layout.setContentsMargins(1,1,1,1);details_layout.setSpacing(1)
        self.content_layout.addWidget(self.details_scroll,0,Qt.AlignLeft|Qt.AlignTop);self.content_layout.addStretch(1)
        self._scroll_target=None;self._scroll_generation=0
        self.scroll.viewport().installEventFilter(self)
        for bar in (self.scroll.horizontalScrollBar(),self.scroll.verticalScrollBar()):
            bar.sliderPressed.connect(self._cancel_scroll_restore)
            bar.actionTriggered.connect(self._cancel_scroll_restore)
            bar.rangeChanged.connect(self._restore_scroll_position)
        self.report=_NoWheelTextEdit();self.report.setReadOnly(True)
        self.report.setStyleSheet("background:#1e1e2e;color:#cdd6f4;font-family:'Courier New',monospace;");details_layout.addWidget(self.report)
        font=self.report.font();font.setFamily('Courier New');font.setPointSize(9);self.report.setFont(font)
        self.details_controls=QWidget(self.details_scroll);controls=QHBoxLayout(self.details_controls);controls.setContentsMargins(0,0,0,0)
        controls.addWidget(QLabel('Details'),1)
        for button in self.details_font_buttons:
            self.header.removeWidget(button);button.setParent(self.details_controls);controls.addWidget(button);button.show()
        details_layout.insertWidget(0,self.details_controls)
        self.legend=QLabel();self.legend.setWordWrap(True);self.legend.setTextFormat(Qt.RichText)
        self.legend.setTextInteractionFlags(Qt.LinksAccessibleByMouse|Qt.TextSelectableByMouse)
        self.legend.setStyleSheet('padding:2px;background:#1e1e2e;color:#cdd6f4;');details_layout.addWidget(self.legend)
        from .provenance_legend import open_legend_source_link
        self.legend.linkActivated.connect(open_legend_source_link)
        from .source_navigation import legend_context
        legend_context(self.legend)
        self.details_toggle.toggled.connect(self.details_scroll.setVisible)
        self.details_toggle.toggled.connect(lambda visible:self.update_report() if visible and self.ident is not None else None)
    def _cancel_scroll_restore(self,*_):
        self._scroll_target=None;self._scroll_generation+=1
    def eventFilter(self,watched,event):
        if watched is self.scroll.viewport() and event.type() in (QEvent.Wheel,QEvent.MouseButtonPress):self._cancel_scroll_restore()
        return super().eventFilter(watched,event)
    def _preserve_scroll(self,callback):
        self._scroll_generation+=1;generation=self._scroll_generation
        self._scroll_target=(self.scroll.horizontalScrollBar().value(),self.scroll.verticalScrollBar().value())
        callback()
        def restore():
            if generation==self._scroll_generation:self._restore_scroll_position()
        for delay in (0,25,100,250):QTimer.singleShot(delay,restore)
        def finish():
            if generation==self._scroll_generation:self._restore_scroll_position();self._scroll_target=None
        QTimer.singleShot(750,finish)
    def _restore_scroll_position(self,*_):
        if self._scroll_target is None:return
        from shiboken6 import isValid
        if not isValid(self) or not isValid(self.scroll):
            self._scroll_target=None;return
        for bar,value in zip((self.scroll.horizontalScrollBar(),self.scroll.verticalScrollBar()),self._scroll_target):
            bar.setValue(max(bar.minimum(),min(value,bar.maximum())))
    def _details_font_size(self,delta):
        font=self.report.font();font.setPointSize(max(6,min(18,font.pointSize()+delta)));self.report.setFont(font)
        self.report.fit_height_to_document()
        legend_font=self.legend.font();legend_font.setPointSize(max(6,font.pointSize()-1));self.legend.setFont(legend_font)
    def set_zoom(self,value):
        self._zoom_index=min(range(len(self._zoom_steps)),key=lambda i:abs(self._zoom_steps[i]-value))
        self._zoom=self._zoom_steps[self._zoom_index];self.zoom_reset.setText(f'{round(self._zoom*100)}%')
        if self.ident is not None:self.rebuild()
    def _step_zoom(self,delta):self.set_zoom(self._zoom_steps[max(0,min(len(self._zoom_steps)-1,self._zoom_index+delta))])
    def clear_grid(self):
        for card in self._cards:
            card.hide();card._viewport_changed()
            if card._image_popup is not None:card._image_popup.close()
            if len(self._card_pool)<64:card.setParent(self._pool_host);self._card_pool.append(card)
        for row in range(self.grid.rowCount()):self.grid.setRowStretch(row,0)
        for column in range(self.grid.columnCount()):self.grid.setColumnStretch(column,0)
        while self.grid.count():
            item=self.grid.takeAt(0);widget=item.widget()
            if widget:widget.hide();widget.deleteLater()
        self._cards=[]
    def _new_choice_menu(self,title,choices,current,callback):
        if self._choice_menu is not None:self._choice_menu.close();self._choice_menu.deleteLater()
        self._choice_menu=_ChoiceMenu(title,choices,current,callback,self)
        return self._choice_menu
    def card(self,preview,parent=None,scale=1.):
        if self._card_pool:
            card=self._card_pool.pop();card.setParent(parent or self.host)
        else:
            card=_PreviewCard(preview.title,(160,200),parent=parent or self.host)
            if hasattr(self,'_sync_row_heights'):card.previewReady.connect(self._sync_row_heights)
            card.previewReady.connect(self._restore_scroll_position)
        card.entry_target=None
        card._ui_zoom=self._zoom*scale;card.show()
        card.set_preview(preview);self._cards.append(card);return card
    def refresh_report_only(self):
        self.update_report();self.report.fit_height_to_document()

    def update_report(self):
        data=domain_report(self.view.session,self.view.section,self.ident)
        text,legend=_cosmetics_report_to_html(data)
        self.report.setHtml(text);self.legend.setText(legend.replace('text-decoration:underline','text-decoration:none'))
        from .text_panel_theme import refresh
        refresh(self)
    @timed_action('visual_panel',ready=True)
    def set_definition(self,ident):
        self.ident=ident
        if ident is None:self.clear_grid();self.report.clear();return
        self.rebuild()
        if self.details_toggle.isChecked():self.update_report()

class SoldierVisuals(_GridVisuals):
    def update_report(self):
        if self.right_mode!='details' or not self.ident:return
        from ..model.asset_reports import soldier_asset_report
        index=visual_index(self.view.session,for_details=True)
        looks=[]
        for gender in ('M','F',''):
            options=[a for a in self.appearances if a['gender']==gender]
            frequency=self.view.session.value('soldiers',self.ident,'femaleFrequency')
            if isinstance(frequency,(int,float)) and (gender=='F' and frequency<=0 or gender=='M' and frequency>=100):continue
            if options:looks.append(self._selected(gender,options))
        text,legend=_cosmetics_report_to_html(soldier_asset_report(self.view.session,index,self.ident,self._armor_id,looks))
        self.report.setHtml(text);self.legend.setText(legend)
        from .text_panel_theme import refresh
        refresh(self)

    def __init__(self,view):
        super().__init__(view);self.title.setText('Visuals — Soldiers')
        self._zoom_index=6;self._zoom=1.5;self.zoom_reset.setText('150%')
        self.zoom_reset.clicked.disconnect();self.zoom_reset.clicked.connect(lambda:self.set_zoom(1.5))
        self.sheet_host=QWidget(self.host);self.sheet_layout=QVBoxLayout(self.sheet_host);self.sheet_layout.setContentsMargins(0,0,0,0)
        # The large right-hand page must not influence the gender/armor grid's
        # row heights. A sibling lane prevents tall sheets creating blank rows.
        self.content_layout.removeWidget(self.art_host)
        self.art_row=QWidget(self.host);art_row_layout=QHBoxLayout(self.art_row)
        art_row_layout.setContentsMargins(0,0,0,0);art_row_layout.setSpacing(4)
        art_row_layout.addWidget(self.art_host,0,Qt.AlignLeft|Qt.AlignTop)
        art_row_layout.addWidget(self.sheet_host,0,Qt.AlignLeft|Qt.AlignTop);art_row_layout.addStretch(1)
        self.content_layout.insertWidget(0,self.art_row,0,Qt.AlignLeft|Qt.AlignTop)
        self.armor=QComboBox(self);self.armor.setMinimumWidth(180);self.armor.hide()
        self.armor.currentIndexChanged.connect(self._armor_changed)
        from ..model.domain_visuals import SOLDIER_SOUND_FIELDS,soldier_sounds
        self.sounds_toggle=QPushButton('Sounds');self.sounds_toggle.setCheckable(True);self.header.insertWidget(1,self.sounds_toggle)
        self.sounds_player=UnitSoundsPlayer(self,categories=tuple(SOLDIER_SOUND_FIELDS),resolver=lambda index,row:soldier_sounds(self.view.session,index,row))
        self.sounds_player.hide()
        from .floating_sounds import FloatingSounds
        self._floating_sounds=FloatingSounds(self,self.sounds_player,lambda:self.sounds_toggle.isChecked())
        self.sounds_toggle.toggled.connect(self._sounds_toggled)
        self._selected_armors={};self._selected_looks={};self.appearances=[];self._armor_id=''
        self.right_mode='off'
        self.details_toggle.toggled.disconnect();self.details_toggle.setCheckable(False)
        self.details_toggle.clicked.connect(self._cycle_right_mode)
        self.content_layout.removeWidget(self.details_scroll)
        self.details_scroll.setParent(self.sheet_host)
        self.details_scroll.setMinimumWidth(420)
        self._update_right_label()
    def clear_grid(self):
        if hasattr(self,'sheet_host'):
            self.grid.removeWidget(self.sheet_host);self.sheet_host.hide()
        super().clear_grid()
        if hasattr(self,'sheet_layout'):
            while self.sheet_layout.count():
                item=self.sheet_layout.takeAt(0)
                if item.widget():
                    item.widget().hide()
                    if item.widget() is not self.details_scroll:item.widget().deleteLater()
        self.spritesheet_card=None
    def _update_right_label(self):
        next_mode={'off':'Spritesheet','spritesheet':'Details','details':'Off'}[self.right_mode]
        self.details_toggle.setText({'off':'Off','spritesheet':'Spritesheet','details':'Details'}[self.right_mode])
        self.details_toggle.setToolTip('Right side: '+self.right_mode+'. Click: '+next_mode+'.')

    def _cycle_right_mode(self):
        self.right_mode={'off':'spritesheet','spritesheet':'details','details':'off'}[self.right_mode]
        self._update_right_label();self._last_soldier_signature=None
        if self.ident:self._preserve_scroll(self.rebuild)

    def _show_right_content(self,previews):
        self.sheet_host.hide();self.details_scroll.hide()
        self.spritesheet_card=None
        if self.right_mode=='off':return
        if self.right_mode=='details':
            self.sheet_layout.addWidget(self.details_scroll,0,Qt.AlignLeft|Qt.AlignTop)
            self.details_scroll.show();self.update_report();self.report.fit_height_to_document()
            for button in self.details_font_buttons:button.show()
        else:
            sheet=next((p for p in previews if p.slot=='battlescape_sheet'),None)
            if sheet is not None:
                self.spritesheet_card=self.card(sheet,self.sheet_host);self.sheet_layout.addWidget(self.spritesheet_card,0,Qt.AlignLeft|Qt.AlignTop)
        self.sheet_host.show()
        QTimer.singleShot(0,self._align_right_content)

    def _align_right_content(self):
        from shiboken6 import isValid
        if not isValid(self) or not getattr(self,'row_widgets',[]):return
        self.grid.activate()
        top=self.row_widgets[0][1].y()
        if self.sheet_layout.contentsMargins().top()!=top:
            self.sheet_layout.setContentsMargins(0,top,0,0)

    def _sounds_toggled(self,visible):
        self.sounds_player.setVisible(visible);self.sounds_player.set_panel_active(visible)
        if visible and self.ident:self._refresh_sounds(visual_index(self.view.session))
        else:self.sounds_player.stop()
    def _refresh_sounds(self,index):
        if not self.sounds_toggle.isChecked():
            self.sounds_player.stop();self._sound_key=None;return
        key=(self.ident,self._armor_id,id(index),id(self.view.session.effective('soldiers',self.ident)[0]))
        if getattr(self,'_sound_key',None)!=key:
            self._sound_key=key
            with phase('soldier.sounds',tab='soldiers',entry_id=self.ident):self.sounds_player.set_unit({'type':self.ident,'armor':self._armor_id},index)
    def hideEvent(self,event):
        self.sounds_player.set_panel_active(False);self.sounds_player.stop();super().hideEvent(event)
    def showEvent(self,event):
        super().showEvent(event)
        if self.sounds_toggle.isChecked():self._sounds_toggled(True)
    @timed_action('visual_panel',ready=True)
    def set_definition(self,ident):
        changed=ident!=self.ident;self.ident=ident
        if ident is None:self.clear_grid();self.sounds_player.clear();return
        from ..model.relationships import relationships
        cache_key=(ident,id(visual_index(self.view.session)),str(self.view.session.value('soldiers',ident,'armor')),relationships(self.view.session).revision)
        if getattr(self,'_armor_options_key',None)!=cache_key:
            self._armor_options_key=cache_key
            with phase('soldier.armor_lookup',tab='soldiers',entry_id=ident):self._armor_options=armor_options(self.view.session,ident)
        options=self._armor_options;selected=self._selected_armors.get(ident,options[0] if options else '')
        self.armor.blockSignals(True);self.armor.clear();self.armor.addItems(options)
        if selected in options:self.armor.setCurrentIndex(options.index(selected))
        self.armor.blockSignals(False);self._armor_id=self.armor.currentText()
        previous=getattr(self,'_last_soldier_signature',None)
        self.rebuild()
        if self.right_mode=='details' and previous==self._last_soldier_signature:self.update_report()
        if self.view.details.isVisible():self.view.details.set_armor_context(self._armor_id)
    @timed_action('armor_selection',ready=True)
    def _armor_changed(self,*_):
        if self.ident is None:return
        self._armor_id=self.armor.currentText();self._selected_armors[self.ident]=self._armor_id;self._preserve_scroll(self.rebuild)
        if self.view.details.isVisible():self.view.details.set_armor_context(self._armor_id)
    def _selected(self,gender,options):
        name=self._selected_looks.get((self.ident,self._armor_id,gender))
        valid=next((a for a in options if any(a['paths']) and all(not value or path for value,path in zip(a['layers'],a['paths']))),options[0])
        return next((a for a in options if a['name']==name),valid)
    @timed_action('layer_selection',ready=True)
    def _select_appearance(self,gender,name):
        self._selected_looks[self.ident,self._armor_id,gender]=name;self._preserve_scroll(self.rebuild)
    def _layer_choices(self,gender,slot,current):
        options=[a for a in self.appearances if a['gender']==gender];result=[];seen=set()
        for candidate in options:
            value=candidate['layers'][slot] if slot<len(candidate['layers']) else ''
            if value in seen:continue
            seen.add(value)
            matches=[a for a in options if (a['layers'][slot] if slot<len(a['layers']) else '')==value]
            best=min(matches,key=lambda a:sum((a['layers'][i] if i<len(a['layers']) else '')!=(current['layers'][i] if i<len(current['layers']) else '') for i in range(max(len(a['layers']),len(current['layers']))) if i!=slot))
            result.append((value,best['name']))
        return result
    def choose_layer(self,gender,slot,current,button):
        options=[a for a in self.appearances if a['gender']==gender]
        if not options:return
        choices=[];seen=set()
        for candidate in options:
            value=candidate['layers'][slot] if slot<len(candidate['layers']) else ''
            if value in seen:continue
            seen.add(value)
            candidates=[a for a in options if (a['layers'][slot] if slot<len(a['layers']) else '')==value]
            def differences(a):return [i for i in range(max(len(a['layers']),len(current['layers']))) if i!=slot and (a['layers'][i] if i<len(a['layers']) else '')!=(current['layers'][i] if i<len(current['layers']) else '')]
            best=min(candidates,key=lambda a:len(differences(a)));changes=differences(best)
            label=(value or '(empty)')+' — '+best['name']
            if changes:label+='; also changes '+', '.join('Layer '+str(i) for i in changes)
            choices.append((label,best['name']))
        self._new_choice_menu('Layer '+str(slot),choices,current['name'],lambda name:self._select_appearance(gender,name))
        self._choice_menu.popup(button.mapToGlobal(QPoint(0,button.height())))
    def choose_appearance(self,gender,current,button):
        options=[(a['name'],a['name']) for a in self.appearances if a['gender']==gender]
        self._new_choice_menu('Appearance',options,current['name'],lambda name:self._select_appearance(gender,name))
        self._choice_menu.popup(button.mapToGlobal(QPoint(0,button.height())))
    def _sync_row_heights(self):
        anchors=getattr(self,'_armor_header_anchors',None)
        if anchors is None:anchors={};self._armor_header_anchors=anchors
        baselines=getattr(self,'_armor_header_baselines',None)
        if baselines is None:baselines={};self._armor_header_baselines=baselines
        rows=getattr(self,'row_widgets',[])
        # Resolve all companion widths before measuring either gender. The old
        # single pass captured the female position while it still occupied x=0.
        for row in rows:
            left=row[0];left.layout().invalidate();left.layout().activate();left.setFixedWidth(left.layout().sizeHint().width())
            composite=row[1];composite.layout().invalidate();composite.layout().activate();composite.setFixedWidth(composite.layout().sizeHint().width())
            if len(row)>2:row[2].layout().invalidate();row[2].adjustSize()
        self.grid.invalidate();self.art_host.resize(self.grid.sizeHint());self.grid.setGeometry(self.art_host.rect())
        for row_number,row in enumerate(getattr(self,'row_widgets',[])):
            left=row[0]
            composite=row[1];layout=composite.layout()
            card=layout.itemAt(1).widget() if layout.count()>1 else None
            if isinstance(card,_PreviewCard):
                controls=layout.itemAt(0).widget()
                key=(self.ident,self.right_mode,self._zoom,row_number)
                baseline,settled=baselines.get(key,(self._armor_id,False))
                if key not in anchors or (baseline==self._armor_id and not settled):
                    armor=visual_index(self.view.session).armors.get(self._armor_id)
                    size=ci._armor_tile_size(armor.node if armor else {})
                    correction=round(48*self._zoom) if size>=2 else 0
                    anchors[key]=left.x()+left.width()+self.grid.horizontalSpacing()+round(200*self._zoom)+2-correction
                    # Initial decoded inventory bounds can expand a preceding
                    # gender lane. Freeze targets once those bounds are ready.
                    ready=all(getattr(r[1].layout().itemAt(1).widget(),'_ready',False) for r in rows[:row_number+1])
                    baselines[key]=(self._armor_id,ready)
                controls.setFixedWidth(max(110,anchors[key]-composite.x()))
                # Header + inventory card defines the controls wrapping boundary.
                height=layout.itemAt(0).widget().sizeHint().height()+card.height()+1
                composite.setFixedHeight(height)
                layer_host=row[2] if len(row)>2 else None
                if layer_host is not None:self._wrap_layer_controls(layer_host,height)
        if hasattr(self,'sheet_layout'):QTimer.singleShot(0,self._align_right_content)

    def _wrap_layer_controls(self,host,height):
        layout=host.layout()
        controls=host._layer_controls
        while layout.count():layout.takeAt(0)
        y=0;column=0;row=0
        for widget in controls:
            h=max(22,widget.sizeHint().height())
            if row and y+h>height:column+=1;row=0;y=0
            layout.addWidget(widget,row,column,Qt.AlignLeft|Qt.AlignTop)
            y+=h+2;row+=1
        host.setFixedHeight(height);host._column_count=column+1 if controls else 0

    def _selector_controls(self,button,choices,current,callback,kind,selector_width):
        from .context_controls import state_choices
        selection={'value':current}
        def select(value):selection['value']=value;callback(value)
        state_choices(button,self.armor_menu_choices() if kind=='Armor' else choices,lambda:selection['value'],select)
        if kind=='Armor':button._close_state_menu=True
        values=[value for _,value in choices]
        position=values.index(current) if current in values else 0
        button.clicked.connect(lambda:callback(values[(position+1)%len(values)]) if values else None)
        controls=QWidget();bar=QHBoxLayout(controls);bar.setContentsMargins(0,0,0,0);bar.setSpacing(1)
        if kind=='Armor':
            controls.setFixedWidth(selector_width);button.setMinimumWidth(0);button.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Fixed);bar.addWidget(button,1)
        else:button.setFixedWidth(selector_width);bar.addWidget(button)
        arrow=QPushButton('↑');arrow.setObjectName(kind+'Previous')
        arrow.setFixedWidth(22);arrow.setEnabled(len(values)>1);arrow.setToolTip('Previous '+kind.lower())
        arrow.clicked.connect(lambda:callback(values[(position-1)%len(values)]) if values else None)
        bar.addWidget(arrow)
        if kind!='Armor':bar.setSizeConstraint(QHBoxLayout.SetFixedSize)
        controls.setSizePolicy(QSizePolicy.Fixed,QSizePolicy.Fixed)
        return controls
    def armor_menu_choices(self):
        normal=set(armor_options(self.view.session,self.ident,include_transformations=False));ordinary=[];transformed=[]
        for i in range(self.armor.count()):
            ident=self.armor.itemText(i);(ordinary if ident in normal else transformed).append((ident,ident))
        return ordinary+([(None,None)] if ordinary and transformed else [])+transformed
    def choose_armor(self,button):
        choices=self.armor_menu_choices()
        self._new_choice_menu('Armor',choices,self._armor_id,self.armor.setCurrentText)
        for action,(_,ident) in zip(self._choice_menu._column_actions,choices):
            if action.isSeparator():continue
            node=self.view.session.effective('armors',ident)[0];conditions=[]
            for field in ('requires','ranks','requiresAward','requiresBonus'):
                value=node.get(field)
                if value:conditions.append(field+': '+str(value))
            from ..model.relationships import relationships
            transformations=[name for name,_,armor,_ in relationships(self.view.session).transformation_appearances(self.ident) if armor==ident]
            if transformations:conditions.append('Transformation result: '+', '.join(transformations))
            if conditions:action.setToolTip('\n'.join(conditions)+'\nCampaign requirements are not simulated by the editor.')
        self._choice_menu.popup(button.mapToGlobal(QPoint(0,button.height())))
    def _probe_layer_zero(self,index,options,host):
        from .image_service import image_service,image_has_visible_pixels
        from shiboken6 import isValid
        paths={a['paths'][0] for a in options if a['paths'] and a['paths'][0]}
        # Missing nonempty references remain visible as diagnostics.
        if any(a['layers'] and a['layers'][0] and (not a['paths'] or not a['paths'][0]) for a in options):return
        cache=getattr(index,'_layer_visibility',None)
        if cache is None:cache={};index._layer_visibility=cache
        def valid():return isValid(host) and host in [w for row in getattr(self,'row_widgets',[]) for w in row]
        def update():
            if valid() and all(path in cache for path in paths):
                host.setVisible(any(cache[path] for path in paths));self._sync_row_heights()
        if all(path in cache for path in paths):QTimer.singleShot(0,update);return
        for path in paths:
            if path in cache:continue
            preview=ci.CosmeticPreviewImage('Layer 0',path,crop=None,slot='inventory',uses_green_transparency=True)
            def done(image,error,path=path):
                cache[path]=image.isNull() or image_has_visible_pixels(image);update()
            # Inspect the full cropped pixels: downsampling could discard a
            # single visible pixel and wrongly classify the layer as empty.
            image_service().probe(preview,(1024,1024),done,valid)
    def rebuild(self):
        index=visual_index(self.view.session)
        frequency=self.view.session.value('soldiers',self.ident,'femaleFrequency') if self.ident else None
        signature=(self.ident,self._armor_id,id(index),self._zoom,str(frequency),self.right_mode,
            id(index.armors.get(self._armor_id)) if index is not None else None,
            id(self.view.session.effective('soldiers',self.ident)[0]) if self.ident else None,
            tuple(sorted((key,value) for key,value in self._selected_looks.items() if key[:2]==(self.ident,self._armor_id))))
        if getattr(self,'_last_soldier_signature',None)==signature:return
        self._last_soldier_signature=signature;self.clear_grid()
        if index is None or not self._armor_id:
            self.grid.addWidget(QLabel('No configured armor'),0,0);return
        with phase('soldier.appearances',tab='soldiers',entry_id=self.ident):self.appearances=armor_appearances(index,self._armor_id)
        genders=[g for g in ('M','F','') if any(a['gender']==g for a in self.appearances)]
        if isinstance(frequency,(int,float)):
            genders=[g for g in genders if not (g=='F' and frequency<=0 or g=='M' and frequency>=100)]
        if not genders:genders=['']
        companion_row={'type':self.ident,'armor':self._armor_id}
        from ..model.domain_visuals import armor_preview_plans
        previews=armor_preview_plans(index,self._armor_id,include_sheet=self.right_mode=='spritesheet')
        companion=[p for p in previews if p.slot in ('corpse_bigob','standing','floor_object','gib_floor_object','gib_bigob')]
        self.grid.setColumnMinimumWidth(0,0)
        self._refresh_sounds(index)
        with phase('soldier.widgets',tab='soldiers',entry_id=self.ident):
            self.row_widgets=[]
            if self.right_mode!='off':
                self.grid.addWidget(QLabel('Companion art'),0,0);self.grid.addWidget(QLabel('Inventory composite'),0,1)
            for number,gender in enumerate(genders,1):
                row_index=2 if self.right_mode=='off' else number*2
                column_index=(number-1)*3 if self.right_mode=='off' else 0
                row_height=max(180,round(300*self._zoom)+52)
                options=[a for a in self.appearances if a['gender']==gender]
                selected=self._selected(gender,options) if options else None
                label=QLabel({'M':'Male','F':'Female','':'Shared'}.get(gender,gender));self.grid.addWidget(label,row_index-1,column_index,alignment=Qt.AlignLeft|Qt.AlignTop)
                left=QWidget();left_layout=QGridLayout(left);left_layout.setContentsMargins(0,0,0,0);left_layout.setSpacing(4);left_layout.setAlignment(Qt.AlignLeft|Qt.AlignTop)
                armor=index.armors.get(self._armor_id)
                size=ci._armor_tile_size(armor.node if armor else {})
                ordered=sorted(companion,key=lambda p:('standing','corpse_bigob','floor_object','gib_floor_object','gib_bigob').index(p.slot))
                n=0
                for p in ordered:
                    from ..model.domain_visuals import gendered_standing
                    if p.slot=='standing':p=gendered_standing(index,self._armor_id,p,gender)
                    if size>=2 and p.slot=='corpse_bigob' and not (p.path or p.image_paths):continue
                    card=self.card(p,left)
                    if p.slot in ('gib_bigob','gib_floor_object'):left_layout.addWidget(card,1 if p.slot=='gib_bigob' else 2,1,Qt.AlignLeft|Qt.AlignTop)
                    else:
                        n={'standing':0,'corpse_bigob':1,'floor_object':2,'gib_floor_object':3}[p.slot]
                        left_layout.addWidget(card,n,0,1,2 if p.slot=='standing' else 1,Qt.AlignLeft|Qt.AlignTop)
                left.setFixedWidth(left_layout.sizeHint().width());left_layout.setColumnStretch(2,0)
                self.grid.addWidget(left,row_index,column_index,alignment=Qt.AlignTop)
                composite=QWidget();column=QVBoxLayout(composite);column.setContentsMargins(0,0,0,0);column.setSpacing(1)
                button=_SelectorButton('Armor: '+self._armor_id);button.setToolTip('Armor: '+self._armor_id)
                button._open_choice_menu=lambda b=button:self.choose_armor(b)
                armor_choices=[(self.armor.itemText(i),self.armor.itemText(i)) for i in range(self.armor.count())]
                inventory_width=round(200*self._zoom)+2
                controls=self._selector_controls(button,armor_choices,self._armor_id,self.armor.setCurrentText,'Armor',inventory_width)
                column.addWidget(controls,0,Qt.AlignLeft|Qt.AlignTop)
                if selected:
                    column.addWidget(self.card(replace(appearance_preview(selected),navigation_targets=(('armors',self._armor_id,self._armor_id),)),composite),0,Qt.AlignTop)
                else:column.addWidget(QLabel('Inventory art unavailable'))
                column.addStretch(1);composite.setFixedHeight(row_height);self.grid.addWidget(composite,row_index,column_index+1,alignment=Qt.AlignTop)
                row=[left,composite]
                if not (selected and selected['layered']):column.setContentsMargins(0,0,6,0)
                if selected and selected['layered']:
                    maximum=max((len(a['layers']) for a in options),default=0)
                    host=QWidget();layer_grid=QGridLayout(host);layer_grid.setContentsMargins(0,0,0,0);layer_grid.setSpacing(2)
                    layer_grid.setAlignment(Qt.AlignLeft|Qt.AlignTop);host._layer_controls=[]
                    for slot in range(maximum):
                        value=selected['layers'][slot] if slot<len(selected['layers']) else ''
                        path=selected['paths'][slot] if slot<len(selected['paths']) else None
                        from pathlib import Path
                        filename=Path(path).name if path else value or '(empty)'
                        button=_SelectorButton(filename)
                        button.setToolTip(f'Layer {slot} — {filename}')
                        button._open_choice_menu=lambda g=gender,s=slot,a=selected,b=button:self.choose_layer(g,s,a,b)
                        choices=self._layer_choices(gender,slot,selected)
                        width=120
                        controls=self._selector_controls(button,choices,selected['name'],lambda name,g=gender:self._select_appearance(g,name),'Layer',width)
                        host._layer_controls.append(controls)
                    self._wrap_layer_controls(host,row_height)
                    self.grid.addWidget(host,row_index,column_index+2,alignment=Qt.AlignLeft|Qt.AlignTop);row.append(host)
                self.row_widgets.append(row)
            self._show_right_content(previews)
            self.grid.setRowStretch(len(genders)*2+1,1);self.grid.setColumnStretch(self.grid.columnCount(),1)
            self._sync_row_heights()

class RaceVisuals(_GridVisuals):
    LAYOUTS=('Vertical','Compact','Horizontal')
    def clear_grid(self):
        self._rank_groups=[];self._compact_rows=[];self._rank_layout_signature=None
        super().clear_grid()
    def __init__(self,view):
        super().__init__(view);self.title.setText('Visuals — Alien Races')
        self.header.removeWidget(self.details_toggle)
        self.details_toggle.hide()
        for button in self.details_font_buttons:button.hide()
        self.inventory_toggle=QPushButton('Battlescape art');self.inventory_toggle.setCheckable(True)
        self.inventory_toggle.toggled.connect(lambda checked:self.inventory_toggle.setText('Inventory art' if checked else 'Battlescape art'))
        self.inventory_toggle.toggled.connect(lambda *_:self._preserve_scroll(self.rebuild))
        self.header.insertWidget(1,self.inventory_toggle)
        self.layout_mode=view.units._settings.get('raceVisualLayout','Vertical')
        if self.layout_mode not in self.LAYOUTS:self.layout_mode='Vertical'
        self.layout_button=QPushButton(self.layout_mode);self.layout_button.clicked.connect(lambda:self.cycle_layout(1))
        previous=QPushButton('↑');previous.setFixedWidth(22);previous.setToolTip('Previous layout');previous.clicked.connect(lambda:self.cycle_layout(-1))
        self.header.insertWidget(1,self.layout_button);self.header.insertWidget(2,previous)
        self.left_button=self.layout_button;self.right_button=self.inventory_toggle
        from .context_controls import state_choices
        state_choices(self.layout_button,[(m,m) for m in self.LAYOUTS],lambda:self.layout_mode,self.set_layout)
        self._rank_groups=[];self._rank_layout_timer=QTimer(self);self._rank_layout_timer.setSingleShot(True)
        self._rank_layout_timer.timeout.connect(self._arrange_rank_groups)
    def cycle_layout(self,delta):self.set_layout(self.LAYOUTS[(self.LAYOUTS.index(self.layout_mode)+delta)%len(self.LAYOUTS)])
    def set_layout(self,value):
        if value not in self.LAYOUTS or self.layout_mode==value:return
        self.layout_mode=value;self.layout_button.setText(value)
        self.view.units._settings['raceVisualLayout']=value;self.view.units._schedule_settings_save()
        if self.ident:self._preserve_scroll(self.rebuild)
    def eventFilter(self,watched,event):
        if watched is self.scroll.viewport() and event.type()==QEvent.Resize and hasattr(self,'_rank_layout_timer'):
            self._rank_layout_timer.start(0)
        return super().eventFilter(watched,event)
    def _rank_preview(self,index,ident):
        cache=getattr(index,'_race_standing_cache',None)
        if cache is None:cache={};index._race_standing_cache=cache
        row=unit_row(self.view.session,ident);key=(ident,str(row.get('armor','')))
        if key not in cache:
            from ..model.domain_visuals import armor_preview_plans
            cache[key]=next((p for p in armor_preview_plans(index,key[1]) if p.slot=='standing'),ci.CosmeticPreviewImage('Battlescape',None,slot='standing',message='Unavailable'))
        preview=unit_inventory(index,row) if self.inventory_toggle.isChecked() else cache[key]
        return replace(preview,title=ident,subject_id=ident,subject_text=ci._language_name(index,ident),navigation_targets=(('units',ident,ci._language_name(index,ident)),),inventory_mode='reduced' if self.inventory_toggle.isChecked() else '')
    def _build_rank_groups(self,index,sections,count):
        def collect(value):
            if isinstance(value,str):return [value]
            return [ident for child in value for ident in collect(child)] if isinstance(value,(list,tuple)) else []
        for rank in range(count):
            group=QWidget(self.art_host);outer=QVBoxLayout(group);outer.setContentsMargins(0,0,0,0);outer.setSpacing(2)
            title=QLabel(race_member_name(rank));outer.addWidget(title);self.row_titles.append(title)
            entries=[]
            for section,values in sections:
                members=collect(values[rank] if rank<len(values) else [])
                self.field_rows.append((race_member_name(rank),tuple(members)))
                if not members:continue
                if len(sections)>1:outer.addWidget(QLabel(section))
                host=QWidget(group);layout=QGridLayout(host);layout.setContentsMargins(0,0,0,0);layout.setSpacing(1)
                cards=[]
                for ident in members:
                    preview=self._rank_preview(index,ident);card=self.card(preview,host)
                    card.entry_target=('units',ident,preview.subject_text);card._title.hide();cards.append(card)
                    if not getattr(card,'_rank_layout_connected',False):
                        card.previewReady.connect(lambda:self._rank_layout_timer.start(0));card._rank_layout_connected=True
                outer.addWidget(host,0,Qt.AlignLeft|Qt.AlignTop);entries.append((host,layout,cards));self.image_rows.append(host)
            if not entries:outer.addWidget(QLabel('(none)'))
            self._rank_groups.append((group,entries))
    def _arrange_rank_groups(self):
        if self.layout_mode=='Vertical' or not self._rank_groups:return
        available=max(80,self.scroll.viewport().width()-8)
        signature=(self.layout_mode,available,tuple((id(group),tuple((card.width(),card.height()) for _,_,cards in entries for card in cards)) for group,entries in self._rank_groups))
        if getattr(self,'_rank_layout_signature',None)==signature:return
        self._rank_layout_signature=signature
        strips=getattr(self,'_compact_rows',[]);self._compact_rows=strips
        row=column=used=0
        for group,entries in self._rank_groups:
            group.setMinimumSize(0,0);group.setMaximumSize(16777215,16777215)
            for host,layout,cards in entries:
                host.setMinimumSize(0,0);host.setMaximumSize(16777215,16777215)
                r=c=width=0;positions=[]
                for card in cards:
                    w=card.width()
                    if c and (self.layout_mode=='Horizontal' or width+w>available):r+=1;c=width=0
                    positions.append((r,c));width+=w+1;c+=1
                if getattr(host,'_card_positions',None)!=tuple(positions):
                    while layout.count():layout.takeAt(0)
                    for old in range(layout.rowCount()):layout.setRowMinimumHeight(old,0);layout.setRowStretch(old,0)
                    for old in range(layout.columnCount()):layout.setColumnMinimumWidth(old,0);layout.setColumnStretch(old,0)
                    for card,(r,c) in zip(cards,positions):layout.addWidget(card,r,c,Qt.AlignLeft|Qt.AlignTop)
                    host._card_positions=tuple(positions)
                layout.activate();host.setFixedSize(layout.sizeHint())
            group.layout().activate();size=group.layout().sizeHint();group.setFixedSize(size)
            if self.layout_mode=='Compact' and column and used+size.width()>available:row+=1;column=used=0
            if self.layout_mode=='Compact':
                while len(strips)<=row:
                    strip=QWidget(self.art_host);line=QHBoxLayout(strip);line.setContentsMargins(0,0,0,0);line.setSpacing(self.grid.horizontalSpacing());strips.append(strip)
                strip=strips[row]
                if self.grid.indexOf(strip)<0:self.grid.addWidget(strip,row,0,Qt.AlignLeft|Qt.AlignTop)
                if group.parentWidget() is not strip:group.setParent(strip)
                if strip.layout().indexOf(group)!=column:strip.layout().insertWidget(column,group,0,Qt.AlignLeft|Qt.AlignTop)
                strip.show()
            else:
                if self.grid.indexOf(group)<0:self.grid.addWidget(group,row,column,Qt.AlignLeft|Qt.AlignTop)
            group.show();column+=1;used+=size.width()+self.grid.horizontalSpacing()
        for strip in strips[row+1:]:self.grid.removeWidget(strip);strip.hide()
        self.grid.activate();self.art_host.adjustSize();self.host.updateGeometry()
    def rebuild(self):
        index=visual_index(self.view.session)
        node=self.view.session.effective('alienRaces',self.ident)[0]
        def member_ids(value):
            if isinstance(value,str):yield value
            elif isinstance(value,(list,tuple)):
                for child in value:yield from member_ids(child)
        unit_state=tuple((ident,str(unit_row(self.view.session,ident).get('armor',''))) for ident in member_ids([node.get('members',[]),node.get('membersRandom',[])]))
        signature=(self.ident,id(index),repr(node.get('members')),repr(node.get('membersRandom')),self._zoom,unit_state,self.inventory_toggle.isChecked(),self.layout_mode)
        if getattr(self,'_race_signature',None)==signature:return
        self._race_signature=signature;self.clear_grid();self._rank_groups=[]
        if index is None:return
        fixed=node.get('members',[]) or [];random=node.get('membersRandom',[]) or []
        fixed=fixed if isinstance(fixed,list) else [];random=random if isinstance(random,list) else []
        sections=[(name,values) for name,values in (('Members',fixed),('Random members',random)) if any(values)]
        self.field_rows=[];self.image_rows=[];self.row_titles=[];self.section_headers=[]
        if not sections:self.grid.addWidget(QLabel('No members'),0,0);return
        # Role labels are shared across both member sections, never duplicated.
        count=max(len(values) for _,values in sections)
        if self.layout_mode!='Vertical':
            self._build_rank_groups(index,sections,count);self._arrange_rank_groups();return
        if len(sections)>1:
            for col,(name,_) in enumerate(sections,1):
                header=QLabel(name);self.grid.addWidget(header,0,col*2,Qt.AlignLeft|Qt.AlignTop);self.section_headers.append(header)
            self.grid.addWidget(QLabel('Role / slot'),0,0,Qt.AlignLeft|Qt.AlignTop)
        offset=1 if len(sections)>1 else 0
        for row in range(count):
            title=QLabel(race_member_name(row));title.setAlignment(Qt.AlignLeft|Qt.AlignTop);self.row_titles.append(title)
            self.grid.addWidget(title,row+offset,0,Qt.AlignLeft|Qt.AlignTop)
            for section,(_,values) in enumerate(sections,1):
                image_row=QWidget();images=QHBoxLayout(image_row);images.setContentsMargins(0,0,0,0);images.setSpacing(1)
                self.image_rows.append(image_row);self.grid.addWidget(image_row,row+offset,section*2,Qt.AlignLeft|Qt.AlignTop);members=[]
                def collect(value):
                    if isinstance(value,str):members.append(value)
                    elif isinstance(value,(list,tuple)):
                        for child in value:collect(child)
                collect(values[row] if row<len(values) else []);self.field_rows.append((race_member_name(row),tuple(members)))
                if not members:images.addWidget(QLabel('(none)'))
                for ident in members:
                    cache=getattr(index,'_race_standing_cache',None)
                    if cache is None:cache={};index._race_standing_cache=cache
                    row_data=unit_row(self.view.session,ident);key=(ident,str(row_data.get('armor','')))
                    if key not in cache:
                        from ..model.domain_visuals import armor_preview_plans
                        cache[key]=next((p for p in armor_preview_plans(index,str(row_data.get('armor',''))) if p.slot=='standing'),ci.CosmeticPreviewImage('Battlescape',None,slot='standing',message='Unavailable'))
                    preview=unit_inventory(index,row_data) if self.inventory_toggle.isChecked() else cache[key]
                    preview=replace(preview,title=ident,subject_id=ident,subject_text=ci._language_name(index,ident),inventory_mode='reduced' if self.inventory_toggle.isChecked() else '')
                    card=self.card(preview,image_row);card.entry_target=('units',ident,preview.subject_text)
                    card._title.hide();images.addWidget(card,0,Qt.AlignLeft|Qt.AlignTop)
                images.addStretch(1)
        if len(sections)>1:
            for column in (1,3):
                line=QFrame();line.setFrameShape(QFrame.VLine);self.grid.addWidget(line,0,column,count+offset,1)
        self.grid.setRowStretch(count+offset,1)


def make_visuals(view):
    if view.section=='items':
        from .item_visual_modes import ItemVisualModes
        return ItemVisualModes(view)
    return SoldierVisuals(view) if view.section=='soldiers' else RaceVisuals(view)
