"""Shared cross-tab definition targets from already loaded models."""
DEFINITION_NAVIGATION_PATCH_VERSION='1.21.0'
def add_definition_action(menu,window,section,ident,name=''):
    labels={'units':'unit','items':'item','alienRaces':'alien race','soldiers':'soldier','armors':'armor'}
    view=getattr(window,'domain_views',{}).get(section)
    exists=ident in window.project.known_ids(section)
    action=menu.addAction(f"Go to {labels.get(section,section)}: {name or ident} ({ident})")
    action.setEnabled(exists)
    if not exists:action.setToolTip('This definition is not present in the loaded project.')
    action.triggered.connect(lambda _=False:window.navigate_rule(section,ident))
    return action
