"""Core geometric and semantic data models for eprj3-lens.

All coordinates in the unified IR are normalized to **millimeters (mm)** in a
standard right-handed Y-up PCB coordinate frame (matching both EasyEDA Pro PCB
canvas and RS-274X Gerber output).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

MIL_TO_MM: float = 0.0254
TEN_MIL_TO_MM: float = 0.254  # EasyEDA Pro POURED.pourFill & schematic coordinates

# Standard EasyEDA Pro v4 layerId -> canonical semantic name
LAYER_ID_TO_NAME: Dict[int, str] = {
    1: "TOP_COPPER",
    2: "BOT_COPPER",
    3: "TOP_SILK",
    4: "BOT_SILK",
    5: "TOP_SOLDER_MASK",
    6: "BOT_SOLDER_MASK",
    7: "TOP_PASTE_MASK",
    8: "BOT_PASTE_MASK",
    9: "TOP_ASSEMBLY",
    10: "BOT_ASSEMBLY",
    11: "OUTLINE",
    12: "MULTI",
    13: "DOCUMENT",
    14: "MECHANICAL",
    48: "COMPONENT_SHAPE",
    49: "COMPONENT_MARKING",
    50: "PIN_SOLDERING",
    51: "PIN_FLOATING",
    52: "COMPONENT_MODEL",
    58: "TOP_STIFFENER",
    59: "BOT_STIFFENER",
}

LAYER_NAME_TO_GERBER_EXT: Dict[str, str] = {
    "TOP_COPPER": "GTL",
    "BOT_COPPER": "GBL",
    "TOP_SILK": "GTO",
    "BOT_SILK": "GBO",
    "TOP_SOLDER_MASK": "GTS",
    "BOT_SOLDER_MASK": "GBS",
    "TOP_PASTE_MASK": "GTP",
    "BOT_PASTE_MASK": "GBP",
    "OUTLINE": "GKO",
    "DOCUMENT": "GDL",
    "MECHANICAL": "GME",
    "TOP_ASSEMBLY": "GTA",
    "BOT_ASSEMBLY": "GBA",
}

Point2D = Tuple[float, float]
BBox = Tuple[float, float, float, float]  # (min_x, min_y, max_x, max_y) in mm


@dataclass
class LayerDef:
    layer_id: int
    layer_type: str
    layer_name: str
    active_color: str = "#cccccc"
    use: bool = True
    show: bool = True


@dataclass
class Pad:
    """Expanded board-space pad belonging to a component (or standalone)."""
    pad_id: str
    component_id: str
    designator: str
    pin_num: str
    net: str
    layer_id: int  # 1=TOP, 2=BOT, 12=MULTI
    cx: float  # mm
    cy: float  # mm
    shape: str  # RECT, ELLIPSE, OVAL, POLYGON
    width: float  # mm
    height: float  # mm
    angle: float  # total CCW rotation in degrees
    corner_radius: float = 0.0  # mm
    hole_diameter: float = 0.0  # mm (0 for SMD)
    hole_height: float = 0.0  # mm (for slot holes)
    plated: bool = True
    top_solder_expansion: Optional[float] = None  # mm (None => default ~0.0508mm)
    bot_solder_expansion: Optional[float] = None
    top_paste_expansion: Optional[float] = None  # mm (< -5.0 => disabled)
    bot_paste_expansion: Optional[float] = None
    polygon_pts: List[Point2D] = field(default_factory=list)  # board-space mm ring
    is_epad: bool = False  # heuristic or pin name EP/EPAD/GND thermal pad
    pin_name: str = ""  # schematic symbol pin name from .esch2 when available

    @property
    def is_smd(self) -> bool:
        return self.hole_diameter <= 1e-6 and self.layer_id in (1, 2)

    @property
    def paste_disabled(self) -> bool:
        exp = self.top_paste_expansion if self.layer_id == 1 else self.bot_paste_expansion
        return exp is not None and exp < -5.0


@dataclass
class Track:
    track_id: str
    layer_id: int
    net: str
    x1: float
    y1: float
    x2: float
    y2: float
    width: float  # mm


@dataclass
class Via:
    via_id: str
    net: str
    cx: float
    cy: float
    outer_diameter: float  # mm
    hole_diameter: float  # mm
    top_solder_expansion: Optional[float] = None
    bot_solder_expansion: Optional[float] = None


@dataclass
class PolyStroke:
    """Polyline / outline / silkscreen stroke / mechanical outline."""
    poly_id: str
    layer_id: int
    net: str
    width: float  # mm
    points: List[Point2D]
    closed: bool = False
    source_component: str = ""  # designator if expanded from footprint
    source_footprint_uuid: str = ""


@dataclass
class FillPolygon:
    """Solid filled polygon (copper fill, custom paste window, silkscreen shape, etc.)."""
    fill_id: str
    layer_id: int
    net: str
    rings: List[List[Point2D]]  # outer ring(s) in mm
    fill_style: str = "SOLID"
    source_component: str = ""  # designator if expanded from footprint
    source_footprint_uuid: str = ""


@dataclass
class TextItem:
    text_id: str
    layer_id: int
    text: str
    x: float  # mm
    y: float  # mm
    font_size: float  # mm
    stroke_width: float  # mm
    angle: float = 0.0  # degrees (EasyEDA text angle)
    parent_component: str = ""
    key: str = ""  # e.g. "Designator", "Name", or "" for free STRING
    visible: bool = True


@dataclass
class PourRegion:
    """Copper pour definition + poured polygon islands (all normalized to mm)."""
    pour_id: str
    name: str
    layer_id: int
    net: str
    boundary: List[Point2D]
    filled_polygons: List[List[List[Point2D]]] = field(default_factory=list)
    # Each element in filled_polygons is [outer_ring, hole1, hole2, ...]


@dataclass
class KeepoutRegion:
    region_id: str
    name: str
    layer_id: int
    prohibit_types: List[str]
    points: List[Point2D]


@dataclass
class FootprintDef:
    """Embedded FOOTPRINT section inside .epcb2 or .esch2."""
    uuid: str
    title: str
    source_file: str  # "epcb2" or "esch2"
    raw_pads: List[Dict[str, Any]] = field(default_factory=list)
    raw_fills: List[Dict[str, Any]] = field(default_factory=list)
    raw_polys: List[Dict[str, Any]] = field(default_factory=list)
    raw_lines: List[Dict[str, Any]] = field(default_factory=list)
    raw_strings: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class Component:
    comp_id: str
    designator: str
    footprint_uuid: str
    footprint_name: str
    device_name: str
    layer_id: int  # 1=Top, 2=Bottom
    x: float  # mm
    y: float  # mm
    angle: float  # CCW degrees
    pads: List[Pad] = field(default_factory=list)
    bbox: BBox = (0.0, 0.0, 0.0, 0.0)
    add_into_bom: bool = True
    dnp: bool = False
    value: str = ""
    mpn: str = ""
    pin_names: Dict[str, str] = field(default_factory=dict)


@dataclass
class DesignRules:
    """Parsed `.epcb2` PCB RULE records (all dimensions normalized from mil -> mm)."""

    # SOLDER rule (`["RULE","SOLDER",...]`)
    solder_pad_top_expan_mm: Optional[float] = None
    solder_pad_bot_expan_mm: Optional[float] = None
    solder_via_top_expan_mm: Optional[float] = None
    solder_via_bot_expan_mm: Optional[float] = None
    # PASTE rule (`["RULE","PASTE",...]`)
    paste_pad_top_expan_mm: Optional[float] = None
    paste_pad_bot_expan_mm: Optional[float] = None
    # TRACK / VIA / CLEARANCE rules
    min_track_width_mm: Optional[float] = None
    min_via_outer_radius_mm: Optional[float] = None
    min_via_hole_radius_mm: Optional[float] = None
    min_safe_spacing_mm: Optional[float] = None
    hole_clearance_mm: Optional[float] = None
    raw_rules: Dict[str, Dict[str, Any]] = field(default_factory=dict)


@dataclass
class BoardModel:
    """Unified semantic & geometric representation of an EasyEDA Pro project."""
    title: str
    epcb_path: str
    esch_paths: List[str] = field(default_factory=list)
    layers: Dict[int, LayerDef] = field(default_factory=dict)
    components: Dict[str, Component] = field(default_factory=dict)  # keyed by designator
    pads: List[Pad] = field(default_factory=list)
    tracks: List[Track] = field(default_factory=list)
    vias: List[Via] = field(default_factory=list)
    polys: List[PolyStroke] = field(default_factory=list)
    fills: List[FillPolygon] = field(default_factory=list)
    texts: List[TextItem] = field(default_factory=list)
    pours: List[PourRegion] = field(default_factory=list)
    keepouts: List[KeepoutRegion] = field(default_factory=list)
    nets: List[str] = field(default_factory=list)
    epcb_footprints: Dict[str, FootprintDef] = field(default_factory=dict)
    esch_footprints: Dict[str, FootprintDef] = field(default_factory=dict)
    board_outline: List[List[Point2D]] = field(default_factory=list)
    stiffener_outlines: List[List[Point2D]] = field(default_factory=list)
    design_rules: DesignRules = field(default_factory=DesignRules)
    bbox: BBox = (0.0, 0.0, 50.0, 50.0)


# --- Gerber & Excellon Manufacturing Models ---

@dataclass
class GerberPrimitive:
    """Single rendered manufacturing primitive in mm (polarity: True=dark, False=clear)."""
    kind: str  # "polygon", "line", "circle", "arc"
    polarity: bool = True
    points: List[Point2D] = field(default_factory=list)
    width: float = 0.0  # line width or circle diameter in mm
    cx: float = 0.0
    cy: float = 0.0
    radius: float = 0.0


@dataclass
class GerberLayer:
    filename: str
    layer_role: str  # GTL, GBL, GTO, GBO, GTS, GBS, GTP, GBP, GKO, GME, GDL, OTHER
    units: str = "MM"
    primitives: List[GerberPrimitive] = field(default_factory=list)
    bbox: BBox = (0.0, 0.0, 0.0, 0.0)
    aperture_count: int = 0
    macro_names: List[str] = field(default_factory=list)


@dataclass
class DrillHit:
    x: float  # mm
    y: float  # mm
    diameter: float  # mm
    tool: str
    plated: bool = True
    source_file: str = ""
    slot_end: Optional[Point2D] = None


@dataclass
class DrillFile:
    filename: str
    units: str = "MM"
    plated: bool = True
    tools: Dict[str, float] = field(default_factory=dict)
    hits: List[DrillHit] = field(default_factory=list)


@dataclass
class BomEntry:
    designators: List[str]
    comment: str = ""
    footprint: str = ""
    lcsc_part: str = ""
    quantity: int = 0


@dataclass
class CplEntry:
    designator: str
    mid_x: Optional[float]
    mid_y: Optional[float]
    layer: Optional[str]
    rotation: Optional[float]

    @property
    def xy(self) -> Optional[Point2D]:
        if self.mid_x is None or self.mid_y is None:
            return None
        return self.mid_x, self.mid_y


@dataclass
class FabPack:
    source_path: str
    gerbers: Dict[str, GerberLayer] = field(default_factory=dict)  # keyed by role e.g. "GTL"
    all_gerbers: List[GerberLayer] = field(default_factory=list)
    drill_files: List[DrillFile] = field(default_factory=list)
    bom: List[BomEntry] = field(default_factory=list)
    cpl: List[CplEntry] = field(default_factory=list)
