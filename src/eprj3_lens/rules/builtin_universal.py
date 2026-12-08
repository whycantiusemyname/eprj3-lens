"""Pure universal deterministic PCB/Gerber fact rules (zero board-specific or FPC assumptions).

Every rule in this module is tagged with ``"universal"`` and enabled by default in
the ``universal`` profile.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from shapely.geometry import LineString, Point, Polygon, box as sbox
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from ..analysis import analyze_net_3d_stitching, analyze_net_islands
from ..models import BBox, BoardModel, Component, FootprintDef, GerberLayer, Pad, TextItem
from ..parsers.excellon import detect_duplicate_drill_files
from ..spatial import (
    expand_bbox,
    fill_to_polygon,
    pad_to_polygon,
    text_approx_bbox,
    text_bbox_and_center,
    track_to_polygon,
)
from .core import CheckContext, Finding, rule


# ---------------------------------------------------------------------------
# Internal pure helpers
# ---------------------------------------------------------------------------

def _extract_polygons(geom: Any) -> List[Polygon]:
    if geom is None or geom.is_empty:
        return []
    gtype = geom.geom_type
    if gtype == "Polygon":
        return [geom]
    if gtype == "MultiPolygon":
        return list(geom.geoms)
    if gtype == "GeometryCollection":
        out: List[Polygon] = []
        for g in geom.geoms:
            out.extend(_extract_polygons(g))
        return out
    return []


def _run_lceda_format_validate(file_path: str | Path) -> Dict[str, Any]:
    """Run ``lceda-pro format validate --file <path>`` as a syntax/schema gate."""
    exe = shutil.which("lceda-pro")
    p = Path(file_path)
    if not exe:
        return {"file": str(p), "status": "SKIPPED", "reason": "lceda-pro CLI not found on PATH"}
    if not p.is_file():
        return {"file": str(p), "status": "ERROR", "reason": "File not found"}
    try:
        proc = subprocess.run(
            [exe, "format", "validate", "--file", str(p)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        raw = (proc.stdout or "").strip()
        parsed = None
        if raw:
            start = raw.find("{")
            if start >= 0:
                try:
                    parsed = json.loads(raw[start:])
                except Exception:
                    parsed = None
        if isinstance(parsed, dict):
            val = parsed.get("value") if isinstance(parsed.get("value"), dict) else parsed
            ok = bool(val.get("ok", False))
            summary = val.get("summary", {}) if isinstance(val.get("summary"), dict) else {}
            problems = val.get("problems", [])
            err_cnt = int(
                summary.get(
                    "error",
                    sum(
                        1
                        for pr in problems
                        if isinstance(pr, dict) and str(pr.get("severity", "")).upper() == "ERROR"
                    ),
                )
            )
            return {
                "file": str(p),
                "status": "PASS" if (ok and err_cnt == 0) else "FAIL",
                "ok": ok,
                "error_count": err_cnt,
                "warning_count": int(summary.get("warning", 0)),
                "problem_count": len(problems),
                "problems_sample": problems[:10],
            }
        return {
            "file": str(p),
            "status": "PASS" if proc.returncode == 0 else "FAIL",
            "returncode": proc.returncode,
            "raw_excerpt": raw[:300],
        }
    except Exception as exc:
        return {"file": str(p), "status": "ERROR", "reason": str(exc)}


def _footprint_layer_signature(fp: FootprintDef, layer_id: int) -> Dict[str, Any]:
    fills = [f for f in fp.raw_fills if int(f.get("layerId", -1)) == layer_id]
    polys = [p for p in fp.raw_polys if int(p.get("layerId", -1)) == layer_id]
    fill_paths = sorted(json.dumps(f.get("path", []), sort_keys=True) for f in fills)
    poly_paths = sorted(json.dumps(p.get("path", []), sort_keys=True) for p in polys)
    return {
        "fill_count": len(fills),
        "poly_count": len(polys),
        "fill_paths": fill_paths,
        "poly_paths": poly_paths,
    }


def _footprint_pad_expansion_signature(fp: FootprintDef) -> Dict[str, Any]:
    sig: Dict[str, Any] = {}
    for p in fp.raw_pads:
        num = str(p.get("num", ""))
        sig[num] = {
            "topPasteExpansion": p.get("topPasteExpansion"),
            "bottomPasteExpansion": p.get("bottomPasteExpansion"),
            "topSolderExpansion": p.get("topSolderExpansion"),
            "bottomSolderExpansion": p.get("bottomSolderExpansion"),
        }
    return sig


def _effective_solder_expansion_mm(board: BoardModel, pad: Pad, side: int) -> float:
    """Resolve effective solder mask expansion for a pad on side 1 (TOP) or 2 (BOT)."""
    if side == 1:
        if pad.top_solder_expansion is not None:
            return pad.top_solder_expansion
        if board.design_rules.solder_pad_top_expan_mm is not None:
            return board.design_rules.solder_pad_top_expan_mm
    else:
        if pad.bot_solder_expansion is not None:
            return pad.bot_solder_expansion
        if board.design_rules.solder_pad_bot_expan_mm is not None:
            return board.design_rules.solder_pad_bot_expan_mm
    return 0.0508


def _extract_board_outline_polygon(ctx: CheckContext) -> Tuple[Optional[Any], str]:
    """Build board interior polygon from real Gerber GKO first, falling back to board.board_outline."""
    gko = ctx.fab_layer("GKO")
    if gko is not None and gko.primitives:
        polys: List[Polygon] = []
        lines: List[LineString] = []
        for prim in gko.primitives:
            if not prim.polarity:
                continue
            if prim.kind == "polygon" and len(prim.points) >= 3:
                p = Polygon(prim.points)
                if not p.is_valid:
                    p = p.buffer(0)
                if not p.is_empty and p.area > 0.5:
                    polys.append(p)
            elif prim.kind in ("line", "arc") and len(prim.points) >= 2:
                pts = list(prim.points)
                # Direct closed ring check
                if len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 0.05:
                    p = Polygon(pts)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if not p.is_empty and p.area > 0.5:
                        polys.append(p)
                        continue
                # Split into 2-point segments so polygonize handles shared endpoints cleanly
                for i in range(len(pts) - 1):
                    if math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) > 1e-6:
                        lines.append(LineString([pts[i], pts[i + 1]]))

        if lines:
            # Snap coordinates slightly (0.001mm grid) to close tiny RS-274X rounding gaps
            snapped_lines = [
                LineString([(round(x, 3), round(y, 3)) for x, y in ls.coords])
                for ls in lines
            ]
            merged_lines = unary_union(snapped_lines)
            for p in polygonize(merged_lines):
                if not p.is_valid:
                    p = p.buffer(0)
                if not p.is_empty and p.area > 0.5:
                    polys.append(p)

        if polys:
            u = unary_union(polys)
            if not u.is_empty:
                return u, "GKO"

    # Fallback: BoardModel.board_outline (layer 11)
    if ctx.board.board_outline:
        b_polys: List[Polygon] = []
        b_lines: List[LineString] = []
        for ring in ctx.board.board_outline:
            if len(ring) >= 3:
                if math.hypot(ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]) <= 0.05 or len(ring) >= 3:
                    p = Polygon(ring)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if not p.is_empty and p.area > 0.5:
                        b_polys.append(p)
                        continue
            if len(ring) >= 2:
                for i in range(len(ring) - 1):
                    b_lines.append(LineString([ring[i], ring[i + 1]]))
        if b_lines:
            for p in polygonize(unary_union(b_lines)):
                if not p.is_valid:
                    p = p.buffer(0)
                if not p.is_empty and p.area > 0.5:
                    b_polys.append(p)
        if b_polys:
            u = unary_union(b_polys)
            if not u.is_empty:
                return u, "board_outline"

    return None, "none"


def _is_checkable_solder_mask_pad(pad: Pad, side: int) -> bool:
    """Return True if a pad should have a solder mask opening on side 1 (TOP) or 2 (BOT)."""
    if pad.layer_id == side:
        return True
    if pad.layer_id == 12:
        # Plated through-hole pad (skip pure non-plated mounting holes with no copper pad)
        if not pad.plated:
            return False
        if pad.hole_diameter > 0.0 and pad.hole_diameter >= min(pad.width, pad.height) - 1e-3:
            return False
        return True
    return False


# ---------------------------------------------------------------------------
# 1. File / Source Integrity Rules
# ---------------------------------------------------------------------------

@rule(
    id="file.format_validate",
    category="file",
    tags=["universal", "file"],
    default_severity="ERROR",
    description="Run `lceda-pro format validate` syntax/schema check on .epcb2 and .esch2 files.",
    measurement_basis="Runs external lceda-pro CLI JSON-stream schema validation against .epcb2 and sibling .esch2 files.",
)
def rule_format_validate(ctx: CheckContext) -> List[Finding]:
    if not ctx.run_format_validate:
        ctx.mark_skipped("Skipped via --no-format-validate (external lceda-pro format validate disabled)")
        return []

    exe = shutil.which("lceda-pro")
    if not exe:
        ctx.mark_skipped("lceda-pro CLI not found on PATH")
        return []

    files: List[str] = []
    if ctx.board.epcb_path:
        files.append(ctx.board.epcb_path)
    files.extend(ctx.board.esch_paths)

    if not files:
        ctx.mark_skipped("No .epcb2/.esch2 files recorded on BoardModel")
        return []

    findings: List[Finding] = []
    for fpath in files:
        res = _run_lceda_format_validate(fpath)
        if res.get("status") == "FAIL":
            findings.append(
                Finding(
                    rule_id="file.format_validate",
                    severity="ERROR",
                    message=f"lceda-pro format validate failed on {Path(fpath).name}",
                    metrics={
                        "code": "FORMAT_VALIDATE_FAIL",
                        "file": str(fpath),
                        "error_count": res.get("error_count", 1),
                        "warning_count": res.get("warning_count", 0),
                        "problems_sample": res.get("problems_sample", []),
                    },
                )
            )
    return findings


@rule(
    id="file.ghost_writeback",
    category="file",
    tags=["universal", "file"],
    default_severity="ERROR",
    description="Compare .esch2 vs .epcb2 embedded FOOTPRINTs sharing UUID (paste, silkscreen, pad expansions).",
    measurement_basis="Exact structural diff of embedded FOOTPRINT records sharing a UUID between .epcb2 and .esch2 (L3/L4 silk, L7/L8 paste, pad expansions).",
)
def rule_ghost_writeback(ctx: CheckContext) -> List[Finding]:
    board = ctx.board
    if not board.esch_footprints or not board.epcb_footprints:
        return []

    uuid_to_comps: Dict[str, List[str]] = {}
    for comp in board.components.values():
        uuid_to_comps.setdefault(comp.footprint_uuid, []).append(comp.designator)

    findings: List[Finding] = []
    for uuid, pcb_fp in board.epcb_footprints.items():
        sch_fp = board.esch_footprints.get(uuid)
        if sch_fp is None:
            continue
        used_by = sorted(uuid_to_comps.get(uuid, []))
        diffs: List[str] = []

        # 1. Layer 7 (GTP) & Layer 8 (GBP) paste
        for lid, lname in ((7, "GTP/L7"), (8, "GBP/L8")):
            p_sig = _footprint_layer_signature(pcb_fp, lid)
            s_sig = _footprint_layer_signature(sch_fp, lid)
            if p_sig != s_sig:
                diffs.append(
                    f"{lname} fills differ (.epcb2={p_sig['fill_count']} fills vs .esch2={s_sig['fill_count']} fills)"
                )

        # 2. Layer 3 (GTO) & Layer 4 (GBO) silkscreen
        for lid, lname in ((3, "GTO/L3"), (4, "GBO/L4")):
            p_sig = _footprint_layer_signature(pcb_fp, lid)
            s_sig = _footprint_layer_signature(sch_fp, lid)
            if p_sig != s_sig:
                diffs.append(
                    f"{lname} silkscreen differs (.epcb2={p_sig['poly_count']} strokes/{p_sig['fill_count']} fills "
                    f"vs .esch2={s_sig['poly_count']} strokes/{s_sig['fill_count']} fills)"
                )

        # 3. Pad paste/solder expansion differences
        p_pads = _footprint_pad_expansion_signature(pcb_fp)
        s_pads = _footprint_pad_expansion_signature(sch_fp)
        if p_pads != s_pads:
            changed_pins = [
                pin
                for pin in sorted(set(p_pads) | set(s_pads))
                if p_pads.get(pin) != s_pads.get(pin)
            ]
            diffs.append(f"Pad paste/solder expansion differs on pins {changed_pins[:8]}")

        if diffs:
            target_comp = board.components.get(used_by[0]) if used_by else None
            bb = tuple(target_comp.bbox) if target_comp else None
            loc = (target_comp.x, target_comp.y) if target_comp else None
            findings.append(
                Finding(
                    rule_id="file.ghost_writeback",
                    severity="ERROR",
                    message=(
                        f"Ghost writeback trap on footprint '{pcb_fp.title or sch_fp.title}' "
                        f"(uuid={uuid}, used by {used_by}): "
                        + "; ".join(diffs)
                        + ". Opening/saving in EasyEDA GUI will overwrite .epcb2 from .esch2!"
                    ),
                    location_mm=loc,
                    bbox_mm=bb,
                    metrics={
                        "code": "GHOST_WRITEBACK_RISK",
                        "footprint_uuid": uuid,
                        "footprint_title": pcb_fp.title or sch_fp.title,
                        "affected_components": used_by,
                        "differences": diffs,
                    },
                    suggested_view={
                        "component": used_by[0] if used_by else None,
                        "diff_gerber_layer": "GTP",
                    }
                    if used_by
                    else None,
                )
            )
    return findings


@rule(
    id="file.wrong_layer_paste",
    category="file",
    tags=["universal", "file", "paste"],
    default_severity="ERROR",
    description="Detect FILL polygons on layerId=9/10 (GTA/GBA) overlapping paste-disabled SMD pads with 0% L7/L8 paste.",
    measurement_basis="Shapely intersection area (> 0.01 mm^2) between L9/L10 assembly FILLs and paste-disabled SMD pads with <= 0.01 mm^2 L7/L8 paste overlap.",
)
def rule_wrong_layer_paste(ctx: CheckContext) -> List[Finding]:
    board = ctx.board
    asm_fills = [f for f in board.fills if f.layer_id in (9, 10)]
    if not asm_fills:
        return []

    smd_pads_by_side: Dict[int, List[Tuple[Pad, Polygon]]] = {1: [], 2: []}
    for p in board.pads:
        if p.is_smd and p.layer_id in (1, 2):
            smd_pads_by_side[p.layer_id].append((p, pad_to_polygon(p)))

    paste_union_by_side: Dict[int, Optional[Any]] = {}
    for side, paste_lid in ((1, 7), (2, 8)):
        geoms = [
            g
            for f in board.fills
            if f.layer_id == paste_lid
            for g in [fill_to_polygon(f)]
            if g is not None
        ]
        paste_union_by_side[side] = unary_union(geoms) if geoms else None

    findings: List[Finding] = []
    flagged = set()
    for f in asm_fills:
        side = 1 if f.layer_id == 9 else 2
        expected_paste_lid = 7 if side == 1 else 8
        fg = fill_to_polygon(f)
        if fg is None or fg.is_empty:
            continue
        paste_union = paste_union_by_side[side]
        for p, pg in smd_pads_by_side[side]:
            if not pg.intersects(fg):
                continue
            inter = pg.intersection(fg)
            if inter.area < 0.01:
                continue
            has_paste_fill = bool(
                paste_union is not None
                and paste_union.intersects(pg)
                and paste_union.intersection(pg).area > 0.01
            )
            if p.paste_disabled and not has_paste_fill:
                key = (p.designator, p.pin_num, side)
                if key in flagged:
                    continue
                flagged.add(key)
                comp = board.components.get(p.designator)
                bb = tuple(comp.bbox) if comp else tuple(pg.bounds)
                layer_label = "TOP_ASSEMBLY/GTA" if f.layer_id == 9 else "BOT_ASSEMBLY/GBA"
                paste_label = "GTP" if expected_paste_lid == 7 else "GBP"
                findings.append(
                    Finding(
                        rule_id="file.wrong_layer_paste",
                        severity="ERROR",
                        message=(
                            f"Pad {p.designator}.{p.pin_num} has paste-like FILL on layerId={f.layer_id} "
                            f"({layer_label}) with auto-paste disabled and 0% on layerId={expected_paste_lid} "
                            f"({paste_label}) — stencil export will have 0% solder paste!"
                        ),
                        location_mm=(p.cx, p.cy),
                        bbox_mm=bb,
                        metrics={
                            "code": "WRONG_LAYER_PASTE_ON_ASSEMBLY",
                            "component": p.designator,
                            "pin": p.pin_num,
                            "layer_id": f.layer_id,
                            "expected_layer_id": expected_paste_lid,
                            "fill_area_mm2": round(fg.area, 4),
                        },
                        suggested_view={"component": p.designator, "preset": "smt_stencil"},
                    )
                )
    return findings


@rule(
    id="file.rule_solder_mask_inheritance",
    category="file",
    tags=["universal", "file", "solder_mask"],
    default_params={"min_expansion_mm": 0.0},
    default_severity="ERROR",
    description="Detect pads inheriting 0 mm (or <= min_expansion_mm) solder mask expansion from .epcb2 RULE.SOLDER.",
    measurement_basis="Checks .epcb2 RULE.SOLDER padTopExpan/padBotExpan <= min_expansion_mm for pads without per-pad solder expansion overrides.",
)
def rule_solder_mask_inheritance(ctx: CheckContext) -> List[Finding]:
    board = ctx.board
    dr = board.design_rules
    min_exp = float(ctx.param("min_expansion_mm", 0.0))

    findings: List[Finding] = []
    side_specs = [
        ("TOP", 1, dr.solder_pad_top_expan_mm, lambda p: p.top_solder_expansion is None),
        ("BOT", 2, dr.solder_pad_bot_expan_mm, lambda p: p.bot_solder_expansion is None),
    ]

    for side_label, side_id, rule_exp, is_inheriting in side_specs:
        if rule_exp is None or rule_exp > min_exp + 1e-9:
            continue
        side_pads = [p for p in board.pads if _is_checkable_solder_mask_pad(p, side_id)]
        inheriting = [p for p in side_pads if is_inheriting(p)]
        if not inheriting:
            continue

        designators = sorted({p.designator for p in inheriting if p.designator})
        xs = [p.cx for p in inheriting]
        ys = [p.cy for p in inheriting]
        bb = (min(xs), min(ys), max(xs), max(ys))
        center = (sum(xs) / len(xs), sum(ys) / len(ys))
        sev = "ERROR" if rule_exp <= 1e-9 else "WARNING"
        sample_des = ", ".join(designators[:12]) + (
            f" (+{len(designators) - 12} more)" if len(designators) > 12 else ""
        )
        findings.append(
            Finding(
                rule_id="file.rule_solder_mask_inheritance",
                severity=sev,
                message=(
                    f".epcb2 RULE.SOLDER sets {side_label} pad solder mask expansion to {rule_exp:.4f} mm "
                    f"(<= {min_exp:.4f} mm); {len(inheriting)}/{len(side_pads)} {side_label} pads across "
                    f"{len(designators)} components ({sample_des}) inherit this expansion!"
                ),
                location_mm=center,
                bbox_mm=bb,
                metrics={
                    "code": "RULE_SOLDER_MASK_ZERO_INHERITANCE",
                    "side": side_label,
                    "rule_expansion_mm": round(rule_exp, 4),
                    "min_expansion_mm": round(min_exp, 4),
                    "affected_pad_count": len(inheriting),
                    "total_side_pad_count": len(side_pads),
                    "affected_designator_count": len(designators),
                    "affected_designators": designators,
                    "sample_pads": [f"{p.designator}.{p.pin_num}" for p in inheriting[:20]],
                },
                suggested_view={
                    "preset": "smt_stencil" if side_id == 1 else "copper_bot",
                    "full_board": True,
                },
            )
        )
    return findings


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
            if comp is not None:
                dist = math.hypot(comp.x - entry.mid_x, comp.y - entry.mid_y)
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
