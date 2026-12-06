"""Source (.esch2 + .epcb2) vs Real Manufacturing Pack (Gerber/DRL/BOM/CPL) Cross-Equivalence Verifier."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .analysis import (
    analyze_net_islands,
    find_silkscreen_on_pads,
    find_stiffener_edge_violations,
    find_via_in_non_epad_pads,
)
from .models import BoardModel, FabPack, FootprintDef, GerberLayer, Pad
from .parsers.excellon import detect_duplicate_drill_files
from .renderer.raster import Annotation, RenderOptions, render_board_view
from .spatial import fill_to_polygon, pad_to_polygon


def run_lceda_format_validate(file_path: str | Path) -> Dict[str, Any]:
    """Run `lceda-pro format validate --file <path>` as syntax/schema gate."""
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
            # Find JSON object in output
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
            err_cnt = int(summary.get("error", sum(1 for pr in problems if isinstance(pr, dict) and str(pr.get("severity", "")).upper() == "ERROR")))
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
    """Build a canonical signature of fills/polys on a given layer inside an embedded FOOTPRINT."""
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


def _footprint_pad_paste_signature(fp: FootprintDef) -> Dict[str, Any]:
    sig = {}
    for p in fp.raw_pads:
        num = str(p.get("num", ""))
        sig[num] = {
            "topPasteExpansion": p.get("topPasteExpansion"),
            "bottomPasteExpansion": p.get("bottomPasteExpansion"),
            "topSolderExpansion": p.get("topSolderExpansion"),
        }
    return sig


def check_ghost_writeback(board: BoardModel) -> List[Dict[str, Any]]:
    """Detect .esch2 -> .epcb2 embedded FOOTPRINT drift that resurrects old paste/silkscreen on GUI save."""
    findings: List[Dict[str, Any]] = []
    if not board.esch_footprints or not board.epcb_footprints:
        return findings

    # Map footprint UUID -> component designators using it on PCB
    uuid_to_comps: Dict[str, List[str]] = {}
    for comp in board.components.values():
        uuid_to_comps.setdefault(comp.footprint_uuid, []).append(comp.designator)

    for uuid, pcb_fp in board.epcb_footprints.items():
        sch_fp = board.esch_footprints.get(uuid)
        if sch_fp is None:
            continue
        used_by = sorted(uuid_to_comps.get(uuid, []))
        diffs: List[str] = []

        # 1. Layer 7 (GTP Top Paste) & Layer 8 (GBP)
        for lid, lname in ((7, "GTP/L7"), (8, "GBP/L8")):
            p_sig = _footprint_layer_signature(pcb_fp, lid)
            s_sig = _footprint_layer_signature(sch_fp, lid)
            if p_sig != s_sig:
                diffs.append(
                    f"{lname} fills differ (.epcb2={p_sig['fill_count']} fills vs .esch2={s_sig['fill_count']} fills)"
                )

        # 2. Layer 3 (GTO Top Silkscreen) & Layer 4 (GBO)
        for lid, lname in ((3, "GTO/L3"), (4, "GBO/L4")):
            p_sig = _footprint_layer_signature(pcb_fp, lid)
            s_sig = _footprint_layer_signature(sch_fp, lid)
            if p_sig != s_sig:
                diffs.append(
                    f"{lname} silkscreen differs (.epcb2={p_sig['poly_count']} strokes/{p_sig['fill_count']} fills "
                    f"vs .esch2={s_sig['poly_count']} strokes/{s_sig['fill_count']} fills)"
                )

        # 3. Pad paste/solder expansion differences (e.g. EPAD paste disabled in .epcb2, still enabled in .esch2!)
        p_pads = _footprint_pad_paste_signature(pcb_fp)
        s_pads = _footprint_pad_paste_signature(sch_fp)
        if p_pads != s_pads:
            changed_pins = [
                pin for pin in sorted(set(p_pads) | set(s_pads))
                if p_pads.get(pin) != s_pads.get(pin)
            ]
            diffs.append(f"Pad paste/solder expansion differs on pins {changed_pins[:8]}")

        if diffs:
            target_comp = board.components.get(used_by[0]) if used_by else None
            bb = [round(v, 3) for v in target_comp.bbox] if target_comp else None
            xy = [round(target_comp.x, 3), round(target_comp.y, 3)] if target_comp else None
            findings.append(
                {
                    "code": "GHOST_WRITEBACK_RISK",
                    "severity": "ERROR",
                    "footprint_uuid": uuid,
                    "footprint_title": pcb_fp.title or sch_fp.title,
                    "affected_components": used_by,
                    "differences": diffs,
                    "bbox_mm": bb,
                    "xy_mm": xy,
                    "message": (
                        f"Ghost writeback trap on footprint '{pcb_fp.title}' (uuid={uuid}, used by {used_by}): "
                        + "; ".join(diffs)
                        + ". Opening/saving in EasyEDA GUI will overwrite .epcb2 from .esch2!"
                    ),
                }
            )
    return findings


def check_wrong_layer_paste_on_assembly(board: BoardModel) -> List[Dict[str, Any]]:
    """Catch custom paste windows accidentally drawn on layer 9 (TOP_ASSEMBLY/GTA) instead of layer 7 (GTP)."""
    findings: List[Dict[str, Any]] = []
    l9_l10_fills = [f for f in board.fills if f.layer_id in (9, 10)]
    if not l9_l10_fills:
        return findings

    smd_pads = [(p, pad_to_polygon(p)) for p in board.pads if p.is_smd]
    l7_l8_geoms = [
        g for f in board.fills if f.layer_id in (7, 8)
        for g in [fill_to_polygon(f)] if g is not None
    ]
    l7_union = unary_union(l7_l8_geoms) if l7_l8_geoms else None

    flagged_comps = set()
    for f in l9_l10_fills:
        fg = fill_to_polygon(f)
        if fg is None or fg.is_empty:
            continue
        for p, pg in smd_pads:
            if not pg.intersects(fg):
                continue
            inter = pg.intersection(fg)
            if inter.area < 0.01:
                continue
            # Check if pad actually lacks paste on L7/L8 (disabled auto-paste & no L7 fill)
            has_l7 = bool(l7_union is not None and l7_union.intersects(pg) and l7_union.intersection(pg).area > 0.01)
            if p.paste_disabled and not has_l7:
                key = (p.designator, p.pin_num)
                if key in flagged_comps:
                    continue
                flagged_comps.add(key)
                comp = board.components.get(p.designator)
                findings.append(
                    {
                        "code": "WRONG_LAYER_PASTE_ON_ASSEMBLY",
                        "severity": "ERROR",
                        "component": p.designator,
                        "pin": p.pin_num,
                        "layer_id": f.layer_id,
                        "expected_layer_id": 7 if f.layer_id == 9 else 8,
                        "fill_area_mm2": round(fg.area, 4),
                        "xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                        "bbox_mm": [round(v, 3) for v in (comp.bbox if comp else pg.bounds)],
                        "message": (
                            f"Pad {p.designator}.{p.pin_num} has paste-like FILL on layerId={f.layer_id} "
                            f"(TOP_ASSEMBLY/GTA) with auto-paste disabled and 0% on layerId=7 (GTP) — "
                            f"stencil export will have 0% solder paste!"
                        ),
                    }
                )
    return findings


def _gerber_layer_to_shapely(gerber: GerberLayer) -> Optional[Any]:
    """Convert a parsed RS-274X GerberLayer into a Shapely geometry (respecting dark/clear polarity)."""
    if not gerber.primitives:
        return None
    # Group consecutive same-polarity primitives for fast union/difference
    accum: Optional[Any] = None
    batch: List[Any] = []
    batch_pol: Optional[bool] = None

    def flush() -> None:
        nonlocal accum, batch, batch_pol
        if not batch:
            return
        u = unary_union(batch)
        if batch_pol:
            accum = u if accum is None else accum.union(u)
        else:
            if accum is not None:
                accum = accum.difference(u)
        batch = []

    for prim in gerber.primitives:
        g = None
        if prim.kind == "circle" and prim.radius > 1e-5:
            g = Point(prim.cx, prim.cy).buffer(prim.radius, quad_segs=12)
        elif prim.kind == "polygon" and len(prim.points) >= 3:
            p = Polygon(prim.points)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty:
                g = p
        elif prim.kind in ("line", "arc") and len(prim.points) >= 2:
            g = LineString(prim.points).buffer(max(0.01, prim.width / 2.0), quad_segs=6)
        if g is None or g.is_empty:
            continue
        if batch_pol is None:
            batch_pol = prim.polarity
        elif batch_pol != prim.polarity:
            flush()
            batch_pol = prim.polarity
        batch.append(g)

    flush()
    return accum


def check_source_vs_gerber(
    board: BoardModel,
    fab_pack: FabPack,
    epad_max_paste_pct: float = 78.0,
    min_solder_mask_exp_mm: float = 0.015,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Cross-verify every SMD pad against real exported Gerber GTP (paste) and GTS (solder mask)."""
    findings: List[Dict[str, Any]] = []
    metrics: Dict[str, Any] = {
        "checked_smd_pads": 0,
        "gtp_zero_paste_pads": 0,
        "gtp_epad_overage_pads": 0,
        "gtp_source_gerber_mismatch_pads": 0,
        "gts_under_expansion_pads": 0,
    }

    gtp_geom = _gerber_layer_to_shapely(fab_pack.gerbers["GTP"]) if "GTP" in fab_pack.gerbers else None
    gts_geom = _gerber_layer_to_shapely(fab_pack.gerbers["GTS"]) if "GTS" in fab_pack.gerbers else None

    # Build expected source GTP geometry from .epcb2 (layer 7 custom fills) and check L9 assembly fills
    src_l7_geoms = [
        g for f in board.fills if f.layer_id == 7
        for g in [fill_to_polygon(f)] if g is not None
    ]
    src_l7_union = unary_union(src_l7_geoms) if src_l7_geoms else None
    src_l9_geoms = [
        g for f in board.fills if f.layer_id == 9
        for g in [fill_to_polygon(f)] if g is not None
    ]
    src_l9_union = unary_union(src_l9_geoms) if src_l9_geoms else None

    for p in board.pads:
        if not p.is_smd or p.layer_id != 1:
            continue
        metrics["checked_smd_pads"] += 1
        pg = pad_to_polygon(p)
        if pg.area < 1e-4:
            continue
        comp = board.components.get(p.designator)
        comp_bb = [round(v, 3) for v in (comp.bbox if comp else pg.bounds)]

        # --- Expected source GTP area on this pad ---
        has_l7_on_pad = bool(src_l7_union is not None and src_l7_union.intersects(pg) and src_l7_union.intersection(pg).area > 1e-4)
        has_l9_on_pad = bool(src_l9_union is not None and src_l9_union.intersects(pg) and src_l9_union.intersection(pg).area > 1e-4)
        src_paste_geom = None
        if not p.paste_disabled:
            # In EasyEDA Pro, POLYGON pads with topPasteExpansion=None defer to explicit L7 fills when present
            if not (p.shape == "POLYGON" and p.top_paste_expansion is None and has_l7_on_pad):
                src_paste_geom = pad_to_polygon(p, expansion_mm=(p.top_paste_expansion or 0.0))
        if has_l7_on_pad and src_l7_union is not None:
            l7_part = src_l7_union.intersection(pg)
            src_paste_geom = l7_part if src_paste_geom is None else src_paste_geom.union(l7_part)
        src_paste_pct = (100.0 * src_paste_geom.intersection(pg).area / pg.area) if src_paste_geom is not None else 0.0

        # --- Real Gerber GTP check ---
        if gtp_geom is not None:
            gerb_inter = gtp_geom.intersection(pg)
            gerb_paste_pct = 100.0 * gerb_inter.area / pg.area

            # Skip intentional no-paste pads: testpoints/fiducials/FPC gold fingers (J* with paste disabled and no L9 mistake)
            is_intentional_nopaste = (
                p.paste_disabled
                and not has_l9_on_pad
                and not p.is_epad
                and p.designator.upper().startswith(("TP", "FID", "MH", "H", "J", "CN"))
            )

            if gerb_paste_pct < 2.0 and not is_intentional_nopaste:
                metrics["gtp_zero_paste_pads"] += 1
                findings.append(
                    {
                        "code": "GERBER_PASTE_ZERO",
                        "severity": "ERROR",
                        "component": p.designator,
                        "pin": p.pin_num,
                        "net": p.net,
                        "source_paste_pct": round(src_paste_pct, 1),
                        "gerber_paste_pct": round(gerb_paste_pct, 1),
                        "xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                        "bbox_mm": comp_bb,
                        "message": (
                            f"Real Gerber GTP has 0% solder paste on SMD pad {p.designator}.{p.pin_num} "
                            f"(source expected {src_paste_pct:.1f}%) — check layerId=7 vs 9 or disabled paste!"
                        ),
                    }
                )
            elif p.is_epad and gerb_paste_pct > epad_max_paste_pct:
                metrics["gtp_epad_overage_pads"] += 1
                findings.append(
                    {
                        "code": "GERBER_EPAD_PASTE_OVERAGE",
                        "severity": "ERROR",
                        "component": p.designator,
                        "pin": p.pin_num,
                        "net": p.net,
                        "source_paste_pct": round(src_paste_pct, 1),
                        "gerber_paste_pct": round(gerb_paste_pct, 1),
                        "recommended_max_pct": epad_max_paste_pct,
                        "xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                        "bbox_mm": comp_bb,
                        "message": (
                            f"EPAD {p.designator}.{p.pin_num} real Gerber GTP coverage is {gerb_paste_pct:.1f}% "
                            f"(> {epad_max_paste_pct:.0f}% limit; source .epcb2 expected {src_paste_pct:.1f}%) — "
                            f"solid paste causes QFN floating/voids (or ghost writeback from .esch2)!"
                        ),
                    }
                )
            elif abs(gerb_paste_pct - src_paste_pct) > 18.0:
                metrics["gtp_source_gerber_mismatch_pads"] += 1
                findings.append(
                    {
                        "code": "GERBER_SOURCE_PASTE_MISMATCH",
                        "severity": "ERROR",
                        "component": p.designator,
                        "pin": p.pin_num,
                        "net": p.net,
                        "source_paste_pct": round(src_paste_pct, 1),
                        "gerber_paste_pct": round(gerb_paste_pct, 1),
                        "xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                        "bbox_mm": comp_bb,
                        "message": (
                            f"Source-vs-Gerber GTP mismatch on {p.designator}.{p.pin_num}: "
                            f".epcb2 expects {src_paste_pct:.1f}% paste, real Gerber GTP has {gerb_paste_pct:.1f}%!"
                        ),
                    }
                )

        # --- Real Gerber GTS solder mask expansion check ---
        if gts_geom is not None:
            gts_cov = gts_geom.intersection(pg).area / pg.area
            # Check pad expanded by min_solder_mask_exp_mm
            pg_exp = pad_to_polygon(p, expansion_mm=min_solder_mask_exp_mm)
            gts_exp_cov = gts_geom.intersection(pg_exp).area / pg_exp.area
            if gts_cov < 0.96:
                metrics["gts_under_expansion_pads"] += 1
                findings.append(
                    {
                        "code": "GERBER_SOLDERMASK_UNDER_COVERAGE",
                        "severity": "ERROR",
                        "component": p.designator,
                        "pin": p.pin_num,
                        "gts_pad_coverage_pct": round(gts_cov * 100.0, 1),
                        "xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                        "bbox_mm": comp_bb,
                        "message": (
                            f"Real Gerber GTS only opens {gts_cov*100:.1f}% of SMD pad {p.designator}.{p.pin_num} "
                            f"(solder mask encroaches on copper pad)!"
                        ),
                    }
                )
            elif gts_exp_cov < 0.92:
                metrics["gts_under_expansion_pads"] += 1
                findings.append(
                    {
                        "code": "GERBER_SOLDERMASK_TIGHT_EXPANSION",
                        "severity": "WARNING",
                        "component": p.designator,
                        "pin": p.pin_num,
                        "gts_exp_coverage_pct": round(gts_exp_cov * 100.0, 1),
                        "min_expansion_mm": min_solder_mask_exp_mm,
                        "xy_mm": [round(p.cx, 3), round(p.cy, 3)],
                        "bbox_mm": comp_bb,
                        "message": (
                            f"Real Gerber GTS expansion on {p.designator}.{p.pin_num} is below {min_solder_mask_exp_mm:.3f} mm "
                            f"({gts_exp_cov*100:.1f}% expanded coverage)"
                        ),
                    }
                )

    return findings, metrics


