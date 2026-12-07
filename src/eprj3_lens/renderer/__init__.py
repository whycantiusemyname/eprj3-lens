"""Engineer-grade composable visual microscope renderer and interactive HTML workbench."""

from .contact_sheet import (
    VALID_FOCUS_GROUPS,
    ContactSheetOptions,
    ContactSheetResult,
    render_contact_sheet,
    select_contact_sheet_components,
)
from .presets import (
    PRESETS,
    ViewPreset,
    get_preset,
    parse_annotate_spec,
    parse_halo_spec,
    parse_layer_spec,
)
from .raster import Annotation, RenderOptions, RenderResult, render_board_view
from .workbench import generate_workbench_html

__all__ = [
    "PRESETS",
    "VALID_FOCUS_GROUPS",
    "ViewPreset",
    "get_preset",
    "parse_layer_spec",
    "parse_halo_spec",
    "parse_annotate_spec",
    "Annotation",
    "RenderOptions",
    "RenderResult",
    "render_board_view",
    "ContactSheetOptions",
    "ContactSheetResult",
    "render_contact_sheet",
    "select_contact_sheet_components",
    "generate_workbench_html",
]
