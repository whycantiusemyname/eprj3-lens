"""Engineer-grade composable visual microscope renderer and interactive HTML workbench."""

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
    "ViewPreset",
    "get_preset",
    "parse_layer_spec",
    "parse_halo_spec",
    "parse_annotate_spec",
    "Annotation",
    "RenderOptions",
    "RenderResult",
    "render_board_view",
    "generate_workbench_html",
]
