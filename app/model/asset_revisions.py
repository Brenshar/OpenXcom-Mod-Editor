"""Explicit refresh tokens supplement timestamps for externally replaced assets."""
from collections import OrderedDict
from os.path import abspath,normcase
ASSET_REVISIONS_PATCH_VERSION='1.10.0_selected_reload_and_interaction'
_versions=OrderedDict();_serial=0;_epoch=0
def key(path):return normcase(abspath(str(path)))
def revision(path):return _epoch,_versions.get(key(path),0)
def invalidate(paths):
    global _serial,_epoch
    for path in paths:
        normalized=key(path);_serial+=1;_versions[normalized]=_serial;_versions.move_to_end(normalized)
    if len(_versions)>8192:
        # Rare explicit refresh of thousands of distinct assets: a bounded
        # epoch change prevents old revision-zero thumbnails being resurrected.
        _versions.clear();_epoch+=1

