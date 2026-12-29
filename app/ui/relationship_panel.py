"""Typed relationship navigation shared by the existing YAML panels."""

from ..model.domain_schema import IDENTITY
from .provenance_legend import SourceHunk,open_source_hunk

RELATIONSHIP_PANEL_PATCH_VERSION='1.18.0_yaml_presentation'

def navigate(window,session,section,ident,field=''):
    if section=='armors':
        units=[r for r in session.units._rows if str(r.get('armor',''))==ident]
        if units:
            navigate(window,session,'units',str(units[0].get('type','')),'_armor.'+field if field else '_armor.frontArmor');return
        window.navigate_rule('armors',ident);return
    if section=='units' or section in window.domain_views:
        window.navigate_rule(section,ident)
        if field and section=='units':
            view=window.units_view
            if hasattr(view,'field_modes'):view.field_modes.set_mode('armor' if field.startswith('_armor.') else 'unit')
            row=next((i for i,r in enumerate(view._rows) if str(r.get('type'))==ident),None)
            if row is not None:
                col=view._column_index_for_key(field)
                if col is not None and col>=0:view.table.setColumnHidden(col,False);view._navigate_datasheet_cell(row,field)
        return
    source=session.source(section,ident,field) if field else None
    source=source or session.default_target(section,ident,IDENTITY.get(section,'type'))
    if source:
        line=session.field_line(source,field) if field else source.line
        open_source_hunk(SourceHunk(source.path,line,line),window)
