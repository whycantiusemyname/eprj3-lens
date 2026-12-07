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
    neck_kind: str = "none"  # "none" | "pseudo_connection" | "sliver_ear"
    minor_subisland_area_mm2: Optional[float] = None
    minor_subisland_vias: int = 0
    minor_subisland_pads: int = 0


@dataclass
class IslandAnalysisResult:
    net: str
    layer_id: int
    total_area_mm2: float
    island_count: int
    islands: List[CopperIsland] = field(default_factory=list)
    pseudo_connection_count: int = 0
    island_blockers: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "net": self.net,
            "layer_id": self.layer_id,
            "total_area_mm2": round(self.total_area_mm2, 3),
            "island_count": self.island_count,
            "pseudo_connection_count": self.pseudo_connection_count,
            "island_blockers": list(self.island_blockers),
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
                    "neck_kind": isl.neck_kind,
                    "bottleneck_xy_mm": [round(isl.bottleneck_xy[0], 3), round(isl.bottleneck_xy[1], 3)]
                    if isl.bottleneck_xy
                    else None,
                    "minor_subisland_area_mm2": round(isl.minor_subisland_area_mm2, 3)
                    if isl.minor_subisland_area_mm2 is not None
                    else None,
                    "minor_subisland_vias": isl.minor_subisland_vias,
                    "minor_subisland_pads": isl.minor_subisland_pads,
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


def _estimate_min_bridge_width_detailed(
    poly: Polygon,
    neck_threshold_mm: float = 0.30,
    *,
    via_points: Optional[List[Point]] = None,
    pad_geoms: Optional[List[Polygon]] = None,
) -> Tuple[float, bool, Optional[Point2D], str, Optional[float], int, int]:
    """Estimate minimum bridge/neck width of a copper island using terminal-aware erosion.

    When eroding by ``r`` fractures an island into >=2 substantial sub-polygons
    (each >= 0.20 mm^2), counts how many electrical terminals (vias and pads on the net)
    fall on each split branch:
      - If >=2 split branches carry terminals (vias or pads), classifies as a genuine
        ``pseudo_connection`` (``pseudo_connected=True`` when ``2*r <= neck_threshold_mm``).
      - If the minor split-off branch carries 0 vias AND 0 pads (non-current-carrying
        dead-end copper ear/sliver), classifies as a benign ``sliver_ear``
        (``pseudo_connected=False``) and continues probing larger radii in case a genuine
        terminal-bearing neck fractures at a slightly wider threshold.

    When ``via_points`` and ``pad_geoms`` are both ``None`` (pure geometry callers),
    preserves legacy terminal-agnostic erosion behavior.
    """
    if poly.area < 0.15:
        bounds = poly.bounds
        w = min(bounds[2] - bounds[0], bounds[3] - bounds[1])
        return max(0.05, w), False, None, "none", None, 0, 0

    from shapely.ops import nearest_points

    terminal_aware = (via_points is not None) or (pad_geoms is not None)
    island_vias: List[Point] = [pt for pt in (via_points or []) if poly.covers(pt)]
    island_pads: List[Polygon] = [
        pg for pg in (pad_geoms or []) if poly.intersects(pg) and poly.intersection(pg).area > 1e-4
    ]

    radii = [0.05, 0.08, 0.10, 0.125, 0.15, 0.20, 0.25, 0.35, 0.50, 0.75, 1.0]
    max_surviving_r = 0.0
    sliver_candidate: Optional[Tuple[float, Point2D, float, int, int]] = None

    for r in radii:
        eroded = poly.buffer(-r)
        parts = [p for p in _extract_polygons(eroded) if p.area >= 0.20]
        if len(parts) >= 2:
            parts.sort(key=lambda p: p.area, reverse=True)
            fw = 2.0 * r
            if not terminal_aware:
                p1, p2 = parts[0], parts[1]
                pt1, pt2 = nearest_points(p1, p2)
                bn_xy = ((pt1.x + pt2.x) / 2.0, (pt1.y + pt2.y) / 2.0)
                is_pseudo = fw <= neck_threshold_mm + 1e-6
                return fw, is_pseudo, bn_xy, ("pseudo_connection" if is_pseudo else "none"), p2.area, 0, 0

            # Attribute each electrical terminal inside this island to its nearest eroded sub-island
            part_vias = [0] * len(parts)
            part_pads = [0] * len(parts)
            for v_pt in island_vias:
                best_i = min(range(len(parts)), key=lambda i: parts[i].distance(v_pt))
                part_vias[best_i] += 1
            for p_geom in island_pads:
                best_i = min(range(len(parts)), key=lambda i: parts[i].distance(p_geom))
                part_pads[best_i] += 1

            active_indices = [i for i in range(len(parts)) if (part_vias[i] + part_pads[i]) > 0]
            if len(active_indices) >= 2:
                # Both sides of the narrow neck contain electrical terminals -> genuine current-carrying neck!
                i1, i2 = active_indices[0], active_indices[1]
                pt1, pt2 = nearest_points(parts[i1], parts[i2])
                bn_xy = ((pt1.x + pt2.x) / 2.0, (pt1.y + pt2.y) / 2.0)
                is_pseudo = fw <= neck_threshold_mm + 1e-6
                return (
                    fw,
                    is_pseudo,
                    bn_xy,
                    "pseudo_connection" if is_pseudo else "none",
                    parts[i2].area,
                    part_vias[i2],
                    part_pads[i2],
                )

            # Minor split-off branch has 0 vias AND 0 pads -> benign dead-end copper sliver/ear
            if sliver_candidate is None and fw <= neck_threshold_mm + 1e-6:
                if len(active_indices) == 1:
                    maj_i = active_indices[0]
                    min_i = next(i for i in range(len(parts)) if i != maj_i)
                else:
                    maj_i, min_i = 0, 1
                pt1, pt2 = nearest_points(parts[maj_i], parts[min_i])
                bn_xy = ((pt1.x + pt2.x) / 2.0, (pt1.y + pt2.y) / 2.0)
                sliver_candidate = (fw, bn_xy, parts[min_i].area, part_vias[min_i], part_pads[min_i])
            max_surviving_r = r
        elif len(parts) == 1:
            max_surviving_r = r
        else:
            break

    if sliver_candidate is not None:
        sw, s_bn, s_area, s_vias, s_pads = sliver_candidate
        return sw, False, s_bn, "sliver_ear", s_area, s_vias, s_pads

    return max(0.10, 2.0 * max_surviving_r), False, None, "none", None, 0, 0


