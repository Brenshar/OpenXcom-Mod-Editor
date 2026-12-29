"""Original-game images/sounds, prepared once per source revision, never saved to mods.

Format reference: OpenXcom Engine Surface/SurfaceSet/Palette/CatFile/SoundSet.
Only panel assets are prepared; music, maps and engine scripts are outside this loader.
"""
from pathlib import Path
import hashlib, io, json, math, os, struct, tempfile, time, wave
from PySide6.QtGui import QImage, QPainter, qRgba
from PySide6.QtCore import Qt

NATIVE_ASSETS_PATCH_VERSION='1.28.0'
# The native decoder is unchanged; retain reusable caches from earlier releases.
NATIVE_ASSETS_CODEC_VERSION='1.13.0_research_and_relationships'
MAX_PIXELS=16*1024*1024
ACTIVE=None
DIMENSIONS={'BIGOBS.PCK':(32,48),'BASEBITS.PCK':(32,40),'INTICON.PCK':(32,40),
    'X1.PCK':(128,64),'SPICONS.DAT':(32,24),'MEDIBITS.DAT':(52,58),
    'DETBLOB.DAT':(16,16),'SCANG.DAT':(4,4),'INTERWIN.DAT':(160,600),
    'TEXTURE.DAT':(32,32)}
TFTD_SOUNDS=[{'type':'GEO.CAT','file':'SAMPLE.CAT','sounds':[120,98,27,28,31,37,14,15,33,97,37,18,13,14,15,24]},
    {'type':'BATTLE.CAT','file':'SAMPLE.CAT','soundRanges':[[49,96],[99,117]],'sounds':[122]},
    {'type':'BATTLE2.CAT','file':'SAMPLE.CAT','soundRanges':[[0,47],[99,117]],'sounds':[48]}]

def _need(data, pos, size):
    if pos<0 or size<0 or pos+size>len(data):raise ValueError('Truncated native asset')
    return data[pos:pos+size]

def decode_pck(data, tab, width, height):
    """Decode sequential frames (both original TAB widths); reject overflow/truncation."""
    if tab:
        first=struct.unpack('<I',tab[:4])[0] if len(tab)>=4 else 1
        step=4 if first==0 else 2
        if len(tab)%step:raise ValueError('Invalid TAB size')
        count=len(tab)//step
    else:count=1
    if not 0<count<=8192 or count*width*height>MAX_PIXELS:raise ValueError('Native sprite bank exceeds pixel limit')
    frames=[];pos=0;size=width*height
    for _ in range(count):
        initial=_need(data,pos,1)[0];pos+=1;frame=bytearray(size)
        if initial==255:
            frames.append(bytes(frame));continue
        cursor=initial*width
        if cursor>size:raise ValueError('PCK initial row exceeds frame')
        while True:
            value=_need(data,pos,1)[0];pos+=1
            if value==255:break
            if value==254:
                cursor+=_need(data,pos,1)[0];pos+=1
            else:
                if cursor>=size:raise ValueError('PCK pixel exceeds frame')
                frame[cursor]=value;cursor+=1
            # A final transparent skip may pass the frame boundary; actual pixel writes remain bounded.
        frames.append(bytes(frame))
    return frames

def decode_spk(data, width, height):
    result=bytearray(width*height);pos=cursor=0
    while pos<len(data):
        flag=struct.unpack('<H',_need(data,pos,2))[0];pos+=2
        if flag==65533:break
        if flag not in (65534,65535):raise ValueError('Invalid SPK flag')
        count=struct.unpack('<H',_need(data,pos,2))[0]*2;pos+=2
        if cursor+count>len(result):raise ValueError('SPK run exceeds image')
        if flag==65534:result[cursor:cursor+count]=_need(data,pos,count);pos+=count
        cursor+=count
    return bytes(result)

def decode_bdy(data,width,height):
    result=bytearray(width*height);pos=cursor=0
    while pos<len(data):
        value=data[pos];pos+=1;count=257-value if value>=129 else value+1
        # The original decoder clips each run at the current scanline.
        take=min(count,width-cursor%width)
        if cursor+take>len(result):raise ValueError('BDY run exceeds image')
        if value>=129:
            result[cursor:cursor+take]=_need(data,pos,1)*take;pos+=1
        else:
            result[cursor:cursor+take]=_need(data,pos,count)[:take];pos+=count
        cursor+=take
    return bytes(result)

