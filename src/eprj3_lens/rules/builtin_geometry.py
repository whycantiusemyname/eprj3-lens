"""Universal pure-geometry rules (``geometry.*``).

Every rule in this module is tagged with ``"universal"`` and enabled by default in
the ``universal`` profile.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import LineString, Point, Polygon, box as sbox

from ..analysis import analyze_net_3d_stitching, analyze_net_islands
from ..models import BBox, BoardModel, Component, Pad, TextItem
from ..spatial import (
    expand_bbox,
    fill_to_polygon,
    pad_to_polygon,
    text_approx_bbox,
    text_bbox_and_center,
)
from ._helpers import _effective_solder_expansion_mm
from .core import CheckContext, Finding, rule


# ---------------------------------------------------------------------------
# 2. Pure Geometry Rules
# ---------------------------------------------------------------------------

@rule(
    id="geometry.via_pad_clearance",
    category="geometry",
    tags=["universal", "geometry", "via"],
    default_params={"min_ring_to_pad_mm": 0.05, "min_ring_to_mask_mm": 0.0},
    default_severity="ERROR",
    description="Check exact edge-to-edge clearance from both via drill hole and outer copper ring to every non-EPAD SMD pad and its solder-mask opening.",
    measurement_basis="Exact 2D edge-to-edge Euclidean distance from via drill circle and outer copper ring to every non-EPAD SMD pad polygon and its effective solder-mask opening (ring_edge - eff_solder_expansion).",
)
def rule_via_pad_clearance(ctx: CheckContext) -> List[Finding]:
    board = ctx.board
    min_ring_mm = float(ctx.param("min_ring_to_pad_mm", 0.05))
    min_ring_to_mask_mm = float(ctx.param("min_ring_to_mask_mm", 0.0))

    smd_pads = [
        (p, pad_to_polygon(p), _effective_solder_expansion_mm(board, p, 1 if p.layer_id == 1 else 2))
        for p in board.pads
        if p.is_smd and not p.is_epad
    ]
    if not smd_pads or not board.vias:
        return []

    max_pad_mask_exp = max((max(0.0, exp) for _, _, exp in smd_pads), default=0.06)

    findings: List[Finding] = []
    for v in board.vias:
        v_pt = Point(v.cx, v.cy)
        hole_r = max(0.0, v.hole_diameter / 2.0)
        outer_r = max(hole_r, v.outer_diameter / 2.0)
        search_r = outer_r + max(min_ring_mm, max_pad_mask_exp + min_ring_to_mask_mm) + 0.02
        v_outer_poly = v_pt.buffer(max(0.01, outer_r), quad_segs=12)

        for p, pg, eff_solder_exp in smd_pads:
            pb = pg.bounds
            if (
                v.cx + search_r < pb[0]
                or v.cx - search_r > pb[2]
                or v.cy + search_r < pb[1]
                or v.cy - search_r > pb[3]
            ):
                continue

            if pg.contains(v_pt):
                inward = pg.exterior.distance(v_pt)
                drill_dist = -inward - hole_r
                ring_dist = -inward - outer_r
            else:
                center_to_pad = pg.distance(v_pt)
                drill_dist = center_to_pad - hole_r
                ring_dist = center_to_pad - outer_r

            ring_to_mask_dist = ring_dist - eff_solder_exp
            same_net = bool(v.net) and (v.net == p.net)
            bb = tuple(pg.union(v_outer_poly).bounds)

            if drill_dist <= 1e-6:
                findings.append(
                    Finding(
                        rule_id="geometry.via_pad_clearance",
                        severity="ERROR",
                        message=(
                            f"Via {v.via_id} ({v.net or '<no_net>'}) drill penetrates non-EPAD SMD pad "
                            f"{p.designator}.{p.pin_num} ({p.net or '<no_net>'}) "
                            f"[drill_edge={drill_dist:.3f} mm, ring_edge={ring_dist:.3f} mm] — "
                            f"solder wicking / tombstoning risk!"
                        ),
                        location_mm=(v.cx, v.cy),
                        bbox_mm=bb,
                        metrics={
                            "code": "VIA_IN_NON_EPAD_PAD",
                            "component": p.designator,
                            "pin": p.pin_num,
                            "pad_layer_id": p.layer_id,
                            "pad_net": p.net,
                            "via_id": v.via_id,
                            "via_net": v.net,
                            "same_net": same_net,
                            "via_xy_mm": [round(v.cx, 3), round(v.cy, 3)],
                            "pad_xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                            "via_hole_mm": round(v.hole_diameter, 3),
                            "via_od_mm": round(v.outer_diameter, 3),
                            "drill_edge_to_pad_mm": round(drill_dist, 4),
                            "ring_edge_to_pad_mm": round(ring_dist, 4),
                            "min_ring_to_pad_mm": round(min_ring_mm, 4),
                        },
                        suggested_view={
                            "component": p.designator,
                            "preset": "copper_top" if p.layer_id == 1 else "copper_bot",
                            "highlight_nets": [p.net] if p.net else [],
                        },
                    )
                )
            elif ring_dist < min_ring_mm - 1e-9:
                bite_desc = (
                    f"bites {abs(ring_dist):.3f} mm into"
                    if ring_dist < 0.0
                    else f"is only {ring_dist:.3f} mm from"
                )
                findings.append(
                    Finding(
                        rule_id="geometry.via_pad_clearance",
                        severity="WARNING",
                        message=(
                            f"Via {v.via_id} ({v.net or '<no_net>'}) outer copper ring {bite_desc} "
                            f"non-EPAD SMD pad {p.designator}.{p.pin_num} ({p.net or '<no_net>'}) "
                            f"[ring_edge={ring_dist:.3f} mm < {min_ring_mm:.3f} mm, "
                            f"drill_edge={drill_dist:.3f} mm]"
                        ),
                        location_mm=(v.cx, v.cy),
                        bbox_mm=bb,
                        metrics={
                            "code": "VIA_BITING_PAD",
                            "component": p.designator,
                            "pin": p.pin_num,
                            "pad_layer_id": p.layer_id,
                            "pad_net": p.net,
                            "via_id": v.via_id,
                            "via_net": v.net,
                            "same_net": same_net,
                            "via_xy_mm": [round(v.cx, 3), round(v.cy, 3)],
                            "pad_xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                            "via_hole_mm": round(v.hole_diameter, 3),
                            "via_od_mm": round(v.outer_diameter, 3),
                            "drill_edge_to_pad_mm": round(drill_dist, 4),
                            "ring_edge_to_pad_mm": round(ring_dist, 4),
                            "min_ring_to_pad_mm": round(min_ring_mm, 4),
                        },
                        suggested_view={
                            "component": p.designator,
                            "preset": "copper_top" if p.layer_id == 1 else "copper_bot",
                            "highlight_nets": [p.net] if p.net else [],
                        },
                    )
                )
            elif eff_solder_exp >= -5.0 and ring_to_mask_dist < -1e-4:
                findings.append(
                    Finding(
                        rule_id="geometry.via_pad_clearance",
                        severity="WARNING",
                        message=(
                            f"Via {v.via_id} ({v.net or '<no_net>'}) outer copper ring intrudes "
                            f"{abs(ring_to_mask_dist):.3f} mm into solder-mask opening of non-EPAD SMD pad "
                            f"{p.designator}.{p.pin_num} ({p.net or '<no_net>'}) "
                            f"[ring_to_mask={ring_to_mask_dist:.3f} mm, pad_solder_exp={eff_solder_exp:.3f} mm] — "
                            f"solder thieving / bridging risk!"
                        ),
                        location_mm=(v.cx, v.cy),
                        bbox_mm=bb,
                        metrics={
                            "code": "VIA_RING_IN_PAD_MASK",
                            "component": p.designator,
                            "pin": p.pin_num,
                            "pad_layer_id": p.layer_id,
                            "pad_net": p.net,
                            "via_id": v.via_id,
                            "via_net": v.net,
                            "same_net": same_net,
                            "via_xy_mm": [round(v.cx, 3), round(v.cy, 3)],
                            "pad_xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                            "via_hole_mm": round(v.hole_diameter, 3),
                            "via_od_mm": round(v.outer_diameter, 3),
                            "drill_edge_to_pad_mm": round(drill_dist, 4),
                            "ring_edge_to_pad_mm": round(ring_dist, 4),
                            "min_ring_to_pad_mm": round(min_ring_mm, 4),
                            "pad_solder_expansion_mm": round(eff_solder_exp, 4),
                            "ring_edge_to_mask_mm": round(ring_to_mask_dist, 4),
                            "min_ring_to_mask_mm": round(min_ring_to_mask_mm, 4),
                        },
                        suggested_view={
                            "component": p.designator,
                            "preset": "smt_stencil" if p.layer_id == 1 else "bottom_check",
                            "highlight_nets": [p.net] if p.net else [],
                        },
                    )
                )
            elif eff_solder_exp >= -5.0 and min_ring_to_mask_mm > 0.0 and ring_to_mask_dist < min_ring_to_mask_mm - 1e-4:
                findings.append(
                    Finding(
                        rule_id="geometry.via_pad_clearance",
                        severity="WARNING",
                        message=(
                            f"Via {v.via_id} ({v.net or '<no_net>'}) outer copper ring is only "
                            f"{ring_to_mask_dist:.3f} mm from solder-mask opening of non-EPAD SMD pad "
                            f"{p.designator}.{p.pin_num} ({p.net or '<no_net>'}) "
                            f"[ring_to_mask={ring_to_mask_dist:.3f} mm < {min_ring_to_mask_mm:.3f} mm, "
                            f"pad_solder_exp={eff_solder_exp:.3f} mm]"
                        ),
                        location_mm=(v.cx, v.cy),
                        bbox_mm=bb,
                        metrics={
                            "code": "VIA_RING_NEAR_PAD_MASK",
                            "component": p.designator,
                            "pin": p.pin_num,
                            "pad_layer_id": p.layer_id,
                            "pad_net": p.net,
                            "via_id": v.via_id,
                            "via_net": v.net,
                            "same_net": same_net,
                            "via_xy_mm": [round(v.cx, 3), round(v.cy, 3)],
                            "pad_xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                            "via_hole_mm": round(v.hole_diameter, 3),
                            "via_od_mm": round(v.outer_diameter, 3),
                            "drill_edge_to_pad_mm": round(drill_dist, 4),
                            "ring_edge_to_pad_mm": round(ring_dist, 4),
                            "min_ring_to_pad_mm": round(min_ring_mm, 4),
                            "pad_solder_expansion_mm": round(eff_solder_exp, 4),
                            "ring_edge_to_mask_mm": round(ring_to_mask_dist, 4),
                            "min_ring_to_mask_mm": round(min_ring_to_mask_mm, 4),
                        },
                        suggested_view={
                            "component": p.designator,
                            "preset": "smt_stencil" if p.layer_id == 1 else "bottom_check",
                            "highlight_nets": [p.net] if p.net else [],
                        },
                    )
                )
    return findings


@rule(
    id="geometry.gnd_islands",
    category="geometry",
    tags=["universal", "geometry", "gnd"],
    default_params={"net": "GND", "neck_threshold_mm": 0.30, "min_island_area_mm2": 0.30},
    default_severity="ERROR",
    description="Detect disconnected copper islands, 3D via-stitched auxiliary pours, island-slicing blockers, and hair-thin pseudo-connection necks on the reference net.",
    measurement_basis="Morphological union (0.005 mm tolerance) of net pours/fills/tracks/pads/vias per layer; 3D via/PTH stitching across copper layers distinguishes benign via-stitched auxiliary pours (INFO) from dead copper or split primary planes (ERROR/WARNING); iterative inward erosion (-r) with terminal attribution separates current-carrying necks from dead-end slivers.",
)
def rule_gnd_islands(ctx: CheckContext) -> List[Finding]:
    board = ctx.board
    net_name = str(ctx.param("net", "GND"))
    neck_thresh = float(ctx.param("neck_threshold_mm", 0.30))
    min_island_area = float(ctx.param("min_island_area_mm2", 0.30))

    # Determine copper layers to analyze (L2 always; L1 and inner copper layers when they have pours/copper)
    copper_lids: List[int] = [2]
    if any(p.layer_id == 1 and p.net == net_name for p in board.pours):
        copper_lids.append(1)
    for pour in board.pours:
        if pour.net == net_name and pour.layer_id not in copper_lids and pour.layer_id not in (3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 14):
            copper_lids.append(pour.layer_id)

    layer_results: Dict[int, Any] = {}
    for lid in copper_lids:
        res = analyze_net_islands(
            board, net_name=net_name, layer_id=lid, neck_threshold_mm=neck_thresh
        )
        if res.island_count > 0:
            layer_results[lid] = res

    if not layer_results:
        return []

    stitch_info = analyze_net_3d_stitching(
        board,
        layer_results,
        net_name=net_name,
        min_island_area_mm2=min_island_area,
    )

    findings: List[Finding] = []
    for lid, lname in ((2, f"BOT_{net_name}"), (1, f"TOP_{net_name}")):
        isl = layer_results.get(lid)
        if isl is None or isl.island_count == 0:
            continue

        st = stitch_info.get(lid, {})
        is_stitched = bool(st.get("stitched_to_primary_plane", False))
        via_stitched_count = int(st.get("via_stitched_count", 0))
        primary_lid = st.get("primary_plane_layer_id")
        dead_ids = list(st.get("dead_copper_island_ids") or [])
        disconn_3d = list(st.get("disconnected_3d_island_ids") or [])

        if isl.island_count > 1:
            big_islands = [i for i in isl.islands if i.area_mm2 >= min_island_area]
            if len(big_islands) > 1:
                bridge_blockers = [
                    b for b in isl.island_blockers if str(b.get("context", "")).startswith("islands:")
                ] or list(isl.island_blockers)

                island_rows = [
                    {
                        "id": i.island_id,
                        "area_mm2": round(i.area_mm2, 2),
                        "pct": round(i.area_pct, 1),
                        "min_bridge_mm": round(i.min_bridge_width_mm, 2),
                        "via_count": i.via_count,
                        "pad_count": i.pad_count,
                    }
                    for i in big_islands
                ]

                if is_stitched:
                    findings.append(
                        Finding(
                            rule_id="geometry.gnd_islands",
                            severity="INFO",
                            message=(
                                f"Auxiliary {net_name} pour on {lname} has {len(big_islands)} sub-islands "
                                f"({', '.join(f'#{i.island_id}:{i.area_pct:.0f}%' for i in big_islands)}), "
                                f"all via-stitched ({via_stitched_count} via(s)) to unbroken primary {net_name} plane on L{primary_lid}."
                            ),
                            location_mm=big_islands[1].centroid,
                            bbox_mm=tuple(board.bbox),
                            metrics={
                                "code": "GND_AUXILIARY_STITCHED_ISLANDS",
                                "net": net_name,
                                "layer_id": lid,
                                "island_count": len(big_islands),
                                "stitched_to_primary_plane": True,
                                "primary_plane_layer_id": primary_lid,
                                "via_stitched_count": via_stitched_count,
                                "dead_copper_island_ids": dead_ids,
                                "disconnected_3d_island_ids": disconn_3d,
                                "islands": island_rows,
                                "island_blockers": bridge_blockers,
                            },
                            suggested_view={
                                "color_by_island": net_name,
                                "island_layer": lid,
                                "full_board": True,
                            },
                        )
                    )
                else:
                    findings.append(
                        Finding(
                            rule_id="geometry.gnd_islands",
                            severity="WARNING" if lid == 1 else "ERROR",
                            message=(
                                f"{net_name} plane on {lname} is split into {len(big_islands)} disconnected "
                                f"copper islands ({', '.join(f'#{i.island_id}:{i.area_pct:.0f}%' for i in big_islands)})!"
                            ),
                            location_mm=big_islands[1].centroid,
                            bbox_mm=tuple(board.bbox),
                            metrics={
                                "code": "GND_FRAGMENTED_ISLANDS",
                                "net": net_name,
                                "layer_id": lid,
                                "island_count": len(big_islands),
                                "stitched_to_primary_plane": False,
                                "primary_plane_layer_id": primary_lid,
                                "via_stitched_count": via_stitched_count,
                                "dead_copper_island_ids": dead_ids,
                                "disconnected_3d_island_ids": disconn_3d,
                                "islands": island_rows,
                                "island_blockers": bridge_blockers,
                            },
                            suggested_view={
                                "color_by_island": net_name,
                                "island_layer": lid,
                                "full_board": True,
                            },
                        )
                    )

        for i in isl.islands:
            if i.pseudo_connected and i.bottleneck_xy is not None:
                bn_blockers = [
                    b for b in isl.island_blockers if b.get("context") == f"bottleneck:#{i.island_id}"
                ]
                neck_msg = (
                    f"Auxiliary {net_name} island #{i.island_id} on {lname} has narrow neck "
                    f"({i.min_bridge_width_mm:.2f} mm < {neck_thresh:.2f} mm) at "
                    f"({i.bottleneck_xy[0]:.2f}, {i.bottleneck_xy[1]:.2f}) mm, "
                    f"via-stitched ({via_stitched_count} via(s)) to unbroken primary {net_name} plane on L{primary_lid} "
                    f"[minor branch: {i.minor_subisland_vias} vias, {i.minor_subisland_pads} pads]"
                    if is_stitched
                    else (
                        f"{net_name} island #{i.island_id} on {lname} has hair-thin pseudo-connection neck "
                        f"({i.min_bridge_width_mm:.2f} mm < {neck_thresh:.2f} mm) at "
                        f"({i.bottleneck_xy[0]:.2f}, {i.bottleneck_xy[1]:.2f}) mm "
                        f"[minor branch: {i.minor_subisland_vias} vias, {i.minor_subisland_pads} pads]"
                    )
                )
                findings.append(
                    Finding(
                        rule_id="geometry.gnd_islands",
                        severity="INFO" if is_stitched else "WARNING",
                        message=neck_msg,
                        location_mm=i.bottleneck_xy,
                        bbox_mm=tuple(i.bbox),
                        metrics={
                            "code": "GND_PSEUDO_CONNECTION",
                            "neck_kind": "pseudo_connection",
                            "net": net_name,
                            "layer_id": lid,
                            "island_id": i.island_id,
                            "stitched_to_primary_plane": is_stitched,
                            "primary_plane_layer_id": primary_lid,
                            "via_stitched_count": via_stitched_count,
                            "min_bridge_width_mm": round(i.min_bridge_width_mm, 3),
                            "neck_threshold_mm": round(neck_thresh, 3),
                            "minor_subisland_area_mm2": round(i.minor_subisland_area_mm2, 3)
                            if i.minor_subisland_area_mm2 is not None
                            else None,
                            "minor_subisland_vias": i.minor_subisland_vias,
                            "minor_subisland_pads": i.minor_subisland_pads,
                            "island_blockers": bn_blockers,
                        },
                        suggested_view={
                            "color_by_island": net_name,
                            "island_layer": lid,
                        },
                    )
                )
            elif i.neck_kind == "sliver_ear" and i.bottleneck_xy is not None:
                findings.append(
                    Finding(
                        rule_id="geometry.gnd_islands",
                        severity="INFO",
                        message=(
                            f"{net_name} island #{i.island_id} on {lname} has benign dead-end copper sliver/ear "
                            f"(width ~{i.min_bridge_width_mm:.2f} mm < {neck_thresh:.2f} mm; 0 vias, 0 pads) at "
                            f"({i.bottleneck_xy[0]:.2f}, {i.bottleneck_xy[1]:.2f}) mm"
                        ),
                        location_mm=i.bottleneck_xy,
                        bbox_mm=tuple(i.bbox),
                        metrics={
                            "code": "GND_SLIVER_EAR",
                            "neck_kind": "sliver_ear",
                            "net": net_name,
                            "layer_id": lid,
                            "island_id": i.island_id,
                            "min_bridge_width_mm": round(i.min_bridge_width_mm, 3),
                            "neck_threshold_mm": round(neck_thresh, 3),
                            "minor_subisland_area_mm2": round(i.minor_subisland_area_mm2, 3)
                            if i.minor_subisland_area_mm2 is not None
                            else None,
                            "minor_subisland_vias": i.minor_subisland_vias,
                            "minor_subisland_pads": i.minor_subisland_pads,
                        },
                        suggested_view={
                            "color_by_island": net_name,
                            "island_layer": lid,
                        },
                    )
                )
    return findings


@rule(
    id="geometry.silk_on_pad",
    category="geometry",
    tags=["universal", "geometry", "silk"],
    default_params={"min_clearance_mm": 0.05},
    default_severity="WARNING",
    description="Check silkscreen strokes (POLY), visible texts (STRING/ATTR), and silkscreen FILL/CIRCLE polygons on L3/L4 against pad solder mask openings.",
    measurement_basis="Shapely intersection area between L3/L4 silkscreen strokes (buffered by width/2), CCW text boxes, or fills and effective pad solder-mask openings expanded by min_clearance_mm.",
)
def rule_silk_on_pad(ctx: CheckContext) -> List[Finding]:
    board = ctx.board
    min_clearance_mm = float(ctx.param("min_clearance_mm", 0.05))

    mask_openings: Dict[int, List[Tuple[Pad, Polygon]]] = {1: [], 2: []}
    for p in board.pads:
        if p.layer_id in (1, 12):
            exp = _effective_solder_expansion_mm(board, p, side=1)
            mask_openings[1].append((p, pad_to_polygon(p, expansion_mm=max(0.0, exp) + min_clearance_mm)))
        if p.layer_id in (2, 12):
            exp = _effective_solder_expansion_mm(board, p, side=2)
            mask_openings[2].append((p, pad_to_polygon(p, expansion_mm=max(0.0, exp) + min_clearance_mm)))

    findings: List[Finding] = []

    # 1. Silkscreen POLY strokes (L3 -> top, L4 -> bot)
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
                origin = (
                    "footprint_stroke"
                    if (poly.source_component or poly.source_footprint_uuid)
                    else "board_stroke"
                )
                fp_uuid = poly.source_footprint_uuid
                if not fp_uuid and poly.source_component and poly.source_component in board.components:
                    fp_uuid = board.components[poly.source_component].footprint_uuid
                target_comp = p.designator
                src_comp = poly.source_component
                metrics: Dict[str, Any] = {
                    "code": "SILK_ON_PAD",
                    "kind": "stroke",
                    "origin": origin,
                    "primitive_id": poly.poly_id,
                    "layer_id": poly.layer_id,
                    "stroke_width_mm": round(poly.width, 4),
                    "component": target_comp or src_comp,
                    "pad": f"{p.designator}.{p.pin_num}",
                    "overlap_area_mm2": round(inter.area, 4),
                    "min_clearance_mm": min_clearance_mm,
                }
                if target_comp:
                    metrics["target_component"] = target_comp
                if src_comp and src_comp != target_comp:
                    metrics["source_component"] = src_comp
                elif src_comp:
                    metrics["source_component"] = src_comp
                if fp_uuid:
                    metrics["footprint_uuid"] = fp_uuid
                findings.append(
                    Finding(
                        rule_id="geometry.silk_on_pad",
                        severity="WARNING",
                        message=(
                            f"Silkscreen stroke overlaps solder mask opening of {p.designator}.{p.pin_num} "
                            f"({inter.area:.3f} mm²)"
                        ),
                        location_mm=(c.x, c.y),
                        bbox_mm=tuple(inter.union(mg).bounds),
                        metrics=metrics,
                        suggested_view={"component": p.designator, "preset": "silk_check"},
                    )
                )
                break

    # 2. Visible silkscreen TEXT boxes (L3/L4)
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
                origin = (
                    "designator_text"
                    if (txt.key == "Designator" or txt.parent_component)
                    else "board_text"
                )
                target_comp = p.designator
                src_comp = txt.parent_component
                fp_uuid = ""
                if src_comp and ":" in txt.text_id and not txt.key and src_comp in board.components:
                    fp_uuid = board.components[src_comp].footprint_uuid
                t_metrics: Dict[str, Any] = {
                    "code": "SILK_TEXT_ON_PAD",
                    "kind": "text",
                    "origin": origin,
                    "primitive_id": txt.text_id,
                    "text": txt.text,
                    "layer_id": txt.layer_id,
                    "component": target_comp or src_comp,
                    "pad": f"{p.designator}.{p.pin_num}",
                    "overlap_area_mm2": round(inter.area, 4),
                    "min_clearance_mm": min_clearance_mm,
                }
                if target_comp:
                    t_metrics["target_component"] = target_comp
                if src_comp:
                    t_metrics["source_component"] = src_comp
                if fp_uuid:
                    t_metrics["footprint_uuid"] = fp_uuid
                findings.append(
                    Finding(
                        rule_id="geometry.silk_on_pad",
                        severity="WARNING",
                        message=(
                            f"Silkscreen text '{txt.text}' overlaps pad {p.designator}.{p.pin_num} "
                            f"solder opening ({inter.area:.3f} mm²)"
                        ),
                        location_mm=(c.x, c.y),
                        bbox_mm=tuple(tg.union(mg).bounds),
                        metrics=t_metrics,
                        suggested_view={"component": p.designator, "preset": "silk_check"},
                    )
                )
                break

    # 3. Footprint & board silkscreen FILL / CIRCLE polygons on layers 3 & 4
    for fill in board.fills:
        if fill.layer_id not in (3, 4):
            continue
        side = 1 if fill.layer_id == 3 else 2
        fg = fill_to_polygon(fill)
        if fg is None or fg.is_empty:
            continue
        fb = fg.bounds
        for p, mg in mask_openings[side]:
            mb = mg.bounds
            if fb[2] < mb[0] or fb[0] > mb[2] or fb[3] < mb[1] or fb[1] > mb[3]:
                continue
            inter = fg.intersection(mg)
            if not inter.is_empty and inter.area > 0.002:
                c = inter.centroid
                origin = (
                    "footprint_fill"
                    if (fill.source_component or fill.source_footprint_uuid)
                    else "board_fill"
                )
                fp_uuid = fill.source_footprint_uuid
                if not fp_uuid and fill.source_component and fill.source_component in board.components:
                    fp_uuid = board.components[fill.source_component].footprint_uuid
                target_comp = p.designator
                src_comp = fill.source_component
                f_metrics: Dict[str, Any] = {
                    "code": "SILK_FILL_ON_PAD",
                    "kind": "fill",
                    "origin": origin,
                    "primitive_id": fill.fill_id,
                    "fill_id": fill.fill_id,
                    "layer_id": fill.layer_id,
                    "component": target_comp or src_comp,
                    "pad": f"{p.designator}.{p.pin_num}",
                    "overlap_area_mm2": round(inter.area, 4),
                    "min_clearance_mm": min_clearance_mm,
                }
                if target_comp:
                    f_metrics["target_component"] = target_comp
                if src_comp:
                    f_metrics["source_component"] = src_comp
                if fp_uuid:
                    f_metrics["footprint_uuid"] = fp_uuid
                findings.append(
                    Finding(
                        rule_id="geometry.silk_on_pad",
                        severity="WARNING",
                        message=(
                            f"Silkscreen fill/circle ({fill.fill_id}) on L{fill.layer_id} overlaps solder mask "
                            f"opening of {p.designator}.{p.pin_num} ({inter.area:.3f} mm²)"
                        ),
                        location_mm=(c.x, c.y),
                        bbox_mm=tuple(fg.union(mg).bounds),
                        metrics=f_metrics,
                        suggested_view={"component": p.designator, "preset": "silk_check"},
                    )
                )
                break

    return findings


def _valid_component_bbox(comp: Component) -> Optional[BBox]:
    """Return a non-degenerate mm bounding box for ``comp`` (merging pads if present), or None for empty/dummy parts."""
    pad_bb: Optional[BBox] = None
    if comp.pads:
        xs: List[float] = []
        ys: List[float] = []
        for p in comp.pads:
            pb = pad_to_polygon(p).bounds
            xs.extend((pb[0], pb[2]))
            ys.extend((pb[1], pb[3]))
        if xs and ys:
            pad_bb = (min(xs), min(ys), max(xs), max(ys))

    bx0, by0, bx1, by1 = comp.bbox
    has_comp_bb = (bx1 - bx0) > 1e-6 or (by1 - by0) > 1e-6
    if has_comp_bb:
        if pad_bb is not None:
            return (
                min(bx0, pad_bb[0]),
                min(by0, pad_bb[1]),
                max(bx1, pad_bb[2]),
                max(by1, pad_bb[3]),
            )
        return comp.bbox
    return pad_bb


def _silk_text_bbox_and_center(txt: TextItem) -> Tuple[BBox, Tuple[float, float]]:
    """Delegate to the unified CCW silkscreen text geometry helper in spatial.py."""
    return text_bbox_and_center(txt)


def _point_to_bbox_distance_mm(px: float, py: float, bb: BBox) -> float:
    dx = max(bb[0] - px, 0.0, px - bb[2])
    dy = max(bb[1] - py, 0.0, py - bb[3])
    return math.hypot(dx, dy)


@rule(
    id="geometry.silk_designator_ownership",
    category="geometry",
    tags=["universal", "geometry", "silk"],
    default_params={"min_self_distance_mm": 1.8, "neighbor_margin_mm": 0.35},
    default_severity="WARNING",
    description="Detect visible silkscreen Designator labels placed far from their own component and closer to a same-side neighbor.",
    measurement_basis="2D distance from visible Designator CCW text-box center to own-component merged bbox vs nearest same-side neighbor bbox.",
)
def rule_silk_designator_ownership(ctx: CheckContext) -> List[Finding]:
    board = ctx.board
    min_self_dist = float(ctx.param("min_self_distance_mm", 1.8))
    neighbor_margin = float(ctx.param("neighbor_margin_mm", 0.35))

    # Precompute valid bounding boxes per board side (1=TOP, 2=BOT), ignoring dummy/empty-bbox components
    side_comps: Dict[int, List[Tuple[Component, BBox]]] = {1: [], 2: []}
    comp_bboxes: Dict[str, BBox] = {}
    for comp in board.components.values():
        if comp.layer_id not in (1, 2):
            continue
        bb = _valid_component_bbox(comp)
        if bb is None:
            continue
        comp_bboxes[comp.designator] = bb
        side_comps[comp.layer_id].append((comp, bb))

    findings: List[Finding] = []
    for txt in board.texts:
        if not txt.visible or txt.key != "Designator" or txt.layer_id not in (3, 4):
            continue
        if not txt.text.strip() or not txt.parent_component:
            continue
        comp = board.components.get(txt.parent_component)
        if comp is None:
            continue
        side = 1 if txt.layer_id == 3 else 2
        if comp.layer_id != side:
            continue
        self_bb = comp_bboxes.get(comp.designator)
        if self_bb is None:
            continue

        txt_bb, (tcx, tcy) = _silk_text_bbox_and_center(txt)
        d_self = _point_to_bbox_distance_mm(tcx, tcy, self_bb)
        if d_self <= min_self_dist:
            continue

        nearest_comp: Optional[Component] = None
        nearest_bb: Optional[BBox] = None
        d_neighbor = math.inf
        for other, obb in side_comps[side]:
            if other.designator == comp.designator:
                continue
            d = _point_to_bbox_distance_mm(tcx, tcy, obb)
            if (round(d, 6), other.designator) < (round(d_neighbor, 6), nearest_comp.designator if nearest_comp else ""):
                d_neighbor = d
                nearest_comp = other
                nearest_bb = obb

        if nearest_comp is not None and nearest_bb is not None and (d_neighbor + neighbor_margin < d_self):
            union_bb: BBox = (
                min(txt_bb[0], self_bb[0], nearest_bb[0]),
                min(txt_bb[1], self_bb[1], nearest_bb[1]),
                max(txt_bb[2], self_bb[2], nearest_bb[2]),
                max(txt_bb[3], self_bb[3], nearest_bb[3]),
            )
            findings.append(
                Finding(
                    rule_id="geometry.silk_designator_ownership",
                    severity="WARNING",
                    message=(
                        f"Silkscreen designator '{txt.text}' (L{txt.layer_id}) is {d_self:.2f} mm from "
                        f"{comp.designator} but only {d_neighbor:.2f} mm from same-side neighbor "
                        f"{nearest_comp.designator} — ambiguous silkscreen ownership"
                    ),
                    location_mm=(tcx, tcy),
                    bbox_mm=union_bb,
                    metrics={
                        "code": "SILK_DESIGNATOR_AMBIGUOUS",
                        "component": comp.designator,
                        "neighbor": nearest_comp.designator,
                        "text": txt.text,
                        "d_self_mm": round(d_self, 3),
                        "d_neighbor_mm": round(d_neighbor, 3),
                        "min_self_distance_mm": round(min_self_dist, 3),
                        "neighbor_margin_mm": round(neighbor_margin, 3),
                        "layer_id": txt.layer_id,
                    },
                    suggested_view={"component": comp.designator},
                )
            )

    return findings