def _estimate_min_bridge_width(poly: Polygon, neck_threshold_mm: float = 0.30) -> Tuple[float, bool, Optional[Point2D]]:
    """Backward-compatible wrapper returning ``(bridge_width_mm, pseudo_connected, bottleneck_xy)``."""
    bw, is_p, bn, _nk, _ma, _mv, _mp = _estimate_min_bridge_width_detailed(poly, neck_threshold_mm)
    return bw, is_p, bn


def _find_island_blockers(
    board: BoardModel,
    net_name: str,
    layer_id: int,
    islands: List[CopperIsland],
    *,
    search_radius_mm: float = 1.5,
    max_blockers: int = 12,
) -> List[Dict[str, Any]]:
    """Identify top non-net tracks and vias on ``layer_id`` slicing copper islands or pinching bottlenecks."""
    from shapely.ops import nearest_points

    probes: List[Tuple[Any, str, bool]] = []  # (geom, context_label, is_bridge)

    if len(islands) >= 2 and islands[0].polygon is not None:
        primary_poly = islands[0].polygon
        for sec in islands[1:6]:
            if sec.polygon is None:
                continue
            pt1, pt2 = nearest_points(primary_poly, sec.polygon)
            gap_d = float(pt1.distance(pt2))
            if gap_d > 1e-6:
                bridge_line: Any = LineString([(pt1.x, pt1.y), (pt2.x, pt2.y)])
                # Build full shared gap corridor between the two islands so parallel-edge splits
                # are captured along the entire cut, not just one nearest corner vertex.
                corridor_r = min(2.5, max(0.35, gap_d * 0.65))
                corridor = primary_poly.buffer(corridor_r).intersection(sec.polygon.buffer(corridor_r))
                bridge = corridor if (not corridor.is_empty) else bridge_line
            else:
                bridge = Point(pt1.x, pt1.y)
            probes.append((bridge, f"islands:#{islands[0].island_id}-#{sec.island_id}", True))

    for isl in islands:
        if isl.pseudo_connected and isl.bottleneck_xy is not None:
            probes.append((Point(isl.bottleneck_xy[0], isl.bottleneck_xy[1]), f"bottleneck:#{isl.island_id}", False))

    if not probes:
        return []

    candidates: List[Tuple[Tuple[int, float, int, str, str], Dict[str, Any]]] = []

    for tr in board.tracks:
        if tr.layer_id != layer_id or tr.net == net_name:
            continue
        t_poly = track_to_polygon(tr)
        best_dist = float("inf")
        best_ctx = ""
        crosses = False
        for p_geom, p_ctx, is_bridge in probes:
            d = float(t_poly.distance(p_geom))
            is_cross = is_bridge and (d <= 1e-6)
            if is_cross and not crosses:
                crosses = True
                best_dist = 0.0
                best_ctx = p_ctx
            elif d < best_dist and (not crosses or is_cross):
                best_dist = d
                best_ctx = p_ctx
        if crosses or best_dist <= search_radius_mm + 1e-6:
            entry = {
                "kind": "track",
                "net": tr.net,
                "primitive_id": tr.track_id,
                "layer_id": tr.layer_id,
                "width_mm": round(tr.width, 3),
                "endpoints_mm": [
                    [round(tr.x1, 3), round(tr.y1, 3)],
                    [round(tr.x2, 3), round(tr.y2, 3)],
                ],
                "xy_mm": [round((tr.x1 + tr.x2) / 2.0, 3), round((tr.y1 + tr.y2) / 2.0, 3)],
                "distance_mm": round(best_dist, 3),
                "crosses_bridge": crosses,
                "context": best_ctx,
            }
            sort_key = (0 if crosses else 1, round(best_dist, 4), 0, tr.net or "", tr.track_id)
            candidates.append((sort_key, entry))

    for v in board.vias:
        if v.net == net_name:
            continue
        v_poly = via_to_polygon(v)
        best_dist = float("inf")
        best_ctx = ""
        crosses = False
        for p_geom, p_ctx, is_bridge in probes:
            d = float(v_poly.distance(p_geom))
            is_cross = is_bridge and (d <= 1e-6)
            if is_cross and not crosses:
                crosses = True
                best_dist = 0.0
                best_ctx = p_ctx
            elif d < best_dist and (not crosses or is_cross):
                best_dist = d
                best_ctx = p_ctx
        if crosses or best_dist <= search_radius_mm + 1e-6:
            entry = {
                "kind": "via",
                "net": v.net,
                "primitive_id": v.via_id,
                "layer_id": layer_id,
                "od_mm": round(v.outer_diameter, 3),
                "xy_mm": [round(v.cx, 3), round(v.cy, 3)],
                "distance_mm": round(best_dist, 3),
                "crosses_bridge": crosses,
                "context": best_ctx,
            }
            sort_key = (0 if crosses else 1, round(best_dist, 4), 1, v.net or "", v.via_id)
            candidates.append((sort_key, entry))

    candidates.sort(key=lambda item: item[0])
    out: List[Dict[str, Any]] = []
    seen_ids: set[Tuple[str, str]] = set()
    for _, entry in candidates:
        dedup = (entry["kind"], entry["primitive_id"])
        if dedup in seen_ids:
            continue
        seen_ids.add(dedup)
        out.append(entry)
        if len(out) >= max_blockers:
            break
    return out


