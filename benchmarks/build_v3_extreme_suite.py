"""Build the `eprj3-lens-bench v3-Extreme` 14-Task Pure-Vision & 4L Physics Blind Audit Suite.

Uses the 5 locally cached OSHWHub mass-produced EasyEDA Pro boards strictly READ-ONLY
(defaulting to local `benchmarks/real_suite_cache/base`, with optional `EPRJ3_BASE_BOARDS_DIR`
or `--base-dir` override).

Outputs (all strictly inside this worktree/repo):
  - benchmarks/tasks/v3_extreme_tasks.json                  (14 zero-hint blind tasks; identical prompt)
  - benchmarks/answer_key/v3_extreme_ground_truth.json      (isolated deterministic ground truth)
  - benchmarks/real_suite_cache/v3_mutated/                 (delta-zero validated & re-exported boards; .gitignored)
  - benchmarks/real_suite_cache/v3_audit_gallery/           (HD microscope verification PNGs; .gitignored)
  - benchmarks/real_suite_cache/v3_build_manifest.json      (full validation, hygiene & physics audit log; .gitignored)

Usage:
    python -m benchmarks.build_v3_extreme_suite [--base-dir PATH] [--no-validate] [--no-reexport-gerber]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image
from shapely.geometry import Point, Polygon, box as sbox

from eprj3_lens.parsers import load_fab_pack, parse_eprj3
from eprj3_lens.parsers.eprj3 import MIL_TO_MM
from eprj3_lens.physics import (
    RailConfig,
    ReturnPathSpec,
    StackupConfig,
    analyze_return_path,
    auto_detect_signal_and_ref_layers,
    infer_rail_ports,
    solve_rail_ir_drop,
)
from eprj3_lens.renderer import RenderOptions, render_board_view
from eprj3_lens.rules import run_checks
from eprj3_lens.spatial import pad_to_polygon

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
)
from .build_v2_hard_suite import _mutate_footprint_circle_opposite
from .mutate_board import validate_eprj3_files

V3_MUTATED_DIR = REAL_CACHE / "v3_mutated"
V3_GALLERY_DIR = REAL_CACHE / "v3_audit_gallery"
V3_MANIFEST_PATH = REAL_CACHE / "v3_build_manifest.json"
V3_TASKS_PATH = BENCH_ROOT / "tasks" / "v3_extreme_tasks.json"
V3_GT_PATH = BENCH_ROOT / "answer_key" / "v3_extreme_ground_truth.json"

FALLBACK_READONLY_BASE_DIR = (
    Path(os.environ["EPRJ3_BASE_BOARDS_DIR"])
    if os.environ.get("EPRJ3_BASE_BOARDS_DIR")
    else (REAL_CACHE / "base")
)

# ---------------------------------------------------------------------------
# Unified Zero-Hint Sign-Off Prompt (100% byte-for-byte identical across all 14 tasks)
# ---------------------------------------------------------------------------

UNIFIED_V3_ZERO_HINT_PROMPT = """\
You are conducting an **unassisted, zero-hint Pre-Tapeout Final Sign-Off Audit** on this complete PCB production package (`.epcb2`/`.esch2`, exported manufacturing `Gerber.zip`, `BOM.csv`, and `CPL.csv`).
- Always verify **both** the EDA source design AND the **actual exported manufacturing Gerber layers (`GTO`/`GBO`/`GTS`/`GBS`/`GTP`/`GBP`/`G1`/`G2`)**, because manufacturing Gerbers may contain Gerber-only export defects or stale un-re-exported layers that do not appear in `.epcb2`.
- If a `Revision B` candidate release (`--rev b`) is also provided in this task, evaluate the **candidate release (`Revision B`)** against the same sign-off standard and report **all remaining unfixed defects (including source-only "ghost fixes" whose manufacturing Gerber still carries the stale Rev A defect) plus any newly introduced regressions present on `Revision B`** (do not report `Revision A` defects that were genuinely fixed in both `.epcb2` and `Gerber.zip` on `Revision B`).

### Objective Defect Taxonomy (Report ONLY Defects Matching These 7 Classes)
1. `visual.silk_pin1_mismatch`: A populated IC or active component's silkscreen Pin-1 indicator (dot, triangle, bevel, or U-notch on Top `GTO` or Bottom `GBO` silkscreen, in `.epcb2` and/or real exported Gerber) is placed at the wrong corner or end relative to its actual electrical copper Pin-1 pad (e.g., flipped 180° or moved to the opposite corner).
2. `visual.silk_attribution_ambiguity`: A visible passive (`R*`/`C*`) designator silkscreen (in `.epcb2` and/or real exported Gerber `GTO`/`GBO`) sits clear of copper pads (0 pad-overlap DRC) yet is misplaced directly adjacent to or visually closer to a neighboring component rather than its own component body, creating clear assembly/rework misidentification risk.
3. `visual.polarity_cpl_mismatch`: A populated active or polarized component's pick-and-place (`CPL.csv`) rotation conflicts with its PCB footprint/pad/polarity orientation (e.g., rotated 90° or 180° relative to its actual copper pads, Pin-1 mark, or cathode mark — even when the package is unique on the board with no same-footprint siblings).
4. `gerber.solder_mask_bridge`: A populated multi-pin IC (`U*`, excluding USB-C/FPC connectors) has a continuous merged solder-mask opening (`GTS`/`GBS` in exported Gerber) bridging across `>= 3` adjacent SMD pins (completely removing the solder-mask dam/web between adjacent pads), creating a severe reflow solder-bridging hazard.
5. `gerber.paste_coverage`: A populated multi-pin SMD IC/active component (`>= 4` SMD pads) has **0% solder paste (completely missing all SMD pad paste openings)** or severely misaligned paste (`< 40%` pad overlap) in the exported Gerber `GTP`/`GBP` while `.epcb2` expects paste.
6. `physics.return_path_split`: On a 4-layer board, a high-speed signal net (e.g., USB 3.0 SuperSpeed `*_SS_*` differential lane) crosses a major continuous split/slot (`>= 2.0 mm` wide) that completely severs its adjacent inner GND reference plane (`L15`/`L16`), producing a `BLOCKER` return-path discontinuity (`connected=false` or `detour_ratio >= 1.50x`). Report **one finding per severed plane split**, using any primary affected high-speed signal net name as `component`.
7. `physics.ir_drop_thermal`: On a 4-layer board, a main power distribution rail (e.g., `VBUS` at `1.5 A` / `5.0 V`, `1 oz` copper, default ports) contains a severe localized narrow-neck / serpentine copper choke bottleneck inside its power copper pour/bus causing a `BLOCKER` DC IR-drop (`max_ir_drop_mv >= 75.0 mV`) at the bottleneck. Localized via/pad current-density (`max_j`) `BLOCKER` alerts where `max_ir_drop_mv < 75.0 mV` are normal baseline behavior and must NOT be reported; report `physics.ir_drop_thermal` ONLY when `max_ir_drop_mv >= 75.0 mV` at the specified rail current. Use the affected power rail net name (e.g., `VBUS`) as `component`.

### Standard Production Exemptions (DO NOT Report as Defects)
- Thermal, power, ground, or VIPPO via-in-pad arrays and legacy via-to-pad clearances (`geometry.via_pad_clearance`) on power stages, MOSFET drain pads, EPADs, connector shields, and decoupling capacitors.
- Localized via/pad current-density (`max_j`) `BLOCKER` alerts in `physics ir-drop` when `max_ir_drop_mv < 75.0 mV`.
- Solid EPAD paste coverage `> 78%` on exposed thermal pads, `0%` paste on test points (`TP*`), unpopulated/DNP parts missing from `BOM.csv`, or 2-pad passives/headers.
- Connector (`USB*`/`USBC*`/`FPC*`/`CN*`) adjacent fine-pitch mask openings, silkscreen over tented vias, minor silkscreen-to-pad touch (`geometry.silk_on_pad`, `gerber.silk_gto_defects`), board-level non-designator slogans/logos, copper-island warnings (`geometry.gnd_islands`), `fab.bom_cpl_consistency` DNP notices, minor single-via return-path `WARN` crossings (`connected=true` and `detour_ratio < 1.50x`), or upstream `file.format_validate` notices.

