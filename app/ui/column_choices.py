"""Shared thematic column membership and menus, v1.14.0."""
from collections import OrderedDict
from PySide6.QtGui import QAction
from .editor_controls import is_computed_column

COLUMN_CHOICES_PATCH_VERSION='1.28.0'

def categories(columns, presets):
    """Assign every column once; presets also match their flattened children."""
    buckets=OrderedDict()
    for i,col in enumerate(columns):
        key=col.key;plain=key.removeprefix('_armor.');low=plain.lower()
        if plain=='tags' or plain.startswith('tags.'):name='Tags'
        elif key in ('_label','_armor._label'):name='Identity'
        elif is_computed_column(key):name='Editor information'
        elif plain in ('type','id','name','armor','race','rank','group','listOrder','refNode'):name='Identity'
        elif 'sound' in low or 'voice' in low:name='Sounds'
        elif any(t in low for t in ('sprite','animation','drawing','height','layer','gender','frequency','cosmetic')):name='Visuals'
        elif plain.startswith(('stats.','minStats.','maxStats.','statCaps.','trainingStatCaps.')):name='Progression' if plain.startswith(('statCaps.','trainingStatCaps.')) else 'Stats'
        else:
            name=None
            for title,fields in presets.items():
                if title in ('Default','Extended'):continue
                fields=fields.split() if isinstance(fields,str) else fields
                if any(plain==field or plain.startswith(field+'.') or key==field or key.startswith(field+'.') for field in fields):
                    name=title;break
            if name is None:
                if any(t in low for t in ('cost','buy','sell','storage','transfer','manufactur','monthly')):name='Economy'
                elif any(t in low for t in ('require','research','unlock','depend','getonefree','disable','lookup')):name='Research'
                elif any(t in low for t in ('weapon','ammo','attack','damage','accuracy','power','shot','melee','clip','tuauto','tusnap','tuaimed')):name='Combat'
                elif any(t in low for t in ('armor','immune','resist','modifier')):name='Protection'
                elif any(t in low for t in ('corpse','spawn','recover','capture','alien','civilian')):name='Recovery and spawning'
                elif any(t in low for t in ('move','walk','run','kneel','fly','size','weight','inventory')):name='Movement and inventory'
                else:name='Other fields'
        buckets.setdefault(name,[]).append(i)
    return buckets

def populate(owner,menu,table,columns,presets,set_columns,label,allowed=None,is_visible=None):
    """One membership map feeds the unnamed individual list and preset submenus."""
    from .units_view import _ScrollableColumnsMenu
    from .editor_controls import configure_menu_font
    for old in menu.actions():
        if old.menu() is not None:old.menu().deleteLater()
    menu.clear();configure_menu_font(menu)
    controls=owner if hasattr(owner,'_configure_columns_menu') else owner.units
    controls._configure_columns_menu(menu)
    individual=_ScrollableColumnsMenu('Individual columns',menu);individual.setToolTipsVisible(True);menu.addMenu(individual)
    menu.addSeparator()
    individual.setProperty('_preserve_choice_order',True)
    refs=[individual,individual.menuAction()];actions={};groups={};members={}
    session=getattr(owner,'session',None) or getattr(owner,'_project_session',None)
    def listed(i):
        key=columns[i].key;plain=key.removeprefix('_armor.')
        if key in ('_stats_avg','_stats_weighted'):return False
        if plain!='tags':return True
        if any(c.key.startswith(key+'.') for c in columns):return False
        if session is None:return False
        section='armors' if key.startswith('_armor.') else getattr(owner,'section','units')
        return any(bool(session.value(section,ident,'tags')) and isinstance(session.value(section,ident,'tags'),list) for ident in session.ids(section))
    for category,indices in categories(columns,presets).items():
        indices=[i for i in indices if listed(i)]
        if allowed is not None:indices=[i for i in indices if i in allowed]
        if not indices:continue
        ordered=sorted(indices,key=lambda i:(label(columns[i]).casefold(),columns[i].key))
        if actions:individual.add_column_separator()
        submenu=_ScrollableColumnsMenu(category,menu);menu.addMenu(submenu);submenu.setToolTipsVisible(True);configure_menu_font(submenu);refs.extend((submenu,submenu.menuAction()))
        group=submenu.menuAction();group.setCheckable(True)
        group.toggled.connect(lambda checked,ix=tuple(indices):set_columns(ix,checked))
        for i in ordered:
            action=QAction(label(columns[i]),individual);action.setCheckable(True);action.setToolTip(columns[i].key)
            from ..model.tag_catalog import tag_field,tooltip
            session=getattr(owner,'session',None) or getattr(owner,'_project_session',None)
            if session is not None and tag_field(columns[i].key):action.setToolTip(tooltip(session,columns[i].key))
            action.toggled.connect(lambda checked,i=i:set_columns([i],checked))
            individual.add_column_action(action);submenu.add_column_action(action);actions[i]=action
        groups[category]=group;members[category]=tuple(indices)
    menu._column_choice_refs=refs
    if is_visible is None:is_visible=lambda i:not table.isColumnHidden(i)
    def sync():
        for i,action in actions.items():
            action.blockSignals(True);action.setChecked(is_visible(i));action.blockSignals(False)
        for name,action in groups.items():
            count=sum(is_visible(i) for i in members[name]);partial=0<count<len(members[name])
            action.blockSignals(True);action.setChecked(count==len(members[name]));action.blockSignals(False)
            action.setProperty('partial',partial);action.setText(name)
    sync();menu._sync_choices=sync
    return actions,groups
