"""Loaded mission composition used by the shared rule registry."""
from copy import deepcopy
from .research_rules import overlay

MISSION_RULES_PATCH_VERSION='1.17.2_composite_yaml'

def effective(session,records,section):
    result={};origins={}
    def apply(node,record,seen):
        if id(node) in seen:raise ValueError('Cyclic mission refNode inheritance')
        seen=seen|{id(node)};parent=node.get('refNode')
        if isinstance(parent,str):
            parent_record=next((r for r in session.records.get((section,parent),()) if r.path==record.path),None)
            if parent_record:apply(session._mutated(parent_record),parent_record,seen)
        elif isinstance(parent,dict):apply(parent,record,seen)
        for field,value in node.items():
            if field=='refNode':continue
            # AlienMission merges choices within each month; MissionScript
            # appends complete monthly tables, searched in reverse load order.
            if field in ('raceWeights','regionWeights','missionWeights') and isinstance(value,dict) and (section=='missionScripts' or field!='missionWeights'):
                if section=='missionScripts':
                    tables=result.setdefault(field,[])
                    tables.extend((int(month),deepcopy(dict(choices))) for month,choices in value.items() if isinstance(choices,dict))
                else:
                    tables=result.setdefault(field,{})
                    for month,choices in value.items():
                        if isinstance(choices,dict):tables.setdefault(int(month),{}).update(deepcopy(dict(choices)))
                    if field=='raceWeights':
                        # WeightedOptions::set deletes zero-weight names;
                        # AlienMission then removes empty monthly tables.
                        for month in list(tables):
                            tables[month]={k:v for k,v in tables[month].items() if isinstance(v,(int,float)) and v>0}
                            if not tables[month]:del tables[month]
            else:result[str(field)]=overlay(result.get(str(field)),value)
            origins[str(field)]=record
    for record in records:apply(session._mutated(record),record,set())
    return result,origins