def cat_samples(data, *, tftd=False, dos=False):
    first=struct.unpack('<I',_need(data,0,4))[0]
    if first%8 or first<8 or first>len(data):raise ValueError('Invalid CAT directory')
    result=[]
    for offset in range(0,first,8):
        start,size=struct.unpack('<II',_need(data,offset,8))
        if start<first:raise ValueError('CAT entry overlaps directory')
        namesize=_need(data,start,1)[0]
        if namesize<=56:start+=namesize+1
        sample=_need(data,start,size)
        if not sample:result.append(None);continue
        if sample.startswith(b'RIFF') and sample[8:12]==b'WAVE':
            with wave.open(io.BytesIO(sample),'rb') as wav:
                if wav.getnframes()==0:result.append(None);continue
            result.append(sample);continue
        if not (tftd or dos):result.append(None);continue
        if len(sample)<=6:result.append(None);continue
        pcm=sample[5:-1]
        pcm=bytes((v+128)&255 for v in pcm) if tftd else bytes((v*4)&255 for v in pcm)
        buf=io.BytesIO()
        with wave.open(buf,'wb') as wav:
            wav.setnchannels(1);wav.setsampwidth(1);wav.setframerate(11025 if tftd else 8000);wav.writeframes(pcm)
        result.append(buf.getvalue())
    return result

def _atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.asset-')
    try:
        with os.fdopen(fd,'wb') as f:f.write(data)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def _signature(path):
    st=path.stat();return (str(path.resolve()),st.st_size,st.st_mtime_ns)

def validate_root(root):
    root=Path(root)
    paths={p.relative_to(root).as_posix().upper():p for folder in root.iterdir() if folder.is_dir()
           and folder.name.upper() in ('GEODATA','GEOGRAPH','UFOGRAPH','UNITS','SOUND') for p in folder.iterdir() if p.is_file()}
    if 'GEODATA/PALETTES.DAT' not in paths or not any(k.endswith('BIGOBS.PCK') for k in paths):
        raise ValueError('Choose the game data folder containing GEODATA/PALETTES.DAT and UNITS/BIGOBS.PCK.')
    return paths

