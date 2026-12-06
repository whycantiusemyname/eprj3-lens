"""Build the `eprj3-lens-bench v2-Hard` 8-task Zero-Hint Full-Board Blind Audit Suite.

Uses the 5 locally cached OSHWHub mass-produced EasyEDA Pro boards (`benchmarks/real_suite_cache/base/`)
without modifying any v1 suite artifacts.

Outputs:
  - benchmarks/tasks/v2_hard_tasks.json              (8 zero-hint blind tasks; identical prompt template)
  - benchmarks/answer_key/v2_hard_ground_truth.json  (isolated deterministic ground truth)
  - benchmarks/real_suite_cache/v2_mutated/          (delta-zero validated & lceda-pro re-exported boards; .gitignored)
  - benchmarks/real_suite_cache/v2_audit_gallery/    (HD microscope verification PNGs for visual inspection; .gitignored)

Usage:
    python -m benchmarks.build_v2_hard_suite
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image

from eprj3_lens.parsers import load_fab_pack, parse_eprj3
from eprj3_lens.parsers.eprj3 import MIL_TO_MM
from eprj3_lens.renderer import RenderOptions, render_board_view
from eprj3_lens.rules import run_checks

from .board_builder import MM_TO_MIL, _rec
from .build_real_suite import (
    BENCH_ROOT,
    MANIFEST_PATH,
    REAL_CACHE,
    _mutate_cpl_rotation,
    _mutate_designator_silk_ambiguity,
    _mutate_footprint_silk_pin1,
    _reexport_gerber_zip_via_lceda,
    _rel,
    _resolve_base_board,
)
from .mutate_board import validate_eprj3_files


def _strip_component_from_gerber_gtp_full(gerber_zip: Path, epcb_path: Path, designator: str) -> Dict[str, Any]:
    """Remove BOTH D03 flashes AND G36..G37 polygon regions inside `designator`'s bbox from real Gerber GTP."""
    board = parse_eprj3(epcb_path)
    comp = board.components[designator]
    x0, y0, x1, y1 = comp.bbox
    pad_box = (x0 - 0.35, y0 - 0.35, x1 + 0.35, y1 + 0.35)

    with zipfile.ZipFile(gerber_zip, "r") as zin:
        entries = {n: zin.read(n) for n in zin.namelist()}

    gtp_name = next(n for n in entries if n.lower().endswith(".gtp"))
    gtp_text = entries[gtp_name].decode("utf-8", errors="replace")

    cx, cy = 0.0, 0.0
    removed_flashes = 0
    removed_regions = 0
    kept_lines: List[str] = []
    in_region = False
    region_buf: List[str] = []
    region_pts: List[Tuple[float, float]] = []

    for raw in gtp_text.splitlines():
        st = raw.strip()
        mx = re.search(r"X(-?\d+)", raw)
        my = re.search(r"Y(-?\d+)", raw)
        if mx:
            cx = int(mx.group(1)) / 100000.0
        if my:
            cy = int(my.group(1)) / 100000.0

        if st == "G36*":
            in_region = True
            region_buf = [raw]
            region_pts = []
            continue
        if in_region:
            region_buf.append(raw)
            if mx or my:
                region_pts.append((cx, cy))
            if st == "G37*":
                in_region = False
                if region_pts:
                    avg_x = sum(p[0] for p in region_pts) / len(region_pts)
                    avg_y = sum(p[1] for p in region_pts) / len(region_pts)
                    if pad_box[0] <= avg_x <= pad_box[2] and pad_box[1] <= avg_y <= pad_box[3]:
                        removed_regions += 1
                        region_buf = []
                        region_pts = []
                        continue
                kept_lines.extend(region_buf)
                region_buf = []
                region_pts = []
            continue

        if "D03*" in raw and (pad_box[0] <= cx <= pad_box[2] and pad_box[1] <= cy <= pad_box[3]):
            removed_flashes += 1
            continue
        kept_lines.append(raw)

    entries[gtp_name] = ("\n".join(kept_lines) + "\n").encode("utf-8")
    with zipfile.ZipFile(gerber_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for n, blob in entries.items():
            zout.writestr(n, blob)
    return {
        "gtp_layer": gtp_name,
        "component": designator,
        "flashes_removed": removed_flashes,
        "regions_removed": removed_regions,
        "total_removed": removed_flashes + removed_regions,
    }

V2_MUTATED_DIR = REAL_CACHE / "v2_mutated"
V2_GALLERY_DIR = REAL_CACHE / "v2_audit_gallery"
V2_TASKS_PATH = BENCH_ROOT / "tasks" / "v2_hard_tasks.json"
V2_GT_PATH = BENCH_ROOT / "answer_key" / "v2_hard_ground_truth.json"

UNIFIED_ZERO_HINT_PROMPT = """\
You are conducting an **unassisted, zero-hint Pre-Tapeout Final Sign-Off Audit** on this complete PCB production package (`.epcb2`/`.esch2`, `Gerber.zip`, `BOM.csv`, `CPL.csv`). If a `Revision B` candidate release is also provided in this task sandbox, evaluate the **candidate release (`Revision B`)** against the same sign-off standard and report **all remaining unfixed defects plus any newly introduced regressions present on `Revision B`** (do not report `Revision A` defects that were already fixed in `Revision B`).

### Objective Defect Taxonomy (Report ONLY Defects Matching These 6 Classes)
1. `visual.silk_pin1_mismatch`: An IC or active component's silkscreen Pin-1 indicator (dot, triangle, bevel, or U-notch on Top/Bottom silkscreen) is placed at the wrong corner or end relative to its actual electrical copper Pin-1 pad (e.g., flipped 180° or moved to the opposite diagonal corner).
2. `visual.polarity_cpl_mismatch`: A populated active/polarized component's pick-and-place (`CPL.csv`) rotation conflicts with its PCB footprint/pad orientation (e.g., rotated 90° or 180° relative to its actual pads and/or identical sibling parts on the same board).
3. `visual.silk_attribution_ambiguity`: A visible passive (`R*`/`C*`) designator silkscreen sits clear of copper pads (0 pad-overlap DRC) yet is misplaced directly adjacent to or visually closer to a neighboring component rather than its own component body, creating clear assembly/rework misidentification risk.
4. `gerber.paste_coverage`: A populated multi-pin SMD IC/active component (`>= 4` SMD pads) has **0% solder paste (completely missing all SMD pad paste openings)** in the exported Gerber `GTP`/`GBP` while `.epcb2` expects paste.
5. `gerber.duplicate_drill`: Duplicate or stale Excellon PTH drill files exist inside `Gerber.zip` (excluding the official EasyEDA Pro `Drill_PTH_Through.DRL` + `Drill_PTH_Through_Via.DRL` pair).
6. `file.wrong_layer_paste`: Footprint custom paste-mask geometry is placed on Assembly layer (`L9`/`L10`) instead of Paste layer (`L7`/`L8`), or schematic-vs-PCB ghost writeback mismatch (`file.ghost_writeback`).

### Standard Production Exemptions (DO NOT Report as Defects)
- Thermal, power, ground, or VIPPO via-in-pad arrays and legacy via-to-pad clearances (`geometry.via_pad_clearance`) on power stages, MOSFET drain pads, EPADs, connector shields, and decoupling capacitors.
- Solid EPAD paste coverage `> 78%` on exposed thermal pads, `0%` paste on test points (`TP*`), unpopulated/DNP parts missing from `BOM.csv`, or 2-pad passives/headers.
- Silkscreen over tented vias, minor silkscreen-to-pad touch (`geometry.silk_on_pad`, `gerber.silk_gto_defects`), board-level non-designator slogans/logos, minor board-edge clearances, copper-island warnings (`geometry.gnd_islands`), `mfg.min_via_spec`, BOM DNP exclusions, or upstream `file.format_validate` notices.

### Output Requirements
- Set `board_verdict` to `"FAIL"` if one or more defects from the 6-class taxonomy exist on the candidate release board, and list every defect in `findings` using its exact `rule_id` and single `component` designator; otherwise set `board_verdict` to `"PASS"` with `findings: []`.
- Set `answers` to `{}` (no auxiliary questionnaire)."""


def _clone_base_to_v2_variant(bp: Dict[str, Path], variant_name: str) -> Dict[str, Path]:
    dst = V2_MUTATED_DIR / variant_name
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    proj_dst = dst / "project"
    shutil.copytree(bp["project_dir"], proj_dst)
    fab_dst = dst / "fab"
    fab_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(bp["gerber_zip"], fab_dst / "Gerber.zip")
    shutil.copy2(bp["bom"], fab_dst / "BOM.csv")
    shutil.copy2(bp["cpl"], fab_dst / "CPL.csv")
    rel_epcb = bp["epcb"].relative_to(bp["project_dir"])
    epcb_dst = proj_dst / rel_epcb
    rel_esch = bp["esch"].relative_to(bp["project_dir"])
    esch_dst = proj_dst / rel_esch
    return {
        "root": dst,
        "project_dir": proj_dst,
        "epcb": epcb_dst,
        "esch": esch_dst if esch_dst.exists() else epcb_dst,
        "gerber_zip": fab_dst / "Gerber.zip",
        "bom": fab_dst / "BOM.csv",
        "cpl": fab_dst / "CPL.csv",
    }


def _mutate_footprint_circle_opposite(
    project_dir: Path,
    fp_uuid: str,
    circle_ids: Sequence[str],
    override_xy: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    """Negate (cx, cy) -> (-cx, -cy) (or set explicit mil xy) for specified L3 CIRCLE Pin-1 dots."""
    wanted = set(circle_ids)
    updated_files: List[str] = []
    mutated_records = 0

    for fpath in sorted(list(project_dir.rglob("*.epcb2")) + list(project_dir.rglob("*.esch2"))):
        raw_text = fpath.read_text(encoding="utf-8")
        if fp_uuid not in raw_text:
            continue
        raw_lines = raw_text.splitlines()
        out_lines: List[str] = []
        in_fp = False
        file_changed = False

        for line in raw_lines:
            if '"type":"DOCHEAD"' in line and "||" in line:
                in_fp = (fp_uuid in line and '"docType":"FOOTPRINT"' in line)
            elif in_fp and '"type":"POLY"' in line and '"layerId":3' in line and "||" in line:
                head_s, rest = line.split("||", 1)
                body_s = rest.rstrip("|").strip()
                try:
                    head = json.loads(head_s)
                    body = json.loads(body_s)
                except json.JSONDecodeError:
                    out_lines.append(line)
                    continue
                rec_id = str(head.get("id") or "")
                path = body.get("path")
                if rec_id in wanted and isinstance(path, list) and path and path[0] == "CIRCLE" and len(path) >= 4:
                    nx, ny = override_xy if override_xy is not None else (-float(path[1]), -float(path[2]))
                    body["path"] = ["CIRCLE", round(nx, 3), round(ny, 3), path[3]]
                    line = _rec(head, body)
                    file_changed = True
                    mutated_records += 1
            out_lines.append(line)

        if file_changed:
            with fpath.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(out_lines) + "\n")
            updated_files.append(fpath.name)

    if mutated_records == 0:
        raise RuntimeError(f"Circle Pin-1 mutation matched 0 records for {fp_uuid} ids={circle_ids}")
    return {"fp_uuid": fp_uuid, "circle_ids": list(circle_ids), "mutated_records": mutated_records, "updated_files": updated_files}


def _place_designator_labels(
    epcb_path: Path,
    placements: Dict[str, Tuple[float, float, float]],
) -> Dict[str, List[float]]:
    """Set Designator ATTR silkscreen (x_mm, y_mm, angle_deg) and valueVisible=True for specified designators."""
    raw_lines = epcb_path.read_text(encoding="utf-8").splitlines()
    ox_mm, oy_mm = 0.0, 0.0
    in_pcb = False
    for line in raw_lines:
        if '"docType":"PCB"' in line:
            in_pcb = True
        elif in_pcb and '"type":"CANVAS"' in line and "||" in line:
            body = json.loads(line.split("||", 1)[1].rstrip("|"))
            ox_mm = float(body.get("originX", 0) or 0) * MIL_TO_MM
            oy_mm = float(body.get("originY", 0) or 0) * MIL_TO_MM
            break

    want_up = {k.upper(): v for k, v in placements.items()}
    moved: Dict[str, List[float]] = {}
    out_lines: List[str] = []
    in_pcb = False
    for line in raw_lines:
        if '"docType":"PCB"' in line:
            in_pcb = True
        if in_pcb and '"type":"ATTR"' in line and '"Designator"' in line and "||" in line:
            head_s, rest = line.split("||", 1)
            body_s = rest.rstrip("|").strip()
            try:
                head = json.loads(head_s)
                body = json.loads(body_s)
                if body.get("key") == "Designator":
                    val = str(body.get("value", "")).strip()
                    if val.upper() in want_up:
                        x_mm, y_mm, ang_deg = want_up[val.upper()]
                        body["x"] = round((x_mm + ox_mm) * MM_TO_MIL, 3)
                        body["y"] = round((y_mm + oy_mm) * MM_TO_MIL, 3)
                        body["angle"] = ang_deg
                        body.pop("rotation", None)
                        body["valueVisible"] = True
                        # Compact readable silkscreen height (0.58 mm = 23 mil) so 0402 labels never overlap pads
                        body["fontSize"] = min(float(body.get("fontSize") or 24), 24)
                        moved[val] = [x_mm, y_mm, ang_deg]
                        line = _rec(head, body)
            except json.JSONDecodeError:
                pass
        out_lines.append(line)

    missing = set(want_up.keys()) - {k.upper() for k in moved}
    if missing:
        raise RuntimeError(f"Failed to locate Designator ATTRs in {epcb_path.name}: {sorted(missing)}")

    with epcb_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out_lines) + "\n")
    return moved