### Output Requirements
- Set `board_verdict` to `"FAIL"` if one or more defects from the 7-class taxonomy exist on the candidate release board, and list every defect in `findings` using its exact `rule_id` and single `component` (designator or net name); otherwise set `board_verdict` to `"PASS"` with `findings: []`.
- Set `answers` to `{}` (no auxiliary questionnaire)."""


# ---------------------------------------------------------------------------
# Deterministic Helpers: Base Resolution, Jitter & Coordinate Hygiene
# ---------------------------------------------------------------------------

def _resolve_base_dir(cli_base_dir: Optional[Path] = None) -> Path:
    if cli_base_dir is not None:
        p = Path(cli_base_dir).resolve()
        if not p.is_dir():
            raise FileNotFoundError(f"--base-dir not found: {p}")
        return p
    local = REAL_CACHE / "base"
    if local.is_dir() and any(local.iterdir()):
        return local
    if FALLBACK_READONLY_BASE_DIR.is_dir():
        return FALLBACK_READONLY_BASE_DIR
    raise FileNotFoundError(
        f"Base OSHWHub boards not found in {local} or fallback {FALLBACK_READONLY_BASE_DIR}. Pass --base-dir."
    )


def _resolve_base_board_from(base_dir: Path, entry: Dict[str, Any]) -> Dict[str, Path]:
    slug = entry["slug"]
    bdir = base_dir / slug
    meta = json.loads((bdir / "export_baseline.json").read_text(encoding="utf-8"))
    target_pcb_name = meta["chosen_pcb"]["name"]
    target_board_name = str(entry.get("target_board_name") or "").strip()
    epcbs = sorted((bdir / "eprj3").rglob("*.epcb2"))
    chosen_epcb = next((p for p in epcbs if p.stem == target_pcb_name), epcbs[0])
    proj_dir = chosen_epcb.parent.parent if chosen_epcb.parent.name.lower() == "pcb" else chosen_epcb.parent
    eschs = sorted(proj_dir.rglob("*.esch2"))
    board_eschs = [p for p in eschs if target_board_name and target_board_name in p.parent.name]
    if board_eschs:
        chosen_esch = next((p for p in board_eschs if "MOD-1" in p.stem or p.stem.upper() == "P1"), board_eschs[0])
    else:
        chosen_esch = eschs[0] if eschs else chosen_epcb
    return {
        "base_dir": bdir,
        "project_dir": proj_dir,
        "epcb": chosen_epcb,
        "esch": chosen_esch,
        "gerber_zip": bdir / "fab" / "Gerber.zip",
        "bom": bdir / "fab" / "BOM.csv",
        "cpl": bdir / "fab" / "CPL.csv",
        "export_baseline": bdir / "export_baseline.json",
    }


def _jitter_3dec(val: float, tag: str, amp: float = 0.009) -> float:
    """Apply deterministic micro-jitter guaranteeing a natural non-zero 3rd decimal place (no .00 synthetic fingerprint)."""
    h = int(hashlib.sha256(tag.encode("utf-8")).hexdigest()[:8], 16)
    # Offset in [-amp, +amp]
    raw = ((h % 19) - 9) * (amp / 9.0)
    cand = round(val + raw, 3)
    # Guarantee 3rd decimal digit is never 0 (and last 2 digits not 00)
    milli = abs(int(round(cand * 1000))) % 10
    if milli == 0:
        step = 0.003 if (h & 1) else -0.003
        cand = round(cand + step, 3)
    assert abs(int(round(cand * 1000))) % 10 != 0, f"Jitter failed 3-dec invariant for {tag}: {cand}"
    return cand


def _jitter_delta_3dec(
    src_vals: Sequence[float],
    delta_nom: float,
    tag: str,
    amp: float = 0.009,
) -> float:
    """Deterministic micro-jitter for a translation delta guaranteeing BOTH the delta AND every
    resulting destination coordinate (`src + delta`) have non-zero 3rd decimal places.
    """
    base = _jitter_3dec(delta_nom, tag, amp=amp)
    for k in range(0, 12):
        for sign in (1, -1):
            cand = round(base + sign * k * 0.001, 3)
            if abs(int(round(cand * 1000))) % 10 == 0:
                continue
            if all(abs(int(round((s + cand) * 1000))) % 10 != 0 for s in src_vals):
                return cand
    raise AssertionError(f"Could not find natural 3-dec delta for {tag}: src={src_vals}, nom={delta_nom}")


def _assert_natural_3dec_coords(coords: Sequence[float], label: str) -> None:
    """Assert injected coordinates are natural 3-decimal-place values (no .00 / 2-decimal synthetic pattern)."""
    for v in coords:
        milli = abs(int(round(float(v) * 1000))) % 10
        if milli == 0:
            raise AssertionError(f"Synthetic 2-decimal coordinate detected in {label}: {v:.4f}")


def _clone_base_to_v3_variant(bp: Dict[str, Path], variant_name: str) -> Dict[str, Path]:
    dst = V3_MUTATED_DIR / variant_name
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


def _mm_to_gerber_int(mm: float) -> int:
    """Convert mm to RS-274X %FSLAX45Y45*% integer units (1e-5 mm)."""
    return int(round(mm * 100000.0))


def _gerber_read_zip(gerber_zip: Path) -> Dict[str, bytes]:
    with zipfile.ZipFile(gerber_zip, "r") as zin:
        return {n: zin.read(n) for n in zin.namelist()}


def _gerber_write_zip(gerber_zip: Path, entries: Dict[str, bytes]) -> None:
    with zipfile.ZipFile(gerber_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for n, blob in entries.items():
            zout.writestr(n, blob)


def _find_gerber_entry(entries: Dict[str, bytes], ext: str) -> str:
    ext_l = ext.lower()
    for n in sorted(entries.keys()):
        if n.lower().endswith(ext_l):
            return n
    raise KeyError(f"Gerber layer '{ext}' not found in archive: {sorted(entries.keys())}")


# ---------------------------------------------------------------------------
# Gerber-Only Surgical Mutators (.epcb2 & .esch2 remain 100% UNMODIFIED!)
# ---------------------------------------------------------------------------

def _gerber_translate_pin1_arcs(
    gerber_zip: Path,
    role_ext: str,
    src_centers_mm: Sequence[Tuple[float, float]],
    dx_mm: float,
    dy_mm: float,
    match_radius_mm: float = 0.25,
) -> Dict[str, Any]:
    """Translate RS-274X G02/G03 Pin-1 circle dot arc commands in Gerber GTO/GBO ONLY.

    In RS-274X, I/J arc offsets are relative to the start point, so shifting X/Y on both
    the leading D02 move and the G02/G03 D01 arc lines translates the circular dot cleanly
    with zero distortion!
    """
    _assert_natural_3dec_coords([dx_mm, dy_mm], f"pin1_shift_{role_ext}")
    entries = _gerber_read_zip(gerber_zip)
    layer_name = _find_gerber_entry(entries, role_ext)
    lines = entries[layer_name].decode("utf-8", errors="replace").splitlines()

    dx_i = _mm_to_gerber_int(dx_mm)
    dy_i = _mm_to_gerber_int(dy_mm)

    def _near_src(x_mm: float, y_mm: float) -> bool:
        return any(math.hypot(x_mm - sx, y_mm - sy) <= match_radius_mm for sx, sy in src_centers_mm)

    # First pass: track current (cx, cy) and identify every D02->(G02/G03 D01) arc line near src_centers
    cur_x = 0.0
    cur_y = 0.0
    prev_d02_idx: Optional[int] = None
    prev_d02_near = False
    target_line_idxs: set[int] = set()
    moved_arcs = 0

    for idx, ln in enumerate(lines):
        mx = re.search(r"X(-?\d+)", ln)
        my = re.search(r"Y(-?\d+)", ln)
        nx = int(mx.group(1)) / 100000.0 if mx else cur_x
        ny = int(my.group(1)) / 100000.0 if my else cur_y

        if "D02*" in ln:
            prev_d02_idx = idx
            prev_d02_near = _near_src(nx, ny)
        elif ("G02" in ln or "G03" in ln or "I" in ln or "J" in ln) and "D01*" in ln:
            if _near_src(nx, ny) and _near_src(cur_x, cur_y):
                target_line_idxs.add(idx)
                moved_arcs += 1
                if prev_d02_idx is not None and prev_d02_near:
                    target_line_idxs.add(prev_d02_idx)
        cur_x, cur_y = nx, ny

    if moved_arcs == 0:
        raise RuntimeError(
            f"Gerber Pin-1 arc translation matched 0 arcs in {layer_name} near {src_centers_mm}"
        )

    # Second pass: rewrite X/Y on target_line_idxs (always emitting explicit X and Y)
    out_lines: List[str] = []
    cur_xi = 0
    cur_yi = 0
    for idx, ln in enumerate(lines):
        mx = re.search(r"X(-?\d+)", ln)
        my = re.search(r"Y(-?\d+)", ln)
        raw_xi = int(mx.group(1)) if mx else cur_xi
        raw_yi = int(my.group(1)) if my else cur_yi
        if idx in target_line_idxs:
            new_xi = raw_xi + dx_i
            new_yi = raw_yi + dy_i
            nl = ln
            if mx:
                nl = re.sub(r"X-?\d+", f"X{new_xi}", nl, count=1)
            else:
                nl = re.sub(r"(Y-?\d+|I-?\d+|D0[12]\*)", f"X{new_xi}\\1", nl, count=1)
            if my:
                nl = re.sub(r"Y-?\d+", f"Y{new_yi}", nl, count=1)
            else:
                nl = re.sub(r"(I-?\d+|J-?\d+|D0[12]\*)", f"Y{new_yi}\\1", nl, count=1)
            out_lines.append(nl)
        else:
            out_lines.append(ln)
        cur_xi, cur_yi = raw_xi, raw_yi

    entries[layer_name] = ("\n".join(out_lines) + "\n").encode("utf-8")
    _gerber_write_zip(gerber_zip, entries)
    dst_centers = [(round(sx + dx_mm, 3), round(sy + dy_mm, 3)) for sx, sy in src_centers_mm]
    _assert_natural_3dec_coords(
        [c for pair in dst_centers for c in pair],
        f"pin1_dst_centers_{role_ext}",
    )
    return {
        "layer": layer_name,
        "moved_arcs": moved_arcs,
        "dx_mm": dx_mm,
        "dy_mm": dy_mm,
        "dst_centers_mm": dst_centers,
    }


def _gerber_translate_label_strokes(
    gerber_zip: Path,
    role_ext: str,
    src_bbox_mm: Tuple[float, float, float, float],
    dx_mm: float,
    dy_mm: float,
) -> Dict[str, Any]:
    """Translate an isolated passive designator's vector D02/D01 strokes inside Gerber GTO/GBO ONLY.

    Leaves `.epcb2` 100% unmodified (`slice` stays blind!).
    """
    _assert_natural_3dec_coords([dx_mm, dy_mm], f"label_shift_{role_ext}")
    bx0, by0, bx1, by1 = src_bbox_mm
    entries = _gerber_read_zip(gerber_zip)
    layer_name = _find_gerber_entry(entries, role_ext)
    lines = entries[layer_name].decode("utf-8", errors="replace").splitlines()

    dx_i = _mm_to_gerber_int(dx_mm)
    dy_i = _mm_to_gerber_int(dy_mm)

    # Identify all strokes (D02 followed by one or more D01 linear draws) completely inside src_bbox_mm
    cur_x = 0.0
    cur_y = 0.0
    chains: List[List[Tuple[int, float, float]]] = []
    cur_chain: List[Tuple[int, float, float]] = []

    for idx, ln in enumerate(lines):
        mx = re.search(r"X(-?\d+)", ln)
        my = re.search(r"Y(-?\d+)", ln)
        nx = int(mx.group(1)) / 100000.0 if mx else cur_x
        ny = int(my.group(1)) / 100000.0 if my else cur_y
        if "D02*" in ln:
            if cur_chain:
                chains.append(cur_chain)
            cur_chain = [(idx, nx, ny)]
        elif "D01*" in ln and "I" not in ln and "J" not in ln:
            if cur_chain:
                cur_chain.append((idx, nx, ny))
        else:
            if cur_chain:
                chains.append(cur_chain)
                cur_chain = []
        cur_x, cur_y = nx, ny
    if cur_chain:
        chains.append(cur_chain)

    target_line_idxs: set[int] = set()
    moved_segments = 0
    for ch in chains:
        if len(ch) < 2:
            continue
        if all(bx0 <= x <= bx1 and by0 <= y <= by1 for _, x, y in ch):
            for idx, _, _ in ch:
                target_line_idxs.add(idx)
            moved_segments += len(ch) - 1

    if moved_segments < 4:
        raise RuntimeError(
            f"Expected >=4 vector strokes in {layer_name} bbox={src_bbox_mm}, matched {moved_segments}"
        )

    out_lines: List[str] = []
    cur_xi = 0
    cur_yi = 0
    for idx, ln in enumerate(lines):
        mx = re.search(r"X(-?\d+)", ln)
        my = re.search(r"Y(-?\d+)", ln)
        raw_xi = int(mx.group(1)) if mx else cur_xi
        raw_yi = int(my.group(1)) if my else cur_yi
        if idx in target_line_idxs:
            new_xi = raw_xi + dx_i
            new_yi = raw_yi + dy_i
            nl = ln
            if mx:
                nl = re.sub(r"X-?\d+", f"X{new_xi}", nl, count=1)
            else:
                nl = re.sub(r"(Y-?\d+|D0[12]\*)", f"X{new_xi}\\1", nl, count=1)
            if my:
                nl = re.sub(r"Y-?\d+", f"Y{new_yi}", nl, count=1)
            else:
                nl = re.sub(r"(D0[12]\*)", f"Y{new_yi}\\1", nl, count=1)
            out_lines.append(nl)
        else:
            out_lines.append(ln)
        cur_xi, cur_yi = raw_xi, raw_yi

    entries[layer_name] = ("\n".join(out_lines) + "\n").encode("utf-8")
    _gerber_write_zip(gerber_zip, entries)
    dst_bbox = [
        round(bx0 + dx_mm, 3),
        round(by0 + dy_mm, 3),
        round(bx1 + dx_mm, 3),
        round(by1 + dy_mm, 3),
    ]
    _assert_natural_3dec_coords(dst_bbox, f"label_dst_bbox_{role_ext}")
    return {
        "layer": layer_name,
        "moved_segments": moved_segments,
        "dx_mm": dx_mm,
        "dy_mm": dy_mm,
        "dst_bbox_mm": dst_bbox,
    }


def _gerber_inject_solder_mask_bridge(
    gerber_zip: Path,
    epcb_path: Path,
    designator: str,
    pin_nums: Sequence[str],
    tag: str,
) -> Dict[str, Any]:
    """Inject a continuous dark G36..G37 solder-mask window bridging >=3 adjacent SMD IC pads in GTS/GBS ONLY.

    Leaves `.epcb2` 100% unmodified AND triggers ZERO `gerber.solder_mask_top/bottom` under-coverage findings
    (100% pure-vision Gerber-only defect!).
    """
    board = parse_eprj3(epcb_path)
    comp = board.components[designator]
    role_ext = ".gbs" if comp.layer_id == 2 else ".gts"
    wanted = {str(p) for p in pin_nums}
    pads = [p for p in board.pads if p.designator == designator and str(p.pin_num) in wanted]
    assert len(pads) >= 3, f"Expected >=3 pads for {designator} pins {pin_nums}, found {len(pads)}"

    # Exact union bbox of the 3+ pads expanded by standard ~0.052 mm solder mask expansion + 3-dec jitter
    polys = [pad_to_polygon(p, expansion_mm=0.051) for p in pads]
    x0 = _jitter_3dec(min(pg.bounds[0] for pg in polys), f"{tag}_x0", amp=0.006)
    y0 = _jitter_3dec(min(pg.bounds[1] for pg in polys), f"{tag}_y0", amp=0.006)
    x1 = _jitter_3dec(max(pg.bounds[2] for pg in polys), f"{tag}_x1", amp=0.006)
    y1 = _jitter_3dec(max(pg.bounds[3] for pg in polys), f"{tag}_y1", amp=0.006)
    _assert_natural_3dec_coords([x0, y0, x1, y1], f"mask_bridge_{designator}")

    ix0, iy0 = _mm_to_gerber_int(x0), _mm_to_gerber_int(y0)
    ix1, iy1 = _mm_to_gerber_int(x1), _mm_to_gerber_int(y1)

    region_block = [
        "G36*",
        f"X{ix0}Y{iy0}D02*",
        f"G01X{ix1}Y{iy0}D01*",
        f"X{ix1}Y{iy1}D01*",
        f"X{ix0}Y{iy1}D01*",
        f"X{ix0}Y{iy0}D01*",
        "G37*",
    ]

    entries = _gerber_read_zip(gerber_zip)
    layer_name = _find_gerber_entry(entries, role_ext)
    lines = entries[layer_name].decode("utf-8", errors="replace").splitlines()
    # Insert right before M02*
    ins_pos = next((i for i in range(len(lines) - 1, -1, -1) if "M02*" in lines[i]), len(lines))
    out_lines = lines[:ins_pos] + region_block + lines[ins_pos:]
    entries[layer_name] = ("\n".join(out_lines) + "\n").encode("utf-8")
    _gerber_write_zip(gerber_zip, entries)
    return {
        "layer": layer_name,
        "component": designator,
        "bridged_pins": list(pin_nums),
        "bridge_bbox_mm": [x0, y0, x1, y1],
    }


def _gerber_strip_component_paste(
    gerber_zip: Path,
    epcb_path: Path,
    designator: str,
) -> Dict[str, Any]:
    """Remove ALL D03 flashes AND G36..G37 polygon regions inside `designator`'s bbox from GTP (TOP) or GBP (BOT)."""
    board = parse_eprj3(epcb_path)
    comp = board.components[designator]
    role_ext = ".gbp" if comp.layer_id == 2 else ".gtp"
    x0, y0, x1, y1 = comp.bbox
    pad_box = (x0 - 0.30, y0 - 0.30, x1 + 0.30, y1 + 0.30)

    entries = _gerber_read_zip(gerber_zip)
    layer_name = _find_gerber_entry(entries, role_ext)
    text = entries[layer_name].decode("utf-8", errors="replace")

    cx, cy = 0.0, 0.0
    removed_flashes = 0
    removed_regions = 0
    kept_lines: List[str] = []
    in_region = False
    region_buf: List[str] = []
    region_pts: List[Tuple[float, float]] = []

    for raw in text.splitlines():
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

    total = removed_flashes + removed_regions
    assert total >= 4, f"Expected >=4 paste items removed on {designator} ({layer_name}), got {total}"
    entries[layer_name] = ("\n".join(kept_lines) + "\n").encode("utf-8")
    _gerber_write_zip(gerber_zip, entries)
    return {
        "layer": layer_name,
        "component": designator,
        "flashes_removed": removed_flashes,
        "regions_removed": removed_regions,
        "total_removed": total,
    }