class AssetStore:
    def __init__(self,root,cache,game='xcom1'):
        self.root=Path(root);self.cache=Path(cache);self.game=game
        self.images={};self.sounds={};self.paths={};self.errors=[];self.reused=0;self.created=0;self.battle_palette=()

    def _palette(self,paths,battle):
        pal=paths['GEODATA/PALETTES.DAT'];raw=pal.read_bytes();offset=(1 if self.game=='xcom2' else 4 if battle else 3)*774
        values=_need(raw,offset,768);colors=[qRgba(*(min(255,v*4) for v in values[i:i+3]),0 if i==0 else 255) for i in range(0,768,3)]
        signature=[_signature(pal),battle]
        if battle:
            # TFTD supplies its actual underwater palette in d0.lbm's CMAP chunk.
            lbm=paths.get('UFOGRAPH/D0.LBM')
            if lbm:
                data=lbm.read_bytes();pos=12
                while pos+8<=len(data):
                    tag=data[pos:pos+4];size=struct.unpack('>I',data[pos+4:pos+8])[0];pos+=8
                    if tag==b'CMAP':
                        vals=_need(data,pos,768);colors=[qRgba(*vals[i:i+3],0 if i==0 else 255) for i in range(0,768,3)];colors[255]=qRgba(0,5,4,255);break
                    pos+=size+(size%2)
                signature.append(_signature(lbm))
            else:
                gradient=[(140,152,148),(132,136,140),(116,124,132),(108,116,124),(92,104,108),(84,92,100),(76,80,92),(56,68,84),(48,56,68),(40,48,56),(32,36,48),(24,28,32),(16,20,24),(8,12,16),(3,4,8),(3,3,6)]
                colors[240:]=[qRgba(*rgb,255) for rgb in gradient]
        return colors,signature

    def _image(self,path,paths,battle=True,dimensions=None):
        suffix=path.suffix.upper();name=path.name.upper();width,height=dimensions or DIMENSIONS.get(name,(32,40) if suffix=='.PCK' else (320,200))
        colors,pal_sig=self._palette(paths,battle)
        if battle and not self.battle_palette:
            self.battle_palette=tuple(((c>>16)&255,(c>>8)&255,c&255) for c in colors)
        tab=next((p for p in path.parent.iterdir() if p.name.upper()==path.stem.upper()+'.TAB'),None) if suffix=='.PCK' else None
        sig=[NATIVE_ASSETS_CODEC_VERSION,_signature(path),pal_sig,(width,height),_signature(tab) if tab else None]
        token=hashlib.sha256(repr(sig).encode()).hexdigest();out=self.cache/(token+'.png');meta=self.cache/(token+'.json')
        if out.is_file() and meta.is_file():
            info=json.loads(meta.read_text());self.reused+=1
        else:
            data=path.read_bytes()
            if len(data)>64*1024*1024:raise ValueError('Native asset exceeds file-size limit')
            if suffix=='.PCK' and (tab or name.startswith('BIGOB_')):
                if name.startswith('BIGOB_'):width,height=32,48
                frames=decode_pck(data,tab.read_bytes() if tab else b'',width,height)
            elif suffix in ('.SPK','.PCK') or name=='TAC01.SCR':width,height=dimensions or (320,200);frames=[decode_spk(data,width,height)]
            elif suffix=='.BDY':frames=[decode_bdy(data,width,height)]
            else:
                size=width*height
                if not data or len(data)%size:raise ValueError('Unexpected raw image dimensions')
                frames=[data[i:i+size] for i in range(0,len(data),size)]
            columns=min(8,len(frames));rows=math.ceil(len(frames)/columns)
            if columns*width*rows*height>MAX_PIXELS:raise ValueError('Native atlas exceeds pixel limit')
            atlas=QImage(columns*width,rows*height,QImage.Format_ARGB32);atlas.fill(Qt.transparent)
            painter=QPainter(atlas)
            for n,pixels in enumerate(frames):
                image=QImage(pixels,width,height,width,QImage.Format_Indexed8).copy();image.setColorTable(colors)
                painter.drawImage((n%columns)*width,(n//columns)*height,image)
            painter.end()
            # PNG output is atomic, just like the metadata and extracted sounds.
            from PySide6.QtCore import QBuffer,QByteArray,QIODevice
            array=QByteArray();buffer=QBuffer(array);buffer.open(QIODevice.WriteOnly)
            if not atlas.save(buffer,'PNG'):raise ValueError('Could not write native image cache')
            _atomic(out,bytes(array))
            info={'path':str(out),'width':atlas.width(),'height':atlas.height(),'subX':width,'subY':height,'count':len(frames),'source':str(path)}
            _atomic(meta,json.dumps(info).encode());self.created+=1
        self.paths[str(path.resolve()).casefold()]=str(out)
        # Path-only consumers (2x2 corpses and gib cards) need a single indexed
        # frame rather than the entire bank. Prepare these small banks here,
        # outside normal navigation, while unit spritesheets retain their atlas.
        if name in ('BIGOBS.PCK','FLOOROB.PCK','HANDOB.PCK'):
            frame_paths=[str(self.cache/f'{token}-frame-{n}.png') for n in range(info['count'])]
            if not all(Path(p).is_file() for p in frame_paths):
                atlas=QImage(str(out));columns=info['width']//info['subX']
                if atlas.isNull():raise ValueError('Invalid native image cache')
                for n,dest in enumerate(frame_paths):
                    image=atlas.copy((n%columns)*info['subX'],(n//columns)*info['subY'],info['subX'],info['subY'])
                    from PySide6.QtCore import QBuffer,QByteArray,QIODevice
                    array=QByteArray();buffer=QBuffer(array);buffer.open(QIODevice.WriteOnly)
                    if not image.save(buffer,'PNG'):raise ValueError('Could not cache indexed frame')
                    _atomic(Path(dest),bytes(array))
            info=dict(info,frames=frame_paths)
        register_label(str(out),str(path),name, self.game if self.root in path.parents else '')
        for n,cached in enumerate(info.get('frames',())):register_label(cached,str(path),f'{name} [{n}]',self.game if self.root in path.parents else '')
        return info

    def prepare(self,mod_roots=(),sound_defs=(),progress=None,image_defs=()):
        mod_roots=tuple(mod_roots)
        start=time.perf_counter();paths=validate_root(self.root)
        self._standard_projectiles(mod_roots)
        image_files=[(p,key.startswith(('UNITS/','UFOGRAPH/'))) for key,p in paths.items()
            if p.suffix.upper() in ('.PCK','.SPK','.SCR','.BDY') and key.startswith(('UNITS/','UFOGRAPH/','GEOGRAPH/'))]
        image_files += [(paths[key],True) for key in ('UFOGRAPH/SPICONS.DAT','UFOGRAPH/MEDIBITS.DAT','UFOGRAPH/DETBLOB.DAT') if key in paths]
        # Mods may supply native-format resources too. Enumerate only at load/setup.
        for root in mod_roots:
            root=Path(root)
            if root.is_dir():
                for directory in root.iterdir():
                    if directory.is_dir() and directory.name.upper() in ('UNITS','UFOGRAPH','GEOGRAPH'):
                        image_files.extend((p,directory.name.upper()!='GEOGRAPH') for p in directory.rglob('*') if p.is_file() and p.suffix.upper() in ('.PCK','.SPK','.BDY','.SCR'))
        prepared={str(path.resolve()).casefold() for path,_ in image_files}
        image_files=[(path,battle,None) for path,battle in image_files]
        for path,dimensions,battle in image_defs:
            path=Path(path)
            if str(path.resolve()).casefold() not in prepared:
                image_files.append((path,battle,dimensions));prepared.add(str(path.resolve()).casefold())
        for n,(path,battle,dimensions) in enumerate(image_files):
            if progress:progress(n,len(image_files)+1,path.name)
            try:
                info=self._image(path,paths,battle,dimensions)
                if self.root in path.parents:
                    name=path.name.upper();self.images[name]=info
                    if path.suffix.upper()=='.BDY':
                        alias=path.stem.upper()+('.SPK' if path.stem.upper().startswith('MAN') else '.SCR' if path.stem.upper()=='TAC01' else '.PCK')
                        self.images[alias]=info
            except (OSError,ValueError,struct.error) as exc:self.errors.append(f'{path}: {exc}')
        defaults=TFTD_SOUNDS if self.game=='xcom2' else [
            {'type':'BATTLE.CAT','file':next((n for n in ('SAMPLE2.CAT','SOUND1.CAT') if 'SOUND/'+n in paths),'SAMPLE2.CAT')},
            {'type':'GEO.CAT','file':next((n for n in ('SAMPLE.CAT','SOUND2.CAT') if 'SOUND/'+n in paths),'SAMPLE.CAT')}]
        definitions={d['type']:d for d in defaults}
        definitions.update({d['type']:d for d in sound_defs if isinstance(d,dict) and 'type' in d})
        for bank,definition in definitions.items():
            path=paths.get('SOUND/'+str(definition.get('file','')).upper())
            if not path:continue
            try:
                token=hashlib.sha256(repr([NATIVE_ASSETS_CODEC_VERSION,self.game,_signature(path),dict(definition)]).encode()).hexdigest()
                manifest=self.cache/(token+'-sounds.json')
                files=None
                if manifest.is_file():
                    try:
                        cached=json.loads(manifest.read_text());candidate={int(k):v for k,v in cached.items()}
                        if all(Path(p).is_file() for p in candidate.values()):files=candidate
                    except (OSError,ValueError,TypeError):pass
                if files is not None:
                    self.reused+=len(files)
                else:
                    samples=cat_samples(path.read_bytes(),tftd=self.game=='xcom2',dos=path.name.upper().startswith('SOUND'))
                    indexes=[]
                    for first,last in definition.get('soundRanges',[]):indexes.extend(range(int(first),int(last)+1))
                    indexes.extend(definition.get('sounds',[]))
                    if not indexes:indexes=list(range(len(samples)))
                    files={}
                    for n,i in enumerate(indexes):
                        if not 0<=int(i)<len(samples):raise ValueError(f'Sound index {i} outside archive')
                        sample=samples[int(i)]
                        if sample:
                            dest=self.cache/f'{token}-{n}.wav';_atomic(dest,sample);files[n]=str(dest);self.created+=1
                    _atomic(manifest,json.dumps(files).encode())
                self.sounds[bank]={'files':files,'source':str(path)}
                for n,cached in files.items():register_label(cached,str(path),f'{bank} [{n}]',self.game)
            except (OSError,ValueError,struct.error,wave.Error) as exc:self.errors.append(f'{path}: {exc}')
        self.duration=time.perf_counter()-start
        self.disk_bytes=sum(p.stat().st_size for p in self.cache.iterdir() if p.is_file())
        return self

    def _standard_projectiles(self,mod_roots=()):
        """Register OXCE's shared PNG banks during preparation, below mod overrides.

        Original PCK extraction cannot supply these extension resources. Read only
        the standard sprite declarations, never merge standard gameplay rules into
        the editable project. All lookup/inspection happens at project load.
        """
        from ruamel.yaml import YAML
        from ruamel.yaml.error import YAMLError
        from PySide6.QtGui import QImageReader
        roots=[self.root.parent/'standard'/self.game]
        roots.extend(Path(root) for root in mod_roots if Path(root).name.casefold()==self.game)
        roots.extend(Path(root).parent/'standard'/self.game for root in mod_roots)
        seen=set()
        for root in roots:
            key=str(root).casefold()
            if key in seen:continue
            seen.add(key);definition=root/'extraSprites.rul'
            if not definition.is_file():continue
            try:
                doc=YAML(typ='safe').load(definition.read_text(encoding='utf-8')) or {}
                for node in doc.get('extraSprites',[]):
                    name=node.get('type')
                    if name not in ('Projectiles','UnderwaterProjectiles') or name in self.images:continue
                    value=node.get('files',{}).get(0)
                    if not isinstance(value,str):continue
                    source=root/value;size=QImageReader(str(source)).size()
                    width=int(node.get('width',105));height=int(node.get('height',33))
                    sx=int(node.get('subX',3));sy=int(node.get('subY',3))
                    if sx<=0 or sy<=0 or width<=0 or height<=0 or not size.isValid():
                        self.errors.append(f'{definition}: unavailable {name} source {source}');continue
                    self.images[name]={'path':str(source),'source':str(source),'width':width,'height':height,'subX':sx,'subY':sy,'count':(width//sx)*(height//sy)}
                    register_label(str(source),str(source),name,self.game)
            except (OSError,ValueError,TypeError,AttributeError,YAMLError) as exc:
                self.errors.append(f'{definition}: {exc}')

def native_image(ref):
    if ACTIVE is None or not ACTIVE.root.is_dir():return None
    return ACTIVE.images.get(str(ref).upper()) or ACTIVE.images.get(str(ref))

def converted_path(path):
    if ACTIVE is None:return path
    return ACTIVE.paths.get(str(Path(path).resolve()).casefold(),path)

def install_index(index):
    """Inject read-only defaults below real mod records; never enters the ruleset save set."""
    if ACTIVE is None or not ACTIVE.root.is_dir():return
    from .cosmetics_index import CosmeticEntry,CosmeticOrigin
    origin_id=ACTIVE.game
    for name,info in ACTIVE.images.items():
        if not Path(info['source']).is_file():continue
        origin=CosmeticOrigin(info['source'],origin_id,'Original '+origin_id,9999)
        node={'type':name,'_nativeFrameCount':info['count'],'files':{0:info['path']},'width':info['width'],'height':info['height'],'subX':info['subX'],'subY':info['subY']}
        if 'frames' in info:
            node.update(files=dict(enumerate(info['frames'])),width=info['subX'],height=info['subY'],subX=0,subY=0,_nativeFrameCount=1)
        entry=CosmeticEntry(name,node,origin)
        index.extra_sprites_by_type.setdefault(name,[]).insert(0,entry)
        if info['count']==1:index.extra_sprites_by_single.setdefault(name,[]).insert(0,entry)
    for name,info in ACTIVE.sounds.items():
        if not Path(info['source']).is_file():continue
        origin=CosmeticOrigin(info['source'],origin_id,'Original '+origin_id,9999)
        index.extra_sounds_by_type.setdefault(name,[]).insert(0,CosmeticEntry(name,{'type':name,'files':info['files']},origin))

# Presentation metadata is populated during preparation; ordinary panel rendering
# performs dictionary lookups only, without opening cache manifests or originals.
ASSET_LABELS={}
def register_label(cached,source,label,game=''):
    game_name={'xcom1':'Enemy Unknown','xcom2':'Terror from the Deep'}.get(game,'')
    ASSET_LABELS[Path(cached).name]=(str(cached),str(source),label+(' — '+game_name if game_name else ''))
def asset_label(path):
    value=ASSET_LABELS.get(Path(str(path)).name)
    return value[2] if value else Path(str(path)).name
def asset_source(path):
    value=ASSET_LABELS.get(Path(str(path)).name)
    return value[1] if value else str(path)
def humanize(text):
    import re
    result=str(text)
    for match in re.findall(r'[0-9a-f]{64}(?:-frame-\d+|-\d+)?\.(?:png|wav)',result):
        value=ASSET_LABELS.get(match)
        if value:result=result.replace(value[0],value[2]).replace(value[0].replace('\\','/'),value[2]).replace(match,value[2])
    return result
