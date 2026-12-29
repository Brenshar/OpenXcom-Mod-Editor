"""v1.22.0 deterministic source loading with disposable, content-addressed caches.

Only the coordinator touches progress/cancellation; subprocesses never touch Qt.
Cache failures are misses. Original sources remain the authority on every load.
"""
from __future__ import annotations
import hashlib, io, os, pickle, sys, time
from pathlib import Path
from concurrent.futures import CancelledError
import ruamel.yaml
from ruamel.yaml.timestamp import TimeStamp

LOAD_PIPELINE_PATCH_VERSION = '1.24.0'


def _format_token():
    if getattr(sys, 'frozen', False):
        from ..version import VERSION
        source = ('frozen-loader:' + VERSION).encode('ascii')
    else:
        own = Path(__file__).parent
        source = b''.join((own/name).read_bytes() for name in ('yaml_bundle.py','yaml_io.py','load_pipeline.py'))
    return hashlib.sha256(source+repr((sys.version_info[:3],ruamel.yaml.__version__)).encode()).hexdigest()


class _CacheReader(pickle.Unpickler):
    def find_class(self, module, name):
        # Cache data must contain data classes, never arbitrary callable reducers.
        if module.startswith('ruamel.yaml.') or (module, name) in {
            ('app.io.yaml_bundle','LoadedFile'), ('app.io.yaml_io','SectionIndex'),
            ('app.io.yaml_io','EntryRecord'), ('collections','OrderedDict'),
            ('builtins','set'), ('builtins','frozenset'), ('builtins','complex'),
            ('datetime','datetime'), ('datetime','date'), ('datetime','timezone'),
            ('datetime','timedelta'),
        }:
            cls = super().find_class(module, name)
            if isinstance(cls, type):return cls
        raise pickle.UnpicklingError(f'Unsupported cache type: {module}.{name}')


def decode(payload):
    return _CacheReader(io.BytesIO(payload)).load()


class _CacheWriter(pickle.Pickler):
    def reducer_override(self, value):
        if isinstance(value,TimeStamp):
            # datetime's inherited reducer omits ruamel's T/timezone spelling.
            cls,args=value.__reduce_ex__(5)
            return cls,args,value.__dict__
        return NotImplemented


def encode(value):
    stream=io.BytesIO();_CacheWriter(stream,protocol=5).dump(value)
    return stream.getvalue()


def _one(task):
    path, mod, cache_dir, token, *options = task
    started = time.perf_counter();metrics={}
    try:
        data = Path(path).read_bytes()
        key = hashlib.sha256(token.encode()+os.path.normcase(os.path.abspath(path)).encode()+b'\0'+data).hexdigest()
        metrics['read_hash_ms'] = (time.perf_counter()-started)*1000
        cache = Path(cache_dir)/(key+'.bin') if cache_dir else None
        if cache is not None and not (options and options[0]):
            try:
                blob=cache.read_bytes()
                # Check transmission/storage corruption before unpickling in parent.
                if len(blob)>32 and hashlib.sha256(blob[32:]).digest()==blob[:32]:
                    metrics['cache_read_ms']=(time.perf_counter()-started)*1000
                    return blob[32:],True,metrics,None
            except OSError:pass
        from .yaml_bundle import _load_roundtrip_files_strict
        text=data.decode('utf-8').replace('\r\n','\n').replace('\r','\n')
        files=_load_roundtrip_files_strict([(path,mod)],texts={str(path):text},timings=metrics)
        before=time.perf_counter();payload=encode(files[0])
        metrics['encode_ms']=(time.perf_counter()-before)*1000
        if cache is not None:
            temp=cache.with_suffix(f'.{os.getpid()}.tmp')
            try:
                cache.parent.mkdir(parents=True,exist_ok=True)
                temp.write_bytes(hashlib.sha256(payload).digest()+payload)
                os.replace(temp,cache)
            except OSError:pass
            finally:
                try:temp.unlink(missing_ok=True)
                except OSError:pass
        return payload,False,metrics,None
    except Exception as exc:
        return None,False,metrics,f'{path}\n{type(exc).__name__}: {exc}'


