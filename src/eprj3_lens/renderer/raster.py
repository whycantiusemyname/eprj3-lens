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
    parse_annotate_spec,
    parse_halo_spec,
    parse_layer_spec,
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
    layers_spec: Optional[str] = None  # Free layer composition e.g. "GTL:0.85,GBL:0.35,GTS:0.55,DRL:1.0"
    flip_x: bool = False  # Horizontal mirror flip for bottom-side inspection
    source_mode: str = "eprj3"  # "eprj3" or "gerber"
    compare_mode: Optional[str] = None  # "side_by_side" or "onion_diff"
    compare_layer: str = "GTL"  # Layer role used for onion_diff when comparing two sources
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
    overlay: Optional[str] = None  # "ir_drop", "return_path", or "decoupling"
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
    grid_step_mm: Optional[float] = None  # Explicit fine grid step e.g. 0.5 or 1.0 mm
    show_minimap: bool = False  # Full-board outline inset with viewport red box
    halo_spec: Optional[str] = None  # Deterministic geometric offset halos e.g. "pad:0.15,outline:0.35,stiffener:0.80"
    annotate_spec: Optional[str] = None  # Pure-fact annotations e.g. "pin1,pin_num,net,refdes,cpl_arrow,gto_strokes"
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
    cpl_arrow_sources: Optional[Dict[str, List[str]]] = None

    def view_metadata(self, options: RenderOptions) -> Dict[str, Any]:
        data = {
            "output_path": self.output_path,
            "size_px": [self.width_px, self.height_px],
            "window_bbox_mm": [round(x, 3) for x in self.window_bbox_mm],
            "scale_px_per_mm": self.scale_px_per_mm,
            "render_time_ms": self.render_time_ms,
            "focus": self.focus_label,
            "preset": self.preset,
            "flipped": options.flip_x,
            "source_mode": options.source_mode,
        }
        if self.cpl_arrow_sources is not None:
            data["cpl_arrow_sources"] = self.cpl_arrow_sources
        return data


# --- Font loader (uses Windows Consolas / Segoe UI / DejaVu if available, clean fallback) ---

_FONT_CACHE: Dict[Tuple[int, bool, bool], ImageFont.ImageFont] = {}


def _needs_cjk_font(text: str) -> bool:
    return any(ord(ch) > 127 and ch not in "°²µ±×—·" for ch in (text or ""))


def _load_font(size: int, bold: bool = False, text: str = "") -> ImageFont.ImageFont:
    use_cjk = _needs_cjk_font(text)
    key = (size, bold, use_cjk)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    if use_cjk:
        candidates = (
            [
                r"C:\Windows\Fonts\msyhbd.ttc",
                r"C:\Windows\Fonts\msyh.ttc",
                r"C:\Windows\Fonts\simhei.ttf",
                r"C:\Windows\Fonts\simsun.ttc",
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            ]
            if bold
            else [
                r"C:\Windows\Fonts\msyh.ttc",
                r"C:\Windows\Fonts\simhei.ttf",
                r"C:\Windows\Fonts\simsun.ttc",
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            ]
        )
    else:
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
    if font is None and use_cjk:
        # Fallback to standard monospace/sans if no CJK font is installed
        return _load_font(size=size, bold=bold, text="")
    if font is None:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _dim_rgba(c: RGBA, factor: float) -> RGBA:
    f = max(0.05, min(1.0, factor))
    return (int(c[0] * (0.35 + 0.65 * f)), int(c[1] * (0.35 + 0.65 * f)), int(c[2] * (0.35 + 0.65 * f)), max(18, int(c[3] * f)))


def _scale_alpha(c: RGBA, opacity: float) -> RGBA:
    f = max(0.0, min(1.0, opacity))
    return (c[0], c[1], c[2], max(0, min(255, int(round(c[3] * f)))))


class _Viewport:
    """Maps Y-up board mm coordinates to Y-down image pixel coordinates (supporting horizontal mirror flip)."""

    def __init__(
        self,
        bbox: BBox,
        scale: float,
        pad_left: int = 58,
        pad_top: int = 56,
        pad_right: int = 24,
        pad_bottom: int = 52,
        flip_x: bool = False,
    ) -> None:
        self.bbox = bbox
        self.scale = scale
        self.pad_left = pad_left
        self.pad_top = pad_top
        self.pad_right = pad_right
        self.pad_bottom = pad_bottom
        self.flip_x = flip_x
        self.content_w = max(200, int(math.ceil((bbox[2] - bbox[0]) * scale)))
        self.content_h = max(200, int(math.ceil((bbox[3] - bbox[1]) * scale)))
        self.width = self.content_w + pad_left + pad_right
        self.height = self.content_h + pad_top + pad_bottom

    def to_px(self, x_mm: float, y_mm: float) -> Tuple[float, float]:
        if self.flip_x:
            px = self.pad_left + (self.bbox[2] - x_mm) * self.scale
        else:
            px = self.pad_left + (x_mm - self.bbox[0]) * self.scale
        py = self.pad_top + (self.bbox[3] - y_mm) * self.scale
        return (px, py)

    def ring_to_px(self, pts: Sequence[Point2D]) -> List[Tuple[float, float]]:
        y1, s, pl, pt = self.bbox[3], self.scale, self.pad_left, self.pad_top
        if self.flip_x:
            x1 = self.bbox[2]
            return [(pl + (x1 - x) * s, pt + (y1 - y) * s) for x, y in pts]
        x0 = self.bbox[0]
        return [(pl + (x - x0) * s, pt + (y1 - y) * s) for x, y in pts]

    def len_px(self, mm: float) -> float:
        return mm * self.scale


class _LabelPlacer:
    """Fast 2D collision-avoiding label placer so annotations never overlap."""

    def __init__(
        self,
        width: int,
        height: int,
        margin: int = 4,
        bounds: Optional[Tuple[int, int, int, int]] = None,
    ) -> None:
        self.width = width
        self.height = height
        self.margin = margin
        self.bounds = bounds or (60, 58, width - 14, height - 54)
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
            bx_min, by_min, bx_max, by_max = self.bounds
            if x1 < bx_min or y1 < by_min or x2 > bx_max or y2 > by_max:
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

    if role in ("GTL", "GBL", "G1", "G2"):
        lid = {"GTL": 1, "GBL": 2, "G1": 15, "G2": 16}[role]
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

    elif role in ("DRL", "DRILL", "VIA"):
        for v in board.vias:
            r = max(v.hole_diameter / 2.0, 0.12)
            if bbox_intersects((v.cx - r, v.cy - r, v.cx + r, v.cy + r), win):
                cx, cy = vp.to_px(v.cx, v.cy)
                rp = max(2.0, vp.len_px(r))
                draw.ellipse([cx - rp, cy - rp, cx + rp, cy + rp], fill=255)
        for p in board.pads:
            if p.hole_diameter > 0:
                r = p.hole_diameter / 2.0
                if bbox_intersects((p.cx - r, p.cy - r, p.cx + r, p.cy + r), win):
                    cx, cy = vp.to_px(p.cx, p.cy)
                    rp = max(2.0, vp.len_px(r))
                    draw.ellipse([cx - rp, cy - rp, cx + rp, cy + rp], fill=255)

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
        for txt in board.texts:
            if not txt.visible or txt.layer_id != silk_lid or not txt.text.strip():
                continue
            phys_h_mm = max(0.35, float(txt.font_size or 1.0))
            est_w_mm = phys_h_mm * max(1.0, len(txt.text) * 0.65)
            if not bbox_intersects(
                (txt.x - est_w_mm, txt.y - phys_h_mm * 1.5, txt.x + est_w_mm + 1.0, txt.y + phys_h_mm * 1.5),
                win,
            ):
                continue
            px, py = vp.to_px(txt.x, txt.y)
            fsize = max(6, min(220, int(round(vp.len_px(phys_h_mm) * 0.92))))
            tfont = _load_font(fsize, bold=False, text=txt.text)
            ang = float(getattr(txt, "angle", 0.0) or 0.0) % 360.0
            if abs(ang) < 1.0 or abs(ang - 360.0) < 1.0:
                draw.text((px, py - fsize), txt.text, fill=255, font=tfont)
            else:
                tb = draw.textbbox((0, 0), txt.text, font=tfont)
                tw = max(4, tb[2] - tb[0] + 6)
                th = max(4, tb[3] - tb[1] + 6)
                timg = Image.new("L", (tw, th), 0)
                ImageDraw.Draw(timg).text((2, 2), txt.text, fill=255, font=tfont)
                rot_ang = -ang if vp.flip_x else ang
                rimg = timg.rotate(rot_ang, expand=True, resample=Image.Resampling.BICUBIC)
                ox = int(round(px - rimg.width / 2))
                oy = int(round(py - rimg.height / 2))
                img.paste(255, (ox, oy), rimg)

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


