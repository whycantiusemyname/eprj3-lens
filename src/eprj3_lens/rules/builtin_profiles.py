"""Process-specific and board-type-specific optional rules (NOT tagged ``"universal"``).

These rules are only executed when enabled by a matching profile (e.g. ``jlc-fpc``,
``jlc-2l-std``, ``jlc-4l-std``) or explicitly selected via ``--select``.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from ..analysis import classify_stiffener_edges, find_stiffener_edge_violations
from ..models import Track, Via
from ..spatial import via_to_polygon
from .core import CheckContext, Finding, rule


def _collect_stiffener_rings(ctx: CheckContext) -> List[List[Tuple[float, float]]]:
    """Collect stiffener outline rings from board.stiffener_outlines (L14/L58/L59) or Gerber GME."""
    rings: List[List[Tuple[float, float]]] = [
        list(ring) for ring in ctx.board.stiffener_outlines if len(ring) >= 2
    ]
    if not rings:
        gme = ctx.fab_layer("GME")
        if gme is not None:
            for prim in gme.primitives:
                if not prim.polarity:
                    continue
                if prim.kind in ("line", "arc") and len(prim.points) >= 2:
                    rings.append(list(prim.points))
                elif prim.kind == "polygon" and len(prim.points) >= 3:
                    p = Polygon(prim.points)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if not p.is_empty:
                        rings.append(list(p.exterior.coords))
    return rings


def _build_stiffener_edge_geometry(ctx: CheckContext) -> Optional[Any]:
    """Build stiffener edge LineString union from board.stiffener_outlines (L14/L58/L59) or Gerber GME."""
    rings = _collect_stiffener_rings(ctx)
    if not rings:
        return None
    return unary_union([LineString(ring) for ring in rings if len(ring) >= 2])


@rule(
    id="fpc.stiffener_component_clearance",
    category="geometry",
    tags=["fpc", "stiffener"],
    default_params={
        "min_clearance_mm": 0.80,
        "outer_conformal_tol_mm": 0.35,
        "include_outer_conformal": False,
    },
    default_severity="ERROR",
    description="Check FPC stiffener (L14 GME / L58 / L59) edge setback for components/pads.",
    measurement_basis="Exact 2D edge-to-edge distance from component pad-union polygon to L14/L58/L59 stiffener edges, separating internal rigid-to-flex hinges from outer board-conformal edges (within outer_conformal_tol_mm of board_outline).",
)
def rule_fpc_stiffener_component_clearance(ctx: CheckContext) -> List[Finding]:
    if not ctx.board.stiffener_outlines:
        ctx.mark_skipped("No stiffener outlines (layer 14 GME / L58 / L59) found on board")
        return []

    min_clearance = float(ctx.param("min_clearance_mm", 0.80))
    outer_tol = float(ctx.param("outer_conformal_tol_mm", 0.35))
    include_outer = bool(ctx.param("include_outer_conformal", False))
    raw_findings = find_stiffener_edge_violations(
        ctx.board,
        min_clearance_mm=min_clearance,
        outer_conformal_tol_mm=outer_tol,
        include_outer_conformal=include_outer,
    )

    findings: List[Finding] = []
    for rf in raw_findings:
        xy = rf.get("xy_mm")
        bb = rf.get("bbox_mm")
        comp = rf.get("component")
        findings.append(
            Finding(
                rule_id="fpc.stiffener_component_clearance",
                severity=str(rf.get("severity", "ERROR")).upper(),
                message=str(rf.get("message", "")),
                location_mm=(float(xy[0]), float(xy[1])) if xy and len(xy) >= 2 else None,
                bbox_mm=(float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
                if bb and len(bb) >= 4
                else None,
                metrics={
                    "code": rf.get("code", "STIFFENER_EDGE_VIOLATION"),
                    "component": comp,
                    "distance_mm": rf.get("distance_mm"),
                    "min_required_mm": min_clearance,
                    "edge_kind": rf.get("edge_kind", "internal_transition"),
                },
                suggested_view={"component": comp, "preset": "fpc_stiffener"} if comp else {"preset": "fpc_stiffener"},
            )
        )
    return findings


@rule(
    id="fpc.stiffener_via_clearance",
    category="geometry",
    tags=["fpc", "stiffener", "via"],
    default_params={
        "min_clearance_mm": 0.80,
        "outer_conformal_tol_mm": 0.35,
        "include_outer_conformal": False,
    },
    default_severity="ERROR",
    description="Detect vias sitting on or within min_clearance_mm of an FPC L14/L58/L59 stiffener hard edge.",
    measurement_basis="Exact 2D edge-to-edge distance from via outer copper ring to L14/L58/L59/GME stiffener edges, separating internal rigid-to-flex hinges from outer board-conformal edges.",
)
def rule_fpc_stiffener_via_clearance(ctx: CheckContext) -> List[Finding]:
    rings = _collect_stiffener_rings(ctx)
    if not rings:
        ctx.mark_skipped("No stiffener outlines (layer 14 GME / L58 / L59) found on board")
        return []
    if not ctx.board.vias:
        return []

    min_clearance = float(ctx.param("min_clearance_mm", 0.80))
    outer_tol = float(ctx.param("outer_conformal_tol_mm", 0.35))
    include_outer = bool(ctx.param("include_outer_conformal", False))

    stiffener_edge, internal_edge, outer_edge, stiff_area = classify_stiffener_edges(
        rings, ctx.board.board_outline, outer_conformal_tol_mm=outer_tol
    )
    if stiffener_edge is None:
        ctx.mark_skipped("No stiffener outlines (layer 14 GME / L58 / L59) found on board")
        return []

    has_outline_split = bool(ctx.board.board_outline) and (not include_outer)
    tol = 1e-4
    findings: List[Finding] = []

    for v in ctx.board.vias:
        v_poly = via_to_polygon(v, use_hole=False)
        edge_dist = v_poly.distance(stiffener_edge)
        center_dist = Point(v.cx, v.cy).distance(stiffener_edge)
        straddles = v_poly.intersects(stiffener_edge)
        inside_stiff = stiff_area.contains(v_poly) if stiff_area is not None else False

        pad_r = max(0.5, v.outer_diameter / 2.0 + min_clearance)
        bb = (v.cx - pad_r, v.cy - pad_r, v.cx + pad_r, v.cy + pad_r)

        if straddles:
            edge_kind = "internal_transition"
            if internal_edge is not None and not v_poly.intersects(internal_edge):
                if outer_edge is not None and v_poly.intersects(outer_edge):
                    edge_kind = "outer_conformal"
            findings.append(
                Finding(
                    rule_id="fpc.stiffener_via_clearance",
                    severity="ERROR",
                    message=(
                        f"Via {v.via_id} ({v.net or '<no_net>'}) at ({v.cx:.2f}, {v.cy:.2f}) mm "
                        f"straddles FPC stiffener hard edge (0.00 mm < {min_clearance:.2f} mm) — "
                        f"high via barrel fracture risk!"
                    ),
                    location_mm=(v.cx, v.cy),
                    bbox_mm=bb,
                    metrics={
                        "code": "STIFFENER_VIA_STRADDLE",
                        "via_id": v.via_id,
                        "via_net": v.net,
                        "via_hole_mm": round(v.hole_diameter, 3),
                        "via_od_mm": round(v.outer_diameter, 3),
                        "edge_distance_mm": 0.0,
                        "center_distance_mm": round(center_dist, 4),
                        "min_required_mm": min_clearance,
                        "edge_kind": edge_kind,
                    },
                    suggested_view={"preset": "fpc_stiffener"},
                )
            )
            continue

        if has_outline_split:
            dist_internal = v_poly.distance(internal_edge) if internal_edge is not None else float("inf")
            dist_outer = v_poly.distance(outer_edge) if outer_edge is not None else float("inf")
            if dist_internal < min_clearance - tol:
                findings.append(
                    Finding(
                        rule_id="fpc.stiffener_via_clearance",
                        severity="WARNING",
                        message=(
                            f"Via {v.via_id} ({v.net or '<no_net>'}) at ({v.cx:.2f}, {v.cy:.2f}) mm is only "
                            f"{dist_internal:.2f} mm from FPC stiffener internal transition edge (recommended >= {min_clearance:.2f} mm)"
                        ),
                        location_mm=(v.cx, v.cy),
                        bbox_mm=bb,
                        metrics={
                            "code": "STIFFENER_VIA_TOO_CLOSE",
                            "via_id": v.via_id,
                            "via_net": v.net,
                            "via_hole_mm": round(v.hole_diameter, 3),
                            "via_od_mm": round(v.outer_diameter, 3),
                            "edge_distance_mm": round(dist_internal, 4),
                            "center_distance_mm": round(center_dist, 4),
                            "min_required_mm": min_clearance,
                            "edge_kind": "internal_transition",
                        },
                        suggested_view={"preset": "fpc_stiffener"},
                    )
                )
            elif inside_stiff and dist_outer < min_clearance - tol:
                findings.append(
                    Finding(
                        rule_id="fpc.stiffener_via_clearance",
                        severity="INFO",
                        message=(
                            f"Via {v.via_id} ({v.net or '<no_net>'}) at ({v.cx:.2f}, {v.cy:.2f}) mm is "
                            f"{dist_outer:.2f} mm from outer board-conformal stiffener edge (strictly inside stiffener)"
                        ),
                        location_mm=(v.cx, v.cy),
                        bbox_mm=bb,
                        metrics={
                            "code": "STIFFENER_VIA_OUTER_CONFORMAL_EDGE",
                            "via_id": v.via_id,
                            "via_net": v.net,
                            "via_hole_mm": round(v.hole_diameter, 3),
                            "via_od_mm": round(v.outer_diameter, 3),
                            "edge_distance_mm": round(dist_outer, 4),
                            "center_distance_mm": round(center_dist, 4),
                            "min_required_mm": min_clearance,
                            "edge_kind": "outer_conformal",
                        },
                        suggested_view={"preset": "fpc_stiffener"},
                    )
                )
            elif (not inside_stiff) and edge_dist < min_clearance - tol:
                findings.append(
                    Finding(
                        rule_id="fpc.stiffener_via_clearance",
                        severity="WARNING",
                        message=(
                            f"Via {v.via_id} ({v.net or '<no_net>'}) at ({v.cx:.2f}, {v.cy:.2f}) mm is only "
                            f"{edge_dist:.2f} mm from FPC stiffener hard edge (recommended >= {min_clearance:.2f} mm)"
                        ),
                        location_mm=(v.cx, v.cy),
                        bbox_mm=bb,
                        metrics={
                            "code": "STIFFENER_VIA_TOO_CLOSE",
                            "via_id": v.via_id,
                            "via_net": v.net,
                            "via_hole_mm": round(v.hole_diameter, 3),
                            "via_od_mm": round(v.outer_diameter, 3),
                            "edge_distance_mm": round(edge_dist, 4),
                            "center_distance_mm": round(center_dist, 4),
                            "min_required_mm": min_clearance,
                            "edge_kind": "internal_transition",
                        },
                        suggested_view={"preset": "fpc_stiffener"},
                    )
                )
        elif edge_dist < min_clearance - tol:
            findings.append(
                Finding(
                    rule_id="fpc.stiffener_via_clearance",
                    severity="WARNING",
                    message=(
                        f"Via {v.via_id} ({v.net or '<no_net>'}) at ({v.cx:.2f}, {v.cy:.2f}) mm is only "
                        f"{edge_dist:.2f} mm from FPC stiffener hard edge (recommended >= {min_clearance:.2f} mm)"
                    ),
                    location_mm=(v.cx, v.cy),
                    bbox_mm=bb,
                    metrics={
                        "code": "STIFFENER_VIA_TOO_CLOSE",
                        "via_id": v.via_id,
                        "via_net": v.net,
                        "via_hole_mm": round(v.hole_diameter, 3),
                        "via_od_mm": round(v.outer_diameter, 3),
                        "edge_distance_mm": round(edge_dist, 4),
                        "center_distance_mm": round(center_dist, 4),
                        "min_required_mm": min_clearance,
                        "edge_kind": "all_edges",
                    },
                    suggested_view={"preset": "fpc_stiffener"},
                )
            )

    return findings


@rule(
    id="mfg.min_track_width",
    category="geometry",
    tags=["mfg", "jlc"],
    default_params={"min_width_mm": 0.127},
    default_severity="ERROR",
    description="Flag copper tracks narrower than the manufacturer minimum trace width capability.",
    measurement_basis="Compares every board track segment width (mm) on copper layers against min_width_mm capability limit.",
)
def rule_mfg_min_track_width(ctx: CheckContext) -> List[Finding]:
    min_width = float(ctx.param("min_width_mm", 0.127))
    if not ctx.board.tracks:
        return []

    grouped: Dict[Tuple[str, int], List[Track]] = {}
    for tr in ctx.board.tracks:
        if tr.width <= 0.0:
            continue
        if tr.width < min_width - 1e-6:
            grouped.setdefault((tr.net or "<no_net>", tr.layer_id), []).append(tr)

    findings: List[Finding] = []
    for (net, layer_id), segs in sorted(grouped.items()):
        worst = min(segs, key=lambda t: t.width)
        total_len = sum(math.hypot(t.x2 - t.x1, t.y2 - t.y1) for t in segs)
        xs = [x for t in segs for x in (t.x1, t.x2)]
        ys = [y for t in segs for y in (t.y1, t.y2)]
        wx = (worst.x1 + worst.x2) / 2.0
        wy = (worst.y1 + worst.y2) / 2.0
        findings.append(
            Finding(
                rule_id="mfg.min_track_width",
                severity="ERROR",
                message=(
                    f"Track(s) on net '{net}' (L{layer_id}) narrower than {min_width:.3f} mm capability: "
                    f"min={worst.width:.4f} mm across {len(segs)} segment(s) ({total_len:.2f} mm total)"
                ),
                location_mm=(wx, wy),
                bbox_mm=(min(xs), min(ys), max(xs), max(ys)),
                metrics={
                    "code": "MIN_TRACK_WIDTH_VIOLATION",
                    "net": net,
                    "layer_id": layer_id,
                    "min_width_mm": round(worst.width, 4),
                    "limit_mm": round(min_width, 4),
                    "segment_count": len(segs),
                    "total_length_mm": round(total_len, 3),
                    "worst_track_id": worst.track_id,
                },
                suggested_view={
                    "preset": "copper_top" if layer_id == 1 else "copper_bot",
                    "highlight_nets": [net] if net != "<no_net>" else [],
                },
            )
        )
    return findings


@rule(
    id="mfg.min_via_spec",
    category="geometry",
    tags=["mfg", "jlc"],
    default_params={"min_hole_mm": 0.20, "min_od_mm": 0.45},
    default_severity="ERROR",
    description="Flag vias with drill hole or outer copper diameter smaller than manufacturer capability.",
    measurement_basis="Compares every via drill hole diameter and outer copper pad diameter (mm) against min_hole_mm and min_od_mm capability limits.",
)
def rule_mfg_min_via_spec(ctx: CheckContext) -> List[Finding]:
    min_hole = float(ctx.param("min_hole_mm", 0.20))
    min_od = float(ctx.param("min_od_mm", 0.45))
    if not ctx.board.vias:
        return []

    findings: List[Finding] = []
    for v in ctx.board.vias:
        hole_bad = v.hole_diameter < min_hole - 1e-6
        od_bad = v.outer_diameter < min_od - 1e-6
        if not (hole_bad or od_bad):
            continue

        reasons: List[str] = []
        if hole_bad:
            reasons.append(f"hole {v.hole_diameter:.3f} mm < {min_hole:.3f} mm")
        if od_bad:
            reasons.append(f"OD {v.outer_diameter:.3f} mm < {min_od:.3f} mm")

        annular = (v.outer_diameter - v.hole_diameter) / 2.0
        r = max(0.3, v.outer_diameter / 2.0)
        findings.append(
            Finding(
                rule_id="mfg.min_via_spec",
                severity="ERROR",
                message=(
                    f"Via {v.via_id} ({v.net or '<no_net>'}) at ({v.cx:.2f}, {v.cy:.2f}) mm violates "
                    f"minimum via spec: {', '.join(reasons)}"
                ),
                location_mm=(v.cx, v.cy),
                bbox_mm=(v.cx - r, v.cy - r, v.cx + r, v.cy + r),
                metrics={
                    "code": "MIN_VIA_SPEC_VIOLATION",
                    "via_id": v.via_id,
                    "via_net": v.net,
                    "hole_diameter_mm": round(v.hole_diameter, 4),
                    "outer_diameter_mm": round(v.outer_diameter, 4),
                    "annular_ring_mm": round(annular, 4),
                    "min_hole_mm": round(min_hole, 4),
                    "min_od_mm": round(min_od, 4),
                },
                suggested_view={
                    "preset": "copper_top",
                    "highlight_nets": [v.net] if v.net else [],
                },
            )
        )
    return findings
