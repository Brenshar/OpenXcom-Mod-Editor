"""Source-backed campaign references over the shared loaded rule registry.

This is a static reachability view, not a savegame simulation. Returned owners
are rendered by the existing original-source renderer, never serialized here.
"""
from collections import OrderedDict,defaultdict
from .domain_project import RulesProject

RACE_MISSIONS_PATCH_VERSION='1.17.2_composite_yaml'
RESEARCH_FIELDS={
    'missionScripts':('researchTriggers',),
    'alienMissions':('interruptResearch',),
    'alienDeployments':('unlockedResearch','unlockedResearchOnFailure','unlockedResearchOnDespawn','baseSelfDestructCode'),
}

class LoadedRules:
    """Read the same registry without mixing unsaved edits into source views."""
    effective=RulesProject.effective
    _expanded=RulesProject._expanded
    def __init__(self,session):
        self.records=session.records;self._path_rank=session._path_rank
        self.changes={};self._cache={}
    def _mutated(self,record):return record.node
    def node(self,section,ident):
        try:return self.effective(section,ident)[0]
        except (ValueError,TypeError,RecursionError) as exc:
            self.errors[(section,ident)]=str(exc);return {}

def positive(value):return isinstance(value,(int,float)) and not isinstance(value,bool) and value>0

def deployment_races(node):
    random=node.get('randomRace')
    if isinstance(random,list) and random:return {r for r in random if isinstance(r,str)}
    race=node.get('race')
    return {race} if isinstance(race,str) and race else set()

def permits(node,race):
    forced=deployment_races(node)
    return not forced or '' in forced or race in forced

def tables(value):
    if isinstance(value,dict):return sorted((int(m),v) for m,v in value.items() if isinstance(v,dict))
    return value if isinstance(value,list) else []

def choices(value,month):
    for start,options in reversed(tables(value)):
        if start<=month:return {str(k) for k,v in options.items() if positive(v)}
    return set()

def points(*values):
    return {0}|{month for value in values for month,_ in tables(value)}

