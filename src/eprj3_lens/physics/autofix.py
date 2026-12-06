"""Safe surgical .epcb2 physics autofix writer + lceda-pro format validate gate.

Operates directly on raw .epcb2 lines (no duplicate parser!):
  - Widens thermally overloaded power LINE records inside the PCB DOCHEAD section
  - Inserts parallel power VIAs + Top/Bottom landing copper FILL pads around overloaded vias
  - Inserts GND copper bridge FILLs across detected high-speed return-path splits
  - Always writes LF line endings and validates output via `lceda-pro format validate`
"""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..models import BoardModel, MIL_TO_MM
from ..verifier import run_lceda_format_validate
from .formulas import ipc2152_recommended_width_mm, ipc2152_via_max_current
from .models import AutofixAction, RailIRResult, ReturnPathResult, StackupConfig

MM_TO_MIL: float = 1.0 / MIL_TO_MM


def _round_up_step(val: float, step: float = 0.05) -> float:
    return math.ceil(val / step) * step


def _via_clearance_ok(
    x_mm: float,
    y_mm: float,
    existing_vias: List[Tuple[float, float, float]],
    min_center_dist: float,
    bbox: Tuple[float, float, float, float],
) -> bool:
    min_x, min_y, max_x, max_y = bbox
    if not (min_x + 0.5 <= x_mm <= max_x - 0.5 and min_y + 0.5 <= y_mm <= max_y - 0.5):
        return False
    for vx, vy, _ in existing_vias:
        if math.hypot(x_mm - vx, y_mm - vy) < min_center_dist:
            return False
    return True


def _format_rec(head: Dict[str, Any], body: Dict[str, Any]) -> str:
    return (
        f"{json.dumps(head, separators=(',', ':'), ensure_ascii=False)}"
        f"||{json.dumps(body, separators=(',', ':'), ensure_ascii=False)}|"
    )


def _make_via_line(
    net_name: str,
    x_mm: float,
    y_mm: float,
    hole_mm: float,
    via_mm: float,
    ticket: int,
) -> Tuple[str, str]:
    rid = f"fixvia_{uuid.uuid4().hex[:10]}"
    head = {"type": "VIA", "ticket": ticket, "id": rid}
    body = {
        "partitionId": "",
        "groupId": 0,
        "netName": net_name,
        "ruleName": "",
        "centerX": round(x_mm * MM_TO_MIL, 3),
        "centerY": round(y_mm * MM_TO_MIL, 3),
        "holeDiameter": round(hole_mm * MM_TO_MIL, 3),
        "viaDiameter": round(via_mm * MM_TO_MIL, 3),
        "viaType": "NORMAL",
        "topSolderExpansion": None,
        "bottomSolderExpansion": None,
        "locked": False,
        "unusedInnerLayers": [],
        "propagationDelay": 0,
    }
    return rid, _format_rec(head, body)


def _make_fill_rect_line(
    layer_id: int,
    net_name: str,
    x1_mm: float,
    y1_mm: float,
    x2_mm: float,
    y2_mm: float,
    ticket: int,
) -> Tuple[str, str]:
    rid = f"fixfill_{uuid.uuid4().hex[:10]}"
    ax1, ax2 = round(min(x1_mm, x2_mm) * MM_TO_MIL, 3), round(max(x1_mm, x2_mm) * MM_TO_MIL, 3)
    ay1, ay2 = round(min(y1_mm, y2_mm) * MM_TO_MIL, 3), round(max(y1_mm, y2_mm) * MM_TO_MIL, 3)
    head = {"type": "FILL", "ticket": ticket, "id": rid}
    body = {
        "partitionId": "",
        "groupId": 0,
        "netName": net_name,
        "layerId": layer_id,
        "width": 0.2,
        "fillStyle": "SOLID",
        "path": [[ax1, ay1, "L", ax2, ay1, ax2, ay2, ax1, ay2, ax1, ay1]],
        "locked": False,
        "zIndex": -1,
    }
    return rid, _format_rec(head, body)


