"""Exact field navigation for typed item references, v1.13.0."""
from PySide6.QtWidgets import QMenu
from ..model.relationships import relationships
from .relationship_panel import navigate

RELATIONSHIP_NAVIGATION_PATCH_VERSION='1.21.0'

def add_links(menu,session,window,section,ident,field):
    service=relationships(session)
    links=[link for link in service.outgoing(section,ident) if link.field==field]
    for link in links:
        if (link.target_section,link.target_id) not in session.records:continue
        menu.addAction('Open '+link.target_section+': '+service.title(link.target_section,link.target_id),lambda _=False,l=link:navigate(window,session,l.target_section,l.target_id))
    from ..model.tag_catalog import tag_field,documentation
    if tag_field(field):
        from .provenance_legend import SourceHunk,open_source_hunk
        for article,title,text,record,kind in documentation(session,field)[1]:
            if record:
                menu.addAction('Ufopaedia: '+title+' ('+kind.lower()+')',lambda _=False,r=record:open_source_hunk(SourceHunk(r.path,r.line,r.line),window))
    return links

def cell_menu(view,table,index):
    if not index.isValid():return
    source=table.model().mapToSource(index) if hasattr(table.model(),'mapToSource') else index
    if not 0<=source.row()<len(view._rows):return
    row=view._rows[source.row()];field=view._columns[source.column()].key
    section='armors' if field.startswith('_armor.') else 'units';ident=str(row.get('armor' if section=='armors' else 'type',''))
    field=field[7:] if section=='armors' else field
    menu=QMenu(view);session=view._project_session;window=view.window()
    if field=='_label':
        from ..model.name_edits import source_hunk
        from .provenance_legend import open_source_hunk
        hunk=source_hunk(session,section,ident)
        if hunk:menu.addAction('Open name source',lambda:open_source_hunk(hunk,view))
        return menu
    add_links(menu,session,window,section,ident,field)
    if field.startswith('tags.'):
        from .domain_view import FieldDialog
        menu.addAction('Source location / move / remove…',lambda:FieldDialog(session,section,ident,field,view).exec())
    record=session.source(section,ident,field)
    if record:
        from .provenance_legend import SourceHunk,open_source_hunk
        line=session.field_line(record,field);menu.addAction('Open exact source',lambda:open_source_hunk(SourceHunk(record.path,line,line),view))
    return menu