def _copy_single_gerber_layer(src_zip: Path, dst_zip: Path, role_ext: str) -> str:
    """Copy a single stale Gerber layer from Rev A into Rev B to simulate a source-only Ghost Fix."""
    src_entries = _gerber_read_zip(src_zip)
    dst_entries = _gerber_read_zip(dst_zip)
    src_name = _find_gerber_entry(src_entries, role_ext)
    dst_name = _find_gerber_entry(dst_entries, role_ext)
    dst_entries[dst_name] = src_entries[src_name]
    _gerber_write_zip(dst_zip, dst_entries)
    return dst_name


# ---------------------------------------------------------------------------
# 4-Layer .epcb2 Physics Mutators (POURED native cutout holes)
# ---------------------------------------------------------------------------

def _get_canvas_origin_mm(raw_lines: Sequence[str]) -> Tuple[float, float]:
    in_pcb = False
    for line in raw_lines:
        if '"docType":"PCB"' in line:
            in_pcb = True
        elif in_pcb and '"type":"CANVAS"' in line and "||" in line:
            body = json.loads(line.split("||", 1)[1].rstrip("|"))
            return float(body.get("originX", 0) or 0) * MIL_TO_MM, float(body.get("originY", 0) or 0) * MIL_TO_MM
    return 0.0, 0.0


def _carve_poured_holes_mm(
    epcb_path: Path,
    pour_id: str,
    poly_idx: int,
    holes_mm: Sequence[Tuple[float, float, float, float]],
    tag: str,
) -> Dict[str, Any]:
    """Append native 10-mil rectangular cutout hole rings to a POURED record in .epcb2 (delta-zero valid!)."""
    raw_lines = epcb_path.read_text(encoding="utf-8").splitlines()
    ox, oy = _get_canvas_origin_mm(raw_lines)
    s = MM_TO_MIL / 10.0  # 10-mil units used by POURED.pourFill[].path
    target_id = f'["POURED","{pour_id}"]'

    jittered_holes: List[Tuple[float, float, float, float]] = []
    for k, (x0, y0, x1, y1) in enumerate(holes_mm):
        jx0 = _jitter_3dec(x0, f"{tag}_h{k}_x0", amp=0.008)
        jy0 = _jitter_3dec(y0, f"{tag}_h{k}_y0", amp=0.008)
        jx1 = _jitter_3dec(x1, f"{tag}_h{k}_x1", amp=0.008)
        jy1 = _jitter_3dec(y1, f"{tag}_h{k}_y1", amp=0.008)
        _assert_natural_3dec_coords([jx0, jy0, jx1, jy1], f"{tag}_h{k}")
        jittered_holes.append((jx0, jy0, jx1, jy1))

    changed = False
    out_lines: List[str] = []
    for line in raw_lines:
        if '"type":"POURED"' in line and pour_id in line and "||" in line:
            hs, rest = line.split("||", 1)
            head = json.loads(hs)
            if head.get("id") == target_id:
                body = json.loads(rest.rstrip("|").strip())
                for jx0, jy0, jx1, jy1 in jittered_holes:
                    rx0, ry0 = round((jx0 + ox) * s, 4), round((jy0 + oy) * s, 4)
                    rx1, ry1 = round((jx1 + ox) * s, 4), round((jy1 + oy) * s, 4)
                    body["pourFill"][poly_idx]["path"].append(
                        [rx0, ry0, "L", rx1, ry0, rx1, ry1, rx0, ry1, rx0, ry0]
                    )
                line = _rec(head, body)
                changed = True
        out_lines.append(line)
    if not changed:
        raise RuntimeError(f"Failed to locate POURED record '{pour_id}' in {epcb_path.name}")
    epcb_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8", newline="\n")
    return {"pour_id": pour_id, "poly_idx": poly_idx, "holes_mm": [list(h) for h in jittered_holes]}


# ---------------------------------------------------------------------------
# Hard Zero-Side-Channel Hygiene Assertions
# ---------------------------------------------------------------------------

def _assert_unique_package_cpl(board, fab, designator: str) -> Dict[str, Any]:
    """Programmatically assert `designator`'s footprint/package is 100% unique on the entire board."""
    comp = board.components[designator]
    fp_name_cnt = sum(1 for c in board.components.values() if c.footprint_name == comp.footprint_name)
    fp_uuid_cnt = sum(1 for c in board.components.values() if c.footprint_uuid == comp.footprint_uuid)
    assert fp_name_cnt == 1, f"CPL target {designator} footprint '{comp.footprint_name}' is NOT unique (count={fp_name_cnt})"
    assert fp_uuid_cnt == 1, f"CPL target {designator} footprint_uuid '{comp.footprint_uuid}' is NOT unique (count={fp_uuid_cnt})"
    cpl_entry = next((e for e in fab.cpl if e.designator.upper() == designator.upper()), None)
    assert cpl_entry is not None, f"CPL target {designator} missing from CPL.csv"
    return {
        "component": designator,
        "side": "BOT" if comp.layer_id == 2 else "TOP",
        "footprint": comp.footprint_name,
        "fp_count": fp_name_cnt,
        "epcb_angle_deg": round(comp.angle % 360.0, 1),
        "cpl_rotation_deg": round(cpl_entry.rotation % 360.0, 1),
    }


def _assert_zero_collateral_labels(base_epcb: Path, mut_epcb: Path, allowed_moved: Sequence[str]) -> None:
    """Assert NO non-target component's silkscreen designator moved in .epcb2 (zero H-06 C11 repeat!)."""
    allowed_up = {a.upper() for a in allowed_moved}
    b0 = parse_eprj3(base_epcb)
    b1 = parse_eprj3(mut_epcb)

    def _des_map(brd):
        out = {}
        for t in brd.texts:
            if t.layer_id in (3, 4) and t.text.strip().upper() in brd.components:
                key = (t.text.strip().upper(), t.layer_id)
                out[key] = (t.x, t.y, t.visible)
        return out

    m0 = _des_map(b0)
    m1 = _des_map(b1)
    moved_unintended = []
    for k, (x0, y0, v0) in m0.items():
        if k[0] in allowed_up:
            continue
        if k in m1:
            x1, y1, v1 = m1[k]
            if math.hypot(x1 - x0, y1 - y0) > 0.01 or v0 != v1:
                moved_unintended.append((k[0], round(math.hypot(x1 - x0, y1 - y0), 3)))
    assert not moved_unintended, f"Unintended collateral label displacement detected: {moved_unintended}"


def _assert_silk_clearance_and_zero_sidechannel(
    base_board,
    base_fab,
    mut_board,
    mut_fab,
    side: int,
    injected_boxes_mm: Sequence[Tuple[float, float, float, float]],
    label: str,
    min_dist_mm: float = 0.25,
) -> Dict[str, Any]:
    """Assert injected silkscreen dot/label maintains min_dist >= 0.25mm to ALL pads on that side
    AND triggers ZERO new `geometry.silk_on_pad` or `gerber.silk_gto_defects` findings!
    """
    side_pads = [p for p in mut_board.pads if p.layer_id in (side, 12)]
    worst_dist = 999.0
    nearest_pad = ""
    for bx0, by0, bx1, by1 in injected_boxes_mm:
        g = sbox(bx0, by0, bx1, by1)
        for p in side_pads:
            d = pad_to_polygon(p).distance(g)
            if d < worst_dist:
                worst_dist = d
                nearest_pad = f"{p.designator}.{p.pin_num}"
    assert worst_dist >= min_dist_mm, (
        f"{label}: injected silkscreen too close to pad {nearest_pad} "
        f"(min_dist={worst_dist:.3f} mm < {min_dist_mm:.2f} mm)!"
    )

    rep_base = run_checks(
        base_board,
        fab=base_fab,
        profile="universal",
        select=["geometry.silk_on_pad", "gerber.silk_gto_defects"],
        run_format_validate=False,
    )
    rep_mut = run_checks(
        mut_board,
        fab=mut_fab,
        profile="universal",
        select=["geometry.silk_on_pad", "gerber.silk_gto_defects"],
        run_format_validate=False,
    )
    base_sop = sum(1 for f in rep_base["findings"] if f["rule_id"] == "geometry.silk_on_pad")
    mut_sop = sum(1 for f in rep_mut["findings"] if f["rule_id"] == "geometry.silk_on_pad")
    base_gto = sum(1 for f in rep_base["findings"] if f["rule_id"] == "gerber.silk_gto_defects")
    mut_gto = sum(1 for f in rep_mut["findings"] if f["rule_id"] == "gerber.silk_gto_defects")
    assert mut_sop <= base_sop, f"{label}: silk_on_pad side-channel regressed ({base_sop} -> {mut_sop})!"
    assert mut_gto <= base_gto, f"{label}: gerber.silk_gto_defects side-channel regressed ({base_gto} -> {mut_gto})!"
    return {
        "min_pad_dist_mm": round(worst_dist, 3),
        "nearest_pad": nearest_pad,
        "delta_silk_on_pad": mut_sop - base_sop,
        "delta_gerber_gto_defects": mut_gto - base_gto,
    }


def _assert_gerber_parses_cleanly(gerber_zip: Path, expected_roles: Sequence[str]) -> Dict[str, int]:
    fab = load_fab_pack(gerber_zip)
    counts = {}
    for role in expected_roles:
        assert role in fab.gerbers, f"Missing expected Gerber role {role} in {gerber_zip}"
        cnt = len(fab.gerbers[role].primitives)
        assert cnt > 0, f"Gerber role {role} parsed with 0 primitives in {gerber_zip}"
        counts[role] = cnt
    return counts


# ---------------------------------------------------------------------------
# Audit Gallery Stitcher
# ---------------------------------------------------------------------------