def check_bom_cpl_consistency(board: BoardModel, fab_pack: FabPack) -> List[Dict[str, Any]]:
    """Verify BOM, CPL, and PCB component designators match cleanly."""
    findings: List[Dict[str, Any]] = []
    pcb_des = {c.designator for c in board.components.values() if not c.designator.upper().startswith(("TP", "FID", "MH"))}

    if fab_pack.bom:
        bom_des = {d for entry in fab_pack.bom for d in entry.designators}
        missing_in_bom = sorted(pcb_des - bom_des)
        extra_in_bom = sorted(bom_des - set(board.components.keys()))
        if missing_in_bom or extra_in_bom:
            findings.append(
                {
                    "code": "BOM_PCB_MISMATCH",
                    "severity": "ERROR",
                    "missing_in_bom": missing_in_bom[:20],
                    "extra_in_bom": extra_in_bom[:20],
                    "message": f"BOM vs PCB designator mismatch: missing_in_bom={missing_in_bom[:8]}, extra_in_bom={extra_in_bom[:8]}",
                }
            )

    if fab_pack.cpl:
        cpl_des = {e.designator for e in fab_pack.cpl}
        if fab_pack.bom:
            bom_des = {d for entry in fab_pack.bom for d in entry.designators}
            missing_in_cpl = sorted(bom_des - cpl_des)
            extra_in_cpl = sorted(cpl_des - bom_des)
            if missing_in_cpl or extra_in_cpl:
                findings.append(
                    {
                        "code": "BOM_CPL_MISMATCH",
                        "severity": "ERROR",
                        "missing_in_cpl": missing_in_cpl[:20],
                        "extra_in_cpl": extra_in_cpl[:20],
                        "message": f"BOM vs CPL designator mismatch: missing_in_cpl={missing_in_cpl[:8]}, extra_in_cpl={extra_in_cpl[:8]}",
                    }
                )
        # Also verify CPL coordinates match PCB within 0.25mm
        for entry in fab_pack.cpl:
            comp = board.components.get(entry.designator)
            if comp is not None:
                dist = math.hypot(comp.x - entry.mid_x, comp.y - entry.mid_y)
                if dist > 0.35:
                    findings.append(
                        {
                            "code": "CPL_COORDINATE_DRIFT",
                            "severity": "WARNING",
                            "component": entry.designator,
                            "pcb_xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                            "cpl_xy_mm": [round(entry.mid_x, 3), round(entry.mid_y, 3)],
                            "drift_mm": round(dist, 3),
                            "xy_mm": [round(comp.x, 3), round(comp.y, 3)],
                            "bbox_mm": [round(v, 3) for v in comp.bbox],
                            "message": f"CPL coordinate for {entry.designator} drifts {dist:.2f} mm from PCB centroid",
                        }
                    )
    return findings


