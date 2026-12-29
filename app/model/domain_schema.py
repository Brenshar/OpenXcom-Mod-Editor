"""v1.3.1: compact section-specific column presets; unknown fields remain available.

Audited against MeridianOXC/OpenXcom oxce-plus Mod/{RuleItem,RuleSoldier,
AlienRace,Armor}.cpp. No engine defaults are materialized by these presets.
"""
from collections import OrderedDict
import re
from .schema import Column, W_STR, W_INT, UNIT_COLUMNS

DOMAIN_SCHEMA_PATCH_VERSION = '1.20.0_tags_manufacturing'
# Units still use their existing editor/history, but participate in the shared
# source/dependency registry so selected reloads follow one authoritative index.
IDENTITY = {'units':'type','items':'type','soldiers':'type','alienRaces':'id','armors':'type','research':'name','manufacture':'name','facilities':'type','crafts':'type','ufopaedia':'id','soldierTransformation':'name','events':'name','alienDeployments':'type','eventScripts':'type','missionScripts':'type','arcScripts':'type','weaponSets':'type','alienMissions':'type'}
TITLES = {'units':'Units','items':'Items','soldiers':'Soldiers','alienRaces':'Alien Races','armors':'Armors','research':'Research','manufacture':'Manufacturing'}
STATS = 'tu stamina health bravery reactions firing throwing strength psiStrength psiSkill melee mana'.split()
GROUPS = {
 'manufacture': OrderedDict([
  ('Identity','name category listOrder'),('Requirements','requires requiresBaseFunc requiredItems requiredCrafts'),
  ('Production','space time cost points refund constructionSpeed'),
  ('Outputs','producedItems randomProducedItems transferTimes'),
  ('Personnel','spawnedPersonType spawnedPersonName spawnedSoldier'),
 ]),
 'research': OrderedDict([
  ('Identity','name lookup listOrder'),('Project','cost points needItem neededItem destroyItem returnsItem requiresBaseFunc'),
  ('Prerequisites','dependencies requires'),('Results','unlocks disables reenables getOneFree getOneFreeProtected sequentialGetOneFree'),
  ('Advanced','repeatable spawnedItem spawnedItemCount spawnedItemList spawnedEvent events increaseCounter decreaseCounter unlockFinalMission cutscene'),
 ]),
 'items': OrderedDict([
  ('Identity','type name battleType categories'),
  ('Economy','costBuy costSell transferTime monthlyBuyLimit requires size'),
  ('Inventory','weight invWidth invHeight clipSize compatibleAmmo fixedWeapon twoHanded'),
  ('Combat','power damageType accuracyAuto accuracySnap accuracyAimed tuAuto tuSnap tuAimed autoShots accuracyMelee tuMelee'),
  ('Modes','confAuto confSnap confAimed confMelee damageAlter meleeAlter'),
  ('Visuals and sounds','bigSprite floorSprite handSprite bulletSprite fireSound hitSound hitAnimation'),
 ]),
 'soldiers': OrderedDict([
  ('Identity','type armor group listOrder'),
  ('Starting stats',' '.join(f'{p}.{s}' for p in ('minStats','maxStats') for s in STATS)),
  ('Progression',' '.join(f'{p}.{s}' for p in ('statCaps','trainingStatCaps') for s in STATS)),
  ('Recruitment','costBuy costSalary transferTime monthlyBuyLimit requires requiresBuyBaseFunc requiresBuyCountry'),
  ('Advanced','allowPromotion allowPiloting soldierNames femaleFrequency standHeight kneelHeight floatHeight specialWeapon skills'),
 ]),
 'alienRaces': OrderedDict([
  ('Identity','id listOrder'),('Members','members membersRandom'),
  ('Deployments and missions','baseCustomDeploy baseCustomMission retaliationAggression retaliationMissionWeights'),
 ]),
 'armors': OrderedDict([
  ('Armor Protection','frontArmor sideArmor leftArmorDiff rearArmor underArmor'),
  ('Armor Resistances','damageModifier fearImmune bleedImmune painImmune zombiImmune'),
  ('Armor Stats',' '.join(['size weight movementType']+[f'stats.{s}' for s in STATS])),
  ('Armor Visuals','spriteSheet spriteInv corpseBattle corpseGeo storeItem drawingRoutine deathFrames'),
 ])}
