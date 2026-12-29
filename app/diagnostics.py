"""v1.11.0 bounded diagnostic values and correlated edit/history records."""
from uuid import uuid4
from hashlib import sha256
import math
import json

DIAGNOSTICS_PATCH_VERSION = '1.11.0_datasheet_interactions'

def operation_id():
    return uuid4().hex

def value(data, depth=0, budget=None):
    if budget is None:budget=[1024,16384]
    budget[0]-=1
    if budget[0]<0 or budget[1]<=0:return {'truncated':True,'reason':'value_budget'}
    if data is None or isinstance(data, (bool, int)):
        return data
    if isinstance(data, float):
        return data if math.isfinite(data) else str(data)
    if isinstance(data, str):
        limit=min(8192,budget[1]);budget[1]-=min(len(data),limit)
        if len(data) <= limit:
            return data
        return {'text_prefix': data[:limit], 'length': len(data), 'truncated': True,
                'sha256': sha256(data.encode('utf-8')).hexdigest()}
    if depth >= 6:
        return {'truncated': True, 'type': type(data).__name__}
    if isinstance(data, (list, tuple)):
        result = [value(v, depth+1,budget) for v in data[:128] if budget[0]>0 and budget[1]>0]
        if len(result)<len(data):
            return {'items':result,'length':len(data),'truncated':True}
        if len(data) > 128:
            return {'items': result, 'length': len(data), 'truncated': True}
        return result
    if isinstance(data, dict):
        items = list(data.items())
        result = {str(k)[:512]: value(v, depth+1,budget) for k, v in items[:128] if budget[0]>0 and budget[1]>0}
        if len(items) > len(result):
            result['_truncated_items'] = len(items)-len(result)
        return result
    return {'type': type(data).__name__, 'representation': str(data)[:256]}

def record(action, **fields):
    # Instrumentation must never turn a successful edit into an exception.
    from .performance import monitor
    current = monitor()
    if (current is None or not current.enabled) and (action.endswith('_failed') or fields.get('status') in ('error','failed')):
        from .runtime import record_error
        record_error(action,fields)
    if current is None or not current.enabled or current.closed:
        return
    try:
        current.record(action, **(current.context() | {k: value(v) for k, v in fields.items()}))
    except Exception:
        current.diagnostic_errors = getattr(current, 'diagnostic_errors', 0)+1

def details(action, entries, **fields):
    # No hidden target sampling: every target is logged in bounded chunks.
    from .performance import monitor
    current = monitor()
    if current is None or not current.enabled or current.closed:
        return
    batch=[];size=0;start=0
    def emit():
        try:
            current.record(action,offset=start,total=len(entries),entries=batch,
                           **(current.context() | {k:value(v) for k,v in fields.items()}))
        except Exception:current.diagnostic_errors=getattr(current,'diagnostic_errors',0)+1
    for entry in entries:
        shaped=value(entry)
        entry_size=len(json.dumps(shaped,ensure_ascii=False).encode('utf-8'))
        if batch and (size+entry_size>48*1024 or len(batch)>=32):
            emit();start+=len(batch);batch=[];size=0
        batch.append(shaped);size+=entry_size
    if batch:emit()

def source_index(index):
    while index.isValid() and hasattr(index.model(), 'mapToSource'):
        index = index.model().mapToSource(index)
    return index

def cell(index):
    if not index.isValid():
        return None
    proxy = {'row': index.row(), 'column': index.column()}
    index = source_index(index)
    model = index.model()
    result = dict(proxy, source_row=index.row(), source_column=index.column())
    if hasattr(model, '_cols'):
        key = model._cols[index.column()].key
        result['field'] = key
        if hasattr(model, 'ids'):
            result.update(section=model.section, entry_id=model.ids[index.row()])
        elif hasattr(model, '_rows') and index.row() < len(model._rows):
            row = model._rows[index.row()]
            result.update(section='units', entry_id=str(row.get('type', row.get('id', ''))))
            if key.startswith('_armor.'):
                result['linked_target'] = {'section': 'armors', 'entry_id': str(row.get('armor') or ''), 'field': key[7:]}
    return result

def selection(table):
    ranges = table.selectionModel().selection() if table.selectionModel() else []
    return {'active_cell': cell(table.currentIndex()),
            'selected_cells': sum(r.width()*r.height() for r in ranges),
            'range_count': len(ranges),
            'ranges': [[r.top(), r.left(), r.bottom(), r.right()] for r in ranges]}