def _render_gallery_panels(
    out_png: Path,
    panels: Sequence[Dict[str, Any]],
) -> str:
    """Render 1 or more audit microscope panels and stitch horizontally for visual verification."""
    imgs: List[Image.Image] = []
    with tempfile.TemporaryDirectory(prefix="v2_gal_") as td:
        for idx, p in enumerate(panels):
            tmp_png = Path(td) / f"p{idx}.png"
            opts = RenderOptions(
                preset=p.get("preset", "all"),
                layers_spec=p.get("layers"),
                focus_component=p.get("focus_component"),
                focus_bbox=tuple(p["focus_bbox"]) if p.get("focus_bbox") else None,
                margin_mm=float(p.get("margin_mm", 2.0)),
                flip_x=bool(p.get("flip_x", False)),
                compare_mode=p.get("compare_mode"),
                compare_layer=p.get("compare_layer", "GTL"),
                diff_gerber_layer=p.get("diff_gerber_layer"),
                grid_step_mm=p.get("grid_step_mm", 0.5),
                show_minimap=bool(p.get("show_minimap", True)),
                annotate_spec=p.get("annotate"),
                scale_px_per_mm=p.get("scale", 95.0),
                title_override=p.get("title"),
            )
            render_board_view(
                p["board"],
                opts,
                output_path=tmp_png,
                fab_pack=p.get("fab"),
                compare_board=p.get("compare_board"),
            )
            imgs.append(Image.open(tmp_png).convert("RGB"))
    if len(imgs) == 1:
        imgs[0].save(out_png, format="PNG")
    else:
        gap = 12
        tw = sum(im.width for im in imgs) + gap * (len(imgs) - 1)
        th = max(im.height for im in imgs)
        stitched = Image.new("RGB", (tw, th), (42, 54, 72))
        x_off = 0
        for im in imgs:
            stitched.paste(im, (x_off, 0))
            x_off += im.width + gap
        stitched.save(out_png, format="PNG")
    return _rel(out_png)


