"""Shared advisory game-field checks. Findings never reject or rewrite edits."""
from __future__ import annotations
import math,difflib
ADVISORY_PATCH_VERSION='1.28.0'
STATS=set('tu stamina health bravery reactions firing throwing strength psiStrength psiSkill melee mana'.split())
FORMULA_KEYS=set(['flatOne', 'flatHundred', 'strength', 'psi', 'psiSkill', 'psiStrength', 'throwing', 'bravery', 'firing', 'health', 'mana', 'tu', 'reactions', 'stamina', 'melee', 'strengthMelee', 'strengthThrowing', 'firingReactions', 'strengthScaled', 'psiScaled', 'psiSkillScaled', 'psiStrengthScaled', 'throwingScaled', 'braveryScaled', 'firingScaled', 'healthScaled', 'manaScaled', 'tuScaled', 'reactionsScaled', 'staminaScaled', 'meleeScaled', 'strengthMeleeScaled', 'strengthThrowingScaled', 'firingReactionsScaled', 'rank', 'rankUnified', 'fatalWounds', 'healthCurrent', 'manaCurrent', 'tuCurrent', 'energyCurrent', 'moraleCurrent', 'stunCurrent', 'healthNormalized', 'manaNormalized', 'tuNormalized', 'energyNormalized', 'moraleNormalized', 'stunNormalized', 'energyRegen'])
FORMULA_FIELDS=set('damageBonus meleeBonus accuracyMultiplier meleeMultiplier throwMultiplier closeQuartersMultiplier psiStrengthMultiplier psiSkillMultiplier psiAttackBonus psiDefenseBonus'.split())
DYNAMIC=set('tags scripts requires requiresBuy requiresBuyCountry requiresBuyBaseFunc dependencies unlocks disables reenables getOneFree requiresBaseFunc producedItems requiredItems randomProducedItems skills spawnedSoldier randomTransformationBonuses'.split())

def parse_edit(text,typ=str):
    if not isinstance(text,str):return text
    if typ is str:return text.strip()
    if not text.strip():return ''
    from ..io.domain_text import parser,plain
    from ruamel.yaml.error import YAMLError
    try:
        value=parser().load(text)
        if isinstance(value,str) and value=='':
            from ruamel.yaml.scalarstring import DoubleQuotedScalarString
            return DoubleQuotedScalarString('')
        return plain(value)
    except (YAMLError,RecursionError) as exc:raise ValueError(str(getattr(exc,'problem',None) or exc)) from exc

def warnings(section,field,value,session=None,expected=None,ident=None):
    from .engine_defaults import FIELDS
    from .domain_project import MISSING
    if value is MISSING or field.startswith('_'):return ()
    root,*parts=field.split('.');specs=FIELDS.get(section,{})
    result=[];spec=specs.get(root)
    def problem(path,key,allowed):
        matches=[name for name in allowed if str(name).casefold()==str(key).casefold()]
        if not matches:matches=difflib.get_close_matches(str(key),list(allowed),n=1,cutoff=.8)
        result.append(path+': unrecognized key '+repr(key)+('. Expected '+matches[0]+'.' if matches else '.'))
    if spec is None and root not in DYNAMIC and root not in ('type','name','id','refNode'):
        problem(field,root,specs)
    if root in ('stats','minStats','maxStats','statCaps','trainingStatCaps'):
        if parts:
            if parts[0] not in STATS:problem(field,parts[0],STATS)
            expected=int
        elif isinstance(value,dict):
            for key,item in value.items():
                if key not in STATS:problem(root,key,STATS)
                if not isinstance(item,int) or isinstance(item,bool):result.append(root+'.'+str(key)+': expected an integer.')
            expected=dict
        else:expected=dict
    elif root in FORMULA_FIELDS:
        if isinstance(value,dict):
            for key,item in value.items():
                if key not in FORMULA_KEYS:problem(root,key,FORMULA_KEYS)
                nums=item if isinstance(item,list) else [item]
                if any(not isinstance(n,(int,float)) or isinstance(n,bool) or not math.isfinite(n) for n in nums):result.append(root+'.'+str(key)+': expected numeric formula coefficients.')
        elif not isinstance(value,str):result.append(root+': expected a formula mapping or script text.')
    elif root.startswith(('cost','flat')) and root[4:] in ('Aimed','Snap','Auto','Melee','Use','Throw','Prime','Unprime','MindControl','Panic') and isinstance(value,dict):
        for key in value:
            if key not in ('time','energy','morale','health','stun','mana'):problem(root,key,('time','energy','morale','health','stun','mana'))
    if expected is None and spec and not parts:
        cpp=spec.get('cpp_type','');default=spec.get('value',MISSING)
        if isinstance(default,bool):expected=bool
        elif isinstance(default,int):expected=int
        elif isinstance(default,float):expected=float
        elif isinstance(default,list):expected=list
        elif isinstance(default,dict):expected=dict
        elif isinstance(default,str):expected=str
        elif cpp=='bool':expected=bool
        elif cpp in ('int','Uint8','unsigned int','size_t'):expected=int
        elif cpp in ('float','double'):expected=float
    if expected is not None:
        valid=isinstance(value,(int,float)) and not isinstance(value,bool) if expected is float else type(value) is expected if expected in (int,bool) else isinstance(value,expected)
        if not valid:result.append(field+': expected '+{int:'an integer',float:'a number',bool:'true or false',str:'text',dict:'a mapping',list:'a list'}.get(expected,expected.__name__)+'.')
    if isinstance(value,float) and not math.isfinite(value):result.append(field+': non-finite number.')
    if section=='manufacture':
        from .manufacture_rules import validate_field
        try:validate_field(field,value)
        except (ValueError,TypeError) as exc:result.append(str(exc))
    if section=='research':
        from .research_rules import validate
        from copy import deepcopy
        from .domain_project import put
        candidate=deepcopy(session.effective(section,ident)[0]) if session is not None and ident else {}
        put(candidate,field,value)
        result.extend(validate(candidate))
    if section=='alienRaces' and root in ('members','membersRandom') and isinstance(value,list):
        groups=value if root=='membersRandom' else [value]
        if any(not isinstance(g,list) or any(not isinstance(i,str) or not i for i in g) for g in groups):result.append(root+': expected unit IDs in the member slots.')
    if session is not None:
        try:
            missing=session.unresolved(root,value)
            if missing:result.append(field+': unresolved references: '+', '.join(missing))
        except (TypeError,ValueError,AttributeError):pass
    return tuple(dict.fromkeys(result))

def text(section,field,value,session=None,expected=None,ident=None):
    messages=warnings(section,field,value,session,expected,ident)
    return '\n'.join('Warning: '+m for m in messages)
