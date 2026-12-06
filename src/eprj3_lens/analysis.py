"""Geometric & electrical-topology analysis: copper islands, via-in-pad, silk-on-pad, FPC stiffener."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union

from .models import BBox, BoardModel, Pad, Point2D, Via
from .spatial import (
    fill_to_polygon,
    pad_to_polygon,
    pour_to_polygons,
    text_approx_bbox,
    track_to_polygon,
    via_to_polygon,
)


@dataclass
class CopperIsland:
    island_id: int
    layer_id: int  # 1=TOP, 2=BOT
    net: str
    area_mm2: float
    area_pct: float
    bbox: BBox
    centroid: Point2D
    min_bridge_width_mm: float
    pseudo_connected: bool
    bottleneck_xy: Optional[Point2D]
    via_count: int
    pad_count: int
    components: List[str] = field(default_factory=list)
    polygon: Optional[Polygon] = None  # kept for high-contrast rendering


@dataclass
class IslandAnalysisResult:
    net: str
    layer_id: int
    total_area_mm2: float
    island_count: int
    islands: List[CopperIsland] = field(default_factory=list)
    pseudo_connection_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "net": self.net,
            "layer_id": self.layer_id,
            "total_area_mm2": round(self.total_area_mm2, 3),
            "island_count": self.island_count,
            "pseudo_connection_count": self.pseudo_connection_count,
            "islands": [
                {
                    "island_id": isl.island_id,
                    "layer_id": isl.layer_id,
                    "area_mm2": round(isl.area_mm2, 3),
                    "area_pct": round(isl.area_pct, 2),
                    "bbox_mm": [round(v, 3) for v in isl.bbox],
                    "centroid_mm": [round(isl.centroid[0], 3), round(isl.centroid[1], 3)],
                    "min_bridge_width_mm": round(isl.min_bridge_width_mm, 3),
                    "pseudo_connected": isl.pseudo_connected,
                    "bottleneck_xy_mm": [round(isl.bottleneck_xy[0], 3), round(isl.bottleneck_xy[1], 3)]
                    if isl.bottleneck_xy
                    else None,
                    "via_count": isl.via_count,
                    "pad_count": isl.pad_count,
                    "components": isl.components[:15],
                }
                for isl in self.islands
            ],
        }


def _extract_polygons(geom: Any) -> List[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return list(geom.geoms)
    if geom.geom_type == "GeometryCollection":
        out: List[Polygon] = []
        for g in geom.geoms:
            out.extend(_extract_polygons(g))
        return out
    return []


def _estimate_min_bridge_width(poly: Polygon, neck_threshold_mm: float = 0.30) -> Tuple[float, bool, Optional[Point2D]]:
    """Estimate minimum bridge/neck width of a copper island using morphological erosion.

    If eroding by r causes a single polygon to fracture into >=2 substantial sub-islands
    (each > 0.25 mm^2), then a narrow neck of width <= 2*r exists!
    """
    if poly.area < 0.15:
        # Very tiny copper stub: approximate characteristic width
        bounds = poly.bounds
        w = min(bounds[2] - bounds[0], bounds[3] - bounds[1])
        return max(0.05, w), False, None

    # Test increasing erosion radii to find the critical neck fracture width
    radii = [0.05, 0.08, 0.10, 0.125, 0.15, 0.20, 0.25, 0.35, 0.50, 0.75, 1.0]
    fracture_width: Optional[float] = None
    bottleneck_xy: Optional[Point2D] = None
    max_surviving_r = 0.0

    for r in radii:
        eroded = poly.buffer(-r)
        parts = [p for p in _extract_polygons(eroded) if p.area >= 0.20]
        if len(parts) >= 2:
            fracture_width = 2.0 * r
            # Locate bottleneck midpoint between the two largest sub-islands
            parts.sort(key=lambda p: p.area, reverse=True)
            p1, p2 = parts[0], parts[1]
            # Find nearest points between p1 and p2
            from shapely.ops import nearest_points

            pt1, pt2 = nearest_points(p1, p2)
            bottleneck_xy = ((pt1.x + pt2.x) / 2.0, (pt1.y + pt2.y) / 2.0)
            break
        elif len(parts) == 1:
            max_surviving_r = r
        else:
            break

    if fracture_width is not None:
        return fracture_width, (fracture_width <= neck_threshold_mm + 1e-6), bottleneck_xy

    # Never fractured into two big parts -> return characteristic thickness
    return max(0.10, 2.0 * max_surviving_r), False, None


def analyze_net_islands(
    board: BoardModel,
    net_name: str = "GND",
    layer_id: int = 2,
    neck_threshold_mm: float = 0.30,
) -> IslandAnalysisResult:
    """Analyze disconnected copper islands and narrow pseudo-connections for a net on a layer."""
    geoms: List[Polygon] = []

    # 1. Copper pours on this layer & net
    for pour in board.pours:
        if pour.layer_id == layer_id and pour.net == net_name:
            geoms.extend(pour_to_polygons(pour))

    # 2. Copper fills on this layer & net
    for fill in board.fills:
        if fill.layer_id == layer_id and fill.net == net_name:
            g = fill_to_polygon(fill)
            if g is not None:
                geoms.extend(_extract_polygons(g))

    # 3. Tracks on this layer & net
    for tr in board.tracks:
        if tr.layer_id == layer_id and tr.net == net_name:
            geoms.append(track_to_polygon(tr))

    # 4. Pads on this layer (or MULTI layer 12) & net
    net_pads: List[Tuple[Pad, Polygon]] = []
    for p in board.pads:
        if p.net == net_name and p.layer_id in (layer_id, 12):
            pg = pad_to_polygon(p)
            geoms.append(pg)
            net_pads.append((p, pg))

    # 5. Vias belonging to this net
    net_vias: List[Tuple[Via, Polygon]] = []
    for v in board.vias:
        if v.net == net_name:
            vg = via_to_polygon(v)
            geoms.append(vg)
            net_vias.append((v, vg))

    if not geoms:
        return IslandAnalysisResult(
            net=net_name, layer_id=layer_id, total_area_mm2=0.0, island_count=0
        )

    # Small tolerance buffer (0.005mm) prevents floating-point micro-cracks between touching segments
    merged = unary_union([g.buffer(0.005) for g in geoms if not g.is_empty])
    raw_polys = [p for p in _extract_polygons(merged) if p.area >= 0.02]
    raw_polys.sort(key=lambda p: p.area, reverse=True)

    total_area = sum(p.area for p in raw_polys)
    islands: List[CopperIsland] = []
    pseudo_cnt = 0

    for idx, poly in enumerate(raw_polys, start=1):
        c = poly.representative_point()
        bridge_w, is_pseudo, bn_xy = _estimate_min_bridge_width(poly, neck_threshold_mm)
        if is_pseudo:
            pseudo_cnt += 1

        via_cnt = sum(1 for v, _ in net_vias if poly.contains(Point(v.cx, v.cy)))
        comps = set()
        pad_cnt = 0
        for p, _ in net_pads:
            if poly.contains(Point(p.cx, p.cy)):
                pad_cnt += 1
                if p.designator:
                    comps.add(p.designator)

        islands.append(
            CopperIsland(
                island_id=idx,
                layer_id=layer_id,
                net=net_name,
                area_mm2=poly.area,
                area_pct=(100.0 * poly.area / total_area) if total_area > 1e-6 else 0.0,
                bbox=poly.bounds,
                centroid=(c.x, c.y),
                min_bridge_width_mm=bridge_w,
                pseudo_connected=is_pseudo,
                bottleneck_xy=bn_xy,
                via_count=via_cnt,
                pad_count=pad_cnt,
                components=sorted(comps),
                polygon=poly,
            )
        )

    return IslandAnalysisResult(
        net=net_name,
        layer_id=layer_id,
        total_area_mm2=total_area,
        island_count=len(islands),
        islands=islands,
        pseudo_connection_count=pseudo_cnt,
    )


def find_via_in_non_epad_pads(board: BoardModel) -> List[Dict[str, Any]]:
    """Detect vias touching/inside non-EPAD SMD pads (even on the SAME net -> solder wicking risk!)."""
    findings: List[Dict[str, Any]] = []
    smd_pads = [(p, pad_to_polygon(p)) for p in board.pads if p.is_smd and not p.is_epad]
    for v in board.vias:
        v_pt = Point(v.cx, v.cy)
        v_hole = v_pt.buffer(max(0.05, v.hole_diameter / 2.0), resolution=8)
        v_pad = v_pt.buffer(max(0.08, v.outer_diameter / 2.0), resolution=8)
        for p, pg in smd_pads:
            # Fast bbox pre-check
            pb = pg.bounds
            r = v.outer_diameter / 2.0 + 0.02
            if v.cx + r < pb[0] or v.cx - r > pb[2] or v.cy + r < pb[1] or v.cy - r > pb[3]:
                continue
            if pg.intersects(v_hole) or pg.contains(v_pt):
                dist = round(pg.centroid.distance(v_pt), 3)
                same_net = (v.net == p.net) and bool(v.net)
                findings.append(
                    {
                        "code": "VIA_IN_NON_EPAD_PAD",
                        "severity": "ERROR",
                        "component": p.designator,
                        "pin": p.pin_num,
                        "pad_net": p.net,
                        "via_net": v.net,
                        "same_net": same_net,
                        "via_xy_mm": [round(v.cx, 3), round(v.cy, 3)],
                        "pad_xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                        "center_offset_mm": dist,
                        "via_hole_mm": round(v.hole_diameter, 3),
                        "bbox_mm": [round(x, 3) for x in pg.union(v_pad).bounds],
                        "message": (
                            f"Via ({v.net}) drill penetrates non-EPAD SMD pad {p.designator}.{p.pin_num} "
                            f"({p.net}) — solder wicking / tombstoning risk!"
                        ),
                    }
                )
    return findings


def find_silkscreen_on_pads(board: BoardModel, min_clearance_mm: float = 0.05) -> List[Dict[str, Any]]:
    """Detect silkscreen strokes (layer 3/4) or visible designator texts encroaching on solder mask openings."""
    findings: List[Dict[str, Any]] = []

    # Build exposed solder mask opening polygons per side (top=1, bot=2)
    mask_openings: Dict[int, List[Tuple[Pad, Polygon]]] = {1: [], 2: []}
    for p in board.pads:
        if p.layer_id in (1, 12):
            exp = p.top_solder_expansion if p.top_solder_expansion is not None else 0.0508
            mask_openings[1].append((p, pad_to_polygon(p, expansion_mm=max(0.0, exp) + min_clearance_mm)))
        if p.layer_id in (2, 12):
            exp = p.bot_solder_expansion if p.bot_solder_expansion is not None else 0.0508
            mask_openings[2].append((p, pad_to_polygon(p, expansion_mm=max(0.0, exp) + min_clearance_mm)))

    # 1. Check silkscreen POLY strokes (layer 3 -> side 1, layer 4 -> side 2)
    for poly in board.polys:
        if poly.layer_id not in (3, 4) or len(poly.points) < 2:
            continue
        side = 1 if poly.layer_id == 3 else 2
        ls = LineString(poly.points).buffer(max(0.05, poly.width / 2.0), resolution=4)
        lb = ls.bounds
        for p, mg in mask_openings[side]:
            mb = mg.bounds
            if lb[2] < mb[0] or lb[0] > mb[2] or lb[3] < mb[1] or lb[1] > mb[3]:
                continue
            inter = ls.intersection(mg)
            if not inter.is_empty and inter.area > 0.002:
                c = inter.centroid
                findings.append(
                    {
                        "code": "SILK_ON_PAD",
                        "severity": "WARNING",
                        "kind": "stroke",
                        "layer_id": poly.layer_id,
                        "source_component": poly.source_component or p.designator,
                        "pad": f"{p.designator}.{p.pin_num}",
                        "overlap_area_mm2": round(inter.area, 4),
                        "xy_mm": [round(c.x, 3), round(c.y, 3)],
                        "bbox_mm": [round(x, 3) for x in inter.union(mg).bounds],
                        "message": f"Silkscreen stroke overlaps solder mask opening of {p.designator}.{p.pin_num} ({inter.area:.3f} mm²)",
                    }
                )
                break  # one finding per offending stroke

    # 2. Check visible silkscreen TEXT boxes
    from shapely.geometry import box as sbox

    for txt in board.texts:
        if not txt.visible or txt.layer_id not in (3, 4) or not txt.text.strip():
            continue
        side = 1 if txt.layer_id == 3 else 2
        tb = text_approx_bbox(txt)
        tg = sbox(*tb)
        for p, mg in mask_openings[side]:
            mb = mg.bounds
            if tb[2] < mb[0] or tb[0] > mb[2] or tb[3] < mb[1] or tb[1] > mb[3]:
                continue
            inter = tg.intersection(mg)
            if not inter.is_empty and inter.area > 0.01:
                c = inter.centroid
                findings.append(
                    {
                        "code": "SILK_TEXT_ON_PAD",
                        "severity": "WARNING",
                        "kind": "text",
                        "text": txt.text,
                        "layer_id": txt.layer_id,
                        "source_component": txt.parent_component or p.designator,
                        "pad": f"{p.designator}.{p.pin_num}",
                        "overlap_area_mm2": round(inter.area, 4),
                        "xy_mm": [round(c.x, 3), round(c.y, 3)],
                        "bbox_mm": [round(x, 3) for x in tg.union(mg).bounds],
                        "message": f"Silkscreen text '{txt.text}' overlaps pad {p.designator}.{p.pin_num} solder opening",
                    }
                )
                break

    return findings


def find_stiffener_edge_violations(
    board: BoardModel, min_clearance_mm: float = 0.8
) -> List[Dict[str, Any]]:
    """Check FPC stiffener (layer 14 GME) edge setback: components/pads must not sit on or within 0.8mm of a stiffener hard edge."""
    if not board.stiffener_outlines:
        return []

    edge_lines = [LineString(ring) for ring in board.stiffener_outlines if len(ring) >= 2]
    if not edge_lines:
        return []
    stiffener_edge = unary_union(edge_lines)

    # Also build stiffener interior polygon(s) if closed
    stiff_polys = []
    for ring in board.stiffener_outlines:
        if len(ring) >= 4:
            p = Polygon(ring)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty and p.area > 1.0:
                stiff_polys.append(p)
    stiff_area = unary_union(stiff_polys) if stiff_polys else None

    findings: List[Dict[str, Any]] = []
    for comp in board.components.values():
        if not comp.pads:
            continue
        pad_geoms = [pad_to_polygon(p) for p in comp.pads]
        comp_geom = unary_union(pad_geoms)
        dist = comp_geom.distance(stiffener_edge)
        crosses_edge = comp_geom.intersects(stiffener_edge)
        inside_stiff = stiff_area.contains(comp_geom) if stiff_area is not None else False
        partially_inside = stiff_area.intersects(comp_geom) if stiff_area is not None else False

        if crosses_edge or (partially_inside and not inside_stiff):
            findings.append(
                {
                    "code": "STIFFENER_EDGE_STRADDLE",
                    "severity": "ERROR",
                    "component": comp.designator,
                    "distance_mm": 0.0,
                    "min_required_mm": min_clearance_mm,
                    "xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                    "bbox_mm": [round(x, 3) for x in comp.bbox],
                    "message": f"Component {comp.designator} straddles FPC stiffener hard edge (0.00 mm < {min_clearance_mm} mm) — extreme solder-joint fracture risk!",
                }
            )
        elif dist < min_clearance_mm:
            findings.append(
                {
                    "code": "STIFFENER_EDGE_TOO_CLOSE",
                    "severity": "WARNING",
                    "component": comp.designator,
                    "distance_mm": round(dist, 3),
                    "min_required_mm": min_clearance_mm,
                    "xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                    "bbox_mm": [round(x, 3) for x in comp.bbox],
                    "message": f"Component {comp.designator} is only {dist:.2f} mm from FPC stiffener edge (recommended >= {min_clearance_mm} mm)",
                }
            )
    return findings