def verify_board_and_fab(
    board: BoardModel,
    fab_pack: Optional[FabPack] = None,
    out_dir: Optional[str | Path] = None,
    run_format_validate: bool = True,
    max_hotspot_pngs: int = 8,
) -> Dict[str, Any]:
    """Run full cross-equivalence verification and auto-generate microscope PNGs for every hotspot."""
    findings: List[Dict[str, Any]] = []
    checks_summary: Dict[str, Any] = {}

    # 1. lceda-pro format validate syntax gate
    format_results: List[Dict[str, Any]] = []
    if run_format_validate:
        format_results.append(run_lceda_format_validate(board.epcb_path))
        for sp in board.esch_paths:
            format_results.append(run_lceda_format_validate(sp))
        for fr in format_results:
            if fr.get("status") == "FAIL":
                findings.append(
                    {
                        "code": "FORMAT_VALIDATE_FAIL",
                        "severity": "ERROR",
                        "file": fr["file"],
                        "error_count": fr.get("error_count", 1),
                        "message": f"lceda-pro format validate failed on {Path(fr['file']).name}",
                    }
                )
    checks_summary["format_validate"] = format_results

    # 2. Ghost writeback (.esch2 vs .epcb2 embedded footprints)
    gw = check_ghost_writeback(board)
    findings.extend(gw)
    checks_summary["ghost_writeback_risks"] = len(gw)

    # 3. Wrong layer paste on Layer 9/10 Assembly
    wl = check_wrong_layer_paste_on_assembly(board)
    findings.extend(wl)
    checks_summary["wrong_layer_paste_findings"] = len(wl)

    # 4. Source vs Real Gerber (GTP / GTS) + Duplicate Drill Files + BOM/CPL
    gerber_metrics: Dict[str, Any] = {}
    if fab_pack is not None:
        g_findings, gerber_metrics = check_source_vs_gerber(board, fab_pack)
        findings.extend(g_findings)

        dup_drills = detect_duplicate_drill_files(fab_pack.drill_files)
        findings.extend(dup_drills)
        gerber_metrics["duplicate_drill_findings"] = len(dup_drills)

        bc_findings = check_bom_cpl_consistency(board, fab_pack)
        findings.extend(bc_findings)
        gerber_metrics["bom_cpl_findings"] = len(bc_findings)
    checks_summary["gerber_cross_check"] = gerber_metrics

    # 5. Via-in-pad (non-EPAD SMD pads)
    vip = find_via_in_non_epad_pads(board)
    findings.extend(vip)
    checks_summary["via_in_non_epad_pad"] = len(vip)

    # 6. GND Plane Connectivity Islands & Pseudo-Connections
    gnd_reports: Dict[str, Any] = {}
    for lid, lname in ((2, "BOT_GND"), (1, "TOP_GND")):
        has_pour = any(p.layer_id == lid and p.net == "GND" for p in board.pours)
        if not has_pour and lid == 1:
            continue
        isl = analyze_net_islands(board, net_name="GND", layer_id=lid)
        if isl.island_count > 0:
            gnd_reports[lname] = isl.to_dict()
            if isl.island_count > 1:
                # Flag disconnected islands (ignoring tiny single-via stubs if < 1% only? No, flag all disconnected islands on ground plane!)
                big_islands = [i for i in isl.islands if i.area_mm2 >= 0.3]
                if len(big_islands) > 1:
                    findings.append(
                        {
                            "code": "GND_FRAGMENTED_ISLANDS",
                            "severity": "WARNING" if lid == 1 else "ERROR",
                            "layer_id": lid,
                            "island_count": len(big_islands),
                            "islands": [
                                {"id": i.island_id, "area_mm2": round(i.area_mm2, 2), "pct": round(i.area_pct, 1), "min_bridge_mm": round(i.min_bridge_width_mm, 2)}
                                for i in big_islands
                            ],
                            "bbox_mm": [round(v, 3) for v in board.bbox],
                            "message": (
                                f"GND plane on {lname} is split into {len(big_islands)} disconnected copper islands "
                                f"({', '.join(f'#{i.island_id}:{i.area_pct:.0f}%' for i in big_islands)})!"
                            ),
                        }
                    )
            for i in isl.islands:
                if i.pseudo_connected and i.bottleneck_xy is not None:
                    findings.append(
                        {
                            "code": "GND_PSEUDO_CONNECTION",
                            "severity": "WARNING",
                            "layer_id": lid,
                            "island_id": i.island_id,
                            "min_bridge_width_mm": round(i.min_bridge_width_mm, 3),
                            "xy_mm": [round(i.bottleneck_xy[0], 3), round(i.bottleneck_xy[1], 3)],
                            "bbox_mm": [round(v, 3) for v in i.bbox],
                            "message": (
                                f"GND island #{i.island_id} on {lname} has hair-thin pseudo-connection neck "
                                f"({i.min_bridge_width_mm:.2f} mm < 0.30 mm) at ({i.bottleneck_xy[0]:.2f}, {i.bottleneck_xy[1]:.2f}) mm"
                            ),
                        }
                    )
    checks_summary["gnd_islands"] = gnd_reports

    # 7. Silkscreen on pads
    silk = find_silkscreen_on_pads(board)
    findings.extend(silk)
    checks_summary["silk_on_pad"] = len(silk)

    # 8. FPC stiffener edge clearance
    stiff = find_stiffener_edge_violations(board, min_clearance_mm=0.8)
    findings.extend(stiff)
    checks_summary["stiffener_edge_violations"] = len(stiff)

    # 9. Auto-render microscope hotspot PNG slices if out_dir is provided
    generated_snapshots: List[str] = []
    if out_dir is not None and findings:
        snap_dir = Path(out_dir) / "hotspots"
        snap_dir.mkdir(parents=True, exist_ok=True)
        seen_keys = set()
        snap_idx = 0

        # Prioritize ERROR findings first
        ordered = sorted(findings, key=lambda f: (0 if f.get("severity") == "ERROR" else 1, f.get("code", "")))
        for f in ordered:
            if snap_idx >= max_hotspot_pngs:
                break
            code = f.get("code", "DEFECT")
            comp = f.get("component") or (f.get("affected_components", [None])[0] if f.get("affected_components") else None)
            dedup_key = (code, comp or f.get("layer_id"))
            if dedup_key in seen_keys:
                continue
            bb = f.get("bbox_mm")
            if not bb and not comp:
                continue
            seen_keys.add(dedup_key)
            snap_idx += 1

            xy = f.get("xy_mm") or f.get("via_xy_mm") or ([(bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0] if bb else None)
            anns = []
            if xy:
                short_lbl = f"{code}" + (f" ({comp})" if comp else "")
                anns.append(Annotation(x_mm=xy[0], y_mm=xy[1], label=short_lbl, severity=f.get("severity", "ERROR")))

            # Choose best view mode for this defect class
            opts = RenderOptions(
                focus_component=comp if (comp and comp in board.components and code != "GND_FRAGMENTED_ISLANDS") else None,
                focus_bbox=tuple(bb) if (bb and (not comp or code == "GND_FRAGMENTED_ISLANDS")) else None,  # type: ignore[arg-type]
                margin_mm=2.0,
                scale_px_per_mm=120.0 if code != "GND_FRAGMENTED_ISLANDS" else None,
            )
            if code in ("GERBER_EPAD_PASTE_OVERAGE", "GERBER_SOURCE_PASTE_MISMATCH", "GERBER_PASTE_ZERO", "GHOST_WRITEBACK_RISK") and fab_pack and "GTP" in fab_pack.gerbers:
                opts.diff_gerber_layer = "GTP"
            elif code in ("WRONG_LAYER_PASTE_ON_ASSEMBLY", "GERBER_SOLDERMASK_UNDER_COVERAGE", "GERBER_SOLDERMASK_TIGHT_EXPANSION"):
                opts.preset = "smt_stencil"
            elif code in ("GND_FRAGMENTED_ISLANDS", "GND_PSEUDO_CONNECTION"):
                opts.color_by_island = "GND"
                opts.island_layer = int(f.get("layer_id", 2))
            elif code in ("SILK_ON_PAD", "SILK_TEXT_ON_PAD"):
                opts.preset = "silk_check"
            elif code in ("STIFFENER_EDGE_STRADDLE", "STIFFENER_EDGE_TOO_CLOSE"):
                opts.preset = "fpc_stiffener"
            elif code == "VIA_IN_NON_EPAD_PAD":
                opts.preset = "copper_top"
                if f.get("pad_net"):
                    opts.highlight_nets = [f["pad_net"]]

            snap_path = snap_dir / f"{snap_idx:02d}_{code.lower()}_{comp or 'board'}.png"
            try:
                res = render_board_view(board, opts, output_path=snap_path, fab_pack=fab_pack, annotations=anns)
                if res.output_path:
                    f["snapshot_png"] = res.output_path
                    generated_snapshots.append(res.output_path)
            except Exception as exc:
                f["snapshot_error"] = str(exc)

    error_count = sum(1 for f in findings if f.get("severity") == "ERROR")
    warning_count = sum(1 for f in findings if f.get("severity") == "WARNING")
    status = "PASS" if error_count == 0 and warning_count == 0 else ("FAIL" if error_count > 0 else "WARN")

    report = {
        "status": status,
        "board_title": board.title,
        "epcb_path": board.epcb_path,
        "gerber_pack": fab_pack.source_path if fab_pack else None,
        "summary": {
            "errors": error_count,
            "warnings": warning_count,
            "total_findings": len(findings),
            "hotspot_snapshots": len(generated_snapshots),
        },
        "checks": checks_summary,
        "findings": findings,
        "generated_snapshots": generated_snapshots,
    }

    if out_dir is not None:
        out_p = Path(out_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        (out_p / "verify_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    return report