def analyze_net_3d_stitching(
    board: BoardModel,
    layer_results: Dict[int, IslandAnalysisResult],
    net_name: str,
    *,
    min_island_area_mm2: float = 0.30,
    primary_dominant_pct: float = 80.0,
) -> Dict[int, Dict[str, Any]]:
    """Analyze 3D multi-layer via/PTH stitching of ``net_name`` across copper layers.

    Determines for each layer whether its multi-island copper pours are benign auxiliary
    islands all stitched by ``>= 1`` net via to an unbroken primary reference plane on
    another copper layer, versus 3D-disconnected or floating dead copper islands.
    """
    nodes: List[Tuple[int, int]] = []
    node_polys: Dict[Tuple[int, int], Polygon] = {}
    node_islands: Dict[Tuple[int, int], CopperIsland] = {}

    for lid, res in layer_results.items():
        for isl in res.islands:
            if isl.polygon is not None:
                key = (lid, isl.island_id)
                nodes.append(key)
                node_polys[key] = isl.polygon
                node_islands[key] = isl

    if not nodes:
        return {}

    parent: Dict[Tuple[int, int], Tuple[int, int]] = {n: n for n in nodes}

    def _find(x: Tuple[int, int]) -> Tuple[int, int]:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: Tuple[int, int], b: Tuple[int, int]) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    # Track direct via links between island nodes on different layers
    via_links: Dict[Tuple[Tuple[int, int], Tuple[int, int]], int] = {}

    def _connect_point(pt: Point, *, is_via: bool) -> None:
        touched: List[Tuple[int, int]] = []
        for n in nodes:
            poly = node_polys[n]
            if poly.covers(pt) or poly.distance(pt) <= 0.05:
                touched.append(n)
        if len(touched) < 2:
            return
        for i in range(1, len(touched)):
            _union(touched[0], touched[i])
        if is_via:
            for i in range(len(touched)):
                for j in range(i + 1, len(touched)):
                    a, b = touched[i], touched[j]
                    if a[0] != b[0]:
                        via_links[(a, b)] = via_links.get((a, b), 0) + 1
                        via_links[(b, a)] = via_links.get((b, a), 0) + 1

    for v in board.vias:
        if v.net == net_name:
            _connect_point(Point(v.cx, v.cy), is_via=True)

    for p in board.pads:
        if p.net == net_name and (p.layer_id == 12 or (p.hole_diameter > 1e-6 and p.plated)):
            _connect_point(Point(p.cx, p.cy), is_via=False)

    # Identify candidate unbroken dominant primary planes per layer
    primary_candidates: Dict[int, CopperIsland] = {}
    for lid, res in layer_results.items():
        big = [i for i in res.islands if i.area_mm2 >= min_island_area_mm2]
        if (
            len(big) == 1
            and big[0].area_pct >= primary_dominant_pct - 1e-6
            and not big[0].pseudo_connected
            and big[0].area_mm2 >= max(min_island_area_mm2, 1.0)
        ):
            primary_candidates[lid] = big[0]

    summary_by_layer: Dict[int, Dict[str, Any]] = {}
    for lid, res in layer_results.items():
        big = [i for i in res.islands if i.area_mm2 >= min_island_area_mm2]
        dead_ids = [i.island_id for i in big if i.via_count == 0 and i.pad_count == 0]

        best_primary_lid: Optional[int] = None
        best_primary_area = -1.0
        best_stitched_vias = 0
        best_all_stitched = False
        best_disconnected_ids: List[int] = []

        for other_lid, primary_isl in primary_candidates.items():
            if other_lid == lid:
                continue
            # Ensure the other layer's plane is genuinely substantial relative to this layer
            if primary_isl.area_mm2 < max(1.0, res.total_area_mm2 * 0.5):
                continue
            p_node = (other_lid, primary_isl.island_id)
            p_root = _find(p_node)
            total_vias = 0
            all_stitched = bool(big)
            disconn: List[int] = []
            for isl in big:
                n = (lid, isl.island_id)
                direct_v = via_links.get((n, p_node), 0)
                same_3d = _find(n) == p_root
                if direct_v >= 1:
                    total_vias += direct_v
                else:
                    all_stitched = False
                if not same_3d:
                    disconn.append(isl.island_id)
            if primary_isl.area_mm2 > best_primary_area:
                best_primary_area = primary_isl.area_mm2
                best_primary_lid = other_lid
                best_stitched_vias = total_vias
                best_all_stitched = all_stitched and (not dead_ids) and (not disconn)
                best_disconnected_ids = disconn

        if best_primary_lid is None:
            # Check 3D components among big islands on this layer alone
            if big:
                root0 = _find((lid, big[0].island_id))
                best_disconnected_ids = [i.island_id for i in big[1:] if _find((lid, i.island_id)) != root0]

        summary_by_layer[lid] = {
            "stitched_to_primary_plane": best_all_stitched,
            "primary_plane_layer_id": best_primary_lid,
            "via_stitched_count": best_stitched_vias,
            "dead_copper_island_ids": dead_ids,
            "disconnected_3d_island_ids": best_disconnected_ids,
        }

    return summary_by_layer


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

    via_pts_all = [Point(v.cx, v.cy) for v, _ in net_vias]
    pad_geoms_all = [pg for _, pg in net_pads]

    for idx, poly in enumerate(raw_polys, start=1):
        c = poly.representative_point()
        (
            bridge_w,
            is_pseudo,
            bn_xy,
            neck_kind,
            minor_area,
            minor_vias,
            minor_pads,
        ) = _estimate_min_bridge_width_detailed(
            poly,
            neck_threshold_mm,
            via_points=via_pts_all,
            pad_geoms=pad_geoms_all,
        )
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
                neck_kind=neck_kind,
                minor_subisland_area_mm2=minor_area,
                minor_subisland_vias=minor_vias,
                minor_subisland_pads=minor_pads,
            )
        )

    blockers = _find_island_blockers(board, net_name, layer_id, islands)

    return IslandAnalysisResult(
        net=net_name,
        layer_id=layer_id,
        total_area_mm2=total_area,
        island_count=len(islands),
        islands=islands,
        pseudo_connection_count=pseudo_cnt,
        island_blockers=blockers,
    )


