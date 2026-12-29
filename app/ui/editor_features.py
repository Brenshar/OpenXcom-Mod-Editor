"""Install shared relationship surfaces and unit field modes, v1.13.0."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget,QVBoxLayout
from ..model.relationships import relationships

EDITOR_FEATURES_PATCH_VERSION='1.15.0_yaml_and_visual_corrections'


def install(window):
    from .unit_field_modes import UnitFieldModes
    units=window.units_view;session=window.project
    units.field_modes=UnitFieldModes(units)
    window.tabs.currentChanged.connect(lambda *_:units.field_modes.sync_geometry())
    from .context_controls import install_editor_context
    install_editor_context(window)
    original=units._full_rebuild
    def rebuilt(*args,**kwargs):
        result=original(*args,**kwargs)
        units.field_modes.rebind()
        service=relationships(session);service.reset();units._model.dataChanged.connect(service.unit_changed)
        return result
    units._full_rebuild=rebuilt