class RaceMissions:
    def __init__(self,session):
        self.session=session;self.stamp=None;self.by_race={};self.rules=None;self.cache=OrderedDict()
        self.documents=OrderedDict();self.research_cache={}

    def sync(self):
        stamp=(id(self.session.records),id(self.session.files),self.session._stamp)
        if stamp==self.stamp:return
        self.stamp=stamp;self.rules=LoadedRules(self.session);self.rules.errors={};self.cache.clear()
        self.documents.clear();self.research_cache.clear()
        self.by_race=defaultdict(OrderedDict)
        missions={i:self.rules.node(s,i) for s,i in self.session.records if s=='alienMissions'}
        def add(race,*owners):
            if not race:return
            for owner in owners:self.by_race[race][owner]=None
        # Mission-owned racial distributions remain useful even without a
        # script: bases, retaliation and strategy can generate them directly.
        for ident,node in missions.items():
            for month in points(node.get('raceWeights')):
                for race in choices(node.get('raceWeights'),month):add(race,('alienMissions',ident))
        for section,ident in self.session.records:
            if section=='missionScripts':
                node=self.rules.node(section,ident)
                if node.get('executionOdds',100)==0 or node.get('maxRuns',-1)==0:continue
                first=max(0,int(node.get('firstMonth',0)));last=int(node.get('lastMonth',-1))
                if last>=0 and last<first:continue
                sw=node.get('raceWeights');mw=node.get('missionWeights')
                candidates=set().union(*(choices(mw,m) for m in points(mw))) if tables(mw) else set(missions)
                for mission in sorted(candidates):
                    mn=missions.get(mission,{})
                    samples=points(sw,mw,mn.get('raceWeights'))|{first}
                    for month in sorted(samples):
                        if month<first or (last>=0 and month>last):continue
                        if tables(mw) and mission not in choices(mw,month):continue
                        rw=sw if tables(sw) else mn.get('raceWeights')
                        for race in choices(rw,month):add(race,(section,ident),('alienMissions',mission))
            elif section=='alienDeployments':
                node=self.rules.node(section,ident)
                for race in deployment_races(node):add(race,(section,ident))
        # Race-defined retaliation and custom base missions are explicit routes.
        for section,ident in self.session.records:
            if section!='alienRaces':continue
            node=self.rules.node(section,ident)
            for field in ('baseCustomDeploy','baseCustomMission'):
                target=node.get(field)
                if isinstance(target,str) and target:add(ident,('alienRaces',ident),('alienDeployments',target))
            for month in points(node.get('retaliationMissionWeights')):
                for target in choices(node.get('retaliationMissionWeights'),month):add(ident,('alienRaces',ident),('alienMissions',target))
        # A forced deployment race can appear even when the strategic mission
        # selects a different race. Trace its explicit parent mission and scripts.
        forced=defaultdict(set)
        for section,ident in self.session.records:
            if section!='alienDeployments':continue
            node=self.rules.node(section,ident)
            forced[ident].update(deployment_races(node)-{''})
        # Staged missions can introduce a new forced race in a later stage.
        # A bounded fixed point propagates that possibility back to the entry
        # deployment, including cyclic stage definitions without recursion.
        stages={i:self.rules.node(s,i).get('nextStage') for s,i in self.session.records if s=='alienDeployments'}
        for _ in range(len(stages)):
            changed=False
            for parent,child in stages.items():
                extra=forced.get(child,set())-forced[parent]
                if extra:forced[parent].update(extra);changed=True
            if not changed:break
        for mission,node in missions.items():
            deployments={node.get('siteType'),node.get('operationBaseType')}
            deployments.update(w.get('ufo') for w in node.get('waves',[]) or [] if isinstance(w,dict))
            races=set().union(*(forced.get(d,set()) for d in deployments))
            for race in races:add(race,('alienMissions',mission))
            if not races:continue
            for (section,ident) in self.session.records:
                if section!='missionScripts':continue
                script=self.rules.node(section,ident)
                if script.get('executionOdds',100)==0 or script.get('maxRuns',-1)==0:continue
                mw=script.get('missionWeights');first=max(0,int(script.get('firstMonth',0)));last=int(script.get('lastMonth',-1))
                if any(m>=first and (last<0 or m<=last) and (not tables(mw) or mission in choices(mw,m)) for m in points(mw)|{first}):
                    for race in races:add(race,(section,ident))

    def owners(self,race):
        self.sync()
        if race in self.cache:
            self.cache.move_to_end(race);return self.cache[race]
        owners=OrderedDict(self.by_race.get(race,{}));pending=list(owners);seen=set()
        while pending:
            section,ident=pending.pop()
            if (section,ident) in seen:continue
            seen.add((section,ident));node=self.rules.node(section,ident);targets=[]
            if section=='alienMissions':
                for field in ('siteType','operationBaseType'):
                    if node.get(field):targets.append(('alienDeployments',node[field]))
                for wave in node.get('waves',[]) or []:
                    if isinstance(wave,dict) and wave.get('ufo'):
                        targets.append(('alienDeployments',wave['ufo']))
                        targets.append(('alienDeployments',wave['ufo']+'_UNDERWATER'))
                if node.get('objective') in (4,6):targets.append(('alienDeployments','STR_BASE_DEFENSE'))
                if node.get('objective') in (1,2) and not node.get('siteType'):
                    targets.append(('alienDeployments','STR_ALIEN_BASE_ASSAULT'))
            elif section=='alienDeployments':
                # A deployment forcing a different race is still shown as
                # context, but its rewards/stages must not be attributed to us.
                if not permits(node,race):continue
                for field in ('nextStage',):
                    if node.get(field):targets.append(('alienDeployments',node[field]))
                for field in ('genMission','huntMissionWeights'):
                    if field=='genMission':
                        if node.get('genMissionRaceFromAlienBase',True):targets.extend(('alienMissions',k) for k,v in (node.get(field) or {}).items() if positive(v))
                    elif node.get('huntMissionRaceFromAlienBase',True):
                        for month in points(node.get(field)):targets.extend(('alienMissions',k) for k in choices(node.get(field),month))
            for target in targets:
                if target not in owners and target in self.session.records:owners[target]=None;pending.append(target)
        result=tuple(owners);self.cache[race]=result
        while len(self.cache)>64:self.cache.popitem(last=False)
        return result

    def research(self,race):
        owners=self.owners(race);result=OrderedDict()
        if race in self.research_cache:return self.research_cache[race]
        for section,ident in owners:
            node=self.rules.node(section,ident)
            if section=='alienDeployments' and not permits(node,race):continue
            for field in RESEARCH_FIELDS.get(section,()):
                value=node.get(field)
                topics=list(value) if isinstance(value,(dict,list)) else [value] if isinstance(value,str) and value else []
                for topic in topics:
                    if isinstance(topic,str) and topic:result[(section,ident,field,topic)]=None
        result=tuple(result);self.research_cache[race]=result
        if len(self.research_cache)>64:self.research_cache.pop(next(iter(self.research_cache)))
        return result

def race_missions(session):
    service=getattr(session,'_race_missions',None)
    if service is None:service=RaceMissions(session);session._race_missions=service
    return service
