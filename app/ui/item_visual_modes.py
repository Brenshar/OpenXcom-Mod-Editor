"""Items use Units' outer-scroll layout and normal preview interactions."""
from PySide6.QtCore import Qt,QEvent,QTimer
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QPushButton,QLabel
from .domain_visuals import ItemVisuals
from .unit_cosmetics_panel import UnitCosmeticsPanel,_PreviewCard,_cosmetics_report_to_html
from .visual_placeholders import PhantomCard,freeze_layout
from .context_controls import register_visual_toggles
from ..model.domain_visuals import item_previews,domain_report
from ..model.cosmetics_index import CosmeticsReport
from ..model.relationships import relationships
from ..model.asset_reports import item_asset_report

ITEM_VISUAL_MODES_PATCH_VERSION='1.28.0'

class ItemVisualModes(ItemVisuals):
    LEFT=('Image group','UFOpedia: text left','UFOpedia: text right')
    RIGHT=('None','Details','Carried by','Visual effects')
    def __init__(self,view):
        self._retain_unavailable_references=True;self._entry_generation=0;self._compat_header_extent=0
        self._item_modes_ready=False;self._item_mode_cache={};self._carrier_widgets=[];self._carrier_pool=[];self._carrier_signature=None;self._carrier_entries=();self._carrier_offset=0;self._carrier_page_key=None;self._effect_cards=[]
        super().__init__(view)
        settings=view.units._settings
        old=settings.get('itemVisualRight','Details').replace('Codex:','UFOpedia:')
        self.left_mode=settings.get('itemVisualLeft',old if old in self.LEFT else 'Image group')
        self.right_mode=old if old in self.RIGHT else 'Details'
        if self.left_mode not in self.LEFT:self.left_mode='Image group'
        for button in (self._swap_top_btn,self._codex_toggle_btn,self._codex_side_btn):self._header_lay.removeWidget(button);button.hide()
        self.previous_buttons=[]
        for side in ('left','right'):
            button=QPushButton(self);setattr(self,side+'_button',button)
            button.clicked.connect(lambda _=False,side=side:self.cycle_mode(side,1));self._header_lay.addWidget(button)
            previous=QPushButton('↑',self);previous.setFixedWidth(22);previous.clicked.connect(lambda _=False,side=side:self.cycle_mode(side,-1))
            self._header_lay.addWidget(previous);self.previous_buttons.append(previous)
        self._item_modes=QWidget(self._visual_wrap);self._item_modes_layout=QHBoxLayout(self._item_modes)
        self._item_modes_layout.setContentsMargins(0,0,0,0);self._item_modes_layout.setSpacing(4);self._item_modes_layout.setAlignment(Qt.AlignLeft|Qt.AlignTop)
        self._item_left=QWidget();self._item_left_layout=QVBoxLayout(self._item_left);self._item_left_layout.setContentsMargins(0,0,0,0);self._item_left_layout.setSpacing(2)
        self._ammo_host=QWidget();self._ammo_grid=QGridLayout(self._ammo_host);self._ammo_grid.setContentsMargins(0,0,0,0);self._ammo_grid.setSpacing(2);self._ammo_grid.setAlignment(Qt.AlignLeft|Qt.AlignTop)
        self._visual_outer.removeWidget(self._top_visual_row);self._top_visual_row.hide()
        self._visual_outer.removeWidget(self._item_hand_row);self._visual_outer.removeWidget(self._item_bottom_row);self._item_bottom_row.hide()
        self._item_bottom_layout.removeWidget(self._codex_panel);self._item_bottom_layout.removeWidget(self._details_card)
        self._item_left_layout.addWidget(self._ammo_host,0,Qt.AlignLeft|Qt.AlignTop);self._item_left_layout.addWidget(self._item_hand_row,0,Qt.AlignLeft|Qt.AlignTop)
        self._phantom=PhantomCard('UFOpedia','codex','No UFOpedia entry for this item',self._item_modes);self._phantom.hide()
        self._carrier_host=QWidget();self._carrier_grid=QGridLayout(self._carrier_host);self._carrier_grid.setContentsMargins(0,0,0,0);self._carrier_grid.setSpacing(4);self._carrier_grid.setAlignment(Qt.AlignLeft|Qt.AlignTop)
        self._effect_host=QWidget();self._effect_layout=QVBoxLayout(self._effect_host);self._effect_layout.setContentsMargins(0,0,0,0);self._effect_layout.setSpacing(4);self._effect_layout.setAlignment(Qt.AlignLeft|Qt.AlignTop)
        self._carrier_pager=QWidget();pager=QHBoxLayout(self._carrier_pager);pager.setContentsMargins(0,0,0,0);pager.setSpacing(4)
        self._carrier_prev=QPushButton('←');self._carrier_next=QPushButton('→');self._carrier_page_label=QLabel()
        for b in (self._carrier_prev,self._carrier_next):b.setFixedWidth(24)
        self._carrier_prev.clicked.connect(lambda:self._change_carrier_page(-1));self._carrier_next.clicked.connect(lambda:self._change_carrier_page(1))
        for widget in (self._carrier_prev,self._carrier_page_label,self._carrier_next):pager.addWidget(widget)
        pager.addStretch(1);self._carrier_pager.hide()
        self._carrier_area=QWidget();area=QVBoxLayout(self._carrier_area);area.setContentsMargins(0,0,0,0);area.setSpacing(2);area.setAlignment(Qt.AlignLeft|Qt.AlignTop)
        area.addWidget(self._carrier_pager);area.addWidget(self._carrier_host,0,Qt.AlignLeft|Qt.AlignTop)
        self._lane_hosts=[]
        for widgets in ((self._item_left,self._codex_panel,self._phantom),(self._details_card,self._carrier_area,self._effect_host)):
            host=QWidget(self._item_modes);stack=QVBoxLayout(host);stack.setContentsMargins(0,0,0,0);stack.setSpacing(2);stack.setAlignment(Qt.AlignLeft|Qt.AlignTop)
            for widget in widgets:stack.addWidget(widget,0,Qt.AlignLeft|Qt.AlignTop)
            self._item_modes_layout.addWidget(host,0,Qt.AlignLeft|Qt.AlignTop);self._lane_hosts.append(host)
        self._ammo_label=QLabel();self._ammo_label.setStyleSheet('font-weight:bold;');self._ammo_label.hide()
        self._pool_host=QWidget(self);self._pool_host.hide()
        self._visual_outer.addWidget(self._item_modes,0,Qt.AlignLeft|Qt.AlignTop)
        self._wrap_timer=QTimer(self);self._wrap_timer.setSingleShot(True);self._wrap_timer.timeout.connect(self._arrange_ammo)
        self._visual_scroll.viewport().installEventFilter(self);self._item_top_cards=[];self._item_modes_ready=True;self._sync_modes()
    def _sync_modes(self):
        self._codex_mode=self.left_mode!='Image group';self._codex_text_side='left' if self.left_mode=='UFOpedia: text left' else 'right'
        for side,previous in zip(('left','right'),self.previous_buttons):
            modes=getattr(self,side.upper());current=getattr(self,side+'_mode');button=getattr(self,side+'_button');n=modes.index(current)
            button.setText(current);button.setToolTip(f'{side.title()}: {current}. Click: {modes[(n+1)%len(modes)]}.');previous.setToolTip('Previous: '+modes[(n-1)%len(modes)])
    def cycle_mode(self,side,delta):
        modes=getattr(self,side.upper());setattr(self,side+'_mode',modes[(modes.index(getattr(self,side+'_mode'))+delta)%len(modes)])
        self.view.units._settings['itemVisualLeft']=self.left_mode;self.view.units._settings['itemVisualRight']=self.right_mode;self.view.units._schedule_settings_save()
        self._sync_modes();self._last_finalized_layout_signature=None
        if self._current_row:self.set_unit(self._current_row,self._current_index)
    def _resolved_content_for_row(self,row,index):
        ident=str(row['type']);node=self.view.session.effective('items',ident)[0];service=relationships(self.view.session)
        key=(id(index),getattr(index,'_asset_generation',0),ident,id(node),self.left_mode,self.right_mode,service.revision)
        if key not in self._item_mode_cache:
            previews=item_previews(index,ident,self._codex_mode)
            previews=[p for p in previews if not p.slot.startswith('weapon_col_')]
            if self.left_mode=='Image group':
                from .item_context import compatible_plans
                previews.extend(compatible_plans(self.view.session,index,ident))
            else:previews=[p for p in previews if p.layout_group=='codex' or p.slot.startswith('codex_')]
            report=item_asset_report(self.view.session,index,ident) if self.right_mode=='Details' else CosmeticsReport()
            self._item_mode_cache[key]=(report,tuple(previews))
            while len(self._item_mode_cache)>32:self._item_mode_cache.pop(next(iter(self._item_mode_cache)))
        report,previews=self._item_mode_cache[key];return report,list(previews)
    def refresh_report_only(self):
        if self.right_mode!='Details' or not self._current_row:return
        from ..model.domain_visuals import visual_index
        text,legend=_cosmetics_report_to_html(item_asset_report(self.view.session,visual_index(self.view.session,for_details=True),str(self._current_row['type'])))
        self._report.setHtml(text);self._details_legend.setText(legend);self._fit_report_height_to_contents();self._finalize_visual_size()
        from .text_panel_theme import refresh
        refresh(self)
    def _clear_carriers(self):
        while self._carrier_grid.count():self._carrier_grid.takeAt(0)
        for widget in self._carrier_widgets:
            widget.hide()
            if isinstance(widget,_PreviewCard):widget.setParent(self._pool_host);self._carrier_pool.append(widget)
            else:widget.deleteLater()
        while len(self._carrier_pool)>96:self._carrier_pool.pop().deleteLater()
        self._carrier_widgets=[]
    def clear(self):
        super().clear()
        self._current_row=None;self._current_index=None
        if getattr(self,'_item_modes_ready',False):
            self._clear_carriers();self._carrier_signature=None;self._carrier_page_key=None;self._item_top_cards=[];self._clear_effects();self._ammo_label.hide();self._finalize_visual_size()
    def _carrier_columns(self):
        # Four inventory cards at 200%; reduced zoom increases row density.
        # Actual art overflow uses the shared outer scroll, never a half-panel slider.
        return max(1,min(64,int(8/self._ui_zoom())))
    def _carrier_capacity(self):
        return max(8,min(64,self._carrier_columns()*2))
    def _change_carrier_page(self,direction):
        capacity=self._carrier_capacity()
        self._carrier_offset=max(0,min(max(0,((len(self._carrier_entries)-1)//capacity)*capacity),self._carrier_offset+direction*capacity))
        self._render_carrier_page();self._arrange_ammo()
        self._visual_scroll.verticalScrollBar().setValue(0)
    def _build_carriers(self,row,index):
        if self.right_mode!='Carried by' or not row or index is None:
            self._carrier_area.hide();return
        service=relationships(self.view.session);ident=str(row['type']);service.sync()
        key=(ident,id(index),service.revision)
        if key!=self._carrier_signature:
            from .item_context import carrier_entries
            self._carrier_entries=carrier_entries(self.view.session,ident)
            self._carrier_signature=key;self._carrier_offset=0;self._carrier_page_key=None
        self._render_carrier_page()
    def _render_carrier_page(self):
        if not self._current_row or self.right_mode!='Carried by':return
        total=len(self._carrier_entries);paged=total>96;capacity=self._carrier_capacity() if paged else max(1,total)
        offset=min(self._carrier_offset,max(0,((total-1)//capacity)*capacity)) if paged else 0
        offset=(offset//capacity)*capacity;self._carrier_offset=offset
        key=(self._carrier_signature,offset,capacity,self._ui_zoom())
        if key==self._carrier_page_key:return
        self._carrier_page_key=key;self._clear_carriers()
        self._carrier_pager.setVisible(paged);self._carrier_prev.setEnabled(offset>0);self._carrier_next.setEnabled(offset+capacity<total)
        self._carrier_page_label.setText(f'{offset+1}–{min(total,offset+capacity)} of {total}')
        from .item_context import carrier_plans
        from dataclasses import replace
        for section,target,preview in carrier_plans(self.view.session,self._current_index,str(self._current_row['type']),self._carrier_entries[offset:offset+capacity]):
            preview=replace(preview,inventory_mode='reduced',navigation_targets=((section,target,preview.subject_text or target),))
            if self._carrier_pool:card=self._carrier_pool.pop();card.setParent(self._carrier_host)
            else:
                card=_PreviewCard('',(80,100),parent=self._carrier_host)
                card.previewReady.connect(lambda:self._wrap_timer.start(0))
            card._ui_zoom=self._ui_zoom();card.set_preview(preview);card.show();self._carrier_widgets.append(card)
        if not self._carrier_widgets:self._carrier_widgets=[QLabel('No carriers or corpse owners found.',self._carrier_host)]
    def _clear_effects(self):
        self._effect_cards=[]
        while self._effect_layout.count():
            item=self._effect_layout.takeAt(0)
            if item.widget():item.widget().hide();item.widget().deleteLater()
    def _build_effects(self,row,index):
        key=(str(row['type']),id(index),self._ui_zoom(),getattr(index,'_asset_generation',0)) if row and index is not None else None
        if self.right_mode!='Visual effects':self._effect_host.hide();return
        if getattr(self,'_effect_key',None)==key and self._effect_cards:return
        self._clear_effects();self._effect_key=key
        if key:
            from ..model.item_effects import item_effect_previews,ammo_groups
            from ..model.vapor_preview import vapor_plan
            from .vapor_preview import VaporCard,loaded_palette
            from dataclasses import replace
            from ..model import cosmetics_index as ci
            # Show the configured ammo contexts together; there is no preview selector.
            choices=ammo_groups(index,index.items[key[0]])
            vapors=[];seen={}
            for ammo_id in ([ident for ident,_ in choices] or [None]):
                vapor=vapor_plan(index,key[0],ammo_id)
                if vapor is not None:
                    signature=(vapor.particles,vapor.error)
                    owner=index.items.get(ammo_id or key[0]);name=ci._language_name(index,ci._item_display_name(index,owner.id)) or owner.id if owner else str(ammo_id)
                    if signature not in seen:seen[signature]=[vapor,[]];vapors.append(seen[signature])
                    if name not in seen[signature][1]:seen[signature][1].append(name)
            inserted=False
            def add_vapor():
                for vapor,names in vapors:
                    vapor=replace(vapor,title='Vapor — '+', '.join(names),palette=loaded_palette(index))
                    card=VaporCard(vapor,self._effect_host,self._ui_zoom());self._effect_layout.addWidget(card,0,Qt.AlignLeft|Qt.AlignTop);self._effect_cards.append(card)
            for plan in item_effect_previews(index,key[0]):
                if plan.reference_key!='bulletSprite' and not inserted:
                    add_vapor();inserted=True
                card=_PreviewCard(plan.title,plan.box_size or (32,40),parent=self._effect_host);card._ui_zoom=self._ui_zoom();card.set_preview(plan);self._effect_layout.addWidget(card,0,Qt.AlignLeft|Qt.AlignTop);self._effect_cards.append(card)
                card.previewReady.connect(lambda:self._wrap_timer.start(0))
            if not inserted:add_vapor()
        if not self._effect_cards:self._effect_layout.addWidget(QLabel('No visual effects defined.',self._effect_host))
    def set_unit(self,row,index):
        self._entry_generation+=1
        if getattr(self,'_item_modes_ready',False):self._sync_modes()
        UnitCosmeticsPanel.set_unit(self,row,index)
        if not getattr(self,'_item_modes_ready',False):return
        if row and index is not None and self.left_mode=='Image group' and not any(card is self._floor_card for _,card in self._visible_cards):
            from .visual_placeholders import empty_preview
            _,plans=self._resolved_content_for_row(row,index);plan=next((p for p in plans if p.slot=='floor_object'),None)
            self._add_card(self._floor_card,plan or empty_preview('Floorob','floor_object'),0,0,fallback_title='Floorob')
        while self._ammo_grid.count():self._ammo_grid.takeAt(0)
        while self._item_hand_layout.count():self._item_hand_layout.takeAt(0)
        self._item_top_cards=[card for slot,card in self._visible_cards if slot in ('inventory','floor_object') or slot.startswith('weapon_col_')]
        for card in self._item_top_cards:
            if not getattr(card,'_item_wrap_connected',False):card.previewReady.connect(lambda:self._wrap_timer.start(0));card._item_wrap_connected=True
        for slot,card in self._visible_cards:
            if slot=='handheld':self._item_hand_layout.addWidget(card,0,Qt.AlignLeft|Qt.AlignTop);card.set_compact_title(False);card.show()
        self._build_carriers(row,index);self._build_effects(row,index);self._apply_sheet_details_only_visibility();self._arrange_ammo()
        self._visual_scroll.horizontalScrollBar().setValue(0);self._visual_scroll.verticalScrollBar().setValue(0)
    def _apply_sheet_details_only_visibility(self):
        if not getattr(self,'_item_modes_ready',False):return super()._apply_sheet_details_only_visibility()
        self._top_visual_row.hide();self._item_bottom_row.hide();self._sheet_bottom_panel.hide()
        art=self.left_mode=='Image group';self._item_left.setVisible(art);self._item_hand_row.setVisible(art)
        present=any(not c.isHidden() for c in self._codex_cards)
        self._codex_panel.setVisible(not art and present);self._phantom.set_zoom(self._ui_zoom());self._phantom.setVisible(not art and not present)
        self._details_card.setVisible(self.right_mode=='Details' and bool(self._report.toPlainText()));self._carrier_area.setVisible(self.right_mode=='Carried by');self._carrier_host.setVisible(self.right_mode=='Carried by');self._effect_host.setVisible(self.right_mode=='Visual effects')
        self._sounds_player.setVisible(self._sounds_toggle_btn.isChecked())
    def _pack(self,layout,widgets,available,columns=None):
        while layout.count():layout.takeAt(0)
        for r in range(layout.rowCount()):layout.setRowMinimumHeight(r,0);layout.setRowStretch(r,0)
        for c in range(layout.columnCount()):layout.setColumnMinimumWidth(c,0);layout.setColumnStretch(c,0)
        row=col=used=0
        for widget in widgets:
            width=widget.width() if widget.minimumWidth()==widget.maximumWidth() else widget.sizeHint().width()
            if col and (col>=columns if columns is not None else used+width>available):row+=1;col=used=0
            layout.addWidget(widget,row,col,Qt.AlignLeft|Qt.AlignTop);widget.show();used+=width+layout.spacing();col+=1
    def _arrange_ammo(self):
        if not getattr(self,'_item_modes_ready',False):return
        available=max(1,(self._visual_scroll.viewport().width()-8)//2)
        self._render_carrier_page();self._pack(self._ammo_grid,self._item_top_cards,available);self._pack(self._carrier_grid,self._carrier_widgets,available,columns=self._carrier_columns())
        self._ammo_label.hide();self._compat_header_extent=0
        compatibility=[card for card in self._item_top_cards if str(getattr(getattr(card,'_last_preview',None),'slot','')).startswith('weapon_col_')]
        for card in compatibility:
            card.setProperty('sharedCompatibilityHeader',True)
            card._title.setText(' ');card._title.show();card._apply_card_size(card._image.width(),card._image.height())
        if compatibility and self.left_mode=='Image group':
            first=compatibility[0]
            label='Compatible weapons' if self._current_row and self._current_index.items.get(str(self._current_row['type'])).node.get('battleType')==2 else 'Ammunition'
            self._ammo_label.setParent(self._ammo_host);self._ammo_label.setFont(first._title.font());self._ammo_label.setText(label);self._ammo_label.adjustSize()
            self._ammo_grid.activate()
            generation=self._entry_generation
            def position_header():
                from shiboken6 import isValid
                if generation==self._entry_generation and isValid(first) and first in self._item_top_cards and self.left_mode=='Image group':
                    self._ammo_label.move(first.x()+1,first.y()+first._title.y());self._ammo_label.show();self._ammo_label.raise_()
                    self._compat_header_extent=self._ammo_label.x()+self._ammo_label.width()+1
                    self._finalize_visual_size()
            position_header();QTimer.singleShot(0,position_header)
        self._finalize_visual_size()
    def eventFilter(self,watched,event):
        if getattr(self,'_item_modes_ready',False) and watched is self._visual_scroll.viewport() and event.type()==QEvent.Resize:self._wrap_timer.start(0)
        return super().eventFilter(watched,event)
    def _visual_layout_signature(self):
        base=super()._visual_layout_signature()
        if not getattr(self,'_item_modes_ready',False):return base
        return (base,self.left_mode,self.right_mode,self._visual_scroll.viewport().width(),
                self._compat_header_extent,tuple((id(c),c.width(),c.height()) for c in (*self._effect_cards,*self._carrier_widgets)))
    def _finalize_visual_size_now(self):
        if not getattr(self,'_item_modes_ready',False):return super()._finalize_visual_size_now()
        from PySide6.QtCore import QSize
        containers=(self._ammo_host,self._item_hand_row,self._item_left,self._carrier_host,self._carrier_area,self._effect_host,self._codex_panel,self._details_card,*self._lane_hosts,self._item_modes)
        for widget in containers:
            widget.setMinimumSize(0,0);widget.setMaximumSize(16777215,16777215)
        half=max(1,(self._visual_scroll.viewport().width()-8)//2)
        for widget in containers[:-3]:
            layout=widget.layout()
            if layout is None:continue
            layout.invalidate();layout.activate();size=layout.sizeHint().expandedTo(layout.minimumSize())
            if widget is self._ammo_host:size=size.expandedTo(QSize(self._compat_header_extent,0))
            widget.setMinimumSize(size);widget.resize(size);widget.updateGeometry()
        for host in self._lane_hosts:
            host.layout().invalidate();host.layout().activate()
            size=host.layout().sizeHint().expandedTo(host.layout().minimumSize()).expandedTo(QSize(half,0))
            host.setFixedSize(size)
        self._item_modes_layout.invalidate();self._item_modes_layout.activate()
        hint=self._item_modes_layout.sizeHint();self._item_modes.setFixedSize(hint)
        self._visual_wrap.setMinimumSize(max(1,hint.width()+2),max(1,hint.height()+2));self._visual_wrap.resize(self._visual_wrap.minimumSize())
        self._last_finalized_layout_signature=self._visual_layout_signature()
