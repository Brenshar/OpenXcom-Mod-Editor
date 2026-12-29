"""Remembered, bounded ruleset-loading preferences in the chain dialog."""
from PySide6.QtWidgets import QGroupBox,QFormLayout,QComboBox,QLabel

LOADING_OPTIONS_PATCH_VERSION='1.27.0'
CACHE_MODES=('use','rebuild','off')

def normalize(cache='use',workers='auto'):
    cache=cache if cache in CACHE_MODES else 'use'
    if isinstance(workers,bool):workers='auto'
    try:workers=int(workers)
    except (ValueError,TypeError):workers='auto'
    return cache,workers if workers in (1,2,4) else 'auto'

def preferences(owner):
    saved=owner._read_settings();saved.update(owner._settings)
    return normalize(saved.get('loadCacheMode','use'),saved.get('loadWorkers','auto'))

class LoadingOptions(QGroupBox):
    def __init__(self,owner,parent=None):
        super().__init__('Loading',parent)
        self.owner=owner;form=QFormLayout(self)
        self.cache=QComboBox(self);self.cache.setObjectName('rulesetCacheMode')
        for title,value in (('Use cache','use'),('Rebuild cache','rebuild'),('Off','off')):self.cache.addItem(title,value)
        self.cache.setToolTip('Use cache: reuse parsed data for unchanged ruleset files.\nRebuild cache: reparse the selected sources and replace their cache entries on every load.\nOff: do not read, write or prune the ruleset cache.\nImage and sound caches are separate.')
        self.workers=QComboBox(self);self.workers.setObjectName('parsingWorkers')
        for title,value in (('Automatic','auto'),('1','1'),('2','2'),('4','4')):self.workers.addItem(title,value)
        self.workers.setToolTip('Automatic is recommended. More workers can load large rulesets faster, using more memory. Small loads may use one worker.')
        cache,workers=preferences(owner)
        self.cache.setCurrentIndex(self.cache.findData(cache));self.workers.setCurrentIndex(self.workers.findData(str(workers)))
        form.addRow('Ruleset cache',self.cache);form.addRow('Workers',self.workers)
        self.cache_help=QLabel(self);self.cache_help.setWordWrap(True)
        self.workers_help=QLabel(self);self.workers_help.setWordWrap(True)
        form.insertRow(1,self.cache_help);form.addRow(self.workers_help)
        self.cache.currentIndexChanged.connect(self.update_help)
        self.workers.currentIndexChanged.connect(self.update_help)
        self.update_help()
        hint=QLabel('Original source files are checked on every load.',self);hint.setWordWrap(True);form.addRow(hint)
        separate=QLabel('These options load YAML rulesets. Image and sound caches are separate.',self)
        separate.setWordWrap(True);form.addRow(separate)
    def update_help(self,*_):
        self.cache_help.setText({
            'use':'Reuse previous parsing for unchanged files. Changed files are parsed again. This is the normal choice.',
            'rebuild':'Ignore previous parsing, read and parse every source again, then save new cached results. This happens on every load while selected. Use it to check suspected cache problems; it cannot repair broken YAML.',
            'off':'Parse every source without reading, saving or pruning the parsed cache. Existing cached files remain untouched.'
        }[self.cache.currentData()])
        count=self.workers.currentData()
        self.workers_help.setText('Choose a suitable number of parsing processes automatically, up to four.' if count=='auto' else 'Parse one file at a time, using fewer resources.' if count=='1' else f'Parse files using up to {count} processes at once. This may load faster but uses more memory.')
        self.workers_help.setText(self.workers_help.text()+' Small loads use one process regardless of this choice.')
    def commit(self):
        cache,workers=normalize(self.cache.currentData(),self.workers.currentData())
        self.owner._settings.update(loadCacheMode=cache,loadWorkers=workers)
        # Reuse the existing writer and its startup-layout safeguards. These
        # are global preferences, not a change to the mod/project's sources.
        try:self.owner._save_settings()
        except OSError as error:
            from ..performance import monitor
            if monitor():monitor().record('load.preferences_unsaved',reason=str(error))
        return cache,workers
