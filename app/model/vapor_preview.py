"""Bounded static vapor samples from loaded rules; no file scans or script eval."""
from dataclasses import dataclass
from collections.abc import Mapping
import random,re
from . import cosmetics_index as ci

VAPOR_PREVIEW_PATCH_VERSION='1.28.0'
SCALE=256

@dataclass(frozen=True)
class VaporPlan:
    title: str
    particles: tuple=()
    note: str=''
    error: str=''
    owner: str=''
    palette: tuple=()

def authored(entry,field):
    if entry is None:return False
    node=getattr(entry.node,'raw',entry.node)
    marker=object()
    return ci._value(node,field,marker) is not marker

def collect_tables(index,doc,origin):
    """Called once by the shared index build in engine file order."""
    luts=doc.get('transparencyLUTs')
    if not isinstance(luts,list):return
    colors=[]
    for lut in luts:
        if isinstance(lut,Mapping) and isinstance(lut.get('colors'),list):colors.extend(lut['colors'])
    key=origin.mod_id or origin.mod_name
    index.vapor_tables[key]=(tuple(colors),origin)

def color_table(index,entry,field,raw):
    origin=ci._field_origin(entry,field) or entry.origin
    key=origin.mod_id or origin.mod_name
    number=raw
    if isinstance(raw,Mapping):
        number=raw.get('index');mod=raw.get('mod','current')
        if mod=='master':key=next(iter(index.vapor_tables),'')
        elif mod!='current':key=str(mod)
    if isinstance(number,bool) or not isinstance(number,int):raise ValueError('Invalid vapor color index')
    tables=index.vapor_tables
    if key not in tables:
        matches=[k for k,(_,o) in tables.items() if key in (o.mod_id,o.mod_name)]
        if len(matches)==1:key=matches[0]
    if key not in tables or not 0<=number<len(tables[key][0]):
        raise ValueError('Unresolved transparencyLUTs color '+str(number)+' in '+str(key))
    value=tables[key][0][number]
    if not isinstance(value,(list,tuple)):raise ValueError('Invalid transparency color')
    # Same four opacity levels and additive tint coefficients as Mod.cpp.
    if value and isinstance(value[0],(list,tuple)):
        if len(value)!=4 or any(len(v)!=4 for v in value):raise ValueError('Expected four explicit opacity colors')
        if any(not isinstance(n,int) or isinstance(n,bool) or not 0<=n<=255 for v in value for n in v):raise ValueError('Invalid transparency byte')
        return tuple((v[0],v[1],v[2],(255-v[3])/255) for v in reversed(value)),tables[key][1]
    if len(value) not in (3,4) or any(not isinstance(n,int) or isinstance(n,bool) or not 0<=n<=255 for n in value):raise ValueError('Invalid transparency byte')
    r,g,b=value[:3];opacity=value[3] if len(value)==4 else 2
    result=[]
    for level in range(4):
        op=min(64,(level+1)*opacity)
        result.append((min(255,r*op),min(255,g*op),min(255,b*op),int(255*(1-(op/64)**2))/255))
    return tuple(result),tables[key][1]

def script_assignments(script):
    """Deliberately restricted grammar, validated in full before any use."""
    if script is None:return None
    if not isinstance(script,str):raise ValueError('Unsupported vapor script structure')
    code='\n'.join(line.split('#',1)[0] for line in script.splitlines())
    if code.strip() and not code.rstrip().endswith(';'):raise ValueError('Vapor script has an unfinished statement')
    changes={};returned=False
    for statement in code.split(';'):
        statement=statement.strip()
        if not statement:continue
        if returned:raise ValueError('Unsupported instructions after return')
        if statement=='return':returned=True;continue
        match=re.fullmatch(r'set\s+(vapor_color|subvoxel_drift|particle_density|particle_lifetime)\s+(-?\d+)',statement)
        if not match:raise ValueError('Unsupported vapor script instruction: '+statement[:90])
        key,value=match[1],int(match[2])
        if key!='vapor_color' and not 0<=value<=255:raise ValueError(key+' must be in 0..255 for this preview')
        if key=='particle_lifetime' and value==0:raise ValueError('Zero lifetime wraps in engine; not supported by this preview')
        # Script color values are absolute engine offsets. Local remapping would
        # silently select another mod's color, so do not guess these offsets.
        if key=='vapor_color' and value>=0:raise ValueError('Absolute script vapor_color requires engine mod offsets; unsupported')
        changes[key]=value
    return changes

