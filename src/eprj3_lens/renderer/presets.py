"""Engineer-grade CAD color palettes, free layer specs, halo/annotation parsers, and view presets."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

RGBA = Tuple[int, int, int, int]

# Dark CAD canvas background & UI chrome
CANVAS_BG: RGBA = (14, 17, 23, 255)        # #0E1117 deep slate
BOARD_SUBSTRATE: RGBA = (22, 31, 40, 255)  # subtle PCB body tint inside outline
GRID_MINOR: RGBA = (32, 40, 52, 255)
GRID_MAJOR: RGBA = (52, 66, 84, 255)
RULER_BG: RGBA = (10, 13, 18, 235)
RULER_FG: RGBA = (210, 222, 236, 255)

# Authentic EDA / Gerber layer colors (RGBA)
LAYER_COLORS: Dict[str, RGBA] = {
    "OUTLINE": (240, 72, 235, 255),          # Crisp magenta board edge (GKO)
    "BOT_POUR": (35, 95, 200, 115),          # Translucent royal blue bottom pour
    "BOT_COPPER": (52, 132, 255, 215),       # Bright blue bottom copper (GBL)
    "INNER1_POUR": (35, 165, 110, 115),      # Translucent teal-emerald Inner1 pour (L15 / G1)
    "INNER1_COPPER": (52, 210, 145, 215),    # Vivid mint-emerald Inner1 copper (L15 / G1)
    "INNER2_POUR": (185, 130, 35, 115),      # Translucent amber-gold Inner2 pour (L16 / G2)
    "INNER2_COPPER": (230, 168, 52, 215),    # Bright gold Inner2 copper (L16 / G2)
    "TOP_POUR": (195, 45, 55, 115),          # Translucent crimson top pour
    "TOP_COPPER": (235, 68, 68, 225),        # Vivid red top copper (GTL)
    "TOP_PAD": (255, 102, 74, 240),          # Warm coral-red top pad
    "BOT_PAD": (78, 162, 255, 235),          # Sky blue bottom pad
    "MULTI_PAD": (245, 198, 68, 245),        # Gold-amber PTH pad
    "VIA_RING": (210, 218, 228, 235),        # Silver-white via annular ring
    "DRILL_HOLE": (10, 12, 16, 255),         # Pitch-black drill hole (DRL)
    "TOP_SOLDER_MASK": (155, 89, 255, 130),  # Translucent violet GTS opening
    "BOT_SOLDER_MASK": (118, 92, 255, 145),  # Translucent indigo GBS opening
    "TOP_PASTE_MASK": (102, 240, 218, 175),  # High-contrast mint-cyan GTP stencil
    "BOT_PASTE_MASK": (70, 205, 195, 165),   # Teal GBP stencil
    "TOP_ASSEMBLY": (255, 165, 0, 160),      # Warning amber for layer 9 GTA
    "BOT_ASSEMBLY": (230, 140, 40, 150),
    "TOP_SILK": (255, 224, 92, 245),         # Crisp yellow-white GTO silkscreen
    "BOT_SILK": (110, 235, 145, 235),        # Mint green GBO silkscreen
    "MECHANICAL": (45, 220, 165, 245),       # Emerald mechanical / stiffener outline (GME)
    "STIFFENER_FILL": (45, 220, 165, 48),    # Translucent stiffener body
    "STIFFENER_DANGER": (255, 48, 72, 115),  # 0.8mm red danger band along stiffener edge
    "KEEPOUT": (255, 90, 40, 95),
    "DOCUMENT": (110, 185, 235, 150),
}

# High-contrast fluorescent palette for GND / net copper islands
ISLAND_FLUORESCENT_PALETTE: List[RGBA] = [
    (0, 255, 168, 215),   # Neon Mint
    (255, 42, 168, 225),  # Hot Magenta
    (255, 214, 0, 225),   # Electric Yellow
    (0, 200, 255, 225),   # Cyan Laser
    (255, 112, 0, 225),   # Neon Orange
    (184, 92, 255, 225),  # Ultraviolet
    (160, 255, 40, 225),  # Acid Lime
]

# Highlight palette when highlighting multiple specific nets
NET_HIGHLIGHT_PALETTE: List[RGBA] = [
    (0, 255, 196, 255),   # Net 1: Electric Cyan-Mint
    (255, 218, 36, 255),  # Net 2: Vivid Gold
    (255, 72, 196, 255),  # Net 3: Neon Pink
    (96, 192, 255, 255),  # Net 4: Sky Laser
    (168, 255, 64, 255),  # Net 5: Lime
]

# XOR / Onion diff colors (Source A vs Source B)
DIFF_MATCH_COLOR: RGBA = (52, 210, 130, 185)       # Emerald: A == B
DIFF_SOURCE_ONLY: RGBA = (255, 36, 178, 245)       # Piercing Magenta: A only (missing in B)
DIFF_GERBER_ONLY: RGBA = (255, 168, 0, 245)        # Bright Amber-Orange: B only (extra in B)

# Alias map from shorthand Gerber/EDA layer tokens -> canonical compositor tokens
LAYER_TOKEN_ALIASES: Dict[str, List[str]] = {
    "GKO": ["OUTLINE"],
    "OUTLINE": ["OUTLINE"],
    "GME": ["MECHANICAL"],
    "MECHANICAL": ["MECHANICAL"],
    "STIFFENER": ["MECHANICAL"],
    "STIFFENER_DANGER": ["STIFFENER_DANGER"],
    "GTL": ["TOP_POUR", "TOP_COPPER", "PADS_TOP"],
    "TOP": ["TOP_POUR", "TOP_COPPER", "PADS_TOP"],
    "TOP_COPPER": ["TOP_COPPER"],
    "TOP_POUR": ["TOP_POUR"],
    "GBL": ["BOT_POUR", "BOT_COPPER", "PADS_BOT"],
    "BOT": ["BOT_POUR", "BOT_COPPER", "PADS_BOT"],
    "BOT_COPPER": ["BOT_COPPER"],
    "BOT_POUR": ["BOT_POUR"],
    "G1": ["INNER1_POUR", "INNER1_COPPER"],
    "IN1": ["INNER1_POUR", "INNER1_COPPER"],
    "INNER1": ["INNER1_POUR", "INNER1_COPPER"],
    "G2": ["INNER2_POUR", "INNER2_COPPER"],
    "IN2": ["INNER2_POUR", "INNER2_COPPER"],
    "INNER2": ["INNER2_POUR", "INNER2_COPPER"],
    "PADS": ["PADS"],
    "PADS_TOP": ["PADS_TOP"],
    "PADS_BOT": ["PADS_BOT"],
    "GTS": ["TOP_SOLDER_MASK"],
    "TOP_SOLDER_MASK": ["TOP_SOLDER_MASK"],
    "GBS": ["BOT_SOLDER_MASK"],
    "BOT_SOLDER_MASK": ["BOT_SOLDER_MASK"],
    "GTP": ["TOP_PASTE_MASK"],
    "TOP_PASTE_MASK": ["TOP_PASTE_MASK"],
    "GBP": ["BOT_PASTE_MASK"],
    "BOT_PASTE_MASK": ["BOT_PASTE_MASK"],
    "GTA": ["TOP_ASSEMBLY"],
    "TOP_ASSEMBLY": ["TOP_ASSEMBLY"],
    "GBA": ["BOT_ASSEMBLY"],
    "BOT_ASSEMBLY": ["BOT_ASSEMBLY"],
    "GTO": ["TOP_SILK"],
    "TOP_SILK": ["TOP_SILK"],
    "GBO": ["BOT_SILK"],
    "BOT_SILK": ["BOT_SILK"],
    "DRL": ["VIAS"],
    "DRILL": ["VIAS"],
    "VIAS": ["VIAS"],
}

# Canonical draw order (bottom-most to top-most)
CANONICAL_DRAW_ORDER: Tuple[str, ...] = (
    "MECHANICAL",
    "STIFFENER_DANGER",
    "BOT_POUR",
    "BOT_COPPER",
    "INNER2_POUR",
    "INNER2_COPPER",
    "INNER1_POUR",
    "INNER1_COPPER",
    "TOP_POUR",
    "TOP_COPPER",
    "PADS",
    "PADS_BOT",
    "PADS_TOP",
    "BOT_SOLDER_MASK",
    "TOP_SOLDER_MASK",
    "BOT_PASTE_MASK",
    "TOP_PASTE_MASK",
    "BOT_ASSEMBLY",
    "TOP_ASSEMBLY",
    "VIAS",
    "BOT_SILK",
    "TOP_SILK",
    "OUTLINE",
)


def parse_layer_spec(spec: str) -> Dict[str, float]:
    """Parse free layer composition spec like 'GTL:0.85,GBL:0.35,GTS:0.55,DRL:1.0'.

    Returns dict of canonical layer token -> opacity factor in [0.05, 1.0].
    """
    out: Dict[str, float] = {}
    for raw_item in (spec or "").split(","):
        item = raw_item.strip()
        if not item:
            continue
        if ":" in item:
            tok_raw, op_raw = item.split(":", 1)
            try:
                opacity = max(0.05, min(1.0, float(op_raw.strip())))
            except ValueError as exc:
                raise ValueError(f"Invalid opacity in layer spec '{item}'") from exc
        else:
            tok_raw = item
            opacity = 1.0
        key = tok_raw.strip().upper()
        if key not in LAYER_TOKEN_ALIASES:
            valid = sorted(LAYER_TOKEN_ALIASES.keys())
            raise ValueError(f"Unknown layer token '{tok_raw}'. Valid tokens: {valid}")
        for canon in LAYER_TOKEN_ALIASES[key]:
            out[canon] = opacity
    return out


def parse_halo_spec(spec: Optional[str]) -> Dict[str, float]:
    """Parse deterministic geometric offset halo spec.

    Supports both ``kind:mm`` (e.g. ``pad:0.15,mask:0.15,outline:0.35,stiffener:0.80``)
    and ``kind:[+-]mm[:#hexcolor]`` (e.g. ``outline:-0.5:#ff5252,mask:+0.15:#00e5ff``).
    """
    out: Dict[str, float] = {}
    if not spec:
        return out
    for raw_item in spec.split(","):
        item = raw_item.strip()
        if not item:
            continue
        if ":" not in item:
            raise ValueError(f"Halo item '{item}' must be 'kind:mm' or 'kind:mm:#hexcolor', e.g. 'pad:0.15'")
        parts = [p.strip() for p in item.split(":")]
        if len(parts) < 2 or len(parts) > 3:
            raise ValueError(f"Halo item '{item}' must be 'kind:mm' or 'kind:mm:#hexcolor'")
        kind, val = parts[0], parts[1]
        k = kind.lower()
        if k not in ("pad", "mask", "outline", "stiffener", "via"):
            raise ValueError(f"Unknown halo kind '{kind}'. Supported: pad, mask, outline, stiffener, via")
        if len(parts) == 3 and parts[2] and not parts[2].startswith("#"):
            raise ValueError(f"Invalid halo color '{parts[2]}' in '{item}'; expected '#rrggbb'")
        out[k] = max(0.01, abs(float(val)))
    return out


VALID_ANNOTATIONS: Set[str] = {"pin1", "pin_num", "net", "refdes", "cpl_arrow", "gto_strokes"}


def parse_annotate_spec(spec: Optional[str]) -> Set[str]:
    """Parse pure-fact annotation spec like 'pin1,pin_num,net,refdes,cpl_arrow,gto_strokes' or 'none'."""
    if not spec:
        return set()
    out: Set[str] = set()
    for raw_item in spec.split(","):
        k = raw_item.strip().lower()
        if not k:
            continue
        if k in ("none", "off"):
            return set()
        if k == "all":
            return set(VALID_ANNOTATIONS)
        if k not in VALID_ANNOTATIONS:
            raise ValueError(f"Unknown annotation '{raw_item}'. Valid: {sorted(VALID_ANNOTATIONS)} or 'none'")
        out.add(k)
    return out


@dataclass(frozen=True)
class ViewPreset:
    name: str
    title: str
    description: str
    layers: Tuple[str, ...]
    show_stiffener_danger: bool = False
    show_assembly_warning: bool = False
    default_dim_others: float = 1.0

    def to_layer_opacity_map(self) -> Dict[str, float]:
        m = {tok: 1.0 for tok in self.layers}
        if self.show_stiffener_danger:
            m["STIFFENER_DANGER"] = 1.0
        return m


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
    "top_check": ViewPreset(
        name="top_check",
        title="Top Side Inspection (GTL + GTS + GTP + GTO + Holes)",
        description="Inspect top copper, GTS top solder mask openings, GTP top paste stencil, GTO top silkscreen & drills",
        layers=(
            "OUTLINE",
            "TOP_POUR",
            "TOP_COPPER",
            "PADS_TOP",
            "TOP_SOLDER_MASK",
            "TOP_PASTE_MASK",
            "TOP_SILK",
            "VIAS",
        ),
    ),
    "bottom_check": ViewPreset(
        name="bottom_check",
        title="Bottom Side Inspection (GBL + GBS + GBO + Holes)",
        description="Inspect bottom copper, GBS bottom solder mask openings, GBO bottom silkscreen & drills",
        layers=(
            "OUTLINE",
            "BOT_POUR",
            "BOT_COPPER",
            "PADS_BOT",
            "BOT_SOLDER_MASK",
            "BOT_PASTE_MASK",
            "BOT_SILK",
            "VIAS",
        ),
    ),
    "fpc_stiffener": ViewPreset(
        name="fpc_stiffener",
        title="FPC Stiffener Edge & 0.8mm Reference Band (GME + Copper + Pads + Holes)",
        description="Highlights mechanical stiffener boundary with 0.8mm warning band against components and pads",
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
