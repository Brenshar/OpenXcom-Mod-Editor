"""Original-source presentation for Alien Races Missions and Research views."""
from ..model.race_missions import race_missions
from .raw_source import source_document
from .provenance_legend import SourceHunk

RACE_MISSIONS_UI_PATCH_VERSION='1.17.2_composite_yaml'

def document(session,ident,mode):
    service=race_missions(session);service.sync();key=(ident,mode)
    if key in service.documents:
        service.documents.move_to_end(key);return service.documents[key]
    owners=service.owners(ident) if ident else ()
    research=service.research(ident) if ident and mode=='Research' else ()
    if mode=='Research':
        # Keep the complete original owner block, including its mission/race
        # selection fields. This preserves the evidence connecting each gate.
        requests=[(s,i,None,'') for s,i,_,_ in research]
        requests.extend(('research',topic,None,'') for _,_,_,topic in research)
    else:requests=[(s,i,None,'') for s,i in owners]
    doc=source_document(session,requests)
    targets={}
    for n,(section,owner,field) in doc.owners.items():
        values=[(section,owner,field)]
        for s,i,f,topic in research:
            if (s,i)==(section,owner) and (field==f or field.startswith(f+'.')):values.append(('research',topic,''))
        targets[n]=tuple(dict.fromkeys(values))
    result=doc.text,{n:SourceHunk(*h) for n,h in doc.hunks.items()},targets,doc.owners
    service.documents[key]=result
    while len(service.documents)>16 or sum(len(d[0]) for d in service.documents.values())>2*1024*1024:
        service.documents.popitem(last=False)
    return result

def notice(session,ident,mode):
    service=race_missions(session)
    owners=service.owners(ident) if ident else ()
    if not ident:return 'Select an alien race.'
    if mode=='Research':
        count=len(service.research(ident))
        message=f'{count} mission research connection(s). Original condition/reward owners and research definitions follow.' if count else 'No explicit mission research connections found in loaded sources.'
    else:
        message=f'{len(owners)} mission/script/deployment source reference(s). Possible campaign routes; weights, months and conditions apply.' if owners else 'No explicit campaign mission references found in loaded sources.'
    message+=' This traces loaded rules, not a running campaign. Geography, strategy selection and runtime scripts may affect appearances.'
    if service.rules and service.rules.errors:message+=f' {len(service.rules.errors)} invalid inherited definition(s) could not be resolved; check their source.'
    if session.changes:message+=' Unsaved edits remain in the datasheet; loaded source is shown.'
    return message