def find_via_in_non_epad_pads(board: BoardModel) -> List[Dict[str, Any]]:
    """Detect vias touching/inside non-EPAD SMD pads (even on the SAME net -> solder wicking risk!)."""
    findings: List[Dict[str, Any]] = []
    smd_pads = [(p, pad_to_polygon(p)) for p in board.pads if p.is_smd and not p.is_epad]
    for v in board.vias:
        v_pt = Point(v.cx, v.cy)
        v_hole = v_pt.buffer(max(0.05, v.hole_diameter / 2.0), quad_segs=8)
        v_pad = v_pt.buffer(max(0.08, v.outer_diameter / 2.0), quad_segs=8)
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
        ls = LineString(poly.points).buffer(max(0.05, poly.width / 2.0), quad_segs=4)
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


def classify_stiffener_edges(
    stiffener_outlines: List[List[Point2D]],
    board_outline: List[List[Point2D]],
    outer_conformal_tol_mm: float = 0.35,
) -> Tuple[Optional[Any], Optional[Any], Optional[Any], Optional[Any]]:
    """Decompose stiffener boundary lines into (full_edge, internal_transition_edge, outer_conformal_edge, stiff_area).

    Segments within ``<= outer_conformal_tol_mm`` of ``board_outline`` represent outer board-conformal
    edges (zero rigid-to-flex bending hinge); segments inside the board (``> outer_conformal_tol_mm``)
    represent internal rigid-to-flex transition edges.
    """
    edge_lines = [LineString(ring) for ring in stiffener_outlines if len(ring) >= 2]
    if not edge_lines:
        return None, None, None, None
    stiffener_edge = unary_union(edge_lines)

    stiff_polys = []
    for ring in stiffener_outlines:
        if len(ring) >= 4:
            p = Polygon(ring)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty and p.area > 1.0:
                stiff_polys.append(p)
    stiff_area = unary_union(stiff_polys) if stiff_polys else None

    outline_lines = [LineString(ring) for ring in board_outline if len(ring) >= 2]
    if not outline_lines:
        return stiffener_edge, None, None, stiff_area

    outer_band = unary_union(outline_lines).buffer(max(0.01, float(outer_conformal_tol_mm)))
    internal_parts: List[Any] = []
    outer_parts: List[Any] = []

    for ring in stiffener_outlines:
        if len(ring) < 2:
            continue
        for i in range(len(ring) - 1):
            p0, p1 = ring[i], ring[i + 1]
            if abs(p1[0] - p0[0]) < 1e-9 and abs(p1[1] - p0[1]) < 1e-9:
                continue
            seg = LineString([p0, p1])
            diff_in = seg.difference(outer_band)
            if diff_in.is_empty or diff_in.length <= 1e-4:
                outer_parts.append(seg)
            else:
                inter_out = seg.intersection(outer_band)
                # Keep perpendicular transition segments intact to the board corner; only split
                # long segments that substantially hug the board outline before turning inward.
                if (not inter_out.is_empty) and inter_out.length > outer_conformal_tol_mm * 2.5:
                    outer_parts.append(inter_out)
                    internal_parts.append(diff_in)
                else:
                    internal_parts.append(seg)

    internal_edge = unary_union(internal_parts) if internal_parts else None
    outer_edge = unary_union(outer_parts) if outer_parts else None
    return stiffener_edge, internal_edge, outer_edge, stiff_area


