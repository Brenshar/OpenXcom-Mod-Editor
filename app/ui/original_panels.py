"""Original source presentation for the existing Units YAML pane."""
from PySide6.QtWidgets import QLabel
from .raw_source import source_document,definition_document,pending_notice
from .provenance_legend import SourceHunk

ORIGINAL_PANELS_PATCH_VERSION='1.18.0_yaml_presentation'

def source_notice(text,message):
    # Kept as an inert compatibility hook for existing callers.
    return

def spawn_document(units,ident,races_only=False):
    session=units._project_session;requests=[]
    for row in units._alienrace_matches_for_unit(ident):requests.append(('alienRaces',row['id'],('members','membersRandom'),row['path']))
    if not races_only:
        for row in units._spawn_location_chains_for_unit(ident):
            requests.append(('terrains',row['terrain'],('mapBlocks',),row.get('path','')))
            for chain in row.get('chains',()):
                item=chain.get('item','');requests.append(('items',item,('spawnUnit',),chain.get('item_path','')))
                for user in units._spawner_item_units(item):requests.append(('units',user['id'],('builtInWeapons','builtInWeaponSets','weightedBuiltInWeaponSets','meleeWeapon'),user.get('path','')))
        for row in units._terrain_civilian_sources_for_unit(ident):requests.append(('terrains',row['terrain'],(row['field'],),row['path']))
        for row in units._deployment_civilian_sources_for_unit(ident):
            requests.append(('alienDeployments',row['id'],(row['field'],'terrains','terrain'),row['path']))
        for row in units._deployment_custom_unit_sources_for_unit(ident):requests.append(('alienDeployments',row['id'],('data','reinforcements'),row['path']))
        for row in units._unit_spawn_sources_for_unit(ident):requests.append(('units',row['id'],('spawnUnit',),row['path']))
        for row in units._direct_item_spawn_sources_for_unit(ident,units._spawn_location_chains_for_unit(ident)):
            requests.append(('items',row['id'],('spawnUnit',),row['path']))
            for user in units._spawner_item_units(row['id']):requests.append(('units',user['id'],('builtInWeapons','builtInWeaponSets','weightedBuiltInWeaponSets','meleeWeapon'),user.get('path','')))
    return source_document(session,requests)

def show_units_source(units,source_row,mode='yaml'):
    if not 0<=source_row<len(units._rows):units._clear_detail_pane();return
    session=getattr(units,'_project_session',None)
    if session is None:units._clear_detail_pane();return
    row=units._rows[source_row];ident=str(row.get('type',''));section='units'
    if mode in ('spawnloc','alienraces'):doc=spawn_document(units,ident,mode=='alienraces')
    else:
        if mode=='armor':section='armors';ident=str(row.get('armor') or '')
        doc=definition_document(session,section,ident)
    from collections import Counter
    paths=[p for p,_ in Counter(h[0] for h in doc.hunks.values()).most_common()];colors,legend=units._detail_source_style(paths)
    units._detail_line_hunks={n:SourceHunk(*h) for n,h in doc.hunks.items()}
    units._detail_entry_context={n:owner[:2] for n,owner in doc.owners.items()};units._yaml_source_owners=doc.owners
    units._detail_span_hunks={};units._detail_span_formats={}
    units._activate_yaml_detail_highlighter(key_line_colors={n:colors[h[0]] for n,h in doc.hunks.items() if h[0] in colors},link_lines=set(doc.hunks))
    text=doc.text
    if units._detail_pane.toPlainText()!=text:units._detail_pane.setPlainText(text)
    units._detail_pane.set_selected_id(ident);units._detail_pane.configure_folding('sources' if mode in ('spawnloc','alienraces') else '',('units',ident,mode))
    units._rehighlight_detail();units._set_source_legend(legend)
    source_notice(units._detail_pane,pending_notice(session,section,ident))
