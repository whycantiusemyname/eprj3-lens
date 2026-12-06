"""Engineer-grade 6-view microscope renderer and interactive HTML workbench."""

from .presets import PRESETS, ViewPreset, get_preset
from .raster import Annotation, RenderOptions, RenderResult, render_board_view
from .workbench import generate_workbench_html

__all__ = [
    "PRESETS",
    "ViewPreset",
    "get_preset",
    "Annotation",
    "RenderOptions",
    "RenderResult",
    "render_board_view",
    "generate_workbench_html",
]
