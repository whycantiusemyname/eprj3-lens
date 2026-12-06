"""Fast 2D multi-layer anti-aliased SDF copper rasterizer directly on eprj3-lens BoardModel."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import Polygon

from ..models import BBox, BoardModel, Pad, Point2D
from ..spatial import fill_to_polygon, pad_to_polygon, pour_to_polygons


@dataclass
class RasterGrid:
    """Uniform 2D copper coverage grid covering a board or region bounding box (mm, Y-up)."""

    origin_x_mm: float
    origin_y_mm: float
    pitch_mm: float
    nx: int
    ny: int
    layers: List[int]
    coverage: Dict[int, np.ndarray]  # layer_id -> float64 array (ny, nx) in [0, 1]

    def xy_to_ij(self, x_mm: float, y_mm: float) -> Tuple[int, int]:
        ix = int(round((x_mm - self.origin_x_mm) / self.pitch_mm))
        iy = int(round((y_mm - self.origin_y_mm) / self.pitch_mm))
        ix = max(0, min(self.nx - 1, ix))
        iy = max(0, min(self.ny - 1, iy))
        return iy, ix

    def ij_to_xy(self, iy: int, ix: int) -> Tuple[float, float]:
        return (
            self.origin_x_mm + ix * self.pitch_mm,
            self.origin_y_mm + iy * self.pitch_mm,
        )

    def coords_1d(self) -> Tuple[np.ndarray, np.ndarray]:
        xs = self.origin_x_mm + np.arange(self.nx, dtype=np.float64) * self.pitch_mm
        ys = self.origin_y_mm + np.arange(self.ny, dtype=np.float64) * self.pitch_mm
        return xs, ys


def detect_copper_layers(board: BoardModel) -> List[int]:
    """Return sorted active copper layer IDs present on the board (at least [1, 2])."""
    lids = {1, 2}
    for tr in board.tracks:
        if tr.layer_id in (1, 2) or 15 <= tr.layer_id <= 46:
            lids.add(tr.layer_id)
    for pr in board.pours:
        if pr.layer_id in (1, 2) or 15 <= pr.layer_id <= 46:
            lids.add(pr.layer_id)
    for fl in board.fills:
        if fl.layer_id in (1, 2) or 15 <= fl.layer_id <= 46:
            lids.add(fl.layer_id)
    return sorted(lids)


def _slice_bounds(
    min_x: float,
    min_y: float,
    max_x: float,
    max_y: float,
    ox: float,
    oy: float,
    h: float,
    nx: int,
    ny: int,
) -> Optional[Tuple[int, int, int, int]]:
    ix0 = max(0, int(math.floor((min_x - ox) / h)) - 1)
    ix1 = min(nx, int(math.ceil((max_x - ox) / h)) + 2)
    iy0 = max(0, int(math.floor((min_y - oy) / h)) - 1)
    iy1 = min(ny, int(math.ceil((max_y - oy) / h)) + 2)
    if ix0 >= ix1 or iy0 >= iy1:
        return None
    return iy0, iy1, ix0, ix1


def _paint_segment_sdf(
    arr: np.ndarray,
    p0: Point2D,
    p1: Point2D,
    width_mm: float,
    ox: float,
    oy: float,
    h: float,
) -> None:
    """Anti-aliased capsule SDF paint preserving exact cross-sectional width integral."""
    ny, nx = arr.shape
    r = max(width_mm / 2.0, 0.01)
    x0, y0 = p0
    x1, y1 = p1
    bounds = _slice_bounds(
        min(x0, x1) - r - h,
        min(y0, y1) - r - h,
        max(x0, x1) + r + h,
        max(y0, y1) + r + h,
        ox,
        oy,
        h,
        nx,
        ny,
    )
    if bounds is None:
        return
    iy0, iy1, ix0, ix1 = bounds
    xs = ox + np.arange(ix0, ix1, dtype=np.float64) * h
    ys = oy + np.arange(iy0, iy1, dtype=np.float64) * h
    xx, yy = np.meshgrid(xs, ys)

    dx = x1 - x0
    dy = y1 - y0
    len2 = dx * dx + dy * dy
    if len2 < 1e-12:
        dist = np.hypot(xx - x0, yy - y0)
    else:
        t = np.clip(((xx - x0) * dx + (yy - y0) * dy) / len2, 0.0, 1.0)
        dist = np.hypot(xx - (x0 + t * dx), yy - (y0 + t * dy))

    cov = np.clip((r - dist) / h + 0.5, 0.0, 1.0)
    arr[iy0:iy1, ix0:ix1] = np.maximum(arr[iy0:iy1, ix0:ix1], cov)


def _paint_circle_sdf(
    arr: np.ndarray,
    cx: float,
    cy: float,
    radius_mm: float,
    ox: float,
    oy: float,
    h: float,
) -> None:
    ny, nx = arr.shape
    r = max(radius_mm, 0.02)
    bounds = _slice_bounds(cx - r - h, cy - r - h, cx + r + h, cy + r + h, ox, oy, h, nx, ny)
    if bounds is None:
        return
    iy0, iy1, ix0, ix1 = bounds
    xs = ox + np.arange(ix0, ix1, dtype=np.float64) * h
    ys = oy + np.arange(iy0, iy1, dtype=np.float64) * h
    xx, yy = np.meshgrid(xs, ys)
    dist = np.hypot(xx - cx, yy - cy)
    cov = np.clip((r - dist) / h + 0.5, 0.0, 1.0)
    arr[iy0:iy1, ix0:ix1] = np.maximum(arr[iy0:iy1, ix0:ix1], cov)


def _paint_shapely_polygon_pil(
    arr: np.ndarray,
    poly: Polygon,
    ox: float,
    oy: float,
    h: float,
    subtract: bool = False,
) -> None:
    """Fast Pillow rasterization for complex polygons (with interior holes) onto (ny, nx) grid."""
    if poly is None or poly.is_empty:
        return
    if poly.geom_type == "MultiPolygon":
        for g in poly.geoms:
            _paint_shapely_polygon_pil(arr, g, ox, oy, h, subtract=subtract)
        return
    if poly.geom_type != "Polygon":
        return

    ny, nx = arr.shape
    minx, miny, maxx, maxy = poly.bounds
    bounds = _slice_bounds(minx, miny, maxx, maxy, ox, oy, h, nx, ny)
    if bounds is None:
        return
    iy0, iy1, ix0, ix1 = bounds
    w_px = ix1 - ix0
    h_px = iy1 - iy0

    # Render at 2x supersampling for clean sub-pixel edge coverage
    ss = 2
    img = Image.new("L", (w_px * ss, h_px * ss), 0)
    draw = ImageDraw.Draw(img)

    def to_local(coords: Sequence[Tuple[float, float]]) -> List[Tuple[float, float]]:
        return [(((x - ox) / h - ix0) * ss, ((y - oy) / h - iy0) * ss) for x, y in coords]

    ext = to_local(list(poly.exterior.coords))
    if len(ext) >= 3:
        draw.polygon(ext, fill=255)
        for hole in poly.interiors:
            hp = to_local(list(hole.coords))
            if len(hp) >= 3:
                draw.polygon(hp, fill=0)

    # Box-downsample 2x2 to float64 [0, 1]
    raw = np.asarray(img, dtype=np.float64) / 255.0
    cov = raw.reshape(h_px, ss, w_px, ss).mean(axis=(1, 3))
    if subtract:
        arr[iy0:iy1, ix0:ix1] *= 1.0 - cov
    else:
        arr[iy0:iy1, ix0:ix1] = np.maximum(arr[iy0:iy1, ix0:ix1], cov)


def _paint_pad_sdf(
    arr: np.ndarray,
    pad: Pad,
    ox: float,
    oy: float,
    h: float,
) -> None:
    """Anti-aliased SDF pad paint (supports RECT, ELLIPSE, OVAL, and POLYGON pads)."""
    if pad.shape.upper() == "POLYGON" and len(pad.polygon_pts) >= 3:
        _paint_shapely_polygon_pil(arr, pad_to_polygon(pad), ox, oy, h, subtract=False)
        return

    ny, nx = arr.shape
    hw = max(pad.width / 2.0, 0.05)
    hh = max(pad.height / 2.0, 0.05)
    rmax = math.hypot(hw, hh)
    bounds = _slice_bounds(
        pad.cx - rmax - h,
        pad.cy - rmax - h,
        pad.cx + rmax + h,
        pad.cy + rmax + h,
        ox,
        oy,
        h,
        nx,
        ny,
    )
    if bounds is None:
        return
    iy0, iy1, ix0, ix1 = bounds
    xs = ox + np.arange(ix0, ix1, dtype=np.float64) * h
    ys = oy + np.arange(iy0, iy1, dtype=np.float64) * h
    xx, yy = np.meshgrid(xs, ys)
    dx = xx - pad.cx
    dy = yy - pad.cy
    if abs(pad.angle) > 1e-6:
        rad = math.radians(-pad.angle)
        c, s = math.cos(rad), math.sin(rad)
        lx = dx * c - dy * s
        ly = dx * s + dy * c
    else:
        lx, ly = dx, dy

    shape = pad.shape.upper()
    if shape in ("ELLIPSE", "CIRCLE"):
        norm = np.hypot(lx / hw, ly / hh)
        dist = (norm - 1.0) * min(hw, hh)
    elif shape == "OVAL":
        if hw >= hh:
            clx = np.clip(np.abs(lx) - (hw - hh), 0.0, None)
            dist = np.hypot(clx, ly) - hh
        else:
            cly = np.clip(np.abs(ly) - (hh - hw), 0.0, None)
            dist = np.hypot(lx, cly) - hw
    else:
        qx = np.abs(lx) - hw
        qy = np.abs(ly) - hh
        dist = np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0)) + np.minimum(np.maximum(qx, qy), 0.0)

    cov = np.clip(-dist / h + 0.5, 0.0, 1.0)
    arr[iy0:iy1, ix0:ix1] = np.maximum(arr[iy0:iy1, ix0:ix1], cov)


def rasterize_net_from_board(
    board: BoardModel,
    net_name: str,
    pitch_mm: float = 0.15,
    layers: Optional[List[int]] = None,
    bbox_mm: Optional[BBox] = None,
) -> RasterGrid:
    """Rasterize all copper primitives belonging to `net_name` from eprj3-lens BoardModel."""
    use_layers = sorted(layers if layers is not None else detect_copper_layers(board))
    min_x, min_y, max_x, max_y = bbox_mm if bbox_mm is not None else board.bbox

    # Guard against huge memory allocation on very large boards if pitch is too tiny
    span_x = max(1.0, max_x - min_x)
    span_y = max(1.0, max_y - min_y)
    max_cells_per_layer = 320_000  # ~565x565 -> solves in < 0.8s even on complex boards
    est_cells = (span_x / pitch_mm) * (span_y / pitch_mm)
    eff_pitch = pitch_mm
    if est_cells > max_cells_per_layer:
        eff_pitch = math.sqrt((span_x * span_y) / max_cells_per_layer)

    nx = max(4, int(math.ceil(span_x / eff_pitch)) + 1)
    ny = max(4, int(math.ceil(span_y / eff_pitch)) + 1)
    cov: Dict[int, np.ndarray] = {lid: np.zeros((ny, nx), dtype=np.float64) for lid in use_layers}

    # 1. Copper Pours (POUR / POURED polygons, respecting interior holes!)
    for pour in board.pours:
        if pour.net == net_name and pour.layer_id in cov:
            for poly in pour_to_polygons(pour):
                _paint_shapely_polygon_pil(cov[pour.layer_id], poly, min_x, min_y, eff_pitch, subtract=False)

    # 2. Copper Fills (solid polygons on copper layers)
    for fill in board.fills:
        if fill.net == net_name and fill.layer_id in cov:
            g = fill_to_polygon(fill)
            if g is not None:
                _paint_shapely_polygon_pil(cov[fill.layer_id], g, min_x, min_y, eff_pitch, subtract=False)

    # 3. Copper Tracks (anti-aliased capsule SDF)
    for tr in board.tracks:
        if tr.net == net_name and tr.layer_id in cov:
            _paint_segment_sdf(cov[tr.layer_id], (tr.x1, tr.y1), (tr.x2, tr.y2), tr.width, min_x, min_y, eff_pitch)

    # 4. Pads (SMD + multi-layer PTH)
    for pad in board.pads:
        if pad.net != net_name:
            continue
        target_lids = use_layers if pad.layer_id == 12 else ([pad.layer_id] if pad.layer_id in cov else [])
        for lid in target_lids:
            _paint_pad_sdf(cov[lid], pad, min_x, min_y, eff_pitch)

    # 5. Via annular rings
    for via in board.vias:
        if via.net != net_name:
            continue
        r_via = max(via.outer_diameter / 2.0, via.hole_diameter / 2.0 + 0.08)
        for lid in use_layers:
            _paint_circle_sdf(cov[lid], via.cx, via.cy, r_via, min_x, min_y, eff_pitch)

    # 6. Subtract multi-layer mechanical slot cutouts (layer 12 non-copper fills with no net)
    for fill in board.fills:
        if fill.layer_id == 12 and not fill.net:
            g = fill_to_polygon(fill)
            if g is not None:
                for lid in use_layers:
                    _paint_shapely_polygon_pil(cov[lid], g, min_x, min_y, eff_pitch, subtract=True)

    return RasterGrid(
        origin_x_mm=min_x,
        origin_y_mm=min_y,
        pitch_mm=eff_pitch,
        nx=nx,
        ny=ny,
        layers=use_layers,
        coverage=cov,
    )