def _draw_grid_and_axes(img: Image.Image, vp: _Viewport, explicit_step_mm: Optional[float] = None) -> None:
    draw = ImageDraw.Draw(img, "RGBA")
    x0, y0, x1, y1 = vp.bbox
    span = max(x1 - x0, y1 - y0)
    if explicit_step_mm is not None and explicit_step_mm > 0:
        minor = float(explicit_step_mm)
        major = minor * (4.0 if minor < 1.0 else 5.0)
    else:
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
    font_title = _load_font(16, bold=True, text=title)
    font_sub = _load_font(12, bold=False, text=subtitle)
    draw.text((14, 8), title, fill=(242, 248, 255, 255), font=font_title)
    draw.text((14, 31), subtitle, fill=(148, 174, 204, 255), font=font_sub)

    # Right-side scale badge in header
    scale_txt = f"eprj3-lens | {vp.scale:.1f} px/mm | {vp.bbox[2]-vp.bbox[0]:.1f}x{vp.bbox[3]-vp.bbox[1]:.1f} mm"
    tb = draw.textbbox((0, 0), scale_txt, font=font_sub)
    tw = tb[2] - tb[0]
    draw.text((vp.width - tw - 16, 18), scale_txt, fill=(118, 210, 255, 255), font=font_sub)

    _draw_scale_bar(draw, vp)

    if legend_items:
        font_leg = _load_font(11, bold=False, text="".join(lbl for lbl, _ in legend_items))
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

    # Map viewport content pixel centers -> grid indices (vectorized nearest/bilinear, respects flip_x)
    cw, ch = vp.content_w, vp.content_h
    px_x = np.arange(cw, dtype=np.float64)
    px_y = np.arange(ch, dtype=np.float64)
    if vp.flip_x:
        mm_x = vp.bbox[2] - px_x / vp.scale
    else:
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


def _draw_gerber_primitives_rgba(
    canvas: Image.Image,
    vp: _Viewport,
    gerber: GerberLayer,
    color: RGBA,
    opacity: float = 1.0,
) -> Image.Image:
    """Render a real RS-274X GerberLayer directly in RGBA (respecting dark/clear polarity)."""
    mask = _rasterize_binary_mask_gerber(gerber, vp)
    if not np.any(mask):
        return canvas
    c = _scale_alpha(color, opacity)
    arr = np.zeros((vp.height, vp.width, 4), dtype=np.uint8)
    arr[mask] = c
    return Image.alpha_composite(canvas, Image.fromarray(arr, mode="RGBA"))


def _render_gerber_stackup(
    canvas: Image.Image,
    vp: _Viewport,
    fab_pack: FabPack,
    layer_opacities: Dict[str, float],
    legend_items: List[Tuple[str, RGBA]],
) -> Image.Image:
    """Render real RS-274X Gerber layers + Excellon drills directly onto the microscope viewport."""
    role_map: List[Tuple[str, str, str, RGBA]] = [
        ("MECHANICAL", "GME", "Gerber Mechanical (GME)", LAYER_COLORS["MECHANICAL"]),
        ("BOT_COPPER", "GBL", "Gerber Bot Copper (GBL)", LAYER_COLORS["BOT_COPPER"]),
        ("TOP_COPPER", "GTL", "Gerber Top Copper (GTL)", LAYER_COLORS["TOP_COPPER"]),
        ("BOT_SOLDER_MASK", "GBS", "Gerber Bot Mask (GBS)", LAYER_COLORS["BOT_SOLDER_MASK"]),
        ("TOP_SOLDER_MASK", "GTS", "Gerber Top Mask (GTS)", LAYER_COLORS["TOP_SOLDER_MASK"]),
        ("BOT_PASTE_MASK", "GBP", "Gerber Bot Paste (GBP)", LAYER_COLORS["BOT_PASTE_MASK"]),
        ("TOP_PASTE_MASK", "GTP", "Gerber Top Paste (GTP)", LAYER_COLORS["TOP_PASTE_MASK"]),
        ("BOT_SILK", "GBO", "Gerber Bot Silk (GBO)", LAYER_COLORS["BOT_SILK"]),
        ("TOP_SILK", "GTO", "Gerber Top Silk (GTO)", LAYER_COLORS["TOP_SILK"]),
        ("OUTLINE", "GKO", "Gerber Outline (GKO)", LAYER_COLORS["OUTLINE"]),
    ]
    for canon_tok, role, label, base_col in role_map:
        op = layer_opacities.get(canon_tok)
        if op is None:
            continue
        gl = fab_pack.gerbers.get(role)
        if gl is None:
            continue
        canvas = _draw_gerber_primitives_rgba(canvas, vp, gl, base_col, opacity=op)
        legend_items.append((label, _scale_alpha(base_col, op)))

    # Render Excellon DRL hits if VIAS/DRL enabled
    if "VIAS" in layer_opacities and fab_pack.drill_files:
        op = layer_opacities["VIAS"]
        dlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        dd = ImageDraw.Draw(dlayer, "RGBA")
        win = vp.bbox
        ring_col = _scale_alpha((235, 240, 248, 240), op)
        hole_col = _scale_alpha(LAYER_COLORS["DRILL_HOLE"], op)
        for df in fab_pack.drill_files:
            for hit in df.hits:
                r = hit.diameter / 2.0
                if not bbox_intersects((hit.x - r - 0.5, hit.y - r - 0.5, hit.x + r + 0.5, hit.y + r + 0.5), win):
                    continue
                cx, cy = vp.to_px(hit.x, hit.y)
                rh = max(1.2, vp.len_px(r))
                dd.ellipse([cx - rh - 1.5, cy - rh - 1.5, cx + rh + 1.5, cy + rh + 1.5], outline=ring_col, width=2)
                dd.ellipse([cx - rh, cy - rh, cx + rh, cy + rh], fill=hole_col)
                if hit.slot_end is not None:
                    ex, ey = vp.to_px(hit.slot_end[0], hit.slot_end[1])
                    dd.line([(cx, cy), (ex, ey)], fill=hole_col, width=max(2, int(round(rh * 2))))
        canvas = Image.alpha_composite(canvas, dlayer)
        legend_items.append(("Excellon Drills (DRL)", ring_col))
    return canvas


def _parse_halo_colors(spec: Optional[str]) -> Dict[str, RGBA]:
    """Extract optional #rrggbb colors from a halo spec string."""
    colors: Dict[str, RGBA] = {}
    if not spec:
        return colors
    for raw_item in spec.split(","):
        item = raw_item.strip()
        if not item or ":" not in item:
            continue
        parts = [p.strip() for p in item.split(":")]
        if len(parts) == 3 and parts[2].startswith("#"):
            hex_s = parts[2][1:]
            if len(hex_s) == 6:
                try:
                    colors[parts[0].lower()] = (
                        int(hex_s[0:2], 16),
                        int(hex_s[2:4], 16),
                        int(hex_s[4:6], 16),
                        225,
                    )
                except ValueError:
                    pass
    return colors


def _draw_halos(
    canvas: Image.Image,
    vp: _Viewport,
    board: BoardModel,
    halos: Dict[str, float],
    legend_items: List[Tuple[str, RGBA]],
    halo_colors: Optional[Dict[str, RGBA]] = None,
    visible_sides: Optional[set] = None,
) -> Image.Image:
    """Draw pure deterministic geometric clearance offset reference dashed rings (zero guessing)."""
    if not halos:
        return canvas
    hlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hlayer, "RGBA")
    win = vp.bbox
    custom_colors = halo_colors or {}

    if "pad" in halos:
        d = halos["pad"]
        col: RGBA = custom_colors.get("pad", (90, 232, 255, 220))
        for p in board.pads:
            if visible_sides is not None and p.layer_id != 12 and p.layer_id not in visible_sides:
                continue
            pg = pad_to_polygon(p, expansion_mm=d)
            if not bbox_intersects(pg.bounds, win):
                continue
            _draw_dashed_polyline(hd, vp, list(pg.exterior.coords), width_px=2, color=col, dash_px=6, gap_px=4)
        legend_items.append((f"Halo: Pad +{d:.2f} mm", col))

    if "mask" in halos:
        d = halos["mask"]
        col_m: RGBA = custom_colors.get("mask", (0, 229, 255, 225))
        for p in board.pads:
            if p.layer_id == 12 and not p.plated:
                continue
            if visible_sides is not None and p.layer_id != 12 and p.layer_id not in visible_sides:
                continue
            side = 2 if (p.layer_id == 2 or (visible_sides == {2} and p.layer_id == 12)) else 1
            if side == 1:
                raw_exp = (
                    p.top_solder_expansion
                    if p.top_solder_expansion is not None
                    else board.design_rules.solder_pad_top_expan_mm
                )
            else:
                raw_exp = (
                    p.bot_solder_expansion
                    if p.bot_solder_expansion is not None
                    else board.design_rules.solder_pad_bot_expan_mm
                )
            if raw_exp is not None and raw_exp < -5.0:
                continue
            eff_mask_exp = raw_exp if raw_exp is not None else 0.0508
            pg = pad_to_polygon(p, expansion_mm=eff_mask_exp + d)
            if not bbox_intersects(pg.bounds, win):
                continue
            _draw_dashed_polyline(hd, vp, list(pg.exterior.coords), width_px=2, color=col_m, dash_px=6, gap_px=4)
        legend_items.append((f"Halo: Mask +{d:.2f} mm", col_m))

    if "via" in halos:
        d = halos["via"]
        col_v: RGBA = custom_colors.get("via", (255, 210, 80, 220))
        for v in board.vias:
            r = v.outer_diameter / 2.0 + d
            if not bbox_intersects((v.cx - r, v.cy - r, v.cx + r, v.cy + r), win):
                continue
            pts = [
                (v.cx + r * math.cos(2 * math.pi * k / 24), v.cy + r * math.sin(2 * math.pi * k / 24))
                for k in range(25)
            ]
            _draw_dashed_polyline(hd, vp, pts, width_px=2, color=col_v, dash_px=5, gap_px=4)
        legend_items.append((f"Halo: Via +{d:.2f} mm", col_v))

    if "outline" in halos and board.board_outline:
        d = halos["outline"]
        col_o: RGBA = custom_colors.get("outline", (255, 118, 225, 235))
        for ring in board.board_outline:
            if len(ring) >= 4:
                poly = Polygon(ring)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                inset = poly.buffer(-d)
                geoms = list(inset.geoms) if inset.geom_type == "MultiPolygon" else ([inset] if not inset.is_empty else [])
                for g in geoms:
                    _draw_dashed_polyline(hd, vp, list(g.exterior.coords), width_px=2, color=col_o, dash_px=9, gap_px=5)
        legend_items.append((f"Halo: Outline -{d:.2f} mm", col_o))

    if "stiffener" in halos and board.stiffener_outlines:
        d = halos["stiffener"]
        col_s: RGBA = custom_colors.get("stiffener", (255, 84, 102, 235))
        for ring in board.stiffener_outlines:
            if len(ring) >= 2:
                band = LineString(ring).buffer(d, quad_segs=6)
                if bbox_intersects(band.bounds, win):
                    _draw_shapely_polygon(hd, vp, band, fill=(255, 48, 72, 55))
                    geoms = list(band.geoms) if band.geom_type == "MultiPolygon" else [band]
                    for g in geoms:
                        _draw_dashed_polyline(hd, vp, list(g.exterior.coords), width_px=2, color=col_s, dash_px=8, gap_px=5)
                        for hole in g.interiors:
                            _draw_dashed_polyline(hd, vp, list(hole.coords), width_px=2, color=col_s, dash_px=8, gap_px=5)
        legend_items.append((f"Halo: Stiffener ±{d:.2f} mm", col_s))

    return Image.alpha_composite(canvas, hlayer)