def _script(entry,hook):
    node=getattr(entry.node,'raw',entry.node) if entry else None;seen=set()
    while isinstance(node,Mapping) and id(node) not in seen:
        seen.add(id(node));scripts=node.get('scripts',{})
        if isinstance(scripts,Mapping) and hook in scripts:return scripts[hook]
        node=ci._resolved_refnode_mapping(node)
    return None

def vapor_plan(index,weapon_id,ammo_id=None,depth=0):
    weapon=index.items.get(weapon_id)
    if weapon is None:return None
    ammo=index.items.get(ammo_id) if ammo_id else weapon
    if ammo is None:return VaporPlan('Vapor',error='Ammunition definition not loaded: '+str(ammo_id))
    suffix='Surface' if depth==0 else 'Underwater'
    keys=('vaporColor'+('Surface' if depth==0 else ''),'vaporDensity'+('Surface' if depth==0 else ''),'vaporProbability'+('Surface' if depth==0 else ''))
    # Projectile.cpp uses separate legacy fallback sentinels for these fields.
    values=[];owners=[]
    for field,default,sentinel in zip(keys,(-1,0,15),(-1,-1,5)):
        value=ci._value(ammo.node,field,default);owner=ammo
        if value==sentinel:value=ci._value(weapon.node,field,default);owner=weapon
        values.append(value);owners.append(owner)
    color,density,probability=values
    if color==-1:return None
    title='Vapor '+suffix.lower()
    try:
        if not isinstance(density,int) or isinstance(density,bool) or not 0<=density<=256:raise ValueError('Vapor density outside supported range 0..256')
        if not isinstance(probability,int) or isinstance(probability,bool) or not 0<=probability<=100:raise ValueError('Vapor probability must be in 0..100')
        if density==0 or probability==0:return None
        levels,origin=color_table(index,owners[0],keys[0],color)
        ammo_script=script_assignments(_script(ammo,'vaporParticleAmmo'))
        weapon_script=script_assignments(_script(weapon,'vaporParticleWeapon'))
        rng=random.Random(260);particles=[]
        # Snapshot of a sample path: eight voxel steps per animation tick.
        for step in range(96):
            if rng.randrange(100)>=probability:continue
            age=(95-step)//8
            for n in range(density):
                particle_density=rng.randint(48,224)
                state={'particle_lifetime':rng.randint(32,44),'subvoxel_drift':128,'particle_density':particle_density,'vapor_color':0}
                x=y=z=velocity_z=0
                if ammo_script is None:
                    x,y,z=(rng.randint(-384,384) for _ in range(3));velocity_z=320-particle_density
                else:state.update(ammo_script)
                if weapon_script is not None:state.update(weapon_script)
                lifetime=state['particle_lifetime']-age
                if lifetime<=0 or state['vapor_color']<0:continue
                drift=state['subvoxel_drift']
                for tick in range(age):
                    x+=rng.randint(-drift,drift);y+=rng.randint(-drift,drift);z+=velocity_z+rng.randint(-drift,drift)
                px=12+step*1.6+(x-y)/SCALE
                py=32+(x+y)/SCALE/2-z/SCALE
                d=state['particle_density'];size=3 if d<100 else 2 if d<125 else 1 if d<150 else 0
                particles.append((round(px),round(py),size,levels[min((lifetime+7)//10,3)]))
        applied=[]
        if ammo_script is not None:applied.append('ammo script')
        if weapon_script is not None:applied.append('weapon script')
        note=f'Color {color} · {density} particles/step · {probability}% · '+(', '.join(applied) if applied else 'engine particle behavior')
        note+='\nStatic sample; terrain occlusion is not simulated. Loaded original-game palette is used when available.'
        note+='\nColor source: '+ci.Path(origin.path).name
        return VaporPlan(title,tuple(particles),note,owner=ammo.id)
    except (ValueError,TypeError,OverflowError) as exc:
        return VaporPlan(title,error=str(exc),owner=ammo.id)
