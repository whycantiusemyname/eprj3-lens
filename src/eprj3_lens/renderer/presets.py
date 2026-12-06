"""Engineer-grade CAD color palettes and layer view presets."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple

RGBA = Tuple[int, int, int, int]

# Dark CAD canvas background & UI chrome
CANVAS_BG: RGBA = (14, 17, 23, 255)        # #0E1117 deep slate
BOARD_SUBSTRATE: RGBA = (22, 31, 40, 255)  # subtle PCB body tint inside outline
GRID_MINOR: RGBA = (32, 40, 52, 255)
GRID_MAJOR: RGBA = (48, 60, 76, 255)
RULER_BG: RGBA = (10, 13, 18, 230)
RULER_FG: RGBA = (210, 222, 236, 255)

# Authentic EDA / Gerber layer colors (RGBA)
LAYER_COLORS: Dict[str, RGBA] = {
    "OUTLINE": (240, 72, 235, 255),          # Crisp magenta board edge
    "BOT_POUR": (35, 95, 200, 110),          # Translucent royal blue bottom pour
    "BOT_COPPER": (52, 132, 255, 210),       # Bright blue bottom copper
    "TOP_POUR": (195, 45, 55, 110),          # Translucent crimson top pour
    "TOP_COPPER": (235, 68, 68, 225),        # Vivid red top copper
    "TOP_PAD": (255, 102, 74, 240),          # Warm coral-red top pad
    "BOT_PAD": (78, 162, 255, 230),          # Sky blue bottom pad
    "MULTI_PAD": (245, 198, 68, 245),        # Gold-amber PTH pad
    "VIA_RING": (210, 218, 228, 235),        # Silver-white via annular ring
    "DRILL_HOLE": (10, 12, 16, 255),         # Pitch-black drill hole
    "TOP_SOLDER_MASK": (155, 89, 255, 125),  # Translucent violet GTS opening
    "BOT_SOLDER_MASK": (120, 70, 210, 115),
    "TOP_PASTE_MASK": (102, 240, 218, 170),  # High-contrast mint-cyan GTP stencil
    "BOT_PASTE_MASK": (70, 195, 180, 155),
    "TOP_ASSEMBLY": (255, 165, 0, 150),      # Warning amber for layer 9 GTA!
    "TOP_SILK": (255, 224, 92, 245),         # Crisp yellow-white GTO silkscreen
    "BOT_SILK": (110, 225, 130, 215),        # Mint green GBO silkscreen
    "MECHANICAL": (45, 220, 165, 245),       # Emerald FPC stiffener outline
    "STIFFENER_FILL": (45, 220, 165, 48),    # Translucent stiffener body
    "STIFFENER_DANGER": (255, 48, 72, 115),  # 0.8mm red danger band along stiffener edge
    "KEEPOUT": (255, 90, 40, 95),
    "DOCUMENT": (110, 185, 235, 150),
}

# High-contrast fluorescent palette for GND / net copper islands
ISLAND_FLUORESCENT_PALETTE: List[RGBA] = [
    (0, 255, 168, 215),   # Neon Mint (Island #1 - largest)
    (255, 42, 168, 225),  # Hot Magenta (Island #2)
    (255, 214, 0, 225),   # Electric Yellow (Island #3)
    (0, 200, 255, 225),   # Cyan Laser (Island #4)
    (255, 112, 0, 225),   # Neon Orange (Island #5)
    (184, 92, 255, 225),  # Ultraviolet (Island #6)
    (160, 255, 40, 225),  # Acid Lime (Island #7)
]

# Highlight palette when highlighting multiple specific nets
NET_HIGHLIGHT_PALETTE: List[RGBA] = [
    (0, 255, 196, 255),   # Net 1: Electric Cyan-Mint
    (255, 218, 36, 255),  # Net 2: Vivid Gold
    (255, 72, 196, 255),  # Net 3: Neon Pink
    (96, 192, 255, 255),  # Net 4: Sky Laser
    (168, 255, 64, 255),  # Net 5: Lime
]

# XOR diff colors (Source vs Gerber)
DIFF_MATCH_COLOR: RGBA = (52, 210, 130, 185)       # Green: source == gerber
DIFF_SOURCE_ONLY: RGBA = (255, 36, 178, 245)       # Piercing Magenta: in source (or wrong layer), MISSING in Gerber!
DIFF_GERBER_ONLY: RGBA = (255, 168, 0, 245)        # Bright Amber-Orange: extra in Gerber (e.g. ghost writeback solid paste!)


@dataclass(frozen=True)
class ViewPreset:
    name: str
    title: str
    description: str
    layers: Tuple[str, ...]
    show_stiffener_danger: bool = False
    show_assembly_warning: bool = False
    default_dim_others: float = 1.0


PRESETS: Dict[str, ViewPreset] = {
    "all": ViewPreset(
        name="all",
        title="Full Stackup View",
        description="Top/Bottom copper, pours, pads, vias, solder mask, silkscreen, mechanical & board outline",
        layers=(
            "OUTLINE",
            "BOT_POUR",
            "BOT_COPPER",
            "TOP_POUR",
            "TOP_COPPER",
            "PADS",
            "VIAS",
            "TOP_SOLDER_MASK",
            "TOP_SILK",
            "MECHANICAL",
        ),
    ),
    "smt_stencil": ViewPreset(
        name="smt_stencil",
        title="SMT Stencil & Mask Inspection (Copper + GTS + GTP + Holes)",
        description="Inspect pad copper vs GTS solder mask expansion vs GTP paste stencil windows & layer-9 GTA mistakes",
        layers=(
            "OUTLINE",
            "TOP_COPPER",
            "PADS",
            "TOP_SOLDER_MASK",
            "TOP_PASTE_MASK",
            "TOP_ASSEMBLY",
            "VIAS",
        ),
        show_assembly_warning=True,
    ),
    "silk_check": ViewPreset(
        name="silk_check",
        title="Silkscreen Clearance Check (GTO + GTS Openings + Outline)",
        description="Check silkscreen strokes and designators against exposed solder mask openings",
        layers=(
            "OUTLINE",
            "PADS",
            "TOP_SOLDER_MASK",
            "TOP_SILK",
            "BOT_SILK",
            "VIAS",
        ),
    ),
    "fpc_stiffener": ViewPreset(
        name="fpc_stiffener",
        title="FPC Stiffener Edge & 0.8mm Danger Zone (GME + Copper + Pads + Holes)",
        description="Highlights mechanical stiffener boundary with 0.8mm red warning band against components and pads",
        layers=(
            "OUTLINE",
            "MECHANICAL",
            "BOT_COPPER",
            "TOP_COPPER",
            "PADS",
            "VIAS",
            "TOP_SILK",
        ),
        show_stiffener_danger=True,
    ),
    "copper_top": ViewPreset(
        name="copper_top",
        title="Top Copper Only (Shift+S Top)",
        description="Isolated Top copper tracks, pours, pads, vias, and board outline",
        layers=(
            "OUTLINE",
            "TOP_POUR",
            "TOP_COPPER",
            "PADS_TOP",
            "VIAS",
        ),
    ),
    "copper_bot": ViewPreset(
        name="copper_bot",
        title="Bottom Copper Only (Shift+S Bottom)",
        description="Isolated Bottom copper tracks, pours, pads, vias, and board outline",
        layers=(
            "OUTLINE",
            "BOT_POUR",
            "BOT_COPPER",
            "PADS_BOT",
            "VIAS",
        ),
    ),
}


def get_preset(name: str) -> ViewPreset:
    key = (name or "all").strip().lower()
    if key not in PRESETS:
        raise ValueError(f"Unknown view preset '{name}'. Valid presets: {sorted(PRESETS.keys())}")
    return PRESETS[key]
