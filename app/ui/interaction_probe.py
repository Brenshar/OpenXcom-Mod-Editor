"""Input-to-Qt-paint measurements; no synchronous file writes or frame-rate polling."""
from time import perf_counter
from collections import Counter
from PySide6.QtCore import QObject,QEvent,QTimer,Qt
from PySide6.QtWidgets import QApplication,QAbstractItemView,QAbstractItemDelegate,QLineEdit
from ..performance import monitor
from ..diagnostics import record,selection,cell,operation_id

INTERACTION_PROBE_PATCH_VERSION='1.11.0_datasheet_interactions'

class InteractionProbe(QObject):
    def __init__(self,window):
        super().__init__(window);self.window=window;self.pending={};self.serial=0
        self._tables={};self.scrolls={};self.gestures={};self._scroll_timers={}
        for page in [window.units_view]+list(window.domain_views.values()):
            table=page.table;self._tables[table]=page
            table._interaction_probe=self
            for axis,bar in (('horizontal',table.horizontalScrollBar()),('vertical',table.verticalScrollBar())):
                bar.valueChanged.connect(lambda value,t=table,a=axis:self.scroll_moved(t,a,value))
                bar.sliderPressed.connect(lambda t=table,a=axis:self.scroll_start(t,'scrollbar_drag',a))
                bar.sliderReleased.connect(lambda t=table:self._scroll_timers[t].start())
                bar.actionTriggered.connect(lambda action,t=table,a=axis:self.scroll_start(t,'scrollbar_action',a))
            timer=QTimer(self);timer.setSingleShot(True);timer.setInterval(180)
            timer.timeout.connect(lambda t=table:self.scroll_finish(t));self._scroll_timers[table]=timer
            table.model().modelReset.connect(lambda t=table:self.model_changed(t,'model_reset'))
            table.model().layoutChanged.connect(lambda *_,t=table:self.model_changed(t,'layout_changed'))
        QApplication.instance().installEventFilter(self)

    def _table_for(self,widget):
        while widget is not None:
            if widget in self._tables:return widget
            widget=widget.parentWidget() if hasattr(widget,'parentWidget') else None
        return None

    def eventFilter(self,watched,event):
        log=monitor()
        if event.type()==QEvent.KeyPress:
            table=self._table_for(watched)
            if table is not None and QApplication.activeModalWidget() is None:
                arrows=(Qt.Key_Left,Qt.Key_Right,Qt.Key_Up,Qt.Key_Down)
                if event.key() in arrows or (event.text() and event.text().isprintable()):
                    self.begin(table,'navigation' if event.key() in arrows else 'typing',event.key())
                if event.key() in arrows and not event.modifiers() & (Qt.ControlModifier|Qt.AltModifier):
                    if watched is not table and table.state()==QAbstractItemView.EditingState:
                        return self._commit_arrow(table,watched,event.key())
        elif event.type()==QEvent.MouseButtonPress:
            table=self._table_for(watched)
            if table is not None and watched is table.viewport() and table.indexAt(event.position().toPoint()).isValid():
                self.begin(table,'mouse_selection')
                if log is not None and log.enabled:
                    self.gestures[table]={'id':operation_id(),'start':event.position().toPoint(),
                                          'cell':cell(table.indexAt(event.position().toPoint())),
                                          'selection':selection(table),'modifiers':event.modifiers().value}
                    table._last_gesture_id=self.gestures[table]['id']
        elif event.type()==QEvent.MouseButtonRelease:
            table=self._table_for(watched)
            if table in self.gestures:
                gesture=self.gestures.pop(table);end=event.position().toPoint()
                final_cell=cell(table.indexAt(end));drag=(getattr(table,'_selection_dragged',False) or (end-gesture['start']).manhattanLength()>=QApplication.startDragDistance())
                QTimer.singleShot(0,lambda t=table,g=gesture,c=final_cell,d=drag:self.gesture_finished(t,g,c,d))
        return False

    def gesture_finished(self,table,gesture,end_cell,drag):
        record('selection_gesture',operation_id=gesture['id'],start_cell=gesture['cell'],end_cell=end_cell,
               gesture='drag' if drag else 'click',modifiers=gesture['modifiers'],
               selection_before=gesture['selection'],selection_after=selection(table),
               editor_open=table.state()==QAbstractItemView.EditingState)

    def model_changed(self,table,reason):
        log=monitor()
        if log is None or not log.enabled or log.closed:return
        record('datasheet_model_change',reason=reason,selection=selection(table))

    def _positions(self,table):
        return {'horizontal':table.horizontalScrollBar().value(),'vertical':table.verticalScrollBar().value()}

    def _paint_stats(self,table):
        model=table.model()
        while hasattr(model,'sourceModel'):model=model.sourceModel()
        return list(getattr(model,'_paint_stats',(0,0,0.)))

    def scroll_start(self,table,source,axis=None):
        log=monitor()
        if log is None or not log.enabled or log.closed:return None
        item=self.scrolls.get(table)
        if item is None:
            item={'id':operation_id(),'start':perf_counter(),'last_input':perf_counter(),
                  'start_positions':self._positions(table),'source':set(),'axes':set(),
                  'inputs':0,'movements':0,'paints':0,'paint_ms':0.,'max_paint_ms':0.,
                  'max_paint_gap_ms':0.,'last_paint':None,'first_paint_ms':None,
                  'long_paint_count':0,'long_paint_gap_count':0,
                  'paint_stats':self._paint_stats(table),
                  'requested_pixel_delta':[0,0],'requested_angle_delta':[0,0]}
            self.scrolls[table]=item
        item['source'].add(source)
        if axis:item['axes'].add(axis)
        self._scroll_timers[table].start()
        return item

    def scroll_input(self,table,event):
        item=self.scroll_start(table,'wheel')
        if item is None:return
        item['inputs']+=1;item['last_input']=perf_counter()
        for key,delta in (('requested_pixel_delta',event.pixelDelta()),('requested_angle_delta',event.angleDelta())):
            item[key][0]+=delta.x();item[key][1]+=delta.y()

    def scroll_moved(self,table,axis,value):
        item=self.scroll_start(table,'scrollbar_value',axis)
        if item is not None:item['movements']+=1;item['last_input']=perf_counter()

    def scroll_painted(self,table,duration_ms):
        item=self.scrolls.get(table)
        if item is None:return
        log=monitor()
        if log is None or not log.enabled or log.closed:self.scrolls.pop(table,None);return
        now=perf_counter();item['paints']+=1;item['paint_ms']+=duration_ms
        if duration_ms>32:item['long_paint_count']+=1
        item['max_paint_ms']=max(item['max_paint_ms'],duration_ms)
        if item['first_paint_ms'] is None:item['first_paint_ms']=(now-item['start'])*1000
        if item['last_paint'] is not None:
            gap=(now-item['last_paint'])*1000
            item['max_paint_gap_ms']=max(item['max_paint_gap_ms'],gap)
            if gap>32:item['long_paint_gap_count']+=1
        item['last_paint']=now;item['final_input_to_paint_ms']=(now-item['last_input'])*1000

    def scroll_finish(self,table):
        item=self.scrolls.pop(table,None)
        if item is None:return
        log=monitor()
        if log is None or not log.enabled or log.closed:return
        end=self._positions(table);vp=table.viewport()
        stats=[after-before for before,after in zip(item['paint_stats'],self._paint_stats(table))]
        record('datasheet_scroll',operation_id=item['id'],sources=sorted(item['source']),axes=sorted(item['axes']),
               start_positions=item['start_positions'],end_positions=end,
               requested_pixel_delta=item['requested_pixel_delta'],requested_angle_delta=item['requested_angle_delta'],
               inputs=item['inputs'],movements=item['movements'],paint_count=item['paints'],
               first_paint_ms=item['first_paint_ms'],final_input_to_paint_ms=item.get('final_input_to_paint_ms'),
               max_paint_gap_ms=round(item['max_paint_gap_ms'],3),max_paint_ms=round(item['max_paint_ms'],3),
               paints_over_32ms=item['long_paint_count'],paint_gaps_over_32ms=item['long_paint_gap_count'],
               scalar_paint_requests=stats[0],scalar_paint_cache_hits=stats[1],scalar_role_fetch_ms=round(stats[2],3),
               total_paint_ms=round(item['paint_ms'],3),duration_ms=round((perf_counter()-item['start'])*1000,3),
               qt_paint_complete=bool(item['paints']),physical_display_measured=False,
               visible_rows=[table.rowAt(0),table.rowAt(max(0,vp.height()-1))],
               visible_columns=[table.columnAt(0),table.columnAt(max(0,vp.width()-1))],
               selection=selection(table),**monitor().context(self._tables[table]))

    def _commit_arrow(self,table,widget,key):
        editor=widget
        while editor is not None and editor.parentWidget() is not table.viewport():editor=editor.parentWidget()
        if editor is None:return False
        index=table.currentIndex();source=index.model().mapToSource(index) if hasattr(index.model(),'mapToSource') else index
        model=source.model();column=model._cols[source.column()]
        if isinstance(editor,QLineEdit) and editor.text().strip() and column.typ in (int,float):
            import math
            try:
                value=int(editor.text().strip()) if column.typ is int else float(editor.text().strip())
                if not math.isfinite(value):raise ValueError()
            except ValueError:
                editor.setToolTip('Enter a valid number before leaving this cell.');editor.setStyleSheet('border:1px solid #d05050;');return True
        self.commit(table)
        delegate=table.itemDelegateForIndex(index)
        delegate.commitData.emit(editor)
        # Domain/armor validation can reject an otherwise syntactically valid
        # value. Keep focus in that editor if its model recorded an error.
        if getattr(model,'_last_edit_rejected',False):return True
        delegate.closeEditor.emit(editor,QAbstractItemDelegate.NoHint)
        moves={Qt.Key_Left:QAbstractItemView.MoveLeft,Qt.Key_Right:QAbstractItemView.MoveRight,
               Qt.Key_Up:QAbstractItemView.MoveUp,Qt.Key_Down:QAbstractItemView.MoveDown}
        target=table.moveCursor(moves[key],Qt.NoModifier)
        if target.isValid():table.setCurrentIndex(target);table.scrollTo(target)
        table.setFocus();table.viewport().update(table.visualRect(table.currentIndex()));return True

    def begin(self,table,kind,key=None):
        log=monitor()
        if log is None or not log.enabled or log.closed:return
        if table in self.pending:
            prior=self.pending.pop(table)
            log.record('interaction_superseded',interaction_id=prior['id'],kind=prior['kind'],**prior['context'])
        self.serial+=1
        context=log.context(self._tables[table]);index=table.currentIndex()
        selected_ranges=table.selectionModel().selection()
        selected=sum(r.width()*r.height() for r in selected_ranges)
        page=self._tables[table];visual=getattr(page,'visuals',getattr(page,'_cosmetics_panel',None))
        panels={'yaml':bool(page._details_action.isChecked()) if hasattr(page,'section') else page._detail_panel_is_open(),
                'visuals':bool(page._visuals_action.isChecked()) if hasattr(page,'section') else page._lower_panel_mode=='cosmetics',
                'source':bool(getattr(page,'_source_target_btn',None) and page._source_target_btn.isChecked()),
                'comparison':getattr(page,'_lower_panel_mode','')=='compare',
                'heatmap':getattr(page,'_heatmap_mode',lambda:'unsupported')()}
        context.update(selection_before=selection(table),panels=panels,visible_rows=table.model().rowCount(),visible_columns=table.model().columnCount()-table.horizontalHeader().hiddenSectionCount(),
                       selected_cells=selected,zoom=getattr(visual,'_zoom',getattr(visual,'_ui_zoom',lambda:None)() if visual is not None else None))
        self.pending[table]={'id':self.serial,'kind':kind,'key':key,'start':perf_counter(),'wait':log._wait_clock(),
            'context':context,'row':index.row(),'column':index.column(),'phases':Counter(),'decisions':Counter(),'facts':{},'commit':None}
        if not hasattr(log,'_latest_inputs'):log._latest_inputs={}
        log._latest_inputs[context.get('tab','')]=(self.serial,perf_counter())

    def commit(self,table):
        log=monitor()
        if log is None or not log.enabled:return
        item=self.pending.get(table)
        if item is None:self.begin(table,'edit_commit');item=self.pending.get(table)
        if item is not None:
            item['commit']=perf_counter();item['kind']='edit_commit'
            item['context']['selection_at_commit']=selection(table)

    def phase(self,name,milliseconds):
        if not self.pending:return
        table=self.window.tabs.currentWidget().table;item=self.pending.get(table)
        if item is not None:item['phases'][name]+=milliseconds

    def decision(self,name,**fields):
        table=self.window.tabs.currentWidget().table;item=self.pending.get(table)
        if item is not None:
            item['decisions'][name]+=1
            for key,value in fields.items():
                if isinstance(value,(int,float,str,bool)):item['facts'][name+'.'+key]=value
        log=monitor()
        if log and log.enabled and fields.get('reason')=='explicit_reload':log.record('cache_decision',cache=name,**fields)

    def painted(self,table,region=None):
        item=self.pending.get(table);log=monitor()
        if item is None or log is None or not log.enabled:return
        # A paint for another area is not proof that the selected cell painted.
        index=table.currentIndex()
        if not index.isValid() or not table.visualRect(index).intersects(table.viewport().rect()):return
        if region is not None and not region.intersects(table.visualRect(index)):return
        self.pending.pop(table,None);now=perf_counter()
        waiting=max(0.,log._wait_clock()-item['wait']);elapsed=max(0.,now-item['start']-waiting)*1000
        context=item['context'];context.update(log.context(self._tables[table]));context['selected_cells']=selection(table)['selected_cells'];context['selection_at_paint']=selection(table)
        changed='row' if index.row()!=item['row'] else 'cell' if index.column()!=item['column'] else 'same_cell'
        details={'interaction_id':item['id'],'kind':item['kind'],'navigation':changed,'duration_ms':round(elapsed,3),
                 'qt_paint_complete':True,'physical_display_measured':False,'decisions':dict(item['decisions'])}
        if item['commit'] is not None:details['commit_to_paint_ms']=round((now-item['commit'])*1000,3)
        if elapsed>=32:
            details['phases_ms']={k:round(v,3) for k,v in item['phases'].items()}
            details['work']=item['facts']
        log.record('datasheet_paint_ready',**details,**context)
        if item['commit'] is not None:
            def checkpoint():
                if log.enabled and not log.closed:log.record('edit_event_loop_ready',interaction_id=item['id'],duration_ms=round((perf_counter()-item['commit'])*1000,3),**context)
            QTimer.singleShot(0,checkpoint)

def note(name,**fields):
    log=monitor()
    if log is None or not log.enabled or log.closed:return
    window=log.window();probe=getattr(window,'interaction_probe',None)
    if probe is not None:probe.decision(name,**fields)