def find_stiffener_edge_violations(
    board: BoardModel,
    min_clearance_mm: float = 0.8,
    *,
    outer_conformal_tol_mm: float = 0.35,
    include_outer_conformal: bool = False,
) -> List[Dict[str, Any]]:
    """Check FPC stiffener (L14 GME / L58 / L59) edge setback for components/pads.

    When ``board.board_outline`` is available (and ``include_outer_conformal=False``):
      - Components straddling any stiffener edge always emit ``ERROR`` (``STIFFENER_EDGE_STRADDLE``).
      - Components violating clearance to an internal rigid-to-flex transition edge (or sitting
        outside the stiffener in the flex zone near the edge) emit ``WARNING`` (``STIFFENER_EDGE_TOO_CLOSE``).
      - Components strictly inside the stiffener that only approach an outer board-conformal
        stiffener edge (no bending hinge) emit ``INFO`` with ``edge_kind="outer_conformal"``.
    """
    if not board.stiffener_outlines:
        return []

    stiffener_edge, internal_edge, outer_edge, stiff_area = classify_stiffener_edges(
        board.stiffener_outlines,
        board.board_outline,
        outer_conformal_tol_mm=outer_conformal_tol_mm,
    )
    if stiffener_edge is None:
        return []

    has_outline_split = bool(board.board_outline) and (not include_outer_conformal)
    tol = 1e-4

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
            edge_kind = "internal_transition"
            if internal_edge is not None and not comp_geom.intersects(internal_edge):
                if outer_edge is not None and comp_geom.intersects(outer_edge):
                    edge_kind = "outer_conformal"
            findings.append(
                {
                    "code": "STIFFENER_EDGE_STRADDLE",
                    "severity": "ERROR",
                    "component": comp.designator,
                    "distance_mm": 0.0,
                    "min_required_mm": min_clearance_mm,
                    "edge_kind": edge_kind,
                    "xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                    "bbox_mm": [round(x, 3) for x in comp.bbox],
                    "message": f"Component {comp.designator} straddles FPC stiffener hard edge (0.00 mm < {min_clearance_mm} mm) — extreme solder-joint fracture risk!",
                }
            )
            continue

        if has_outline_split:
            dist_internal = comp_geom.distance(internal_edge) if internal_edge is not None else float("inf")
            dist_outer = comp_geom.distance(outer_edge) if outer_edge is not None else float("inf")

            if dist_internal < min_clearance_mm - tol:
                findings.append(
                    {
                        "code": "STIFFENER_EDGE_TOO_CLOSE",
                        "severity": "WARNING",
                        "component": comp.designator,
                        "distance_mm": round(dist_internal, 3),
                        "min_required_mm": min_clearance_mm,
                        "edge_kind": "internal_transition",
                        "xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                        "bbox_mm": [round(x, 3) for x in comp.bbox],
                        "message": f"Component {comp.designator} is only {dist_internal:.2f} mm from FPC stiffener internal transition edge (recommended >= {min_clearance_mm} mm)",
                    }
                )
            elif inside_stiff and dist_outer < min_clearance_mm - tol:
                findings.append(
                    {
                        "code": "STIFFENER_OUTER_CONFORMAL_EDGE",
                        "severity": "INFO",
                        "component": comp.designator,
                        "distance_mm": round(dist_outer, 3),
                        "min_required_mm": min_clearance_mm,
                        "edge_kind": "outer_conformal",
                        "xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                        "bbox_mm": [round(x, 3) for x in comp.bbox],
                        "message": f"Component {comp.designator} is {dist_outer:.2f} mm from outer board-conformal stiffener edge (strictly inside stiffener; no rigid-to-flex hinge)",
                    }
                )
            elif (not inside_stiff) and dist < min_clearance_mm - tol:
                findings.append(
                    {
                        "code": "STIFFENER_EDGE_TOO_CLOSE",
                        "severity": "WARNING",
                        "component": comp.designator,
                        "distance_mm": round(dist, 3),
                        "min_required_mm": min_clearance_mm,
                        "edge_kind": "internal_transition",
                        "xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                        "bbox_mm": [round(x, 3) for x in comp.bbox],
                        "message": f"Component {comp.designator} is only {dist:.2f} mm from FPC stiffener edge (recommended >= {min_clearance_mm} mm)",
                    }
                )
        elif dist < min_clearance_mm - tol:
            edge_kind = "all_edges"
            if internal_edge is not None and outer_edge is not None:
                edge_kind = (
                    "internal_transition"
                    if comp_geom.distance(internal_edge) <= comp_geom.distance(outer_edge) + 1e-6
                    else "outer_conformal"
                )
            findings.append(
                {
                    "code": "STIFFENER_EDGE_TOO_CLOSE",
                    "severity": "WARNING",
                    "component": comp.designator,
                    "distance_mm": round(dist, 3),
                    "min_required_mm": min_clearance_mm,
                    "edge_kind": edge_kind,
                    "xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                    "bbox_mm": [round(x, 3) for x in comp.bbox],
                    "message": f"Component {comp.designator} is only {dist:.2f} mm from FPC stiffener edge (recommended >= {min_clearance_mm} mm)",
                }
            )
    return findings


# Alias matching descriptive API name
analyze_fpc_stiffener_clearances = find_stiffener_edge_violations