def _draw_minimap(img: Image.Image, vp: _Viewport, board: BoardModel) -> None:
    """Draw a sleek full-board outline minimap in bottom-left with a red box marking the current viewport."""
    bx0, by0, bx1, by1 = board.bbox
    bw = max(1.0, bx1 - bx0)
    bh = max(1.0, by1 - by0)
    max_w, max_h = 165, 130
    s = min((max_w - 16) / bw, (max_h - 24) / bh)
    mw = int(round(bw * s)) + 16
    mh = int(round(bh * s)) + 24

    x0 = vp.pad_left + 12
    y0 = vp.height - vp.pad_bottom - 48 - mh
    if y0 < vp.pad_top + 10:
        return

    draw = ImageDraw.Draw(img, "RGBA")
    draw.rounded_rectangle(
        [x0, y0, x0 + mw, y0 + mh],
        radius=6,
        fill=(10, 14, 22, 228),
        outline=(80, 104, 132, 225),
        width=1,
    )
    font = _load_font(10, bold=True)
    draw.text((x0 + 7, y0 + 3), "MINIMAP", fill=(160, 200, 238, 255), font=font)

    ox = x0 + 8
    oy = y0 + 18

    def m_px(xm: float, ym: float) -> Tuple[float, float]:
        if vp.flip_x:
            return (ox + (bx1 - xm) * s, oy + (by1 - ym) * s)
        return (ox + (xm - bx0) * s, oy + (by1 - ym) * s)

    # Board outline
    if board.board_outline:
        for ring in board.board_outline:
            pts = [m_px(x, y) for x, y in ring]
            if len(pts) >= 2:
                draw.line(pts, fill=(195, 80, 210, 210), width=1)
    else:
        p1, p2 = m_px(bx0, by1), m_px(bx1, by0)
        draw.rectangle([min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1])], outline=(195, 80, 210, 210), width=1)

    # Faint component dots
    for c in board.components.values():
        cx, cy = m_px(c.x, c.y)
        draw.rectangle([cx - 1, cy - 1, cx + 1, cy + 1], fill=(120, 155, 190, 140))

    # Red viewport focus rectangle
    wx0 = max(bx0, vp.bbox[0])
    wy0 = max(by0, vp.bbox[1])
    wx1 = min(bx1, vp.bbox[2])
    wy1 = min(by1, vp.bbox[3])
    r1 = m_px(wx0, wy1)
    r2 = m_px(wx1, wy0)
    rx0, rx1 = min(r1[0], r2[0]), max(r1[0], r2[0])
    ry0, ry1 = min(r1[1], r2[1]), max(r1[1], r2[1])
    draw.rectangle([rx0, ry0, rx1, ry1], fill=(255, 42, 78, 55), outline=(255, 56, 92, 255), width=2)


def _draw_flip_badge(img: Image.Image, vp: _Viewport) -> None:
    """Draw crisp BOTTOM VIEW (MIRRORED) corner banner when --flip is enabled."""
    draw = ImageDraw.Draw(img, "RGBA")
    font = _load_font(12, bold=True)
    txt = "BOTTOM VIEW (MIRRORED)"
    tb = draw.textbbox((0, 0), txt, font=font)
    tw, th = tb[2] - tb[0] + 18, tb[3] - tb[1] + 10
    bx = vp.pad_left + 12
    by = vp.pad_top + 10
    draw.rounded_rectangle(
        [bx, by, bx + tw, by + th],
        radius=5,
        fill=(62, 24, 92, 232),
        outline=(215, 128, 255, 255),
        width=2,
    )
    draw.text((bx + 9, by + 4), txt, fill=(255, 242, 255, 255), font=font)


def _draw_pure_fact_annotations(
    canvas: Image.Image,
    vp: _Viewport,
    board: BoardModel,
    annotate_set: set,
    placer: _LabelPlacer,
    fab_pack: Optional[FabPack] = None,
    legend_items: Optional[List[Tuple[str, RGBA]]] = None,
    visible_sides: Optional[set] = None,
    arrow_sources: Optional[Dict[str, List[str]]] = None,
) -> Image.Image:
    """Render pure deterministic factual annotations: pin1, pin_num, net, refdes, cpl_arrow.

    When `visible_sides` is provided (e.g. `{2}` for bottom-only / mirrored views or `{1}` for top-only views),
    only components and pads belonging to the visible board side are annotated so opposite-side pad numbers
    never bleed into single-sided views.
    """
    if not annotate_set:
        return canvas
    win = vp.bbox

    alayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
    ad = ImageDraw.Draw(alayer, "RGBA")
    font_comp = _load_font(12 if vp.scale < 50 else 14, bold=True)
    font_pin = _load_font(10 if vp.scale < 80 else 11, bold=True)
    font_sm = _load_font(10, bold=True)

    # CPL rotation lookup (falls back to PCB component angle if CPL absent; strictly check `is not None` for 0.0°)
    cpl_rot_map: Dict[str, float] = {}
    if fab_pack is not None and fab_pack.cpl:
        for entry in fab_pack.cpl:
            if entry.rotation is not None:
                cpl_rot_map[entry.designator.strip().upper()] = float(entry.rotation)

    def _comp_visible(c: Any) -> bool:
        if not visible_sides:
            return True
        return int(c.layer_id) in visible_sides

    def _pad_visible(p: Any) -> bool:
        if not visible_sides:
            return True
        lid = int(p.layer_id)
        if lid in visible_sides:
            return True
        # Multi-layer (PTH, layer_id==12) pads are visible on both sides, unless owned by an opposite-side SMD-only component
        if lid == 12:
            if p.designator and p.designator in board.components:
                comp = board.components[p.designator]
                return int(comp.layer_id) in visible_sides or any(int(cp.layer_id) == 12 for cp in comp.pads)
            return True
        return False

    comps_in_view = [c for c in board.components.values() if bbox_intersects(c.bbox, win) and _comp_visible(c)]
    comps_in_view.sort(key=lambda c: len(c.pads), reverse=True)

    # 1. Pin-1 gold indicator dots/markers
    if "pin1" in annotate_set:
        for comp in comps_in_view:
            p1 = None
            for p in comp.pads:
                if p.pin_num.upper() in ("1", "A1"):
                    p1 = p
                    break
            if p1 is None:
                continue
            px, py = vp.to_px(p1.cx, p1.cy)
            r = max(4.0, min(9.0, vp.len_px(min(p1.width, p1.height) * 0.35)))
            ad.ellipse([px - r - 2, py - r - 2, px + r + 2, py + r + 2], fill=(16, 18, 24, 210), outline=(255, 214, 0, 255), width=2)
            ad.ellipse([px - r * 0.55, py - r * 0.55, px + r * 0.55, py + r * 0.55], fill=(255, 214, 0, 255))
            pos = placer.try_place(px, py, 20, 14, offsets=[(16, -14), (-16, -14), (16, 14), (-16, 14)])
            if pos:
                ad.rounded_rectangle(list(pos), radius=2, fill=(48, 36, 6, 225), outline=(255, 214, 0, 240), width=1)
                ad.text((pos[0] + 3, pos[1] + 1), "P1", fill=(255, 232, 90, 255), font=font_sm)
        if legend_items is not None:
            legend_items.append(("Pin-1 Marker (P1)", (255, 214, 0, 255)))

    # 2. CPL 0° / Rotation orientation arrows
    if "cpl_arrow" in annotate_set:
        colors = {"cpl": (0, 240, 255, 245), "pcb_fallback": (255, 180, 70, 245)}
        sources: Dict[str, List[str]] = {"cpl": [], "pcb_fallback": []}
        for comp in comps_in_view[:60]:
            cpl_ang = cpl_rot_map.get(comp.designator.strip().upper())
            origin = "cpl" if cpl_ang is not None else "pcb_fallback"
            arrow_col = colors[origin]
            sources[origin].append(comp.designator)
            ang = cpl_ang if cpl_ang is not None else comp.angle
            rad = math.radians(ang)
            # Arrow length scaled nicely to component size
            cb = comp.bbox
            comp_span = max(0.8, min(cb[2] - cb[0], cb[3] - cb[1]) * 0.45)
            dx_mm = math.cos(rad) * comp_span
            dy_mm = math.sin(rad) * comp_span
            p0 = vp.to_px(comp.x, comp.y)
            p1 = vp.to_px(comp.x + dx_mm, comp.y + dy_mm)
            # Ensure arrow is visible in px
            vdx, vdy = p1[0] - p0[0], p1[1] - p0[1]
            vlen = math.hypot(vdx, vdy)
            if vlen < 16.0 and vlen > 1e-4:
                p1 = (p0[0] + vdx / vlen * 18.0, p0[1] + vdy / vlen * 18.0)
                vdx, vdy = p1[0] - p0[0], p1[1] - p0[1]
                vlen = math.hypot(vdx, vdy)
            if vlen > 1e-4:
                ux, uy = vdx / vlen, vdy / vlen
                ad.line([p0, p1], fill=arrow_col, width=2)
                # Arrowhead
                ah = 7.0
                left = (p1[0] - ux * ah - uy * ah * 0.55, p1[1] - uy * ah + ux * ah * 0.55)
                right = (p1[0] - ux * ah + uy * ah * 0.55, p1[1] - uy * ah - ux * ah * 0.55)
                ad.polygon([p1, left, right], fill=arrow_col)
                lbl = f"{int(round(ang)) % 360}°"
                pos = placer.try_place(p1[0], p1[1], 28, 13, offsets=[(14, -8), (-14, -8), (14, 10), (-14, 10)])
                if pos:
                    ad.rectangle(list(pos), fill=(8, 28, 38, 215), outline=arrow_col, width=1)
                    ad.text((pos[0] + 2, pos[1] + 1), lbl, fill=(190, 250, 255, 255), font=font_sm)
        if legend_items is not None:
            if sources["cpl"]:
                legend_items.append(("CPL rotation", colors["cpl"]))
            if sources["pcb_fallback"]:
                legend_items.append(("PCB angle (fallback)", colors["pcb_fallback"]))
        if arrow_sources is not None:
            arrow_sources.update(sources)

    # 3. Component designator badges (refdes)
    if "refdes" in annotate_set:
        for comp in comps_in_view[:60]:
            cx, cy = vp.to_px(comp.x, comp.y)
            tag = comp.designator
            tb = ad.textbbox((0, 0), tag, font=font_comp)
            tw, th = tb[2] - tb[0] + 8, tb[3] - tb[1] + 4
            pos = placer.try_place(cx, cy, tw, th)
            if pos:
                x1, y1, x2, y2 = pos
                ad.rounded_rectangle([x1, y1, x2, y2], radius=3, fill=(14, 22, 34, 215), outline=(110, 175, 230, 210), width=1)
                ad.text((x1 + 4, y1 + 1), tag, fill=(235, 246, 255, 255), font=font_comp)

    # 4. Pad pin_num and/or net labels
    if "pin_num" in annotate_set or "net" in annotate_set:
        want_pin = "pin_num" in annotate_set
        want_net = "net" in annotate_set
        for p in board.pads:
            if not _pad_visible(p):
                continue
            if not bbox_intersects((p.cx - p.width, p.cy - p.height, p.cx + p.width, p.cy + p.height), win):
                continue
            px, py = vp.to_px(p.cx, p.cy)
            if want_pin and want_net and p.net:
                txt = f"{p.pin_num}:{p.net}"
            elif want_net and p.net:
                txt = p.net
            elif want_pin:
                txt = p.pin_num
            else:
                continue
            if len(txt) > 13:
                txt = txt[:12] + "…"
            tb = ad.textbbox((0, 0), txt, font=font_pin)
            tw, th = tb[2] - tb[0] + 4, tb[3] - tb[1] + 2
            pos = placer.try_place(px, py, tw, th, offsets=[(0, 0), (0, -th - 2), (0, th + 2)])
            if pos:
                x1, y1, x2, y2 = pos
                ad.rectangle([x1, y1, x2, y2], fill=(8, 12, 18, 190))
                ad.text((x1 + 2, y1), txt, fill=(245, 250, 255, 245), font=font_pin)

    return Image.alpha_composite(canvas, alayer)