# Engine loaders merge these numeric structures field by field. Other mappings
# are exposed as complete structured values; do not invent a universal map merge.
MERGED_MAPS = {'stats','minStats','maxStats','statCaps','trainingStatCaps','dogfightExperience','ai','moveCost'}
BOOL_FIELDS = set('needItem destroyItem returnsItem sequentialGetOneFree repeatable unlockFinalMission'.split()) | set('fixedWeapon twoHanded allowPromotion allowPiloting fearImmune bleedImmune painImmune zombiImmune'.split())
TEXT_FIELDS = set('lookup neededItem spawnedItem spawnedEvent cutscene'.split()) | set('type id name armor spriteSheet spriteInv corpseGeo storeItem baseCustomDeploy baseCustomMission specialWeapon'.split())
COMPLEX_FIELDS = set('dependencies unlocks disables reenables getOneFree getOneFreeProtected requiresBaseFunc spawnedItemList events increaseCounter decreaseCounter'.split()) | set('categories requires requiresBuyBaseFunc requiresBuyCountry compatibleAmmo confAuto confSnap confAimed confMelee damageAlter powerBonus accuracyMultiplier soldierNames skills members membersRandom retaliationMissionWeights damageModifier corpseBattle requiredItems requiredCrafts producedItems randomProducedItems transferTimes spawnedSoldier'.split())
BOOL_FIELDS.add('refund')
TEXT_FIELDS.update(('category','spawnedPersonType','spawnedPersonName'))

def flattened(node):
    out={}
    for key,value in node.items():
        key=str(key)
        if key=='refNode':
            continue
        if key=='tags' and isinstance(value,dict):
            for child,leaf in value.items():out['tags.'+str(child)]=leaf
        elif key in MERGED_MAPS and isinstance(value,dict):
            for child,leaf in value.items(): out[f'{key}.{child}']=leaf
        else: out[key]=value
    return out

def armor_header(key):
    """Short display label only; identity/provenance still use the full field key."""
    names={'frontArmor':'Front','sideArmor':'Side','rearArmor':'Rear',
           'underArmor':'Under','leftArmorDiff':'Left Diff'}
    if key.startswith('tags.'):return key[5:]
    if key in names:return names[key]
    if key.startswith('stats.'):
        col=next((c for c in UNIT_COLUMNS if c.key==key),None)
        if col:return col.title
    return ' / '.join(re.sub(r'(?<=[a-z0-9])(?=[A-Z])',' ',p).title() for p in key.split('.'))

def domain_header(key,fallback):
    """Compact headers; the Columns menu and tooltips retain complete key names."""
    prefixes={'minStats':'Min','maxStats':'Max','statCaps':'Cap','trainingStatCaps':'Tr'}
    root,_,stat=key.partition('.')
    if root in prefixes:
        names={'tu':'TU','stamina':'Stam','health':'HP','bravery':'Brav',
               'reactions':'React','firing':'Fire','throwing':'Throw','strength':'Str',
               'psiStrength':'Psi Str','psiSkill':'Psi Skl','melee':'Melee','mana':'Mana'}
        return f'{prefixes[root]} {names.get(stat,stat)}'
    return {'battleType':'Battle','costBuy':'Buy','costSell':'Sell','costSalary':'Salary',
            'transferTime':'Days','monthlyBuyLimit':'Buy Max','invWidth':'Width',
            'invHeight':'Height','clipSize':'Clip','damageType':'Dmg',
            'accuracyAuto':'Auto %','accuracySnap':'Snap %','accuracyAimed':'Aim %',
            'tuAuto':'Auto TU','tuSnap':'Snap TU','tuAimed':'Aim TU','autoShots':'Shots',
            'accuracyMelee':'Melee %','tuMelee':'Melee TU'}.get(key,fallback)

def columns_for(section, entries):
    values={}
    for node in entries:
        for key,value in flattened(node).items(): values.setdefault(key,value)
    keys=list(dict.fromkeys([k for fields in GROUPS.get(section,{}).values() for k in fields.split()]+list(values)))
    columns=[]
    for key in keys:
        value=values.get(key)
        typ=(bool if key in BOOL_FIELDS or isinstance(value,bool) else
             str if key in TEXT_FIELDS or key in COMPLEX_FIELDS or isinstance(value,(str,list,dict)) else
             float if isinstance(value,float) else int)
        title=' / '.join(re.sub(r'(?<=[a-z0-9])(?=[A-Z])',' ',part).title() for part in key.split('.'))
        title=title.replace('Tu','Time Units').replace('Psi','Psi')
        if key.startswith('tags.'):title=key[5:]
        if key=='type':title='Type'
        if key=='id':title='ID'
        if key=='name':title='Name ID'
        title=domain_header(key,title)
        width=160 if isinstance(value,(list,dict)) or key in COMPLEX_FIELDS else W_STR if typ is str else W_INT
        if key.split('.')[0] in ('minStats','maxStats','statCaps','trainingStatCaps'):width=64
        columns.append(Column(key,title,typ,default_width=width))
    return columns

RACE_MEMBER_NAMES=('Commander','Leader','Engineer','Medic','Navigator','Soldier','Terrorist 1','Terrorist 2')
def race_member_name(number):
    return RACE_MEMBER_NAMES[number] if 0<=number<len(RACE_MEMBER_NAMES) else f'Member {number}'

