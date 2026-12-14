"""Universal real-Gerber & fabrication-pack rules (``gerber.*`` and ``fab.*``).

Every rule in this module is tagged with ``"universal"`` and enabled by default in
the ``universal`` profile.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import Point, Polygon, box as sbox
from shapely.ops import unary_union
from shapely.strtree import STRtree

from ..models import BoardModel, GerberLayer, Pad
from ..parsers.excellon import detect_duplicate_drill_files
from ..spatial import expand_bbox, fill_to_polygon, pad_to_polygon, track_to_polygon
from ._helpers import (
    _effective_solder_expansion_mm,
    _extract_board_outline_polygon,
    _extract_polygons,
    _is_checkable_solder_mask_pad,
)
from .core import CheckContext, Finding, rule


# ---------------------------------------------------------------------------
# 3. Real Gerber & Fabrication Pack Rules
# ---------------------------------------------------------------------------

@rule(
    id="gerber.paste_coverage",
    category="gerber",
    tags=["universal", "gerber", "paste"],
    default_params={"epad_max_paste_pct": 78.0, "mismatch_tol_pct": 18.0, "small_pad_area_mm2": 0.15},
    default_severity="ERROR",
    description="Cross-verify SMD pads against real Gerber GTP/GBP paste coverage, EPAD overage, and source-vs-Gerber mismatch.",
    measurement_basis="Shapely area ratio (real Gerber GTP/GBP dark-clear union intersected with SMD pad polygon) / pad area, compared against .epcb2 expected paste coverage.",
)
def rule_gerber_paste_coverage(ctx: CheckContext) -> List[Finding]:
    if ctx.fab is None:
        ctx.mark_skipped("No FabPack provided")
        return []

    gtp_geom = ctx.fab_geom("GTP")
    gbp_geom = ctx.fab_geom("GBP")
    if gtp_geom is None and gbp_geom is None:
        ctx.mark_skipped("Neither GTP nor GBP layer found in FabPack")
        return []

    board = ctx.board
    epad_max_pct = float(ctx.param("epad_max_paste_pct", 78.0))
    mismatch_tol_pct = float(ctx.param("mismatch_tol_pct", 18.0))
    small_pad_area_mm2 = float(ctx.param("small_pad_area_mm2", 0.15))

    findings: List[Finding] = []
    side_configs = [
        (1, "GTP", 7, 9, gtp_geom),
        (2, "GBP", 8, 10, gbp_geom),
    ]

    for side, role, paste_lid, asm_lid, gerb_geom in side_configs:
        if gerb_geom is None:
            continue

        src_paste_fills = [
            g for f in board.fills if f.layer_id == paste_lid for g in [fill_to_polygon(f)] if g is not None
        ]
        src_paste_union = unary_union(src_paste_fills) if src_paste_fills else None
        src_asm_fills = [
            g for f in board.fills if f.layer_id == asm_lid for g in [fill_to_polygon(f)] if g is not None
        ]
        src_asm_union = unary_union(src_asm_fills) if src_asm_fills else None

        for p in board.pads:
            if not p.is_smd or p.layer_id != side:
                continue
            pg = pad_to_polygon(p)
            if pg.area < 1e-4:
                continue
            comp = board.components.get(p.designator)
            comp_bb = tuple(comp.bbox) if comp else tuple(pg.bounds)

            has_paste_fill = bool(
                src_paste_union is not None
                and src_paste_union.intersects(pg)
                and src_paste_union.intersection(pg).area > 1e-4
            )
            has_asm_fill = bool(
                src_asm_union is not None
                and src_asm_union.intersects(pg)
                and src_asm_union.intersection(pg).area > 1e-4
            )

            pad_paste_exp = p.top_paste_expansion if side == 1 else p.bot_paste_expansion
            src_paste_geom = None
            if not p.paste_disabled:
                # EasyEDA Pro: POLYGON pads with pasteExpansion=None defer to explicit L7/L8 fills when present
                if not (p.shape == "POLYGON" and pad_paste_exp is None and has_paste_fill):
                    src_paste_geom = pad_to_polygon(p, expansion_mm=(pad_paste_exp or 0.0))
            if has_paste_fill and src_paste_union is not None:
                part = src_paste_union.intersection(pg)
                src_paste_geom = part if src_paste_geom is None else src_paste_geom.union(part)
            src_paste_pct = (
                (100.0 * src_paste_geom.intersection(pg).area / pg.area)
                if src_paste_geom is not None
                else 0.0
            )

            gerb_inter = gerb_geom.intersection(pg)
            gerb_paste_pct = 100.0 * gerb_inter.area / pg.area

            is_intentional_nopaste = (
                p.paste_disabled
                and not has_asm_fill
                and not p.is_epad
                and p.designator.upper().startswith(("TP", "FID", "MH", "H", "J", "CN"))
            )

            if gerb_paste_pct < 2.0 and not is_intentional_nopaste:
                findings.append(
                    Finding(
                        rule_id="gerber.paste_coverage",
                        severity="ERROR",
                        message=(
                            f"Real Gerber {role} has 0% solder paste on SMD pad {p.designator}.{p.pin_num} "
                            f"(source expected {src_paste_pct:.1f}%) — check layerId={paste_lid} vs {asm_lid} "
                            f"or disabled paste!"
                        ),
                        location_mm=(p.cx, p.cy),
                        bbox_mm=comp_bb,
                        metrics={
                            "code": "GERBER_PASTE_ZERO",
                            "gerber_role": role,
                            "component": p.designator,
                            "pin": p.pin_num,
                            "net": p.net,
                            "source_paste_pct": round(src_paste_pct, 1),
                            "gerber_paste_pct": round(gerb_paste_pct, 1),
                        },
                        suggested_view={"component": p.designator, "diff_gerber_layer": role},
                    )
                )
            elif p.is_epad and gerb_paste_pct > epad_max_pct:
                findings.append(
                    Finding(
                        rule_id="gerber.paste_coverage",
                        severity="ERROR",
                        message=(
                            f"EPAD {p.designator}.{p.pin_num} real Gerber {role} coverage is {gerb_paste_pct:.1f}% "
                            f"(> {epad_max_pct:.0f}% limit; source .epcb2 expected {src_paste_pct:.1f}%) — "
                            f"solid paste causes QFN floating/voids (or ghost writeback from .esch2)!"
                        ),
                        location_mm=(p.cx, p.cy),
                        bbox_mm=comp_bb,
                        metrics={
                            "code": "GERBER_EPAD_PASTE_OVERAGE",
                            "gerber_role": role,
                            "component": p.designator,
                            "pin": p.pin_num,
                            "net": p.net,
                            "source_paste_pct": round(src_paste_pct, 1),
                            "gerber_paste_pct": round(gerb_paste_pct, 1),
                            "recommended_max_pct": epad_max_pct,
                        },
                        suggested_view={"component": p.designator, "diff_gerber_layer": role},
                    )
                )
            elif abs(gerb_paste_pct - src_paste_pct) > mismatch_tol_pct:
                is_small_pad_excess = (
                    (not p.is_epad)
                    and (pg.area <= small_pad_area_mm2)
                    and (src_paste_pct > 0.0)
                    and (gerb_paste_pct > src_paste_pct)
                )
                if is_small_pad_excess:
                    findings.append(
                        Finding(
                            rule_id="gerber.paste_coverage",
                            severity="WARNING",
                            message=(
                                f"Small non-EPAD pad {p.designator}.{p.pin_num} ({pg.area:.3f} mm²) has extra "
                                f"Gerber {role} paste flash: .epcb2 expects {src_paste_pct:.1f}% paste, real "
                                f"Gerber {role} has {gerb_paste_pct:.1f}% (excess paste rather than missing paste)."
                            ),
                            location_mm=(p.cx, p.cy),
                            bbox_mm=comp_bb,
                            metrics={
                                "code": "GERBER_SOURCE_PASTE_EXCESS_SMALL_PAD",
                                "gerber_role": role,
                                "component": p.designator,
                                "pin": p.pin_num,
                                "net": p.net,
                                "pad_area_mm2": round(pg.area, 4),
                                "small_pad_area_mm2": small_pad_area_mm2,
                                "source_paste_pct": round(src_paste_pct, 1),
                                "gerber_paste_pct": round(gerb_paste_pct, 1),
                                "mismatch_tol_pct": mismatch_tol_pct,
                            },
                            suggested_view={"component": p.designator, "diff_gerber_layer": role},
                        )
                    )
                else:
                    findings.append(
                        Finding(
                            rule_id="gerber.paste_coverage",
                            severity="ERROR",
                            message=(
                                f"Source-vs-Gerber {role} mismatch on {p.designator}.{p.pin_num}: "
                                f".epcb2 expects {src_paste_pct:.1f}% paste, real Gerber {role} has {gerb_paste_pct:.1f}%!"
                            ),
                            location_mm=(p.cx, p.cy),
                            bbox_mm=comp_bb,
                            metrics={
                                "code": "GERBER_SOURCE_PASTE_MISMATCH",
                                "gerber_role": role,
                                "component": p.designator,
                                "pin": p.pin_num,
                                "net": p.net,
                                "source_paste_pct": round(src_paste_pct, 1),
                                "gerber_paste_pct": round(gerb_paste_pct, 1),
                                "mismatch_tol_pct": mismatch_tol_pct,
                            },
                            suggested_view={"component": p.designator, "diff_gerber_layer": role},
                        )
                    )

    return findings


def _check_solder_mask_side(
    ctx: CheckContext,
    *,
    rule_id: str,
    side: int,
    role: str,
    under_code: str,
    tight_code: str,
    preset: str,
) -> List[Finding]:
    if ctx.fab is None:
        ctx.mark_skipped("No FabPack provided")
        return []

    if ctx.fab_layer(role) is None:
        ctx.mark_skipped(f"Gerber {role} layer not present in FabPack")
        return []

    mask_geom = ctx.fab_geom(role)
    if mask_geom is None:
        mask_geom = Polygon()  # Layer file exists with 0 openings -> 0.0% opening coverage!

    min_exp = float(ctx.param("min_expansion_mm", 0.015))
    min_mask_dam_mm = float(ctx.param("min_mask_dam_mm", 0.0))
    min_trace_to_mask_mm = float(ctx.param("min_trace_to_mask_mm", 0.0))
    board = ctx.board
    side_label = "TOP" if side == 1 else "BOT"
    findings: List[Finding] = []

    mask_polys: List[Polygon] = [
        mp for mp in _extract_polygons(mask_geom) if not mp.is_empty and mp.area > 1e-5
    ]
    mask_tree = STRtree(mask_polys) if mask_polys else None
    pad_entries: List[Dict[str, Any]] = []
    mp_to_pad_entries: Dict[int, List[int]] = {}

    for p in board.pads:
        if not _is_checkable_solder_mask_pad(p, side):
            continue
        pg = pad_to_polygon(p)
        if pg.area < 1e-4:
            continue
        comp = board.components.get(p.designator)
        comp_bb = tuple(comp.bbox) if comp else tuple(pg.bounds)

        mask_cov = mask_geom.intersection(pg).area / pg.area
        pg_exp = pad_to_polygon(p, expansion_mm=min_exp)
        mask_exp_cov = mask_geom.intersection(pg_exp).area / pg_exp.area
        exp_ring = pg_exp.difference(pg)
        ring_cov = (
            mask_geom.intersection(exp_ring).area / exp_ring.area
            if exp_ring.area > 1e-6
            else mask_exp_cov
        )

        # Map this pad to its overlapping connected Gerber mask polygon(s)
        eff_exp = max(0.0, _effective_solder_expansion_mm(board, p, side))
        eff_mask_poly = pad_to_polygon(p, expansion_mm=eff_exp)
        best_mp_idx: Optional[int] = None
        best_inter_area = 0.0
        overlapping_mp_idxs: set[int] = set()
        if mask_tree is not None:
            for raw_idx in mask_tree.query(pg):
                mp_i = int(raw_idx)
                mp = mask_polys[mp_i]
                if not mp.intersects(pg):
                    continue
                ia = float(mp.intersection(pg).area)
                if ia > 1e-4:
                    overlapping_mp_idxs.add(mp_i)
                    if ia > best_inter_area:
                        best_inter_area = ia
                        best_mp_idx = mp_i
        entry_idx = len(pad_entries)
        pad_entries.append(
            {
                "pad": p,
                "pg": pg,
                "eff_exp": eff_exp,
                "eff_mask_poly": eff_mask_poly,
                "mp_idx": best_mp_idx,
                "mp_idxs": overlapping_mp_idxs,
                "local_mask": None,
            }
        )
        for mp_i in overlapping_mp_idxs:
            mp_to_pad_entries.setdefault(mp_i, []).append(entry_idx)

        if mask_cov < 0.96:
            findings.append(
                Finding(
                    rule_id=rule_id,
                    severity="ERROR",
                    message=(
                        f"Real Gerber {role} only opens {mask_cov * 100:.1f}% of {side_label} pad "
                        f"{p.designator}.{p.pin_num} (solder mask encroaches on copper pad)!"
                    ),
                    location_mm=(p.cx, p.cy),
                    bbox_mm=comp_bb,
                    metrics={
                        "code": under_code,
                        "side": side_label,
                        "gerber_role": role,
                        "component": p.designator,
                        "pin": p.pin_num,
                        "pad_layer_id": p.layer_id,
                        "pad_coverage_pct": round(mask_cov * 100.0, 1),
                        "exp_coverage_pct": round(mask_exp_cov * 100.0, 1),
                        "exp_ring_coverage_pct": round(ring_cov * 100.0, 1),
                        "min_expansion_mm": min_exp,
                    },
                    suggested_view={"component": p.designator, "preset": preset},
                )
            )
        elif ring_cov < 0.80:
            findings.append(
                Finding(
                    rule_id=rule_id,
                    severity="WARNING",
                    message=(
                        f"Real Gerber {role} expansion on {side_label} pad {p.designator}.{p.pin_num} "
                        f"is below {min_exp:.3f} mm ({ring_cov * 100:.1f}% expansion-ring coverage)"
                    ),
                    location_mm=(p.cx, p.cy),
                    bbox_mm=comp_bb,
                    metrics={
                        "code": tight_code,
                        "side": side_label,
                        "gerber_role": role,
                        "component": p.designator,
                        "pin": p.pin_num,
                        "pad_layer_id": p.layer_id,
                        "pad_coverage_pct": round(mask_cov * 100.0, 1),
                        "exp_coverage_pct": round(mask_exp_cov * 100.0, 1),
                        "exp_ring_coverage_pct": round(ring_cov * 100.0, 1),
                        "min_expansion_mm": min_exp,
                    },
                    suggested_view={"component": p.designator, "preset": preset},
                )
            )

    # Resolve each pad's bounded local Gerber mask opening (never leaks across a gang/merged bus)
    for entry in pad_entries:
        mp_i = entry["mp_idx"]
        if mp_i is None:
            continue
        mp = mask_polys[mp_i]
        p = entry["pad"]
        eff_exp = entry["eff_exp"]
        eff_poly = entry["eff_mask_poly"]
        if len(mp_to_pad_entries.get(mp_i, ())) > 1 or mp.area > max(eff_poly.area * 6.0, 4.0):
            clip_win = pad_to_polygon(p, expansion_mm=max(eff_exp, 0.05) + 0.20)
            clipped = mp.intersection(clip_win)
            entry["local_mask"] = clipped if (clipped is not None and not clipped.is_empty) else None
        else:
            entry["local_mask"] = mp

    # Check A: Different-net solder-mask dam / merged opening
    # Restricted strictly to:
    #   1) Cross-component different-net pad pairs;
    #   2) Same-component EPAD <-> different-net peripheral pin pairs.
    eligible_indices = [
        idx for idx, e in enumerate(pad_entries) if e["pad"].net and e["mp_idx"] is not None
    ]
    if len(eligible_indices) >= 2:
        elig_geoms = [pad_entries[idx]["eff_mask_poly"] for idx in eligible_indices]
        elig_tree = STRtree(elig_geoms)
        max_eff_exp = max(pad_entries[idx]["eff_exp"] for idx in eligible_indices)
        pair_search_margin = max(min_mask_dam_mm, 0.25) + max_eff_exp + 0.25

        for pos_a, idx_a in enumerate(eligible_indices):
            ea = pad_entries[idx_a]
            pa = ea["pad"]
            q_box = sbox(*expand_bbox(ea["eff_mask_poly"].bounds, pair_search_margin))
            for raw_pos_b in elig_tree.query(q_box):
                pos_b = int(raw_pos_b)
                if pos_b <= pos_a:
                    continue
                idx_b = eligible_indices[pos_b]
                eb = pad_entries[idx_b]
                pb = eb["pad"]
                if pa.net == pb.net:
                    continue
                if pa.designator != pb.designator:
                    pair_kind = "cross_component"
                elif pa.is_epad != pb.is_epad:
                    pair_kind = "epad_to_pin"
                else:
                    continue

                if pair_kind == "epad_to_pin" and pb.is_epad and not pa.is_epad:
                    e1, e2 = eb, ea
                else:
                    e1, e2 = ea, eb
                p1, p2 = e1["pad"], e2["pad"]
                pad_a_id = f"{p1.designator}.{p1.pin_num}"
                pad_b_id = f"{p2.designator}.{p2.pin_num}"
                pair_bb = tuple(e1["pg"].union(e2["pg"]).bounds)
                mid_xy = ((p1.cx + p2.cx) / 2.0, (p1.cy + p2.cy) / 2.0)

                common_mps = e1["mp_idxs"] & e2["mp_idxs"]
                lm1 = e1["local_mask"]
                lm2 = e2["local_mask"]
                is_local_merge = False
                if common_mps:
                    if any(len(mp_to_pad_entries.get(mp_c, ())) <= 2 for mp_c in common_mps):
                        is_local_merge = True
                    elif lm1 is not None and lm2 is not None and lm1.intersects(lm2):
                        is_local_merge = True

                if is_local_merge:
                    findings.append(
                        Finding(
                            rule_id=rule_id,
                            severity="ERROR",
                            message=(
                                f"Real Gerber {role} solder-mask opening merges different-net {side_label} pads "
                                f"{pad_a_id} ({p1.net}) and {pad_b_id} ({p2.net}) (solder-mask dam = 0.000 mm)!"
                            ),
                            location_mm=mid_xy,
                            bbox_mm=pair_bb,
                            metrics={
                                "code": "GERBER_MASK_OPENING_MERGED",
                                "side": side_label,
                                "gerber_role": role,
                                "pair_kind": pair_kind,
                                "component": p1.designator,
                                "other_component": p2.designator,
                                "pad_a": pad_a_id,
                                "pad_b": pad_b_id,
                                "net_a": p1.net,
                                "net_b": p2.net,
                                "dam_mm": 0.0,
                            },
                            suggested_view={
                                "component": (
                                    f"{p1.designator},{p2.designator}"
                                    if p1.designator != p2.designator
                                    else p1.designator
                                ),
                                "preset": preset,
                            },
                        )
                    )
                elif min_mask_dam_mm > 0.0 and not common_mps:
                    g1 = lm1 if lm1 is not None else e1["eff_mask_poly"]
                    g2 = lm2 if lm2 is not None else e2["eff_mask_poly"]
                    dam_mm = float(g1.distance(g2))
                    if dam_mm < min_mask_dam_mm - 1e-4:
                        findings.append(
                            Finding(
                                rule_id=rule_id,
                                severity="WARNING",
                                message=(
                                    f"Real Gerber {role} solder-mask dam between different-net {side_label} pads "
                                    f"{pad_a_id} ({p1.net}) and {pad_b_id} ({p2.net}) is too narrow "
                                    f"({dam_mm:.3f} mm < {min_mask_dam_mm:.3f} mm)"
                                ),
                                location_mm=mid_xy,
                                bbox_mm=pair_bb,
                                metrics={
                                    "code": "GERBER_MASK_DAM_TOO_NARROW",
                                    "side": side_label,
                                    "gerber_role": role,
                                    "pair_kind": pair_kind,
                                    "component": p1.designator,
                                    "other_component": p2.designator,
                                    "pad_a": pad_a_id,
                                    "pad_b": pad_b_id,
                                    "net_a": p1.net,
                                    "net_b": p2.net,
                                    "dam_mm": round(dam_mm, 4),
                                    "min_mask_dam_mm": round(min_mask_dam_mm, 4),
                                },
                                suggested_view={
                                    "component": (
                                        f"{p1.designator},{p2.designator}"
                                        if p1.designator != p2.designator
                                        else p1.designator
                                    ),
                                    "preset": preset,
                                },
                            )
                        )

    # Check B: Different-net copper trace exposed in / too close to pad's local Gerber mask opening
    # (Passing min_trace_to_mask_mm < 0 explicitly disables Check B, e.g. for legacy unrouted synthetic fixtures.)
    side_tracks = [t for t in board.tracks if t.layer_id == side and t.net]
    if min_trace_to_mask_mm >= 0.0 and side_tracks and pad_entries:
        max_track_half_w = max((t.width / 2.0 for t in side_tracks), default=0.25)
        track_query_margin = max(min_trace_to_mask_mm, 0.0) + max_track_half_w + 0.05
        track_poly_cache: Dict[int, Polygon] = {}

        def _get_track_poly(tr: Any) -> Polygon:
            tid = id(tr)
            poly = track_poly_cache.get(tid)
            if poly is None:
                poly = track_to_polygon(tr)
                track_poly_cache[tid] = poly
            return poly

        for entry in pad_entries:
            p = entry["pad"]
            local_mask = entry["local_mask"]
            if not p.net or local_mask is None or local_mask.is_empty:
                continue
            cand_tracks = ctx.spatial.query_tracks(expand_bbox(local_mask.bounds, track_query_margin))
            by_net: Dict[str, List[Any]] = {}
            for tr in cand_tracks:
                if tr.layer_id != side or not tr.net or tr.net == p.net:
                    continue
                by_net.setdefault(tr.net, []).append(tr)
            if not by_net:
                continue

            pad_label = f"{p.designator}.{p.pin_num}"
            for trace_net in sorted(by_net.keys()):
                t_geoms = [_get_track_poly(tr) for tr in by_net[trace_net]]
                hit_geoms = [tg for tg in t_geoms if local_mask.intersects(tg)]
                exposed_area = 0.0
                inter_geom = None
                if hit_geoms:
                    hit_union = unary_union(hit_geoms) if len(hit_geoms) > 1 else hit_geoms[0]
                    inter_geom = local_mask.intersection(hit_union)
                    if inter_geom is not None and not inter_geom.is_empty:
                        exposed_area = float(inter_geom.area)

                if exposed_area > 0.001:
                    rep_pt = inter_geom.representative_point() if inter_geom is not None else Point(p.cx, p.cy)
                    hit_bb = tuple(local_mask.union(inter_geom).bounds) if inter_geom is not None else tuple(local_mask.bounds)
                    findings.append(
                        Finding(
                            rule_id=rule_id,
                            severity="ERROR",
                            message=(
                                f"Different-net {side_label} trace '{trace_net}' is exposed inside real Gerber {role} "
                                f"mask opening of pad {pad_label} ({p.net}) (exposed={exposed_area:.4f} mm²) — "
                                f"solder bridging risk!"
                            ),
                            location_mm=(float(rep_pt.x), float(rep_pt.y)),
                            bbox_mm=hit_bb,
                            metrics={
                                "code": "GERBER_TRACE_EXPOSED_IN_MASK",
                                "side": side_label,
                                "gerber_role": role,
                                "component": p.designator,
                                "pin": p.pin_num,
                                "pad": pad_label,
                                "pad_net": p.net,
                                "trace_net": trace_net,
                                "exposed_area_mm2": round(exposed_area, 4),
                            },
                            suggested_view={
                                "component": p.designator,
                                "preset": preset,
                                "highlight_nets": [trace_net, p.net],
                            },
                        )
                    )
                elif min_trace_to_mask_mm > 0.0:
                    min_dist = min(float(local_mask.distance(tg)) for tg in t_geoms)
                    if min_dist < min_trace_to_mask_mm - 1e-4:
                        findings.append(
                            Finding(
                                rule_id=rule_id,
                                severity="WARNING",
                                message=(
                                    f"Different-net {side_label} trace '{trace_net}' is only {min_dist:.3f} mm from "
                                    f"real Gerber {role} mask opening of pad {pad_label} ({p.net}) "
                                    f"(< {min_trace_to_mask_mm:.3f} mm)"
                                ),
                                location_mm=(p.cx, p.cy),
                                bbox_mm=tuple(local_mask.bounds),
                                metrics={
                                    "code": "GERBER_TRACE_NEAR_MASK_OPENING",
                                    "side": side_label,
                                    "gerber_role": role,
                                    "component": p.designator,
                                    "pin": p.pin_num,
                                    "pad": pad_label,
                                    "pad_net": p.net,
                                    "trace_net": trace_net,
                                    "clearance_mm": round(min_dist, 4),
                                    "min_trace_to_mask_mm": round(min_trace_to_mask_mm, 4),
                                },
                                suggested_view={
                                    "component": p.designator,
                                    "preset": preset,
                                    "highlight_nets": [trace_net, p.net],
                                },
                            )
                        )

    # Check C: Deterministic via-tenting statistics & unexpected opening check on explicitly tented vias
    # (Only EPADs are exempted from unexpected-opening warnings on tented vias)
    if board.vias:
        same_side_epad_geoms = [
            pad_to_polygon(p, expansion_mm=max(0.0, _effective_solder_expansion_mm(board, p, side)))
            for p in board.pads
            if p.layer_id in (side, 12) and p.is_epad
        ]
        epad_mask_union = unary_union(same_side_epad_geoms) if same_side_epad_geoms else None
        rule_via_exp = (
            board.design_rules.solder_via_top_expan_mm
            if side == 1
            else board.design_rules.solder_via_bot_expan_mm
        )

        tented_vias = 0
        untented_vias = 0
        unexpected_openings: List[Tuple[Any, float, float]] = []

        for v in board.vias:
            v_probe = Point(v.cx, v.cy).buffer(max(0.05, v.hole_diameter / 2.0), quad_segs=8)
            inter_area = float(mask_geom.intersection(v_probe).area) if mask_geom.intersects(v_probe) else 0.0
            has_opening = inter_area > 0.002
            if has_opening:
                untented_vias += 1
            else:
                tented_vias += 1

            raw_via_exp = v.top_solder_expansion if side == 1 else v.bot_solder_expansion
            eff_via_exp = raw_via_exp if raw_via_exp is not None else rule_via_exp
            explicitly_tented = (
                eff_via_exp is not None
                and eff_via_exp < -1e-3
                and ((v.outer_diameter / 2.0) + eff_via_exp <= 1e-6)
            )
            if explicitly_tented and has_opening:
                inside_epad = bool(epad_mask_union is not None and epad_mask_union.intersects(v_probe))
                if not inside_epad:
                    unexpected_openings.append((v, float(eff_via_exp), inter_area))

        via_tented_pct = round(100.0 * tented_vias / len(board.vias), 1)
        ctx.record_stat("tented_vias", tented_vias)
        ctx.record_stat("untented_vias", untented_vias)
        ctx.record_stat("via_tented_pct", via_tented_pct)

        for v, eff_via_exp, inter_area in unexpected_openings:
            vr = max(0.3, v.outer_diameter / 2.0)
            findings.append(
                Finding(
                    rule_id=rule_id,
                    severity="WARNING",
                    message=(
                        f"Real Gerber {role} has unexpected solder mask opening ({inter_area:.4f} mm²) "
                        f"on {side_label} tented via {v.via_id} ({v.net or '<no_net>'}) at "
                        f"({v.cx:.2f}, {v.cy:.2f}) mm (.epcb2 via expansion={eff_via_exp:.3f} mm)"
                    ),
                    location_mm=(v.cx, v.cy),
                    bbox_mm=(v.cx - vr, v.cy - vr, v.cx + vr, v.cy + vr),
                    metrics={
                        "code": "GERBER_TENTED_VIA_UNEXPECTED_OPENING",
                        "side": side_label,
                        "gerber_role": role,
                        "via_id": v.via_id,
                        "via_net": v.net,
                        "expected_expansion_mm": round(eff_via_exp, 4),
                        "opening_area_mm2": round(inter_area, 4),
                        "tented_vias": tented_vias,
                        "untented_vias": untented_vias,
                        "via_tented_pct": via_tented_pct,
                    },
                    suggested_view={"preset": preset},
                )
            )

    return findings


@rule(
    id="gerber.solder_mask_top",
    category="gerber",
    tags=["universal", "gerber", "solder_mask"],
    default_params={
        "min_expansion_mm": 0.015,
        "min_mask_dam_mm": 0.0,
        "min_trace_to_mask_mm": 0.0,
    },
    default_severity="ERROR",
    description="Verify real Gerber GTS top solder mask opening coverage, pad expansion, cross-layer mask dams/trace exposure, and via-tenting consistency.",
    measurement_basis="Shapely area ratio of real Gerber GTS openings over top SMD/PTH copper pads (>= 96%), outer min_expansion_mm ring (>= 80%), cross-component and EPAD-to-pin different-net solder-mask dam/merge check, same-layer different-net trace exposure/clearance vs local GTS opening, plus deterministic via-tenting stats and unexpected-opening check on non-EPAD tented vias.",
)
def rule_gerber_solder_mask_top(ctx: CheckContext) -> List[Finding]:
    return _check_solder_mask_side(
        ctx,
        rule_id="gerber.solder_mask_top",
        side=1,
        role="GTS",
        under_code="GERBER_SOLDERMASK_UNDER_COVERAGE",
        tight_code="GERBER_SOLDERMASK_TIGHT_EXPANSION",
        preset="smt_stencil",
    )


@rule(
    id="gerber.solder_mask_bottom",
    category="gerber",
    tags=["universal", "gerber", "solder_mask"],
    default_params={
        "min_expansion_mm": 0.015,
        "min_mask_dam_mm": 0.0,
        "min_trace_to_mask_mm": 0.0,
    },
    default_severity="ERROR",
    description="Verify real Gerber GBS bottom solder mask opening coverage, pad expansion, cross-layer mask dams/trace exposure, and via-tenting consistency.",
    measurement_basis="Shapely area ratio of real Gerber GBS openings over bottom SMD/PTH copper pads (>= 96%), outer min_expansion_mm ring (>= 80%), cross-component and EPAD-to-pin different-net solder-mask dam/merge check, same-layer different-net trace exposure/clearance vs local GBS opening, plus deterministic via-tenting stats and unexpected-opening check on non-EPAD tented vias.",
)
def rule_gerber_solder_mask_bottom(ctx: CheckContext) -> List[Finding]:
    return _check_solder_mask_side(
        ctx,
        rule_id="gerber.solder_mask_bottom",
        side=2,
        role="GBS",
        under_code="GERBER_BOT_SOLDERMASK_UNDER_COVERAGE",
        tight_code="GERBER_BOT_SOLDERMASK_TIGHT_EXPANSION",
        preset="copper_bot",
    )


@rule(
    id="gerber.silk_gto_defects",
    category="gerber",
    tags=["universal", "gerber", "silk"],
    default_params={"pad_clearance_mm": 0.02, "outline_margin_mm": 0.05},
    default_severity="WARNING",
    description="Inspect real Gerber GTO (top) and GBO (bottom) silkscreen vector primitives for GTS/GBS solder-opening overlap and GKO board-outline protrusion.",
    measurement_basis="Shapely intersection of real Gerber GTO/GBO ink with GTS/GBS openings (+pad_clearance_mm) and difference outside GKO/board_outline (+outline_margin_mm), tagged by gerber_role (GTO | GBO).",
)
def rule_gerber_silk_gto_defects(ctx: CheckContext) -> List[Finding]:
    if ctx.fab is None:
        ctx.mark_skipped("No FabPack provided")
        return []

    side_specs = [
        ("GTO", "GTS", (1, 12), "silk_check", "GERBER_GTO_ON_GTS_OPENING", "GERBER_GTO_OUTSIDE_OUTLINE"),
        ("GBO", "GBS", (2, 12), "bottom_check", "GERBER_GBO_ON_GBS_OPENING", "GERBER_GBO_OUTSIDE_OUTLINE"),
    ]
    active_sides = []
    for silk_role, mask_role, pad_layers, preset, overlap_code, outline_code in side_specs:
        s_geom = ctx.fab_geom(silk_role)
        if s_geom is not None and not s_geom.is_empty:
            active_sides.append((silk_role, mask_role, pad_layers, preset, overlap_code, outline_code, s_geom))

    if not active_sides:
        ctx.mark_skipped("Neither GTO nor GBO silkscreen layer present or non-empty in FabPack")
        return []

    pad_clearance_mm = float(ctx.param("pad_clearance_mm", 0.02))
    outline_margin_mm = float(ctx.param("outline_margin_mm", 0.05))
    outline_poly, outline_src = _extract_board_outline_polygon(ctx)
    allowed_region = None
    if outline_poly is not None and not outline_poly.is_empty:
        allowed_region = (
            outline_poly.buffer(outline_margin_mm, join_style=2)
            if outline_margin_mm > 1e-6
            else outline_poly
        )

    findings: List[Finding] = []

    for silk_role, mask_role, pad_layers, preset, overlap_code, outline_code, silk_geom in active_sides:
        # 1. Real GTO/GBO silkscreen ink overlapping real GTS/GBS solder mask openings
        mask_geom = ctx.fab_geom(mask_role)
        if mask_geom is not None and not mask_geom.is_empty:
            mask_check = (
                mask_geom.buffer(pad_clearance_mm, quad_segs=6)
                if pad_clearance_mm > 1e-6
                else mask_geom
            )
            overlap = silk_geom.intersection(mask_check)
            overlap_polys = [p for p in _extract_polygons(overlap) if p.area > 0.001]

            grouped_by_pad: Dict[str, List[Tuple[Polygon, Optional[Pad]]]] = {}
            unattributed: List[Polygon] = []

            for op in overlap_polys:
                ob = op.bounds
                search_bb = (ob[0] - 0.5, ob[1] - 0.5, ob[2] + 0.5, ob[3] + 0.5)
                cand_pads = [
                    p for p in ctx.spatial.query_pads(search_bb) if p.layer_id in pad_layers
                ]
                best_pad: Optional[Pad] = None
                best_dist = 1e9
                for p in cand_pads:
                    d = pad_to_polygon(p).distance(op)
                    if d < best_dist:
                        best_dist = d
                        best_pad = p
                if best_pad is not None and best_dist <= 0.35:
                    key = f"{best_pad.designator}.{best_pad.pin_num}"
                    grouped_by_pad.setdefault(key, []).append((op, best_pad))
                else:
                    unattributed.append(op)

            for pad_key, entries in sorted(grouped_by_pad.items()):
                merged_op = unary_union([e[0] for e in entries])
                ref_pad = entries[0][1]
                assert ref_pad is not None
                direct_area = merged_op.intersection(mask_geom).area
                c = merged_op.centroid
                bb = tuple(merged_op.union(pad_to_polygon(ref_pad)).bounds)
                findings.append(
                    Finding(
                        rule_id="gerber.silk_gto_defects",
                        severity="WARNING",
                        message=(
                            f"Real Gerber {silk_role} silkscreen overlaps {mask_role} solder mask opening at {pad_key} "
                            f"(overlap={merged_op.area:.4f} mm², direct_on_opening={direct_area:.4f} mm²)"
                        ),
                        location_mm=(c.x, c.y),
                        bbox_mm=bb,
                        metrics={
                            "code": overlap_code,
                            "gerber_role": silk_role,
                            "mask_role": mask_role,
                            "component": ref_pad.designator,
                            "pin": ref_pad.pin_num,
                            "pad": pad_key,
                            "overlap_area_mm2": round(merged_op.area, 4),
                            "direct_overlap_area_mm2": round(direct_area, 4),
                            "pad_clearance_mm": pad_clearance_mm,
                        },
                        suggested_view={"component": ref_pad.designator, "preset": preset},
                    )
                )

            for op in unattributed:
                direct_area = op.intersection(mask_geom).area
                c = op.centroid
                findings.append(
                    Finding(
                        rule_id="gerber.silk_gto_defects",
                        severity="WARNING",
                        message=(
                            f"Real Gerber {silk_role} silkscreen overlaps {mask_role} solder mask opening at "
                            f"({c.x:.2f}, {c.y:.2f}) mm (overlap={op.area:.4f} mm²)"
                        ),
                        location_mm=(c.x, c.y),
                        bbox_mm=tuple(op.bounds),
                        metrics={
                            "code": overlap_code,
                            "gerber_role": silk_role,
                            "mask_role": mask_role,
                            "overlap_area_mm2": round(op.area, 4),
                            "direct_overlap_area_mm2": round(direct_area, 4),
                            "pad_clearance_mm": pad_clearance_mm,
                        },
                        suggested_view={"preset": preset},
                    )
                )

        # 2. Real GTO/GBO silkscreen ink protruding outside real GKO board outline (or board.board_outline fallback)
        if outline_poly is not None and allowed_region is not None:
            protruding = silk_geom.difference(allowed_region)
            prot_polys = [p for p in _extract_polygons(protruding) if p.area > 0.002]

            if prot_polys:
                cluster_halo = unary_union([p.buffer(0.3, quad_segs=4) for p in prot_polys])
                clusters = _extract_polygons(cluster_halo)
                for cl in clusters:
                    member_polys = [p for p in prot_polys if cl.intersects(p)]
                    if not member_polys:
                        continue
                    merged_prot = unary_union(member_polys)
                    c = merged_prot.centroid
                    max_prot = 0.0
                    for mp in member_polys:
                        for vx, vy in mp.exterior.coords:
                            d = outline_poly.distance(Point(vx, vy))
                            if d > max_prot:
                                max_prot = d
                    findings.append(
                        Finding(
                            rule_id="gerber.silk_gto_defects",
                            severity="WARNING",
                            message=(
                                f"Real Gerber {silk_role} silkscreen protrudes {max_prot:.3f} mm outside {outline_src} "
                                f"board outline at ({c.x:.2f}, {c.y:.2f}) mm (area={merged_prot.area:.4f} mm²)"
                            ),
                            location_mm=(c.x, c.y),
                            bbox_mm=tuple(merged_prot.bounds),
                            metrics={
                                "code": outline_code,
                                "gerber_role": silk_role,
                                "protruding_area_mm2": round(merged_prot.area, 4),
                                "max_protrusion_mm": round(max_prot, 4),
                                "outline_margin_mm": outline_margin_mm,
                                "outline_source": outline_src,
                            },
                            suggested_view={"preset": preset},
                        )
                    )

    return findings


@rule(
    id="gerber.duplicate_drill",
    category="gerber",
    tags=["universal", "gerber", "drill"],
    default_params={"overlap_threshold": 0.5, "tol_mm": 0.05},
    default_severity="ERROR",
    description="Detect overlapping or duplicate PTH Excellon drill files in the fabrication package.",
    measurement_basis="Pairwise coordinate matching (within tol_mm) of PTH Excellon drill hits across drill files; flags overlap ratio >= overlap_threshold.",
)
def rule_gerber_duplicate_drill(ctx: CheckContext) -> List[Finding]:
    if ctx.fab is None or not ctx.fab.drill_files:
        ctx.mark_skipped("No Excellon drill files in FabPack")
        return []

    overlap_threshold = float(ctx.param("overlap_threshold", 0.5))
    tol_mm = float(ctx.param("tol_mm", 0.05))
    raw_findings = detect_duplicate_drill_files(
        ctx.fab.drill_files, overlap_threshold=overlap_threshold, tol_mm=tol_mm
    )

    findings: List[Finding] = []
    for rf in raw_findings:
        metrics = {k: v for k, v in rf.items() if k not in ("severity", "message")}
        findings.append(
            Finding(
                rule_id="gerber.duplicate_drill",
                severity=str(rf.get("severity", "ERROR")).upper(),
                message=str(rf.get("message", "Duplicate or conflicting drill files detected.")),
                metrics=metrics,
            )
        )
    return findings


@rule(
    id="fab.bom_cpl_consistency",
    category="gerber",
    tags=["universal", "fab"],
    default_params={"max_cpl_drift_mm": 0.35},
    default_severity="ERROR",
    description="Verify BOM, CPL, and PCB component designators match cleanly and CPL centroids do not drift.",
    measurement_basis="Designator set diff across PCB (excluding DNP/Add-into-BOM=no), BOM, and CPL, plus Euclidean centroid drift between CPL XY and PCB component origin.",
)
def rule_fab_bom_cpl_consistency(ctx: CheckContext) -> List[Finding]:
    if ctx.fab is None or (not ctx.fab.bom and not ctx.fab.cpl):
        ctx.mark_skipped("No BOM/CPL files in FabPack")
        return []

    board = ctx.board
    fab_pack = ctx.fab
    max_drift = float(ctx.param("max_cpl_drift_mm", 0.35))
    findings: List[Finding] = []

    bom_excluded_set = {
        c.designator
        for c in board.components.values()
        if (not c.designator.upper().startswith(("TP", "FID", "MH")))
        and (not c.add_into_bom or c.dnp)
    }
    pcb_des = {
        c.designator
        for c in board.components.values()
        if not c.designator.upper().startswith(("TP", "FID", "MH"))
        and c.designator not in bom_excluded_set
    }

    if fab_pack.bom:
        bom_des = {d for entry in fab_pack.bom for d in entry.designators}
        missing_in_bom = sorted(pcb_des - bom_des)
        extra_in_bom = sorted(bom_des - set(board.components.keys()))
        if missing_in_bom or extra_in_bom:
            findings.append(
                Finding(
                    rule_id="fab.bom_cpl_consistency",
                    severity="ERROR",
                    message=(
                        f"BOM vs PCB designator mismatch: missing_in_bom={missing_in_bom[:8]}, "
                        f"extra_in_bom={extra_in_bom[:8]}"
                    ),
                    metrics={
                        "code": "BOM_PCB_MISMATCH",
                        "missing_in_bom": missing_in_bom[:20],
                        "extra_in_bom": extra_in_bom[:20],
                    },
                )
            )
        excluded_absent_from_bom = sorted(bom_excluded_set - bom_des)
        if excluded_absent_from_bom:
            findings.append(
                Finding(
                    rule_id="fab.bom_cpl_consistency",
                    severity="INFO",
                    message=(
                        f"{len(excluded_absent_from_bom)} PCB component(s) intentionally excluded from BOM "
                        f"(Add into BOM=no / DNP): {excluded_absent_from_bom[:12]}"
                    ),
                    metrics={
                        "code": "BOM_EXCLUDED_COMPONENTS",
                        "excluded_components": excluded_absent_from_bom[:50],
                        "excluded_count": len(excluded_absent_from_bom),
                    },
                )
            )

    if fab_pack.cpl:
        cpl_des = {e.designator for e in fab_pack.cpl}
        if fab_pack.bom:
            bom_des = {d for entry in fab_pack.bom for d in entry.designators}
            missing_in_cpl = sorted(bom_des - cpl_des)
            extra_in_cpl = sorted(cpl_des - bom_des)
            if missing_in_cpl or extra_in_cpl:
                findings.append(
                    Finding(
                        rule_id="fab.bom_cpl_consistency",
                        severity="ERROR",
                        message=(
                            f"BOM vs CPL designator mismatch: missing_in_cpl={missing_in_cpl[:8]}, "
                            f"extra_in_cpl={extra_in_cpl[:8]}"
                        ),
                        metrics={
                            "code": "BOM_CPL_MISMATCH",
                            "missing_in_cpl": missing_in_cpl[:20],
                            "extra_in_cpl": extra_in_cpl[:20],
                        },
                    )
                )

        for entry in fab_pack.cpl:
            comp = board.components.get(entry.designator)
            if comp is not None and entry.xy is not None:
                dist = math.dist((comp.x, comp.y), entry.xy)
                if dist > max_drift:
                    findings.append(
                        Finding(
                            rule_id="fab.bom_cpl_consistency",
                            severity="WARNING",
                            message=(
                                f"CPL coordinate for {entry.designator} drifts {dist:.2f} mm "
                                f"from PCB centroid (limit {max_drift:.2f} mm)"
                            ),
                            location_mm=(comp.x, comp.y),
                            bbox_mm=tuple(comp.bbox),
                            metrics={
                                "code": "CPL_COORDINATE_DRIFT",
                                "component": entry.designator,
                                "pcb_xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                                "cpl_xy_mm": [round(entry.mid_x, 3), round(entry.mid_y, 3)],
                                "drift_mm": round(dist, 3),
                                "max_cpl_drift_mm": max_drift,
                            },
                            suggested_view={"component": entry.designator},
                        )
                    )

    return findings
