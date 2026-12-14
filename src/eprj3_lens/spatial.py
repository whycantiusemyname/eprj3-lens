"""Fast spatial indexing (Shapely STRtree) and on-demand semantic slicer for eprj3-lens."""

from __future__ import annotations

import math
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .parsers import parse_bom_csv, parse_cpl_csv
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
        tokens = [t.strip() for t in str(component).split(",") if t.strip()]
        if not tokens:
            raise ValueError(f"Component '{component}' not found. Available sample: {list(board.components.keys())[:15]}")
        upper_map = {k.upper(): c for k, c in board.components.items()}
        matched: List[Component] = []
        missing: List[str] = []
        seen: set[str] = set()
        for tok in tokens:
            comp = board.components.get(tok) or upper_map.get(tok.upper())
            if comp is None:
                missing.append(tok)
            elif comp.designator not in seen:
                seen.add(comp.designator)
                matched.append(comp)
        if missing:
            if len(tokens) == 1:
                raise ValueError(f"Component '{tokens[0]}' not found. Available sample: {list(board.components.keys())[:15]}")
            raise ValueError(f"Component(s) {', '.join(missing)} not found. Available sample: {list(board.components.keys())[:15]}")
        if len(matched) == 1:
            return expand_bbox(matched[0].bbox, margin_mm), f"component:{matched[0].designator}"
        union_bb: BBox = (
            min(c.bbox[0] for c in matched),
            min(c.bbox[1] for c in matched),
            max(c.bbox[2] for c in matched),
            max(c.bbox[3] for c in matched),
        )
        return expand_bbox(union_bb, margin_mm), f"components:{','.join(c.designator for c in matched)}"

    if net:
        xs: List[float] = []
        ys: List[float] = []
        for p in board.pads:
            if p.net == net:
                x0, y0, x1, y1 = pad_to_polygon(p).bounds
                xs.extend((x0, x1))
                ys.extend((y0, y1))
        for t in board.tracks:
            if t.net == net:
                x0, y0, x1, y1 = track_to_polygon(t).bounds
                xs.extend((x0, x1))
                ys.extend((y0, y1))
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


def _is_copper_layer(board: BoardModel, layer_id: int) -> bool:
    """Return True if ``layer_id`` is a copper layer (L1, L2, or inner signal/plane copper)."""
    if layer_id in (1, 2) or (15 <= layer_id <= 46):
        return True
    ldef = board.layers.get(layer_id)
    if ldef is not None:
        ltype = (ldef.layer_type or "").upper()
        lname = (ldef.layer_name or "").upper()
        if any(tok in ltype or tok in lname for tok in ("COPPER", "SIGNAL", "INNER", "PLANE")):
            return True
    return False


def _lookup_component(board: BoardModel, designator: str) -> Optional[Component]:
    comp = board.components.get(designator)
    if comp is not None:
        return comp
    target_u = designator.strip().upper()
    for k, c in board.components.items():
        if k.upper() == target_u:
            return c
    return None


