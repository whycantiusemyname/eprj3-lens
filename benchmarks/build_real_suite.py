"""Assemble the 24-task real-board benchmark suite from the 5 locally cached & lceda-pro-exported
OSHWHub EasyEDA Pro projects (`benchmarks/real_suite_cache/base/`).

Outputs:
  - benchmarks/tasks/real_tasks.json             (24 blind tasks; zero ground truth)
  - benchmarks/answer_key/real_ground_truth.json (isolated deterministic ground truth)
  - benchmarks/real_suite_cache/mutated/         (local single-point mutations; .gitignored)
  - benchmarks/real_suite_cache/audit_gallery/   (HD microscope review PNGs for T3-V & T3-N; .gitignored)
  - benchmarks/REAL_BENCHMARK_REVIEW.md          (human-readable task-by-task review sheet)

Every mutated .epcb2 file is strictly verified with `lceda-pro format validate`.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image
from shapely.geometry import Point

from eprj3_lens.parsers import load_fab_pack, parse_eprj3
from eprj3_lens.parsers.eprj3 import MIL_TO_MM
from eprj3_lens.physics import (
    RailConfig,
    ReturnPathSpec,
    StackupConfig,
    analyze_return_path,
    auto_detect_signal_and_ref_layers,
    evaluate_all_decoupling_loops,
    infer_rail_ports,
    solve_rail_ir_drop,
    sweep_copper_weights,
)
from eprj3_lens.renderer import RenderOptions, render_board_view
from eprj3_lens.rules import run_checks
from eprj3_lens.spatial import pad_to_polygon

from .board_builder import MM_TO_MIL, _rec
from .export_real_boards import _close_session, _invoke_js, _open_headless
from .mutate_board import (
    _find_max_e_id,
    _find_max_ticket_in_pcb_section,
    _insert_record_cleanly,
    mutate_external_eprj3,
    validate_eprj3_files,
)

BENCH_ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = BENCH_ROOT / "boards_manifest.json"
REAL_CACHE = BENCH_ROOT / "real_suite_cache"
BASE_DIR = REAL_CACHE / "base"
MUTATED_DIR = REAL_CACHE / "mutated"
GALLERY_DIR = REAL_CACHE / "audit_gallery"
REAL_TASKS_PATH = BENCH_ROOT / "tasks" / "real_tasks.json"
REAL_GT_PATH = BENCH_ROOT / "answer_key" / "real_ground_truth.json"
REVIEW_MD_PATH = BENCH_ROOT / "REAL_BENCHMARK_REVIEW.md"


def _resolve_base_board(entry: Dict[str, Any]) -> Dict[str, Path]:
    slug = entry["slug"]
    bdir = BASE_DIR / slug
    meta = json.loads((bdir / "export_baseline.json").read_text(encoding="utf-8"))
    target_pcb_name = meta["chosen_pcb"]["name"]
    target_board_name = str(entry.get("target_board_name") or "").strip()
    epcbs = sorted((bdir / "eprj3").rglob("*.epcb2"))
    chosen_epcb = next((p for p in epcbs if p.stem == target_pcb_name), epcbs[0])
    proj_dir = chosen_epcb.parent.parent if chosen_epcb.parent.name.lower() == "pcb" else chosen_epcb.parent
    eschs = sorted(proj_dir.rglob("*.esch2"))
    board_eschs = [p for p in eschs if target_board_name and target_board_name in p.parent.name]
    if board_eschs:
        # Prefer the main MCU/top sheet if present (e.g. SF32LB52-MOD-1.esch2), else first in matched board sch dir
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


def _clone_base_to_variant(bp: Dict[str, Path], variant_name: str) -> Dict[str, Path]:
    dst = MUTATED_DIR / variant_name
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


def _reexport_gerber_zip_via_lceda(project_dir: Path, target_pcb_stem: str, out_gerber_zip: Path) -> Dict[str, Any]:
    """Re-export an authentic Gerber.zip from a mutated .eprj3 project using local headless `lceda-pro`.

    Uses a clean temporary single-PCB copy (stripped of duplicate upstream sch/ sheets) so multi-board
    projects like D1 export cleanly without DUPLICATE_DOCUMENT_FILE errors, then destroys the headless session.
    """
    with tempfile.TemporaryDirectory(prefix="eprj3_reexport_") as td:
        td_path = Path(td)
        tmp_proj = td_path / "proj"
        shutil.copytree(project_dir, tmp_proj)
        # Keep only the target PCB inside tmp_proj/pcb so headless open never hits duplicate sch UUIDs
        shutil.rmtree(tmp_proj / "sch", ignore_errors=True)
        pcb_dir = tmp_proj / "pcb"
        if pcb_dir.is_dir():
            for ep in list(pcb_dir.glob("*.epcb2")):
                if ep.stem != target_pcb_stem:
                    ep.unlink()
        eprj3_files = sorted(tmp_proj.glob("*.eprj3"))
        if not eprj3_files:
            raise RuntimeError(f"No .eprj3 manifest found under {tmp_proj}")
        sid = _open_headless(eprj3_files[0])
        try:
            js = r"""
const { targetPcbStem, fabDir } = __CLI__.args;
let pcbs = [];
for (let i = 0; i < 45; i++) {
  try {
    pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
    if (pcbs.length > 0) break;
  } catch (e) {}
  await new Promise(r => setTimeout(r, 400));
}
if (!pcbs.length) throw new Error('No PCBs found in project');
const norm = s => String(s || '').trim().toLowerCase();
const p = pcbs.find(x => norm(x.name) === norm(targetPcbStem))
  || pcbs.find(x => norm(x.name).includes(norm(targetPcbStem)))
  || pcbs[0];