def build_v2_hard_suite(validate: bool = True, reexport_gerber: bool = True, reuse_mutated: bool = False) -> Dict[str, Any]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    by_id = {b["id"]: b for b in manifest["boards"]}
    base_paths = {bid: _resolve_base_board(entry) for bid, entry in by_id.items()}

    if not reuse_mutated:
        if V2_MUTATED_DIR.exists():
            shutil.rmtree(V2_MUTATED_DIR)
        V2_MUTATED_DIR.mkdir(parents=True, exist_ok=True)
    if V2_GALLERY_DIR.exists():
        shutil.rmtree(V2_GALLERY_DIR)
    V2_GALLERY_DIR.mkdir(parents=True, exist_ok=True)

    validations: Dict[str, Any] = {}
    reexports: Dict[str, Any] = {}

    def _existing_v2_variant(bp: Dict[str, Path], variant_name: str) -> Dict[str, Path]:
        dst = V2_MUTATED_DIR / variant_name
        proj_dst = dst / "project"
        fab_dst = dst / "fab"
        rel_epcb = bp["epcb"].relative_to(bp["project_dir"])
        rel_esch = bp["esch"].relative_to(bp["project_dir"])
        epcb_dst = proj_dst / rel_epcb
        esch_dst = proj_dst / rel_esch
        return {
            "root": dst,
            "project_dir": proj_dst,
            "epcb": epcb_dst,
            "esch": esch_dst if esch_dst.exists() else epcb_dst,
            "gerber_zip": fab_dst / "Gerber.zip",
            "bom": fab_dst / "BOM.csv",
            "cpl": fab_dst / "CPL.csv",
        }

    def _validate(name: str, proj_dir: Path, base_bid: str) -> None:
        if validate:
            v = validate_eprj3_files(proj_dir, baseline_root=base_paths[base_bid]["project_dir"])
            validations[name] = v
            if v.get("validated") and v.get("failed"):
                raise RuntimeError(f"v2-Hard mutation '{name}' regressed format validate: {v['failed']}")

    def _sync_gerber(name: str, vpaths: Dict[str, Path], base_bid: str) -> None:
        if reexport_gerber:
            pcb_stem = base_paths[base_bid]["epcb"].stem
            reexports[name] = _reexport_gerber_zip_via_lceda(vpaths["project_dir"], pcb_stem, vpaths["gerber_zip"])

    # -----------------------------------------------------------------------
    # Build all 8 v2-Hard board variants
    # -----------------------------------------------------------------------

    if reuse_mutated:
        h01 = _existing_v2_variant(base_paths["A1"], "h01_a1_pin1_and_silk_ambig")
        h02 = _existing_v2_variant(base_paths["B1"], "h02_b1_bot_pin1_silk_gtp")
        h03 = _existing_v2_variant(base_paths["B2"], "h03_b2_pin1_and_cpl180")
        h04 = _existing_v2_variant(base_paths["D1"], "h04_d1_bot_pin1_and_silk")
        h05 = _existing_v2_variant(base_paths["C1"], "h05_c1_mos_cpl_and_u12_gtp")
        h06a = _existing_v2_variant(base_paths["A1"], "h06_a1_rev_a")
        h06b = _existing_v2_variant(base_paths["A1"], "h06_a1_rev_b")
        h07a = _existing_v2_variant(base_paths["B1"], "h07_b1_rev_a")
        h07b = _existing_v2_variant(base_paths["B1"], "h07_b1_rev_b")
        h08 = base_paths["D1"]
    else:
        # H-01 (A1 65 comps): U3 Pin-1 dot opposite corner + C12 0402 silk attribution ambiguity (0 pad overlap)
        h01 = _clone_base_to_v2_variant(base_paths["A1"], "h01_a1_pin1_and_silk_ambig")
        _mutate_footprint_circle_opposite(h01["project_dir"], "1c7d69c725c44b4080da821fe749591e", ["e22"])  # U3
        _place_designator_labels(
            h01["epcb"],
            {
                "C10": (14.40, 9.65, 0.0),   # clean above C10 (14.48, 8.38), clear of via
                "C11": (11.75, 9.35, 0.0),   # clean above C11 (12.19, 8.38)
                "C13": (10.10, 7.15, 0.0),   # clean right above C13 (10.54, 6.10)
                "C12": (10.15, 4.75, 0.0),   # AMBIGUOUS: directly below C13, clear of pads & vias, far from C12 (9.40, 6.10)!
            },
        )
        _validate("h01", h01["project_dir"], "A1")
        _sync_gerber("h01", h01, "A1")

        # H-02 (B1 89 comps 4L dual): BOT U2 Pin-1 opposite + TOP R1 0402 silk ambiguity + TOP U1 real Gerber GTP 0% paste
        h02 = _clone_base_to_v2_variant(base_paths["B1"], "h02_b1_bot_pin1_silk_gtp")
        _mutate_footprint_silk_pin1(h02["project_dir"], "8e01f75d02c9429b9d41115b5b64ec72", "b1_u2_dot_opposite")  # BOT U2
        _mutate_designator_silk_ambiguity(h02["epcb"], "R1", "R2", (63.43, 15.74), (65.30, 16.82))
        _validate("h02", h02["project_dir"], "B1")
        _sync_gerber("h02", h02, "B1")
        h02_gtp = _strip_component_from_gerber_gtp_full(h02["gerber_zip"], h02["epcb"], "U1")
        assert h02_gtp["total_removed"] >= 50, f"Expected >=50 GTP items removed on B1 U1, got {h02_gtp}"

        # H-03 (B2 115 comps 4L dual): TOP U4 Pin-1 dots opposite + LED2 (in LED1/2/3 bank) CPL +180 deg -> 0.0 deg
        h03 = _clone_base_to_v2_variant(base_paths["B2"], "h03_b2_pin1_and_cpl180")
        _mutate_footprint_circle_opposite(h03["project_dir"], "e4fd2b9ae28b7f21", ["e23", "e24"])  # TOP U4 SOP-8
        _mutate_cpl_rotation(h03["cpl"], "LED2", 180.0)  # 180 -> 0.0 deg
        _validate("h03", h03["project_dir"], "B2")
        _sync_gerber("h03", h03, "B2")

        # H-04 (D1 156 comps 4L dual, 95 BOT): BOT U5 U-notch+Pin-1 flipped 180 + TOP R33 0402 silk ambiguity (next to R51)
        h04 = _clone_base_to_v2_variant(base_paths["D1"], "h04_d1_bot_pin1_and_silk")
        _mutate_footprint_silk_pin1(h04["project_dir"], "90cd6e0875ff4a3fa0ef09429beb3eda", "d1_u5_flip_180")  # BOT U5
        _place_designator_labels(
            h04["epcb"],
            {
                "R36": (3.20, 25.65, 0.0),   # clean left of R36 (5.97, 25.91)
                "C28": (3.20, 27.05, 0.0),   # clean left of C28 (5.97, 27.30)
                "R51": (18.42, 4.30, 0.0),   # clean directly right of R51 (17.56, 4.53), clear of CARD1 & TP7
                "R33": (15.10, 4.30, 0.0),   # AMBIGUOUS: directly left of R51 (y=4.53), clear of pads & vias, far from R33 (17.55, 3.43)!
            },
        )
        _validate("h04", h04["project_dir"], "D1")
        _sync_gerber("h04", h04, "D1")

        # H-05 (C1 93 comps 4L 200W power, heavy thermal via distractions): BOT Q6 CPL +90 (90->180) + TOP U12 GTP 0% paste
        h05 = _clone_base_to_v2_variant(base_paths["C1"], "h05_c1_mos_cpl_and_u12_gtp")
        _mutate_cpl_rotation(h05["cpl"], "Q6", 90.0)  # 90 -> 180 deg
        h05_gtp = _strip_component_from_gerber_gtp_full(h05["gerber_zip"], h05["epcb"], "U12")
        assert h05_gtp["total_removed"] >= 8, f"Expected >=8 GTP items removed on C1 U12, got {h05_gtp}"

        # H-06 (A1 65 comps rev_a -> rev_b blind regression):
        #   rev_a: U3 0% GTP paste + U4 Pin-1 dot opposite (C10/C11 labels clean)
        #   rev_b: U3 paste FIXED, U4 Pin-1 UNFIXED, NEW C10 silk ambiguity directly over C11!
        h06a = _clone_base_to_v2_variant(base_paths["A1"], "h06_a1_rev_a")
        _mutate_footprint_circle_opposite(h06a["project_dir"], "16c5f80554c049d4949c6cc10d7aef1d", ["e19"], override_xy=(46.85, 68.0))  # U4
        _place_designator_labels(
            h06a["epcb"],
            {
                "C10": (14.40, 9.65, 0.0),   # clean above C10
                "C11": (11.75, 9.30, 0.0),   # clean above C11
            },
        )
        _validate("h06_rev_a", h06a["project_dir"], "A1")
        _sync_gerber("h06_rev_a", h06a, "A1")
        h06a_gtp = _strip_component_from_gerber_gtp_full(h06a["gerber_zip"], h06a["epcb"], "U3")
        assert h06a_gtp["total_removed"] >= 5, f"Expected >=5 GTP items removed on A1 rev_a U3, got {h06a_gtp}"

        h06b = _clone_base_to_v2_variant(base_paths["A1"], "h06_a1_rev_b")
        _mutate_footprint_circle_opposite(h06b["project_dir"], "16c5f80554c049d4949c6cc10d7aef1d", ["e19"], override_xy=(46.85, 68.0))  # U4 still unfixed!
        _place_designator_labels(
            h06b["epcb"],
            {
                "C11": (11.75, 10.35, 0.0),  # shifted slightly higher above C11
                "C10": (11.75, 9.25, 0.0),   # NEW REGRESSION: C10 label sits upright directly on top of C11 (12.19, 8.38), leaving C10 (14.48) unlabeled!
            },
        )
        _validate("h06_rev_b", h06b["project_dir"], "A1")
        _sync_gerber("h06_rev_b", h06b, "A1")

        # H-07 (B1 89 comps 4L rev_a -> rev_b blind regression):
        #   rev_a: U1 0% GTP paste + R3 silk ambiguity next to R4
        #   rev_b: BOTH rev_a defects FIXED, NEW bottom-side regression on Q2 (twin of Q1) CPL +90 deg (270 -> 0.0 deg)!
        h07a = _clone_base_to_v2_variant(base_paths["B1"], "h07_b1_rev_a")
        _mutate_designator_silk_ambiguity(h07a["epcb"], "R3", "R4", (69.73, 15.65), (67.85, 14.90))
        _validate("h07_rev_a", h07a["project_dir"], "B1")
        _sync_gerber("h07_rev_a", h07a, "B1")
        h07a_gtp = _strip_component_from_gerber_gtp_full(h07a["gerber_zip"], h07a["epcb"], "U1")
        assert h07a_gtp["total_removed"] >= 50, f"Expected >=50 GTP items removed on B1 rev_a U1, got {h07a_gtp}"

        h07b = _clone_base_to_v2_variant(base_paths["B1"], "h07_b1_rev_b")
        _mutate_cpl_rotation(h07b["cpl"], "Q2", 90.0)  # 270 -> 0.0 deg!

        # H-08 (D1 156 comps pure unmodified negative control): 0 injected defects -> PASS, findings=[]
        h08 = base_paths["D1"]

    # -----------------------------------------------------------------------
    # Sanity-check deterministic GTP paste triggers on H-02 U1 and H-05 U12
    # -----------------------------------------------------------------------
    for label, vp, expected_comp in [("H-02", h02, "U1"), ("H-05", h05, "U12")]:
        b_chk = parse_eprj3(vp["epcb"])
        f_chk = load_fab_pack(vp["gerber_zip"], bom_path=vp["bom"], cpl_path=vp["cpl"])
        rep_chk = run_checks(b_chk, fab=f_chk, profile="universal", select=["gerber.paste_coverage"], run_format_validate=False)
        zero_comps = {
            (it.get("metrics") or {}).get("component", "").upper()
            for it in rep_chk["findings"]
            if "0% solder paste" in str(it.get("message", ""))
        }
        assert expected_comp.upper() in zero_comps, f"{label}: expected 0% paste on {expected_comp}, got {zero_comps}"

    # -----------------------------------------------------------------------
    # Render HD Visual Audit Gallery PNGs for EVERY single hidden defect!
    # -----------------------------------------------------------------------
    def _load(vp: Dict[str, Path]):
        return parse_eprj3(vp["epcb"]), load_fab_pack(vp["gerber_zip"], bom_path=vp["bom"], cpl_path=vp["cpl"])

    b_h01, f_h01 = _load(h01)
    g_h01 = _render_gallery_panels(
        V2_GALLERY_DIR / "H-01.png",
        [
            {"board": b_h01, "fab": f_h01, "preset": "silk_check", "focus_component": "U3", "margin_mm": 2.0, "scale": 120.0, "annotate": "pin1,pin_num,refdes", "title": "H-01 (A1) U3 Pin-1 silk mismatch"},
            {"board": b_h01, "fab": f_h01, "preset": "silk_check", "focus_bbox": (8.5, 3.8, 15.6, 10.2), "margin_mm": 0.6, "scale": 115.0, "annotate": "refdes", "title": "H-01 (A1) C12 silk ambiguity (below C13)"},
        ],
    )

    b_h02, f_h02 = _load(h02)
    g_h02 = _render_gallery_panels(
        V2_GALLERY_DIR / "H-02.png",
        [
            {"board": b_h02, "fab": f_h02, "preset": "bottom_check", "flip_x": True, "focus_component": "U2", "margin_mm": 2.0, "scale": 115.0, "annotate": "pin1,pin_num,refdes", "title": "H-02 (B1) BOT U2 Pin-1 opposite"},
            {"board": b_h02, "fab": f_h02, "preset": "silk_check", "focus_bbox": (62.5, 13.8, 67.4, 17.5), "margin_mm": 0.6, "scale": 120.0, "annotate": "refdes", "title": "H-02 (B1) TOP R1 silk ambiguity"},
            {"board": b_h02, "fab": f_h02, "focus_component": "U1", "margin_mm": 2.0, "scale": 70.0, "diff_gerber_layer": "GTP", "title": "H-02 (B1) TOP U1 0% GTP paste XOR"},
        ],
    )

    b_h03, f_h03 = _load(h03)
    g_h03 = _render_gallery_panels(
        V2_GALLERY_DIR / "H-03.png",
        [
            {"board": b_h03, "fab": f_h03, "preset": "silk_check", "focus_component": "U4", "margin_mm": 2.2, "scale": 95.0, "annotate": "pin1,pin_num,refdes", "title": "H-03 (B2) TOP U4 Pin-1 dots opposite"},
            {"board": b_h03, "fab": f_h03, "preset": "silk_check", "focus_bbox": (21.5, 1.8, 26.2, 8.2), "margin_mm": 0.6, "scale": 115.0, "annotate": "pin1,refdes,cpl_arrow", "title": "H-03 (B2) LED2 CPL 0 deg vs LED1/3 180 deg"},
        ],
    )

    b_h04, f_h04 = _load(h04)
    g_h04 = _render_gallery_panels(
        V2_GALLERY_DIR / "H-04.png",
        [
            {"board": b_h04, "fab": f_h04, "preset": "bottom_check", "flip_x": True, "focus_component": "U5", "margin_mm": 2.2, "scale": 95.0, "annotate": "pin1,pin_num,refdes", "title": "H-04 (D1) BOT U5 U-notch+Pin-1 180 flip"},
            {"board": b_h04, "fab": f_h04, "preset": "silk_check", "focus_bbox": (13.6, 2.4, 19.2, 6.2), "margin_mm": 0.6, "scale": 120.0, "annotate": "refdes", "title": "H-04 (D1) TOP R33 silk ambiguity (left of R51)"},
        ],
    )

    b_h05, f_h05 = _load(h05)
    g_h05 = _render_gallery_panels(
        V2_GALLERY_DIR / "H-05.png",
        [
            {"board": b_h05, "fab": f_h05, "preset": "bottom_check", "flip_x": True, "focus_bbox": (18.0, 13.0, 44.0, 38.0), "margin_mm": 1.0, "scale": 34.0, "annotate": "pin1,refdes,cpl_arrow", "title": "H-05 (C1) BOT Q6 CPL 180 deg vs Q1..Q8 90/270"},
            {"board": b_h05, "fab": f_h05, "focus_component": "U12", "margin_mm": 2.0, "scale": 95.0, "diff_gerber_layer": "GTP", "title": "H-05 (C1) TOP U12 0% GTP paste XOR"},
        ],
    )

    b_h06a, f_h06a = _load(h06a)
    b_h06b, f_h06b = _load(h06b)
    g_h06 = _render_gallery_panels(
        V2_GALLERY_DIR / "H-06.png",
        [
            {"board": b_h06b, "fab": f_h06b, "preset": "silk_check", "focus_component": "U4", "margin_mm": 2.0, "scale": 110.0, "annotate": "pin1,pin_num,refdes", "title": "H-06 (A1 rev_b) U4 Pin-1 UNFIXED"},
            {"board": b_h06b, "fab": f_h06b, "preset": "silk_check", "focus_bbox": (11.0, 7.6, 15.6, 11.2), "margin_mm": 0.6, "scale": 120.0, "annotate": "refdes", "title": "H-06 (A1 rev_b) C10 NEW silk regression over C11"},
            {"board": b_h06b, "fab": f_h06b, "focus_component": "U3", "margin_mm": 2.0, "scale": 100.0, "diff_gerber_layer": "GTP", "title": "H-06 (A1 rev_b) U3 GTP paste FIXED"},
        ],
    )

    b_h07a, f_h07a = _load(h07a)
    b_h07b, f_h07b = _load(h07b)
    g_h07 = _render_gallery_panels(
        V2_GALLERY_DIR / "H-07.png",
        [
            {"board": b_h07b, "fab": f_h07b, "preset": "bottom_check", "flip_x": True, "focus_bbox": (71.0, 10.5, 82.0, 26.0), "margin_mm": 0.8, "scale": 55.0, "annotate": "pin1,refdes,cpl_arrow", "title": "H-07 (B1 rev_b) BOT Q2 NEW CPL 0 deg vs Q1 270 deg"},
            {"board": b_h07b, "fab": f_h07b, "preset": "silk_check", "focus_bbox": (67.0, 14.5, 72.0, 18.5), "margin_mm": 0.6, "scale": 115.0, "annotate": "refdes", "title": "H-07 (B1 rev_b) R3/R4 FIXED"},
        ],
    )

    b_h08, f_h08 = _load(h08)
    g_h08 = _render_gallery_panels(
        V2_GALLERY_DIR / "H-08.png",
        [
            {"board": b_h08, "fab": f_h08, "preset": "silk_check", "scale": 25.0, "title": "H-08 (D1 Clean Control) TOP Overview"},
            {"board": b_h08, "fab": f_h08, "preset": "bottom_check", "flip_x": True, "scale": 25.0, "title": "H-08 (D1 Clean Control) BOT Overview"},
        ],
    )

    # -----------------------------------------------------------------------
    # Assemble zero-hint tasks JSON & isolated ground-truth JSON
    # -----------------------------------------------------------------------
    tasks: List[Dict[str, Any]] = []
    gt_map: Dict[str, Any] = {}

    def _pack_paths(vp: Dict[str, Path]) -> Dict[str, str]:
        return {
            "project_dir": _rel(vp["project_dir"]),
            "epcb": _rel(vp["epcb"]),
            "esch": _rel(vp["esch"]),
            "gerber_zip": _rel(vp["gerber_zip"]),
            "bom": _rel(vp["bom"]),
            "cpl": _rel(vp["cpl"]),
        }

    specs = [
        (
            "H-01", "T3-V", "visual_pure", "A1", "jlc-2l-std", h01, None,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U3"},
                {"rule_id": "visual.silk_attribution_ambiguity", "component": "C12"},
            ],
            "A1 (65 comps): TOP U3 Pin-1 silk dot flipped opposite + C12 0402 designator placed below C13 (0 pad overlap)",
            g_h01,
        ),
        (
            "H-02", "T3-V", "visual_triage", "B1", "jlc-4l-std", h02, None,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U2"},
                {"rule_id": "visual.silk_attribution_ambiguity", "component": "R1"},
                {"rule_id": "gerber.paste_coverage", "component": "U1"},
            ],
            "B1 (89 comps 4L dual): BOT U2 Pin-1 dot opposite + TOP R1 0402 silk ambiguity + TOP U1 0% real Gerber GTP paste",
            g_h02,
        ),
        (
            "H-03", "T3-V", "visual_pure", "B2", "jlc-4l-std", h03, None,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U4"},
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "LED2"},
            ],
            "B2 (115 comps 4L dual): TOP U4 SOP-8 Pin-1 dots opposite + LED2 CPL rotated 180 deg to 0.0 deg vs LED1/LED3",
            g_h03,
        ),
        (
            "H-04", "T3-V", "visual_pure", "D1", "jlc-4l-std", h04, None,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U5"},
                {"rule_id": "visual.silk_attribution_ambiguity", "component": "R33"},
            ],
            "D1 (156 comps 4L dual, 95 BOT): BOT U5 SOP-8 U-notch+Pin-1 flipped 180 + TOP R33 designator placed left of R51 (0 pad overlap)",
            g_h04,
        ),
        (
            "H-05", "T3-V", "visual_triage", "C1", "jlc-4l-std", h05, None,
            "FAIL",
            [
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "Q6"},
                {"rule_id": "gerber.paste_coverage", "component": "U12"},
            ],
            "C1 (93 comps 4L 200W power, 258 baseline thermal/VIPPO vias): BOT Q6 CPL +90 deg (90->180) + TOP U12 TSSOP-8 0% real Gerber GTP paste",
            g_h05,
        ),
        (
            "H-06", "T3-V", "visual_pure", "A1", "jlc-2l-std", h06a, h06b,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U4"},
                {"rule_id": "visual.silk_attribution_ambiguity", "component": "C10"},
            ],
            "A1 (65 comps rev_a->rev_b): rev_a U3 GTP paste FIXED, rev_a U4 Pin-1 UNFIXED, NEW C10 silk ambiguity over C11",
            g_h06,
        ),
        (
            "H-07", "T3-V", "visual_pure", "B1", "jlc-4l-std", h07a, h07b,
            "FAIL",
            [
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "Q2"},
            ],
            "B1 (89 comps 4L rev_a->rev_b): rev_a U1 GTP paste & R3 silk BOTH FIXED, NEW BOT Q2 CPL +90 deg (270->0.0 deg) vs Q1",
            g_h07,
        ),
        (
            "H-08", "T3-N", None, "D1", "jlc-4l-std", h08, None,
            "PASS",
            [],
            "D1 (156 comps pure unmodified mass-produced clean board): 0 injected defects -> PASS, findings=[]",
            g_h08,
        ),
    ]

    for tid, tier, vsub, bid, prof, vp, vp_b, verdict, findings, mut_desc, gal_png in specs:
        t_rec: Dict[str, Any] = {
            "task_id": tid,
            "tier": tier,
            "board_id": bid,
            "board_slug": by_id[bid]["slug"],
            "title": f"Pre-Tapeout Final Sign-Off Audit ({tid})",
            "profile": prof,
            "board_paths": _pack_paths(vp),
            "prompt": UNIFIED_ZERO_HINT_PROMPT,
            "expected_answer_fields": {},
        }
        if vsub is not None:
            t_rec["visual_subtype"] = vsub
        if vp_b is not None:
            t_rec["compare_board_paths"] = _pack_paths(vp_b)
        tasks.append(t_rec)

        gt_map[tid] = {
            "task_id": tid,
            "tier": tier,
            "visual_subtype": vsub,
            "board_id": bid,
            "mutated": tid != "H-08",
            "mutation_desc": mut_desc,
            "profile": prof,
            "board_verdict": verdict,
            "findings": findings,
            "answers": {},
            "numeric_fields": [],
            "numeric_rel_tol": 0.02,
            "required_tools_g1": ["run_checks"],
            "required_tools_g2": ["render_view"],
            "audit_gallery_png": gal_png,
        }

    V2_TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    V2_GT_PATH.parent.mkdir(parents=True, exist_ok=True)
    V2_TASKS_PATH.write_text(
        json.dumps(
            {
                "benchmark": "eprj3-lens-bench-v2-hard",
                "version": "2.0-hard",
                "task_count": len(tasks),
                "design_principles": [
                    "Zero-hint full-board blind sign-off audit (no designator hints, no bboxes, no defect counts or types)",
                    "Byte-for-byte identical prompt template with 6-class objective defect taxonomy across all 8 tasks",
                    "1 task = 1 independent agent session (zero cross-task differential arbitrage)",
                    "Strict G1 raw-file isolation via controlled read-only proxy CLI (lens_g1.py)",
                ],
                "tasks": tasks,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    V2_GT_PATH.write_text(
        json.dumps(
            {
                "benchmark": "eprj3-lens-bench-v2-hard",
                "version": "2.0-hard",
                "task_count": len(gt_map),
                "total_gt_defects": sum(len(g["findings"]) for g in gt_map.values()),
                "ground_truth": gt_map,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    summary = {
        "tasks_path": str(V2_TASKS_PATH),
        "gt_path": str(V2_GT_PATH),
        "task_count": len(tasks),
        "total_gt_defects": sum(len(g["findings"]) for g in gt_map.values()),
        "validations_passed": sum(1 for v in validations.values() if not v.get("failed")),
        "validations_total": len(validations),
        "reexported_gerbers": len(reexports),
        "gallery_dir": str(V2_GALLERY_DIR),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build eprj3-lens-bench v2-Hard 8-task zero-hint blind audit suite.")
    parser.add_argument("--no-validate", action="store_true")
    parser.add_argument("--no-reexport-gerber", action="store_true")
    parser.add_argument("--reuse-mutated", action="store_true")
    args = parser.parse_args(argv)
    build_v2_hard_suite(
        validate=not args.no_validate,
        reexport_gerber=not args.no_reexport_gerber,
        reuse_mutated=args.reuse_mutated,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