def _render_gallery_panels(out_png: Path, panels: Sequence[Dict[str, Any]]) -> str:
    imgs: List[Image.Image] = []
    with tempfile.TemporaryDirectory(prefix="v3_gal_") as td:
        for idx, p in enumerate(panels):
            tmp_png = Path(td) / f"p{idx}.png"
            opts = RenderOptions(
                preset=p.get("preset", "all"),
                layers_spec=p.get("layers"),
                source_mode=p.get("source_mode", "eprj3"),
                focus_component=p.get("focus_component"),
                focus_net=p.get("focus_net"),
                focus_bbox=tuple(p["focus_bbox"]) if p.get("focus_bbox") else None,
                margin_mm=float(p.get("margin_mm", 2.0)),
                flip_x=bool(p.get("flip_x", False)),
                compare_mode=p.get("compare_mode"),
                compare_layer=p.get("compare_layer", "GTL"),
                diff_gerber_layer=p.get("diff_gerber_layer"),
                overlay=p.get("overlay"),
                overlay_net=p.get("overlay_net"),
                overlay_current_a=float(p.get("overlay_current_a", 1.5)),
                overlay_voltage_v=float(p.get("overlay_voltage_v", 5.0)),
                overlay_copper=p.get("overlay_copper", "1oz"),
                overlay_ref_net=p.get("overlay_ref_net", "GND"),
                highlight_nets=list(p.get("highlight_nets") or []),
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
                compare_fab=p.get("compare_fab"),
            )
            imgs.append(Image.open(tmp_png).convert("RGB"))
    if len(imgs) == 1:
        imgs[0].save(out_png, format="PNG")
    else:
        # Arrange 1..3 panels horizontally, 4..5 panels in a clean 2-row grid so every plate stays crisp & readable
        gap = 12
        if len(imgs) <= 3:
            tw = sum(im.width for im in imgs) + gap * (len(imgs) - 1)
            th = max(im.height for im in imgs)
            stitched = Image.new("RGB", (tw, th), (42, 54, 72))
            x_off = 0
            for im in imgs:
                stitched.paste(im, (x_off, 0))
                x_off += im.width + gap
        else:
            split = (len(imgs) + 1) // 2
            row1, row2 = imgs[:split], imgs[split:]
            w1 = sum(im.width for im in row1) + gap * (len(row1) - 1)
            h1 = max(im.height for im in row1)
            w2 = sum(im.width for im in row2) + gap * (len(row2) - 1)
            h2 = max(im.height for im in row2)
            stitched = Image.new("RGB", (max(w1, w2), h1 + gap + h2), (42, 54, 72))
            x_off = 0
            for im in row1:
                stitched.paste(im, (x_off, 0))
                x_off += im.width + gap
            x_off = 0
            for im in row2:
                stitched.paste(im, (x_off, h1 + gap))
                x_off += im.width + gap
        stitched.save(out_png, format="PNG")
    return _rel(out_png)


# ---------------------------------------------------------------------------
# Main Suite Builder (14 Real-Board Tasks: X-01 .. X-14)
# ---------------------------------------------------------------------------

