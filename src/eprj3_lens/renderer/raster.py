"""High-speed offline engineer-grade PCB microscope raster renderer (Pillow + NumPy + Shapely).

Produces 100-300 ms crisp CAD-grade PNGs without launching any desktop GUI.
Supports all 5 static engineer observation modes:
  1. Layer preset perspective (smt_stencil, silk_check, fpc_stiffener, copper_top, copper_bot, all)
  2. Net highlighting with background copper dimming (--highlight-nets, --dim-others)
  3. Ground/net copper island fluorescent coloring (--color-by-island)
  4. Component/net/bbox microscope focus + mm ruler, grid, non-overlapping pin/net labels & callouts
  5. Source (.epcb2) vs Real Gerber (.zip) pixelwise XOR diff perspective
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import LineString, Polygon

from ..analysis import IslandAnalysisResult, analyze_net_islands
from ..models import BBox, BoardModel, FabPack, GerberLayer, Pad, Point2D
from ..spatial import (
    bbox_intersects,
    fill_to_polygon,
    pad_to_polygon,
    pour_to_polygons,
    resolve_focus_bbox,
)
from .presets import (
    BOARD_SUBSTRATE,
    CANVAS_BG,
    DIFF_GERBER_ONLY,
    DIFF_MATCH_COLOR,
    DIFF_SOURCE_ONLY,
    GRID_MAJOR,
    GRID_MINOR,
    ISLAND_FLUORESCENT_PALETTE,
    LAYER_COLORS,
    NET_HIGHLIGHT_PALETTE,
    RULER_BG,
    RULER_FG,
    RGBA,
    ViewPreset,
    get_preset,
)


@dataclass
class Annotation:
    """Engineer measurement / defect callout rendered on top of the view."""
    x_mm: float
    y_mm: float
    label: str
    severity: str = "ERROR"  # ERROR, WARNING, INFO
    x2_mm: Optional[float] = None  # optional leader target or measurement endpoint
    y2_mm: Optional[float] = None


@dataclass
class RenderOptions:
    preset: str = "all"
    focus_component: Optional[str] = None
    focus_net: Optional[str] = None
    focus_bbox: Optional[BBox] = None
    margin_mm: float = 2.0
    scale_px_per_mm: Optional[float] = None  # auto-fit if None
    max_width: int = 1800
    max_height: int = 1400
    min_width: int = 900
    highlight_nets: List[str] = field(default_factory=list)
    dim_others: float = 0.15
    color_by_island: Optional[str] = None
    island_layer: int = 2  # default bottom GND plane
    diff_gerber_layer: Optional[str] = None  # e.g. "GTP", "GTS", "GTL", "GBL"
    overlay: Optional[str] = None  # "ir_drop" or "return_path"
    overlay_net: Optional[str] = None  # rail net for ir_drop or signal net for return_path
    overlay_current_a: float = 1.5
    overlay_voltage_v: float = 5.0
    overlay_copper: str = "1oz"
    overlay_substrate: str = "FR4"
    overlay_source: Optional[str] = None
    overlay_sink: Optional[str] = None
    overlay_ref_net: str = "GND"
    overlay_signal_layer: Optional[int] = None
    overlay_ref_layer: Optional[int] = None
    overlay_grid_pitch_mm: float = 0.15
    show_grid: bool = True
    show_labels: bool = True
    show_legend: bool = True
    title_override: Optional[str] = None


@dataclass
class RenderResult:
    output_path: Optional[str]
    width_px: int
    height_px: int
    window_bbox_mm: BBox
    scale_px_per_mm: float
    render_time_ms: float
    focus_label: str
    preset: str
    island_report: Optional[Dict[str, Any]] = None
    diff_stats: Optional[Dict[str, Any]] = None
    physics_report: Optional[Dict[str, Any]] = None


# --- Font loader (uses Windows Consolas / Segoe UI / DejaVu if available, clean fallback) ---

_FONT_CACHE: Dict[Tuple[int, bool], ImageFont.ImageFont] = {}


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = (
        [
            r"C:\Windows\Fonts\consolab.ttf",
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        ]
        if bold
        else [
            r"C:\Windows\Fonts\consola.ttf",
            r"C:\Windows\Fonts\segoeui.ttf",
            r"C:\Windows\Fonts\arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        ]
    )
    font = None
    for path in candidates:
        if Path(path).is_file():
            try:
                font = ImageFont.truetype(path, size=size)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _dim_rgba(c: RGBA, factor: float) -> RGBA:
    f = max(0.05, min(1.0, factor))
    return (int(c[0] * (0.35 + 0.65 * f)), int(c[1] * (0.35 + 0.65 * f)), int(c[2] * (0.35 + 0.65 * f)), max(18, int(c[3] * f)))


class _Viewport:
    """Maps Y-up board mm coordinates to Y-down image pixel coordinates."""

    def __init__(
        self,
        bbox: BBox,
        scale: float,
        pad_left: int = 58,
        pad_top: int = 56,
        pad_right: int = 24,
        pad_bottom: int = 52,
    ) -> None:
        self.bbox = bbox
        self.scale = scale
        self.pad_left = pad_left
        self.pad_top = pad_top
        self.pad_right = pad_right
        self.pad_bottom = pad_bottom
        self.content_w = max(200, int(math.ceil((bbox[2] - bbox[0]) * scale)))
        self.content_h = max(200, int(math.ceil((bbox[3] - bbox[1]) * scale)))
        self.width = self.content_w + pad_left + pad_right
        self.height = self.content_h + pad_top + pad_bottom

    def to_px(self, x_mm: float, y_mm: float) -> Tuple[float, float]:
        px = self.pad_left + (x_mm - self.bbox[0]) * self.scale
        py = self.pad_top + (self.bbox[3] - y_mm) * self.scale
        return (px, py)

    def ring_to_px(self, pts: Sequence[Point2D]) -> List[Tuple[float, float]]:
        x0, y1, s, pl, pt = self.bbox[0], self.bbox[3], self.scale, self.pad_left, self.pad_top
        return [(pl + (x - x0) * s, pt + (y1 - y) * s) for x, y in pts]

    def len_px(self, mm: float) -> float:
        return mm * self.scale


class _LabelPlacer:
    """Fast 2D collision-avoiding label placer so annotations never overlap."""

    def __init__(self, width: int, height: int, margin: int = 4) -> None:
        self.width = width
        self.height = height
        self.margin = margin
        self.boxes: List[Tuple[int, int, int, int]] = []

    def reserve(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.boxes.append((x1 - self.margin, y1 - self.margin, x2 + self.margin, y2 + self.margin))

    def try_place(
        self,
        cx: float,
        cy: float,
        w: int,
        h: int,
        offsets: Optional[List[Tuple[int, int]]] = None,
    ) -> Optional[Tuple[int, int, int, int]]:
        if offsets is None:
            offsets = [
                (0, 0),
                (0, -h - 6),
                (0, h + 6),
                (w // 2 + 10, -h // 2 - 4),
                (-w // 2 - 10, -h // 2 - 4),
                (w // 2 + 12, h // 2 + 6),
                (-w // 2 - 12, h // 2 + 6),
                (0, -2 * h - 10),
                (0, 2 * h + 10),
            ]
        for ox, oy in offsets:
            x1 = int(cx - w / 2 + ox)
            y1 = int(cy - h / 2 + oy)
            x2 = x1 + w
            y2 = y1 + h
            if x1 < 60 or y1 < 58 or x2 > self.width - 14 or y2 > self.height - 54:
                continue
            hit = False
            for bx1, by1, bx2, by2 in self.boxes:
                if not (x2 < bx1 or x1 > bx2 or y2 < by1 or y1 > by2):
                    hit = True
                    break
            if not hit:
                self.reserve(x1, y1, x2, y2)
                return (x1, y1, x2, y2)
        return None


def _draw_shapely_polygon(
    draw: ImageDraw.ImageDraw,
    vp: _Viewport,
    poly: Polygon,
    fill: Optional[RGBA] = None,
    outline: Optional[RGBA] = None,
    outline_width: int = 1,
) -> None:
    if poly.is_empty:
        return
    if poly.geom_type == "MultiPolygon":
        for g in poly.geoms:
            _draw_shapely_polygon(draw, vp, g, fill=fill, outline=outline, outline_width=outline_width)
        return
    if poly.geom_type != "Polygon":
        return

    ext = vp.ring_to_px(list(poly.exterior.coords))
    if len(ext) < 3:
        return

    if not poly.interiors:
        if fill is not None:
            draw.polygon(ext, fill=fill)
        if outline is not None:
            draw.line(ext + [ext[0]], fill=outline, width=outline_width, joint="curve")
    else:
        # Polygon with holes: rasterize onto a tight local mask to punch holes cleanly!
        xs = [p[0] for p in ext]
        ys = [p[1] for p in ext]
        x0 = max(0, int(math.floor(min(xs))) - 1)
        y0 = max(0, int(math.floor(min(ys))) - 1)
        x1 = min(vp.width, int(math.ceil(max(xs))) + 2)
        y1 = min(vp.height, int(math.ceil(max(ys))) + 2)
        if x1 <= x0 or y1 <= y0:
            return
        if fill is not None:
            mask = Image.new("L", (x1 - x0, y1 - y0), 0)
            md = ImageDraw.Draw(mask)
            md.polygon([(px - x0, py - y0) for px, py in ext], fill=255)
            for hole in poly.interiors:
                hp = vp.ring_to_px(list(hole.coords))
                if len(hp) >= 3:
                    md.polygon([(px - x0, py - y0) for px, py in hp], fill=0)
            # Composite fill color through mask onto target image via bitmap
            draw.bitmap((x0, y0), mask, fill=fill)
        if outline is not None:
            draw.line(ext + [ext[0]], fill=outline, width=outline_width)
            for hole in poly.interiors:
                hp = vp.ring_to_px(list(hole.coords))
                if len(hp) >= 3:
                    draw.line(hp + [hp[0]], fill=outline, width=max(1, outline_width))


def _draw_thick_segment(
    draw: ImageDraw.ImageDraw,
    vp: _Viewport,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    width_mm: float,
    color: RGBA,
) -> None:
    p1 = vp.to_px(x1, y1)
    p2 = vp.to_px(x2, y2)
    w_px = max(1, int(round(vp.len_px(width_mm))))
    draw.line([p1, p2], fill=color, width=w_px)
    if w_px >= 3:
        r = w_px / 2.0
        draw.ellipse([p1[0] - r, p1[1] - r, p1[0] + r, p1[1] + r], fill=color)
        draw.ellipse([p2[0] - r, p2[1] - r, p2[0] + r, p2[1] + r], fill=color)


def _draw_polyline(
    draw: ImageDraw.ImageDraw,
    vp: _Viewport,
    pts: Sequence[Point2D],
    width_mm: float,
    color: RGBA,
) -> None:
    if len(pts) < 2:
        return
    px_pts = vp.ring_to_px(pts)
    w_px = max(1, int(round(vp.len_px(width_mm))))
    draw.line(px_pts, fill=color, width=w_px, joint="curve")


def _rasterize_binary_mask_source(
    board: BoardModel, vp: _Viewport, layer_role: str
) -> np.ndarray:
    """Rasterize expected manufacturing geometry from .epcb2 for a given Gerber role (GTP/GTS/GTL/GBL/GTO)."""
    role = layer_role.upper()
    img = Image.new("L", (vp.width, vp.height), 0)
    draw = ImageDraw.Draw(img)
    win = vp.bbox

    if role in ("GTL", "GBL"):
        lid = 1 if role == "GTL" else 2
        # Pours
        for pour in board.pours:
            if pour.layer_id == lid:
                for poly in pour_to_polygons(pour):
                    if bbox_intersects(poly.bounds, win):
                        _draw_shapely_polygon(draw, vp, poly, fill=255)  # type: ignore[arg-type]
        # Fills
        for fill in board.fills:
            if fill.layer_id == lid:
                g = fill_to_polygon(fill)
                if g is not None and bbox_intersects(g.bounds, win):
                    _draw_shapely_polygon(draw, vp, g, fill=255)  # type: ignore[arg-type]
        # Tracks
        for tr in board.tracks:
            if tr.layer_id == lid:
                tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
                if bbox_intersects(tb, win):
                    _draw_thick_segment(draw, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, 255)  # type: ignore[arg-type]
        # Pads
        for p in board.pads:
            if p.layer_id in (lid, 12):
                pg = pad_to_polygon(p)
                if bbox_intersects(pg.bounds, win):
                    _draw_shapely_polygon(draw, vp, pg, fill=255)  # type: ignore[arg-type]
        # Vias
        for v in board.vias:
            r = v.outer_diameter / 2.0
            if bbox_intersects((v.cx - r, v.cy - r, v.cx + r, v.cy + r), win):
                cx, cy = vp.to_px(v.cx, v.cy)
                rp = vp.len_px(r)
                draw.ellipse([cx - rp, cy - rp, cx + rp, cy + rp], fill=255)

    elif role in ("GTP", "GBP"):
        pad_lid = 1 if role == "GTP" else 2
        paste_lid = 7 if role == "GTP" else 8
        # Collect explicit layer 7/8 FILL polygons first (in EasyEDA Pro, POLYGON pads
        # with topPasteExpansion=None defer to explicit L7/L8 paste windows when present)
        from shapely.ops import unary_union as _uu

        explicit_geoms = []
        for fill in board.fills:
            if fill.layer_id == paste_lid:
                g = fill_to_polygon(fill)
                if g is not None:
                    explicit_geoms.append(g)
                    if bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(draw, vp, g, fill=255)  # type: ignore[arg-type]
        explicit_union = _uu(explicit_geoms) if explicit_geoms else None

        # Auto-paste SMD pads (where paste not disabled)
        for p in board.pads:
            if p.layer_id == pad_lid and p.is_smd and not p.paste_disabled:
                exp = p.top_paste_expansion if pad_lid == 1 else p.bot_paste_expansion
                pg = pad_to_polygon(p, expansion_mm=exp or 0.0)
                if p.shape == "POLYGON" and exp is None and explicit_union is not None and explicit_union.intersects(pg):
                    continue
                if bbox_intersects(pg.bounds, win):
                    _draw_shapely_polygon(draw, vp, pg, fill=255)  # type: ignore[arg-type]

    elif role in ("GTS", "GBS"):
        pad_lid = 1 if role == "GTS" else 2
        mask_lid = 5 if role == "GTS" else 6
        for p in board.pads:
            if p.layer_id in (pad_lid, 12):
                exp = p.top_solder_expansion if pad_lid == 1 else p.bot_solder_expansion
                if exp is not None and exp < -5.0:
                    continue
                pg = pad_to_polygon(p, expansion_mm=(exp if exp is not None else 0.0508))
                if bbox_intersects(pg.bounds, win):
                    _draw_shapely_polygon(draw, vp, pg, fill=255)  # type: ignore[arg-type]
        for fill in board.fills:
            if fill.layer_id == mask_lid:
                g = fill_to_polygon(fill)
                if g is not None and bbox_intersects(g.bounds, win):
                    _draw_shapely_polygon(draw, vp, g, fill=255)  # type: ignore[arg-type]

    elif role in ("GTO", "GBO"):
        silk_lid = 3 if role == "GTO" else 4
        for poly in board.polys:
            if poly.layer_id == silk_lid and len(poly.points) >= 2:
                _draw_polyline(draw, vp, poly.points, max(0.12, poly.width), 255)  # type: ignore[arg-type]
        for fill in board.fills:
            if fill.layer_id == silk_lid:
                g = fill_to_polygon(fill)
                if g is not None and bbox_intersects(g.bounds, win):
                    _draw_shapely_polygon(draw, vp, g, fill=255)  # type: ignore[arg-type]

    return np.array(img, dtype=np.uint8) > 127


def _rasterize_binary_mask_gerber(gerber: GerberLayer, vp: _Viewport) -> np.ndarray:
    """Rasterize a parsed RS-274X GerberLayer onto the exact same viewport grid."""
    img = Image.new("L", (vp.width, vp.height), 0)
    draw = ImageDraw.Draw(img)
    win = vp.bbox

    for prim in gerber.primitives:
        val = 255 if prim.polarity else 0
        if prim.kind == "circle":
            r = prim.radius
            if not bbox_intersects((prim.cx - r, prim.cy - r, prim.cx + r, prim.cy + r), win):
                continue
            cx, cy = vp.to_px(prim.cx, prim.cy)
            rp = max(0.5, vp.len_px(r))
            draw.ellipse([cx - rp, cy - rp, cx + rp, cy + rp], fill=val)
        elif prim.kind == "polygon" and len(prim.points) >= 3:
            xs = [p[0] for p in prim.points]
            ys = [p[1] for p in prim.points]
            if not bbox_intersects((min(xs), min(ys), max(xs), max(ys)), win):
                continue
            px_pts = vp.ring_to_px(prim.points)
            draw.polygon(px_pts, fill=val)
        elif prim.kind in ("line", "arc") and len(prim.points) >= 2:
            xs = [p[0] for p in prim.points]
            ys = [p[1] for p in prim.points]
            hw = prim.width / 2.0 + 0.05
            if not bbox_intersects((min(xs) - hw, min(ys) - hw, max(xs) + hw, max(ys) + hw), win):
                continue
            w_px = max(1, int(round(vp.len_px(max(0.05, prim.width)))))
            px_pts = vp.ring_to_px(prim.points)
            draw.line(px_pts, fill=val, width=w_px, joint="curve")
            if w_px >= 3:
                r = w_px / 2.0
                for p in (px_pts[0], px_pts[-1]):
                    draw.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=val)

    return np.array(img, dtype=np.uint8) > 127


def _choose_grid_step(span_mm: float) -> Tuple[float, float]:
    """Return (minor_step_mm, major_step_mm) appropriate for the viewport span."""
    if span_mm <= 4.0:
        return (0.25, 1.0)
    if span_mm <= 10.0:
        return (0.5, 2.0)
    if span_mm <= 25.0:
        return (1.0, 5.0)
    if span_mm <= 60.0:
        return (2.0, 10.0)
    return (5.0, 20.0)


def _draw_grid_and_axes(img: Image.Image, vp: _Viewport) -> None:
    draw = ImageDraw.Draw(img, "RGBA")
    x0, y0, x1, y1 = vp.bbox
    span = max(x1 - x0, y1 - y0)
    minor, major = _choose_grid_step(span)
    font_axis = _load_font(11, bold=False)

    # Vertical grid lines
    gx = math.floor(x0 / minor) * minor
    while gx <= x1 + 1e-6:
        if x0 <= gx <= x1:
            is_maj = abs(round(gx / major) * major - gx) < minor * 0.15
            px, _ = vp.to_px(gx, y0)
            draw.line([(px, vp.pad_top), (px, vp.height - vp.pad_bottom)], fill=GRID_MAJOR if is_maj else GRID_MINOR, width=1)
            if is_maj:
                lbl = f"{gx:.1f}" if major < 1.0 else f"{gx:.0f}"
                draw.text((px - 10, vp.height - vp.pad_bottom + 6), lbl, fill=RULER_FG, font=font_axis)
        gx += minor

    # Horizontal grid lines
    gy = math.floor(y0 / minor) * minor
    while gy <= y1 + 1e-6:
        if y0 <= gy <= y1:
            is_maj = abs(round(gy / major) * major - gy) < minor * 0.15
            _, py = vp.to_px(x0, gy)
            draw.line([(vp.pad_left, py), (vp.width - vp.pad_right, py)], fill=GRID_MAJOR if is_maj else GRID_MINOR, width=1)
            if is_maj:
                lbl = f"{gy:.1f}" if major < 1.0 else f"{gy:.0f}"
                draw.text((8, py - 6), lbl, fill=RULER_FG, font=font_axis)
        gy += minor

    # Viewport frame border
    draw.rectangle(
        [vp.pad_left, vp.pad_top, vp.width - vp.pad_right, vp.height - vp.pad_bottom],
        outline=(75, 92, 114, 255),
        width=1,
    )
    draw.text((8, vp.height - vp.pad_bottom + 6), "mm", fill=(130, 155, 185, 255), font=font_axis)


def _draw_scale_bar(draw: ImageDraw.ImageDraw, vp: _Viewport) -> None:
    """Draw a crisp engineering millimeter scale bar in the bottom-left inside canvas."""
    target_px = 140.0
    raw_mm = target_px / vp.scale
    nice_steps = [0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0]
    bar_mm = min(nice_steps, key=lambda v: abs(v - raw_mm))
    bar_px = int(round(bar_mm * vp.scale))

    bx = vp.pad_left + 16
    by = vp.height - vp.pad_bottom - 22
    # Backing pill
    draw.rounded_rectangle([bx - 8, by - 18, bx + bar_px + 68, by + 10], radius=5, fill=(10, 14, 20, 220), outline=(80, 105, 130, 220), width=1)
    # Alternating segments
    draw.rectangle([bx, by - 2, bx + bar_px, by + 3], fill=(235, 245, 255, 255))
    draw.rectangle([bx + bar_px // 2, by - 2, bx + bar_px, by + 3], fill=(95, 195, 255, 255))
    draw.line([(bx, by - 6), (bx, by + 4)], fill=(235, 245, 255, 255), width=2)
    draw.line([(bx + bar_px, by - 6), (bx + bar_px, by + 4)], fill=(235, 245, 255, 255), width=2)
    font = _load_font(12, bold=True)
    lbl = f"{bar_mm:.1f} mm" if bar_mm < 1.0 else f"{bar_mm:.0f} mm"
    draw.text((bx + bar_px + 8, by - 9), lbl, fill=(235, 245, 255, 255), font=font)


def _draw_header_and_legend(
    img: Image.Image,
    vp: _Viewport,
    title: str,
    subtitle: str,
    legend_items: List[Tuple[str, RGBA]],
) -> None:
    draw = ImageDraw.Draw(img, "RGBA")
    # Header bar
    draw.rectangle([0, 0, vp.width, vp.pad_top - 2], fill=RULER_BG)
    draw.line([(0, vp.pad_top - 2), (vp.width, vp.pad_top - 2)], fill=(58, 76, 98, 255), width=1)
    font_title = _load_font(16, bold=True)
    font_sub = _load_font(12, bold=False)
    draw.text((14, 8), title, fill=(242, 248, 255, 255), font=font_title)
    draw.text((14, 31), subtitle, fill=(148, 174, 204, 255), font=font_sub)

    # Right-side scale badge in header
    scale_txt = f"eprj3-lens | {vp.scale:.1f} px/mm | {vp.bbox[2]-vp.bbox[0]:.1f}x{vp.bbox[3]-vp.bbox[1]:.1f} mm"
    tb = draw.textbbox((0, 0), scale_txt, font=font_sub)
    tw = tb[2] - tb[0]
    draw.text((vp.width - tw - 16, 18), scale_txt, fill=(118, 210, 255, 255), font=font_sub)

    _draw_scale_bar(draw, vp)

    if legend_items:
        font_leg = _load_font(11, bold=False)
        line_h = 18
        max_tw = 0
        for label, _ in legend_items:
            tb = draw.textbbox((0, 0), label, font=font_leg)
            max_tw = max(max_tw, tb[2] - tb[0])
        box_w = max_tw + 34
        box_h = len(legend_items) * line_h + 14
        lx = vp.width - vp.pad_right - box_w - 10
        ly = vp.pad_top + 10
        draw.rounded_rectangle(
            [lx, ly, lx + box_w, ly + box_h],
            radius=6,
            fill=(10, 14, 20, 224),
            outline=(74, 96, 124, 220),
            width=1,
        )
        for idx, (label, color) in enumerate(legend_items):
            iy = ly + 8 + idx * line_h
            sw_color = (color[0], color[1], color[2], 255)
            draw.rectangle([lx + 8, iy + 2, lx + 20, iy + 13], fill=sw_color, outline=(220, 230, 240, 180))
            draw.text((lx + 26, iy), label, fill=(230, 238, 248, 255), font=font_leg)


def _draw_annotations(
    img: Image.Image,
    vp: _Viewport,
    annotations: Sequence[Annotation],
    placer: _LabelPlacer,
) -> None:
    if not annotations:
        return
    draw = ImageDraw.Draw(img, "RGBA")
    font = _load_font(12, bold=True)

    sev_colors = {
        "ERROR": ((255, 48, 92, 245), (58, 12, 24, 235)),
        "WARNING": ((255, 196, 24, 245), (54, 40, 8, 235)),
        "INFO": ((72, 212, 255, 245), (12, 38, 56, 235)),
    }

    for ann in annotations:
        fg, bg = sev_colors.get(ann.severity.upper(), sev_colors["ERROR"])
        px, py = vp.to_px(ann.x_mm, ann.y_mm)
        # Draw target marker crosshair
        r = 7
        draw.ellipse([px - r, py - r, px + r, py + r], outline=fg, width=2)
        draw.line([(px - r - 4, py), (px + r + 4, py)], fill=fg, width=1)
        draw.line([(px, py - r - 4), (px, py + r + 4)], fill=fg, width=1)

        # Optional dimension / leader line to second point
        if ann.x2_mm is not None and ann.y2_mm is not None:
            px2, py2 = vp.to_px(ann.x2_mm, ann.y2_mm)
            draw.line([(px, py), (px2, py2)], fill=fg, width=2)
            draw.ellipse([px2 - 4, py2 - 4, px2 + 4, py2 + 4], fill=fg)

        tb = draw.textbbox((0, 0), ann.label, font=font)
        tw, th = tb[2] - tb[0] + 12, tb[3] - tb[1] + 8
        # Prefer placing offset from marker so we don't cover the defect itself
        if vp.scale >= 100.0:
            offsets = [
                (0, -165),
                (0, 165),
                (tw // 2 + 120, -140),
                (-tw // 2 - 120, -140),
                (tw // 2 + 120, 140),
                (-tw // 2 - 120, 140),
                (tw // 2 + 30, -th - 18),
                (-tw // 2 - 30, -th - 18),
            ]
        else:
            offsets = [
                (tw // 2 + 18, -th - 10),
                (-tw // 2 - 18, -th - 10),
                (tw // 2 + 18, th + 10),
                (-tw // 2 - 18, th + 10),
                (0, -th - 22),
                (0, th + 22),
                (tw // 2 + 24, 0),
                (-tw // 2 - 24, 0),
            ]
        box_pos = placer.try_place(px, py, tw, th, offsets=offsets)
        if box_pos is None:
            # Force-place clamped inside viewport for high-priority defect annotations
            x1 = max(vp.pad_left + 4, min(vp.width - vp.pad_right - tw - 4, int(px + 14)))
            y1 = max(vp.pad_top + 4, min(vp.height - vp.pad_bottom - th - 4, int(py - th - 10)))
            box_pos = (x1, y1, x1 + tw, y1 + th)

        x1, y1, x2, y2 = box_pos
        lx = x1 if x1 > px else (x2 if x2 < px else (x1 + x2) // 2)
        ly = y2 if y2 < py else (y1 if y1 > py else (y1 + y2) // 2)
        draw.line([(px, py), (lx, ly)], fill=fg, width=2)
        draw.rounded_rectangle([x1, y1, x2, y2], radius=4, fill=bg, outline=fg, width=2)
        draw.text((x1 + 6, y1 + 3), ann.label, fill=(255, 255, 255, 255), font=font)


def _build_thermal_lut() -> np.ndarray:
    """256x3 Inferno-inspired perceptually uniform RGB colormap LUT (zero matplotlib dep)."""
    stops = np.array([0.0, 0.22, 0.48, 0.75, 1.0], dtype=np.float64)
    colors = np.array(
        [
            [24, 24, 112],     # 0.00: deep royal indigo (0 mV / cool)
            [138, 28, 138],    # 0.22: electric violet-magenta
            [224, 58, 54],     # 0.48: crimson-coral
            [252, 166, 22],    # 0.75: glowing amber-orange
            [255, 252, 184],   # 1.00: incandescent yellow-white (peak drop/hotspot)
        ],
        dtype=np.float64,
    )
    xs = np.linspace(0.0, 1.0, 256)
    lut = np.zeros((256, 3), dtype=np.uint8)
    for ch in range(3):
        lut[:, ch] = np.clip(np.interp(xs, stops, colors[:, ch]), 0, 255).astype(np.uint8)
    return lut


_THERMAL_LUT: np.ndarray = _build_thermal_lut()


def _draw_dashed_polyline(
    draw: ImageDraw.ImageDraw,
    vp: _Viewport,
    pts: Sequence[Point2D],
    width_px: int,
    color: RGBA,
    dash_px: float = 12.0,
    gap_px: float = 7.0,
) -> None:
    """Draw a clean dashed polyline in screen pixel coordinates."""
    if len(pts) < 2:
        return
    px_pts = vp.ring_to_px(pts)
    drawing = True
    rem = dash_px
    for i in range(len(px_pts) - 1):
        x0, y0 = px_pts[i]
        x1, y1 = px_pts[i + 1]
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < 1e-4:
            continue
        pos = 0.0
        while pos < seg_len:
            step = min(rem, seg_len - pos)
            t0 = pos / seg_len
            t1 = (pos + step) / seg_len
            if drawing:
                p_a = (x0 + (x1 - x0) * t0, y0 + (y1 - y0) * t0)
                p_b = (x0 + (x1 - x0) * t1, y0 + (y1 - y0) * t1)
                draw.line([p_a, p_b], fill=color, width=width_px)
            pos += step
            rem -= step
            if rem <= 1e-4:
                drawing = not drawing
                rem = dash_px if drawing else gap_px


def _render_grid_array_onto_viewport(
    vp: _Viewport,
    grid_vals: np.ndarray,
    grid_mask: np.ndarray,
    grid_origin_mm: Tuple[float, float],
    grid_pitch_mm: float,
    vmax: float,
    alpha_val: int = 215,
    solid_rgba: Optional[RGBA] = None,
) -> Image.Image:
    """Project a 2D (ny, nx) Y-up physics grid exactly onto viewport pixels."""
    ny, nx = grid_vals.shape
    ox, oy = grid_origin_mm
    h = grid_pitch_mm

    # Map viewport content pixel centers -> grid indices (vectorized nearest/bilinear)
    cw, ch = vp.content_w, vp.content_h
    px_x = np.arange(cw, dtype=np.float64)
    px_y = np.arange(ch, dtype=np.float64)
    mm_x = vp.bbox[0] + px_x / vp.scale
    mm_y = vp.bbox[3] - px_y / vp.scale  # Y-down px -> Y-up mm

    gx = np.rint((mm_x - ox) / h).astype(np.int32)
    gy = np.rint((mm_y - oy) / h).astype(np.int32)
    valid_x = (gx >= 0) & (gx < nx)
    valid_y = (gy >= 0) & (gy < ny)

    gx_c = np.clip(gx, 0, nx - 1)
    gy_c = np.clip(gy, 0, ny - 1)

    in_bounds = np.outer(valid_y, valid_x)
    sampled_mask = grid_mask[np.ix_(gy_c, gx_c)] & in_bounds

    out_rgba = np.zeros((vp.height, vp.width, 4), dtype=np.uint8)
    sub = out_rgba[vp.pad_top : vp.pad_top + ch, vp.pad_left : vp.pad_left + cw]

    if solid_rgba is not None:
        sub[sampled_mask] = solid_rgba
    else:
        sampled_vals = grid_vals[np.ix_(gy_c, gx_c)]
        finite_mask = sampled_mask & np.isfinite(sampled_vals)
        if np.any(finite_mask):
            denom = max(vmax, 1e-6)
            safe_vals = np.where(finite_mask, sampled_vals, 0.0)
            norm = np.clip(safe_vals / denom, 0.0, 1.0)
            idx = np.rint(norm * 255.0).astype(np.uint8)
            rgb = _THERMAL_LUT[idx]
            sub[finite_mask, :3] = rgb[finite_mask]
            sub[finite_mask, 3] = alpha_val

    return Image.fromarray(out_rgba, mode="RGBA")


def _draw_thermal_colorbar(
    img: Image.Image,
    vp: _Viewport,
    vmax_mv: float,
    stats_lines: List[str],
) -> None:
    """Draw a sleek vertical Inferno colorbar + key physics metrics in the right margin."""
    draw = ImageDraw.Draw(img, "RGBA")
    font_b = _load_font(11, bold=True)
    font_s = _load_font(10, bold=False)

    bar_h = min(220, max(120, vp.content_h // 3))
    bar_w = 18
    panel_w = 196
    panel_h = bar_h + 26 + len(stats_lines) * 16 + 18
    px0 = vp.width - vp.pad_right - panel_w - 10
    py0 = vp.height - vp.pad_bottom - panel_h - 10

    draw.rounded_rectangle(
        [px0, py0, px0 + panel_w, py0 + panel_h],
        radius=7,
        fill=(10, 14, 22, 232),
        outline=(84, 112, 144, 225),
        width=1,
    )
    draw.text((px0 + 10, py0 + 7), "IR-Drop Thermal Scale", fill=(235, 245, 255, 255), font=font_b)

    bx = px0 + 12
    by = py0 + 26
    for row in range(bar_h):
        frac = 1.0 - (row / max(bar_h - 1, 1))
        c = _THERMAL_LUT[int(round(frac * 255))]
        draw.line([(bx, by + row), (bx + bar_w, by + row)], fill=(int(c[0]), int(c[1]), int(c[2]), 255))
    draw.rectangle([bx, by, bx + bar_w, by + bar_h], outline=(200, 215, 230, 200), width=1)

    for frac in (1.0, 0.75, 0.5, 0.25, 0.0):
        ty = by + int(round((1.0 - frac) * (bar_h - 1)))
        val = vmax_mv * frac
        draw.line([(bx + bar_w, ty), (bx + bar_w + 4, ty)], fill=(210, 225, 240, 220), width=1)
        draw.text((bx + bar_w + 8, ty - 6), f"{val:.1f} mV", fill=(225, 236, 248, 255), font=font_s)

    sy = by + bar_h + 10
    for ln in stats_lines:
        draw.text((px0 + 10, sy), ln, fill=(168, 218, 255, 255), font=font_s)
        sy += 16


def render_board_view(
    board: BoardModel,
    options: RenderOptions,
    output_path: Optional[str | Path] = None,
    fab_pack: Optional[FabPack] = None,
    annotations: Optional[Sequence[Annotation]] = None,
    ir_result: Optional[Any] = None,
    return_path_result: Optional[Any] = None,
) -> RenderResult:
    """Render an engineer-grade PCB microscope PNG and return metadata + stats."""
    t0 = time.perf_counter()
    preset: ViewPreset = get_preset(options.preset)

    win, focus_label = resolve_focus_bbox(
        board,
        component=options.focus_component,
        net=options.focus_net,
        bbox=options.focus_bbox,
        margin_mm=options.margin_mm,
    )
    span_w = max(0.5, win[2] - win[0])
    span_h = max(0.5, win[3] - win[1])

    if options.scale_px_per_mm is not None:
        scale = float(options.scale_px_per_mm)
        # Clamp to safe image size so huge boards with high scale don't OOM
        max_dim = 4096
        if span_w * scale > max_dim or span_h * scale > max_dim:
            scale = min(max_dim / span_w, max_dim / span_h)
    else:
        avail_w = options.max_width - 82
        avail_h = options.max_height - 108
        scale = min(avail_w / span_w, avail_h / span_h)
        # Ensure small focused regions are at least crisp microscope magnification
        min_scale = max(options.min_width / span_w, 12.0)
        if span_w * min_scale <= options.max_width and span_h * min_scale <= options.max_height:
            scale = max(scale, min_scale)

    vp = _Viewport(win, scale)
    canvas = Image.new("RGBA", (vp.width, vp.height), CANVAS_BG)
    placer = _LabelPlacer(vp.width, vp.height)

    # Reserve top-right legend area so labels don't collide with it
    placer.reserve(vp.width - 280, vp.pad_top, vp.width, vp.pad_top + 220)

    # Draw subtle board substrate inside board_outline
    if board.board_outline:
        sub_layer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sub_layer, "RGBA")
        for ring in board.board_outline:
            if len(ring) >= 3:
                sd.polygon(vp.ring_to_px(ring), fill=BOARD_SUBSTRATE)
        canvas = Image.alpha_composite(canvas, sub_layer)

    if options.show_grid:
        _draw_grid_and_axes(canvas, vp)

    legend_items: List[Tuple[str, RGBA]] = []
    island_report: Optional[Dict[str, Any]] = None
    diff_stats: Optional[Dict[str, Any]] = None
    physics_report: Optional[Dict[str, Any]] = None
    extra_annotations: List[Annotation] = list(annotations or [])
    colorbar_meta: Optional[Tuple[float, List[str]]] = None

    # =========================================================================
    # PHYSICS OVERLAY A: 2D DC IR-Drop & Current-Density Thermal Camera
    # =========================================================================
    if options.overlay == "ir_drop" or ir_result is not None:
        from ..physics import RailConfig, StackupConfig, infer_rail_ports, solve_rail_ir_drop

        if ir_result is None:
            net_name = options.overlay_net or options.focus_net
            if not net_name:
                # Auto-pick best power rail candidate
                for cand in ("VBUS", "5V", "+5V", "VCC", "V3V3", "+3V3", "3V3", "VBAT", "GND"):
                    if cand in board.nets:
                        net_name = cand
                        break
            if not net_name:
                raise ValueError("--overlay ir_drop requires --overlay-net (or --net)")
            stackup = StackupConfig.from_copper(
                copper=options.overlay_copper,
                substrate=options.overlay_substrate,  # type: ignore[arg-type]
                grid_pitch_mm=options.overlay_grid_pitch_mm,
            )
            ports = infer_rail_ports(
                board,
                net_name=net_name,
                nominal_voltage_v=options.overlay_voltage_v,
                current_a=options.overlay_current_a,
                source_spec=options.overlay_source,
                sink_spec=options.overlay_sink,
            )
            ir_result = solve_rail_ir_drop(
                board,
                RailConfig(net_name=net_name, nominal_voltage_v=options.overlay_voltage_v, ports=ports),
                stackup,
            )

        physics_report = ir_result.to_summary_dict()

        # Dimmed real PCB geometry context underneath so every component & pad stays recognizable
        ctx = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        cd = ImageDraw.Draw(ctx, "RGBA")
        for ring in board.board_outline:
            _draw_polyline(cd, vp, ring, max(0.15, 2.0 / vp.scale), (220, 72, 220, 190))
        for tr in board.tracks:
            tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
            if bbox_intersects(tb, win):
                _draw_thick_segment(cd, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, (92, 108, 128, 52))
        for p in board.pads:
            pg = pad_to_polygon(p)
            if bbox_intersects(pg.bounds, win):
                _draw_shapely_polygon(cd, vp, pg, fill=(105, 122, 145, 72), outline=(150, 170, 195, 110), outline_width=1)
        canvas = Image.alpha_composite(canvas, ctx)

        # Combine multi-layer IR-drop & current-density maps (max over active copper layers)
        ny, nx = ir_result.grid_shape
        combined_drop = np.full((ny, nx), np.nan, dtype=np.float64)
        combined_j = np.full((ny, nx), np.nan, dtype=np.float64)
        combined_mask = np.zeros((ny, nx), dtype=bool)
        for lid in ir_result.layers:
            m = ir_result.copper_masks.get(lid)
            d = ir_result.ir_drop_mv_maps.get(lid)
            jm = ir_result.j_mag_maps.get(lid)
            if m is None or d is None:
                continue
            combined_mask |= m
            with np.errstate(invalid="ignore"):
                combined_drop = np.where(
                    m,
                    np.where(np.isfinite(combined_drop), np.fmax(combined_drop, d), d),
                    combined_drop,
                )
                if jm is not None:
                    combined_j = np.where(
                        m,
                        np.where(np.isfinite(combined_j), np.fmax(combined_j, jm), jm),
                        combined_j,
                    )

        vmax_mv = max(ir_result.max_ir_drop_mv, 1.0)
        heat_img = _render_grid_array_onto_viewport(
            vp,
            combined_drop,
            combined_mask,
            ir_result.grid_origin_mm,
            ir_result.grid_pitch_mm,
            vmax=vmax_mv,
            alpha_val=218,
        )
        canvas = Image.alpha_composite(canvas, heat_img)

        # Draw crisp Port markers (SOURCE = emerald diamond, SINK = cyan square) & Via current rings
        ov = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov, "RGBA")
        for port in ir_result.ports:
            px, py = vp.to_px(port.x_mm, port.y_mm)
            if port.kind == "voltage_source":
                pts = [(px, py - 9), (px + 9, py), (px, py + 9), (px - 9, py)]
                od.polygon(pts, fill=(0, 235, 145, 240), outline=(255, 255, 255, 255))
                extra_annotations.append(
                    Annotation(port.x_mm, port.y_mm, f"SRC {port.name} ({ir_result.nominal_voltage_v:.2f}V)", "INFO")
                )
            else:
                od.rectangle([px - 8, py - 8, px + 8, py + 8], fill=(0, 195, 255, 240), outline=(255, 255, 255, 255), width=2)
                extra_annotations.append(
                    Annotation(
                        port.x_mm,
                        port.y_mm,
                        f"SINK {port.name} ({abs(port.current_a or 0):.2f}A | -{ir_result.max_ir_drop_mv:.1f}mV)",
                        "WARNING" if ir_result.severity != "OK" else "INFO",
                    )
                )

        # Highlight top-loaded vias with current & ΔT callouts
        for idx_v, vr in enumerate(ir_result.via_results[:4]):
            if vr.current_a < 0.08:
                continue
            vx, vy = vp.to_px(vr.x_mm, vr.y_mm)
            rp = max(4.0, vp.len_px(vr.via_diameter_mm / 2.0))
            col = (255, 52, 86, 255) if vr.severity == "BLOCKER" else ((255, 200, 36, 255) if vr.severity == "WARN" else (225, 240, 255, 230))
            od.ellipse([vx - rp - 2, vy - rp - 2, vx + rp + 2, vy + rp + 2], outline=col, width=2)
            if idx_v < 2 and (vr.severity != "OK" or vr.current_a >= 0.3):
                extra_annotations.append(
                    Annotation(
                        vr.x_mm,
                        vr.y_mm,
                        f"VIA {vr.current_a:.2f}A | dT={vr.delta_t_c:.1f}C",
                        "ERROR" if vr.severity == "BLOCKER" else ("WARNING" if vr.severity == "WARN" else "INFO"),
                    )
                )

        # Thermal / current-density hotspot marker
        if ir_result.max_current_density_a_mm2 > 1.0:
            hx, hy = ir_result.hotspot_xy_mm
            extra_annotations.append(
                Annotation(
                    hx,
                    hy,
                    f"HOTSPOT J={ir_result.max_current_density_a_mm2:.1f}A/mm2 | dT={ir_result.max_delta_t_c:.1f}C",
                    "ERROR" if ir_result.severity == "BLOCKER" else ("WARNING" if ir_result.severity == "WARN" else "INFO"),
                )
            )
        canvas = Image.alpha_composite(canvas, ov)

        # Reserve bottom-right colorbar panel so labels never collide with it
        placer.reserve(vp.width - 240, vp.height - 380, vp.width, vp.height)
        colorbar_meta = (
            vmax_mv,
            [
                f"Net: {ir_result.net_name} ({ir_result.total_current_a:.2f} A)",
                f"Cu: {ir_result.copper_um:.0f} um ({ir_result.substrate})",
                f"R_eff: {ir_result.effective_resistance_mohm:.1f} mOhm",
                f"Peak J: {ir_result.max_current_density_a_mm2:.1f} A/mm2",
                f"Max dT: {ir_result.max_delta_t_c:.1f} C [{ir_result.severity}]",
            ],
        )
        legend_items = [
            (f"Source ({ir_result.nominal_voltage_v:.2f}V)", (0, 235, 145, 255)),
            (f"Sink ({ir_result.total_current_a:.2f}A)", (0, 195, 255, 255)),
            (f"IR-Drop Peak ({ir_result.max_ir_drop_mv:.1f} mV)", (255, 235, 130, 255)),
        ]
        title = options.title_override or (
            f"2D DC IR-Drop & Thermal Camera: '{ir_result.net_name}' "
            f"[Drop={ir_result.max_ir_drop_mv:.1f}mV | Max dT={ir_result.max_delta_t_c:.1f}C | {ir_result.severity}]"
        )
        subtitle = (
            f"Board: {board.title} | Cu={ir_result.copper_um:.0f}um {ir_result.substrate} | "
            f"I={ir_result.total_current_a:.2f}A | Solve={ir_result.solve_time_ms:.1f}ms"
        )

    # =========================================================================
    # PHYSICS OVERLAY B: Reference-Plane Split & 8-Neighbor Geodesic Return Path
    # =========================================================================
    elif options.overlay == "return_path" or return_path_result is not None:
        from ..physics import ReturnPathSpec, analyze_return_path, auto_detect_signal_and_ref_layers

        if return_path_result is None:
            sig_net = options.overlay_net or options.focus_net
            if not sig_net:
                raise ValueError("--overlay return_path requires --overlay-net <signal_net>")
            auto_sl, auto_rl = auto_detect_signal_and_ref_layers(board, sig_net, options.overlay_ref_net)
            sl = options.overlay_signal_layer or auto_sl
            rl = options.overlay_ref_layer or auto_rl
            return_path_result = analyze_return_path(
                board,
                ReturnPathSpec(
                    signal_net=sig_net,
                    reference_net=options.overlay_ref_net,
                    signal_layer=sl,
                    reference_layer=rl,
                ),
                pitch_mm=max(options.overlay_grid_pitch_mm, 0.20),
            )

        physics_report = return_path_result.to_summary_dict()

        # Dimmed board context
        ctx = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        cd = ImageDraw.Draw(ctx, "RGBA")
        for ring in board.board_outline:
            _draw_polyline(cd, vp, ring, max(0.15, 2.0 / vp.scale), (220, 72, 220, 200))
        for p in board.pads:
            pg = pad_to_polygon(p)
            if bbox_intersects(pg.bounds, win):
                _draw_shapely_polygon(cd, vp, pg, fill=(105, 122, 145, 70), outline=(145, 165, 190, 105), outline_width=1)
        canvas = Image.alpha_composite(canvas, ctx)

        # Translucent emerald reference plane mask (exposing split slots clearly!)
        if return_path_result.ref_copper_mask is not None:
            ref_mask = return_path_result.ref_copper_mask
            ref_img = _render_grid_array_onto_viewport(
                vp,
                ref_mask.astype(np.float64),
                ref_mask,
                return_path_result.grid_origin_mm,
                return_path_result.grid_pitch_mm,
                vmax=1.0,
                solid_rgba=(0, 205, 145, 118),
            )
            canvas = Image.alpha_composite(canvas, ref_img)

        ov = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov, "RGBA")

        # Draw 8-neighbor Dijkstra geodesic return path as bold glowing dashed amber-magenta curve
        if len(return_path_result.return_points_mm) >= 2:
            _draw_dashed_polyline(od, vp, return_path_result.return_points_mm, width_px=5, color=(255, 76, 178, 120), dash_px=14, gap_px=8)
            _draw_dashed_polyline(od, vp, return_path_result.return_points_mm, width_px=3, color=(255, 196, 36, 255), dash_px=14, gap_px=8)

        # Draw high-speed signal trace in crisp electric cyan
        if len(return_path_result.signal_points_mm) >= 2:
            _draw_polyline(od, vp, return_path_result.signal_points_mm, max(0.28, 5.0 / vp.scale), (0, 210, 255, 110))
            _draw_polyline(od, vp, return_path_result.signal_points_mm, max(0.18, 3.0 / vp.scale), (0, 245, 255, 255))

        # Highlight every split crossing interval in vivid red + measurement annotation
        for idx_c, cross in enumerate(return_path_result.split_crossings[:5]):
            p1 = vp.to_px(*cross.start_mm)
            p2 = vp.to_px(*cross.end_mm)
            od.line([p1, p2], fill=(255, 36, 76, 255), width=6)
            det_str = f"{return_path_result.detour_ratio:.2f}x" if return_path_result.connected else "OPEN"
            extra_annotations.append(
                Annotation(
                    cross.center_mm[0],
                    cross.center_mm[1],
                    f"SPLIT #{idx_c+1}: GAP {cross.gap_length_mm:.2f}mm | DETOUR {det_str}",
                    "ERROR" if return_path_result.severity == "BLOCKER" else "WARNING",
                )
            )
        canvas = Image.alpha_composite(canvas, ov)

        det_disp = f"{return_path_result.detour_ratio:.2f}x" if return_path_result.connected else "DISCONNECTED"
        legend_items = [
            (f"Ref Plane: {return_path_result.reference_net} (L{return_path_result.reference_layer})", (0, 205, 145, 255)),
            (f"Signal: {return_path_result.signal_net} (L{return_path_result.signal_layer}, {return_path_result.signal_length_mm:.1f}mm)", (0, 245, 255, 255)),
            (f"Geodesic Return ({det_disp})", (255, 196, 36, 255)),
            (f"Split Crossings: {len(return_path_result.split_crossings)}", (255, 36, 76, 255)),
        ]
        title = options.title_override or (
            f"Return-Path Split & Geodesic Detour: '{return_path_result.signal_net}' over '{return_path_result.reference_net}' "
            f"[Detour={det_disp} | {return_path_result.severity}]"
        )
        subtitle = (
            f"Board: {board.title} | Sig={return_path_result.signal_length_mm:.2f}mm vs "
            f"Ret={return_path_result.return_length_mm:.2f}mm | Splits={len(return_path_result.split_crossings)}"
            if return_path_result.connected
            else f"Board: {board.title} | Reference plane '{return_path_result.reference_net}' completely split!"
        )

    # =========================================================================
    # MODE 5: Source (.epcb2) vs Real Gerber XOR Diff Perspective
    # =========================================================================
    elif options.diff_gerber_layer:
        role = options.diff_gerber_layer.upper()
        if fab_pack is None or role not in fab_pack.gerbers:
            available = sorted(fab_pack.gerbers.keys()) if fab_pack else []
            raise ValueError(f"Gerber layer '{role}' not found in fab_pack. Available: {available}")

        src_mask = _rasterize_binary_mask_source(board, vp, role)
        gerb_mask = _rasterize_binary_mask_gerber(fab_pack.gerbers[role], vp)

        # Clip analysis to inside content box
        content_mask = np.zeros_like(src_mask, dtype=bool)
        content_mask[vp.pad_top : vp.height - vp.pad_bottom, vp.pad_left : vp.width - vp.pad_right] = True
        src_m = src_mask & content_mask
        gerb_m = gerb_mask & content_mask

        both = src_m & gerb_m
        src_only = src_m & (~gerb_m)
        gerb_only = (~src_m) & gerb_m

        px_area_mm2 = 1.0 / (vp.scale * vp.scale)
        both_px = int(both.sum())
        src_only_px = int(src_only.sum())
        gerb_only_px = int(gerb_only.sum())
        union_px = both_px + src_only_px + gerb_only_px
        iou = (both_px / union_px) if union_px > 0 else 1.0

        diff_stats = {
            "layer_role": role,
            "match_mm2": round(both_px * px_area_mm2, 4),
            "source_only_mm2": round(src_only_px * px_area_mm2, 4),
            "gerber_only_mm2": round(gerb_only_px * px_area_mm2, 4),
            "iou": round(iou, 4),
            "mismatch_pct": round(100.0 * (1.0 - iou), 2),
        }

        # Faint copper pads context underneath for orientation
        ctx_layer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        cd = ImageDraw.Draw(ctx_layer, "RGBA")
        for p in board.pads:
            pg = pad_to_polygon(p)
            if bbox_intersects(pg.bounds, win):
                _draw_shapely_polygon(cd, vp, pg, fill=(55, 68, 86, 65), outline=(105, 125, 150, 120), outline_width=1)
        for ring in board.board_outline:
            _draw_polyline(cd, vp, ring, 0.12, (240, 72, 235, 160))
        canvas = Image.alpha_composite(canvas, ctx_layer)

        # Build RGBA XOR overlay via NumPy
        arr = np.zeros((vp.height, vp.width, 4), dtype=np.uint8)
        arr[both] = DIFF_MATCH_COLOR
        arr[src_only] = DIFF_SOURCE_ONLY
        arr[gerb_only] = DIFF_GERBER_ONLY
        diff_img = Image.fromarray(arr, mode="RGBA")
        canvas = Image.alpha_composite(canvas, diff_img)

        legend_items = [
            (f"Match ({diff_stats['match_mm2']:.2f} mm²)", DIFF_MATCH_COLOR),
            (f"Source ONLY / Missing in {role} ({diff_stats['source_only_mm2']:.2f} mm²)", DIFF_SOURCE_ONLY),
            (f"Gerber {role} ONLY / Ghost ({diff_stats['gerber_only_mm2']:.2f} mm²)", DIFF_GERBER_ONLY),
        ]
        title = options.title_override or f"XOR Diff: Source (.epcb2) vs Real Gerber {role}  [IoU={iou*100:.1f}%]"
        subtitle = f"Focus: {focus_label} | Magenta = missing in Gerber | Amber = extra/ghost in Gerber"

    # =========================================================================
    # MODE 3: Ground / Net Plane Connectivity Island Fluorescent Coloring
    # =========================================================================
    elif options.color_by_island:
        target_net = options.color_by_island
        isl_res: IslandAnalysisResult = analyze_net_islands(
            board, net_name=target_net, layer_id=options.island_layer
        )
        island_report = isl_res.to_dict()

        # Render dimmed board outline + non-target tracks/pads for spatial context
        ctx = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        cd = ImageDraw.Draw(ctx, "RGBA")
        for ring in board.board_outline:
            _draw_polyline(cd, vp, ring, 0.15, LAYER_COLORS["OUTLINE"])
        for tr in board.tracks:
            if tr.net != target_net:
                tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
                if bbox_intersects(tb, win):
                    _draw_thick_segment(cd, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, (85, 96, 112, 48))
        for p in board.pads:
            pg = pad_to_polygon(p)
            if bbox_intersects(pg.bounds, win):
                c = (120, 130, 145, 70) if p.net != target_net else (255, 255, 255, 110)
                _draw_shapely_polygon(cd, vp, pg, fill=c, outline=(160, 175, 195, 95), outline_width=1)
        canvas = Image.alpha_composite(canvas, ctx)

        # Render each island in its own fluorescent color
        isl_layer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        idraw = ImageDraw.Draw(isl_layer, "RGBA")
        for idx, isl in enumerate(isl_res.islands):
            if isl.polygon is None or not bbox_intersects(isl.bbox, win):
                continue
            col = ISLAND_FLUORESCENT_PALETTE[idx % len(ISLAND_FLUORESCENT_PALETTE)]
            outline_col = (min(255, col[0] + 40), min(255, col[1] + 40), min(255, col[2] + 40), 255)
            _draw_shapely_polygon(idraw, vp, isl.polygon, fill=col, outline=outline_col, outline_width=2)

            status_tag = "PSEUDO!" if isl.pseudo_connected else ("" if idx == 0 else "ISOLATED")
            leg_lbl = f"Island #{isl.island_id}: {isl.area_pct:.1f}% ({isl.area_mm2:.1f}mm²) W>={isl.min_bridge_width_mm:.2f}mm"
            if idx < 7:
                legend_items.append((leg_lbl, col))

            # Add floating annotation at island centroid
            cx, cy = isl.centroid
            badge = f"#{isl.island_id} {isl.area_pct:.0f}% W>={isl.min_bridge_width_mm:.2f}mm"
            if status_tag:
                badge += f" [{status_tag}]"
            extra_annotations.append(
                Annotation(
                    x_mm=cx,
                    y_mm=cy,
                    label=badge,
                    severity="WARNING" if (idx > 0 or isl.pseudo_connected) else "INFO",
                )
            )
            if isl.pseudo_connected and isl.bottleneck_xy is not None:
                extra_annotations.append(
                    Annotation(
                        x_mm=isl.bottleneck_xy[0],
                        y_mm=isl.bottleneck_xy[1],
                        label=f"THIN NECK {isl.min_bridge_width_mm:.2f}mm",
                        severity="ERROR",
                    )
                )

        # Draw target net vias brightly on top
        for v in board.vias:
            if v.net == target_net:
                r = v.outer_diameter / 2.0
                if bbox_intersects((v.cx - r, v.cy - r, v.cx + r, v.cy + r), win):
                    vx, vy = vp.to_px(v.cx, v.cy)
                    rp = max(2.0, vp.len_px(r))
                    rh = max(1.0, vp.len_px(v.hole_diameter / 2.0))
                    idraw.ellipse([vx - rp, vy - rp, vx + rp, vy + rp], fill=(255, 255, 255, 240))
                    idraw.ellipse([vx - rh, vy - rh, vx + rh, vy + rh], fill=LAYER_COLORS["DRILL_HOLE"])

        canvas = Image.alpha_composite(canvas, isl_layer)
        layer_str = "TOP (L1)" if options.island_layer == 1 else f"BOT (L{options.island_layer})"
        title = options.title_override or f"Copper Island Analysis: Net '{target_net}' on {layer_str} — {isl_res.island_count} Island(s)"
        subtitle = f"Focus: {focus_label} | Total area: {isl_res.total_area_mm2:.2f} mm² | Pseudo-necks: {isl_res.pseudo_connection_count}"

    # =========================================================================
    # MODES 1, 2, 4: Preset Layer Perspective + Optional Net Highlighting
    # =========================================================================
    else:
        hl_map: Dict[str, RGBA] = {
            net: NET_HIGHLIGHT_PALETTE[i % len(NET_HIGHLIGHT_PALETTE)]
            for i, net in enumerate(options.highlight_nets)
        }
        has_hl = bool(hl_map)
        dim_f = options.dim_others if has_hl else 1.0

        def net_color(base: RGBA, net: str) -> RGBA:
            if not has_hl:
                return base
            if net in hl_map:
                return hl_map[net]
            return _dim_rgba(base, dim_f)

        layer_set = set(preset.layers)

        # --- Layer: FPC Stiffener (GME) + 0.8mm red danger zone ---
        if "MECHANICAL" in layer_set and board.stiffener_outlines:
            mlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            md = ImageDraw.Draw(mlayer, "RGBA")
            for ring in board.stiffener_outlines:
                if len(ring) >= 3:
                    p = Polygon(ring)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if not p.is_empty and bbox_intersects(p.bounds, win):
                        _draw_shapely_polygon(md, vp, p, fill=LAYER_COLORS["STIFFENER_FILL"])
                if preset.show_stiffener_danger and len(ring) >= 2:
                    danger = LineString(ring).buffer(0.8, quad_segs=6)
                    if bbox_intersects(danger.bounds, win):
                        _draw_shapely_polygon(md, vp, danger, fill=LAYER_COLORS["STIFFENER_DANGER"], outline=(255, 65, 90, 210), outline_width=1)
                _draw_polyline(md, vp, ring, 0.22, LAYER_COLORS["MECHANICAL"])
            canvas = Image.alpha_composite(canvas, mlayer)
            legend_items.append(("GME Stiffener", LAYER_COLORS["MECHANICAL"]))
            if preset.show_stiffener_danger:
                legend_items.append(("0.8mm Edge Danger Zone", LAYER_COLORS["STIFFENER_DANGER"]))

        # --- Layer: Bottom Pour & Copper ---
        if "BOT_POUR" in layer_set:
            blayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            bd = ImageDraw.Draw(blayer, "RGBA")
            for pour in board.pours:
                if pour.layer_id == 2:
                    c = net_color(LAYER_COLORS["BOT_POUR"], pour.net)
                    if has_hl and pour.net in hl_map:
                        c = (c[0], c[1], c[2], 125)
                    for poly in pour_to_polygons(pour):
                        if bbox_intersects(poly.bounds, win):
                            _draw_shapely_polygon(bd, vp, poly, fill=c)
            canvas = Image.alpha_composite(canvas, blayer)

        if "BOT_COPPER" in layer_set:
            blayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            bd = ImageDraw.Draw(blayer, "RGBA")
            for fill in board.fills:
                if fill.layer_id == 2:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(bd, vp, g, fill=net_color(LAYER_COLORS["BOT_COPPER"], fill.net))
            for tr in board.tracks:
                if tr.layer_id == 2:
                    tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
                    if bbox_intersects(tb, win):
                        _draw_thick_segment(bd, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, net_color(LAYER_COLORS["BOT_COPPER"], tr.net))
            canvas = Image.alpha_composite(canvas, blayer)
            if not has_hl:
                legend_items.append(("Bottom Copper (GBL)", LAYER_COLORS["BOT_COPPER"]))

        # --- Layer: Top Pour & Copper ---
        if "TOP_POUR" in layer_set:
            tlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            td = ImageDraw.Draw(tlayer, "RGBA")
            for pour in board.pours:
                if pour.layer_id == 1:
                    c = net_color(LAYER_COLORS["TOP_POUR"], pour.net)
                    if has_hl and pour.net in hl_map:
                        c = (c[0], c[1], c[2], 130)
                    for poly in pour_to_polygons(pour):
                        if bbox_intersects(poly.bounds, win):
                            _draw_shapely_polygon(td, vp, poly, fill=c)
            canvas = Image.alpha_composite(canvas, tlayer)

        if "TOP_COPPER" in layer_set:
            tlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            td = ImageDraw.Draw(tlayer, "RGBA")
            for fill in board.fills:
                if fill.layer_id == 1:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(td, vp, g, fill=net_color(LAYER_COLORS["TOP_COPPER"], fill.net))
            for tr in board.tracks:
                if tr.layer_id == 1:
                    tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
                    if bbox_intersects(tb, win):
                        _draw_thick_segment(td, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, net_color(LAYER_COLORS["TOP_COPPER"], tr.net))
            canvas = Image.alpha_composite(canvas, tlayer)
            if not has_hl:
                legend_items.append(("Top Copper (GTL)", LAYER_COLORS["TOP_COPPER"]))

        # --- Layer: Pads ---
        pad_filter = None
        if "PADS" in layer_set:
            pad_filter = (1, 2, 12)
        elif "PADS_TOP" in layer_set:
            pad_filter = (1, 12)
        elif "PADS_BOT" in layer_set:
            pad_filter = (2, 12)

        if pad_filter is not None:
            player = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            pd = ImageDraw.Draw(player, "RGBA")
            for p in board.pads:
                if p.layer_id not in pad_filter:
                    continue
                pg = pad_to_polygon(p)
                if not bbox_intersects(pg.bounds, win):
                    continue
                base_c = (
                    LAYER_COLORS["MULTI_PAD"]
                    if p.layer_id == 12
                    else (LAYER_COLORS["TOP_PAD"] if p.layer_id == 1 else LAYER_COLORS["BOT_PAD"])
                )
                fill_c = net_color(base_c, p.net)
                out_c = (255, 255, 255, 210) if (has_hl and p.net in hl_map) else (255, 200, 175, 110)
                _draw_shapely_polygon(pd, vp, pg, fill=fill_c, outline=out_c, outline_width=1)
                if p.hole_diameter > 1e-4:
                    cx, cy = vp.to_px(p.cx, p.cy)
                    rh = max(1.0, vp.len_px(p.hole_diameter / 2.0))
                    pd.ellipse([cx - rh, cy - rh, cx + rh, cy + rh], fill=LAYER_COLORS["DRILL_HOLE"])
            canvas = Image.alpha_composite(canvas, player)

        # --- Layer: Top Solder Mask (GTS) ---
        if "TOP_SOLDER_MASK" in layer_set:
            smlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            smd = ImageDraw.Draw(smlayer, "RGBA")
            for p in board.pads:
                if p.layer_id in (1, 12):
                    exp = p.top_solder_expansion
                    if exp is not None and exp < -5.0:
                        continue
                    pg = pad_to_polygon(p, expansion_mm=(exp if exp is not None else 0.0508))
                    if bbox_intersects(pg.bounds, win):
                        _draw_shapely_polygon(smd, vp, pg, fill=LAYER_COLORS["TOP_SOLDER_MASK"], outline=(190, 140, 255, 220), outline_width=1)
            for fill in board.fills:
                if fill.layer_id == 5:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(smd, vp, g, fill=LAYER_COLORS["TOP_SOLDER_MASK"], outline=(190, 140, 255, 220), outline_width=1)
            canvas = Image.alpha_composite(canvas, smlayer)
            legend_items.append(("Top Solder Mask (GTS)", LAYER_COLORS["TOP_SOLDER_MASK"]))

        # --- Layer: Top Paste Mask (GTP) ---
        if "TOP_PASTE_MASK" in layer_set:
            pmlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            pmd = ImageDraw.Draw(pmlayer, "RGBA")
            for p in board.pads:
                if p.layer_id == 1 and p.is_smd and not p.paste_disabled:
                    pg = pad_to_polygon(p, expansion_mm=(p.top_paste_expansion or 0.0))
                    if bbox_intersects(pg.bounds, win):
                        _draw_shapely_polygon(pmd, vp, pg, fill=LAYER_COLORS["TOP_PASTE_MASK"], outline=(160, 255, 240, 250), outline_width=2)
            for fill in board.fills:
                if fill.layer_id == 7:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(pmd, vp, g, fill=LAYER_COLORS["TOP_PASTE_MASK"], outline=(160, 255, 240, 250), outline_width=2)
            canvas = Image.alpha_composite(canvas, pmlayer)
            legend_items.append(("Top Paste Stencil (GTP L7)", LAYER_COLORS["TOP_PASTE_MASK"]))

        # --- Layer: Top Assembly (L9 GTA) warning overlay in smt_stencil ---
        if "TOP_ASSEMBLY" in layer_set:
            l9_fills = [f for f in board.fills if f.layer_id == 9]
            if l9_fills:
                alayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
                ad = ImageDraw.Draw(alayer, "RGBA")
                shown_any = False
                for fill in l9_fills:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        shown_any = True
                        _draw_shapely_polygon(ad, vp, g, fill=LAYER_COLORS["TOP_ASSEMBLY"], outline=(255, 200, 40, 255), outline_width=2)
                if shown_any:
                    canvas = Image.alpha_composite(canvas, alayer)
                    legend_items.append(("Layer 9 Assembly (GTA - NOT Paste!)", LAYER_COLORS["TOP_ASSEMBLY"]))

        # --- Layer: Vias ---
        if "VIAS" in layer_set:
            vlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            vd = ImageDraw.Draw(vlayer, "RGBA")
            for v in board.vias:
                r = v.outer_diameter / 2.0
                if not bbox_intersects((v.cx - r, v.cy - r, v.cx + r, v.cy + r), win):
                    continue
                vx, vy = vp.to_px(v.cx, v.cy)
                rp = max(1.5, vp.len_px(r))
                rh = max(0.8, vp.len_px(v.hole_diameter / 2.0))
                vc = net_color(LAYER_COLORS["VIA_RING"], v.net)
                vd.ellipse([vx - rp, vy - rp, vx + rp, vy + rp], fill=vc)
                vd.ellipse([vx - rh, vy - rh, vx + rh, vy + rh], fill=LAYER_COLORS["DRILL_HOLE"])
            canvas = Image.alpha_composite(canvas, vlayer)

        # --- Layer: Silkscreen (GTO / GBO) ---
        if "TOP_SILK" in layer_set or "BOT_SILK" in layer_set:
            slayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            sd = ImageDraw.Draw(slayer, "RGBA")
            silk_lids = []
            if "TOP_SILK" in layer_set:
                silk_lids.append(3)
            if "BOT_SILK" in layer_set:
                silk_lids.append(4)
            for poly in board.polys:
                if poly.layer_id in silk_lids and len(poly.points) >= 2:
                    xs = [pt[0] for pt in poly.points]
                    ys = [pt[1] for pt in poly.points]
                    if bbox_intersects((min(xs), min(ys), max(xs), max(ys)), win):
                        col = LAYER_COLORS["TOP_SILK"] if poly.layer_id == 3 else LAYER_COLORS["BOT_SILK"]
                        if has_hl:
                            col = _dim_rgba(col, 0.35)
                        _draw_polyline(sd, vp, poly.points, max(0.10, poly.width), col)
            for fill in board.fills:
                if fill.layer_id in silk_lids:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        col = LAYER_COLORS["TOP_SILK"] if fill.layer_id == 3 else LAYER_COLORS["BOT_SILK"]
                        if has_hl:
                            col = _dim_rgba(col, 0.35)
                        _draw_shapely_polygon(sd, vp, g, fill=col)
            # Draw silkscreen texts (actual PCB silkscreen)
            for txt in board.texts:
                if not txt.visible or txt.layer_id not in silk_lids or not txt.text.strip():
                    continue
                if not bbox_intersects((txt.x - 2, txt.y - 2, txt.x + 8, txt.y + 4), win):
                    continue
                px, py = vp.to_px(txt.x, txt.y)
                fsize = max(9, min(26, int(round(vp.len_px(txt.font_size) * 0.95))))
                col = LAYER_COLORS["TOP_SILK"] if txt.layer_id == 3 else LAYER_COLORS["BOT_SILK"]
                if has_hl:
                    col = _dim_rgba(col, 0.45)
                sd.text((px, py - fsize), txt.text, fill=col, font=_load_font(fsize, bold=False))
            canvas = Image.alpha_composite(canvas, slayer)
            if "TOP_SILK" in layer_set and not has_hl:
                legend_items.append(("Top Silkscreen (GTO)", LAYER_COLORS["TOP_SILK"]))

        # --- Layer: Board Outline ---
        if "OUTLINE" in layer_set and board.board_outline:
            olayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            od = ImageDraw.Draw(olayer, "RGBA")
            for ring in board.board_outline:
                _draw_polyline(od, vp, ring, max(0.15, 2.0 / vp.scale), LAYER_COLORS["OUTLINE"])
            canvas = Image.alpha_composite(canvas, olayer)

        if has_hl:
            for net_n, col in hl_map.items():
                legend_items.insert(0, (f"Highlight Net: {net_n}", col))

        title = options.title_override or (
            f"Net Highlight ({', '.join(options.highlight_nets)}) — {preset.title}"
            if has_hl
            else f"{preset.title}"
        )
        subtitle = f"Board: {board.title} | Focus: {focus_label} | Preset: {preset.name}"

    # =========================================================================
    # Engineer Smart Labels (Component Badges + Zoomed Pad Pin/Net Labels)
    # =========================================================================
    if options.show_labels:
        lbl_layer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        ld = ImageDraw.Draw(lbl_layer, "RGBA")
        font_comp = _load_font(12 if vp.scale < 50 else 14, bold=True)
        font_pin = _load_font(10 if vp.scale < 80 else 11, bold=True)

        # Component designator badges (sorted by pad count so important ICs win placement)
        comps_in_view = [c for c in board.components.values() if bbox_intersects(c.bbox, win)]
        comps_in_view.sort(key=lambda c: len(c.pads), reverse=True)
        for comp in comps_in_view[:60]:
            cx, cy = vp.to_px(comp.x, comp.y)
            tag = comp.designator
            tb = ld.textbbox((0, 0), tag, font=font_comp)
            tw, th = tb[2] - tb[0] + 8, tb[3] - tb[1] + 4
            pos = placer.try_place(cx, cy, tw, th)
            if pos:
                x1, y1, x2, y2 = pos
                ld.rounded_rectangle([x1, y1, x2, y2], radius=3, fill=(14, 22, 34, 210), outline=(110, 175, 230, 200), width=1)
                ld.text((x1 + 4, y1 + 1), tag, fill=(235, 246, 255, 255), font=font_comp)

        # When zoomed in to microscope level (>= 35 px/mm), label pad pin numbers & net names
        if vp.scale >= 35.0:
            for p in board.pads:
                if not bbox_intersects((p.cx - p.width, p.cy - p.height, p.cx + p.width, p.cy + p.height), win):
                    continue
                px, py = vp.to_px(p.cx, p.cy)
                txt = f"{p.pin_num}:{p.net}" if (vp.scale >= 75.0 and p.net) else p.pin_num
                if len(txt) > 12:
                    txt = txt[:11] + "…"
                tb = ld.textbbox((0, 0), txt, font=font_pin)
                tw, th = tb[2] - tb[0] + 4, tb[3] - tb[1] + 2
                pos = placer.try_place(px, py, tw, th, offsets=[(0, 0), (0, -th - 2), (0, th + 2)])
                if pos:
                    x1, y1, x2, y2 = pos
                    ld.rectangle([x1, y1, x2, y2], fill=(8, 12, 18, 185))
                    ld.text((x1 + 2, y1), txt, fill=(245, 250, 255, 240), font=font_pin)

        canvas = Image.alpha_composite(canvas, lbl_layer)

    # Draw defect / measurement annotations on top of everything
    _draw_annotations(canvas, vp, extra_annotations, placer)

    # Draw vertical thermal colorbar when in IR-Drop physics overlay mode
    if colorbar_meta is not None:
        _draw_thermal_colorbar(canvas, vp, colorbar_meta[0], colorbar_meta[1])

    # Draw header, scale bar, and legend
    _draw_header_and_legend(
        canvas,
        vp,
        title=title,
        subtitle=subtitle,
        legend_items=legend_items if options.show_legend else [],
    )

    out_str: Optional[str] = None
    if output_path is not None:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        canvas.convert("RGB").save(out_p, format="PNG", optimize=False)
        out_str = str(out_p)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return RenderResult(
        output_path=out_str,
        width_px=vp.width,
        height_px=vp.height,
        window_bbox_mm=win,
        scale_px_per_mm=round(vp.scale, 2),
        render_time_ms=elapsed_ms,
        focus_label=focus_label,
        preset=preset.name,
        island_report=island_report,
        diff_stats=diff_stats,
        physics_report=physics_report,
    )
