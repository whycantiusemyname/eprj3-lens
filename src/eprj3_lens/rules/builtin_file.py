"""Universal file & source-integrity rules (``file.*``).

Every rule in this module is tagged with ``"universal"`` and enabled by default in
the ``universal`` profile.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from shapely.ops import unary_union

from ..models import BoardModel, FootprintDef, Pad
from ..spatial import fill_to_polygon, pad_to_polygon
from ._helpers import _effective_solder_expansion_mm, _is_checkable_solder_mask_pad
from .core import CheckContext, Finding, rule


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

