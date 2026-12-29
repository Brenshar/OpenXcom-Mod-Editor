"""Source-compatible YAML values for every collection editor and tooltip."""
import json,re,math
from copy import deepcopy
COLLECTION_TEXT_PATCH_VERSION='1.28.0'
STRING_LIST_FIELDS={'members','builtInWeapons','compatibleAmmo','corpseBattle','soldierNames','requires','dependencies','unlocks','disables','reenables','getOneFree','requiresBaseFunc','spawnedItemList','increaseCounter','decreaseCounter','requiresBuyBaseFunc','requiresBuyCountry','categories','skills'}

def trim_lines(text):return '\n'.join(line.rstrip(' \t\r') for line in str(text).split('\n'))

def same(a,b):
    if type(a) is not type(b):return False
    if isinstance(a,dict):return list(a)==list(b) and all(same(a[k],b[k]) for k in a)
    if isinstance(a,list):return len(a)==len(b) and all(same(x,y) for x,y in zip(a,b))
    return a==b

def atom(value):
    if isinstance(value,str):
        if not value or value!=value.strip() or re.search(r'[\n\r\t=\[\]{}"\\]',value) or value.lower() in ('true','false','null') or re.fullmatch(r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?',value):return json.dumps(value,ensure_ascii=False)
        return value
    if value is None:return 'null'
    if isinstance(value,bool):return 'true' if value else 'false'
    return str(value)

def scalar(text,template=None):
    text=text.strip()
    if text.startswith('"'):
        try:value=json.loads(text)
        except ValueError as exc:raise ValueError('Unfinished or invalid quoted value') from exc
        if not isinstance(value,str):raise ValueError('Expected quoted text')
        return value
    if isinstance(template,str):return text
    if text=='null':return None
    if text in ('true','false'):return text=='true'
    if re.fullmatch(r'[-+]?\d+',text):return int(text)
    if re.fullmatch(r'[-+]?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?|[-+]?\d+[eE][-+]?\d+',text):
        value=float(text)
        if not math.isfinite(value):raise ValueError('Enter a finite number')
        return value
    if isinstance(template,(int,float,bool)) or template is None and not text:raise ValueError('Enter a value')
    return text

def name(text):
    value=scalar(text,'')
    if not isinstance(value,str):raise ValueError('Expected an ID or text value')
    return value

class CollectionText:
    def __init__(self,field,value):
        self.field=field;self.original=deepcopy(value)
        self.mode='sets' if field in ('builtInWeaponSets','membersRandom') else 'weighted' if field=='weightedBuiltInWeaponSets' else 'generic'
        if field=='randomProducedItems':self.mode='outputs'

    @property
    def hint(self):
        return 'YAML value. Mapping entries use key: value; lists use - entries. Indent nested values consistently.'

    def encode(self):
        from ..io.domain_text import dump
        return dump(self.original).rstrip('\n')

    def decode(self,text):
        from ..io.domain_text import parser,plain
        from ruamel.yaml.error import YAMLError
        text=trim_lines(text)
        if not text.strip():return {} if isinstance(self.original,dict) else [] if isinstance(self.original,list) else None
        try:return plain(parser().load(text))
        except (YAMLError,RecursionError) as exc:
            mark=getattr(exc,'problem_mark',None);where=f'Line {mark.line+1}, column {mark.column+1}: ' if mark else ''
            raise ValueError(where+str(getattr(exc,'problem',None) or exc)) from exc

    @staticmethod
    def _pair(text):
        from ..io.domain_text import parser,dump
        try:value=parser().load(text)
        except Exception:return None
        if isinstance(value,dict) and len(value)==1:
            key,item=next(iter(value.items()));return str(key),dump(item).strip()
        return None