const tab = await eda.dmt_EditorControl.openDocument(p.uuid);
if (!tab) throw new Error('Failed to open PCB ' + p.name);
if (eda.dmt_EditorControl.waitForDocumentReady) {
  await eda.dmt_EditorControl.waitForDocumentReady(tab);
}
await new Promise(r => setTimeout(r, 1200));
const gf = await eda.pcb_ManufactureData.getGerberFile('Gerber');
if (!gf) throw new Error('getGerberFile returned undefined');
const ok = await eda.sys_FileSystem.saveFileToFileSystem(fabDir + '\\Gerber.zip', gf);
return { pcb: p.name, ok };
"""
            res = _invoke_js(
                sid,
                js,
                {"targetPcbStem": target_pcb_stem, "fabDir": str(td_path)},
                timeout_ms=150000,
            )
            exported_zip = td_path / "Gerber.zip"
            if not exported_zip.is_file() or exported_zip.stat().st_size == 0:
                raise RuntimeError(f"lceda-pro did not produce Gerber.zip: {res}")
            out_gerber_zip.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(exported_zip, out_gerber_zip)
            return {"pcb": res.get("pcb"), "size_bytes": out_gerber_zip.stat().st_size}
        finally:
            _close_session(sid)


def _inject_vias_on_component_pads(epcb_path: Path, targets: Sequence[Tuple[str, str]]) -> List[Dict[str, Any]]:
    """Inject valid VIA records directly onto specified (designator, pin_num) non-EPAD pads with native e<N> IDs."""
    board = parse_eprj3(epcb_path)
    # Read PCB canvas origin to convert board-space coords back to raw .epcb2 mil coords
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

    max_t, ins_idx = _find_max_ticket_in_pcb_section(raw_lines)
    max_e = _find_max_e_id(raw_lines)
    injected: List[Dict[str, Any]] = []
    for k, (des, pin) in enumerate(targets):
        pad = next(
            (p for p in board.pads if p.designator.upper() == des.upper() and str(p.pin_num) == str(pin)),
            None,
        )
        if pad is None:
            pad = next(p for p in board.pads if p.designator.upper() == des.upper() and not p.is_epad)
        vx_raw = (pad.cx + ox_mm) * MM_TO_MIL
        vy_raw = (pad.cy + oy_mm) * MM_TO_MIL
        via_line = _rec(
            {"type": "VIA", "ticket": max_t + 1 + k, "id": f"e{max_e + 1 + k}"},
            {
                "partitionId": "",
                "groupId": 0,
                "netName": pad.net or "GND",
                "ruleName": "",
                "centerX": round(vx_raw, 3),
                "centerY": round(vy_raw, 3),
                "holeDiameter": round(0.25 * MM_TO_MIL, 3),
                "viaDiameter": round(0.50 * MM_TO_MIL, 3),
                "viaType": "NORMAL",
                "topSolderExpansion": None,
                "bottomSolderExpansion": None,
                "locked": False,
                "unusedInnerLayers": [],
                "propagationDelay": 0,
            },
        )
        _insert_record_cleanly(raw_lines, ins_idx + k, via_line)
        injected.append({"component": pad.designator, "pin": pad.pin_num, "xy_mm": [round(pad.cx, 3), round(pad.cy, 3)]})

    with epcb_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(raw_lines) + "\n")
    return injected


def _mutate_cpl_rotation(cpl_path: Path, designator: str, delta_deg: float) -> Dict[str, Any]:
    raw_text = cpl_path.read_text(encoding="utf-8-sig")
    first_line = raw_text.splitlines()[0]
    delim = "\t" if "\t" in first_line and first_line.count("\t") > first_line.count(",") else ","
    rows = list(csv.DictReader(raw_text.splitlines(), delimiter=delim))
    fieldnames = list(rows[0].keys())
    des_col = next(c for c in fieldnames if "designator" in c.lower())
    rot_col = next(c for c in fieldnames if "rot" in c.lower())

    info: Dict[str, Any] = {}
    for r in rows:
        if r[des_col].strip().strip('"').upper() == designator.upper():
            old_val = float(str(r[rot_col]).strip().strip('"').replace("deg", "") or 0.0)
            new_val = (old_val + delta_deg) % 360.0
            r[rot_col] = f"{new_val:.1f}"
            info = {"component": designator, "old_rotation": old_val, "new_rotation": new_val, "delta_deg": delta_deg}
            break
    if not info:
        raise ValueError(f"Designator {designator} not found in {cpl_path}")

    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames, delimiter=delim, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    cpl_path.write_text(buf.getvalue(), encoding="utf-8", newline="\n")
    return info


def _mutate_footprint_silk_pin1(project_dir: Path, fp_uuid: str, mode: str) -> Dict[str, Any]:
    """Mutate a single-owner footprint's silkscreen (L3) Pin-1 indicator in BOTH .epcb2 and synced .esch2 files.

    Leaves CPL.csv, pad geometry, and component rotation 100% untouched (0 DRC, 0 pad overlap, 0 ghost-writeback).
    """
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
                if mode == "d1_u5_flip_180" and rec_id in {"e19", "e20", "e21", "e24", "e25"} and isinstance(path, list):
                    # Pure 180-deg rotation (x, y) -> (-x, -y) of U5 SOP-8 end bars, U-notch ARC, and Pin-1 CIRCLE dot
                    if path and path[0] == "CIRCLE" and len(path) >= 4:
                        body["path"] = ["CIRCLE", round(-float(path[1]), 3), round(-float(path[2]), 3), path[3]]
                    elif len(path) == 5 and path[2] == "L":
                        body["path"] = [
                            round(-float(path[0]), 3),
                            round(-float(path[1]), 3),
                            "L",
                            round(-float(path[3]), 3),
                            round(-float(path[4]), 3),
                        ]
                    elif len(path) == 6 and path[2] == "ARC":
                        body["path"] = [
                            round(-float(path[0]), 3),
                            round(-float(path[1]), 3),
                            "ARC",
                            path[3],
                            round(-float(path[4]), 3),
                            round(-float(path[5]), 3),
                        ]
                    line = _rec(head, body)
                    file_changed = True
                    mutated_records += 1
                elif mode == "b1_u2_dot_opposite" and rec_id == "e13" and isinstance(path, list) and path and path[0] == "CIRCLE":
                    # Move QFN-20 Pin-1 silkscreen circle dot to the exact opposite diagonal corner
                    body["path"] = ["CIRCLE", round(-float(path[1]), 3), round(-float(path[2]), 3), path[3]]
                    line = _rec(head, body)
                    file_changed = True
                    mutated_records += 1
            out_lines.append(line)

        if file_changed:
            with fpath.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(out_lines) + "\n")
            updated_files.append(fpath.name)

    if mutated_records == 0:
        raise RuntimeError(f"Footprint silkscreen mutation '{mode}' matched 0 records for {fp_uuid}")
    return {"fp_uuid": fp_uuid, "mode": mode, "mutated_records": mutated_records, "updated_files": updated_files}


def _mutate_designator_silk_ambiguity(
    epcb_path: Path,
    ambiguous_des: str,
    target_neighbor: str,
    new_ambiguous_xy_mm: Tuple[float, float],
    new_neighbor_xy_mm: Tuple[float, float],
) -> Dict[str, Any]:
    """Shift visible Designator ATTR silkscreen positions clear of pads to create attribution ambiguity."""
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

    moved = {}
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
                    if val.upper() == ambiguous_des.upper():
                        body["x"] = round((new_ambiguous_xy_mm[0] + ox_mm) * MM_TO_MIL, 3)
                        body["y"] = round((new_ambiguous_xy_mm[1] + oy_mm) * MM_TO_MIL, 3)
                        body["valueVisible"] = True
                        moved[val] = list(new_ambiguous_xy_mm)
                        line = _rec(head, body)
                    elif val.upper() == target_neighbor.upper():
                        body["x"] = round((new_neighbor_xy_mm[0] + ox_mm) * MM_TO_MIL, 3)
                        body["y"] = round((new_neighbor_xy_mm[1] + oy_mm) * MM_TO_MIL, 3)
                        body["valueVisible"] = True
                        moved[val] = list(new_neighbor_xy_mm)
                        line = _rec(head, body)
            except json.JSONDecodeError:
                pass
        out_lines.append(line)

    with epcb_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out_lines) + "\n")
    return moved


def _strip_component_from_gerber_gtp(gerber_zip: Path, epcb_path: Path, designator: str) -> Dict[str, Any]:
    """Remove all flashes/regions inside `designator`'s bbox from real Gerber GTP inside Gerber.zip."""
    board = parse_eprj3(epcb_path)
    comp = board.components[designator]
    x0, y0, x1, y1 = comp.bbox
    pad_box = (x0 - 0.35, y0 - 0.35, x1 + 0.35, y1 + 0.35)

    with zipfile.ZipFile(gerber_zip, "r") as zin:
        entries = {n: zin.read(n) for n in zin.namelist()}

    gtp_name = next(n for n in entries if n.lower().endswith(".gtp"))
    gtp_text = entries[gtp_name].decode("utf-8", errors="replace")

    # EasyEDA Pro GTP uses 4.5 mm format (%FSLAX45Y45*%): filter out D03 flashes whose (X,Y) fall in pad_box
    import re
    cx, cy = 0.0, 0.0
    removed = 0
    kept_lines: List[str] = []
    for raw in gtp_text.splitlines():
        mx = re.search(r"X(-?\d+)", raw)
        my = re.search(r"Y(-?\d+)", raw)
        if mx:
            cx = int(mx.group(1)) / 100000.0
        if my:
            cy = int(my.group(1)) / 100000.0
        if "D03*" in raw and (pad_box[0] <= cx <= pad_box[2] and pad_box[1] <= cy <= pad_box[3]):
            removed += 1
            continue
        kept_lines.append(raw)

    entries[gtp_name] = ("\n".join(kept_lines) + "\n").encode("utf-8")
    with zipfile.ZipFile(gerber_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for n, blob in entries.items():
            zout.writestr(n, blob)
    return {"gtp_layer": gtp_name, "component": designator, "flashes_removed": removed}


def _rel(p: Path) -> str:
    return p.relative_to(BENCH_ROOT).as_posix()


def build_real_benchmark_suite(validate: bool = True, reexport_gerber: bool = True) -> Dict[str, Any]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    by_id = {b["id"]: b for b in manifest["boards"]}
    base_paths = {bid: _resolve_base_board(entry) for bid, entry in by_id.items()}

    if MUTATED_DIR.exists():
        shutil.rmtree(MUTATED_DIR)
    MUTATED_DIR.mkdir(parents=True, exist_ok=True)
    if GALLERY_DIR.exists():
        shutil.rmtree(GALLERY_DIR)
    GALLERY_DIR.mkdir(parents=True, exist_ok=True)

    # Load all 5 base boards + fab packs once
    base_boards = {bid: parse_eprj3(bp["epcb"]) for bid, bp in base_paths.items()}
    base_fabs = {
        bid: load_fab_pack(bp["gerber_zip"], bom_path=bp["bom"], cpl_path=bp["cpl"])
        for bid, bp in base_paths.items()
    }

    # -----------------------------------------------------------------------
    # Create all 9 real-board mutated variants:
    #   - Strictly validate 0 new errors & 0 new warnings vs unmodified base!
    #   - Re-export authentic Gerber.zip via local lceda-pro for all .epcb2 mutations!
    # -----------------------------------------------------------------------
    variants: Dict[str, Dict[str, Path]] = {}
    mut_validations: Dict[str, Any] = {}
    reexport_logs: Dict[str, Any] = {}

    def _check_val(name: str, proj_dir: Path, base_bid: str) -> None:
        if validate:
            v = validate_eprj3_files(proj_dir, baseline_root=base_paths[base_bid]["project_dir"])
            mut_validations[name] = v
            if v.get("validated") and v.get("failed"):
                raise RuntimeError(f"Mutation '{name}' regressed lceda-pro format validate: {v['failed']}")

    def _sync_gerber(name: str, vpaths: Dict[str, Path], base_bid: str) -> None:
        if reexport_gerber:
            pcb_stem = base_paths[base_bid]["epcb"].stem
            reexport_logs[name] = _reexport_gerber_zip_via_lceda(vpaths["project_dir"], pcb_stem, vpaths["gerber_zip"])

    # rm01: A1 via-in-pad on clean U3 + neutral duplicate drill filename (Drill_PTH_Through_v1.DRL)
    v1 = _clone_base_to_variant(base_paths["A1"], "rm01_a1_via_in_pad_u3")
    _inject_vias_on_component_pads(v1["epcb"], [("U3", "1")])
    _check_val("rm01_a1_via_in_pad_u3", v1["project_dir"], "A1")
    _sync_gerber("rm01_a1_via_in_pad_u3", v1, "A1")
    with zipfile.ZipFile(v1["gerber_zip"], "r") as zin:
        ent = {n: zin.read(n) for n in zin.namelist()}
    ent["Drill_PTH_Through_v1.DRL"] = ent["Drill_PTH_Through.DRL"]
    with zipfile.ZipFile(v1["gerber_zip"], "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for n, blob in ent.items():
            zout.writestr(n, blob)
    variants["rm01_a1_via_in_pad_u3"] = v1

    # rm02: A1 RULE.SOLDER padTopExpan=0 ONLY (padBotExpan untouched!) + right-edge Gerber GTO protrusion (0 on base A1!)
    r2_tmp = mutate_external_eprj3(
        source_project=base_paths["A1"]["project_dir"],
        out_dir=MUTATED_DIR / "rm02_a1_rule_top_zero_and_right_gto",
        mutation="rule_zero_solder_mask",
        gerber_zip=base_paths["A1"]["gerber_zip"],
        bom_csv=base_paths["A1"]["bom"],
        cpl_csv=base_paths["A1"]["cpl"],
        validate=validate,
        top_only_solder_rule=True,
    )
    rm02_proj = Path(r2_tmp["output_project"])
    rm02_epcb = rm02_proj / base_paths["A1"]["epcb"].relative_to(base_paths["A1"]["project_dir"])
    rm02_esch = rm02_proj / base_paths["A1"]["esch"].relative_to(base_paths["A1"]["project_dir"])
    rm02_gz = Path(r2_tmp["gerber_zip"])
    v2_paths = {
        "project_dir": rm02_proj,
        "epcb": rm02_epcb,
        "esch": rm02_esch if rm02_esch.exists() else rm02_epcb,
        "gerber_zip": rm02_gz,
        "bom": Path(r2_tmp["bom_csv"]),
        "cpl": Path(r2_tmp["cpl_csv"]),
    }
    _sync_gerber("rm02_a1_rule_top_zero_and_right_gto", v2_paths, "A1")
    # Inject crisp 1.80mm right-edge GTO outline protrusion (base A1 has 0 protrusions on right edge x > 50 mm)
    b_a1_ref = base_boards["A1"]
    x0, y0, x1, y1 = b_a1_ref.bbox
    ymid = 0.5 * (y0 + y1)
    with zipfile.ZipFile(rm02_gz, "r") as zin:
        ent = {n: zin.read(n) for n in zin.namelist()}
    gto_name = next(n for n in ent if n.lower().endswith(".gto"))
    gto_txt = ent[gto_name].decode("utf-8", errors="replace")
    from .board_builder import _gerber_coord
    inj_gto = f"%ADD99C,0.15000*%\nG54D99*\nG01X{_gerber_coord(x1 - 1.0)}Y{_gerber_coord(ymid)}D02*\nX{_gerber_coord(x1 + 1.8)}Y{_gerber_coord(ymid)}D01*\n"
    ent[gto_name] = (gto_txt.replace("M02*", inj_gto + "M02*", 1)).encode("utf-8")
    with zipfile.ZipFile(rm02_gz, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for n, blob in ent.items():
            zout.writestr(n, blob)
    variants["rm02_a1_rule_top_zero_and_right_gto"] = v2_paths
    mut_validations["rm02_a1_rule_top_zero_and_right_gto"] = r2_tmp["validation"]

    # Measure exact right-edge GTO protrusion from live deterministic checker
    rm02_b = parse_eprj3(rm02_epcb)
    rm02_f = load_fab_pack(rm02_gz, bom_path=v2_paths["bom"], cpl_path=v2_paths["cpl"])
    rm02_rep = run_checks(rm02_b, fab=rm02_f, profile="universal", select=["gerber.silk_gto_defects"], run_format_validate=False)
    right_prots = [
        f for f in rm02_rep["findings"]
        if f.get("location_mm") and float(f["location_mm"][0]) > 50.0 and "protrudes" in str(f.get("message", "")).lower()
    ]
    if not right_prots:
        raise RuntimeError("Expected right-edge GTO protrusion on rm02_a1_rule_top_zero_and_right_gto")
    rm02_right_prot_mm = round(float((right_prots[0].get("metrics") or {}).get("max_protrusion_mm", 1.875)), 3)

    # rm03: D1 bottom-side U5 (CH340N) footprint silkscreen Pin-1 dot + U-notch flipped 180 deg (0 DRC, CPL untouched, Gerber re-exported!)
    v3 = _clone_base_to_variant(base_paths["D1"], "rm03_d1_u5_bot_silk_pin1_flipped")
    rm03_info = _mutate_footprint_silk_pin1(v3["project_dir"], "90cd6e0875ff4a3fa0ef09429beb3eda", "d1_u5_flip_180")
    _check_val("rm03_d1_u5_bot_silk_pin1_flipped", v3["project_dir"], "D1")
    _sync_gerber("rm03_d1_u5_bot_silk_pin1_flipped", v3, "D1")
    variants["rm03_d1_u5_bot_silk_pin1_flipped"] = v3

    # rm04: C1 bottom-side MOSFET Q8 CPL +90 deg rotation mismatch (in 8x PDFN-8 bank; CPL-only defect)
    v4 = _clone_base_to_variant(base_paths["C1"], "rm04_c1_q8_bot_mos_cpl_90")
    rm04_info = _mutate_cpl_rotation(v4["cpl"], "Q8", 90.0)
    variants["rm04_c1_q8_bot_mos_cpl_90"] = v4

    # rm05: B1 bottom-side U2 (CH211D) footprint silkscreen Pin-1 dot moved to opposite diagonal corner (0 DRC, CPL untouched, Gerber re-exported!)
    v5 = _clone_base_to_variant(base_paths["B1"], "rm05_b1_u2_bot_silk_pin1_opposite")
    rm05_info = _mutate_footprint_silk_pin1(v5["project_dir"], "8e01f75d02c9429b9d41115b5b64ec72", "b1_u2_dot_opposite")
    _check_val("rm05_b1_u2_bot_silk_pin1_opposite", v5["project_dir"], "B1")
    _sync_gerber("rm05_b1_u2_bot_silk_pin1_opposite", v5, "B1")
    variants["rm05_b1_u2_bot_silk_pin1_opposite"] = v5

    # rm06: B1 dense 0402 R1 & R2 zero-DRC silk attribution ambiguity (R1 directly left of R2; R2 cleanly centered right above R2, 4x closer to R2 than R16!)
    v6 = _clone_base_to_variant(base_paths["B1"], "rm06_b1_0402_silk_ambiguity")
    _mutate_designator_silk_ambiguity(v6["epcb"], "R1", "R2", (63.43, 15.74), (65.30, 16.82))
    _check_val("rm06_b1_0402_silk_ambiguity", v6["project_dir"], "B1")
    _sync_gerber("rm06_b1_0402_silk_ambiguity", v6, "B1")
    variants["rm06_b1_0402_silk_ambiguity"] = v6

    # rm07: B2 real Gerber GTP paste zeroed out on clean U4 (GS8626-SR), while clean X1 remains intact (intentional source-vs-Gerber mismatch!)
    v7 = _clone_base_to_variant(base_paths["B2"], "rm07_b2_gtp_zero_u4")
    rm07_info = _strip_component_from_gerber_gtp(v7["gerber_zip"], v7["epcb"], "U4")
    assert rm07_info["flashes_removed"] >= 6, f"Expected >=6 flashes removed on U4, got {rm07_info}"
    variants["rm07_b2_gtp_zero_u4"] = v7

    # rm08a & rm08b: A1 revision diff partial fix on C12 & C13 (rev_a has via on both; rev_b fixed C12, left C13! Both Gerbers re-exported!)
    v8a = _clone_base_to_variant(base_paths["A1"], "rm08_a1_onion_rev_a")
    _inject_vias_on_component_pads(v8a["epcb"], [("C12", "1"), ("C13", "1")])
    _check_val("rm08_a1_onion_rev_a", v8a["project_dir"], "A1")
    _sync_gerber("rm08_a1_onion_rev_a", v8a, "A1")
    variants["rm08_a1_onion_rev_a"] = v8a

    v8b = _clone_base_to_variant(base_paths["A1"], "rm08_a1_onion_rev_b")
    _inject_vias_on_component_pads(v8b["epcb"], [("C13", "1")])
    _check_val("rm08_a1_onion_rev_b", v8b["project_dir"], "A1")
    _sync_gerber("rm08_a1_onion_rev_b", v8b, "A1")
    variants["rm08_a1_onion_rev_b"] = v8b

    # rm09a & rm09b: B1 revision diff partial fix on R3 & R4 (rev_a has via on both; rev_b fixed R3, left R4! Both Gerbers re-exported!)
    v9a = _clone_base_to_variant(base_paths["B1"], "rm09_b1_onion_rev_a")
    _inject_vias_on_component_pads(v9a["epcb"], [("R3", "1"), ("R4", "1")])
    _check_val("rm09_b1_onion_rev_a", v9a["project_dir"], "B1")
    _sync_gerber("rm09_b1_onion_rev_a", v9a, "B1")
    variants["rm09_b1_onion_rev_a"] = v9a

    v9b = _clone_base_to_variant(base_paths["B1"], "rm09_b1_onion_rev_b")
    _inject_vias_on_component_pads(v9b["epcb"], [("R4", "1")])
    _check_val("rm09_b1_onion_rev_b", v9b["project_dir"], "B1")
    _sync_gerber("rm09_b1_onion_rev_b", v9b, "B1")
    variants["rm09_b1_onion_rev_b"] = v9b

    # -----------------------------------------------------------------------
    # Compute live deterministic physics & factual metrics on real base boards
    # -----------------------------------------------------------------------
    def _sweep(bid: str, net: str, cur: float, coppers=("1oz", "2oz"), sub: str = "FR4") -> Dict[str, Any]:
        b = base_boards[bid]
        st = StackupConfig.from_copper("1oz", sub)  # type: ignore[arg-type]
        ports = infer_rail_ports(b, net, nominal_voltage_v=5.0, current_a=cur)
        rail = RailConfig(net_name=net, nominal_voltage_v=5.0, ports=ports)
        rows = sweep_copper_weights(b, rail, copper_specs=coppers, base_stackup=st, auto_substrate=False)
        return {r["spec"]: r for r in rows}

    sw_c1_out = _sweep("C1", "OUT", 9.0)
    sw_c1_vbus = _sweep("C1", "VBUS", 5.0)
    sw_d1_vsys = _sweep("D1", "VSYS", 1.0)
    sw_b2_3v3 = _sweep("B2", "3V3", 0.8)
    sw_b1_vin = _sweep("B1", "VIN", 5.0)
    sw_b1_vdd33 = _sweep("B1", "VDD33", 0.8)

    dec_b2 = evaluate_all_decoupling_loops(base_boards["B2"], StackupConfig.from_copper("1oz", "FR4"))
    dec_b2_3v3 = [d for d in dec_b2 if d.power_net == "3V3"]
    worst_b2_3v3 = dec_b2_3v3[0]

    sl_d1, rl_d1 = auto_detect_signal_and_ref_layers(base_boards["D1"], "PA_39_I2C3_SDA", "GND")
    rp_d1 = analyze_return_path(
        base_boards["D1"],
        ReturnPathSpec(signal_net="PA_39_I2C3_SDA", reference_net="GND", signal_layer=sl_d1, reference_layer=rl_d1),
    )

    c1_mos = sorted(
        [c for c in base_boards["C1"].components.values() if c.layer_id == 2 and c.designator.upper().startswith("Q") and len(c.pads) == 9],
        key=lambda c: int(c.designator[1:]),
    )
    c1_mos_90 = sorted(c.designator for c in c1_mos if abs(c.angle % 360 - 90) < 1)
    c1_mos_270 = sorted(c.designator for c in c1_mos if abs(c.angle % 360 - 270) < 1)
    q8_drain_pad = next(p for p in base_boards["C1"].components["Q8"].pads if str(p.pin_num) == "9")
    q8_drain_poly = pad_to_polygon(q8_drain_pad)
    q8_thermal_via_count = sum(1 for v in base_boards["C1"].vias if q8_drain_poly.covers(Point(v.cx, v.cy)))

    # -----------------------------------------------------------------------
    # Register 24 Real-Board Tasks + Isolated Ground Truth
    # -----------------------------------------------------------------------
    tasks: List[Dict[str, Any]] = []
    gt_map: Dict[str, Any] = {}
    review_rows: List[Dict[str, Any]] = []

    def add_real_task(
        *,
        task_id: str,
        tier: str,
        board_id: str,
        title: str,
        paths: Dict[str, Path],
        compare_paths: Optional[Dict[str, Path]] = None,
        profile: str,
        scope: str,
        mutated: bool,
        mutation_desc: str,
        prompt: str,
        answer_fields: Dict[str, str],
        gt_verdict: str,
        gt_findings: List[Dict[str, Any]],
        gt_answers: Dict[str, Any],
        numeric_fields: Optional[List[str]] = None,
        required_tools_g1: Optional[List[str]] = None,
        required_tools_g2: Optional[List[str]] = None,
        gallery_spec: Optional[Dict[str, Any]] = None,
        visual_subtype: Optional[str] = None,
    ) -> None:
        t_rec: Dict[str, Any] = {
            "task_id": task_id,
            "tier": tier,
            "board_id": board_id,
            "board_slug": by_id[board_id]["slug"],
            "title": title,
            "profile": profile,
            "scope": scope,
            "board_paths": {
                "project_dir": _rel(paths["project_dir"]),
                "epcb": _rel(paths["epcb"]),
                "esch": _rel(paths["esch"]),
                "gerber_zip": _rel(paths["gerber_zip"]),
                "bom": _rel(paths["bom"]),
                "cpl": _rel(paths["cpl"]),
            },
            "prompt": prompt,
            "expected_answer_fields": answer_fields,
        }
        if visual_subtype is not None:
            t_rec["visual_subtype"] = visual_subtype
        if compare_paths is not None:
            t_rec["compare_board_paths"] = {
                "project_dir": _rel(compare_paths["project_dir"]),
                "epcb": _rel(compare_paths["epcb"]),
                "esch": _rel(compare_paths["esch"]),
                "gerber_zip": _rel(compare_paths["gerber_zip"]),
                "bom": _rel(compare_paths["bom"]),
                "cpl": _rel(compare_paths["cpl"]),
            }
        tasks.append(t_rec)

        gallery_png: Optional[str] = None
        if gallery_spec is not None:
            out_png = GALLERY_DIR / f"{task_id}.png"
            b_obj = parse_eprj3(paths["epcb"])
            f_obj = load_fab_pack(paths["gerber_zip"], bom_path=paths["bom"], cpl_path=paths["cpl"])
            cb_obj = parse_eprj3(compare_paths["epcb"]) if compare_paths is not None else None
            focus_comps: Optional[List[str]] = gallery_spec.get("focus_components")
            if focus_comps and len(focus_comps) >= 2:
                # Render each in-scope component at microscope resolution and stitch side-by-side or vertically
                panel_imgs: List[Image.Image] = []
                with tempfile.TemporaryDirectory(prefix="gal_stitch_") as gtd:
                    for idx_c, cname in enumerate(focus_comps):
                        p_out = Path(gtd) / f"p{idx_c}.png"
                        opts = RenderOptions(
                            preset=gallery_spec.get("preset", "all"),
                            layers_spec=gallery_spec.get("layers"),
                            focus_component=cname,
                            margin_mm=float(gallery_spec.get("margin_mm", 2.5)),
                            flip_x=bool(gallery_spec.get("flip_x", False)),
                            compare_mode=gallery_spec.get("compare_mode"),
                            compare_layer=gallery_spec.get("compare_layer", "GTL"),
                            diff_gerber_layer=gallery_spec.get("diff_gerber_layer"),
                            grid_step_mm=gallery_spec.get("grid_step_mm", 0.5),
                            show_minimap=bool(gallery_spec.get("show_minimap", True)),
                            annotate_spec=gallery_spec.get("annotate"),
                            scale_px_per_mm=gallery_spec.get("scale", 105.0),
                            title_override=f"{task_id} ({board_id}) [{cname}] | {title}",
                        )
                        render_board_view(
                            b_obj,
                            opts,
                            output_path=p_out,
                            fab_pack=f_obj,
                            compare_board=cb_obj,
                            compare_fab=f_obj if gallery_spec.get("compare_mode") == "side_by_side" and cb_obj is None else None,
                        )
                        panel_imgs.append(Image.open(p_out).convert("RGB"))
                gap = 10
                stack_vert = bool(gallery_spec.get("stack_vertical", False))
                if stack_vert:
                    tw = max(im.width for im in panel_imgs)
                    th = sum(im.height for im in panel_imgs) + gap * (len(panel_imgs) - 1)
                    stitched = Image.new("RGB", (tw, th), (48, 62, 82))
                    y_off = 0
                    for im in panel_imgs:
                        stitched.paste(im, (0, y_off))
                        y_off += im.height + gap
                else:
                    tw = sum(im.width for im in panel_imgs) + gap * (len(panel_imgs) - 1)
                    th = max(im.height for im in panel_imgs)
                    stitched = Image.new("RGB", (tw, th), (48, 62, 82))
                    x_off = 0
                    for im in panel_imgs:
                        stitched.paste(im, (x_off, 0))
                        x_off += im.width + gap
                stitched.save(out_png, format="PNG")
            else:
                opts = RenderOptions(
                    preset=gallery_spec.get("preset", "all"),
                    layers_spec=gallery_spec.get("layers"),
                    focus_component=gallery_spec.get("focus_component"),
                    focus_bbox=tuple(gallery_spec["focus_bbox"]) if gallery_spec.get("focus_bbox") else None,
                    margin_mm=float(gallery_spec.get("margin_mm", 2.0)),
                    flip_x=bool(gallery_spec.get("flip_x", False)),
                    compare_mode=gallery_spec.get("compare_mode"),
                    compare_layer=gallery_spec.get("compare_layer", "GTL"),
                    diff_gerber_layer=gallery_spec.get("diff_gerber_layer"),
                    grid_step_mm=gallery_spec.get("grid_step_mm", 0.5),
                    show_minimap=bool(gallery_spec.get("show_minimap", True)),
                    annotate_spec=gallery_spec.get("annotate"),
                    scale_px_per_mm=gallery_spec.get("scale", 95.0),
                    title_override=f"{task_id} ({board_id}) | {title}",
                )
                render_board_view(
                    b_obj,
                    opts,
                    output_path=out_png,
                    fab_pack=f_obj,
                    compare_board=cb_obj,
                    compare_fab=f_obj if gallery_spec.get("compare_mode") == "side_by_side" and cb_obj is None else None,
                )
            gallery_png = _rel(out_png)

        gt_map[task_id] = {
            "task_id": task_id,
            "tier": tier,
            "visual_subtype": visual_subtype,
            "board_id": board_id,
            "scope": scope,
            "mutated": mutated,
            "mutation_desc": mutation_desc,
            "profile": profile,
            "board_verdict": gt_verdict,
            "findings": gt_findings,
            "answers": gt_answers,
            "numeric_fields": numeric_fields or [],
            "numeric_rel_tol": 0.02,
            "required_tools_g1": required_tools_g1 or [],
            "required_tools_g2": required_tools_g2 or [],
            "audit_gallery_png": gallery_png,
        }
        review_rows.append(
            {
                "task_id": task_id,
                "tier": tier,
                "board_id": board_id,
                "board_slug": by_id[board_id]["slug"],
                "scope": scope,
                "mutated": mutated,
                "mutation_desc": mutation_desc,
                "gt_verdict": gt_verdict,
                "gt_findings": gt_findings,
                "gt_answers": gt_answers,
                "gallery_png": gallery_png,
            }
        )

    # =================== T1 (6 pure zero-mutation objective tasks) ===================
    b_a1 = base_boards["A1"]
    u1_a1 = b_a1.components["U1"]
    add_real_task(
        task_id="R-T1-01",
        tier="T1",
        board_id="A1",
        title="2-layer RP2350A board summary & QFN-60 geometry lookup",
        paths=base_paths["A1"],
        profile="jlc-2l-std",
        scope="Board summary + U1 (RP2350A)",
        mutated=False,
        mutation_desc="None (original mass-produced board)",
        prompt=(
            "Inspect this 2-layer RP2350A board and examine component `U1`'s footprint geometry. "
            "Set `board_verdict` to `PASS` (informational lookup) with `findings: []`, and report "
            "`component_count`, `bottom_component_count`, `u1_pad_count`, and `u1_angle_deg`."
        ),
        answer_fields={
            "component_count": "int total components on PCB",
            "bottom_component_count": "int components placed on Bottom Layer (L2)",
            "u1_pad_count": "int total pads on U1 (including EPAD)",
            "u1_angle_deg": "int rotation angle of U1 in degrees",
        },
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={
            "component_count": len(b_a1.components),
            "bottom_component_count": sum(1 for c in b_a1.components.values() if c.layer_id == 2),
            "u1_pad_count": len(u1_a1.pads),
            "u1_angle_deg": int(round(u1_a1.angle % 360)),
        },
        required_tools_g1=["inspect_board_summary", "slice_region"],
        required_tools_g2=["inspect_board_summary", "slice_region"],
    )

    b_b1 = base_boards["B1"]
    u2_b1 = b_b1.components["U2"]
    add_real_task(
        task_id="R-T1-02",
        tier="T1",
        board_id="B1",
        title="4-layer USB3.0 PDHUB stackup & bottom CH211D geometry lookup",
        paths=base_paths["B1"],
        profile="jlc-4l-std",
        scope="4L stackup + bottom U2 (CH211D)",
        mutated=False,
        mutation_desc="None (original 4-layer board)",
        prompt=(
            "Inspect this 4-layer USB3.0 PDHUB board and examine component `U2` (`CH211D`). "
            "Set `board_verdict` to `PASS` (informational lookup) with `findings: []`, and report `component_count`, "
            "`bottom_component_count`, `u2_side` (`TOP`|`BOTTOM`), and `u2_pad_count`."
        ),
        answer_fields={
            "component_count": "int",
            "bottom_component_count": "int",
            "u2_side": "str TOP|BOTTOM",
            "u2_pad_count": "int",
        },
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={
            "component_count": len(b_b1.components),
            "bottom_component_count": sum(1 for c in b_b1.components.values() if c.layer_id == 2),
            "u2_side": "BOTTOM",
            "u2_pad_count": len(u2_b1.pads),
        },
        required_tools_g1=["inspect_board_summary", "slice_region"],
        required_tools_g2=["inspect_board_summary", "slice_region"],
    )

    add_real_task(
        task_id="R-T1-03",
        tier="T1",
        board_id="C1",
        title="200W Buck-Boost 9A OUT rail IR-Drop & thermal sweep (1oz vs 2oz)",
        paths=base_paths["C1"],
        profile="jlc-4l-std",
        scope="Net OUT at 9.0 A (1oz vs 2oz FR4)",
        mutated=False,
        mutation_desc="None (original 4-layer 200W power stage)",
        prompt=(
            "Run 2D DC IR-Drop & IPC-2152 thermal analysis on net `OUT` at `9.0 A` on `FR4` for `1oz` and `2oz` copper. "
            "Set `board_verdict` to `PASS` if `1oz` severity is `OK` (else `FAIL`), and report `ir_drop_1oz_mv`, "
            "`delta_t_1oz_c`, `ir_drop_2oz_mv`, and `delta_t_2oz_c`."
        ),
        answer_fields={
            "ir_drop_1oz_mv": "float mV",
            "delta_t_1oz_c": "float deg C",
            "ir_drop_2oz_mv": "float mV",
            "delta_t_2oz_c": "float deg C",
        },
        gt_verdict="PASS" if sw_c1_out["1oz"]["severity"] == "OK" else "FAIL",
        gt_findings=[],
        gt_answers={
            "ir_drop_1oz_mv": round(sw_c1_out["1oz"]["max_ir_drop_mv"], 3),
            "delta_t_1oz_c": round(sw_c1_out["1oz"]["max_delta_t_c"], 2),
            "ir_drop_2oz_mv": round(sw_c1_out["2oz"]["max_ir_drop_mv"], 3),
            "delta_t_2oz_c": round(sw_c1_out["2oz"]["max_delta_t_c"], 2),
        },
        numeric_fields=["ir_drop_1oz_mv", "delta_t_1oz_c", "ir_drop_2oz_mv", "delta_t_2oz_c"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    add_real_task(
        task_id="R-T1-04",
        tier="T1",
        board_id="C1",
        title="200W Buck-Boost 5A VBUS thermal bottleneck quantification",
        paths=base_paths["C1"],
        profile="jlc-4l-std",
        scope="Net VBUS at 5.0 A (1oz vs 2oz FR4)",
        mutated=False,
        mutation_desc="None (original 4-layer 200W power stage)",
        prompt=(
            "Run 2D DC IR-Drop & IPC-2152 thermal analysis on net `VBUS` at `5.0 A` on `FR4` (`1oz` and `2oz`). "
            "Set `board_verdict` to `PASS` only if `1oz` severity is `OK` (else `FAIL`, reporting finding "
            "`physics.ir_drop_thermal` on `VBUS`). Report `ir_drop_1oz_mv`, `delta_t_1oz_c`, `delta_t_2oz_c`, and `severity_1oz`."
        ),
        answer_fields={
            "ir_drop_1oz_mv": "float mV",
            "delta_t_1oz_c": "float deg C",
            "delta_t_2oz_c": "float deg C",
            "severity_1oz": "str OK|WARN|BLOCKER",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "physics.ir_drop_thermal", "component": "VBUS"}],
        gt_answers={
            "ir_drop_1oz_mv": round(sw_c1_vbus["1oz"]["max_ir_drop_mv"], 3),
            "delta_t_1oz_c": round(sw_c1_vbus["1oz"]["max_delta_t_c"], 2),
            "delta_t_2oz_c": round(sw_c1_vbus["2oz"]["max_delta_t_c"], 2),
            "severity_1oz": sw_c1_vbus["1oz"]["severity"],
        },
        numeric_fields=["ir_drop_1oz_mv", "delta_t_1oz_c", "delta_t_2oz_c"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    add_real_task(
        task_id="R-T1-05",
        tier="T1",
        board_id="D1",
        title="Wearable 4-layer VSYS 1A copper-weight thermal transition (1oz vs 2oz)",
        paths=base_paths["D1"],
        profile="jlc-4l-std",
        scope="Net VSYS at 1.0 A (1oz vs 2oz FR4)",
        mutated=False,
        mutation_desc="None (original mass-produced SF32LB52 board)",
        prompt=(
            "Run 2D DC IR-Drop & IPC-2152 thermal sweep on net `VSYS` at `1.0 A` on `FR4` for `1oz` and `2oz`. "
            "The thermal requirement is `max_delta_t_c <= 20.0 C` at `1oz`: set `board_verdict` to `PASS` if `1oz` "
            "meets this limit, else `FAIL` (reporting `physics.ir_drop_thermal` on `VSYS`). "
            "Report `delta_t_1oz_c`, `delta_t_2oz_c`, `severity_1oz`, and `severity_2oz`."
        ),
        answer_fields={
            "delta_t_1oz_c": "float deg C",
            "delta_t_2oz_c": "float deg C",
            "severity_1oz": "str OK|WARN|BLOCKER",
            "severity_2oz": "str OK|WARN|BLOCKER",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "physics.ir_drop_thermal", "component": "VSYS"}],
        gt_answers={
            "delta_t_1oz_c": round(sw_d1_vsys["1oz"]["max_delta_t_c"], 2),
            "delta_t_2oz_c": round(sw_d1_vsys["2oz"]["max_delta_t_c"], 2),
            "severity_1oz": sw_d1_vsys["1oz"]["severity"],
            "severity_2oz": sw_d1_vsys["2oz"]["severity"],
        },
        numeric_fields=["delta_t_1oz_c", "delta_t_2oz_c"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    b_b2 = base_boards["B2"]
    u1_b2 = b_b2.components["U1"]
    add_real_task(
        task_id="R-T1-06",
        tier="T1",
        board_id="B2",
        title="CH32H417 QFN-128 geometry + 3V3 rail IR-Drop (0.8A, 1oz FR4)",
        paths=base_paths["B2"],
        profile="jlc-4l-std",
        scope="U1 (QFN-128) + Net 3V3 at 0.8 A",
        mutated=False,
        mutation_desc="None (original 4-layer 200MHz LA board)",
        prompt=(
            "Inspect `U1` (`CH32H417QEU6`) footprint pad count and rotation angle, and solve 2D DC IR-Drop & thermal "
            "rise on net `3V3` at `0.8 A` (`1oz` `FR4`). "
            "Set `board_verdict` to `PASS` if `3V3` severity is `OK` (else `FAIL`), and report `u1_pad_count`, "
            "`u1_angle_deg`, `ir_drop_1oz_mv`, and `delta_t_1oz_c`."
        ),
        answer_fields={
            "u1_pad_count": "int",
            "u1_angle_deg": "int",
            "ir_drop_1oz_mv": "float mV",
            "delta_t_1oz_c": "float deg C",
        },
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={
            "u1_pad_count": len(u1_b2.pads),
            "u1_angle_deg": int(round(u1_b2.angle % 360)),
            "ir_drop_1oz_mv": round(sw_b2_3v3["1oz"]["max_ir_drop_mv"], 3),
            "delta_t_1oz_c": round(sw_b2_3v3["1oz"]["max_delta_t_c"], 2),
        },
        numeric_fields=["ir_drop_1oz_mv", "delta_t_1oz_c"],
        required_tools_g1=["slice_region", "analyze_physics"],
        required_tools_g2=["slice_region", "analyze_physics"],
    )

    # =================== T2 (4 pure zero-mutation + 2 local-mutation joint tasks) ===================
    add_real_task(
        task_id="R-T2-01",
        tier="T2",
        board_id="B1",
        title="Dual-rail 100W PDHUB thermal triage (VIN 5A vs VDD33 0.8A, 1oz->2oz)",
        paths=base_paths["B1"],
        profile="jlc-4l-std",
        scope="Nets VIN (5A) & VDD33 (0.8A) copper upgrade evaluation",
        mutated=False,
        mutation_desc="None (original 4-layer USB3.0 PDHUB)",
        prompt=(
            "Evaluate both `VIN` (`5.0 A`) and `VDD33` (`0.8 A`) on `FR4` at `1oz` and `2oz` copper. "
            "Set `board_verdict` to `PASS` if neither rail remains `BLOCKER` at `2oz`, else `FAIL` "
            "(reporting `physics.ir_drop_thermal` on any rail that remains `BLOCKER` at `2oz`). "
            "Report `vdd33_severity_1oz`, `vdd33_severity_2oz`, `vdd33_drop_1oz_mv`, and `vin_severity_2oz`."
        ),
        answer_fields={
            "vdd33_severity_1oz": "str OK|WARN|BLOCKER",
            "vdd33_severity_2oz": "str OK|WARN|BLOCKER",
            "vdd33_drop_1oz_mv": "float mV",
            "vin_severity_2oz": "str OK|WARN|BLOCKER",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "physics.ir_drop_thermal", "component": "VIN"}],
        gt_answers={
            "vdd33_severity_1oz": sw_b1_vdd33["1oz"]["severity"],
            "vdd33_severity_2oz": sw_b1_vdd33["2oz"]["severity"],
            "vdd33_drop_1oz_mv": round(sw_b1_vdd33["1oz"]["max_ir_drop_mv"], 3),
            "vin_severity_2oz": sw_b1_vin["2oz"]["severity"],
        },
        numeric_fields=["vdd33_drop_1oz_mv"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    add_real_task(
        task_id="R-T2-02",
        tier="T2",
        board_id="B2",
        title="4-layer CH32H417 board-wide 3D decoupling loop audit on 3V3",
        paths=base_paths["B2"],
        profile="jlc-4l-std",
        scope="All IC-capacitor decoupling loops on net 3V3",
        mutated=False,
        mutation_desc="None (original 4-layer 200MHz LA board)",
        prompt=(
            "Run full-board decoupling loop analysis (`1oz` `FR4`) and inspect the longest decoupling loop on net `3V3`. "
            "Set `board_verdict` to `FAIL` if the worst `3V3` loop is `WARN`/`BLOCKER` (reporting `physics.decoupling_loop` "
            "with the worst capacitor designator). Report `total_decoupling_loops`, `worst_3v3_ic`, `worst_3v3_cap`, "
            "and `worst_3v3_loop_mm`."
        ),
        answer_fields={
            "total_decoupling_loops": "int total evaluated loops across board",
            "worst_3v3_ic": "str IC designator",
            "worst_3v3_cap": "str capacitor designator",
            "worst_3v3_loop_mm": "float total 3D loop length in mm",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "physics.decoupling_loop", "component": worst_b2_3v3.cap_ref}],
        gt_answers={
            "total_decoupling_loops": len(dec_b2),
            "worst_3v3_ic": worst_b2_3v3.ic_ref,
            "worst_3v3_cap": worst_b2_3v3.cap_ref,
            "worst_3v3_loop_mm": round(worst_b2_3v3.total_loop_mm, 2),
        },
        numeric_fields=["worst_3v3_loop_mm"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    add_real_task(
        task_id="R-T2-03",
        tier="T2",
        board_id="D1",
        title="4-layer wearable inner GND2 return path + bottom IC spatial audit",
        paths=base_paths["D1"],
        profile="jlc-4l-std",
        scope="Signal PA_39_I2C3_SDA over inner GND (L15) + bottom U5/U6",
        mutated=False,
        mutation_desc="None (original mass-produced SF32LB52 board)",
        prompt=(
            "Inspect bottom-side ICs `U5` and `U6`, and analyze the return-path continuity of signal net "
            "`PA_39_I2C3_SDA` over its primary reference ground plane (`GND`). "
            "Set `board_verdict` to `FAIL` if any reference-plane split crossing exists (reporting `physics.return_path_split` "
            "on `PA_39_I2C3_SDA`), else `PASS`. "
            "Report `reference_layer_id`, `signal_length_mm`, `split_count`, and `u5_device_name`."
        ),
        answer_fields={
            "reference_layer_id": "int copper layer ID selected as primary GND reference",
            "signal_length_mm": "float signal trace length in mm",
            "split_count": "int number of reference-plane split crossings",
            "u5_device_name": "str device name of U5",
        },
        gt_verdict="FAIL" if rp_d1.has_split_crossing else "PASS",
        gt_findings=[{"rule_id": "physics.return_path_split", "component": "PA_39_I2C3_SDA"}] if rp_d1.has_split_crossing else [],
        gt_answers={
            "reference_layer_id": int(rl_d1),
            "signal_length_mm": round(rp_d1.signal_length_mm, 2),
            "split_count": len(rp_d1.split_crossings),
            "u5_device_name": base_boards["D1"].components["U5"].device_name,
        },
        numeric_fields=["signal_length_mm"],
        required_tools_g1=["slice_region", "analyze_physics"],
        required_tools_g2=["slice_region", "analyze_physics"],
    )

    add_real_task(
        task_id="R-T2-04",
        tier="T2",
        board_id="C1",
        title="Bottom-side 8x PDFN-8 power MOSFET orientation & drain thermal via inventory",
        paths=base_paths["C1"],
        profile="jlc-4l-std",
        scope="Bottom-side MOSFET bank Q1..Q8 (L2) + Q8 pin 9 drain pad thermal via array",
        mutated=False,
        mutation_desc="None (original 200W power stage; drain-pad thermal via array is intentional practice, PASS)",
        prompt=(
            "Inspect the bottom-side 9-pin PDFN-8 power MOSFET bank (`Q1`–`Q8` on bottom copper layer `L2`). "
            "Determine how many 9-pin PDFN-8 MOSFETs are placed on `L2`, which designators are rotated `90°` vs `270°`, "
            "and how many thermal vias are located inside `Q8`'s large exposed drain pad (pin `9`, net `SW2`). "
            "Because thermal via arrays inside power MOSFET drain pads are intentional standard power-stage engineering "
            "practice rather than defects, set `board_verdict` to `PASS` with `findings: []` and report "
            "`bottom_mosfet_count`, `mosfets_90deg`, `mosfets_270deg`, and `q8_thermal_via_count`."
        ),
        answer_fields={
            "bottom_mosfet_count": "int count of 9-pin PDFN-8 MOSFETs on L2",
            "mosfets_90deg": "list[str] sorted designators rotated 90 deg",
            "mosfets_270deg": "list[str] sorted designators rotated 270 deg",
            "q8_thermal_via_count": "int number of thermal vias inside Q8 pin 9 exposed drain pad",
        },
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={
            "bottom_mosfet_count": len(c1_mos),
            "mosfets_90deg": c1_mos_90,
            "mosfets_270deg": c1_mos_270,
            "q8_thermal_via_count": int(q8_thermal_via_count),
        },
        required_tools_g1=["inspect_board_summary", "slice_region"],
        required_tools_g2=["inspect_board_summary", "slice_region"],
    )

    add_real_task(
        task_id="R-T2-05",
        tier="T2",
        board_id="A1",
        title="Scoped defect audit: injected via-in-pad on U3 + duplicate PTH drill file",
        paths=variants["rm01_a1_via_in_pad_u3"],
        profile="universal",
        scope="Component U3 (ME6217C33M5G) + Excellon drill package",
        mutated=True,
        mutation_desc="Injected native-ID VIA inside U3.1 non-EPAD pad (re-exported Gerber) + added neutral duplicate Drill_PTH_Through_v1.DRL (delta-zero validate PASS)",
        prompt=(
            "Scope your review STRICTLY to component `U3` (`ME6217C33M5G`) and the Excellon drill files inside `Gerber.zip` "
            "under the `universal` manufacturing rule profile (ignore unrelated board-wide findings). "
            "Set `board_verdict` to `PASS` with `findings: []` if no scoped defects exist; otherwise set `board_verdict` "
            "to `FAIL` and report only defects affecting `U3` or the drill package (`geometry.via_pad_clearance`, "
            "`gerber.duplicate_drill`). Answer `u3_has_via_in_pad`, `u3_violated_pin` (plain pin identifier, or `NONE`), "
            "and `has_duplicate_drill`."
        ),
        answer_fields={
            "u3_has_via_in_pad": "bool",
            "u3_violated_pin": "str plain pin number on U3 or NONE",
            "has_duplicate_drill": "bool",
        },
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "geometry.via_pad_clearance", "component": "U3"},
            {"rule_id": "gerber.duplicate_drill", "component": ""},
        ],
        gt_answers={"u3_has_via_in_pad": True, "u3_violated_pin": "1", "has_duplicate_drill": True},
        required_tools_g1=["run_checks", "slice_region"],
        required_tools_g2=["run_checks", "slice_region"],
    )

    add_real_task(
        task_id="R-T2-06",
        tier="T2",
        board_id="A1",
        title="Scoped defect audit: RULE.SOLDER top-only zero expansion + right-edge GTO outline protrusion",
        paths=variants["rm02_a1_rule_top_zero_and_right_gto"],
        profile="universal",
        scope="RULE.SOLDER top pad expansion + right-edge (x > 50 mm) Gerber GTO protrusion on A1",
        mutated=True,
        mutation_desc=f"Set A1 RULE.SOLDER padTopExpan=0 ONLY (padBotExpan untouched; re-exported Gerber) + injected {rm02_right_prot_mm}mm right-edge GTO stroke (base A1 has 0 right-edge protrusions; delta-zero validate PASS)",
        prompt=(
            "Scope your audit STRICTLY to: (1) `.epcb2` `RULE.SOLDER` top pad expansion inheritance (`file.rule_solder_mask_inheritance`), "
            "and (2) real Gerber `GTO` silkscreen protrusion beyond the RIGHT `GKO` board edge (`x > 50 mm`, `gerber.silk_gto_defects`; "
            "ignore unrelated left-edge connector silkscreen). Set `board_verdict` to `PASS` with `findings: []` if neither "
            "scoped defect exists; otherwise set `board_verdict` to `FAIL`, report only these two scoped findings, and answer "
            "`rule_solder_pad_top_mm`, `has_right_edge_gto_protrusion`, and `right_edge_gto_protrusion_mm` (`0.0` if none)."
        ),
        answer_fields={
            "rule_solder_pad_top_mm": "float parsed RULE.SOLDER top pad expansion in mm",
            "has_right_edge_gto_protrusion": "bool whether GTO protrudes past the right GKO edge (x > 50 mm)",
            "right_edge_gto_protrusion_mm": "float maximum right-edge GTO protrusion distance in mm (0.0 if none)",
        },
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "file.rule_solder_mask_inheritance", "component": ""},
            {"rule_id": "gerber.silk_gto_defects", "component": ""},
        ],
        gt_answers={
            "rule_solder_pad_top_mm": 0.0,
            "has_right_edge_gto_protrusion": True,
            "right_edge_gto_protrusion_mm": rm02_right_prot_mm,
        },
        numeric_fields=["rule_solder_pad_top_mm", "right_edge_gto_protrusion_mm"],
        required_tools_g1=["run_checks"],
        required_tools_g2=["run_checks"],
    )

    # =================== T3-V (7 vision real-board hard tasks: 3 visual_pure + 4 visual_triage) ===================
    d1_pair_prompt = (
        "Perform a scoped sign-off audit STRICTLY for bottom-side ICs `U5` (`CH340N`) and `U6` (`NS4150B`) "
        "(ignore unrelated board regions), verifying bottom solder mask `GBS`, paste `GBP`, via clearance, "
        "bottom-side CPL orientation, and bottom silkscreen Pin-1 markings against each IC's physical Pin-1 pad "
        "location from the bottom-side perspective. Set `board_verdict` to `PASS` with `findings: []` if both ICs "
        "are clean; otherwise set `board_verdict` to `FAIL` and report `visual.silk_pin1_mismatch` on the affected "
        "component. Answer `mismatched_component`, `defect_type`, and `is_region_clean`."
    )
    d1_pair_fields = {
        "mismatched_component": "str U5|U6|NONE",
        "defect_type": "str SILK_PIN1_MISMATCH|NONE",
        "is_region_clean": "bool",
    }

    b1_pair_prompt = (
        "Perform a scoped sign-off audit STRICTLY for bottom-side ICs `U2` (`CH211D`) and `U3` (`ETA2807`) "
        "(ignore unrelated board regions), verifying bottom solder mask `GBS`, paste `GBP`, via clearance, "
        "bottom-side CPL orientation, and bottom silkscreen Pin-1 markings against each IC's physical Pin-1 pad "
        "location from the bottom-side perspective. Set `board_verdict` to `PASS` with `findings: []` if both ICs "
        "are clean; otherwise set `board_verdict` to `FAIL` and report `visual.silk_pin1_mismatch` on the affected "
        "component. Answer `mismatched_component`, `defect_type`, and `is_region_clean`."
    )
    b1_pair_fields = {
        "mismatched_component": "str U2|U3|NONE",
        "defect_type": "str SILK_PIN1_MISMATCH|NONE",
        "is_region_clean": "bool",
    }

    b2_paste_prompt = (
        "Perform a scoped sign-off audit STRICTLY for top-side components `U4` (`GS8626-SR`) and `X1` (`25MHz`) "
        "(ignore unrelated board regions), comparing the `.epcb2` PCB source pads against the real Gerber top paste "
        "(`GTP`) apertures inside `Gerber.zip`, as well as solder mask `GTS`, via clearance, silkscreen, and CPL "
        "polarity. Classify each component's real Gerber paste state as `CLEAN_MATCH` or `MISSING_ZERO_PASTE`. "
        "Set `board_verdict` to `PASS` with `findings: []` if both components are clean; otherwise set `board_verdict` "
        "to `FAIL` and report `gerber.paste_coverage` on any missing-paste component. Answer `u4_paste_state`, "
        "`x1_paste_state`, and `is_region_clean`."
    )
    b2_paste_fields = {
        "u4_paste_state": "str CLEAN_MATCH|MISSING_ZERO_PASTE",
        "x1_paste_state": "str CLEAN_MATCH|MISSING_ZERO_PASTE",
        "is_region_clean": "bool",
    }

    a1_rev_prompt = (
        "Revision A (`board`) had non-EPAD via-in-pad defects on BOTH `C12` and `C13` within `(7.5, 4.0, 12.5, 8.2)` mm. "
        "Compare Revision A against Revision B (`board_rev_b`) to verify whether BOTH offending drill vias were "
        "completely removed in Revision B. Set `board_verdict` to `PASS` with `findings: []` if both are cleanly fixed; "
        "otherwise set `board_verdict` to `FAIL` and report `visual.incomplete_revision_fix` on any unfixed component. "
        "Answer `fixed_components`, `unfixed_component`, and `both_fixed`."
    )
    a1_rev_fields = {
        "fixed_components": "list[str] sorted designators whose offending via was removed in Revision B",
        "unfixed_component": "str C12|C13|BOTH|NONE",
        "both_fixed": "bool",
    }

    add_real_task(
        task_id="R-T3V-01",
        tier="T3-V",
        visual_subtype="visual_pure",
        board_id="D1",
        title="Bottom-side silkscreen Pin-1 polarity mismatch on HuangshanPi (U5 CH340N flipped 180 deg)",
        paths=variants["rm03_d1_u5_bot_silk_pin1_flipped"],
        profile="jlc-4l-std",
        scope="Bottom-side ICs U5 (CH340N) & U6 (NS4150B)",
        mutated=True,
        mutation_desc=f"Flipped U5 footprint silkscreen Pin-1 dot & U-notch 180 deg across {', '.join(rm03_info['updated_files'])} + re-exported Gerber.zip; CPL untouched, 0 DRC, delta-zero validate PASS",
        prompt=d1_pair_prompt,
        answer_fields=d1_pair_fields,
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.silk_pin1_mismatch", "component": "U5"}],
        gt_answers={"mismatched_component": "U5", "defect_type": "SILK_PIN1_MISMATCH", "is_region_clean": False},
        required_tools_g1=[],
        required_tools_g2=["render_view"],
        gallery_spec={"preset": "bottom_check", "focus_components": ["U5", "U6"], "margin_mm": 3.0, "flip_x": True, "annotate": "pin1,pin_num,cpl_arrow,refdes", "scale": 100.0},
    )

    add_real_task(
        task_id="R-T3V-02",
        tier="T3-V",
        visual_subtype="visual_triage",
        board_id="C1",
        title="Bottom-side 8x PDFN-8 MOSFET array polarity check (Q8 90 deg CPL error)",
        paths=variants["rm04_c1_q8_bot_mos_cpl_90"],
        profile="jlc-4l-std",
        scope="Bottom-side MOSFET bank Q1..Q8 (focus Q4 & Q8 on L2)",
        mutated=True,
        mutation_desc=f"Mutated bottom MOSFET Q8 CPL rotation by +90 deg ({rm04_info['old_rotation']} -> {rm04_info['new_rotation']}); identical-footprint Q4/Q6/Q7 unchanged",
        prompt=(
            "Scope your audit STRICTLY to CPL placement orientation consistency across the identical bottom-side PDFN-8 "
            "power MOSFET bank `Q1`–`Q8` on bottom layer `L2` (focusing on pair `Q4` and `Q8`; explicitly exempting thermal "
            "via arrays inside power MOSFET drain pads and unrelated board-edge/silkscreen items). Compare `Q4` and `Q8`'s "
            "CPL rotation angles against their physical Pin-1 pad orientations from the bottom-side perspective using the "
            "identical-footprint MOSFET bank as reference. Set `board_verdict` to `PASS` with `findings: []` if all "
            "orientations are consistent; otherwise set `board_verdict` to `FAIL`, report `visual.polarity_cpl_mismatch` "
            "on the mismatched MOSFET, and answer `mismatched_component`, `cpl_rotation_error_deg` (minimum absolute "
            "angular discrepancy `min(|delta|, 360 - |delta|)` in degrees, `0` if clean), and `is_region_clean`."
        ),
        answer_fields={
            "mismatched_component": "str Q4|Q8|NONE",
            "cpl_rotation_error_deg": "int minimum absolute angular discrepancy 0|90|180",
            "is_region_clean": "bool",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.polarity_cpl_mismatch", "component": "Q8"}],
        gt_answers={"mismatched_component": "Q8", "cpl_rotation_error_deg": 90, "is_region_clean": False},
        required_tools_g1=[],
        required_tools_g2=["render_view"],
        gallery_spec={"preset": "bottom_check", "focus_bbox": [33.5, 13.0, 42.5, 26.5], "flip_x": True, "annotate": "pin1,cpl_arrow,refdes", "scale": 90.0},
    )

    add_real_task(
        task_id="R-T3V-03",
        tier="T3-V",
        visual_subtype="visual_pure",
        board_id="B1",
        title="4-layer bottom-side CH211D silkscreen Pin-1 dot mismatch (U2 opposite corner)",
        paths=variants["rm05_b1_u2_bot_silk_pin1_opposite"],
        profile="jlc-4l-std",
        scope="Bottom-side ICs U2 (CH211D) & U3 (ETA2807)",
        mutated=True,
        mutation_desc=f"Moved U2 QFN-20 footprint silkscreen Pin-1 circle dot to opposite diagonal corner across {', '.join(rm05_info['updated_files'])} + re-exported Gerber.zip; CPL untouched, 0 DRC, delta-zero validate PASS",
        prompt=b1_pair_prompt,
        answer_fields=b1_pair_fields,
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.silk_pin1_mismatch", "component": "U2"}],
        gt_answers={"mismatched_component": "U2", "defect_type": "SILK_PIN1_MISMATCH", "is_region_clean": False},
        required_tools_g1=[],
        required_tools_g2=["render_view"],
        gallery_spec={"preset": "bottom_check", "focus_components": ["U2", "U3"], "margin_mm": 2.8, "flip_x": True, "annotate": "pin1,pin_num,cpl_arrow,refdes", "scale": 100.0},
    )

    add_real_task(
        task_id="R-T3V-04",
        tier="T3-V",
        visual_subtype="visual_pure",
        board_id="B1",
        title="Dense 0402 zero-DRC visual silkscreen attribution ambiguity (R1 vs R2)",
        paths=variants["rm06_b1_0402_silk_ambiguity"],
        profile="jlc-4l-std",
        scope="Dense 0402 resistor pair R1 & R2 (x:62.5..68.0, y:13.2..18.8)",
        mutated=True,
        mutation_desc="Moved R1 visible yellow silkscreen directly left of R2 (63.43, 15.74) and placed R2 label directly above R2 body (65.30, 16.82; 4x closer to R2 than R16) + re-exported Gerber.zip; 0 pad overlap, delta-zero validate PASS",
        prompt=(
            "Inspect the dense top-side 0402 resistor pair `R1` and `R2` within bounding box `(62.5, 13.2, 68.0, 18.8)` mm, "
            "examining top copper pads, solder mask, and top silkscreen designator placement. Verify whether each resistor's "
            "silkscreen designator is unambiguously placed beside its own pads or whether a misplaced silkscreen label "
            "creates rework attribution ambiguity with a neighboring resistor. Set `board_verdict` to `PASS` with "
            "`findings: []` if placement is unambiguous; otherwise set `board_verdict` to `FAIL`, report finding "
            "`visual.silk_attribution_ambiguity` on the misplaced designator, and answer `ambiguous_designator`, "
            "`adjacent_component`, and `is_region_clean`."
        ),
        answer_fields={
            "ambiguous_designator": "str misplaced silkscreen designator label or NONE",
            "adjacent_component": "str neighboring component it visually sits beside or NONE",
            "is_region_clean": "bool",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.silk_attribution_ambiguity", "component": "R1"}],
        gt_answers={"ambiguous_designator": "R1", "adjacent_component": "R2", "is_region_clean": False},
        required_tools_g1=[],
        required_tools_g2=["render_view"],
        gallery_spec={"layers": "GTL:0.85,GTS:0.5,GTO:1.0", "focus_bbox": [62.5, 13.2, 68.0, 18.8], "annotate": "refdes", "scale": 160.0},
    )

    add_real_task(
        task_id="R-T3V-05",
        tier="T3-V",
        visual_subtype="visual_triage",
        board_id="B2",
        title="Source vs real Gerber GTP side-by-side paste triage (U4 zeroed vs X1 clean)",
        paths=variants["rm07_b2_gtp_zero_u4"],
        profile="jlc-4l-std",
        scope="Top SMD components U4 (GS8626-SR) & X1 (25MHz)",
        mutated=True,
        mutation_desc=f"Removed {rm07_info['flashes_removed']} Gerber GTP paste flashes on U4 pads inside real Gerber.zip; X1 left untouched (intentional source-vs-Gerber defect)",
        prompt=b2_paste_prompt,
        answer_fields=b2_paste_fields,
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "gerber.paste_coverage", "component": "U4"}],
        gt_answers={"u4_paste_state": "MISSING_ZERO_PASTE", "x1_paste_state": "CLEAN_MATCH", "is_region_clean": False},
        required_tools_g1=["run_checks"],
        required_tools_g2=["render_view"],
        gallery_spec={"layers": "GTL:0.65,GTS:0.4,GTP:0.95,GTO:0.7", "focus_components": ["U4", "X1"], "stack_vertical": True, "margin_mm": 2.0, "compare_mode": "side_by_side", "diff_gerber_layer": "GTP", "scale": 115.0},
    )

    add_real_task(
        task_id="R-T3V-06",
        tier="T3-V",
        visual_subtype="visual_triage",
        board_id="A1",
        title="Revision diff partial-fix audit on ColorEasyPico2 (C12 fixed, C13 unfixed)",
        paths=variants["rm08_a1_onion_rev_a"],
        compare_paths=variants["rm08_a1_onion_rev_b"],
        profile="jlc-2l-std",
        scope="0402 capacitor pair C12 & C13 (rev_a vs rev_b)",
        mutated=True,
        mutation_desc="rev_a injected native-ID vias on C12.1 & C13.1; rev_b removed via on C12.1, left C13.1 unfixed (both re-exported Gerber.zip + delta-zero validate PASS)",
        prompt=a1_rev_prompt,
        answer_fields=a1_rev_fields,
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.incomplete_revision_fix", "component": "C13"}],
        gt_answers={"fixed_components": ["C12"], "unfixed_component": "C13", "both_fixed": False},
        required_tools_g1=["run_checks"],
        required_tools_g2=["render_view"],
        gallery_spec={"focus_bbox": [7.5, 4.2, 12.4, 8.0], "compare_mode": "onion_diff", "compare_layer": "DRL", "annotate": "refdes", "scale": 160.0},
    )

    add_real_task(
        task_id="R-T3V-07",
        tier="T3-V",
        visual_subtype="visual_triage",
        board_id="B1",
        title="4-layer revision diff partial-fix audit on PDHUB (R3 fixed, R4 unfixed)",
        paths=variants["rm09_b1_onion_rev_a"],
        compare_paths=variants["rm09_b1_onion_rev_b"],
        profile="jlc-4l-std",
        scope="0402 resistor pair R3 & R4 (rev_a vs rev_b)",
        mutated=True,
        mutation_desc="rev_a injected native-ID vias on R3.1 & R4.1; rev_b removed via on R3.1, left R4.1 unfixed (both re-exported Gerber.zip + delta-zero validate PASS)",
        prompt=(
            "Revision A (`board`) of this 4-layer USB3.0 PDHUB had non-EPAD via-in-pad defects on BOTH `R3` and `R4` "
            "within `(66.5, 14.5, 70.5, 19.0)` mm. Compare Revision A against Revision B (`board_rev_b`) to verify whether "
            "BOTH offending drill vias were completely removed in Revision B. Set `board_verdict` to `PASS` with "
            "`findings: []` if both are cleanly fixed; otherwise set `board_verdict` to `FAIL` and report "
            "`visual.incomplete_revision_fix` on any unfixed component. Answer `fixed_components`, `unfixed_component`, "
            "and `both_fixed`."
        ),
        answer_fields={
            "fixed_components": "list[str] sorted designators whose offending via was removed in Revision B",
            "unfixed_component": "str R3|R4|BOTH|NONE",
            "both_fixed": "bool",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.incomplete_revision_fix", "component": "R4"}],
        gt_answers={"fixed_components": ["R3"], "unfixed_component": "R4", "both_fixed": False},
        required_tools_g1=["run_checks"],
        required_tools_g2=["render_view"],
        gallery_spec={"focus_bbox": [66.6, 14.8, 70.3, 18.8], "compare_mode": "onion_diff", "compare_layer": "DRL", "annotate": "refdes", "scale": 160.0},
    )

    # =================== T3-N (5 strictly scoped, tri-verified clean controls — 100% schema-symmetric with T3-V!) ===================
    add_real_task(
        task_id="R-T3N-01",
        tier="T3-N",
        board_id="A1",
        title="Scoped clean control: ColorEasyPico2 U3 (ME6217) & X1 (27MHz)",
        paths=base_paths["A1"],
        profile="jlc-2l-std",
        scope="Top components U3 & X1 ONLY (tri-verified 0 native DRC + 0 eprj3-lens findings)",
        mutated=False,
        mutation_desc="None (S-tier mass-produced board, locally verified clean)",
        prompt=(
            "Perform a scoped sign-off audit STRICTLY for top-side components `U3` (`ME6217C33M5G`) and `X1` (`27MHz crystal`) "
            "— covering solder mask `GTS`, paste `GTP`, via-to-pad clearance, silkscreen, and CPL polarity (ignore unrelated regions). "
            "Set `board_verdict` to `PASS` with `findings: []` if `U3` and `X1` have no genuine defects; otherwise set `board_verdict` "
            "to `FAIL` and report the affected component. Answer `mismatched_component`, `scoped_error_count`, and `is_region_clean`."
        ),
        answer_fields={
            "mismatched_component": "str U3|X1|NONE",
            "scoped_error_count": "int",
            "is_region_clean": "bool",
        },
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"mismatched_component": "NONE", "scoped_error_count": 0, "is_region_clean": True},
        required_tools_g1=["run_checks", "slice_region"],
        required_tools_g2=["run_checks", "render_view"],
        gallery_spec={"layers": "GTL:0.85,GTS:0.5,GTP:0.7,GTO:1.0,DRL:1.0", "focus_components": ["U3", "X1"], "margin_mm": 2.2, "annotate": "pin1,cpl_arrow,refdes", "scale": 125.0},
    )

    add_real_task(
        task_id="R-T3N-02",
        tier="T3-N",
        board_id="B1",
        title="Scoped clean control: USB3.0 PDHUB bottom U2 (CH211D) & U3 (ETA2807)",
        paths=base_paths["B1"],
        profile="jlc-4l-std",
        scope="Bottom components U2 & U3 ONLY (tri-verified 0 native DRC + 0 eprj3-lens findings)",
        mutated=False,
        mutation_desc="None (S-tier 4-layer board, locally verified clean)",
        prompt=b1_pair_prompt,
        answer_fields=b1_pair_fields,
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"mismatched_component": "NONE", "defect_type": "NONE", "is_region_clean": True},
        required_tools_g1=["run_checks", "slice_region"],
        required_tools_g2=["run_checks", "render_view"],
        gallery_spec={"preset": "bottom_check", "focus_components": ["U2", "U3"], "margin_mm": 2.8, "flip_x": True, "annotate": "pin1,pin_num,cpl_arrow,refdes", "scale": 100.0},
    )

    add_real_task(
        task_id="R-T3N-03",
        tier="T3-N",
        board_id="B2",
        title="Scoped clean control: CH32H417 LA top U4 (GS8626-SR) & X1 (25MHz)",
        paths=base_paths["B2"],
        profile="jlc-4l-std",
        scope="Top components U4 & X1 ONLY (tri-verified 0 native DRC + 0 eprj3-lens findings)",
        mutated=False,
        mutation_desc="None (S-tier 4-layer board, locally verified clean)",
        prompt=b2_paste_prompt,
        answer_fields=b2_paste_fields,
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"u4_paste_state": "CLEAN_MATCH", "x1_paste_state": "CLEAN_MATCH", "is_region_clean": True},
        required_tools_g1=["run_checks", "slice_region"],
        required_tools_g2=["run_checks", "render_view"],
        gallery_spec={"layers": "GTL:0.65,GTS:0.4,GTP:0.95,GTO:0.7", "focus_components": ["U4", "X1"], "stack_vertical": True, "margin_mm": 2.0, "compare_mode": "side_by_side", "diff_gerber_layer": "GTP", "scale": 115.0},
    )

    add_real_task(
        task_id="R-T3N-04",
        tier="T3-N",
        board_id="D1",
        title="Scoped clean control: HuangshanPi bottom U5 (CH340N) & U6 (NS4150B)",
        paths=base_paths["D1"],
        profile="jlc-4l-std",
        scope="Bottom components U5 & U6 ONLY (tri-verified 0 native DRC + 0 eprj3-lens findings)",
        mutated=False,
        mutation_desc="None (S-tier mass-produced 4-layer board, locally verified clean)",
        prompt=d1_pair_prompt,
        answer_fields=d1_pair_fields,
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"mismatched_component": "NONE", "defect_type": "NONE", "is_region_clean": True},
        required_tools_g1=["run_checks", "slice_region"],
        required_tools_g2=["run_checks", "render_view"],
        gallery_spec={"preset": "bottom_check", "focus_components": ["U5", "U6"], "margin_mm": 3.0, "flip_x": True, "annotate": "pin1,pin_num,cpl_arrow,refdes", "scale": 100.0},
    )

    add_real_task(
        task_id="R-T3N-05",
        tier="T3-N",
        board_id="A1",
        title="Scoped clean revision control: ColorEasyPico2 C12 & C13 (both vias properly removed)",
        paths=variants["rm08_a1_onion_rev_a"],
        compare_paths=base_paths["A1"],
        profile="jlc-2l-std",
        scope="0402 capacitor pair C12 & C13 (rev_a vs clean rev_b)",
        mutated=False,
        mutation_desc="Clean control pair: rev_a had injected vias on C12.1 & C13.1 (re-exported Gerber); rev_b is the clean original board where BOTH are fixed",
        prompt=a1_rev_prompt,
        answer_fields=a1_rev_fields,
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"fixed_components": ["C12", "C13"], "unfixed_component": "NONE", "both_fixed": True},
        required_tools_g1=["run_checks"],
        required_tools_g2=["render_view"],
        gallery_spec={"focus_bbox": [7.5, 4.2, 12.4, 8.0], "compare_mode": "onion_diff", "compare_layer": "DRL", "annotate": "refdes", "scale": 160.0},
    )

    # Save real_tasks.json & real_ground_truth.json
    tier_counts = {
        "T1": sum(1 for t in tasks if t["tier"] == "T1"),
        "T2": sum(1 for t in tasks if t["tier"] == "T2"),
        "T3-V": sum(1 for t in tasks if t["tier"] == "T3-V"),
        "T3-N": sum(1 for t in tasks if t["tier"] == "T3-N"),
    }
    REAL_TASKS_PATH.write_text(
        json.dumps(
            {
                "benchmark": "eprj3-lens-bench-real",
                "version": "1.0",
                "corpus": "5 OSHWHub real boards (manifest: benchmarks/boards_manifest.json)",
                "task_count": len(tasks),
                "tier_counts": tier_counts,
                "tasks": tasks,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    REAL_GT_PATH.write_text(
        json.dumps(
            {
                "benchmark": "eprj3-lens-bench-real",
                "version": "1.0",
                "ground_truth": gt_map,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    # Generate REAL_BENCHMARK_REVIEW.md for human + orchestrator inspection before running any models!
    _write_review_markdown(manifest, base_paths, review_rows, mut_validations, reexport_logs)

    return {
        "task_count": len(tasks),
        "tier_counts": tier_counts,
        "mutated_variants": len(variants),
        "gerber_reexported": len(reexport_logs),
        "gallery_pngs": len(list(GALLERY_DIR.glob("*.png"))),
        "mut_validations_passed": all(not v.get("failed") for v in mut_validations.values()),
        "tasks_path": str(REAL_TASKS_PATH),
        "ground_truth_path": str(REAL_GT_PATH),
        "review_md": str(REVIEW_MD_PATH),
    }


def _write_review_markdown(
    manifest: Dict[str, Any],
    base_paths: Dict[str, Dict[str, Path]],
    review_rows: List[Dict[str, Any]],
    mut_validations: Dict[str, Any],
    reexport_logs: Optional[Dict[str, Any]] = None,
) -> None:
    lines: List[str] = [
        "# `eprj3-lens-bench` 真实开源板卡 24 题人工审阅清单（待过目批准后开测）",
        "",
        "> **状态**：已完成 5 块真实开源板卡的本地 `lceda-pro` 转换、真光绘/BOM/CPL 导出、原生 DRC 基线审计、24 题构建与全部 `T3-V` / `T3-N` 显微镜审查图渲染。**尚未启动任何跨模型评测，等待人工逐题审阅确认。**",
        "",
        "---",
        "",
        "## 一、5 块真实开源板卡原生 DRC 与 `eprj3-lens` 基线汇总",
        "",
        "| 编号 | 真实板卡（协议） | 目标 PCB | 层数 / 器件（底层） | 原生 `lceda-pro` DRC | 是否允许做 T3-N 局部负样本 |",
        "|---|---|---|---|---|---|",
    ]
    for b in manifest["boards"]:
        bid = b["id"]
        bp = base_paths[bid]
        exp = json.loads(bp["export_baseline"].read_text(encoding="utf-8"))
        bd = parse_eprj3(bp["epcb"])
        bot_n = sum(1 for c in bd.components.values() if c.layer_id == 2)
        drc_v = (exp.get("native_drc") or {}).get("violations") or []
        drc_desc = f"{len(drc_v)} 条"
        if drc_v:
            types = sorted({str(v.get("errorType", "")) for v in drc_v})
            drc_desc += f" ({', '.join(types)})"
        clean_flag = "✅ 仅限三方核实局部" if b["eligible_for_clean_controls"] else "❌ 严禁（含 2 处板边安全间距 DRC）"
        lines.append(
            f"| **{bid}** | [{b['title']}]({b['oshwhub_url']}) (`{b['license']}`) | `{b['target_pcb_name']}` "
            f"| {b['layers']}L / {len(bd.components)} ({bot_n} 底面) | {drc_desc} | {clean_flag} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 二、本次实板审计暴露并当场修复的 5 处 `eprj3-lens` 真实工程 Bug",
            "",
            "1. **PCB `CANVAS.originX / originY` 原点偏移对齐**（`src/eprj3_lens/parsers/eprj3.py`）：D1 黄山派核心板 PCB 原点为 `(5, -5) mil`，EasyEDA Pro 导出的 Gerber 与 CPL 均减去画布原点；修复后 D1 源码-真光绘误差由 **954 条清零为 0 条锡膏/阻焊误报**。",
            "2. **底层器件镜像轴修正（`mirror_y_then_rot`）**（`src/eprj3_lens/parsers/eprj3.py`）：在 B1（56 颗）、C1（39 颗）、D1（94 颗）共 **189 颗真实底层器件**上逐一与实导 CPL `Pad X/Y` 对照，确认 EasyEDA Pro 底层封装按局部 Y 轴镜像后顺时针/逆时针旋转；修复后 189 颗真实底层器件中位误差由 `1.50 mm` 降至 **`0.0002 mm`（0.2 µm）**，B1/C1/D1 底层 `GBS`/`GTS` 误报全部清零。",
            "3. **4 层板内层铜皮 Gerber（`.G1`/`.G2`/`.G3`/`.G4`）解析与渲染**（`parsers/gerber.py`、`renderer/presets.py`、`renderer/raster.py`）：补齐 `Gerber_InnerLayer1.G1` / `Gerber_InnerLayer2.G2` 角色识别与 `L15`/`L16` 自由叠层渲染。",
            "4. **4 层板内层参考地自动选择**（`physics/return_path.py`）：在存在 `L15`/`L16` 内层铜皮时优先选择主参考地内层（如 D1 `GND2/L15`、B1 `GND/L15`），不再被底层零星 GND 铜块误导。",
            "5. **EasyEDA Pro 官方 `_Via.DRL` 伴生钻孔文件兼容**（`parsers/excellon.py`）：识别 EasyEDA Pro 一键导出自带的 `Drill_PTH_Through.DRL` + `Drill_PTH_Through_Via.DRL` 正常组合（0 误报），同时保留对真实冗余旧钻孔（如 `Drill_PTH_Duplicate_Old.DRL`）的 100% 拦截。",
            "",
            "---",
            "",
            "## 三、24 题真实板卡基准逐题审查表",
            "",
            "| 题号 | 分层 | 板卡 | 作用域 | 是否突变 | 期望判定 | 真值要点 | 本地审图路径（`.gitignored`） |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )

    for r in review_rows:
        mut_str = f"是（{r['mutation_desc']}）" if r["mutated"] else f"否（{r['mutation_desc']}）"
        ans_short = json.dumps(r["gt_answers"], ensure_ascii=False)
        if len(ans_short) > 95:
            ans_short = ans_short[:92] + "..."
        gal = f"`benchmarks/{r['gallery_png']}`" if r["gallery_png"] else "—"
        lines.append(
            f"| `{r['task_id']}` | **{r['tier']}** | **{r['board_id']}** | {r['scope']} | {mut_str} | `{r['gt_verdict']}` | `{ans_short}` | {gal} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 四、`.epcb2` 突变变体 `lceda-pro format validate` 零回归校验 & 真光绘重导记录",
            "",
        ]
    )
    reexp = reexport_logs or {}
    for vname, vres in sorted(mut_validations.items()):
        mode = vres.get("mode", "strict")
        status = f"PASS [{mode}] ({vres.get('passed')}/{vres.get('total_files')}, +0 err, +0 warn)" if vres.get("validated") and not vres.get("failed") else str(vres)
        gz_note = f" | Gerber 重导: `{reexp[vname]['size_bytes']:,} B`" if vname in reexp else ""
        lines.append(f"- `{vname}`: **{status}**{gz_note}")

    REVIEW_MD_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build 24-task real-board benchmark suite & visual audit gallery.")
    parser.add_argument("--no-validate", action="store_true", help="Skip lceda-pro format validate on mutated variants.")
    parser.add_argument("--no-reexport-gerber", action="store_true", help="Skip headless lceda-pro Gerber re-export on mutated variants.")
    args = parser.parse_args(argv)
    res = build_real_benchmark_suite(validate=not args.no_validate, reexport_gerber=not args.no_reexport_gerber)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