def _component_rows(
    comps: Sequence[Component],
    bom_path: Optional[str | Path],
    cpl_path: Optional[str | Path],
) -> List[Dict[str, Any]]:
    bom_rows: Dict[str, List[Dict[str, Any]]] = {}
    cpl_rows: Dict[str, List[Dict[str, Any]]] = {}
    if bom_path is not None:
        for entry in parse_bom_csv(bom_path):
            row = asdict(entry)
            for ref in dict.fromkeys(d.upper() for d in entry.designators):
                bom_rows.setdefault(ref, []).append(row)
    if cpl_path is not None:
        for placement in parse_cpl_csv(cpl_path):
            cpl_rows.setdefault(placement.designator.upper(), []).append(asdict(placement))

    comp_rows: List[Dict[str, Any]] = []
    for c in sorted(comps, key=lambda c: c.designator):
        cd: Dict[str, Any] = {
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
        if c.value:
            cd["value"] = c.value
        if c.mpn:
            cd["mpn"] = c.mpn
        if bom_path is not None or cpl_path is not None:
            ref = c.designator.upper()
            cd["bom"] = bom_rows.get(ref, []) if bom_path is not None else None
            cd["cpl"] = cpl_rows.get(ref, []) if cpl_path is not None else None
        comp_rows.append(cd)
    return comp_rows


def _pad_rows(pads: Sequence[Pad]) -> List[Dict[str, Any]]:
    pad_rows: List[Dict[str, Any]] = []
    for p in pads:
        p_bounds = pad_to_polygon(p).bounds
        solder_exp = p.bot_solder_expansion if p.layer_id == 2 else p.top_solder_expansion
        paste_exp = p.bot_paste_expansion if p.layer_id == 2 else p.top_paste_expansion
        pd: Dict[str, Any] = {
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
            "bbox_mm": [round(v, 3) for v in p_bounds],
            "hole_mm": round(p.hole_diameter, 3),
            "solder_exp_mm": round(solder_exp, 4) if solder_exp is not None else None,
            "paste_exp_mm": round(paste_exp, 4) if paste_exp is not None else None,
            "paste_disabled": p.paste_disabled,
            "is_epad": p.is_epad,
        }
        if p.pin_name:
            pd["pin_name"] = p.pin_name
        pad_rows.append(pd)
    return pad_rows


def slice_board(
    board: BoardModel,
    component: Optional[str] = None,
    net: Optional[str] = None,
    bbox: Optional[BBox] = None,
    margin_mm: float = 2.0,
    index: Optional[SpatialIndex] = None,
    refs: Optional[Sequence[str]] = None,
    at_xy_mm: Optional[Tuple[float, float]] = None,
    radius_mm: float = 1.5,
    layer_id: Optional[int] = None,
    detail: str = "spatial",
    bom_path: Optional[str | Path] = None,
    cpl_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Extract a compact, semantic spatial slice of the board for LLM reasoning.

    Supports single focus (`component` / `net` / `bbox`), batch designator lookup (`refs`),
    radial coordinate neighborhood (`at_xy_mm` + `radius_mm`), and optional `layer_id` filtering.
    """
    if detail not in ("component", "pads", "net", "spatial"):
        raise ValueError("detail must be spatial, component, pads or net")
    by_ref = detail in ("component", "pads")
    if by_ref and (not (component or refs) or net or bbox is not None or at_xy_mm is not None):
        raise ValueError(f"detail={detail} requires component or refs only")
    if detail == "net" and (not net or component or refs or bbox is not None or at_xy_mm is not None):
        raise ValueError("detail=net requires a net name as the only focus")
    if detail == "spatial":
        idx = index or SpatialIndex(board)
    if by_ref and component:
        refs = [*(refs or []), component]

    normalized_refs: List[str] = []
    if refs:
        for item in refs:
            for tok in str(item).split(","):
                t = tok.strip()
                if t:
                    normalized_refs.append(t)

    if by_ref and not normalized_refs:
        raise ValueError("Expected at least one non-empty designator")
    missing_refs: List[str] = []
    radial_circle = None

    def header(win: BBox, focus: str) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "focus": focus,
            "window_bbox_mm": [round(x, 3) for x in win],
            "window_size_mm": [round(win[2] - win[0], 3), round(win[3] - win[1], 3)],
        }
        if layer_id is not None:
            result["layer_filter"] = layer_id
        if detail != "spatial":
            result["detail"] = detail
        if missing_refs:
            result["missing_refs"] = missing_refs
        return result

    def filter_pads(items: List[Pad]) -> List[Pad]:
        if layer_id is None:
            return items
        copper = _is_copper_layer(board, layer_id)
        return [p for p in items if p.layer_id == layer_id or (copper and p.layer_id == 12)]

    if normalized_refs:
        matched_comps: List[Component] = []
        seen_des: set[str] = set()
        for raw_ref in normalized_refs:
            c = _lookup_component(board, raw_ref)
            if c is None:
                missing_refs.append(raw_ref)
            elif c.designator not in seen_des:
                seen_des.add(c.designator)
                matched_comps.append(c)
        if not matched_comps:
            raise ValueError(
                f"None of refs {normalized_refs} found. Available sample: {list(board.components.keys())[:15]}"
            )
        sub_wins = [expand_bbox(c.bbox, margin_mm) for c in matched_comps]
        win: BBox = (
            min(w[0] for w in sub_wins),
            min(w[1] for w in sub_wins),
            max(w[2] for w in sub_wins),
            max(w[3] for w in sub_wins),
        )
        focus_label = "refs:" + ",".join(c.designator for c in matched_comps)
        comps = matched_comps
        pads = [] if detail == "component" else [p for c in matched_comps for p in c.pads]
        if by_ref:
            result = header(win, focus_label)
            result["components"] = _component_rows(comps, bom_path, cpl_path)
            result["counts"] = {"components": len(comps)}
            if detail == "pads":
                result["pads"] = _pad_rows(filter_pads(pads))
                result["counts"]["pads"] = len(result["pads"])
            return result

        seen_t: set[int] = set()
        tracks: List[Track] = []
        seen_v: set[int] = set()
        vias: List[Via] = []
        seen_f: set[int] = set()
        fills: List[FillPolygon] = []
        for sw in sub_wins:
            for t in idx.query_tracks(sw):
                if id(t) not in seen_t:
                    seen_t.add(id(t))
                    tracks.append(t)
            for v in idx.query_vias(sw):
                if id(v) not in seen_v:
                    seen_v.add(id(v))
                    vias.append(v)
            for f in idx.query_fills(sw):
                if id(f) not in seen_f:
                    seen_f.add(id(f))
                    fills.append(f)
        texts = [
            t
            for t in board.texts
            if t.visible and any(bbox_intersects(text_approx_bbox(t), sw) for sw in sub_wins)
        ]
    elif detail == "net":
        # A named pour or fill can be the only geometry, or extend past every pin.
        pads = [p for p in board.pads if p.net == net]
        tracks = [t for t in board.tracks if t.net == net]
        vias = [v for v in board.vias if v.net == net]
        fills = [f for f in board.fills if f.net == net]
        texts = []
        bounds = [pad_to_polygon(p).bounds for p in pads]
        bounds.extend(track_to_polygon(t).bounds for t in tracks)
        bounds.extend(via_to_polygon(v).bounds for v in vias)
        bounds.extend(g.bounds for f in fills if (g := fill_to_polygon(f)) is not None)
        bounds.extend(g.bounds for r in board.pours if r.net == net for g in pour_to_polygons(r))
        if not bounds:
            raise ValueError(f"Net '{net}' has no geometry on board.")
        win = expand_bbox((min(b[0] for b in bounds), min(b[1] for b in bounds),
                           max(b[2] for b in bounds), max(b[3] for b in bounds)), margin_mm)
        focus_label = f"net:{net}"
    elif at_xy_mm is not None:
        ax, ay = float(at_xy_mm[0]), float(at_xy_mm[1])
        rad = max(0.01, float(radius_mm))
        win = (ax - rad, ay - rad, ax + rad, ay + rad)
        focus_label = f"at({ax:.3f},{ay:.3f},r={rad:.3f}mm)"
        center_pt = Point(ax, ay)
        radial_circle = center_pt.buffer(rad)

        comps = [c for c in idx.query_components(win) if box(*c.bbox).intersects(radial_circle)]
        pads = [p for p in idx.query_pads(win) if pad_to_polygon(p).intersects(radial_circle)]
        tracks = [
            t
            for t in idx.query_tracks(win)
            if LineString([(t.x1, t.y1), (t.x2, t.y2)]).distance(center_pt) <= rad + max(0.0, t.width / 2.0)
        ]
        vias = [
            v
            for v in idx.query_vias(win)
            if math.hypot(v.cx - ax, v.cy - ay) <= rad + max(0.0, v.outer_diameter / 2.0)
        ]
        fills = []
        for f in idx.query_fills(win):
            fg = fill_to_polygon(f)
            if fg is not None and fg.intersects(radial_circle):
                fills.append(f)
        texts = [
            t
            for t in board.texts
            if t.visible
            and bbox_intersects(text_approx_bbox(t), win)
            and box(*text_approx_bbox(t)).intersects(radial_circle)
        ]
    else:
        win, focus_label = resolve_focus_bbox(
            board, component=component, net=net, bbox=bbox, margin_mm=margin_mm
        )
        comps = idx.query_components(win)
        pads = idx.query_pads(win)
        tracks = idx.query_tracks(win)
        vias = idx.query_vias(win)
        fills = idx.query_fills(win)
        texts = [t for t in board.texts if t.visible and bbox_intersects(text_approx_bbox(t), win)]

    # Query copper pours intersecting the slice window
    win_geom = radial_circle if radial_circle is not None else box(*win)
    pours_in_win: List[Dict[str, Any]] = []
    for pour in board.pours:
        if detail == "net" and pour.net != net:
            continue
        if layer_id is not None and pour.layer_id != layer_id:
            continue
        ppolys = pour_to_polygons(pour)
        hit_polys = [g for g in ppolys if g.intersects(win_geom)]
        if hit_polys:
            pours_in_win.append(
                {
                    "pour_id": pour.pour_id,
                    "name": pour.name,
                    "layer_id": pour.layer_id,
                    "net": pour.net,
                    "polygon_count": len(hit_polys),
                    "area_in_window_mm2": round(sum(g.intersection(win_geom).area for g in hit_polys), 4),
                }
            )

    # Optional layer filter (retain vias & multi-layer PTH pads when filtering to a copper layer)
    if layer_id is not None:
        is_cu = _is_copper_layer(board, layer_id)
        tracks = [t for t in tracks if t.layer_id == layer_id]
        fills = [f for f in fills if f.layer_id == layer_id]
        texts = [t for t in texts if t.layer_id == layer_id]
        pads = filter_pads(pads)
        if not is_cu:
            vias = []

    if detail == "net":
        owners = {p.designator for p in pads} | {f.source_component for f in fills if f.source_component}
        comps = [c for c in board.components.values() if c.designator in owners]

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
    if detail == "spatial" and board.stiffener_outlines:
        win_center = Point((win[0] + win[2]) / 2.0, (win[1] + win[3]) / 2.0)
        dists = []
        for ring in board.stiffener_outlines:
            if len(ring) >= 2:
                dists.append(LineString(ring).distance(win_center))
        if dists:
            stiffener_edge_dist = round(min(dists), 3)

    out: Dict[str, Any] = {
        **header(win, focus_label),
        "counts": {
            "components": len(comps),
            "pads": len(pads),
            "tracks": len(tracks),
            "vias": len(vias),
            "fills": len(fills),
            "pours": len(pours_in_win),
            "texts": len(texts),
        },
        "components": _component_rows(comps, bom_path, cpl_path),
        "pads": _pad_rows(pads),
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
        "pours": pours_in_win,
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
    }
    if detail == "spatial":
        out["nearest_stiffener_edge_mm"] = stiffener_edge_dist
    return out