def apply_physics_autofix(
    board: BoardModel,
    output_epcb2_path: str | Path,
    stackup: StackupConfig,
    rail_results: Optional[List[RailIRResult]] = None,
    return_path_results: Optional[List[ReturnPathResult]] = None,
    target_delta_t_c: float = 8.0,
    max_trace_width_mm: float = 3.0,
    run_validate: bool = True,
) -> Dict[str, Any]:
    """Surgically patch .epcb2 to fix IR-drop/thermal/via/return-path bottlenecks and validate."""
    src_path = Path(board.epcb_path)
    raw_lines = src_path.read_text(encoding="utf-8").splitlines()

    # Locate the PCB DOCHEAD section range and highest ticket number
    pcb_start = -1
    pcb_end = len(raw_lines)
    max_ticket = 100
    line_id_to_idx: Dict[str, int] = {}

    in_pcb = False
    for idx, line in enumerate(raw_lines):
        s = line.strip()
        if not s or "||" not in s:
            continue
        hs, rs = s.split("||", 1)
        if rs.endswith("|"):
            rs = rs[:-1]
        try:
            h = json.loads(hs)
            b = json.loads(rs) if rs else {}
        except Exception:
            continue
        tkt = h.get("ticket")
        if isinstance(tkt, int) and tkt > max_ticket:
            max_ticket = tkt
        rtype = h.get("type")
        if rtype == "DOCHEAD":
            if in_pcb:
                pcb_end = idx
                in_pcb = False
            elif b.get("docType") == "PCB":
                pcb_start = idx
                in_pcb = True
        elif in_pcb and rtype == "LINE" and b:
            rid = str(h.get("id", ""))
            if rid:
                line_id_to_idx[rid] = idx

    if pcb_start < 0:
        raise ValueError(f"Could not find PCB DOCHEAD section in {src_path}")

    ticket = max_ticket + 10
    patched_lines = list(raw_lines)
    inserted_pcb_lines: List[str] = []
    actions: List[AutofixAction] = []

    existing_vias: List[Tuple[float, float, float]] = [
        (v.cx, v.cy, v.outer_diameter) for v in board.vias
    ]
    has_gnd_plane = any(p.net.upper() in ("GND", "AGND", "DGND", "PGND") for p in board.pours)
    widened_ids = set()

    # 1. Power rail bottlenecks: widen narrow hot traces & add parallel power vias
    for rail_res in (rail_results or []):
        for tr_res in rail_res.trace_results:
            if tr_res.record_id in widened_ids:
                continue
            needs_widen = (
                tr_res.delta_t_c > target_delta_t_c
                or tr_res.current_density_a_mm2 > 35.0
                or (
                    rail_res.severity != "OK"
                    and tr_res.voltage_drop_mv > 12.0
                    and tr_res.width_mm < 1.5
                )
            )
            if not needs_widen:
                continue
            line_idx = line_id_to_idx.get(tr_res.record_id)
            if line_idx is None:
                continue

            is_internal = tr_res.layer_id not in (1, 2)
            w_ipc = ipc2152_recommended_width_mm(
                current_a=tr_res.current_a,
                target_delta_t_c=max(target_delta_t_c * 0.75, 4.0),
                copper_um=tr_res.copper_um,
                is_internal=is_internal,
                substrate=stackup.substrate,
                has_adjacent_plane=has_gnd_plane,
                min_width_mm=tr_res.width_mm,
            )
            w_ir = tr_res.width_mm * (tr_res.voltage_drop_mv / 8.0) if tr_res.voltage_drop_mv > 8.0 else tr_res.width_mm
            w_target = min(max_trace_width_mm, _round_up_step(max(w_ipc * 1.15, min(w_ir, max_trace_width_mm)), 0.1))
            if w_target <= tr_res.width_mm + 0.05:
                continue

            hs, rs = patched_lines[line_idx].split("||", 1)
            if rs.endswith("|"):
                rs = rs[:-1]
            h = json.loads(hs)
            b = json.loads(rs)
            b["width"] = round(w_target * MM_TO_MIL, 4)
            h["ticket"] = ticket
            ticket += 1
            patched_lines[line_idx] = _format_rec(h, b)
            widened_ids.add(tr_res.record_id)

            actions.append(
                AutofixAction(
                    action_type="widen_trace",
                    target_id=tr_res.record_id,
                    net_name=rail_res.net_name,
                    layer_id=tr_res.layer_id,
                    description=(
                        f"Widen trace {tr_res.record_id} ({rail_res.net_name}, L{tr_res.layer_id}) "
                        f"from {tr_res.width_mm:.2f} mm -> {w_target:.2f} mm "
                        f"(was ΔT={tr_res.delta_t_c:.1f}°C, J={tr_res.current_density_a_mm2:.1f} A/mm²)"
                    ),
                    details={
                        "old_width_mm": round(tr_res.width_mm, 3),
                        "new_width_mm": round(w_target, 3),
                        "before_delta_t_c": round(tr_res.delta_t_c, 2),
                    },
                )
            )

        for vr in rail_res.via_results:
            if vr.delta_t_c <= target_delta_t_c and vr.current_a <= 0.75:
                continue
            new_hole_mm = max(vr.hole_diameter_mm, 0.30)
            new_pad_mm = max(vr.via_diameter_mm, 0.60)
            i_per_via = ipc2152_via_max_current(
                target_delta_t_c=max(target_delta_t_c * 0.75, 4.5),
                hole_diameter_mm=new_hole_mm,
                plating_um=stackup.via_plating_um,
                substrate=stackup.substrate,
            )
            n_total = max(3, int(math.ceil(vr.current_a / max(i_per_via, 0.25))))
            n_to_add = min(5, max(2, n_total - 1))
            pitch = max(new_pad_mm + 0.28, 0.85)
            offsets = [
                (0.0, pitch), (0.0, -pitch), (pitch, 0.0), (-pitch, 0.0),
                (pitch, pitch), (pitch, -pitch), (-pitch, pitch), (-pitch, -pitch),
            ]
            placed = [(vr.x_mm, vr.y_mm)]
            added_ids: List[str] = []
            for dx, dy in offsets:
                if len(added_ids) >= n_to_add:
                    break
                nx, ny = vr.x_mm + dx, vr.y_mm + dy
                if not _via_clearance_ok(nx, ny, existing_vias, pitch * 0.88, board.bbox):
                    continue
                vid, vline = _make_via_line(rail_res.net_name, nx, ny, new_hole_mm, new_pad_mm, ticket)
                ticket += 1
                inserted_pcb_lines.append(vline)
                existing_vias.append((nx, ny, new_pad_mm))
                placed.append((nx, ny))
                added_ids.append(vid)

            if added_ids:
                xs = [p[0] for p in placed]
                ys = [p[1] for p in placed]
                pad_m = new_pad_mm * 0.65
                for lid in (1, 2):
                    _, fline = _make_fill_rect_line(
                        lid, rail_res.net_name,
                        min(xs) - pad_m, min(ys) - pad_m,
                        max(xs) + pad_m, max(ys) + pad_m,
                        ticket,
                    )
                    ticket += 1
                    inserted_pcb_lines.append(fline)
                actions.append(
                    AutofixAction(
                        action_type="add_parallel_via",
                        target_id=vr.record_id,
                        net_name=rail_res.net_name,
                        layer_id=None,
                        description=(
                            f"Added {len(added_ids)} parallel power vias ({new_hole_mm:.2f}/{new_pad_mm:.2f} mm) "
                            f"+ L1/L2 landing pads around via {vr.record_id} at ({vr.x_mm:.2f}, {vr.y_mm:.2f}) mm "
                            f"(was I={vr.current_a:.2f} A, ΔT={vr.delta_t_c:.1f}°C)"
                        ),
                        details={
                            "added_count": len(added_ids),
                            "added_via_ids": added_ids,
                            "before_current_a": round(vr.current_a, 3),
                            "before_delta_t_c": round(vr.delta_t_c, 2),
                        },
                    )
                )

    # 2. Return-path split crossings: add GND copper bridge FILL across split gap
    for rp in (return_path_results or []):
        if not rp.has_split_crossing and rp.severity == "OK":
            continue
        for cross in rp.split_crossings:
            sx, sy = cross.start_mm
            ex, ey = cross.end_mm
            dx, dy = ex - sx, ey - sy
            overlap = 1.0
            half_w = 1.5
            if abs(dx) >= abs(dy):
                x1, x2 = min(sx, ex) - overlap, max(sx, ex) + overlap
                y1, y2 = min(sy, ey) - half_w, max(sy, ey) + half_w
            else:
                x1, x2 = min(sx, ex) - half_w, max(sx, ex) + half_w
                y1, y2 = min(sy, ey) - overlap, max(sy, ey) + overlap

            fid, fline = _make_fill_rect_line(rp.reference_layer, rp.reference_net, x1, y1, x2, y2, ticket)
            ticket += 1
            inserted_pcb_lines.append(fline)
            actions.append(
                AutofixAction(
                    action_type="add_gnd_bridge",
                    target_id=fid,
                    net_name=rp.reference_net,
                    layer_id=rp.reference_layer,
                    description=(
                        f"Added '{rp.reference_net}' bridge on L{rp.reference_layer} across split at "
                        f"({cross.center_mm[0]:.2f}, {cross.center_mm[1]:.2f}) mm for '{rp.signal_net}' "
                        f"(was detour={rp.detour_ratio:.2f}x)"
                    ),
                    details={
                        "signal_net": rp.signal_net,
                        "rect_mm": [round(x1, 2), round(y1, 2), round(x2, 2), round(y2, 2)],
                        "before_detour_ratio": round(rp.detour_ratio, 3) if rp.connected else None,
                    },
                )
            )

    # Splice inserted records at end of PCB DOCHEAD section & write LF file
    final_lines = patched_lines[:pcb_end] + inserted_pcb_lines + patched_lines[pcb_end:]
    out_p = Path(output_epcb2_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with out_p.open("w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(final_lines) + "\n")

    validation = run_lceda_format_validate(out_p) if run_validate else {"status": "SKIPPED"}
    return {
        "fixed_epcb2_path": str(out_p),
        "action_count": len(actions),
        "actions": [a.to_dict() for a in actions],
        "validation": validation,
    }