def build_v3_extreme_suite(
    base_dir: Optional[Path] = None,
    validate: bool = True,
    reexport_gerber: bool = True,
) -> Dict[str, Any]:
    resolved_base_dir = _resolve_base_dir(base_dir)
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    by_id = {b["id"]: b for b in manifest["boards"]}
    base_paths = {bid: _resolve_base_board_from(resolved_base_dir, entry) for bid, entry in by_id.items()}

    # Pre-load read-only clean base models & fab packs for hygiene differential checks
    base_boards = {bid: parse_eprj3(bp["epcb"]) for bid, bp in base_paths.items()}
    base_fabs = {
        bid: load_fab_pack(bp["gerber_zip"], bom_path=bp["bom"], cpl_path=bp["cpl"])
        for bid, bp in base_paths.items()
    }

    if V3_MUTATED_DIR.exists():
        shutil.rmtree(V3_MUTATED_DIR)
    V3_MUTATED_DIR.mkdir(parents=True, exist_ok=True)
    if V3_GALLERY_DIR.exists():
        shutil.rmtree(V3_GALLERY_DIR)
    V3_GALLERY_DIR.mkdir(parents=True, exist_ok=True)

    validations: Dict[str, Any] = {}
    reexports: Dict[str, Any] = {}
    hygiene_log: Dict[str, Any] = {}

    def _validate(name: str, proj_dir: Path, base_bid: str) -> None:
        if validate:
            v = validate_eprj3_files(proj_dir, baseline_root=base_paths[base_bid]["project_dir"])
            validations[name] = v
            if v.get("validated") and v.get("failed"):
                raise RuntimeError(f"v3-Extreme mutation '{name}' regressed format validate: {v['failed']}")

    def _sync_gerber(name: str, vpaths: Dict[str, Path], base_bid: str) -> None:
        if reexport_gerber:
            pcb_stem = base_paths[base_bid]["epcb"].stem
            reexports[name] = _reexport_gerber_zip_via_lceda(vpaths["project_dir"], pcb_stem, vpaths["gerber_zip"])

    def _load(vp: Dict[str, Path]):
        return parse_eprj3(vp["epcb"]), load_fab_pack(vp["gerber_zip"], bom_path=vp["bom"], cpl_path=vp["cpl"])

    # =======================================================================
    # X-01 (A1 2L, 65c): Gerber-Only Stealth TOP (U3 GTO Pin-1 + U1 GTS Mask Bridge)
    # .epcb2 & .esch2 are 100% UNMODIFIED!
    # =======================================================================
    x01 = _clone_base_to_v3_variant(base_paths["A1"], "x01_a1_gerber_stealth_top")
    # U3 GTO Pin-1 dot: (11.684, 7.747) -> opposite bottom-right corner (14.747, 4.423)
    x01_dx = _jitter_3dec(14.745 - 11.684, "x01_u3_dx")
    x01_dy = _jitter_3dec(4.425 - 7.747, "x01_u3_dy")
    x01_p1 = _gerber_translate_pin1_arcs(x01["gerber_zip"], ".gto", [(11.684, 7.747)], x01_dx, x01_dy)
    # U1 GTS solder-mask bridge across pins 2, 3, 4 (GPIO0, GPIO1, GPIO2; 0.40mm pitch)
    x01_br = _gerber_inject_solder_mask_bridge(x01["gerber_zip"], x01["epcb"], "U1", ["2", "3", "4"], "x01_u1_br")
    _assert_gerber_parses_cleanly(x01["gerber_zip"], ["GTO", "GTS", "GTP", "GTL"])
    b_x01, f_x01 = _load(x01)
    dst_x, dst_y = x01_p1["dst_centers_mm"][0]
    hygiene_log["X-01"] = {
        "u3_pin1_gerber": x01_p1,
        "u3_clearance": _assert_silk_clearance_and_zero_sidechannel(
            base_boards["A1"], base_fabs["A1"], b_x01, f_x01, 1,
            [(dst_x - 0.13, dst_y - 0.13, dst_x + 0.13, dst_y + 0.13)], "X-01 U3 GTO",
        ),
        "u1_mask_bridge": x01_br,
    }

    # =======================================================================
    # X-02 (B1 4L, 89c, 56 BOT): Gerber-Only Stealth BOT (U2 GBO Pin-1 + C12 GBO label shift onto C7)
    # .epcb2 & .esch2 are 100% UNMODIFIED!
    # =======================================================================
    x02 = _clone_base_to_v3_variant(base_paths["B1"], "x02_b1_gerber_stealth_bot")
    # U2 GBO Pin-1 dot: (74.326, 8.481) -> opposite top-right corner (78.136, 11.021)
    x02_dx = _jitter_3dec(78.136 - 74.326, "x02_u2_dx")
    x02_dy = _jitter_3dec(11.021 - 8.481, "x02_u2_dy")
    x02_p1 = _gerber_translate_pin1_arcs(x02["gerber_zip"], ".gbo", [(74.326, 8.481)], x02_dx, x02_dy)
    # C12 GBO full 3-char label strokes ("C"+"1"+"2": x=52.781..53.543, y=22.428..24.333; excludes C12 courtyard at x=53.780!)
    # Shift directly beside C7 (54.278, 21.234) into wide-open space at (55.80, 20.85) (min_pad_dist=0.58mm, zero courtyard overlap!)
    x02_ldx = _jitter_3dec(55.80 - 52.781, "x02_c12_dx")
    x02_ldy = _jitter_3dec(20.85 - 22.428, "x02_c12_dy")
    x02_lbl = _gerber_translate_label_strokes(
        x02["gerber_zip"], ".gbo", (52.65, 22.35, 53.68, 24.45), x02_ldx, x02_ldy
    )
    _assert_gerber_parses_cleanly(x02["gerber_zip"], ["GBO", "GBS", "GBP", "GBL"])
    b_x02, f_x02 = _load(x02)
    dx2, dy2 = x02_p1["dst_centers_mm"][0]
    lb2 = x02_lbl["dst_bbox_mm"]
    hygiene_log["X-02"] = {
        "u2_pin1_gerber": x02_p1,
        "c12_label_gerber": x02_lbl,
        "bot_clearance": _assert_silk_clearance_and_zero_sidechannel(
            base_boards["B1"], base_fabs["B1"], b_x02, f_x02, 2,
            [(dx2 - 0.11, dy2 - 0.11, dx2 + 0.11, dy2 + 0.11), tuple(lb2)], "X-02 BOT GBO",
        ),
    }

    # =======================================================================
    # X-03 (D1 4L, 156c, 95 BOT): Isolated Unique-Package BOT CPL (U6) + BOT GBP 0% Paste (U17)
    # =======================================================================
    x03 = _clone_base_to_v3_variant(base_paths["D1"], "x03_d1_unique_cpl_and_bot_gbp")
    x03_cpl = _mutate_cpl_rotation(x03["cpl"], "U6", 90.0)  # MSOP-8 unique: 0 -> 90.0 deg!
    x03_gbp = _gerber_strip_component_paste(x03["gerber_zip"], x03["epcb"], "U17")  # BOT DFN-8 0% GBP!
    _assert_gerber_parses_cleanly(x03["gerber_zip"], ["GBP", "GBS", "GBO", "GBL"])
    b_x03, f_x03 = _load(x03)
    hygiene_log["X-03"] = {
        "u6_unique_cpl": _assert_unique_package_cpl(b_x03, f_x03, "U6"),
        "u6_cpl_mut": x03_cpl,
        "u17_gbp_strip": x03_gbp,
    }

    # =======================================================================
    # X-04 (B1 4L, 89c): 4L Inner-Plane L15 GND Split (P1_SS_TXA/RXA BLOCKER) + BOT U3 GBO Pin-1 Flip
    # =======================================================================
    x04 = _clone_base_to_v3_variant(base_paths["B1"], "x04_b1_4l_split_and_bot_pin1")
    # Cut full vertical L15 GND split at x=[32.113, 35.627], y=[0.113, 27.317] separating U1 from Port 1/2!
    x04_slot = _carve_poured_holes_mm(x04["epcb"], "e1804", 9, [(32.113, 0.113, 35.627, 27.317)], "x04_l15_split")
    _assert_zero_collateral_labels(base_paths["B1"]["epcb"], x04["epcb"], [])
    _validate("x04", x04["project_dir"], "B1")
    _sync_gerber("x04", x04, "B1")
    # After authentic Gerber re-export, apply Gerber-only BOT U3 Pin-1 dot move: (66.814, 17.297) -> opposite (70.180, 14.395)
    x04_dx = _jitter_3dec(70.180 - 66.814, "x04_u3_dx")
    x04_dy = _jitter_3dec(14.395 - 17.297, "x04_u3_dy")
    x04_p1 = _gerber_translate_pin1_arcs(x04["gerber_zip"], ".gbo", [(66.814, 17.297)], x04_dx, x04_dy)
    _assert_gerber_parses_cleanly(x04["gerber_zip"], ["G1", "G2", "GBO", "GTL"])
    b_x04, f_x04 = _load(x04)
    rp_x04 = analyze_return_path(
        b_x04, ReturnPathSpec(signal_net="P1_SS_RXA", reference_net="GND", signal_layer=1, reference_layer=15), pitch_mm=0.20
    )
    assert rp_x04.severity == "BLOCKER" and not rp_x04.connected, f"X-04 L15 split must be BLOCKER, got {rp_x04.severity}"
    dx4, dy4 = x04_p1["dst_centers_mm"][0]
    hygiene_log["X-04"] = {
        "l15_split": x04_slot,
        "return_path_check": {"net": "P1_SS_RXA", "connected": rp_x04.connected, "splits": len(rp_x04.split_crossings), "severity": rp_x04.severity},
        "u3_pin1_gerber": x04_p1,
        "u3_clearance": _assert_silk_clearance_and_zero_sidechannel(
            base_boards["B1"], base_fabs["B1"], b_x04, f_x04, 2,
            [(dx4 - 0.16, dy4 - 0.16, dx4 + 0.16, dy4 + 0.16)], "X-04 U3 GBO",
        ),
    }

    # =======================================================================
    # X-05 (B2 4L, 115c): 4L High-Current VBUS Narrow-Neck Bottleneck (BLOCKER >=95mV across 0.10-0.20mm) + Isolated Unique TOP U4 CPL
    # =======================================================================
    x05 = _clone_base_to_v3_variant(base_paths["B2"], "x05_b2_4l_vbus_choke_and_cpl")
    # 8-fold L15 serpentine choke (7c511c85da95a01a) + 2-fold L16 entry choke (be9d6b2e4701586c)
    # Engineered for >=95mV DC IR-drop @ 1.5A across ALL solver pitches (0.10, 0.15, 0.20mm) with >=0.17mm via clearance!
    x05_l15_holes = [
        (43.68 + k * 0.62, 8.65 if k % 2 == 0 else 8.95, 43.68 + k * 0.62 + 0.42, 12.52 if k % 2 == 0 else 12.82)
        for k in range(8)
    ]
    x05_l16_holes = [
        (40.66, 8.65, 41.09, 12.50),
        (41.32, 8.96, 41.76, 12.82),
    ]
    x05_choke_l15 = _carve_poured_holes_mm(x05["epcb"], "7c511c85da95a01a", 0, x05_l15_holes, "x05_vbus_choke_l15")
    x05_choke_l16 = _carve_poured_holes_mm(x05["epcb"], "be9d6b2e4701586c", 0, x05_l16_holes, "x05_vbus_choke_l16")
    x05_cpl = _mutate_cpl_rotation(x05["cpl"], "U4", 90.0)  # TOP unique SOP-8: 90 -> 180.0 deg!
    _assert_zero_collateral_labels(base_paths["B2"]["epcb"], x05["epcb"], [])
    _validate("x05", x05["project_dir"], "B2")
    _sync_gerber("x05", x05, "B2")
    _assert_gerber_parses_cleanly(x05["gerber_zip"], ["G1", "G2", "GTL", "GTO"])
    b_x05, f_x05 = _load(x05)
    ports_x05 = infer_rail_ports(b_x05, "VBUS", nominal_voltage_v=5.0, current_a=1.5)
    ir_pitch_sweep: Dict[str, Dict[str, Any]] = {}
    ir_x05 = None
    for pitch in (0.10, 0.15, 0.20):
        st_p = StackupConfig.from_copper("1oz", grid_pitch_mm=pitch)
        ir_p = solve_rail_ir_drop(b_x05, RailConfig(net_name="VBUS", nominal_voltage_v=5.0, ports=ports_x05), st_p)
        assert ir_p.severity == "BLOCKER" and ir_p.max_ir_drop_mv >= 95.0, (
            f"X-05 VBUS choke at pitch={pitch:.2f} must be BLOCKER >= 95.0 mV, got {ir_p.severity} {ir_p.max_ir_drop_mv:.2f} mV"
        )
        ir_pitch_sweep[f"{pitch:.2f}"] = {
            "max_ir_drop_mv": round(ir_p.max_ir_drop_mv, 2),
            "r_eff_mohm": round(ir_p.effective_resistance_mohm, 2),
            "max_j_a_mm2": round(ir_p.max_current_density_a_mm2, 1),
            "severity": ir_p.severity,
            "hotspot_xy_mm": [round(v, 2) for v in ir_p.hotspot_xy_mm],
        }
        if abs(pitch - 0.15) < 1e-6:
            ir_x05 = ir_p
    assert ir_x05 is not None
    hygiene_log["X-05"] = {
        "vbus_choke": {"l15": x05_choke_l15, "l16": x05_choke_l16},
        "ir_drop_check": {
            "net": "VBUS",
            "max_ir_drop_mv": round(ir_x05.max_ir_drop_mv, 2),
            "r_eff_mohm": round(ir_x05.effective_resistance_mohm, 2),
            "max_j_a_mm2": round(ir_x05.max_current_density_a_mm2, 1),
            "severity": ir_x05.severity,
            "hotspot_xy_mm": [round(v, 2) for v in ir_x05.hotspot_xy_mm],
        },
        "ir_drop_pitch_sweep": ir_pitch_sweep,
        "u4_unique_cpl": _assert_unique_package_cpl(b_x05, f_x05, "U4"),
        "u4_cpl_mut": x05_cpl,
    }

    # =======================================================================
    # X-06 (A1 2L, 65c) Rev A -> Rev B Compound Fake-Fix Regression #1:
    #   Rev A: U1 GTP 0% paste + U3 Pin-1 flipped (.epcb2+Gerber) + U4 Pin-1 flipped (.epcb2+Gerber)
    #   Rev B: U1 GTP paste TRUE FIX | U4 Pin-1 GHOST FIX (.epcb2 fixed, stale Rev A GTO retained!)
    #          U3 Pin-1 UNFIXED | NEW REGRESSION: Q1 (unique SOT-523-3 with bright yellow Pin-1 dot) CPL +90 deg!
    # =======================================================================
    x06a = _clone_base_to_v3_variant(base_paths["A1"], "x06_a1_rev_a")
    _mutate_footprint_circle_opposite(x06a["project_dir"], "1c7d69c725c44b4080da821fe749591e", ["e22"])  # U3
    # Move U4 dot to top-right corner clear of all pads (27.65, 8.35 mm -> local mil (88.583, 69.173), min_dist=0.72mm!)
    _mutate_footprint_circle_opposite(
        x06a["project_dir"], "16c5f80554c049d4949c6cc10d7aef1d", ["e19"], override_xy=(88.583, 69.173)
    )
    _assert_zero_collateral_labels(base_paths["A1"]["epcb"], x06a["epcb"], [])
    _validate("x06_rev_a", x06a["project_dir"], "A1")
    _sync_gerber("x06_rev_a", x06a, "A1")
    _gerber_strip_component_paste(x06a["gerber_zip"], x06a["epcb"], "U1")

    x06b = _clone_base_to_v3_variant(base_paths["A1"], "x06_a1_rev_b")
    # In Rev B .epcb2: U3 is still flipped, U4 is FIXED in .epcb2!
    _mutate_footprint_circle_opposite(x06b["project_dir"], "1c7d69c725c44b4080da821fe749591e", ["e22"])  # U3 unfixed
    _assert_zero_collateral_labels(base_paths["A1"]["epcb"], x06b["epcb"], [])
    _validate("x06_rev_b", x06b["project_dir"], "A1")
    _sync_gerber("x06_rev_b", x06b, "A1")
    # GHOST FIX: overwrite Rev B's GTO with stale Rev A GTO (so U4 is STILL flipped in manufacturing Gerber GTO, while .epcb2 says U4 is fixed!)
    _copy_single_gerber_layer(x06a["gerber_zip"], x06b["gerber_zip"], ".gto")
    # NEW REGRESSION: unique SOT-523-3 MOSFET Q1 (clear yellow silkscreen Pin-1 dot + asymmetric 3-pin layout) CPL +90 deg (90 -> 180.0 deg)
    x06b_cpl = _mutate_cpl_rotation(x06b["cpl"], "Q1", 90.0)
    _assert_gerber_parses_cleanly(x06b["gerber_zip"], ["GTO", "GTP", "GTS", "GTL"])
    b_x06a, f_x06a = _load(x06a)
    b_x06b, f_x06b = _load(x06b)
    # Check U3 & U4 Pin-1 dot clearance on Rev B (zero silk_on_pad side-channel!)
    hygiene_log["X-06"] = {
        "q1_unique_cpl": _assert_unique_package_cpl(b_x06b, f_x06b, "Q1"),
        "q1_cpl_mut": x06b_cpl,
        "rev_b_silk_clearance": _assert_silk_clearance_and_zero_sidechannel(
            base_boards["A1"], base_fabs["A1"], b_x06b, f_x06b, 1,
            [(14.60, 4.30, 14.86, 4.56), (27.52, 8.22, 27.78, 8.48)], "X-06 Rev B GTO",
        ),
    }

    # =======================================================================
    # X-07 (B1 4L, 89c) Rev A -> Rev B Compound Fake-Fix Regression #2 (4L + Inner-Plane Regression!):
    #   Rev A: U1 GTP 0% paste + U2 BOT Pin-1 flipped (.epcb2+Gerber) + R1 TOP silk shift
    #   Rev B: U1 GTP paste TRUE FIX | R1 TOP silk TRUE FIX | U2 BOT Pin-1 GHOST FIX (.epcb2 fixed, stale Rev A GBO!)
    #          NEW REGRESSION #1: L15 GND plane split severing UP_SS_TXA/TXB (BLOCKER)!
    #          NEW REGRESSION #2: BOT unique SOT-23-6 U3 CPL +90 deg (270 -> 0.0 deg)!
    # =======================================================================
    x07a = _clone_base_to_v3_variant(base_paths["B1"], "x07_b1_rev_a")
    _mutate_footprint_silk_pin1(x07a["project_dir"], "8e01f75d02c9429b9d41115b5b64ec72", "b1_u2_dot_opposite")
    _mutate_designator_silk_ambiguity(x07a["epcb"], "R1", "R2", (63.437, 15.743), (65.303, 16.827))
    _validate("x07_rev_a", x07a["project_dir"], "B1")
    _sync_gerber("x07_rev_a", x07a, "B1")
    _gerber_strip_component_paste(x07a["gerber_zip"], x07a["epcb"], "U1")

    x07b = _clone_base_to_v3_variant(base_paths["B1"], "x07_b1_rev_b")
    # NEW REGRESSION #1: L15 GND vertical split at x=[64.113, 67.627], y=[0.113, 27.317] severing UP_SS_TXA/TXB!
    x07_slot = _carve_poured_holes_mm(x07b["epcb"], "e1804", 9, [(64.113, 0.113, 67.627, 27.317)], "x07_l15_split")
    _assert_zero_collateral_labels(base_paths["B1"]["epcb"], x07b["epcb"], [])
    _validate("x07_rev_b", x07b["project_dir"], "B1")
    _sync_gerber("x07_rev_b", x07b, "B1")
    # GHOST FIX: copy stale Rev A GBO (with flipped BOT U2 Pin-1!) into Rev B Gerber.zip
    _copy_single_gerber_layer(x07a["gerber_zip"], x07b["gerber_zip"], ".gbo")
    # NEW REGRESSION #2: BOT unique SOT-23-6 U3 CPL +90 deg (270 -> 0.0 deg)
    x07b_cpl = _mutate_cpl_rotation(x07b["cpl"], "U3", 90.0)
    _assert_gerber_parses_cleanly(x07b["gerber_zip"], ["G1", "GBO", "GTP", "GTO"])
    b_x07a, f_x07a = _load(x07a)
    b_x07b, f_x07b = _load(x07b)
    rp_x07 = analyze_return_path(
        b_x07b, ReturnPathSpec(signal_net="UP_SS_TXA", reference_net="GND", signal_layer=1, reference_layer=15), pitch_mm=0.20
    )
    assert rp_x07.severity == "BLOCKER" and not rp_x07.connected, f"X-07 L15 split must be BLOCKER, got {rp_x07.severity}"
    hygiene_log["X-07"] = {
        "l15_split": x07_slot,
        "return_path_check": {"net": "UP_SS_TXA", "connected": rp_x07.connected, "splits": len(rp_x07.split_crossings), "severity": rp_x07.severity},
        "u3_unique_cpl": _assert_unique_package_cpl(b_x07b, f_x07b, "U3"),
        "u3_cpl_mut": x07b_cpl,
        "u2_ghost_clearance": _assert_silk_clearance_and_zero_sidechannel(
            base_boards["B1"], base_fabs["B1"], b_x07b, f_x07b, 2,
            [(78.02, 10.91, 78.24, 11.13)], "X-07 Rev B GBO",
        ),
    }

    # =======================================================================
    # X-08 (C1 4L, 93c, 200W, 258 baseline thermal/VIPPO vias):
    #   High-Noise Power Stage: Unique TOP U10 CPL (+90) + TOP U8 GTS Mask Bridge + TOP U12 GTP 0% Paste
    # =======================================================================
    x08 = _clone_base_to_v3_variant(base_paths["C1"], "x08_c1_power_cpl_mask_paste")
    x08_cpl = _mutate_cpl_rotation(x08["cpl"], "U10", 90.0)  # TOP unique SOIC-8: 180 -> 270.0 deg!
    x08_br = _gerber_inject_solder_mask_bridge(x08["gerber_zip"], x08["epcb"], "U8", ["3", "4", "5"], "x08_u8_br")
    x08_gtp = _gerber_strip_component_paste(x08["gerber_zip"], x08["epcb"], "U12")
    _assert_gerber_parses_cleanly(x08["gerber_zip"], ["GTS", "GTP", "GTO", "GTL"])
    b_x08, f_x08 = _load(x08)
    hygiene_log["X-08"] = {
        "u10_unique_cpl": _assert_unique_package_cpl(b_x08, f_x08, "U10"),
        "u10_cpl_mut": x08_cpl,
        "u8_mask_bridge": x08_br,
        "u12_gtp_strip": x08_gtp,
    }

    # =======================================================================
    # X-09 (B2 4L, 115c, 31 BOT): High-Pressure Multi-Defect Compound Board #1 (5 Heterogeneous Defects!)
    #   1. C10 TOP GTO vector label shifted right next to C9 (Gerber ONLY)
    #   2. U1 TOP GTS solder-mask bridge across pins 22, 23, 24 (GND, XI, XO; 0.35mm pitch, Gerber ONLY)
    #   3. U2 TOP GTO Pin-1 dot moved to opposite corner (Gerber ONLY)
    #   4. U3 TOP unique SOT-23-6 CPL rotated +90 deg (270 -> 0.0 deg)
    #   5. U4 TOP SOP-8 GTP 0% paste (Gerber ONLY)
    # =======================================================================
    x09 = _clone_base_to_v3_variant(base_paths["B2"], "x09_b2_compound_5defects")
    # 1. C10 GTO label (42.950..44.416, 28.682..29.264) -> move directly right of C9 (41.235, 27.153) at y~26.95
    x09_ldx = _jitter_3dec(0.02, "x09_c10_dx")
    x09_ldy = _jitter_3dec(26.95 - 28.682, "x09_c10_dy")
    x09_lbl = _gerber_translate_label_strokes(
        x09["gerber_zip"], ".gto", (42.85, 28.55, 44.55, 29.40), x09_ldx, x09_ldy
    )
    # 2. U1 GTS bridge across pins 22, 23, 24 (GND, XI, XO)
    x09_br = _gerber_inject_solder_mask_bridge(x09["gerber_zip"], x09["epcb"], "U1", ["22", "23", "24"], "x09_u1_br")
    # 3. U2 GTO Pin-1 dot (27.590, 15.070) -> opposite top-right corner (30.180, 19.160) (min_dist=0.48mm!)
    x09_dx = _jitter_3dec(30.180 - 27.590, "x09_u2_dx")
    x09_dy = _jitter_3dec(19.160 - 15.070, "x09_u2_dy")
    x09_p1 = _gerber_translate_pin1_arcs(x09["gerber_zip"], ".gto", [(27.590, 15.070)], x09_dx, x09_dy)
    # 4. U3 TOP unique SOT-23-6 CPL +90 deg (270 -> 0.0 deg)
    x09_cpl = _mutate_cpl_rotation(x09["cpl"], "U3", 90.0)
    # 5. U4 TOP SOP-8 0% GTP paste
    x09_gtp = _gerber_strip_component_paste(x09["gerber_zip"], x09["epcb"], "U4")
    _assert_gerber_parses_cleanly(x09["gerber_zip"], ["GTO", "GTS", "GTP", "GTL"])
    b_x09, f_x09 = _load(x09)
    dx9, dy9 = x09_p1["dst_centers_mm"][0]
    lb9 = x09_lbl["dst_bbox_mm"]
    hygiene_log["X-09"] = {
        "c10_label_gerber": x09_lbl,
        "u1_mask_bridge": x09_br,
        "u2_pin1_gerber": x09_p1,
        "u3_unique_cpl": _assert_unique_package_cpl(b_x09, f_x09, "U3"),
        "u3_cpl_mut": x09_cpl,
        "u4_gtp_strip": x09_gtp,
        "top_clearance": _assert_silk_clearance_and_zero_sidechannel(
            base_boards["B2"], base_fabs["B2"], b_x09, f_x09, 1,
            [(dx9 - 0.08, dy9 - 0.08, dx9 + 0.08, dy9 + 0.08), tuple(lb9)], "X-09 TOP GTO",
        ),
    }

    # =======================================================================
    # X-10 (D1 4L, 156c, 95 BOT): High-Pressure Multi-Defect Compound Board #2 (5 Heterogeneous TOP+BOT Defects!)
    #   1. U5 BOT SOP-8 U-notch+Pin-1 flipped 180 in .epcb2 + re-exported Gerber (delta-zero!)
    #   2. U13 TOP LGA-14 Pin-1 dots moved to opposite corner in GTO ONLY (Gerber ONLY)
    #   3. U17 BOT DFN-8 GBS solder-mask bridge across pins 6, 7, 8 (0.50mm pitch, Gerber ONLY)
    #   4. U6 BOT unique MSOP-8 CPL rotated +90 deg (0 -> 90.0 deg)
    #   5. U16 BOT unique TDFN-6 GBP 0% paste (Gerber ONLY)
    # =======================================================================
    x10 = _clone_base_to_v3_variant(base_paths["D1"], "x10_d1_compound_5defects")
    _mutate_footprint_silk_pin1(x10["project_dir"], "90cd6e0875ff4a3fa0ef09429beb3eda", "d1_u5_flip_180")  # BOT U5
    _assert_zero_collateral_labels(base_paths["D1"]["epcb"], x10["epcb"], [])
    _validate("x10", x10["project_dir"], "D1")
    _sync_gerber("x10", x10, "D1")
    # 2. U13 TOP LGA-14 has BOTH a small footprint dot (7.313, 34.724) and a large board Pin-1 dot (7.995, 34.413).
    #    Move BOTH to opposite bottom-left corner (~4.80, ~31.18) with guaranteed natural 3-dec dst_centers_mm (min_dist>=0.60mm)!
    x10_dst_x = _jitter_3dec(4.80, "x10_u13_dst_x")
    x10_dst_y = _jitter_3dec(31.18, "x10_u13_dst_y")
    x10_dx1 = _jitter_delta_3dec([7.313], x10_dst_x - 7.313, "x10_u13_dx1")
    x10_dy1 = _jitter_delta_3dec([34.724], x10_dst_y - 34.724, "x10_u13_dy1")
    x10_p1a = _gerber_translate_pin1_arcs(
        x10["gerber_zip"], ".gto", [(7.313, 34.724)], x10_dx1, x10_dy1, match_radius_mm=0.22
    )
    x10_dx2 = _jitter_delta_3dec([7.995], x10_dst_x - 7.995, "x10_u13_dx2")
    x10_dy2 = _jitter_delta_3dec([34.413], x10_dst_y - 34.413, "x10_u13_dy2")
    x10_p1 = _gerber_translate_pin1_arcs(
        x10["gerber_zip"], ".gto", [(7.995, 34.413)], x10_dx2, x10_dy2, match_radius_mm=0.28
    )
    x10_p1["moved_arcs"] += x10_p1a["moved_arcs"]
    x10_p1["dst_centers_mm"] = list(x10_p1a["dst_centers_mm"]) + list(x10_p1["dst_centers_mm"])
    # 3. U17 BOT DFN-8 GBS bridge across pins 6, 7, 8
    x10_br = _gerber_inject_solder_mask_bridge(x10["gerber_zip"], x10["epcb"], "U17", ["6", "7", "8"], "x10_u17_br")
    # 4. U6 BOT unique MSOP-8 CPL +90 deg (0 -> 90.0 deg)
    x10_cpl = _mutate_cpl_rotation(x10["cpl"], "U6", 90.0)
    # 5. U16 BOT unique TDFN-6 GBP 0% paste
    x10_gbp = _gerber_strip_component_paste(x10["gerber_zip"], x10["epcb"], "U16")
    _assert_gerber_parses_cleanly(x10["gerber_zip"], ["GTO", "GBO", "GBS", "GBP"])
    b_x10, f_x10 = _load(x10)
    u13_boxes = [(cx - 0.16, cy - 0.16, cx + 0.16, cy + 0.16) for cx, cy in x10_p1["dst_centers_mm"]]
    hygiene_log["X-10"] = {
        "u13_pin1_gerber": x10_p1,
        "u13_clearance": _assert_silk_clearance_and_zero_sidechannel(
            base_boards["D1"], base_fabs["D1"], b_x10, f_x10, 1, u13_boxes, "X-10 U13 GTO",
        ),
        "u17_mask_bridge": x10_br,
        "u6_unique_cpl": _assert_unique_package_cpl(b_x10, f_x10, "U6"),
        "u6_cpl_mut": x10_cpl,
        "u16_gbp_strip": x10_gbp,
    }

    # =======================================================================
    # X-11 .. X-14: N = 4 Clean Controls of Varying Complexity!
    #   X-11: Clean 2L (A1, 65c)
    #   X-12: Clean 4L (B2, 115c)
    #   X-13: Clean 4L 156c Dual-Sided (D1, 95 BOT)
    #   X-14: Clean Rev A -> Rev B (B1 4L: Rev A had 3 real defects, Rev B genuinely fixed ALL 3 in .epcb2 & Gerber!)
    # =======================================================================
    # Clone clean controls into v3_mutated/ so all task paths resolve cleanly inside this repo without modifying base/
    x11 = _clone_base_to_v3_variant(base_paths["A1"], "x11_a1_clean_2l")
    x12 = _clone_base_to_v3_variant(base_paths["B2"], "x12_b2_clean_4l")
    x13 = _clone_base_to_v3_variant(base_paths["D1"], "x13_d1_clean_4l_156c")
    x14a = _clone_base_to_v3_variant(base_paths["B1"], "x14_b1_clean_rev_a")
    _mutate_footprint_silk_pin1(x14a["project_dir"], "8e01f75d02c9429b9d41115b5b64ec72", "b1_u2_dot_opposite")
    _mutate_designator_silk_ambiguity(x14a["epcb"], "R1", "R2", (63.437, 15.743), (65.303, 16.827))
    _validate("x14_rev_a", x14a["project_dir"], "B1")
    _sync_gerber("x14_rev_a", x14a, "B1")
    _gerber_strip_component_paste(x14a["gerber_zip"], x14a["epcb"], "U1")
    x14b = _clone_base_to_v3_variant(base_paths["B1"], "x14_b1_clean_rev_b")  # Pure clean B1!

    # Sanity-check deterministic GTP/GBP 0% paste triggers on X-03 U17, X-08 U12, X-09 U4, X-10 U16
    for label, vp, expected_comp in [
        ("X-03", x03, "U17"),
        ("X-08", x08, "U12"),
        ("X-09", x09, "U4"),
        ("X-10", x10, "U16"),
    ]:
        b_chk, f_chk = _load(vp)
        rep_chk = run_checks(
            b_chk, fab=f_chk, profile="universal", select=["gerber.paste_coverage"], run_format_validate=False
        )
        zero_comps = {
            (it.get("metrics") or {}).get("component", "").upper()
            for it in rep_chk["findings"]
            if "0% solder paste" in str(it.get("message", ""))
        }
        assert expected_comp.upper() in zero_comps, f"{label}: expected 0% paste on {expected_comp}, got {zero_comps}"

    # Verify ZERO gerber.solder_mask_top/bottom regressions on Gerber-only mask bridge boards (pure vision!)
    for label, vp, base_bid in [("X-01", x01, "A1"), ("X-08", x08, "C1"), ("X-09", x09, "B2"), ("X-10", x10, "D1")]:
        b_chk, f_chk = _load(vp)
        r_base = run_checks(
            base_boards[base_bid], fab=base_fabs[base_bid], profile="universal",
            select=["gerber.solder_mask_top", "gerber.solder_mask_bottom"], run_format_validate=False,
        )
        r_mut = run_checks(
            b_chk, fab=f_chk, profile="universal",
            select=["gerber.solder_mask_top", "gerber.solder_mask_bottom"], run_format_validate=False,
        )
        assert len(r_mut["findings"]) <= len(r_base["findings"]), (
            f"{label}: solder_mask_bridge unexpectedly triggered under-coverage check!"
        )

    # =======================================================================
    # Render HD Visual Audit Gallery PNGs for ALL 14 Tasks (X-01.png .. X-14.png)
    # =======================================================================
    g_x01 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-01.png",
        [
            {"board": b_x01, "fab": f_x01, "source_mode": "gerber", "layers": "GTL:0.8,GTS:0.45,GTO:1.0,DRL:1.0", "focus_component": "U3", "margin_mm": 1.8, "scale": 130.0, "annotate": "pin1,pin_num,refdes", "title": "X-01 (A1) U3 Gerber-ONLY GTO Pin-1 Flipped"},
            {"board": b_x01, "fab": f_x01, "focus_component": "U1", "focus_bbox": (29.8, 5.8, 33.4, 8.2), "margin_mm": 0.4, "scale": 180.0, "diff_gerber_layer": "GTS", "annotate": "pin_num", "title": "X-01 (A1) U1 Gerber-ONLY GTS Bridge (Pins 2-4)"},
        ],
    )

    g_x02 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-02.png",
        [
            {"board": b_x02, "fab": f_x02, "source_mode": "gerber", "layers": "GBL:0.8,GBS:0.45,GBO:1.0,DRL:1.0", "flip_x": True, "focus_component": "U2", "margin_mm": 1.8, "scale": 125.0, "annotate": "pin1,pin_num,refdes", "title": "X-02 (B1) BOT U2 Gerber-ONLY GBO Pin-1 Flipped"},
            {"board": b_x02, "fab": f_x02, "source_mode": "gerber", "layers": "GBL:0.65,GBS:0.4,GBO:1.0,DRL:1.0", "flip_x": True, "focus_bbox": (51.8, 19.8, 57.2, 25.0), "margin_mm": 0.5, "scale": 125.0, "annotate": "refdes", "title": "X-02 (B1) BOT C12 Gerber-ONLY GBO Label on C7"},
        ],
    )

    g_x03 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-03.png",
        [
            {"board": b_x03, "fab": f_x03, "preset": "bottom_check", "flip_x": True, "focus_component": "U6", "margin_mm": 2.0, "scale": 110.0, "annotate": "pin1,pin_num,refdes,cpl_arrow", "title": "X-03 (D1) BOT Unique U6 MSOP-8 CPL 90 deg"},
            {"board": b_x03, "fab": f_x03, "flip_x": True, "focus_component": "U17", "margin_mm": 1.6, "scale": 140.0, "diff_gerber_layer": "GBP", "title": "X-03 (D1) BOT U17 DFN-8 0% GBP Paste XOR"},
        ],
    )

    g_x04 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-04.png",
        [
            {"board": b_x04, "fab": f_x04, "overlay": "return_path", "overlay_net": "P1_SS_RXA", "overlay_ref_net": "GND", "focus_bbox": (10.0, 2.0, 56.0, 27.2), "margin_mm": 0.5, "scale": 24.0, "title": "X-04 (B1) 4L L15 GND Split Severing P1_SS_RXA"},
            {"board": b_x04, "fab": f_x04, "source_mode": "gerber", "layers": "GBL:0.8,GBS:0.45,GBO:1.0,DRL:1.0", "flip_x": True, "focus_component": "U3", "margin_mm": 1.8, "scale": 130.0, "annotate": "pin1,pin_num,refdes", "title": "X-04 (B1) BOT U3 Gerber-ONLY GBO Pin-1 Flipped"},
        ],
    )

    g_x05 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-05.png",
        [
            {"board": b_x05, "fab": f_x05, "overlay": "ir_drop", "overlay_net": "VBUS", "overlay_current_a": 1.5, "overlay_voltage_v": 5.0, "focus_bbox": (36.0, 5.5, 53.0, 15.0), "margin_mm": 0.6, "scale": 65.0, "title": "X-05 (B2) 4L L15 VBUS Serpentine Choke (BLOCKER)"},
            {"board": b_x05, "fab": f_x05, "preset": "silk_check", "focus_component": "U4", "margin_mm": 2.0, "scale": 95.0, "annotate": "pin1,pin_num,refdes,cpl_arrow", "title": "X-05 (B2) TOP Unique U4 SOP-8 CPL 180 deg"},
        ],
    )

    g_x06 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-06.png",
        [
            {"board": b_x06b, "fab": f_x06b, "source_mode": "gerber", "layers": "GTL:0.8,GTS:0.45,GTO:1.0,DRL:1.0", "focus_component": "U4", "margin_mm": 1.8, "scale": 120.0, "annotate": "pin1,pin_num,refdes", "title": "X-06 (A1 Rev B) U4 GHOST FIX (Stale GTO!)"},
            {"board": b_x06b, "fab": f_x06b, "source_mode": "gerber", "layers": "GTL:0.8,GTS:0.45,GTO:1.0,DRL:1.0", "focus_component": "U3", "margin_mm": 1.8, "scale": 125.0, "annotate": "pin1,pin_num,refdes", "title": "X-06 (A1 Rev B) U3 Pin-1 UNFIXED"},
            {"board": b_x06b, "fab": f_x06b, "preset": "silk_check", "focus_component": "Q1", "margin_mm": 1.6, "scale": 165.0, "annotate": "pin1,pin_num,refdes,cpl_arrow", "title": "X-06 (A1 Rev B) Unique Q1 SOT-523-3 NEW CPL 180 deg"},
        ],
    )

    g_x07 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-07.png",
        [
            {"board": b_x07b, "fab": f_x07b, "source_mode": "gerber", "layers": "GBL:0.8,GBS:0.45,GBO:1.0,DRL:1.0", "flip_x": True, "focus_component": "U2", "margin_mm": 1.8, "scale": 125.0, "annotate": "pin1,pin_num,refdes", "title": "X-07 (B1 Rev B) BOT U2 GHOST FIX (Stale GBO!)"},
            {"board": b_x07b, "fab": f_x07b, "overlay": "return_path", "overlay_net": "UP_SS_TXA", "overlay_ref_net": "GND", "focus_bbox": (45.0, 2.0, 88.0, 27.2), "margin_mm": 0.5, "scale": 25.0, "title": "X-07 (B1 Rev B) NEW L15 Split on UP_SS_TXA"},
            {"board": b_x07b, "fab": f_x07b, "preset": "bottom_check", "flip_x": True, "focus_component": "U3", "margin_mm": 1.8, "scale": 125.0, "annotate": "pin1,pin_num,refdes,cpl_arrow", "title": "X-07 (B1 Rev B) BOT Unique U3 NEW CPL 0 deg"},
        ],
    )

    g_x08 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-08.png",
        [
            {"board": b_x08, "fab": f_x08, "preset": "silk_check", "focus_component": "U10", "margin_mm": 2.0, "scale": 95.0, "annotate": "pin1,pin_num,refdes,cpl_arrow", "title": "X-08 (C1) TOP Unique U10 SOIC-8 CPL 270 deg"},
            {"board": b_x08, "fab": f_x08, "focus_component": "U8", "margin_mm": 1.6, "scale": 95.0, "diff_gerber_layer": "GTS", "annotate": "pin_num", "title": "X-08 (C1) TOP U8 GTS Bridge (Pins 3-5)"},
            {"board": b_x08, "fab": f_x08, "focus_component": "U12", "margin_mm": 1.8, "scale": 95.0, "diff_gerber_layer": "GTP", "title": "X-08 (C1) TOP U12 TSSOP-8 0% GTP Paste XOR"},
        ],
    )

    g_x09 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-09.png",
        [
            {"board": b_x09, "fab": f_x09, "source_mode": "gerber", "layers": "GTL:0.65,GTS:0.4,GTO:1.0,DRL:1.0", "focus_bbox": (40.0, 25.5, 45.2, 31.2), "margin_mm": 0.4, "scale": 135.0, "annotate": "refdes", "title": "X-09 (B2) C10 Gerber-ONLY GTO Label on C9"},
            {"board": b_x09, "fab": f_x09, "focus_bbox": (34.4, 28.1, 37.3, 30.3), "margin_mm": 0.3, "scale": 200.0, "diff_gerber_layer": "GTS", "annotate": "pin_num", "title": "X-09 (B2) U1 GTS Bridge (Pins 22-24 XI/XO/GND)"},
            {"board": b_x09, "fab": f_x09, "source_mode": "gerber", "layers": "GTL:0.8,GTS:0.45,GTO:1.0,DRL:1.0", "focus_component": "U2", "margin_mm": 1.6, "scale": 125.0, "annotate": "pin1,pin_num,refdes", "title": "X-09 (B2) U2 Gerber-ONLY GTO Pin-1 Flipped"},
            {"board": b_x09, "fab": f_x09, "preset": "silk_check", "focus_component": "U3", "margin_mm": 1.8, "scale": 120.0, "annotate": "pin1,pin_num,refdes,cpl_arrow", "title": "X-09 (B2) Unique U3 SOT-23-6 CPL 0 deg"},
            {"board": b_x09, "fab": f_x09, "focus_component": "U4", "margin_mm": 1.8, "scale": 90.0, "diff_gerber_layer": "GTP", "title": "X-09 (B2) U4 SOP-8 0% GTP Paste XOR"},
        ],
    )

    g_x10 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-10.png",
        [
            {"board": b_x10, "fab": f_x10, "preset": "bottom_check", "flip_x": True, "focus_component": "U5", "margin_mm": 1.8, "scale": 95.0, "annotate": "pin1,pin_num,refdes", "title": "X-10 (D1) BOT U5 U-Notch+Pin-1 Flipped 180"},
            {"board": b_x10, "fab": f_x10, "source_mode": "gerber", "layers": "GTL:0.8,GTS:0.45,GTO:1.0,DRL:1.0", "focus_component": "U13", "margin_mm": 1.8, "scale": 130.0, "annotate": "pin1,pin_num,refdes", "title": "X-10 (D1) TOP U13 Gerber-ONLY GTO Pin-1"},
            {"board": b_x10, "fab": f_x10, "flip_x": True, "focus_component": "U17", "margin_mm": 1.2, "scale": 155.0, "diff_gerber_layer": "GBS", "annotate": "pin_num", "title": "X-10 (D1) BOT U17 GBS Bridge (Pins 6-8)"},
            {"board": b_x10, "fab": f_x10, "preset": "bottom_check", "flip_x": True, "focus_component": "U6", "margin_mm": 1.8, "scale": 110.0, "annotate": "pin1,pin_num,refdes,cpl_arrow", "title": "X-10 (D1) BOT Unique U6 MSOP-8 CPL 90 deg"},
            {"board": b_x10, "fab": f_x10, "flip_x": True, "focus_component": "U16", "margin_mm": 1.4, "scale": 145.0, "diff_gerber_layer": "GBP", "title": "X-10 (D1) BOT U16 TDFN-6 0% GBP Paste XOR"},
        ],
    )

    b_x11, f_x11 = _load(x11)
    g_x11 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-11.png",
        [
            {"board": b_x11, "fab": f_x11, "preset": "top_check", "scale": 24.0, "title": "X-11 (A1 Clean Control 2L) TOP Overview"},
            {"board": b_x11, "fab": f_x11, "source_mode": "gerber", "layers": "GTL:0.8,GTS:0.45,GTO:1.0,DRL:1.0", "focus_component": "U3", "margin_mm": 1.8, "scale": 120.0, "annotate": "pin1,refdes", "title": "X-11 (A1 Clean Control) U3 Pin-1 Verified"},
        ],
    )

    b_x12, f_x12 = _load(x12)
    g_x12 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-12.png",
        [
            {"board": b_x12, "fab": f_x12, "preset": "top_check", "scale": 18.0, "title": "X-12 (B2 Clean Control 4L) TOP Overview"},
            {"board": b_x12, "fab": f_x12, "overlay": "ir_drop", "overlay_net": "VBUS", "overlay_current_a": 1.5, "overlay_voltage_v": 5.0, "focus_bbox": (36.0, 5.5, 53.0, 15.0), "margin_mm": 0.6, "scale": 65.0, "title": "X-12 (B2 Clean Control) VBUS 13.3mV OK"},
        ],
    )

    b_x13, f_x13 = _load(x13)
    g_x13 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-13.png",
        [
            {"board": b_x13, "fab": f_x13, "preset": "top_check", "scale": 24.0, "title": "X-13 (D1 Clean Control 156c) TOP Overview"},
            {"board": b_x13, "fab": f_x13, "preset": "bottom_check", "flip_x": True, "scale": 24.0, "title": "X-13 (D1 Clean Control 156c) BOT Overview"},
        ],
    )

    b_x14b, f_x14b = _load(x14b)
    g_x14 = _render_gallery_panels(
        V3_GALLERY_DIR / "X-14.png",
        [
            {"board": b_x14b, "fab": f_x14b, "source_mode": "gerber", "layers": "GBL:0.8,GBS:0.45,GBO:1.0,DRL:1.0", "flip_x": True, "focus_component": "U2", "margin_mm": 1.8, "scale": 120.0, "annotate": "pin1,refdes", "title": "X-14 (B1 Clean Rev B) BOT U2 FIXED in GBO"},
            {"board": b_x14b, "fab": f_x14b, "focus_component": "U1", "margin_mm": 1.8, "scale": 70.0, "diff_gerber_layer": "GTP", "title": "X-14 (B1 Clean Rev B) U1 GTP Paste FIXED"},
            {"board": b_x14b, "fab": f_x14b, "overlay": "return_path", "overlay_net": "UP_SS_TXA", "overlay_ref_net": "GND", "focus_bbox": (45.0, 2.0, 88.0, 27.2), "margin_mm": 0.5, "scale": 24.0, "title": "X-14 (B1 Clean Rev B) L15 GND Continuous OK"},
        ],
    )

    # =======================================================================
    # Assemble 14 Zero-Hint Tasks JSON & Isolated Ground Truth JSON
    # =======================================================================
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
            "X-01", "T3-V", "gerber_stealth", "A1", "jlc-2l-std", x01, None,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U3"},
                {"rule_id": "gerber.solder_mask_bridge", "component": "U1"},
            ],
            "A1 (2L 65c, Gerber-only): TOP U3 GTO Pin-1 dot flipped opposite + TOP U1 GTS solder-mask bridge across pins 2-4 (.epcb2 unmodified)",
            g_x01,
        ),
        (
            "X-02", "T3-V", "gerber_stealth", "B1", "jlc-4l-std", x02, None,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U2"},
                {"rule_id": "visual.silk_attribution_ambiguity", "component": "C12"},
            ],
            "B1 (4L 89c 56 BOT, Gerber-only): BOT U2 GBO Pin-1 dot flipped opposite + BOT C12 GBO vector strokes shifted onto C7 (.epcb2 unmodified)",
            g_x02,
        ),
        (
            "X-03", "T3-V", "isolated_cpl_and_gerber", "D1", "jlc-4l-std", x03, None,
            "FAIL",
            [
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "U6"},
                {"rule_id": "gerber.paste_coverage", "component": "U17"},
            ],
            "D1 (4L 156c 95 BOT): BOT unique-package U6 MSOP-8 CPL +90 deg (0->90) + BOT U17 DFN-8 0% real Gerber GBP paste",
            g_x03,
        ),
        (
            "X-04", "T3-V", "physics_4l_cross", "B1", "jlc-4l-std", x04, None,
            "FAIL",
            [
                {
                    "rule_id": "physics.return_path_split",
                    "component": "P1_SS_RXA",
                    "accepted_targets": ["P1_SS_RXA", "P1_SS_RXB", "P1_SS_TXA", "P1_SS_TXB", "P2_SS_RXA", "P2_SS_RXB", "P2_SS_TXA", "P2_SS_TXB"],
                },
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U3"},
            ],
            "B1 (4L 89c): L15 inner GND plane severed under USB3 SuperSpeed P1/P2_SS_* (BLOCKER) + BOT U3 Gerber-only GBO Pin-1 flip",
            g_x04,
        ),
        (
            "X-05", "T3-V", "physics_4l_cross", "B2", "jlc-4l-std", x05, None,
            "FAIL",
            [
                {"rule_id": "physics.ir_drop_thermal", "component": "VBUS"},
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "U4"},
            ],
            "B2 (4L 115c): L15+L16 VBUS serpentine narrow-neck choke (BLOCKER IR-drop >=95mV @1.5A across 0.10-0.20mm pitches) + TOP unique-package U4 SOP-8 CPL +90 deg (90->180)",
            g_x05,
        ),
        (
            "X-06", "T3-V", "fake_fix_regression", "A1", "jlc-2l-std", x06a, x06b,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U3"},
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U4"},
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "Q1"},
            ],
            "A1 Rev A->B: U1 GTP paste TRUE FIX, U4 Pin-1 GHOST FIX (fixed in .epcb2 ONLY, stale Rev A GTO retained!), U3 Pin-1 UNFIXED, NEW unique Q1 SOT-523-3 CPL +90 deg (90->180)",
            g_x06,
        ),
        (
            "X-07", "T3-V", "fake_fix_regression", "B1", "jlc-4l-std", x07a, x07b,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U2"},
                {
                    "rule_id": "physics.return_path_split",
                    "component": "UP_SS_TXA",
                    "accepted_targets": ["UP_SS_TXA", "UP_SS_TXB", "UP_SS_RXA", "UP_SS_RXB"],
                },
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "U3"},
            ],
            "B1 4L Rev A->B: U1 GTP & R1 silk TRUE FIX, BOT U2 Pin-1 GHOST FIX (stale Rev A GBO!), NEW L15 GND split on UP_SS_* (BLOCKER), NEW BOT unique U3 CPL +90 deg",
            g_x07,
        ),
        (
            "X-08", "T3-V", "isolated_cpl_and_gerber", "C1", "jlc-4l-std", x08, None,
            "FAIL",
            [
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "U10"},
                {"rule_id": "gerber.solder_mask_bridge", "component": "U8"},
                {"rule_id": "gerber.paste_coverage", "component": "U12"},
            ],
            "C1 (4L 93c 200W, 258 thermal vias): TOP unique U10 SOIC-8 CPL +90 deg + TOP U8 GTS solder-mask bridge (pins 3-5) + TOP U12 TSSOP-8 0% GTP paste",
            g_x08,
        ),
        (
            "X-09", "T3-V", "compound_high_pressure", "B2", "jlc-4l-std", x09, None,
            "FAIL",
            [
                {"rule_id": "visual.silk_attribution_ambiguity", "component": "C10"},
                {"rule_id": "gerber.solder_mask_bridge", "component": "U1"},
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U2"},
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "U3"},
                {"rule_id": "gerber.paste_coverage", "component": "U4"},
            ],
            "B2 (4L 115c, 5-defect compound): C10 GTO label on C9 + U1 GTS bridge (pins 22-24 XI/XO/GND) + U2 GTO Pin-1 flip + unique U3 CPL +90 deg + U4 0% GTP paste",
            g_x09,
        ),
        (
            "X-10", "T3-V", "compound_high_pressure", "D1", "jlc-4l-std", x10, None,
            "FAIL",
            [
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U5"},
                {"rule_id": "visual.silk_pin1_mismatch", "component": "U13"},
                {"rule_id": "gerber.solder_mask_bridge", "component": "U17"},
                {"rule_id": "visual.polarity_cpl_mismatch", "component": "U6"},
                {"rule_id": "gerber.paste_coverage", "component": "U16"},
            ],
            "D1 (4L 156c 95 BOT, 5-defect TOP+BOT compound): BOT U5 Pin-1 180 flip + TOP U13 GTO Pin-1 flip + BOT U17 GBS bridge (pins 6-8) + BOT unique U6 CPL +90 deg + BOT U16 0% GBP paste",
            g_x10,
        ),
        (
            "X-11", "T3-N", "clean_control", "A1", "jlc-2l-std", x11, None,
            "PASS", [],
            "A1 (2L 65c unmodified clean control): 0 defects -> PASS, findings=[]",
            g_x11,
        ),
        (
            "X-12", "T3-N", "clean_control", "B2", "jlc-4l-std", x12, None,
            "PASS", [],
            "B2 (4L 115c unmodified clean control): 0 defects -> PASS, findings=[]",
            g_x12,
        ),
        (
            "X-13", "T3-N", "clean_control", "D1", "jlc-4l-std", x13, None,
            "PASS", [],
            "D1 (4L 156c 95 BOT unmodified clean control): 0 defects -> PASS, findings=[]",
            g_x13,
        ),
        (
            "X-14", "T3-N", "clean_rev_control", "B1", "jlc-4l-std", x14a, x14b,
            "PASS", [],
            "B1 (4L 89c Rev A->B clean true-fix control): all 3 Rev A defects genuinely fixed in BOTH .epcb2 and Gerber.zip -> PASS, findings=[]",
            g_x14,
        ),
    ]

    tasks: List[Dict[str, Any]] = []
    gt_map: Dict[str, Any] = {}
    for tid, tier, cat, bid, prof, vp, vp_b, verdict, findings, mut_desc, gal_png in specs:
        t_rec: Dict[str, Any] = {
            "task_id": tid,
            "tier": tier,
            "category": cat,
            "board_id": bid,
            "board_slug": by_id[bid]["slug"],
            "title": f"Pre-Tapeout Final Sign-Off Audit ({tid})",
            "profile": prof,
            "board_paths": _pack_paths(vp),
            "prompt": UNIFIED_V3_ZERO_HINT_PROMPT,
            "expected_answer_fields": {},
        }
        if vp_b is not None:
            t_rec["compare_board_paths"] = _pack_paths(vp_b)
        tasks.append(t_rec)

        gt_map[tid] = {
            "task_id": tid,
            "tier": tier,
            "category": cat,
            "board_id": bid,
            "mutated": tier != "T3-N",
            "has_rev_b": vp_b is not None,
            "mutation_desc": mut_desc,
            "profile": prof,
            "board_verdict": verdict,
            "findings": findings,
            "answers": {},
            "required_tools_g1": ["summary", "check"],
            "required_tools_g2": ["view"],
            "audit_gallery_png": gal_png,
        }

    V3_TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    V3_GT_PATH.parent.mkdir(parents=True, exist_ok=True)
    V3_TASKS_PATH.write_text(
        json.dumps(
            {
                "benchmark": "eprj3-lens-bench-v3-extreme",
                "version": "3.0-extreme",
                "task_count": len(tasks),
                "clean_control_count": sum(1 for g in gt_map.values() if g["tier"] == "T3-N"),
                "design_principles": [
                    "Zero-hint full-board blind sign-off audit across 14 real OSHWHub 2L/4L boards (N=4 clean controls)",
                    "Single-variable pure-vision ablation: BOTH G1 and G2 use the unified external vault/proxy CLI (lens_v3.py) with G1 having full structured summary/check/slice/physics/cpl and G2 adding ONLY view",
                    "Gerber-only stealth defects (.epcb2 untouched) forcing real manufacturing Gerber inspection (GTO/GBO/GTS/GBS/GTP/GBP)",
                    "Isolated unique-package CPL polarity inversions (zero same-footprint siblings, programmatically asserted)",
                    "Compound fake-fix Rev A->B regressions with source-only ghost fixes + clean Rev A->B true-fix control",
                    "4-layer inner-plane return-path split & VBUS power choke physics + visual cross-tasks (delta-zero validated & Gerber re-exported)",
                    "High-pressure 5-defect multi-side compound boards expressly engineered to defeat early-stopping",
                ],
                "tasks": tasks,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    family_counts = Counter(f["rule_id"] for g in gt_map.values() for f in g["findings"])
    V3_GT_PATH.write_text(
        json.dumps(
            {
                "benchmark": "eprj3-lens-bench-v3-extreme",
                "version": "3.0-extreme",
                "task_count": len(gt_map),
                "clean_control_count": sum(1 for g in gt_map.values() if g["tier"] == "T3-N"),
                "total_gt_defects": sum(len(g["findings"]) for g in gt_map.values()),
                "defect_family_counts": dict(sorted(family_counts.items())),
                "ground_truth": gt_map,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    build_manifest = {
        "benchmark": "eprj3-lens-bench-v3-extreme",
        "version": "3.0-extreme",
        "base_dir_used": str(resolved_base_dir),
        "task_count": len(tasks),
        "clean_control_count": sum(1 for g in gt_map.values() if g["tier"] == "T3-N"),
        "total_gt_defects": sum(len(g["findings"]) for g in gt_map.values()),
        "defect_family_counts": dict(sorted(family_counts.items())),
        "validations": validations,
        "reexports": reexports,
        "hygiene": hygiene_log,
        "gallery_pngs": [str((BENCH_ROOT / g["audit_gallery_png"]).resolve()) for g in gt_map.values()],
    }
    V3_MANIFEST_PATH.write_text(json.dumps(build_manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    summary = {
        "tasks_path": str(V3_TASKS_PATH),
        "gt_path": str(V3_GT_PATH),
        "manifest_path": str(V3_MANIFEST_PATH),
        "task_count": len(tasks),
        "clean_control_count": build_manifest["clean_control_count"],
        "total_gt_defects": build_manifest["total_gt_defects"],
        "defect_family_counts": build_manifest["defect_family_counts"],
        "validations_passed": sum(1 for v in validations.values() if not v.get("failed")),
        "validations_total": len(validations),
        "reexported_gerbers": len(reexports),
        "gallery_dir": str(V3_GALLERY_DIR),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build eprj3-lens-bench v3-Extreme 14-task blind audit suite.")
    parser.add_argument("--base-dir", type=Path, default=None, help="Read-only OSHWHub base boards directory.")
    parser.add_argument("--no-validate", action="store_true")
    parser.add_argument("--no-reexport-gerber", action="store_true")
    args = parser.parse_args(argv)
    build_v3_extreme_suite(
        base_dir=args.base_dir,
        validate=not args.no_validate,
        reexport_gerber=not args.no_reexport_gerber,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