def _render_single_panel(
    board: BoardModel,
    options: RenderOptions,
    fab_pack: Optional[FabPack] = None,
    annotations: Optional[Sequence[Annotation]] = None,
    ir_result: Optional[Any] = None,
    return_path_result: Optional[Any] = None,
    decoupling_results: Optional[Sequence[Any]] = None,
    compare_board: Optional[BoardModel] = None,
    compare_fab: Optional[FabPack] = None,
    forced_win: Optional[BBox] = None,
    forced_scale: Optional[float] = None,
    viewport_pads: Optional[Tuple[int, int, int, int]] = None,
    draw_header: bool = True,
    draw_flip_badge: bool = True,
    draw_scale_bar: bool = True,
    arrow_sources: Optional[Dict[str, List[str]]] = None,
) -> Tuple[Image.Image, _Viewport, str, str, Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Internal single-viewport renderer returning the composited RGBA image + stats."""
    if options.source_mode not in ("gerber", "eprj3"):
        raise ValueError("source_mode must be eprj3 or gerber")
    preset: ViewPreset = get_preset(options.preset)
    layer_opacities: Dict[str, float] = (
        parse_layer_spec(options.layers_spec)
        if options.layers_spec
        else preset.to_layer_opacity_map()
    )

    has_top_layers = any(
        layer_opacities.get(k, 0.0) > 0.0
        for k in ("TOP_COPPER", "TOP_POUR", "PADS_TOP", "TOP_SOLDER_MASK", "TOP_PASTE_MASK", "TOP_SILK")
    )
    has_bot_layers = any(
        layer_opacities.get(k, 0.0) > 0.0
        for k in ("BOT_COPPER", "BOT_POUR", "PADS_BOT", "BOT_SOLDER_MASK", "BOT_PASTE_MASK", "BOT_SILK")
    )
    visible_sides: Optional[set] = None
    if has_bot_layers and not has_top_layers:
        visible_sides = {2}
    elif has_top_layers and not has_bot_layers:
        visible_sides = {1}
    elif options.flip_x and has_bot_layers:
        visible_sides = {2}

    # Resolve the side before substituting its artwork, even for silk-only views.
    ann_set = parse_annotate_spec(options.annotate_spec)
    silk_token, silk_role = ("BOT_SILK", "GBO") if visible_sides == {2} else ("TOP_SILK", "GTO")
    silk_overlay = None
    if "gto_strokes" in ann_set and fab_pack is not None:
        silk_overlay = fab_pack.gerbers.get(silk_role)
    silk_opacity = layer_opacities.get(silk_token, 1.0)

    if forced_win is not None:
        win = forced_win
        focus_label = options.focus_component or options.focus_net or "compare_window"
    else:
        win, focus_label = resolve_focus_bbox(
            board,
            component=options.focus_component,
            net=options.focus_net,
            bbox=options.focus_bbox,
            margin_mm=options.margin_mm,
        )
    span_w = max(0.5, win[2] - win[0])
    span_h = max(0.5, win[3] - win[1])

    if forced_scale is not None:
        scale = forced_scale
    elif options.scale_px_per_mm is not None:
        scale = float(options.scale_px_per_mm)
        max_dim = 4096
        if span_w * scale > max_dim or span_h * scale > max_dim:
            scale = min(max_dim / span_w, max_dim / span_h)
    else:
        avail_w = options.max_width - 82
        avail_h = options.max_height - 108
        scale = min(avail_w / span_w, avail_h / span_h)
        min_scale = max(options.min_width / span_w, 12.0)
        if span_w * min_scale <= options.max_width and span_h * min_scale <= options.max_height:
            scale = max(scale, min_scale)

    if viewport_pads is not None:
        pl, pt, pr, pb = viewport_pads
        vp = _Viewport(win, scale, pad_left=pl, pad_top=pt, pad_right=pr, pad_bottom=pb, flip_x=options.flip_x)
    else:
        vp = _Viewport(win, scale, flip_x=options.flip_x)
    canvas = Image.new("RGBA", (vp.width, vp.height), CANVAS_BG)
    placer = _LabelPlacer(
        vp.width,
        vp.height,
        bounds=(vp.pad_left + 2, vp.pad_top + 2, vp.width - vp.pad_right - 2, vp.height - vp.pad_bottom - 2),
    )
    if options.show_legend:
        placer.reserve(vp.width - 280, vp.pad_top, vp.width, vp.pad_top + 240)
    if options.show_minimap:
        placer.reserve(vp.pad_left, vp.height - vp.pad_bottom - 200, vp.pad_left + 190, vp.height)
    if draw_scale_bar:
        placer.reserve(vp.pad_left, vp.height - vp.pad_bottom - 44, vp.pad_left + 230, vp.height - vp.pad_bottom)

    # Subtle board substrate inside board_outline
    if board.board_outline:
        sub_layer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sub_layer, "RGBA")
        for ring in board.board_outline:
            if len(ring) >= 3:
                sd.polygon(vp.ring_to_px(ring), fill=BOARD_SUBSTRATE)
        canvas = Image.alpha_composite(canvas, sub_layer)

    if options.show_grid:
        _draw_grid_and_axes(canvas, vp, explicit_step_mm=options.grid_step_mm)

    legend_items: List[Tuple[str, RGBA]] = []
    island_report: Optional[Dict[str, Any]] = None
    diff_stats: Optional[Dict[str, Any]] = None
    physics_report: Optional[Dict[str, Any]] = None
    extra_annotations: List[Annotation] = list(annotations or [])
    colorbar_meta: Optional[Tuple[float, List[str]]] = None

    # =========================================================================
    # DUAL-SOURCE ONION DIFF MODE (eprj3 vs eprj3 OR eprj3 vs Gerber)
    # =========================================================================
    if options.compare_mode == "onion_diff" and (compare_board is not None or compare_fab is not None):
        role = (options.diff_gerber_layer or options.compare_layer or "GTL").upper()

        def _rasterize_drl_fab(fp: FabPack) -> np.ndarray:
            dimg = Image.new("L", (vp.width, vp.height), 0)
            dd = ImageDraw.Draw(dimg)
            for df in fp.drill_files:
                for hit in df.hits:
                    r = max(hit.diameter / 2.0, 0.12)
                    if not bbox_intersects((hit.x - r, hit.y - r, hit.x + r, hit.y + r), win):
                        continue
                    cx, cy = vp.to_px(hit.x, hit.y)
                    rp = max(2.0, vp.len_px(r))
                    dd.ellipse([cx - rp, cy - rp, cx + rp, cy + rp], fill=255)
            return np.array(dimg, dtype=np.uint8) > 127

        if options.source_mode == "gerber":
            if fab_pack is None:
                raise ValueError("Gerber A requires --gerber for --source gerber (MCP: gerber_path)")
            if role == "DRL" and fab_pack.drill_files:
                mask_a = _rasterize_drl_fab(fab_pack)
                a_label = "Gerber A DRL"
            elif role in fab_pack.gerbers:
                mask_a = _rasterize_binary_mask_gerber(fab_pack.gerbers[role], vp)
                a_label = f"Gerber A {role}"
            else:
                raise ValueError(f"Gerber A missing layer '{role}' for onion_diff")
        else:
            mask_a = _rasterize_binary_mask_source(board, vp, role)
            a_label = board.title

        if compare_fab is not None and role == "DRL" and compare_fab.drill_files and (options.source_mode == "gerber" or compare_board is None):
            mask_b = _rasterize_drl_fab(compare_fab)
            b_label = "Gerber B DRL"
        elif compare_fab is not None and role in compare_fab.gerbers and (options.source_mode == "gerber" or compare_board is None):
            mask_b = _rasterize_binary_mask_gerber(compare_fab.gerbers[role], vp)
            b_label = f"Gerber B {role}" if options.source_mode == "gerber" else f"Gerber {role}"
        elif compare_board is not None:
            mask_b = _rasterize_binary_mask_source(compare_board, vp, role)
            b_label = compare_board.title
        else:
            raise ValueError(f"Compare target missing layer '{role}' for onion_diff")

        content_mask = np.zeros_like(mask_a, dtype=bool)
        content_mask[vp.pad_top : vp.height - vp.pad_bottom, vp.pad_left : vp.width - vp.pad_right] = True
        m_a = mask_a & content_mask
        m_b = mask_b & content_mask
        both = m_a & m_b
        a_only = m_a & (~m_b)
        b_only = (~m_a) & m_b

        px_area_mm2 = 1.0 / (vp.scale * vp.scale)
        both_px, a_px, b_px = int(both.sum()), int(a_only.sum()), int(b_only.sum())
        union_px = both_px + a_px + b_px
        iou = (both_px / union_px) if union_px > 0 else 1.0
        diff_stats = {
            "layer_role": role,
            "compare_mode": "onion_diff",
            "match_mm2": round(both_px * px_area_mm2, 4),
            "source_a_only_mm2": round(a_px * px_area_mm2, 4),
            "source_b_only_mm2": round(b_px * px_area_mm2, 4),
            "source_only_mm2": round(a_px * px_area_mm2, 4),
            "gerber_only_mm2": round(b_px * px_area_mm2, 4),
            "iou": round(iou, 4),
            "mismatch_pct": round(100.0 * (1.0 - iou), 2),
        }

        ctx_layer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        cd = ImageDraw.Draw(ctx_layer, "RGBA")
        if role in ("DRL", "DRILL", "VIA"):
            for p in board.pads:
                pg = pad_to_polygon(p)
                if bbox_intersects(pg.bounds, win):
                    _draw_shapely_polygon(cd, vp, pg, fill=(95, 125, 165, 95), outline=(140, 175, 220, 150))
        for ring in board.board_outline:
            _draw_polyline(cd, vp, ring, 0.14, (240, 72, 235, 160))
        canvas = Image.alpha_composite(canvas, ctx_layer)

        arr = np.zeros((vp.height, vp.width, 4), dtype=np.uint8)
        arr[both] = DIFF_MATCH_COLOR
        arr[a_only] = DIFF_SOURCE_ONLY
        arr[b_only] = DIFF_GERBER_ONLY
        canvas = Image.alpha_composite(canvas, Image.fromarray(arr, mode="RGBA"))

        legend_items = [
            (f"Match ({diff_stats['match_mm2']:.2f} mm²)", DIFF_MATCH_COLOR),
            (f"A Only: {a_label[:16]} ({diff_stats['source_a_only_mm2']:.2f} mm²)", DIFF_SOURCE_ONLY),
            (f"B Only: {b_label[:16]} ({diff_stats['source_b_only_mm2']:.2f} mm²)", DIFF_GERBER_ONLY),
        ]
        title = options.title_override or f"Onion Diff [{role}]: {a_label} vs {b_label}  [IoU={iou*100:.1f}%]"
        subtitle = f"Focus: {focus_label} | Green = Match | Magenta = A Only | Amber = B Only"

    # =========================================================================
    # PURE GERBER SOURCE MODE (--source gerber)
    # =========================================================================
    elif options.source_mode == "gerber":
        if fab_pack is None or not (fab_pack.gerbers or fab_pack.drill_files):
            raise ValueError("--source gerber requires --gerber with Gerber or drill data")
        canvas = _render_gerber_stackup(canvas, vp, fab_pack, layer_opacities, legend_items)
        if silk_token in layer_opacities:
            silk_overlay = None  # Already composited at the requested opacity.
        title = options.title_override or f"Manufacturing Gerber View — {board.title}"
        inputs = " + ".join(name for name, present in (("RS-274X Gerber", fab_pack.gerbers), ("Excellon DRL", fab_pack.drill_files)) if present)
        subtitle = f"Source: {inputs} | Focus: {focus_label} | Layers: {options.layers_spec or preset.name}"

    # =========================================================================
    # PHYSICS OVERLAY A: 2D DC IR-Drop & Current-Density Thermal Camera
    # =========================================================================
    elif options.overlay == "ir_drop" or ir_result is not None:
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
    # PHYSICS OVERLAY C: Decoupling Capacitor 3D Copper Loop Overlay
    # =========================================================================
    elif options.overlay == "decoupling" or decoupling_results is not None:
        from ..physics import StackupConfig, evaluate_all_decoupling_loops

        if decoupling_results is None:
            stackup = StackupConfig.from_copper(
                copper=options.overlay_copper,
                substrate=options.overlay_substrate,  # type: ignore[arg-type]
            )
            decoupling_results = evaluate_all_decoupling_loops(board, stackup)

        loops_list = list(decoupling_results)
        loops_sorted = sorted(loops_list, key=lambda r: float(r.total_loop_mm), reverse=True)
        physics_report = {
            "count": len(loops_sorted),
            "decoupling_loops": [r.to_summary_dict() for r in loops_sorted[:12]],
        }

        # Dimmed real PCB geometry context underneath
        ctx = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        cd = ImageDraw.Draw(ctx, "RGBA")
        for ring in board.board_outline:
            _draw_polyline(cd, vp, ring, max(0.15, 2.0 / vp.scale), (220, 72, 220, 195))
        for pour in board.pours:
            if pour.net.upper() in ("GND", "PGND", "AGND", "DGND"):
                for g in pour_to_polygons(pour):
                    if bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(cd, vp, g, fill=(28, 84, 72, 48))
        for tr in board.tracks:
            tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
            if bbox_intersects(tb, win):
                _draw_thick_segment(cd, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, (92, 108, 128, 52))
        for p in board.pads:
            pg = pad_to_polygon(p)
            if bbox_intersects(pg.bounds, win):
                _draw_shapely_polygon(cd, vp, pg, fill=(105, 122, 145, 72), outline=(145, 165, 190, 108), outline_width=1)
        canvas = Image.alpha_composite(canvas, ctx)

        ov = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov, "RGBA")

        def _loop_label(loop: Any) -> str:
            if not loop.connected:
                return "No path found in copper graph"
            return f"{loop.total_loop_mm:.1f}mm / {loop.estimated_inductance_nh:.1f}nH"

        top_loops = loops_sorted[:8]
        for loop in top_loops:
            is_blocker = loop.severity == "BLOCKER"
            pwr_glow: RGBA = (255, 52, 72, 120) if is_blocker else (255, 126, 36, 115)
            pwr_core: RGBA = (255, 74, 88, 255) if is_blocker else (255, 152, 42, 255)
            gnd_glow: RGBA = (0, 210, 255, 115)
            gnd_core: RGBA = (255, 226, 68, 255)

            pwr_pts = list(getattr(loop, "power_path_pts_mm", []) or [])
            _draw_polyline(od, vp, pwr_pts, max(0.28, 5.0 / vp.scale), pwr_glow)
            _draw_polyline(od, vp, pwr_pts, max(0.16, 3.0 / vp.scale), pwr_core)

            gnd_pts = list(getattr(loop, "gnd_path_pts_mm", []) or [])
            if len(gnd_pts) >= 2:
                _draw_dashed_polyline(od, vp, gnd_pts, width_px=5, color=gnd_glow, dash_px=12, gap_px=6)
                _draw_dashed_polyline(od, vp, gnd_pts, width_px=3, color=gnd_core, dash_px=12, gap_px=6)

            # Highlight IC pad (coral diamond) and Cap pad (cyan square)
            ix, iy = vp.to_px(*loop.ic_pwr_mm)
            od.polygon([(ix, iy - 7), (ix + 7, iy), (ix, iy + 7), (ix - 7, iy)], fill=pwr_core, outline=(255, 255, 255, 255))
            cx, cy = vp.to_px(*loop.cap_pwr_mm)
            od.rectangle([cx - 6, cy - 6, cx + 6, cy + 6], fill=(0, 215, 255, 240), outline=(255, 255, 255, 255), width=2)

            if getattr(loop, "ic_gnd_mm", None):
                igx, igy = vp.to_px(*loop.ic_gnd_mm)
                od.ellipse([igx - 5, igy - 5, igx + 5, igy + 5], fill=gnd_core, outline=(0, 215, 255, 255), width=2)
            if getattr(loop, "cap_gnd_mm", None):
                cgx, cgy = vp.to_px(*loop.cap_gnd_mm)
                od.ellipse([cgx - 5, cgy - 5, cgx + 5, cgy + 5], fill=gnd_core, outline=(0, 215, 255, 255), width=2)

            mid_x = 0.5 * (loop.ic_pwr_mm[0] + loop.cap_pwr_mm[0])
            mid_y = 0.5 * (loop.ic_pwr_mm[1] + loop.cap_pwr_mm[1])
            ann_sev = "ERROR" if is_blocker else ("WARNING" if loop.severity == "WARN" else "INFO")
            extra_annotations.append(
                Annotation(
                    mid_x,
                    mid_y,
                    f"{loop.ic_ref}<->{loop.cap_ref} ({loop.power_net}): {_loop_label(loop)}",
                    ann_sev,
                )
            )

        canvas = Image.alpha_composite(canvas, ov)

        worst_str = (
            f"Worst={loops_sorted[0].ic_ref}<->{loops_sorted[0].cap_ref} "
            f"({_loop_label(loops_sorted[0])}, {loops_sorted[0].severity})"
            if loops_sorted
            else "No decoupling loops discovered"
        )
        legend_items = [
            ("Power Path (IC <-> Cap)", (255, 130, 42, 255)),
            ("GND Return Path", (255, 226, 68, 255)),
            ("IC Power Pin", (255, 74, 88, 255)),
            ("Decoupling Cap Pad", (0, 215, 255, 255)),
        ]
        title = options.title_override or f"3D Decoupling Loop Analysis — {board.title} [{len(loops_sorted)} loops]"
        subtitle = f"Top {len(top_loops)} loops overlaid | {worst_str}"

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

        def net_color(base: RGBA, net: str, op: float = 1.0) -> RGBA:
            c = _scale_alpha(base, op)
            if not has_hl:
                return c
            if net in hl_map:
                return _scale_alpha(hl_map[net], op)
            return _dim_rgba(c, dim_f)

        # Free layer compositor map (preset acts as syntactic sugar when --layers is not set)
        def lop(tok: str) -> float:
            return layer_opacities.get(tok, 0.0)

        # --- Layer: Mechanical / FPC Stiffener (GME) + optional 0.8mm danger band ---
        if lop("MECHANICAL") > 0 and board.stiffener_outlines:
            op = lop("MECHANICAL")
            mlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            md = ImageDraw.Draw(mlayer, "RGBA")
            for ring in board.stiffener_outlines:
                if len(ring) >= 3:
                    p = Polygon(ring)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if not p.is_empty and bbox_intersects(p.bounds, win):
                        _draw_shapely_polygon(md, vp, p, fill=_scale_alpha(LAYER_COLORS["STIFFENER_FILL"], op))
                if lop("STIFFENER_DANGER") > 0 and len(ring) >= 2:
                    danger = LineString(ring).buffer(0.8, quad_segs=6)
                    if bbox_intersects(danger.bounds, win):
                        _draw_shapely_polygon(md, vp, danger, fill=_scale_alpha(LAYER_COLORS["STIFFENER_DANGER"], lop("STIFFENER_DANGER")), outline=(255, 65, 90, 210), outline_width=1)
                _draw_polyline(md, vp, ring, 0.22, _scale_alpha(LAYER_COLORS["MECHANICAL"], op))
            canvas = Image.alpha_composite(canvas, mlayer)
            legend_items.append(("GME Mechanical / Stiffener", _scale_alpha(LAYER_COLORS["MECHANICAL"], op)))
            if lop("STIFFENER_DANGER") > 0:
                legend_items.append(("0.8mm Edge Reference Band", LAYER_COLORS["STIFFENER_DANGER"]))

        # --- Layer: Bottom Pour & Copper (GBL) ---
        if lop("BOT_POUR") > 0:
            op = lop("BOT_POUR")
            blayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            bd = ImageDraw.Draw(blayer, "RGBA")
            for pour in board.pours:
                if pour.layer_id == 2:
                    c = net_color(LAYER_COLORS["BOT_POUR"], pour.net, op)
                    if has_hl and pour.net in hl_map:
                        c = (c[0], c[1], c[2], int(125 * op))
                    for poly in pour_to_polygons(pour):
                        if bbox_intersects(poly.bounds, win):
                            _draw_shapely_polygon(bd, vp, poly, fill=c)
            canvas = Image.alpha_composite(canvas, blayer)

        if lop("BOT_COPPER") > 0:
            op = lop("BOT_COPPER")
            blayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            bd = ImageDraw.Draw(blayer, "RGBA")
            for fill in board.fills:
                if fill.layer_id == 2:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(bd, vp, g, fill=net_color(LAYER_COLORS["BOT_COPPER"], fill.net, op))
            for tr in board.tracks:
                if tr.layer_id == 2:
                    tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
                    if bbox_intersects(tb, win):
                        _draw_thick_segment(bd, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, net_color(LAYER_COLORS["BOT_COPPER"], tr.net, op))
            canvas = Image.alpha_composite(canvas, blayer)
            if not has_hl:
                legend_items.append(("Bottom Copper (GBL)", _scale_alpha(LAYER_COLORS["BOT_COPPER"], op)))

        # --- Layers: Inner2 (L16 / G2) & Inner1 (L15 / G1) for 4-layer boards ---
        for lid, pour_tok, cop_tok, label_txt in (
            (16, "INNER2_POUR", "INNER2_COPPER", "Inner2 Copper (G2 / L16)"),
            (15, "INNER1_POUR", "INNER1_COPPER", "Inner1 Copper (G1 / L15)"),
        ):
            if lop(pour_tok) > 0:
                op = lop(pour_tok)
                ilayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
                idraw = ImageDraw.Draw(ilayer, "RGBA")
                for pour in board.pours:
                    if pour.layer_id == lid:
                        c = net_color(LAYER_COLORS[pour_tok], pour.net, op)
                        for poly in pour_to_polygons(pour):
                            if bbox_intersects(poly.bounds, win):
                                _draw_shapely_polygon(idraw, vp, poly, fill=c)
                canvas = Image.alpha_composite(canvas, ilayer)
            if lop(cop_tok) > 0:
                op = lop(cop_tok)
                ilayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
                idraw = ImageDraw.Draw(ilayer, "RGBA")
                for fill in board.fills:
                    if fill.layer_id == lid:
                        g = fill_to_polygon(fill)
                        if g is not None and bbox_intersects(g.bounds, win):
                            _draw_shapely_polygon(idraw, vp, g, fill=net_color(LAYER_COLORS[cop_tok], fill.net, op))
                for tr in board.tracks:
                    if tr.layer_id == lid:
                        tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
                        if bbox_intersects(tb, win):
                            _draw_thick_segment(idraw, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, net_color(LAYER_COLORS[cop_tok], tr.net, op))
                canvas = Image.alpha_composite(canvas, ilayer)
                if not has_hl:
                    legend_items.append((label_txt, _scale_alpha(LAYER_COLORS[cop_tok], op)))

        # --- Layer: Top Pour & Copper (GTL) ---
        if lop("TOP_POUR") > 0:
            op = lop("TOP_POUR")
            tlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            td = ImageDraw.Draw(tlayer, "RGBA")
            for pour in board.pours:
                if pour.layer_id == 1:
                    c = net_color(LAYER_COLORS["TOP_POUR"], pour.net, op)
                    if has_hl and pour.net in hl_map:
                        c = (c[0], c[1], c[2], int(130 * op))
                    for poly in pour_to_polygons(pour):
                        if bbox_intersects(poly.bounds, win):
                            _draw_shapely_polygon(td, vp, poly, fill=c)
            canvas = Image.alpha_composite(canvas, tlayer)

        if lop("TOP_COPPER") > 0:
            op = lop("TOP_COPPER")
            tlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            td = ImageDraw.Draw(tlayer, "RGBA")
            for fill in board.fills:
                if fill.layer_id == 1:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(td, vp, g, fill=net_color(LAYER_COLORS["TOP_COPPER"], fill.net, op))
            for tr in board.tracks:
                if tr.layer_id == 1:
                    tb = (min(tr.x1, tr.x2) - tr.width, min(tr.y1, tr.y2) - tr.width, max(tr.x1, tr.x2) + tr.width, max(tr.y1, tr.y2) + tr.width)
                    if bbox_intersects(tb, win):
                        _draw_thick_segment(td, vp, tr.x1, tr.y1, tr.x2, tr.y2, tr.width, net_color(LAYER_COLORS["TOP_COPPER"], tr.net, op))
            canvas = Image.alpha_composite(canvas, tlayer)
            if not has_hl:
                legend_items.append(("Top Copper (GTL)", _scale_alpha(LAYER_COLORS["TOP_COPPER"], op)))

        # --- Layer: Pads (Top / Bot / Multi with individual opacity) ---
        want_top_pads = max(lop("PADS"), lop("PADS_TOP"))
        want_bot_pads = max(lop("PADS"), lop("PADS_BOT"))
        if want_top_pads > 0 or want_bot_pads > 0:
            player = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            pd = ImageDraw.Draw(player, "RGBA")
            for p in board.pads:
                if p.layer_id == 1 and want_top_pads <= 0:
                    continue
                if p.layer_id == 2 and want_bot_pads <= 0:
                    continue
                op = want_top_pads if p.layer_id == 1 else (want_bot_pads if p.layer_id == 2 else max(want_top_pads, want_bot_pads))
                pg = pad_to_polygon(p)
                if not bbox_intersects(pg.bounds, win):
                    continue
                base_c = (
                    LAYER_COLORS["MULTI_PAD"]
                    if p.layer_id == 12
                    else (LAYER_COLORS["TOP_PAD"] if p.layer_id == 1 else LAYER_COLORS["BOT_PAD"])
                )
                fill_c = net_color(base_c, p.net, op)
                out_c = (255, 255, 255, int(210 * op)) if (has_hl and p.net in hl_map) else (255, 200, 175, int(110 * op))
                _draw_shapely_polygon(pd, vp, pg, fill=fill_c, outline=out_c, outline_width=1)
                if p.hole_diameter > 1e-4:
                    cx, cy = vp.to_px(p.cx, p.cy)
                    rh = max(1.0, vp.len_px(p.hole_diameter / 2.0))
                    pd.ellipse([cx - rh, cy - rh, cx + rh, cy + rh], fill=LAYER_COLORS["DRILL_HOLE"])
            canvas = Image.alpha_composite(canvas, player)

        # --- Layer: Bottom Solder Mask (GBS) ---
        if lop("BOT_SOLDER_MASK") > 0:
            op = lop("BOT_SOLDER_MASK")
            bsmlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            bsmd = ImageDraw.Draw(bsmlayer, "RGBA")
            fill_c = _scale_alpha(LAYER_COLORS["BOT_SOLDER_MASK"], op)
            out_c = _scale_alpha((165, 140, 255, 225), op)
            def_exp = board.design_rules.solder_pad_bot_expan_mm if board.design_rules.solder_pad_bot_expan_mm is not None else 0.0508
            for p in board.pads:
                if p.layer_id in (2, 12):
                    exp = p.bot_solder_expansion if p.bot_solder_expansion is not None else def_exp
                    if exp < -5.0:
                        continue
                    pg = pad_to_polygon(p, expansion_mm=exp)
                    if bbox_intersects(pg.bounds, win):
                        _draw_shapely_polygon(bsmd, vp, pg, fill=fill_c, outline=out_c, outline_width=1)
            for fill in board.fills:
                if fill.layer_id == 6:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(bsmd, vp, g, fill=fill_c, outline=out_c, outline_width=1)
            canvas = Image.alpha_composite(canvas, bsmlayer)
            legend_items.append(("Bottom Solder Mask (GBS)", fill_c))

        # --- Layer: Top Solder Mask (GTS) ---
        if lop("TOP_SOLDER_MASK") > 0:
            op = lop("TOP_SOLDER_MASK")
            smlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            smd = ImageDraw.Draw(smlayer, "RGBA")
            fill_c = _scale_alpha(LAYER_COLORS["TOP_SOLDER_MASK"], op)
            out_c = _scale_alpha((190, 140, 255, 220), op)
            def_exp = board.design_rules.solder_pad_top_expan_mm if board.design_rules.solder_pad_top_expan_mm is not None else 0.0508
            for p in board.pads:
                if p.layer_id in (1, 12):
                    exp = p.top_solder_expansion if p.top_solder_expansion is not None else def_exp
                    if exp < -5.0:
                        continue
                    pg = pad_to_polygon(p, expansion_mm=exp)
                    if bbox_intersects(pg.bounds, win):
                        _draw_shapely_polygon(smd, vp, pg, fill=fill_c, outline=out_c, outline_width=1)
            for fill in board.fills:
                if fill.layer_id == 5:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(smd, vp, g, fill=fill_c, outline=out_c, outline_width=1)
            canvas = Image.alpha_composite(canvas, smlayer)
            legend_items.append(("Top Solder Mask (GTS)", fill_c))

        # --- Layer: Bottom Paste Mask (GBP) ---
        if lop("BOT_PASTE_MASK") > 0:
            op = lop("BOT_PASTE_MASK")
            bpmlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            bpmd = ImageDraw.Draw(bpmlayer, "RGBA")
            fill_c = _scale_alpha(LAYER_COLORS["BOT_PASTE_MASK"], op)
            out_c = _scale_alpha((130, 240, 225, 240), op)
            for p in board.pads:
                if p.layer_id == 2 and p.is_smd and not p.paste_disabled:
                    pg = pad_to_polygon(p, expansion_mm=(p.bot_paste_expansion or 0.0))
                    if bbox_intersects(pg.bounds, win):
                        _draw_shapely_polygon(bpmd, vp, pg, fill=fill_c, outline=out_c, outline_width=2)
            for fill in board.fills:
                if fill.layer_id == 8:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(bpmd, vp, g, fill=fill_c, outline=out_c, outline_width=2)
            canvas = Image.alpha_composite(canvas, bpmlayer)
            legend_items.append(("Bottom Paste Stencil (GBP L8)", fill_c))

        # --- Layer: Top Paste Mask (GTP) ---
        if lop("TOP_PASTE_MASK") > 0:
            op = lop("TOP_PASTE_MASK")
            pmlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            pmd = ImageDraw.Draw(pmlayer, "RGBA")
            fill_c = _scale_alpha(LAYER_COLORS["TOP_PASTE_MASK"], op)
            out_c = _scale_alpha((160, 255, 240, 250), op)
            for p in board.pads:
                if p.layer_id == 1 and p.is_smd and not p.paste_disabled:
                    pg = pad_to_polygon(p, expansion_mm=(p.top_paste_expansion or 0.0))
                    if bbox_intersects(pg.bounds, win):
                        _draw_shapely_polygon(pmd, vp, pg, fill=fill_c, outline=out_c, outline_width=2)
            for fill in board.fills:
                if fill.layer_id == 7:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        _draw_shapely_polygon(pmd, vp, g, fill=fill_c, outline=out_c, outline_width=2)
            canvas = Image.alpha_composite(canvas, pmlayer)
            legend_items.append(("Top Paste Stencil (GTP L7)", fill_c))

        # --- Layer: Top Assembly (L9 GTA) ---
        if lop("TOP_ASSEMBLY") > 0:
            op = lop("TOP_ASSEMBLY")
            l9_fills = [f for f in board.fills if f.layer_id == 9]
            if l9_fills:
                alayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
                ad = ImageDraw.Draw(alayer, "RGBA")
                shown_any = False
                for fill in l9_fills:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        shown_any = True
                        _draw_shapely_polygon(ad, vp, g, fill=_scale_alpha(LAYER_COLORS["TOP_ASSEMBLY"], op), outline=(255, 200, 40, 255), outline_width=2)
                if shown_any:
                    canvas = Image.alpha_composite(canvas, alayer)
                    legend_items.append(("Layer 9 Assembly (GTA - NOT Paste!)", _scale_alpha(LAYER_COLORS["TOP_ASSEMBLY"], op)))

        # --- Layer: Vias / Drills (DRL) ---
        if lop("VIAS") > 0:
            op = lop("VIAS")
            vlayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            vd = ImageDraw.Draw(vlayer, "RGBA")
            for v in board.vias:
                r = v.outer_diameter / 2.0
                if not bbox_intersects((v.cx - r, v.cy - r, v.cx + r, v.cy + r), win):
                    continue
                vx, vy = vp.to_px(v.cx, v.cy)
                rp = max(1.5, vp.len_px(r))
                rh = max(0.8, vp.len_px(v.hole_diameter / 2.0))
                vc = net_color(LAYER_COLORS["VIA_RING"], v.net, op)
                vd.ellipse([vx - rp, vy - rp, vx + rp, vy + rp], fill=vc)
                vd.ellipse([vx - rh, vy - rh, vx + rh, vy + rh], fill=_scale_alpha(LAYER_COLORS["DRILL_HOLE"], op))
            canvas = Image.alpha_composite(canvas, vlayer)

        # --- Layer: Silkscreen (GTO / GBO) ---
        if silk_overlay is not None:
            # The plot replaces all source artwork on this face, including text and pin-1 dots.
            layer_opacities.pop(silk_token, None)
        if lop("TOP_SILK") > 0 or lop("BOT_SILK") > 0:
            slayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            sd = ImageDraw.Draw(slayer, "RGBA")
            silk_lids = []
            if lop("TOP_SILK") > 0:
                silk_lids.append(3)
            if lop("BOT_SILK") > 0:
                silk_lids.append(4)
            for poly in board.polys:
                if poly.layer_id in silk_lids and len(poly.points) >= 2:
                    xs = [pt[0] for pt in poly.points]
                    ys = [pt[1] for pt in poly.points]
                    if bbox_intersects((min(xs), min(ys), max(xs), max(ys)), win):
                        op = lop("TOP_SILK") if poly.layer_id == 3 else lop("BOT_SILK")
                        col = _scale_alpha(LAYER_COLORS["TOP_SILK"] if poly.layer_id == 3 else LAYER_COLORS["BOT_SILK"], op)
                        if has_hl:
                            col = _dim_rgba(col, 0.35)
                        _draw_polyline(sd, vp, poly.points, max(0.10, poly.width), col)
            for fill in board.fills:
                if fill.layer_id in silk_lids:
                    g = fill_to_polygon(fill)
                    if g is not None and bbox_intersects(g.bounds, win):
                        op = lop("TOP_SILK") if fill.layer_id == 3 else lop("BOT_SILK")
                        col = _scale_alpha(LAYER_COLORS["TOP_SILK"] if fill.layer_id == 3 else LAYER_COLORS["BOT_SILK"], op)
                        if has_hl:
                            col = _dim_rgba(col, 0.35)
                        _draw_shapely_polygon(sd, vp, g, fill=col)
            for txt in board.texts:
                if not txt.visible or txt.layer_id not in silk_lids or not txt.text.strip():
                    continue
                phys_h_mm = max(0.35, float(txt.font_size or 1.0))
                est_w_mm = phys_h_mm * max(1.0, len(txt.text) * 0.65)
                if not bbox_intersects(
                    (txt.x - est_w_mm, txt.y - phys_h_mm * 1.5, txt.x + est_w_mm + 1.0, txt.y + phys_h_mm * 1.5),
                    win,
                ):
                    continue
                px, py = vp.to_px(txt.x, txt.y)
                # Scale faithfully to physical font height in mm (never clamp large banners down to 26 px)
                fsize = max(6, min(260, int(round(vp.len_px(phys_h_mm) * 0.92))))
                op = lop("TOP_SILK") if txt.layer_id == 3 else lop("BOT_SILK")
                col = _scale_alpha(LAYER_COLORS["TOP_SILK"] if txt.layer_id == 3 else LAYER_COLORS["BOT_SILK"], op)
                if has_hl:
                    col = _dim_rgba(col, 0.45)
                tfont = _load_font(fsize, bold=False, text=txt.text)
                ang = float(getattr(txt, "angle", 0.0) or 0.0) % 360.0
                if abs(ang) < 1.0 or abs(ang - 360.0) < 1.0:
                    sd.text((px, py - fsize), txt.text, fill=col, font=tfont)
                else:
                    tb = sd.textbbox((0, 0), txt.text, font=tfont)
                    tw = max(4, tb[2] - tb[0] + 6)
                    th = max(4, tb[3] - tb[1] + 6)
                    timg = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
                    ImageDraw.Draw(timg, "RGBA").text((2, 2), txt.text, fill=col, font=tfont)
                    rot_ang = -ang if vp.flip_x else ang
                    rimg = timg.rotate(rot_ang, expand=True, resample=Image.Resampling.BICUBIC)
                    slayer.alpha_composite(rimg, (int(round(px - rimg.width / 2)), int(round(py - rimg.height / 2))))
            canvas = Image.alpha_composite(canvas, slayer)
            if lop("TOP_SILK") > 0 and not has_hl:
                legend_items.append(("Top Silkscreen (GTO)", _scale_alpha(LAYER_COLORS["TOP_SILK"], lop("TOP_SILK"))))
            if lop("BOT_SILK") > 0 and not has_hl:
                legend_items.append(("Bottom Silkscreen (GBO)", _scale_alpha(LAYER_COLORS["BOT_SILK"], lop("BOT_SILK"))))

        # --- Layer: Board Outline (GKO) ---
        if lop("OUTLINE") > 0 and board.board_outline:
            op = lop("OUTLINE")
            olayer = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
            od = ImageDraw.Draw(olayer, "RGBA")
            for ring in board.board_outline:
                _draw_polyline(od, vp, ring, max(0.15, 2.0 / vp.scale), _scale_alpha(LAYER_COLORS["OUTLINE"], op))
            canvas = Image.alpha_composite(canvas, olayer)

        if has_hl:
            for net_n, col in hl_map.items():
                legend_items.insert(0, (f"Highlight Net: {net_n}", col))

        layer_desc = options.layers_spec if options.layers_spec else preset.name
        title = options.title_override or (
            f"Net Highlight ({', '.join(options.highlight_nets)}) — {preset.title}"
            if has_hl
            else (f"Custom Layers ({options.layers_spec})" if options.layers_spec else f"{preset.title}")
        )
        subtitle = f"Board: {board.title} | Focus: {focus_label} | Layers: {layer_desc}" + (" | MIRRORED" if options.flip_x else "")

    # =========================================================================
    # Pure-Fact Geometric Offset Halos (--halo pad:0.15,mask:0.15,outline:0.35,stiffener:0.80)
    # =========================================================================
    halos = parse_halo_spec(options.halo_spec)
    if halos:
        canvas = _draw_halos(
            canvas,
            vp,
            board,
            halos,
            legend_items,
            halo_colors=_parse_halo_colors(options.halo_spec),
            visible_sides=visible_sides,
        )

    # =========================================================================
    # Pure-Fact Annotations (--annotate or default smart labels, filtered by visible board side)
    # =========================================================================

    if silk_overlay is not None:
        color = LAYER_COLORS[silk_token]
        canvas = _draw_gerber_primitives_rgba(canvas, vp, silk_overlay, color, opacity=silk_opacity)
        legend_items.append((f"Real Gerber {silk_role} Strokes", _scale_alpha(color, silk_opacity)))

    if options.annotate_spec:
        canvas = _draw_pure_fact_annotations(
            canvas, vp, board, ann_set, placer, fab_pack=fab_pack, legend_items=legend_items, visible_sides=visible_sides,
            arrow_sources=arrow_sources,
        )
    elif options.show_labels:
        default_ann = {"refdes"}
        if vp.scale >= 35.0:
            default_ann.add("pin_num")
        if vp.scale >= 75.0:
            default_ann.add("net")
        canvas = _draw_pure_fact_annotations(
            canvas, vp, board, default_ann, placer, fab_pack=fab_pack, legend_items=None, visible_sides=visible_sides
        )

    # Draw defect / measurement annotations on top of everything
    _draw_annotations(canvas, vp, extra_annotations, placer)

    # Draw vertical thermal colorbar when in IR-Drop physics overlay mode
    if colorbar_meta is not None:
        _draw_thermal_colorbar(canvas, vp, colorbar_meta[0], colorbar_meta[1])

    # Draw full-board minimap if requested (--minimap)
    if options.show_minimap:
        _draw_minimap(canvas, vp, board)

    # Draw mirrored bottom-view corner banner when --flip is active
    if options.flip_x and draw_flip_badge:
        _draw_flip_badge(canvas, vp)

    # Draw header, scale bar, and legend
    if draw_header:
        _draw_header_and_legend(
            canvas,
            vp,
            title=title,
            subtitle=subtitle,
            legend_items=legend_items if options.show_legend else [],
        )
    elif draw_scale_bar:
        _draw_scale_bar(ImageDraw.Draw(canvas, "RGBA"), vp)

    return canvas, vp, focus_label, preset.name, island_report, diff_stats, physics_report


def render_board_view(
    board: BoardModel,
    options: RenderOptions,
    output_path: Optional[str | Path] = None,
    fab_pack: Optional[FabPack] = None,
    annotations: Optional[Sequence[Annotation]] = None,
    ir_result: Optional[Any] = None,
    return_path_result: Optional[Any] = None,
    decoupling_results: Optional[Sequence[Any]] = None,
    compare_board: Optional[BoardModel] = None,
    compare_fab: Optional[FabPack] = None,
) -> RenderResult:
    """Render an engineer-grade composable PCB microscope PNG (supports free layers, flip, Gerber source, side_by_side & onion_diff)."""
    t0 = time.perf_counter()

    arrow_sources: Dict[str, List[str]] = {}
    # Handle Side-by-Side dual-source comparison cleanly on the exact same viewport
    if options.compare_mode == "side_by_side" and (compare_board is not None or compare_fab is not None):
        opts_a = RenderOptions(**{**options.__dict__, "compare_mode": None, "max_width": min(options.max_width, 1100)})
        if not opts_a.title_override:
            opts_a.title_override = f"LEFT (Source A): {board.title} [{options.source_mode}]"
        img_a, vp_a, focus_label, preset_name, isl_r, diff_r, phys_r = _render_single_panel(
            board,
            opts_a,
            fab_pack=fab_pack,
            annotations=annotations,
            ir_result=ir_result,
            return_path_result=return_path_result,
            decoupling_results=decoupling_results,
        )
        opts_b = RenderOptions(**{**options.__dict__, "compare_mode": None})
        if compare_fab is not None and compare_board is None:
            opts_b.source_mode = "gerber"
            b_board = board
            b_fab = compare_fab
            if not opts_b.title_override:
                opts_b.title_override = f"RIGHT (Source B): Real Gerber Pack"
        else:
            b_board = compare_board or board
            b_fab = compare_fab or fab_pack
            if not opts_b.title_override:
                opts_b.title_override = f"RIGHT (Source B): {b_board.title}"

        img_b, _, _, _, _, _, _ = _render_single_panel(
            b_board, opts_b, fab_pack=b_fab, forced_win=vp_a.bbox, forced_scale=vp_a.scale
        )
        gap = 8
        total_w = img_a.width + gap + img_b.width
        total_h = max(img_a.height, img_b.height)
        combined = Image.new("RGBA", (total_w, total_h), (48, 62, 82, 255))
        combined.paste(img_a, (0, 0))
        combined.paste(img_b, (img_a.width + gap, 0))
        canvas = combined
        out_w, out_h, win, scale = total_w, total_h, vp_a.bbox, vp_a.scale
    else:
        canvas, vp, focus_label, preset_name, isl_r, diff_r, phys_r = _render_single_panel(
            board,
            options,
            fab_pack=fab_pack,
            annotations=annotations,
            ir_result=ir_result,
            return_path_result=return_path_result,
            decoupling_results=decoupling_results,
            compare_board=compare_board,
            compare_fab=compare_fab,
            arrow_sources=arrow_sources,
        )
        out_w, out_h, win, scale = vp.width, vp.height, vp.bbox, vp.scale

    out_str: Optional[str] = None
    if output_path is not None:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        canvas.convert("RGB").save(out_p, format="PNG", optimize=False)
        out_str = str(out_p)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return RenderResult(
        output_path=out_str,
        width_px=out_w,
        height_px=out_h,
        window_bbox_mm=win,
        scale_px_per_mm=round(scale, 2),
        render_time_ms=elapsed_ms,
        focus_label=focus_label,
        preset=preset_name,
        island_report=isl_r,
        diff_stats=diff_r,
        physics_report=phys_r,
        cpl_arrow_sources=arrow_sources or None,
    )
