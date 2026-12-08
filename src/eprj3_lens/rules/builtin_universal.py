"""Backward-compatible facade re-exporting all universal built-in rules.

The universal rules are organized by domain into modular files:
  - ``builtin_file.py``: ``file.*`` source integrity & schema validation rules
  - ``builtin_geometry.py``: ``geometry.*`` via/pad, GND island, and silkscreen rules
  - ``builtin_gerber.py``: ``gerber.*`` and ``fab.*`` real Gerber & BOM/CPL rules
"""

from __future__ import annotations

from ._helpers import (
    _effective_solder_expansion_mm,
    _extract_board_outline_polygon,
    _extract_polygons,
    _is_checkable_solder_mask_pad,
)
from .builtin_file import (
    _footprint_layer_signature,
    _footprint_pad_expansion_signature,
    _run_lceda_format_validate,
    rule_format_validate,
    rule_ghost_writeback,
    rule_solder_mask_inheritance,
    rule_wrong_layer_paste,
)
from .builtin_geometry import (
    _point_to_bbox_distance_mm,
    _silk_text_bbox_and_center,
    _valid_component_bbox,
    rule_gnd_islands,
    rule_silk_designator_ownership,
    rule_silk_on_pad,
    rule_via_pad_clearance,
)
from .builtin_gerber import (
    _check_solder_mask_side,
    rule_fab_bom_cpl_consistency,
    rule_gerber_duplicate_drill,
    rule_gerber_paste_coverage,
    rule_gerber_silk_gto_defects,
    rule_gerber_solder_mask_bottom,
    rule_gerber_solder_mask_top,
)

__all__ = [
    "_check_solder_mask_side",
    "_effective_solder_expansion_mm",
    "_extract_board_outline_polygon",
    "_extract_polygons",
    "_footprint_layer_signature",
    "_footprint_pad_expansion_signature",
    "_is_checkable_solder_mask_pad",
    "_point_to_bbox_distance_mm",
    "_run_lceda_format_validate",
    "_silk_text_bbox_and_center",
    "_valid_component_bbox",
    "rule_fab_bom_cpl_consistency",
    "rule_format_validate",
    "rule_gerber_duplicate_drill",
    "rule_gerber_paste_coverage",
    "rule_gerber_silk_gto_defects",
    "rule_gerber_solder_mask_bottom",
    "rule_gerber_solder_mask_top",
    "rule_ghost_writeback",
    "rule_gnd_islands",
    "rule_silk_designator_ownership",
    "rule_silk_on_pad",
    "rule_solder_mask_inheritance",
    "rule_via_pad_clearance",
    "rule_wrong_layer_paste",
]
