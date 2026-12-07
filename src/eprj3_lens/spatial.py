"""Fast spatial indexing (Shapely STRtree) and on-demand semantic slicer for eprj3-lens."""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .models import (
    LAYER_ID_TO_NAME,
    BBox,
    BoardModel,
    Component,
    FillPolygon,
    Pad,
    Point2D,
    PolyStroke,
    PourRegion,
    TextItem,
    Track,
    Via,
)


def _rotate_points(pts: List[Point2D], cx: float, cy: float, angle_deg: float) -> List[Point2D]:
    if abs(angle_deg) < 1e-9:
        return [(cx + x, cy + y) for x, y in pts]
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    return [(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in pts]


def pad_to_polygon(pad: Pad, expansion_mm: float = 0.0) -> Polygon:
    """Convert a board-space Pad into an exact Shapely Polygon (with optional expansion)."""
    if pad.shape == "POLYGON" and len(pad.polygon_pts) >= 3:
        poly = Polygon(pad.polygon_pts)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if abs(expansion_mm) > 1e-6:
            poly = poly.buffer(expansion_mm, join_style=2)
        return poly

    w = max(0.01, pad.width + 2.0 * expansion_mm)
    h = max(0.01, pad.height + 2.0 * expansion_mm)

    if pad.shape in ("ELLIPSE", "OVAL", "CIRCLE"):
        if abs(w - h) < 1e-4:
            return Point(pad.cx, pad.cy).buffer(w / 2.0, quad_segs=16)
        # Stadium / obround shape
        if w > h:
            r = h / 2.0
            dx = (w - h) / 2.0
            p1, p2 = _rotate_points([(-dx, 0.0), (dx, 0.0)], pad.cx, pad.cy, pad.angle)
            return LineString([p1, p2]).buffer(r, quad_segs=12)
        else:
            r = w / 2.0
            dy = (h - w) / 2.0
            p1, p2 = _rotate_points([(0.0, -dy), (0.0, dy)], pad.cx, pad.cy, pad.angle)
            return LineString([p1, p2]).buffer(r, quad_segs=12)

    # RECT (with optional corner_radius)
    hw, hh = w / 2.0, h / 2.0
    r = min(max(0.0, pad.corner_radius + max(0.0, expansion_mm) * 0.5), hw * 0.95, hh * 0.95)
    if r > 1e-4:
        inner_hw, inner_hh = max(1e-4, hw - r), max(1e-4, hh - r)
        corners = [
            (-inner_hw, -inner_hh),
            (inner_hw, -inner_hh),
            (inner_hw, inner_hh),
            (-inner_hw, inner_hh),
        ]
        poly = Polygon(_rotate_points(corners, pad.cx, pad.cy, pad.angle)).buffer(r, quad_segs=8)
        return poly

    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    return Polygon(_rotate_points(corners, pad.cx, pad.cy, pad.angle))


def track_to_polygon(track: Track) -> Polygon:
    r = max(0.01, track.width / 2.0)
    if abs(track.x1 - track.x2) < 1e-6 and abs(track.y1 - track.y2) < 1e-6:
        return Point(track.x1, track.y1).buffer(r, quad_segs=8)
    return LineString([(track.x1, track.y1), (track.x2, track.y2)]).buffer(r, quad_segs=6)


def via_to_polygon(via: Via, use_hole: bool = False) -> Polygon:
    d = via.hole_diameter if use_hole else via.outer_diameter
    return Point(via.cx, via.cy).buffer(max(0.01, d / 2.0), quad_segs=12)


def fill_to_polygon(fill: FillPolygon) -> Optional[Polygon]:
    polys = []
    for ring in fill.rings:
        if len(ring) >= 3:
            p = Polygon(ring)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty:
                polys.append(p)
    if not polys:
        return None
    merged = unary_union(polys)
    return merged if not merged.is_empty else None


def pour_to_polygons(pour: PourRegion) -> List[Polygon]:
    """Convert a PourRegion's poured fills (or boundary fallback) to valid Shapely Polygons."""
    out: List[Polygon] = []
    if pour.filled_polygons:
        for rings in pour.filled_polygons:
            if not rings or len(rings[0]) < 3:
                continue
            shell = rings[0]
            holes = [h for h in rings[1:] if len(h) >= 3]
            p = Polygon(shell, holes)
            if not p.is_valid:
                p = p.buffer(0)
            if p.is_empty:
                continue
            if p.geom_type == "Polygon":
                out.append(p)
            elif p.geom_type == "MultiPolygon":
                out.extend(list(p.geoms))
    elif len(pour.boundary) >= 3:
        p = Polygon(pour.boundary)
        if not p.is_valid:
            p = p.buffer(0)
        if not p.is_empty:
            out.append(p)
    return out


def text_bbox_and_center(txt: TextItem) -> Tuple[BBox, Point2D]:
    """Compute approximate mm bounding box and geometric center of a silkscreen text item.

    EasyEDA Pro `.epcb2` text ``angle`` is counter-clockwise (CCW) in the right-handed
    Y-up PCB coordinate frame, matching real RS-274X Gerber GTO output.
    """
    h = max(0.3, float(txt.font_size or 0.8))
    label = (txt.text or "").strip()
    w = max(0.4, len(label) * h * 0.62)
    rad = math.radians(float(txt.angle or 0.0))
    ca, sa = math.cos(rad), math.sin(rad)
    corners = [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]
    pts = [(txt.x + x * ca - y * sa, txt.y + x * sa + y * ca) for x, y in corners]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    bb: BBox = (min(xs), min(ys), max(xs), max(ys))
    cx = txt.x + (0.5 * w) * ca - (0.5 * h) * sa
    cy = txt.y + (0.5 * w) * sa + (0.5 * h) * ca
    return bb, (cx, cy)


def text_approx_bbox(txt: TextItem) -> BBox:
    """Approximate bounding box of a silkscreen text label in mm (CCW rotation)."""
    return text_bbox_and_center(txt)[0]


def expand_bbox(bb: BBox, margin_mm: float) -> BBox:
    return (bb[0] - margin_mm, bb[1] - margin_mm, bb[2] + margin_mm, bb[3] + margin_mm)


def bbox_intersects(a: BBox, b: BBox) -> bool:
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


class SpatialIndex:
    """STRtree-backed spatial index over a BoardModel for sub-millisecond window queries."""

    def __init__(self, board: BoardModel) -> None:
        self.board = board
        self._pad_geoms: List[Polygon] = [pad_to_polygon(p) for p in board.pads]
        self._pad_tree = STRtree(self._pad_geoms) if self._pad_geoms else None

        self._track_geoms = [
            LineString([(t.x1, t.y1), (t.x2, t.y2)]) for t in board.tracks
        ]
        self._track_tree = STRtree(self._track_geoms) if self._track_geoms else None

        self._via_geoms = [Point(v.cx, v.cy).buffer(max(0.05, v.outer_diameter / 2.0), quad_segs=6) for v in board.vias]
        self._via_tree = STRtree(self._via_geoms) if self._via_geoms else None

        self._comp_list: List[Component] = list(board.components.values())
        self._comp_geoms = [box(*c.bbox) for c in self._comp_list]
        self._comp_tree = STRtree(self._comp_geoms) if self._comp_geoms else None

        self._fill_geoms: List[Polygon] = []
        self._fill_items: List[FillPolygon] = []
        for f in board.fills:
            g = fill_to_polygon(f)
            if g is not None:
                self._fill_geoms.append(g)
                self._fill_items.append(f)
        self._fill_tree = STRtree(self._fill_geoms) if self._fill_geoms else None

    def query_pads(self, bbox: BBox) -> List[Pad]:
        if not self._pad_tree:
            return []
        idxs = self._pad_tree.query(box(*bbox))
        return [self.board.pads[int(i)] for i in idxs]

    def query_tracks(self, bbox: BBox) -> List[Track]:
        if not self._track_tree:
            return []
        idxs = self._track_tree.query(box(*bbox))
        return [self.board.tracks[int(i)] for i in idxs]

    def query_vias(self, bbox: BBox) -> List[Via]:
        if not self._via_tree:
            return []
        idxs = self._via_tree.query(box(*bbox))
        return [self.board.vias[int(i)] for i in idxs]

    def query_components(self, bbox: BBox) -> List[Component]:
        if not self._comp_tree:
            return []
        idxs = self._comp_tree.query(box(*bbox))
        return [self._comp_list[int(i)] for i in idxs]

    def query_fills(self, bbox: BBox) -> List[FillPolygon]:
        if not self._fill_tree:
            return []
        idxs = self._fill_tree.query(box(*bbox))
        return [self._fill_items[int(i)] for i in idxs]


def resolve_focus_bbox(
    board: BoardModel,
    component: Optional[str] = None,
    net: Optional[str] = None,
    bbox: Optional[BBox] = None,
    margin_mm: float = 2.0,
) -> Tuple[BBox, str]:
    """Resolve a focus target (component designator, net name, or explicit bbox) into a board mm bbox."""
    if bbox is not None:
        return expand_bbox(bbox, margin_mm), f"bbox({bbox[0]:.2f},{bbox[1]:.2f},{bbox[2]:.2f},{bbox[3]:.2f})"

    if component:
        comp = board.components.get(component)
        if comp is None:
            # Case-insensitive lookup
            for k, c in board.components.items():
                if k.upper() == component.upper():
                    comp = c
                    break
        if comp is None:
            raise ValueError(f"Component '{component}' not found. Available sample: {list(board.components.keys())[:15]}")
        return expand_bbox(comp.bbox, margin_mm), f"component:{comp.designator}"

    if net:
        xs: List[float] = []
        ys: List[float] = []
        for p in board.pads:
            if p.net == net:
                xs.extend([p.cx - p.width / 2, p.cx + p.width / 2])
                ys.extend([p.cy - p.height / 2, p.cy + p.height / 2])
        for t in board.tracks:
            if t.net == net:
                xs.extend([t.x1, t.x2])
                ys.extend([t.y1, t.y2])
        for v in board.vias:
            if v.net == net:
                xs.extend([v.cx - v.outer_diameter / 2, v.cx + v.outer_diameter / 2])
                ys.extend([v.cy - v.outer_diameter / 2, v.cy + v.outer_diameter / 2])
        if not xs:
            raise ValueError(f"Net '{net}' has no geometry on board.")
        return expand_bbox((min(xs), min(ys), max(xs), max(ys)), margin_mm), f"net:{net}"

    return expand_bbox(board.bbox, margin_mm), "full_board"


def board_summary(board: BoardModel) -> Dict[str, Any]:
    """Return a compact, LLM-friendly high-level overview of the entire board."""
    bw = round(board.bbox[2] - board.bbox[0], 3)
    bh = round(board.bbox[3] - board.bbox[1], 3)
    top_ics = sorted(
        board.components.values(),
        key=lambda c: len(c.pads),
        reverse=True,
    )[:12]

    fills_by_layer: Dict[str, int] = {}
    for f in board.fills:
        lname = LAYER_ID_TO_NAME.get(f.layer_id, f"L{f.layer_id}")
        fills_by_layer[lname] = fills_by_layer.get(lname, 0) + 1

    tracks_by_layer: Dict[str, int] = {}
    for t in board.tracks:
        lname = LAYER_ID_TO_NAME.get(t.layer_id, f"L{t.layer_id}")
        tracks_by_layer[lname] = tracks_by_layer.get(lname, 0) + 1

    return {
        "title": board.title,
        "epcb_path": board.epcb_path,
        "esch_count": len(board.esch_paths),
        "board_size_mm": {"width": bw, "height": bh, "bbox": [round(x, 3) for x in board.bbox]},
        "counts": {
            "components": len(board.components),
            "pads": len(board.pads),
            "tracks": len(board.tracks),
            "vias": len(board.vias),
            "fills": len(board.fills),
            "pours": len(board.pours),
            "texts": len(board.texts),
            "nets": len(board.nets),
            "epcb_embedded_footprints": len(board.epcb_footprints),
            "esch_embedded_footprints": len(board.esch_footprints),
            "stiffener_outlines": len(board.stiffener_outlines),
        },
        "tracks_by_layer": tracks_by_layer,
        "fills_by_layer": fills_by_layer,
        "key_components": [
            {
                "designator": c.designator,
                "device": c.device_name,
                "footprint": c.footprint_name,
                "layer": "TOP" if c.layer_id == 1 else "BOT",
                "x_mm": round(c.x, 3),
                "y_mm": round(c.y, 3),
                "angle": c.angle,
                "pad_count": len(c.pads),
            }
            for c in top_ics
        ],
    }


def slice_board(
    board: BoardModel,
    component: Optional[str] = None,
    net: Optional[str] = None,
    bbox: Optional[BBox] = None,
    margin_mm: float = 2.0,
    index: Optional[SpatialIndex] = None,
) -> Dict[str, Any]:
    """Extract a compact, semantic spatial slice of the board for LLM reasoning."""
    idx = index or SpatialIndex(board)
    win, focus_label = resolve_focus_bbox(
        board, component=component, net=net, bbox=bbox, margin_mm=margin_mm
    )

    comps = idx.query_components(win)
    pads = idx.query_pads(win)
    tracks = idx.query_tracks(win)
    vias = idx.query_vias(win)
    fills = idx.query_fills(win)
    texts = [t for t in board.texts if t.visible and bbox_intersects(text_approx_bbox(t), win)]

    # Compact tracks grouped by net & layer
    tracks_summary: Dict[str, Dict[str, Any]] = {}
    for t in tracks:
        key = f"{t.net or '<no_net>'}@L{t.layer_id}"
        entry = tracks_summary.setdefault(
            key,
            {"net": t.net, "layer_id": t.layer_id, "segment_count": 0, "min_width_mm": 999.0, "max_width_mm": 0.0, "total_length_mm": 0.0},
        )
        entry["segment_count"] += 1
        entry["min_width_mm"] = round(min(entry["min_width_mm"], t.width), 4)
        entry["max_width_mm"] = round(max(entry["max_width_mm"], t.width), 4)
        entry["total_length_mm"] = round(entry["total_length_mm"] + math.hypot(t.x2 - t.x1, t.y2 - t.y1), 3)

    # Custom fills grouped by layer (immediately exposes layer 7 GTP vs layer 9 GTA errors!)
    fills_by_layer: Dict[str, List[Dict[str, Any]]] = {}
    for f in fills:
        lname = f"L{f.layer_id}:{LAYER_ID_TO_NAME.get(f.layer_id, 'UNKNOWN')}"
        g = fill_to_polygon(f)
        area = round(g.area, 4) if g is not None else 0.0
        fills_by_layer.setdefault(lname, []).append(
            {
                "fill_id": f.fill_id,
                "net": f.net,
                "source_component": f.source_component,
                "area_mm2": area,
                "bbox_mm": [round(v, 3) for v in g.bounds] if g is not None else None,
            }
        )

    # Distance to nearest stiffener outline edge if present
    stiffener_edge_dist: Optional[float] = None
    if board.stiffener_outlines:
        win_center = Point((win[0] + win[2]) / 2.0, (win[1] + win[3]) / 2.0)
        dists = []
        for ring in board.stiffener_outlines:
            if len(ring) >= 2:
                dists.append(LineString(ring).distance(win_center))
        if dists:
            stiffener_edge_dist = round(min(dists), 3)

    return {
        "focus": focus_label,
        "window_bbox_mm": [round(x, 3) for x in win],
        "window_size_mm": [round(win[2] - win[0], 3), round(win[3] - win[1], 3)],
        "counts": {
            "components": len(comps),
            "pads": len(pads),
            "tracks": len(tracks),
            "vias": len(vias),
            "fills": len(fills),
            "texts": len(texts),
        },
        "components": [
            {
                "designator": c.designator,
                "device": c.device_name,
                "footprint": c.footprint_name,
                "footprint_uuid": c.footprint_uuid,
                "layer": "TOP" if c.layer_id == 1 else "BOT",
                "x_mm": round(c.x, 3),
                "y_mm": round(c.y, 3),
                "angle": c.angle,
                "pad_count": len(c.pads),
                "bbox_mm": [round(v, 3) for v in c.bbox],
            }
            for c in sorted(comps, key=lambda c: c.designator)
        ],
        "pads": [
            {
                "designator": p.designator,
                "pin": p.pin_num,
                "net": p.net,
                "layer_id": p.layer_id,
                "cx_mm": round(p.cx, 3),
                "cy_mm": round(p.cy, 3),
                "shape": p.shape,
                "w_mm": round(p.width, 3),
                "h_mm": round(p.height, 3),
                "angle": round(p.angle, 1),
                "hole_mm": round(p.hole_diameter, 3),
                "solder_exp_mm": round(p.top_solder_expansion, 4) if p.top_solder_expansion is not None else None,
                "paste_exp_mm": round(p.top_paste_expansion, 4) if p.top_paste_expansion is not None else None,
                "paste_disabled": p.paste_disabled,
                "is_epad": p.is_epad,
            }
            for p in pads
        ],
        "tracks_by_net_layer": list(tracks_summary.values()),
        "vias": [
            {
                "via_id": v.via_id,
                "net": v.net,
                "cx_mm": round(v.cx, 3),
                "cy_mm": round(v.cy, 3),
                "od_mm": round(v.outer_diameter, 3),
                "hd_mm": round(v.hole_diameter, 3),
            }
            for v in vias
        ],
        "fills_by_layer": fills_by_layer,
        "silkscreen_texts": [
            {
                "text": t.text,
                "layer_id": t.layer_id,
                "x_mm": round(t.x, 3),
                "y_mm": round(t.y, 3),
                "font_size_mm": round(t.font_size, 3),
                "angle": t.angle,
                "parent": t.parent_component,
            }
            for t in texts
        ],
        "nearest_stiffener_edge_mm": stiffener_edge_dist,
    }
