"""Units-only independent visual pages, using the existing shared image cards."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget,QHBoxLayout,QGridLayout,QPushButton
from .unit_cosmetics_panel import UnitCosmeticsPanel
from ..model.cosmetics_index import cosmetics_previews_for_row,cosmetics_report_data_for_row,CosmeticsReport

UNIT_VISUAL_MODES_PATCH_VERSION='1.15.0_yaml_and_visual_corrections'

class UnitVisualModes(UnitCosmeticsPanel):
    LEFT=('Image group','UFOpedia: text left','UFOpedia: text right')
    RIGHT=('Weapons/items','Details','Spritesheet','None')

    def __init__(self,parent):
        self._mode_ready=False;self._view=parent;self._active_sheet=False
        super().__init__(parent)
        settings=parent._read_settings()
        self.left_mode=settings.get('unitVisualLeft','Image group').replace('Codex:','UFOpedia:')
        self.right_mode=settings.get('unitVisualRight','Weapons/items')
        if self.left_mode not in self.LEFT:self.left_mode=self.LEFT[0]
        if self.right_mode not in self.RIGHT:self.right_mode=self.RIGHT[0]
        for old in (self._swap_top_btn,self._codex_toggle_btn,self._codex_side_btn):
            self._header_lay.removeWidget(old);old.hide()
        self.left_button=QPushButton(self);self.right_button=QPushButton(self)
        self.previous_buttons=[]
        for side,button in (('left',self.left_button),('right',self.right_button)):
            button.clicked.connect(lambda _=False,s=side:self.cycle_mode(s,1))
            self._header_lay.addWidget(button)
            previous=QPushButton('↑',self);previous.setFixedWidth(22)
            previous.clicked.connect(lambda _=False,s=side:self.cycle_mode(s,-1))
            self._header_lay.addWidget(previous);self.previous_buttons.append(previous)
        self._mode_row=QWidget(self._visual_wrap);self._mode_layout=QHBoxLayout(self._mode_row)
        self._mode_layout.setContentsMargins(0,0,0,0);self._mode_layout.setSpacing(4);self._mode_layout.setAlignment(Qt.AlignLeft|Qt.AlignTop)
        # Keep all existing cards and grids. Move their owning containers once;
        # changing a mode only changes visibility and selected preview plans.
        self._top_visual_outer.removeWidget(self._weapon_wrap)
        self._top_visual_outer.removeWidget(self._left_primary_wrap)
        self._visual_outer.removeWidget(self._top_visual_row);self._top_visual_row.hide()
        self._visual_outer.addWidget(self._mode_row,0,Qt.AlignLeft|Qt.AlignTop)
        self._left_primary_outer.removeWidget(self._sheet_bottom_panel);self._sheet_bottom_panel.hide()
        self._weapon_outer.removeWidget(self._details_card)
        self._sheet_bottom_layout.removeWidget(self._sheet_card)
        self._sheet_bottom_layout.removeWidget(self._codex_panel)
        for widget in (self._left_primary_wrap,self._codex_panel,self._weapon_wrap,self._details_card,self._sheet_card):
            self._mode_layout.addWidget(widget,0,Qt.AlignLeft|Qt.AlignTop);widget.hide()
        self._codex_grid_host=QWidget(self._mode_row);self._codex_grid=QGridLayout(self._codex_grid_host)
        self._codex_grid.setContentsMargins(0,0,0,0);self._codex_grid.setSpacing(4)
        self._mode_layout.insertWidget(1,self._codex_grid_host,0,Qt.AlignLeft|Qt.AlignTop)
        self._mode_ready=True;self._sync_modes()
        from .visual_placeholders import install_unit_phantoms
        install_unit_phantoms(self)
        for layout in (self._sheet_layout,self._inventory_layout,self._effects_layout,self._middle_primary_outer,
                self._primary_top_outer,self._left_primary_outer):layout.setSizeConstraint(QHBoxLayout.SetFixedSize)

    def cycle_mode(self,side,delta):
        modes=self.LEFT if side=='left' else self.RIGHT
        current=getattr(self,side+'_mode');setattr(self,side+'_mode',modes[(modes.index(current)+delta)%len(modes)])
        owner=self._view;owner._settings['unitVisualLeft']=self.left_mode;owner._settings['unitVisualRight']=self.right_mode
        owner._schedule_settings_save();self._sync_modes();self._last_finalized_layout_signature=None
        if self._current_row is not None:self.set_unit(self._current_row,self._current_index)

    def _sync_modes(self):
        self._codex_mode=self.left_mode!='Image group'
        self._codex_text_side='left' if self.left_mode=='UFOpedia: text left' else 'right'
        for side,button,modes,previous in zip(('left','right'),(self.left_button,self.right_button),(self.LEFT,self.RIGHT),self.previous_buttons):
            current=getattr(self,side+'_mode');n=modes.index(current)
            button.setText(current)
            button.setToolTip(f'{side.title()}: {current}. Click: {modes[(n+1)%len(modes)]}.')
            previous.setToolTip('Previous: '+modes[(n-1)%len(modes)])

    def refresh_report_only(self):
        if self.right_mode!='Details' or self._current_row is None:return
        from ..model.domain_visuals import visual_index
        report=cosmetics_report_data_for_row(visual_index(self._view._project_session,for_details=True),self._current_row)
        for key,(_,previews) in list(self._resolution_cache.items()):
            if key[1]==id(self._current_row) and key[3]=='Details':self._resolution_cache[key]=(report,previews)
        from .unit_cosmetics_panel import _cosmetics_report_to_html
        text,legend=_cosmetics_report_to_html(report)
        self._report.setHtml(text);self._details_legend.setText(legend);self._fit_report_height_to_contents()

    def _resolved_content_for_row(self,row,index):
        # Keep index/row identity positions compatible with shared targeted invalidation.
        key=(id(index),id(row),self.left_mode,self.right_mode,str(getattr(index,'selected_language','')))
        from ..performance import cache_event
        if key in self._resolution_cache:
            cache_event('unit_plans.hit')
            self._resolution_cache.move_to_end(key);report,previews=self._resolution_cache[key];return report,list(previews)
        cache_event('unit_plans.miss')
        if self.right_mode=='Details':
            from ..model.domain_visuals import visual_index
            report=cosmetics_report_data_for_row(visual_index(self._view._project_session,for_details=True),row)
        else:report=CosmeticsReport()
        previews=cosmetics_previews_for_row(index,row,include_sheet=self.right_mode=='Spritesheet',include_codex=self._codex_mode,include_primary=self.left_mode=='Image group',include_weapons=self.right_mode=='Weapons/items')
        def keep(p):
            slot=str(getattr(p,'slot',''));group=str(getattr(p,'layout_group',''))
            if slot=='battlescape_sheet':return self.right_mode=='Spritesheet'
            if group=='codex':return self._codex_mode
            if group=='weapon' or slot.startswith(('weapon_col_','builtin_weapons','melee_weapon')):return self.right_mode=='Weapons/items'
            return self.left_mode=='Image group'
        previews=tuple(p for p in previews if keep(p))
        self._resolution_cache[key]=(report,previews)
        while len(self._resolution_cache)>64:self._resolution_cache.popitem(last=False)
        return report,list(previews)

    def _show_bottom_codex_cards(self,previews):
        super()._show_bottom_codex_cards(previews)
        if not getattr(self,'_mode_ready',False):return
        while self._codex_grid.count():self._codex_grid.takeAt(0)
        columns=2 if self.right_mode=='None' else 1
        for n,card in enumerate(self._codex_cards[:len(previews)]):
            self._codex_grid.addWidget(card,n//columns,n%columns,Qt.AlignLeft|Qt.AlignTop)
        self._codex_panel.hide();self._sheet_bottom_panel.hide()

    def _show_bottom_sheet_card(self,preview,*,fallback_title='Spritesheet'):
        self._active_sheet=preview is not None
        super()._show_bottom_sheet_card(preview,fallback_title=fallback_title)

    def clear(self):
        self._active_sheet=False
        super().clear()

    def _apply_sheet_details_only_visibility(self):
        if not getattr(self,'_mode_ready',False):return super()._apply_sheet_details_only_visibility()
        art=self.left_mode=='Image group'
        self._left_primary_wrap.setVisible(art);self._primary_top_row.setVisible(art)
        self._sheet_panel.setVisible(art);self._middle_primary_wrap.setVisible(art)
        self._codex_grid_host.setVisible(not art)
        self._weapon_wrap.setVisible(self.right_mode=='Weapons/items')
        self._details_card.setVisible(self.right_mode=='Details' and bool(self._report.toPlainText()))
        self._sheet_card.setVisible(self.right_mode=='Spritesheet' and self._active_sheet)
        self._sheet_bottom_panel.hide();self._codex_panel.hide();self._top_visual_row.hide()
        self._sounds_player.setVisible(self._sounds_toggle_btn.isChecked())
        from .visual_placeholders import apply_unit_phantoms
        apply_unit_phantoms(self)

    def set_unit(self,row,index):
        self._active_sheet=False
        if not row or index is None:
            self._current_row=row;self._current_index=index;self.clear();return
        super().set_unit(row,index)
        if not getattr(self,'_mode_ready',False):return
        self._sync_modes()
        if self.right_mode=='Spritesheet' and row and index:
            _,previews=self._resolved_content_for_row(row,index)
            sheet=next((p for p in previews if p.slot=='battlescape_sheet'),None)
            if sheet is not None:self._show_bottom_sheet_card(sheet)
        # 2x2 companion art is wider; Floorob remains directly under its front.
        from ..model.cosmetics_index import _armor_tile_size
        armor=index.armors.get(str(row.get('armor',''))) if index and row else None
        large=bool(armor and _armor_tile_size(armor.node)>=2)
        if self.left_mode=='Image group':
            from .visual_placeholders import empty_preview
            _,plans=self._resolved_content_for_row(row,index);by_slot={p.slot:p for p in plans}
            shown={card for _,card in self._visible_cards}
            for card,slot,title in ((self._floor_card,'floor_object','Floorob'),(self._death_card,'death_animation','Death animation')):
                if slot=='death_animation' and large and slot not in by_slot:
                    card.hide();continue
                if card not in shown:self._add_card(card,by_slot.get(slot) or empty_preview(title,slot),0,0,fallback_title=title)
            if not large and self._bigob_card not in shown:
                self._show_left_card(self._bigob_card,by_slot.get('corpse_bigob') or empty_preview('Bigob','corpse_bigob'),fallback_title='Bigob')
        self._floor_spawn_layout.removeWidget(self._floor_card);self._sheet_layout.removeWidget(self._floor_card)
        if large:self._sheet_layout.insertWidget(1,self._floor_card,0,Qt.AlignLeft|Qt.AlignTop)
        else:self._floor_spawn_layout.insertWidget(0,self._floor_card,0,Qt.AlignLeft|Qt.AlignTop)
        self._apply_sheet_details_only_visibility();self._finalize_visual_size()

    def _finalize_visual_size_now(self):
        if not getattr(self,'_mode_ready',False):return super()._finalize_visual_size_now()
        for layout in (self._sheet_layout,self._inventory_layout,self._floor_spawn_layout,self._effects_layout,
                self._middle_primary_outer,self._primary_top_outer,self._weapon_grid,self._weapon_outer,
                self._details_layout,self._codex_grid,self._mode_layout,self._visual_outer):
            from .visual_placeholders import freeze_layout
            freeze_layout(layout)
        # Hidden lanes report near-zero hints. Explicitly include the owning
        # primary wrappers bottom-up when returning to the image group.
        for layout in (self._left_primary_outer,self._mode_layout):freeze_layout(layout)
        self._mode_row.adjustSize();hint=self._mode_row.sizeHint()
        self._visual_wrap.setMinimumSize(max(1,hint.width()+8),max(180,hint.height()+8))
        self._visual_wrap.resize(self._visual_wrap.minimumSize());self._visual_wrap.adjustSize()
        self._last_finalized_layout_signature=self._visual_layout_signature()
