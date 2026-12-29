"""Derived views rendered by the existing YAML panes, v1.15.0."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton,QMenu
from ..model.relationships import relationships
from .provenance_legend import SourceHunk,assign_provenance_qcolors,open_source_hunk

REFERENCE_VIEWS_PATCH_VERSION='1.28.0'

def reference_rows(session,section,ident,mode):
    service=relationships(session);rows=[]
    if not ident:return rows
    def add(group,target_section,target,meaning,field,owner_section,owner):
        destination_field=field if owner_section==target_section else '_armor.'+field if owner_section=='armors' and target_section=='units' else ''
        rows.append((group,target_section,target,meaning,field,owner_section,owner,destination_field))
    if section=='manufacture' and mode=='Production':
        for link in service.outgoing(section,ident):
            if link.target_section!='research':add('production',link.target_section,link.target_id,link.meaning,link.field,link.source_section,link.source_id)
    elif mode in ('Used by','Ammo'):
        data=service.item_context(ident)
        groups=(('users','users'),('lists','equipment_lists')) if mode=='Used by' else (('accepts','accepts_ammo'),('accepted_by','accepted_by'))
        for key,title in groups:
            for sec,target,meaning,field,owner_sec,owner in data[key]:add(title,sec,target,meaning,field,owner_sec,owner)
    else:
        for link in service.outgoing(section,ident):
            if link.target_section=='research':add('research',link.target_section,link.target_id,link.meaning,link.field,link.source_section,link.source_id)
        for link in service.incoming(section,ident):
            if link.source_section=='research':add('research','research',link.source_id,'Referenced by: '+link.meaning,link.field,link.source_section,link.source_id)
        if section in ('units','soldiers'):
            links=list(service.outgoing(section,ident))
            for link in tuple(links):
                if link.target_section=='armors':links.extend(service.outgoing('armors',link.target_id))
            for target in links:
                if target.target_section=='items':
                    for link in service.incoming('items',target.target_id):
                        if link.source_section=='research':add('research','research',link.source_id,'Via '+target.target_id+': '+link.meaning,link.field,'research',link.source_id)
    return list(dict.fromkeys(rows))

def reference_document(session,section,ident,mode):
    if section=='alienRaces' and mode in ('Missions','Research'):
        from .race_missions import document
        return document(session,ident,mode)
    from .raw_source import source_document
    rows=reference_rows(session,section,ident,mode)
    document=source_document(session,[(owner_sec,owner,(field,),'') for _,_,_,_,field,owner_sec,owner,_ in rows])
    targets={}
    by_owner={};by_source={}
    for _,sec,target,_,field,owner_sec,owner,destination in rows:
        value=(sec,target,destination)
        by_owner.setdefault((owner_sec,owner),[]).append(value)
        record=session.source(owner_sec,owner,field)
        if record:by_source.setdefault((record.path,field.split('.')[0]),[]).append(value)
    for n,owner in document.owners.items():
        hunk=document.hunks[n]
        values=by_owner.get(owner[:2],[])+by_source.get((hunk[0],document.fields[n].split('.')[0]),[])
        targets[n]=tuple(dict.fromkeys(values))
    text=document.text
    return text,{n:SourceHunk(*h) for n,h in document.hunks.items()},targets,document.owners

def add_reference_actions(menu,window,session,target,hunk):
    if target:
        from .relationship_panel import navigate
        values=(target,) if isinstance(target[0],str) else target
        for sec,ident,field in values:
            if sec!='units' and sec not in window.domain_views and sec!='armors':continue
            action=menu.addAction('Go to '+sec+': '+ident)
            action.setEnabled((sec,ident) in session.records)
            action.triggered.connect(lambda _=False,s=sec,i=ident,f=field:navigate(window,session,s,i,f))
    if hunk:menu.addAction('Open exact source',lambda:open_source_hunk(hunk,window))

def selector(button,previous,choices,current,select):
    from .context_controls import cycle_choices
    button.setFixedWidth(112)
    button._close_state_menu=True
    cycle_choices(button,choices,current,select)
    def back():
        values=[value for _,value in choices];select(values[(values.index(current())-1)%len(values)])
    previous.clicked.connect(back);previous.setFixedWidth(22);previous.setToolTip('Previous YAML view')

def install_domain(view):
    yaml=view.details;original=yaml.set_definition;original_clear=yaml.clear
    yaml.heading.hide();yaml.context_mode='YAML';yaml._reference_targets={}
    if view.section=='research':return
    choices=['YAML','Used by','Ammo','Research'] if view.section=='items' else ['YAML','Research']
    if view.section=='soldiers':choices=['YAML','Armor','Research']
    if view.section=='manufacture':choices=['YAML','Production','Research']
    if view.section=='alienRaces':choices=['YAML','Missions','Research']
    bar=yaml.layout().itemAt(0).layout();button=QPushButton('YAML',yaml);previous=QPushButton('↑',yaml)
    bar.insertWidget(0,button);bar.insertWidget(1,previous);bar.insertStretch(2,1)
    yaml.context_button=button;yaml.context_previous=previous
    from .yaml_panel import _ArmorContext
    armor_context=_ArmorContext(view,yaml) if view.section=='soldiers' else None
    yaml._render_armor=view.refresh_details
    def display(ident,node,origins):
        yaml.view=view
        if yaml.context_mode=='Armor' and armor_context is not None:
            visuals=getattr(view,'visuals',None)
            target=getattr(visuals,'_selected_armors',{}).get(ident,node.get('armor',''))
            if getattr(visuals,'ident',None)==ident:target=getattr(visuals,'_armor_id',target)
            armor_context.ident=str(target or '');yaml.view=armor_context
            armor_node,armor_origins=view.session.effective('armors',armor_context.ident)
            yaml._reference_targets={};original(armor_context.ident,armor_node,armor_origins)
            yaml.text.setPlaceholderText('Selected armor definition is not loaded.' if target else 'No armor selected.')
            return
        if yaml.context_mode=='YAML':
            yaml._reference_targets={};original(ident,node,origins);return
        text,hunks,targets,owners=reference_document(view.session,view.section,ident,yaml.context_mode)
        yaml._hunks=hunks;yaml._fields={};yaml._unsourced={};yaml._reference_targets=targets;yaml._reference_owners=owners
        yaml.default_legend.clear();yaml.default_legend.hide()
        from collections import Counter
        paths=[p for p,_ in Counter(h.path for h in hunks.values()).most_common()];colors=assign_provenance_qcolors(paths,main_path=paths[0] if paths else '')
        yaml.highlighter.configure(key_line_colors={n:colors[h.path] for n,h in hunks.items()},link_lines=set(hunks))
        yaml.text.setPlainText(text);yaml.text.set_selected_id(ident)
        yaml.text.configure_folding('missions' if view.section=='alienRaces' and yaml.context_mode=='Missions' else 'sources',(view.section,ident,yaml.context_mode))
        from pathlib import Path
        from .provenance_legend import LegendSource,grouped_legend_html
        records=[];seen=set()
        for owner_sec,owner,field in owners.values():
            record=view.session.source(owner_sec,owner,field) or view.session.default_target(owner_sec,owner,'type')
            if record and record.path not in seen:
                seen.add(record.path);records.append(LegendSource(record.path,Path(record.path).name,str(record.info.get('mod_id','')),str(record.info.get('mod_name','')),int(getattr(record.info['loaded'],'order',0))))
        yaml.legend.setText(grouped_legend_html(records,colors,max_mod_order=max((r.order for r in records),default=0),main_path=paths[0] if paths else ''));yaml.legend.setVisible(bool(records))
        from .text_panel_theme import refresh
        refresh(yaml)
        # Same font and text widget as YAML; no hidden alternate font target.
        yaml._definition_ident=None;yaml._definition_node=None;yaml._definition_origins=None
    def select(mode):
        yaml.context_mode=mode;button.setText(mode);view.refresh_details()
    selector(button,previous,[(m,m) for m in choices],lambda:yaml.context_mode,select)
    yaml.set_definition=display
    def clear():
        original_clear();yaml._reference_targets={};yaml.view=view
        if armor_context is not None:armor_context.ident=''
    yaml.clear=clear
    original_menu=yaml.context_menu
    def context_menu(pos):
        if yaml.context_mode in ('YAML','Armor'):original_menu(pos);return
        line=yaml.text.cursorForPosition(pos).blockNumber();menu=yaml.text.createStandardContextMenu()
        add_reference_actions(menu,view.window,view.session,yaml._reference_targets.get(line),yaml._hunks.get(line))
        yaml.text.add_fold_actions(menu,line)
        owner=getattr(yaml,'_reference_owners',{}).get(line)
        if owner:
            from .field_source_menu import add_history
            add_history(menu,yaml,view.session,*owner,yaml._hunks.get(line))
        menu.exec(yaml.text.mapToGlobal(pos));menu.deleteLater()
    yaml.context_menu=context_menu
    # Existing signal captured the original bound method; reconnect it.
    yaml.text.customContextMenuRequested.disconnect();yaml.text.customContextMenuRequested.connect(context_menu)

def install_units(units,window):
    controls=units._detail_mode_buttons[0].parentWidget();layout=controls.layout()
    for old in units._detail_mode_buttons:layout.removeWidget(old);old.hide()
    units._detail_mode_buttons=()
    button=QPushButton('Unit',controls);previous=QPushButton('↑',controls);layout.insertWidget(0,button,1);layout.insertWidget(1,previous)
    units.yaml_view_button=button;units.yaml_view_previous=previous
    original_select=units._select_detail_mode;original_update=units._update_side_panel_button_state;original_refresh=units._refresh_detail_pane;original_menu=units._show_detail_source_target_menu
    labels={'yaml':'Unit','armor':'Armor','spawnloc':'Spawn locations','research':'Research'}
    def update():original_update();button.setText(labels.get(units._side_panel_mode,'Unit'))
    units._update_side_panel_button_state=update
    def select(mode):
        if mode=='research':
            units._side_panel_mode=mode;units._open_detail_side_panel();update()
            row=units._current_source_row()
            if row>=0:refresh(units,row)
        else:original_select(mode)
        update()
    units._select_detail_mode=select
    selector(button,previous,[(label,mode) for mode,label in labels.items()],lambda:units._side_panel_mode,select)
    from .yaml_geometry import preserve_dimensions
    @preserve_dimensions
    def refresh(owner,row):
        if 0<=row<len(units._rows):
            units._detail_pane.set_selected_id(units._rows[row].get('armor' if units._side_panel_mode=='armor' else 'type',''))
        if units._side_panel_mode!='research':original_refresh(row);return
        ident=str(units._rows[row].get('type','')) if 0<=row<len(units._rows) else None
        text,hunks,targets,owners=reference_document(units._project_session,'units',ident,'Research')
        from collections import Counter
        paths=[p for p,_ in Counter(h.path for h in hunks.values()).most_common()];colors,legend=units._detail_source_style(paths)
        units._detail_line_hunks=hunks;units._detail_entry_context={n:owner[:2] for n,owner in owners.items()};units._reference_targets=targets;units._yaml_source_owners=owners
        units._activate_yaml_detail_highlighter(key_line_colors={n:colors[h.path] for n,h in hunks.items()},link_lines=set(hunks))
        units._detail_pane.setPlainText(text);units._detail_pane.set_selected_id(ident);units._detail_pane.configure_folding('sources',('units',ident,'Research'));units._rehighlight_detail();units._set_source_legend(legend)
    def render(row):return refresh(units,row)
    units._refresh_detail_pane=render
    def context_menu(pos):
        if units._side_panel_mode!='research':original_menu(pos);return
        n=units._detail_pane.cursorForPosition(pos).blockNumber();menu=units._detail_pane.createStandardContextMenu()
        add_reference_actions(menu,window,units._project_session,units._reference_targets.get(n),units._detail_line_hunks.get(n))
        units._detail_pane.add_fold_actions(menu,n)
        owner=getattr(units,'_yaml_source_owners',{}).get(n)
        if owner:
            from .field_source_menu import add_history
            add_history(menu,units,units._project_session,*owner,units._detail_line_hunks.get(n))
        menu.exec(units._detail_pane.mapToGlobal(pos));menu.deleteLater()
    units._detail_pane.customContextMenuRequested.disconnect();units._detail_pane.customContextMenuRequested.connect(context_menu)