def load_sources(specs, *, cache_dir=None, workers=None, progress=None, cancelled=None, cache_mode="use"):
    """Return records in input order regardless of worker completion order."""
    from .yaml_bundle import LoadBatch
    if cache_mode not in ("use","rebuild","off"):raise ValueError("Unknown cache mode")
    if cache_mode=="off":cache_dir=None
    requested_workers="auto" if workers is None else workers
    started=time.perf_counter();token=_format_token();specs=list(specs)
    workers=max(1,min(4,workers if workers is not None else max(1,(os.cpu_count() or 2)-2)))
    if len(specs)<8:workers=1
    tasks=[(str(path),mod,str(cache_dir) if cache_dir else None,token,cache_mode=="rebuild") for path,mod in specs]
    ordered=[None]*len(tasks);stats={'files':len(tasks),'hits':0,'misses':0,'workers':workers,'fallbacks':0,'cache_mode':cache_mode,'requested_workers':requested_workers}
    pool=None
    def check():
        if cancelled and cancelled():raise CancelledError('Mod loading cancelled')
    def receive(i,result):
        check();payload,hit,metrics,error=result
        if payload is not None:
            before=time.perf_counter()
            try:
                lf=decode(payload)
                from .yaml_bundle import LoadedFile
                if not isinstance(lf,LoadedFile):raise ValueError('Invalid cache record')
            except Exception:
                # Old/invalid cache is disposable; parse authoritative source again.
                stats['fallbacks']+=1
                payload,hit,metrics,error=_one(tasks[i][:4]+(True,))
                if payload is not None:lf=decode(payload)
            if payload is not None:
                path,mod=specs[i];lf.path=str(path)
                lf.mod_id=mod.id;lf.mod_name=mod.name;lf.order=mod.order
                ordered[i]=lf
                stats['hits' if hit else 'misses']+=1
            stats['decode_ms']=stats.get('decode_ms',0)+(time.perf_counter()-before)*1000
        for key,value in metrics.items():stats[key]=stats.get(key,0)+value
        if error:ordered[i]=(str(specs[i][0]),error)
    try:
        check()
        if workers>1:
            import multiprocessing
            from concurrent.futures import ProcessPoolExecutor
            try:pool=ProcessPoolExecutor(workers,mp_context=multiprocessing.get_context('spawn'))
            except (OSError,RuntimeError):stats['workers']=1;stats['fallbacks']+=1
        if pool:
            def size(i):
                try:return Path(tasks[i][0]).stat().st_size
                except OSError:return 0
            try:
                pending={i:pool.submit(_one,tasks[i]) for i in sorted(range(len(tasks)),key=size,reverse=True)}
            except (OSError,RuntimeError):
                pool.shutdown(wait=True,cancel_futures=True);pool=None
                stats['workers']=1;stats['fallbacks']+=1
        if pool:
            done=0
            while pending:
                check();ready=[i for i,job in pending.items() if job.done()]
                for i in ready:
                    try:result=pending.pop(i).result()
                    except Exception:stats['fallbacks']+=1;result=_one(tasks[i])
                    receive(i,result);done+=1
                    if progress:progress(done,len(tasks),Path(tasks[i][0]).name)
                if not ready:time.sleep(.02)
            pool.shutdown(wait=True);pool=None
        else:
            for i,task in enumerate(tasks):
                check();receive(i,_one(task))
                if progress:progress(i+1,len(tasks),Path(task[0]).name)
        check()
    finally:
        if pool:
            # Python <3.14 has no terminate_workers(). These are only this
            # executor's children, never an application or another load's work.
            processes=list((getattr(pool,'_processes',None) or {}).values())
            pool.shutdown(wait=False,cancel_futures=True)
            for process in processes:
                if process.is_alive():process.terminate()
            for process in processes:process.join(timeout=2)
    out=LoadBatch()
    for item in ordered:
        if isinstance(item,tuple):out.failures.append(item)
        elif item is not None:out.append(item)
    stats['wall_ms']=(time.perf_counter()-started)*1000
    out.metrics=stats
    if cache_dir:
        # Disposable cache is bounded. Pruning failures cannot fail a load.
        try:
            entries=[(p,p.stat()) for p in Path(cache_dir).glob('*.bin')]
            size=sum(s.st_size for _,s in entries)
            for p,s in sorted(entries,key=lambda row:row[1].st_mtime):
                if size<=512*1024*1024:break
                p.unlink();size-=s.st_size
        except OSError:pass
    return out
