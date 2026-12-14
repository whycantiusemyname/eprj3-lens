"""Interactive single-file HTML5 CAD Microscope Workbench generator (View #6).

Zero external CDN dependencies — opens offline in Chrome/Edge with real-time
pan/zoom, per-layer visibility & opacity sliders, bottom-view X mirror flip,
pure-fact annotations (Pin-1 markers, pin numbers, RefDes, CPL rotation arrows,
real Gerber GTO strokes), dual-source Onion-Diff & Split-Curtain viewer,
net highlighting, GND island coloring, verification findings focus, and
2D IR-drop thermal / geodesic return-path overlays.
"""

from __future__ import annotations

import base64
import html as html_lib
import io
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from PIL import Image

from ..analysis import analyze_net_islands
from ..models import BoardModel, FabPack, GerberLayer
from ..spatial import fill_to_polygon, pad_to_polygon, pour_to_polygons
from .raster import _THERMAL_LUT


def _poly_coords(poly: Any) -> List[List[float]]:
    if poly is None or poly.is_empty:
        return []
    if poly.geom_type == "MultiPolygon":
        out: List[List[float]] = []
        for g in poly.geoms:
            out.extend(_poly_coords(g))
        return out
    if poly.geom_type != "Polygon":
        return []
    return [[round(x, 3), round(y, 3)] for x, y in poly.exterior.coords]


def _serialize_gerber_layer(layer: Optional[GerberLayer]) -> List[Dict[str, Any]]:
    """Serialize dark-polarity RS-274X primitives into compact JSON records."""
    if layer is None:
        return []
    out: List[Dict[str, Any]] = []
    for prim in layer.primitives:
        if not prim.polarity:
            continue
        if prim.kind == "polygon" and len(prim.points) >= 3:
            out.append({"k": "p", "pts": [[round(x, 3), round(y, 3)] for x, y in prim.points]})
        elif prim.kind == "circle":
            out.append(
                {
                    "k": "c",
                    "x": round(prim.cx, 3),
                    "y": round(prim.cy, 3),
                    "r": round(prim.radius, 3),
                }
            )
        elif prim.kind in ("line", "arc") and len(prim.points) >= 2:
            out.append(
                {
                    "k": "l",
                    "w": round(max(prim.width, 0.04), 3),
                    "pts": [[round(x, 3), round(y, 3)] for x, y in prim.points],
                }
            )
    return out


def _serialize_compare_board(compare_board: Optional[BoardModel]) -> Optional[Dict[str, Any]]:
    """Serialize comparison board copper pads, tracks, and vias for Onion-Diff / Curtain."""
    if compare_board is None:
        return None
    pads_js = []
    for p in compare_board.pads:
        pg = pad_to_polygon(p)
        pads_js.append(
            {
                "d": p.designator,
                "pin": p.pin_num,
                "net": p.net,
                "l": p.layer_id,
                "x": round(p.cx, 3),
                "y": round(p.cy, 3),
                "hd": round(p.hole_diameter, 3),
                "pts": _poly_coords(pg),
            }
        )
    tracks_js = [
        {
            "l": t.layer_id,
            "net": t.net,
            "x1": round(t.x1, 3),
            "y1": round(t.y1, 3),
            "x2": round(t.x2, 3),
            "y2": round(t.y2, 3),
            "w": round(t.width, 3),
        }
        for t in compare_board.tracks
    ]
    vias_js = [
        {
            "net": v.net,
            "x": round(v.cx, 3),
            "y": round(v.cy, 3),
            "od": round(v.outer_diameter, 3),
            "hd": round(v.hole_diameter, 3),
        }
        for v in compare_board.vias
    ]
    return {
        "title": compare_board.title,
        "pads": pads_js,
        "tracks": tracks_js,
        "vias": vias_js,
    }


def _encode_ir_heatmap_data_url(ir_result: Any) -> Optional[Dict[str, Any]]:
    """Encode 2D multi-layer IR-drop thermal grid as a compact RGBA PNG data URL aligned to mm bbox."""
    if ir_result is None:
        return None
    ny, nx = ir_result.grid_shape
    combined_drop = np.full((ny, nx), np.nan, dtype=np.float64)
    combined_mask = np.zeros((ny, nx), dtype=bool)
    for lid in ir_result.layers:
        m = ir_result.copper_masks.get(lid)
        d = ir_result.ir_drop_mv_maps.get(lid)
        if m is None or d is None:
            continue
        combined_mask |= m
        with np.errstate(invalid="ignore"):
            combined_drop = np.where(
                m,
                np.where(np.isfinite(combined_drop), np.fmax(combined_drop, d), d),
                combined_drop,
            )
    vmax = max(ir_result.max_ir_drop_mv, 1.0)
    rgba = np.zeros((ny, nx, 4), dtype=np.uint8)
    valid = combined_mask & np.isfinite(combined_drop)
    if np.any(valid):
        safe_drop = np.where(valid, combined_drop, 0.0)
        idx = np.rint(np.clip(safe_drop / vmax, 0.0, 1.0) * 255.0).astype(np.uint8)
        rgba[valid, :3] = _THERMAL_LUT[idx][valid]
        rgba[valid, 3] = 215
    # Flip vertically because grid row 0 is y_min (Y-up) while image row 0 is y_max (Y-down)
    img = Image.fromarray(rgba[::-1], mode="RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    ox, oy = ir_result.grid_origin_mm
    h = ir_result.grid_pitch_mm
    return {
        "data_url": f"data:image/png;base64,{b64}",
        "bbox": [round(ox, 3), round(oy, 3), round(ox + (nx - 1) * h, 3), round(oy + (ny - 1) * h, 3)],
        "net": ir_result.net_name,
        "max_drop_mv": round(ir_result.max_ir_drop_mv, 2),
        "max_dt_c": round(ir_result.max_delta_t_c, 1),
        "max_j": round(ir_result.max_current_density_a_mm2, 1),
        "r_eff_mohm": round(ir_result.effective_resistance_mohm, 1),
        "severity": ir_result.severity,
        "hotspot": [round(ir_result.hotspot_xy_mm[0], 3), round(ir_result.hotspot_xy_mm[1], 3)],
        "vias": [
            {
                "x": round(v.x_mm, 3),
                "y": round(v.y_mm, 3),
                "i": round(v.current_a, 2),
                "dt": round(v.delta_t_c, 1),
                "sev": v.severity,
            }
            for v in ir_result.via_results[:12]
            if v.current_a >= 0.05
        ],
    }


def _serialize_board_for_workbench(
    board: BoardModel,
    fab_pack: Optional[FabPack] = None,
    verify_report: Optional[Dict[str, Any]] = None,
    ir_result: Optional[Any] = None,
    return_path_result: Optional[Any] = None,
    compare_board: Optional[BoardModel] = None,
) -> Dict[str, Any]:
    """Serialize board geometry into compact JSON for smooth HTML5 Canvas rendering."""
    pads_js = []
    for p in board.pads:
        pg = pad_to_polygon(p)
        sm_t: List[List[float]] = []
        sm_b: List[List[float]] = []
        if p.layer_id in (1, 12):
            exp_t = p.top_solder_expansion if p.top_solder_expansion is not None else 0.0508
            sm_t = _poly_coords(pad_to_polygon(p, expansion_mm=exp_t))
        if p.layer_id in (2, 12):
            exp_b = p.bot_solder_expansion if p.bot_solder_expansion is not None else 0.0508
            sm_b = _poly_coords(pad_to_polygon(p, expansion_mm=exp_b))
        pm_coords: List[List[float]] = []
        if p.is_smd and not p.paste_disabled:
            pm_exp = p.top_paste_expansion if p.layer_id == 1 else p.bot_paste_expansion
            pm_coords = _poly_coords(pad_to_polygon(p, expansion_mm=(pm_exp or 0.0)))
        pads_js.append(
            {
                "d": p.designator,
                "pin": p.pin_num,
                "net": p.net,
                "l": p.layer_id,
                "x": round(p.cx, 3),
                "y": round(p.cy, 3),
                "hd": round(p.hole_diameter, 3),
                "ep": p.is_epad,
                "pts": _poly_coords(pg),
                "sm": sm_t,
                "sm_b": sm_b,
                "pm": pm_coords,
            }
        )

    tracks_js = [
        {
            "l": t.layer_id,
            "net": t.net,
            "x1": round(t.x1, 3),
            "y1": round(t.y1, 3),
            "x2": round(t.x2, 3),
            "y2": round(t.y2, 3),
            "w": round(t.width, 3),
        }
        for t in board.tracks
    ]

    vias_js = [
        {
            "net": v.net,
            "x": round(v.cx, 3),
            "y": round(v.cy, 3),
            "od": round(v.outer_diameter, 3),
            "hd": round(v.hole_diameter, 3),
        }
        for v in board.vias
    ]

    fab_drills_js = []
    if fab_pack and fab_pack.drill_files:
        for df in fab_pack.drill_files:
            for hit in df.hits:
                rec: Dict[str, Any] = {
                    "x": round(hit.x, 3),
                    "y": round(hit.y, 3),
                    "d": round(hit.diameter, 3),
                    "pl": 1 if hit.plated else 0,
                }
                if hit.slot_end is not None:
                    rec["se"] = [round(hit.slot_end[0], 3), round(hit.slot_end[1], 3)]
                fab_drills_js.append(rec)

    fills_js = []
    for f in board.fills:
        g = fill_to_polygon(f)
        if g is None:
            continue
        if g.geom_type == "MultiPolygon":
            for sub in g.geoms:
                fills_js.append({"l": f.layer_id, "net": f.net, "src": f.source_component, "pts": _poly_coords(sub)})
        else:
            fills_js.append({"l": f.layer_id, "net": f.net, "src": f.source_component, "pts": _poly_coords(g)})

    pours_js = []
    for pour in board.pours:
        for poly in pour_to_polygons(pour):
            pours_js.append({"l": pour.layer_id, "net": pour.net, "pts": _poly_coords(poly)})

    polys_js = [
        {
            "l": p.layer_id,
            "w": round(p.width, 3),
            "pts": [[round(x, 3), round(y, 3)] for x, y in p.points],
        }
        for p in board.polys
        if p.layer_id in (3, 4, 9, 10, 11, 13, 14) and len(p.points) >= 2
    ]

    texts_js = [
        {
            "l": t.layer_id,
            "txt": t.text,
            "x": round(t.x, 3),
            "y": round(t.y, 3),
            "sz": round(t.font_size, 3),
        }
        for t in board.texts
        if t.visible and t.layer_id in (3, 4) and t.text.strip()
    ]

    cpl_by_des: Dict[str, Any] = {}
    if fab_pack and fab_pack.cpl:
        for ce in fab_pack.cpl:
            if ce.designator:
                cpl_by_des[ce.designator.strip()] = ce

    comps_js = []
    for c in sorted(board.components.values(), key=lambda c: c.designator):
        pin1_xy = None
        if len(c.pads) >= 2:
            for p in c.pads:
                if p.pin_num.strip().upper() in ("1", "A1", "P1", "PIN1"):
                    pin1_xy = [round(p.cx, 3), round(p.cy, 3)]
                    break
        entry: Dict[str, Any] = {
            "d": c.designator,
            "dev": c.device_name,
            "fp": c.footprint_name,
            "l": c.layer_id,
            "x": round(c.x, 3),
            "y": round(c.y, 3),
            "ang": round(c.angle, 2),
            "bb": [round(v, 3) for v in c.bbox],
            "n": len(c.pads),
        }
        if pin1_xy is not None:
            entry["p1"] = pin1_xy
        ce = cpl_by_des.get(c.designator)
        if ce is not None and ce.rotation is not None:
            x, y = ce.xy or (c.x, c.y)
            entry["cpl"] = [round(x, 3), round(y, 3), round(ce.rotation, 2), ce.layer]
        comps_js.append(entry)

    # Pre-compute GND bottom & top islands for instant toggle
    islands_js = []
    for lid in (2, 1):
        res = analyze_net_islands(board, net_name="GND", layer_id=lid)
        if res.islands:
            for isl in res.islands:
                if isl.polygon is not None:
                    islands_js.append(
                        {
                            "id": isl.island_id,
                            "l": lid,
                            "pct": round(isl.area_pct, 1),
                            "area": round(isl.area_mm2, 2),
                            "w": round(isl.min_bridge_width_mm, 2),
                            "cx": round(isl.centroid[0], 3),
                            "cy": round(isl.centroid[1], 3),
                            "pseudo": isl.pseudo_connected,
                            "pts": _poly_coords(isl.polygon),
                        }
                    )
            break  # use bottom GND if present, else top

    gerber_gtp_js = _serialize_gerber_layer(fab_pack.gerbers.get("GTP") if fab_pack else None)
    gerber_gbs_js = _serialize_gerber_layer(fab_pack.gerbers.get("GBS") if fab_pack else None)
    gerber_gto_js = _serialize_gerber_layer(fab_pack.gerbers.get("GTO") if fab_pack else None)

    findings_js = []
    if verify_report:
        for f in verify_report.get("findings", []):
            findings_js.append(
                {
                    "code": f.get("code", ""),
                    "sev": f.get("severity", "WARNING"),
                    "msg": f.get("message", ""),
                    "bb": f.get("bbox_mm"),
                    "xy": f.get("xy_mm") or f.get("via_xy_mm") or f.get("pad_xy_mm"),
                }
            )

    rp_js = None
    if return_path_result is not None:
        rp_js = {
            "sig_net": return_path_result.signal_net,
            "ref_net": return_path_result.reference_net,
            "detour": round(return_path_result.detour_ratio, 2) if return_path_result.connected else None,
            "sev": return_path_result.severity,
            "sig_pts": [[round(x, 3), round(y, 3)] for x, y in return_path_result.signal_points_mm],
            "ret_pts": [[round(x, 3), round(y, 3)] for x, y in return_path_result.return_points_mm[::2]]
            if len(return_path_result.return_points_mm) > 400
            else [[round(x, 3), round(y, 3)] for x, y in return_path_result.return_points_mm],
            "splits": [
                {
                    "s": [round(c.start_mm[0], 3), round(c.start_mm[1], 3)],
                    "e": [round(c.end_mm[0], 3), round(c.end_mm[1], 3)],
                    "c": [round(c.center_mm[0], 3), round(c.center_mm[1], 3)],
                    "gap": round(c.gap_length_mm, 2),
                }
                for c in return_path_result.split_crossings
            ],
        }

    return {
        "title": board.title,
        "bbox": [round(v, 3) for v in board.bbox],
        "nets": sorted(set(n for n in board.nets if n)),
        "outline": [[[round(x, 3), round(y, 3)] for x, y in ring] for ring in board.board_outline],
        "stiffener": [[[round(x, 3), round(y, 3)] for x, y in ring] for ring in board.stiffener_outlines],
        "components": comps_js,
        "pads": pads_js,
        "tracks": tracks_js,
        "vias": vias_js,
        "fab_drills": fab_drills_js,
        "fills": fills_js,
        "pours": pours_js,
        "polys": polys_js,
        "texts": texts_js,
        "gnd_islands": islands_js,
        "gerber_gtp": gerber_gtp_js,
        "gerber_gbs": gerber_gbs_js,
        "gerber_gto": gerber_gto_js,
        "compare_layer": _serialize_compare_board(compare_board),
        "findings": findings_js,
        "empty_findings_text": "Verification not run" if verify_report is None else "0 findings — Clean!",
        "physics_ir": _encode_ir_heatmap_data_url(ir_result),
        "physics_rp": rp_js,
    }


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>eprj3-lens Microscope Workbench — __TITLE__</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: #0b0e14; color: #dbe6f5; font-family: 'Segoe UI', Consolas, system-ui, sans-serif; display: flex; height: 100vh; overflow: hidden; }
  #sidebar { width: 344px; background: #111620; border-right: 1px solid #233044; display: flex; flex-direction: column; overflow-y: auto; padding: 11px; gap: 10px; }
  #main { flex: 1; display: flex; flex-direction: column; position: relative; min-width: 0; }
  #topbar { height: 46px; background: #10151f; border-bottom: 1px solid #233044; display: flex; align-items: center; padding: 0 12px; gap: 8px; flex-wrap: nowrap; overflow: hidden; }
  #canvas-wrap { flex: 1; position: relative; overflow: hidden; background: #0e1117; cursor: grab; user-select: none; }
  #canvas-wrap.dragging { cursor: grabbing; }
  #canvas-wrap.curtain-hover { cursor: ew-resize; }
  canvas { display: block; width: 100%; height: 100%; }
  h1 { font-size: 15px; color: #7cd4ff; letter-spacing: 0.4px; }
  h2 { font-size: 11px; text-transform: uppercase; color: #8aa3c2; margin-bottom: 6px; letter-spacing: 0.6px; display: flex; justify-content: space-between; align-items: center; }
  .card { background: #161d2b; border: 1px solid #243247; border-radius: 7px; padding: 9px 10px; }
  .preset-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; }
  .diff-grid { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 5px; }
  button { background: #1e293b; color: #dbe6f5; border: 1px solid #32445e; border-radius: 5px; padding: 5px 8px; font-size: 11.5px; cursor: pointer; transition: 0.12s; white-space: nowrap; }
  button:hover { background: #293850; border-color: #5ea8e8; }
  button.active { background: #124873; border-color: #53c6ff; color: #fff; font-weight: 600; }
  button.mirror-on { background: #5a224d; border-color: #ff69d4; color: #ffe6f7; font-weight: 700; }
  .layer-row { display: grid; grid-template-columns: 16px 12px 1fr 68px 30px; align-items: center; gap: 6px; padding: 2.5px 0; font-size: 11.5px; }
  .layer-label { cursor: pointer; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #d6e4f5; }
  .layer-pct { font-family: Consolas, monospace; font-size: 10px; color: #8ba6c7; text-align: right; }
  .swatch { width: 11px; height: 11px; border-radius: 3px; display: inline-block; border: 1px solid rgba(255,255,255,0.32); }
  .annot-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 4px 8px; }
  .annot-row { display: flex; align-items: center; gap: 6px; font-size: 11.5px; cursor: pointer; padding: 2px 0; color: #d6e4f5; }
  .annot-row input { width: auto; }
  .muted { color: #67809e; font-size: 10px; }
  select, input[type="text"], input:not([type]) { width: 100%; background: #0e131d; color: #dbe6f5; border: 1px solid #2d3e56; border-radius: 5px; padding: 5px 8px; font-size: 12px; }
  input[type="checkbox"] { width: 14px; height: 14px; accent-color: #46b8ff; cursor: pointer; }
  input[type="range"] { width: 100%; height: 4px; accent-color: #53c6ff; cursor: pointer; background: #26364d; border-radius: 3px; padding: 0; border: none; }
  .slider-row { display: flex; align-items: center; gap: 8px; margin-top: 7px; font-size: 11px; color: #9cb4d1; }
  .list-scroll { max-height: 155px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px; margin-top: 6px; }
  .item-btn { text-align: left; padding: 5px 7px; font-size: 11px; display: flex; justify-content: space-between; align-items: center; }
  .badge-err { background: #6b152a; color: #ff809f; padding: 1px 5px; border-radius: 3px; font-weight: 700; font-size: 10px; }
  .badge-warn { background: #5a410b; color: #ffd059; padding: 1px 5px; border-radius: 3px; font-weight: 700; font-size: 10px; }
  #hud { position: absolute; bottom: 12px; left: 12px; background: rgba(10,14,20,0.88); border: 1px solid #30425c; border-radius: 6px; padding: 6px 10px; font-family: Consolas, monospace; font-size: 12px; color: #a7d8ff; pointer-events: none; }
  #mirror-badge { position: absolute; top: 12px; right: 14px; display: none; background: rgba(94, 24, 78, 0.92); border: 1.5px solid #ff6bd6; border-radius: 6px; padding: 5px 11px; font-family: Consolas, monospace; font-size: 12px; font-weight: 700; letter-spacing: 0.6px; color: #ffe6f8; box-shadow: 0 2px 12px rgba(255,80,200,0.28); pointer-events: none; }
  #diff-badges { position: absolute; top: 12px; left: 12px; right: 12px; display: none; justify-content: space-between; pointer-events: none; }
  .diff-pill { background: rgba(11,16,24,0.9); border: 1px solid #355070; border-radius: 5px; padding: 4px 9px; font-family: Consolas, monospace; font-size: 11px; font-weight: 700; }
  .pill-left { color: #53ecff; border-color: #259bb8; }
  .pill-right { color: #ff7bd0; border-color: #b83b8a; }
</style>
</head>
<body>
<div id="sidebar">
  <div>
    <h1>eprj3-lens Workbench</h1>
    <div style="font-size:11px;color:#7e97b4;margin-top:2px;" id="board-meta"></div>
  </div>

  <div class="card">
    <h2>View Presets</h2>
    <div class="preset-grid">
      <button onclick="applyPreset('all')" id="btn-all" class="active">All Stackup</button>
      <button onclick="applyPreset('smt_stencil')" id="btn-smt_stencil">SMT Stencil</button>
      <button onclick="applyPreset('silk_check')" id="btn-silk_check">Silk Check</button>
      <button onclick="applyPreset('fpc_stiffener')" id="btn-fpc_stiffener">FPC Stiffener</button>
      <button onclick="applyPreset('copper_top')" id="btn-copper_top">Top Copper</button>
      <button onclick="applyPreset('copper_bot')" id="btn-copper_bot">Bot Copper</button>
      <button onclick="applyPreset('gnd_islands')" id="btn-gnd_islands">GND Islands</button>
      <button onclick="applyPreset('gerber_gtp')" id="btn-gerber_gtp">Gerber Diff</button>
      <button onclick="applyPreset('ir_drop')" id="btn-ir_drop">IR-Drop Thermal</button>
      <button onclick="applyPreset('return_path')" id="btn-return_path">Return Path</button>
    </div>
    <div id="physics-badge" style="font-size:11px;color:#ffb86c;margin-top:6px;"></div>
  </div>

  <div class="card">
    <h2>Dual-Source Diff / Curtain <span class="muted" id="diff-src-hint"></span></h2>
    <div class="diff-grid">
      <button onclick="setDiffMode('off')" id="btn-diff-off" class="active">Normal</button>
      <button onclick="setDiffMode('onion')" id="btn-diff-onion">Onion Diff</button>
      <button onclick="setDiffMode('curtain')" id="btn-diff-curtain">Split Curtain</button>
    </div>
    <div style="margin-top:6px;">
      <select id="diff-target" onchange="setDiffTarget(this.value)"></select>
    </div>
    <div class="slider-row" id="curtain-slider-row" style="display:none;">
      <span style="min-width:52px;">Curtain</span>
      <input type="range" id="curtain-range" min="0" max="100" value="50" oninput="setCurtainPct(this.value)" />
      <span id="curtain-pct" style="min-width:34px;text-align:right;font-family:Consolas;">50%</span>
    </div>
  </div>

  <div class="card">
    <h2>Annotations (Pure Fact)</h2>
    <div class="annot-grid" id="annot-toggles"></div>
  </div>

  <div class="card">
    <h2>Layers &amp; Opacity <span class="muted">0–100%</span></h2>
    <div id="layer-toggles"></div>
  </div>

  <div class="card">
    <h2>Net Highlight (Ctrl+Click)</h2>
    <select id="net-select" onchange="setHighlightNet(this.value)">
      <option value="">-- None (Full Brightness) --</option>
    </select>
  </div>

  <div class="card">
    <h2>Verification Findings (<span id="finding-count">0</span>)</h2>
    <div class="list-scroll" id="findings-list"></div>
  </div>

  <div class="card">
    <h2>Components (<span id="comp-count">0</span>)</h2>
    <input id="comp-filter" placeholder="Search U1, R1, C2..." oninput="renderCompList()" />
    <div class="list-scroll" id="comp-list"></div>
  </div>
</div>

<div id="main">
  <div id="topbar">
    <strong style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:260px;" id="top-title"></strong>
    <button onclick="fitBoard()">Fit Board</button>
    <button onclick="zoomBy(1.35)">Zoom +</button>
    <button onclick="zoomBy(0.74)">Zoom -</button>
    <button onclick="toggleMirror()" id="btn-mirror" title="Flip X axis for Bottom View (Hotkey: M)">Mirror X / Bottom View</button>
    <span style="margin-left:auto;font-size:11px;color:#8aa3c2;white-space:nowrap;">Scroll: Zoom | Drag: Pan | Ctrl+Click: Net | M: Mirror</span>
  </div>
  <div id="canvas-wrap">
    <canvas id="cv"></canvas>
    <div id="diff-badges">
      <div class="diff-pill pill-left" id="diff-pill-left">LEFT: SOURCE</div>
      <div class="diff-pill pill-right" id="diff-pill-right">RIGHT: COMPARE</div>
    </div>
    <div id="mirror-badge">BOTTOM VIEW (MIRRORED)</div>
    <div id="hud">X: 0.00 mm | Y: 0.00 mm | Scale: 20 px/mm</div>
  </div>
</div>

<script>
const DATA = __BOARD_JSON__;

const LAYERS = [
  { key: 'outline',          label: 'GKO Outline',          color: '#f048eb', on: true,  op: 100 },
  { key: 'stiffener',        label: 'GME Stiffener',        color: '#2ddca5', on: true,  op: 75 },
  { key: 'stiffener_danger', label: '0.8mm Stiffener Halo', color: '#ff3048', on: false, op: 65 },
  { key: 'bot_pour',         label: 'Bot Pour (GBL)',       color: '#235fc8', on: true,  op: 45 },
  { key: 'bot_cu',           label: 'Bot Copper (GBL)',     color: '#3484ff', on: true,  op: 90 },
  { key: 'top_pour',         label: 'Top Pour (GTL)',       color: '#c32d37', on: true,  op: 45 },
  { key: 'top_cu',           label: 'Top Copper (GTL)',     color: '#eb4444', on: true,  op: 92 },
  { key: 'pads',             label: 'Pads (SMD/PTH)',       color: '#ff664a', on: true,  op: 100 },
  { key: 'vias',             label: 'Vias/Drills (DRL)',    color: '#d2dae4', on: true,  op: 100 },
  { key: 'gts',              label: 'Top Mask (GTS)',       color: '#9b59ff', on: true,  op: 45 },
  { key: 'gbs',              label: 'Bot Mask (GBS)',       color: '#3ec6ff', on: false, op: 45 },
  { key: 'gtp',              label: 'Top Paste (GTP)',      color: '#66f0da', on: false, op: 65 },
  { key: 'gta',              label: 'L9 Assembly (GTA)',    color: '#ffa500', on: false, op: 65 },
  { key: 'gerber_overlay',   label: 'Real Gerber Overlay',  color: '#ff24b2', on: false, op: 75 },
  { key: 'top_silk',         label: 'Top Silk (GTO)',       color: '#ffe05c', on: true,  op: 100 },
  { key: 'bot_silk',         label: 'Bot Silk (GBO)',       color: '#6ee182', on: true,  op: 90 },
  { key: 'islands',          label: 'GND Islands',          color: '#00ffa8', on: false, op: 80 },
  { key: 'ir_drop',          label: '2D IR-Drop Thermal',   color: '#fca616', on: Boolean(DATA.physics_ir), op: 86 },
  { key: 'return_path',      label: 'Geodesic Return Path', color: '#00f5ff', on: Boolean(DATA.physics_rp), op: 100 },
];

const ANNOTATIONS = [
  { key: 'pin1',       label: 'Pin-1 Markers',     on: true },
  { key: 'pin_nums',   label: 'Pin Numbers',       on: true },
  { key: 'refdes',     label: 'RefDes',            on: false },
  { key: 'cpl_arrows', label: 'CPL 0°/Rot Arrows', on: false },
  { key: 'real_gto',   label: 'Real GTO Strokes',  on: false },
];

const ISLAND_COLORS = ['#00ffa8','#ff2aa8','#ffd600','#00c8ff','#ff7000','#b85cff','#a0ff28'];

const HAS_COMPARE = Boolean(DATA.compare_layer && ((DATA.compare_layer.pads||[]).length || (DATA.compare_layer.tracks||[]).length));
const HAS_GERBER_GTP = Boolean((DATA.gerber_gtp||[]).length);
const HAS_GERBER_GBS = Boolean((DATA.gerber_gbs||[]).length);
const HAS_GERBER_GTO = Boolean((DATA.gerber_gto||[]).length);
const HAS_ANY_GERBER = HAS_GERBER_GTP || HAS_GERBER_GBS || HAS_GERBER_GTO;

let irImg = null;
if (DATA.physics_ir && DATA.physics_ir.data_url) {
  irImg = new Image();
  irImg.onload = () => draw();
  irImg.src = DATA.physics_ir.data_url;
}
(function(){
  const pb = document.getElementById('physics-badge');
  const parts = [];
  if (DATA.physics_ir) parts.push(`IR(${DATA.physics_ir.net}): ${DATA.physics_ir.max_drop_mv}mV, dT=${DATA.physics_ir.max_dt_c}C [${DATA.physics_ir.severity}]`);
  if (DATA.physics_rp) parts.push(`Ret(${DATA.physics_rp.sig_net}): ${DATA.physics_rp.detour||'OPEN'}x [${DATA.physics_rp.sev}]`);
  pb.textContent = parts.join(' | ');
})();

const state = {
  scale: 20,
  ox: 0,
  oy: 0,
  mirrorX: false,
  dragging: false,
  draggingCurtain: false,
  lastX: 0,
  lastY: 0,
  highlightNet: '',
  focusReticle: null,
  diffMode: 'off', // 'off' | 'onion' | 'curtain'
  diffTarget: HAS_COMPARE ? 'compare_board' : (HAS_ANY_GERBER ? 'gerber_fab' : 'bot_vs_top'),
  curtainPct: 50,
  layers: Object.fromEntries(LAYERS.map(l => [l.key, l.on])),
  opacity: Object.fromEntries(LAYERS.map(l => [l.key, l.op / 100])),
  annot: Object.fromEntries(ANNOTATIONS.map(a => [a.key, a.on])),
};

const cv = document.getElementById('cv');
const ctx = cv.getContext('2d');
const wrap = document.getElementById('canvas-wrap');
const hud = document.getElementById('hud');
const mirrorBadge = document.getElementById('mirror-badge');
const diffBadges = document.getElementById('diff-badges');
const diffPillLeft = document.getElementById('diff-pill-left');
const diffPillRight = document.getElementById('diff-pill-right');

document.getElementById('top-title').textContent = DATA.title;
document.getElementById('board-meta').textContent =
  `${DATA.components.length} comps | ${DATA.pads.length} pads | ${DATA.tracks.length} tracks | ${DATA.vias.length} vias`;
document.getElementById('comp-count').textContent = DATA.components.length;
document.getElementById('finding-count').textContent = DATA.findings.length;

function escHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function renderLayerControls() {
  const lt = document.getElementById('layer-toggles');
  lt.innerHTML = '';
  LAYERS.forEach(l => {
    const pct = Math.round((state.opacity[l.key] ?? 1) * 100);
    const row = document.createElement('div');
    row.className = 'layer-row';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = Boolean(state.layers[l.key]);
    cb.onchange = () => { state.layers[l.key] = cb.checked; draw(); };

    const sw = document.createElement('span');
    sw.className = 'swatch';
    sw.style.background = l.color;

    const lbl = document.createElement('span');
    lbl.className = 'layer-label';
    lbl.textContent = l.label;
    lbl.title = l.label;
    lbl.onclick = () => { cb.checked = !cb.checked; state.layers[l.key] = cb.checked; draw(); };

    const rng = document.createElement('input');
    rng.type = 'range';
    rng.min = '0'; rng.max = '100'; rng.value = String(pct);
    rng.title = `${l.label} opacity`;

    const pctEl = document.createElement('span');
    pctEl.className = 'layer-pct';
    pctEl.textContent = `${pct}%`;

    rng.oninput = () => {
      const v = Number(rng.value);
      state.opacity[l.key] = v / 100;
      pctEl.textContent = `${v}%`;
      if (v > 0 && !state.layers[l.key]) {
        state.layers[l.key] = true;
        cb.checked = true;
      }
      draw();
    };

    row.appendChild(cb);
    row.appendChild(sw);
    row.appendChild(lbl);
    row.appendChild(rng);
    row.appendChild(pctEl);
    lt.appendChild(row);
  });
}

function renderAnnotationControls() {
  const at = document.getElementById('annot-toggles');
  at.innerHTML = '';
  ANNOTATIONS.forEach(a => {
    const lbl = document.createElement('label');
    lbl.className = 'annot-row';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = Boolean(state.annot[a.key]);
    cb.onchange = () => { state.annot[a.key] = cb.checked; draw(); };
    const sp = document.createElement('span');
    let extra = '';
    if (a.key === 'real_gto' && !HAS_GERBER_GTO) extra = ' (0)';
    else if (a.key === 'real_gto') extra = ` (${DATA.gerber_gto.length})`;
    sp.textContent = a.label + extra;
    lbl.appendChild(cb);
    lbl.appendChild(sp);
    at.appendChild(lbl);
  });
}

function initDiffControls() {
  const sel = document.getElementById('diff-target');
  sel.innerHTML = '';
  const opts = [];
  if (HAS_COMPARE) {
    opts.push({ v: 'compare_board', t: `Compare Board: ${DATA.compare_layer.title || 'Compare'}` });
  }
  if (HAS_ANY_GERBER) {
    const tags = [];
    if (HAS_GERBER_GTP) tags.push('GTP');
    if (HAS_GERBER_GBS) tags.push('GBS');
    if (HAS_GERBER_GTO) tags.push('GTO');
    opts.push({ v: 'gerber_fab', t: `Source vs Real Gerber (${tags.join('/')})` });
  }
  opts.push({ v: 'bot_vs_top', t: 'Top Copper vs Bot Copper' });
  opts.forEach(o => {
    const opt = document.createElement('option');
    opt.value = o.v; opt.textContent = o.t;
    sel.appendChild(opt);
  });
  sel.value = state.diffTarget;
  document.getElementById('diff-src-hint').textContent =
    HAS_COMPARE ? 'Board+Board' : (HAS_ANY_GERBER ? 'Src+Gerber' : 'Top/Bot');
}

function initStaticLists() {
  const ns = document.getElementById('net-select');
  DATA.nets.forEach(n => {
    const opt = document.createElement('option');
    opt.value = n; opt.textContent = n;
    ns.appendChild(opt);
  });

  const fl = document.getElementById('findings-list');
  fl.innerHTML = '';
  if (!DATA.findings.length) {
    fl.textContent = DATA.empty_findings_text;
  } else {
    DATA.findings.forEach(f => {
      const btn = document.createElement('button');
      btn.className = 'item-btn';
      const cls = f.sev === 'ERROR' ? 'badge-err' : 'badge-warn';
      btn.innerHTML = `<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:230px;" title="${escHtml(f.msg)}">${escHtml(f.code)}</span><span class="${cls}">${escHtml(f.sev)}</span>`;
      btn.onclick = () => {
        if (f.bb) focusBBox(f.bb, 2.0);
        else if (f.xy) focusBBox([f.xy[0]-2, f.xy[1]-2, f.xy[0]+2, f.xy[1]+2], 1.5);
        state.focusReticle = f.xy || (f.bb ? [(f.bb[0]+f.bb[2])/2, (f.bb[1]+f.bb[3])/2] : null);
        draw();
      };
      fl.appendChild(btn);
    });
  }
  renderCompList();
}

function renderCompList() {
  const q = (document.getElementById('comp-filter').value || '').toUpperCase();
  const cl = document.getElementById('comp-list');
  cl.innerHTML = '';
  DATA.components.filter(c => !q || c.d.toUpperCase().includes(q) || (c.dev||'').toUpperCase().includes(q)).slice(0, 120).forEach(c => {
    const btn = document.createElement('button');
    btn.className = 'item-btn';
    btn.innerHTML = `<strong>${escHtml(c.d)}</strong><span style="color:#8aa3c2;">${c.l===2?'BOT':'TOP'} · ${c.n}p</span>`;
    btn.onclick = () => { focusBBox(c.bb, 2.0); state.focusReticle = [c.x, c.y]; draw(); };
    cl.appendChild(btn);
  });
}

function applyPreset(name) {
  document.querySelectorAll('.preset-grid button').forEach(b => b.classList.remove('active'));
  const el = document.getElementById('btn-' + name);
  if (el) el.classList.add('active');
  const set = (keys) => LAYERS.forEach(l => state.layers[l.key] = keys.includes(l.key));
  if (name === 'all') set(['outline','stiffener','bot_pour','bot_cu','top_pour','top_cu','pads','vias','gts','top_silk','bot_silk']);
  else if (name === 'smt_stencil') set(['outline','top_cu','pads','vias','gts','gtp','gta']);
  else if (name === 'silk_check') {
    set(['outline','pads','vias','gts','gbs','top_silk','bot_silk']);
    if (HAS_GERBER_GTO) { state.annot.real_gto = true; renderAnnotationControls(); }
  }
  else if (name === 'fpc_stiffener') set(['outline','stiffener','stiffener_danger','top_cu','bot_cu','pads','vias','top_silk']);
  else if (name === 'copper_top') set(['outline','top_pour','top_cu','pads','vias','gts']);
  else if (name === 'copper_bot') set(['outline','bot_pour','bot_cu','pads','vias','gbs','bot_silk']);
  else if (name === 'gnd_islands') set(['outline','islands','vias','pads']);
  else if (name === 'gerber_gtp') set(['outline','pads','gtp','gbs','gerber_overlay','gta']);
  else if (name === 'ir_drop') set(['outline','pads','vias','ir_drop']);
  else if (name === 'return_path') set(['outline','bot_pour','pads','return_path']);
  renderLayerControls();
  draw();
}

function setHighlightNet(n) {
  state.highlightNet = n;
  document.getElementById('net-select').value = n;
  draw();
}

function setDiffMode(mode) {
  state.diffMode = mode;
  ['off','onion','curtain'].forEach(m => {
    const b = document.getElementById('btn-diff-' + m);
    if (b) b.classList.toggle('active', m === mode);
  });
  document.getElementById('curtain-slider-row').style.display = mode === 'curtain' ? 'flex' : 'none';
  updateDiffBadges();
  draw();
}

function setDiffTarget(t) {
  state.diffTarget = t;
  updateDiffBadges();
  draw();
}

function setCurtainPct(val) {
  state.curtainPct = Math.max(0, Math.min(100, Number(val)));
  document.getElementById('curtain-range').value = String(Math.round(state.curtainPct));
  document.getElementById('curtain-pct').textContent = `${Math.round(state.curtainPct)}%`;
  draw();
}

function updateDiffBadges() {
  if (state.diffMode === 'off') {
    diffBadges.style.display = 'none';
    return;
  }
  diffBadges.style.display = 'flex';
  const leftLabel = state.diffTarget === 'bot_vs_top'
    ? 'TOP COPPER (GTL)'
    : `SOURCE: ${DATA.title}`;
  let rightLabel = 'COMPARE';
  if (state.diffTarget === 'compare_board' && HAS_COMPARE) {
    rightLabel = `COMPARE: ${DATA.compare_layer.title || 'Redesigned'}`;
  } else if (state.diffTarget === 'gerber_fab') {
    rightLabel = 'REAL GERBER (GTP/GBS/GTO)';
  } else if (state.diffTarget === 'bot_vs_top') {
    rightLabel = 'BOT COPPER (GBL)';
  }
  if (state.diffMode === 'onion') {
    diffPillLeft.textContent = `CYAN: ${leftLabel}`;
    diffPillRight.textContent = `MAGENTA-AMBER: ${rightLabel}`;
  } else {
    diffPillLeft.textContent = `◀ LEFT: ${leftLabel}`;
    diffPillRight.textContent = `RIGHT: ${rightLabel} ▶`;
  }
}

function toggleMirror() {
  const cx = cv.width / 2, cy = cv.height / 2;
  const [mx, my] = toMm(cx, cy);
  state.mirrorX = !state.mirrorX;
  const dir = state.mirrorX ? -1 : 1;
  state.ox = cx - mx * dir * state.scale;
  state.oy = cy + my * state.scale;
  document.getElementById('btn-mirror').classList.toggle('mirror-on', state.mirrorX);
  mirrorBadge.style.display = state.mirrorX ? 'block' : 'none';
  draw();
}

function toPx(x, y) {
  const dir = state.mirrorX ? -1 : 1;
  return [x * dir * state.scale + state.ox, -y * state.scale + state.oy];
}
function toMm(px, py) {
  const dir = state.mirrorX ? -1 : 1;
  return [(px - state.ox) / (dir * state.scale), -(py - state.oy) / state.scale];
}

function focusBBox(bb, margin=2.0) {
  const x0 = bb[0] - margin, y0 = bb[1] - margin, x1 = bb[2] + margin, y1 = bb[3] + margin;
  const w = Math.max(0.5, x1 - x0), h = Math.max(0.5, y1 - y0);
  const s = Math.min((cv.width - 60) / w, (cv.height - 60) / h);
  state.scale = Math.max(2, Math.min(400, s));
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  const dir = state.mirrorX ? -1 : 1;
  state.ox = cv.width / 2 - cx * dir * state.scale;
  state.oy = cv.height / 2 + cy * state.scale;
  draw();
}
function fitBoard() { focusBBox(DATA.bbox, 2.5); }
function zoomBy(f) {
  const cx = cv.width / 2, cy = cv.height / 2;
  const [mx, my] = toMm(cx, cy);
  state.scale = Math.max(2, Math.min(500, state.scale * f));
  const dir = state.mirrorX ? -1 : 1;
  state.ox = cx - mx * dir * state.scale;
  state.oy = cy + my * state.scale;
  draw();
}

function drawPoly(pts, fill, stroke, lw=1) {
  if (!pts || pts.length < 2) return;
  ctx.beginPath();
  const p0 = toPx(pts[0][0], pts[0][1]);
  ctx.moveTo(p0[0], p0[1]);
  for (let i = 1; i < pts.length; i++) {
    const p = toPx(pts[i][0], pts[i][1]);
    ctx.lineTo(p[0], p[1]);
  }
  if (fill) { ctx.closePath(); ctx.fillStyle = fill; ctx.fill(); }
  if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
}

function drawGerberPrimitives(prims, fillCol, strokeCol, baseAlpha) {
  if (!prims || !prims.length || baseAlpha <= 0) return;
  ctx.save();
  ctx.globalAlpha = baseAlpha;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  prims.forEach(g => {
    if (g.k === 'p') {
      drawPoly(g.pts, fillCol, strokeCol, 1.4);
    } else if (g.k === 'c') {
      const [cx, cy] = toPx(g.x, g.y);
      ctx.beginPath();
      ctx.arc(cx, cy, Math.max(0.8, g.r * state.scale), 0, Math.PI * 2);
      if (fillCol) { ctx.fillStyle = fillCol; ctx.fill(); }
      if (strokeCol) { ctx.strokeStyle = strokeCol; ctx.lineWidth = 1.2; ctx.stroke(); }
    } else if (g.k === 'l') {
      drawPoly(g.pts, null, strokeCol || fillCol, Math.max(1.0, (g.w || 0.12) * state.scale));
    }
  });
  ctx.restore();
}

function netAlpha(net) {
  if (!state.highlightNet) return 1.0;
  return net === state.highlightNet ? 1.0 : 0.14;
}

function opOf(key) {
  const v = state.opacity[key];
  return v == null ? 1.0 : v;
}

function drawGrid() {
  const step = state.scale > 40 ? 1 : (state.scale > 15 ? 5 : 10);
  const [ax, ay] = toMm(0, 0);
  const [bx, by] = toMm(cv.width, cv.height);
  const gx0 = Math.min(ax, bx), gx1 = Math.max(ax, bx);
  const gy0 = Math.min(ay, by), gy1 = Math.max(ay, by);
  ctx.strokeStyle = '#1b2330'; ctx.lineWidth = 1;
  ctx.beginPath();
  for (let x = Math.floor(gx0 / step) * step; x <= gx1; x += step) {
    const [px] = toPx(x, 0);
    ctx.moveTo(px, 0); ctx.lineTo(px, cv.height);
  }
  for (let y = Math.floor(gy0 / step) * step; y <= gy1; y += step) {
    const [, py] = toPx(0, y);
    ctx.moveTo(0, py); ctx.lineTo(cv.width, py);
  }
  ctx.stroke();
}

function drawStandardStackup(opts = {}) {
  const layerFilter = opts.layerFilter || null;
  const allow = (k) => state.layers[k] && opOf(k) > 0 && (!layerFilter || layerFilter(k));

  if (allow('stiffener')) {
    const op = opOf('stiffener');
    DATA.stiffener.forEach(r => {
      ctx.globalAlpha = 0.28 * op;
      drawPoly(r, '#2ddca5', null);
      ctx.globalAlpha = op;
      drawPoly(r, null, '#2ddca5', 2);
      if (allow('stiffener_danger')) {
        ctx.globalAlpha = 0.65 * opOf('stiffener_danger');
        drawPoly(r, null, '#ff3048', Math.max(4, 1.6 * state.scale));
        ctx.globalAlpha = op;
        drawPoly(r, null, '#2ddca5', 2);
      }
    });
    ctx.globalAlpha = 1.0;
  } else if (allow('stiffener_danger')) {
    const op = opOf('stiffener_danger');
    DATA.stiffener.forEach(r => {
      ctx.globalAlpha = 0.65 * op;
      drawPoly(r, null, '#ff3048', Math.max(4, 1.6 * state.scale));
    });
    ctx.globalAlpha = 1.0;
  }

  if (allow('islands')) {
    const op = opOf('islands');
    DATA.gnd_islands.forEach((isl, i) => {
      const col = ISLAND_COLORS[i % ISLAND_COLORS.length];
      ctx.globalAlpha = op;
      drawPoly(isl.pts, col, '#ffffff', 1.5);
      ctx.globalAlpha = Math.min(1, op + 0.15);
      const [px, py] = toPx(isl.cx, isl.cy);
      ctx.fillStyle = '#0a0e14'; ctx.fillRect(px-45, py-11, 90, 18);
      ctx.fillStyle = col; ctx.font = 'bold 11px Consolas';
      ctx.fillText(`#${isl.id} ${isl.pct}%`, px-40, py+2);
    });
    ctx.globalAlpha = 1.0;
  }

  if (allow('bot_pour')) {
    const op = opOf('bot_pour');
    DATA.pours.filter(p=>p.l===2).forEach(p => {
      ctx.globalAlpha = op * netAlpha(p.net);
      drawPoly(p.pts, state.highlightNet===p.net?'#00ffc4':'#235fc8', null);
    });
  }
  if (allow('bot_cu')) {
    const op = opOf('bot_cu');
    DATA.fills.filter(f=>f.l===2).forEach(f => {
      ctx.globalAlpha = op * netAlpha(f.net);
      drawPoly(f.pts, state.highlightNet===f.net?'#00ffc4':'#3484ff', null);
    });
    DATA.tracks.filter(t=>t.l===2).forEach(t => {
      ctx.globalAlpha = op * netAlpha(t.net);
      ctx.strokeStyle = state.highlightNet===t.net?'#00ffc4':'#3484ff';
      ctx.lineWidth = Math.max(1, t.w * state.scale); ctx.lineCap = 'round';
      const p1 = toPx(t.x1, t.y1), p2 = toPx(t.x2, t.y2);
      ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
    });
  }
  if (allow('top_pour')) {
    const op = opOf('top_pour');
    DATA.pours.filter(p=>p.l===1).forEach(p => {
      ctx.globalAlpha = op * netAlpha(p.net);
      drawPoly(p.pts, state.highlightNet===p.net?'#00ffc4':'#c32d37', null);
    });
  }
  if (allow('top_cu')) {
    const op = opOf('top_cu');
    DATA.fills.filter(f=>f.l===1).forEach(f => {
      ctx.globalAlpha = op * netAlpha(f.net);
      drawPoly(f.pts, state.highlightNet===f.net?'#00ffc4':'#eb4444', null);
    });
    DATA.tracks.filter(t=>t.l===1).forEach(t => {
      ctx.globalAlpha = op * netAlpha(t.net);
      ctx.strokeStyle = state.highlightNet===t.net?'#00ffc4':'#eb4444';
      ctx.lineWidth = Math.max(1, t.w * state.scale); ctx.lineCap = 'round';
      const p1 = toPx(t.x1, t.y1), p2 = toPx(t.x2, t.y2);
      ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
    });
  }
  ctx.globalAlpha = 1.0;

  if (allow('pads')) {
    const op = opOf('pads');
    DATA.pads.forEach(p => {
      ctx.globalAlpha = op * netAlpha(p.net);
      const col = state.highlightNet===p.net ? '#00ffc4' : (p.l===12?'#f5c644':(p.l===1?'#ff664a':'#4ea2ff'));
      drawPoly(p.pts, col, 'rgba(255,255,255,0.35)', 1);
      if (p.hd > 0) {
        const [cx, cy] = toPx(p.x, p.y);
        ctx.beginPath(); ctx.arc(cx, cy, Math.max(1, p.hd*0.5*state.scale), 0, Math.PI*2);
        ctx.fillStyle = '#0a0c10'; ctx.fill();
      }
    });
    ctx.globalAlpha = 1.0;
  }

  if (allow('gts')) {
    const op = opOf('gts');
    ctx.globalAlpha = op;
    DATA.pads.forEach(p => { if (p.sm && p.sm.length) drawPoly(p.sm, '#9b59ff', '#cda3ff', 1); });
    DATA.fills.filter(f=>f.l===5).forEach(f => drawPoly(f.pts, '#9b59ff', '#cda3ff', 1));
    ctx.globalAlpha = 1.0;
  }
  if (allow('gbs')) {
    const op = opOf('gbs');
    ctx.globalAlpha = op;
    DATA.pads.forEach(p => { if (p.sm_b && p.sm_b.length) drawPoly(p.sm_b, '#3ec6ff', '#9ee6ff', 1); });
    DATA.fills.filter(f=>f.l===6).forEach(f => drawPoly(f.pts, '#3ec6ff', '#9ee6ff', 1));
    ctx.globalAlpha = 1.0;
  }
  if (allow('gtp')) {
    const op = opOf('gtp');
    ctx.globalAlpha = op;
    DATA.pads.forEach(p => { if (p.l===1 && p.pm && p.pm.length) drawPoly(p.pm, '#66f0da', '#b4fff2', 1.4); });
    DATA.fills.filter(f=>f.l===7).forEach(f => drawPoly(f.pts, '#66f0da', '#b4fff2', 1.4));
    ctx.globalAlpha = 1.0;
  }
  if (allow('gta')) {
    const op = opOf('gta');
    ctx.globalAlpha = op;
    DATA.fills.filter(f=>f.l===9).forEach(f => drawPoly(f.pts, '#ffa500', '#ffd040', 1.8));
    DATA.polys.filter(p=>p.l===9).forEach(p => drawPoly(p.pts, null, '#ffa500', Math.max(1, p.w*state.scale)));
    ctx.globalAlpha = 1.0;
  }
  if (allow('gerber_overlay')) {
    const op = opOf('gerber_overlay');
    drawGerberPrimitives(DATA.gerber_gtp, '#ff24b2', '#ff7ae0', op * 0.72);
    drawGerberPrimitives(DATA.gerber_gbs, '#2ec4ff', '#8ee6ff', op * 0.55);
  }

  if (allow('vias')) {
    const op = opOf('vias');
    DATA.vias.forEach(v => {
      ctx.globalAlpha = op * netAlpha(v.net);
      const [cx, cy] = toPx(v.x, v.y);
      ctx.beginPath(); ctx.arc(cx, cy, Math.max(1.5, v.od*0.5*state.scale), 0, Math.PI*2);
      ctx.fillStyle = state.highlightNet===v.net?'#00ffc4':'#d2dae4'; ctx.fill();
      ctx.beginPath(); ctx.arc(cx, cy, Math.max(0.8, v.hd*0.5*state.scale), 0, Math.PI*2);
      ctx.fillStyle = '#0a0c10'; ctx.fill();
    });
    (DATA.fab_drills || []).forEach(d => {
      if (d.pl) return;
      ctx.save();
      ctx.globalAlpha = op * 0.85;
      const [cx, cy] = toPx(d.x, d.y);
      const r = Math.max(1.5, d.d * 0.5 * state.scale);
      ctx.strokeStyle = '#94e2ff'; ctx.lineWidth = 1.3; ctx.setLineDash([3, 2]);
      ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI*2); ctx.stroke();
      ctx.restore();
    });
    ctx.globalAlpha = 1.0;
  }

  if (allow('top_silk')) {
    const op = opOf('top_silk');
    ctx.globalAlpha = op;
    DATA.polys.filter(p=>p.l===3).forEach(p => drawPoly(p.pts, null, '#ffe05c', Math.max(1, p.w*state.scale)));
    DATA.fills.filter(f=>f.l===3).forEach(f => drawPoly(f.pts, '#ffe05c', null));
    DATA.texts.filter(t=>t.l===3).forEach(t => {
      const [px, py] = toPx(t.x, t.y);
      ctx.fillStyle = '#ffe05c';
      ctx.font = `${Math.max(9, Math.min(24, Math.round(t.sz*state.scale)))}px Consolas`;
      ctx.fillText(t.txt, px, py);
    });
    ctx.globalAlpha = 1.0;
  }

  if (allow('bot_silk')) {
    const op = opOf('bot_silk');
    ctx.globalAlpha = op;
    DATA.polys.filter(p=>p.l===4).forEach(p => drawPoly(p.pts, null, '#6ee182', Math.max(1, p.w*state.scale)));
    DATA.fills.filter(f=>f.l===4).forEach(f => drawPoly(f.pts, '#6ee182', null));
    DATA.texts.filter(t=>t.l===4).forEach(t => {
      const [px, py] = toPx(t.x, t.y);
      ctx.fillStyle = '#6ee182';
      ctx.font = `${Math.max(9, Math.min(24, Math.round(t.sz*state.scale)))}px Consolas`;
      ctx.fillText(t.txt, px, py);
    });
    ctx.globalAlpha = 1.0;
  }

  if (allow('outline')) {
    ctx.globalAlpha = opOf('outline');
    DATA.outline.forEach(r => drawPoly(r, null, '#f048eb', 2));
    ctx.globalAlpha = 1.0;
  }

  if (allow('ir_drop') && DATA.physics_ir && irImg && irImg.complete) {
    const op = opOf('ir_drop');
    const bb = DATA.physics_ir.bbox;
    const pTL = toPx(bb[0], bb[3]);
    const pBR = toPx(bb[2], bb[1]);
    ctx.save();
    ctx.globalAlpha = op;
    if (state.mirrorX) {
      ctx.translate(pTL[0], pTL[1]);
      ctx.scale(-1, 1);
      ctx.drawImage(irImg, 0, 0, pTL[0] - pBR[0], pBR[1] - pTL[1]);
    } else {
      ctx.drawImage(irImg, pTL[0], pTL[1], pBR[0] - pTL[0], pBR[1] - pTL[1]);
    }
    ctx.restore();
    ctx.globalAlpha = Math.min(1, op + 0.12);
    (DATA.physics_ir.vias || []).forEach(v => {
      const [vx, vy] = toPx(v.x, v.y);
      ctx.strokeStyle = v.sev === 'BLOCKER' ? '#ff3456' : '#ffd040';
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(vx, vy, 7, 0, Math.PI*2); ctx.stroke();
      ctx.fillStyle = '#0b1018'; ctx.fillRect(vx+8, vy-10, 78, 15);
      ctx.fillStyle = '#fff'; ctx.font = 'bold 10px Consolas';
      ctx.fillText(`${v.i}A ${v.dt}C`, vx+11, vy+1);
    });
    ctx.globalAlpha = 1.0;
  }

  if (allow('return_path') && DATA.physics_rp) {
    const op = opOf('return_path');
    const rp = DATA.physics_rp;
    ctx.save();
    ctx.globalAlpha = op;
    if (rp.ret_pts && rp.ret_pts.length >= 2) {
      ctx.save();
      ctx.setLineDash([10, 6]);
      drawPoly(rp.ret_pts, null, '#ffc424', 3);
      ctx.restore();
    }
    if (rp.sig_pts && rp.sig_pts.length >= 2) drawPoly(rp.sig_pts, null, '#00f5ff', 3);
    (rp.splits || []).forEach(sp => {
      drawPoly([sp.s, sp.e], null, '#ff244c', 5);
      const [cx, cy] = toPx(sp.c[0], sp.c[1]);
      ctx.fillStyle = '#5a0e1d'; ctx.fillRect(cx-46, cy-22, 92, 16);
      ctx.fillStyle = '#ff98ac'; ctx.font = 'bold 10px Consolas';
      ctx.fillText(`SPLIT ${sp.gap}mm`, cx-42, cy-11);
    });
    ctx.restore();
  }
}

function drawCompareOverlay(colorHex, alpha, useScreen=false) {
  ctx.save();
  if (useScreen) ctx.globalCompositeOperation = 'screen';
  ctx.globalAlpha = alpha;
  if (state.diffTarget === 'compare_board' && HAS_COMPARE) {
    const cmp = DATA.compare_layer;
    (cmp.tracks || []).forEach(t => {
      ctx.strokeStyle = colorHex;
      ctx.lineWidth = Math.max(1.2, t.w * state.scale);
      ctx.lineCap = 'round';
      const p1 = toPx(t.x1, t.y1), p2 = toPx(t.x2, t.y2);
      ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
    });
    (cmp.pads || []).forEach(p => {
      drawPoly(p.pts, colorHex, '#ffffff', 0.8);
      if (p.hd > 0) {
        const [cx, cy] = toPx(p.x, p.y);
        ctx.beginPath(); ctx.arc(cx, cy, Math.max(1, p.hd*0.5*state.scale), 0, Math.PI*2);
        ctx.fillStyle = '#0a0c10'; ctx.fill();
      }
    });
    (cmp.vias || []).forEach(v => {
      const [cx, cy] = toPx(v.x, v.y);
      ctx.beginPath(); ctx.arc(cx, cy, Math.max(1.5, v.od*0.5*state.scale), 0, Math.PI*2);
      ctx.fillStyle = colorHex; ctx.fill();
      ctx.beginPath(); ctx.arc(cx, cy, Math.max(0.8, v.hd*0.5*state.scale), 0, Math.PI*2);
      ctx.fillStyle = '#0a0c10'; ctx.fill();
    });
  } else if (state.diffTarget === 'gerber_fab' && HAS_ANY_GERBER) {
    drawGerberPrimitives(DATA.gerber_gtp, colorHex, '#ffb8ec', alpha);
    drawGerberPrimitives(DATA.gerber_gbs, '#ff9f1c', '#ffd68a', alpha * 0.85);
    drawGerberPrimitives(DATA.gerber_gto, '#ffd166', '#ffd166', alpha);
  } else {
    // Fallback: Bottom copper vs Top copper
    DATA.tracks.filter(t=>t.l===2).forEach(t => {
      ctx.strokeStyle = colorHex;
      ctx.lineWidth = Math.max(1.2, t.w * state.scale); ctx.lineCap = 'round';
      const p1 = toPx(t.x1, t.y1), p2 = toPx(t.x2, t.y2);
      ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
    });
    DATA.pads.filter(p=>p.l===2||p.l===12).forEach(p => drawPoly(p.pts, colorHex, '#ffffff', 0.7));
  }
  ctx.restore();
}

function drawSourceMonochrome(colorHex, alpha) {
  ctx.save();
  ctx.globalAlpha = alpha;
  if (state.diffTarget === 'gerber_fab' && HAS_ANY_GERBER) {
    DATA.pads.forEach(p => {
      if (HAS_GERBER_GTP && p.l===1 && p.pm && p.pm.length) drawPoly(p.pm, colorHex, '#a8f9ff', 1);
      if (HAS_GERBER_GBS && p.sm_b && p.sm_b.length) drawPoly(p.sm_b, colorHex, '#a8f9ff', 0.8);
    });
    if (HAS_GERBER_GTO) {
      DATA.polys.filter(p=>p.l===3).forEach(p => drawPoly(p.pts, null, colorHex, Math.max(1, p.w*state.scale)));
    }
  } else {
    const onlyTop = state.diffTarget === 'bot_vs_top';
    DATA.tracks.filter(t => !onlyTop || t.l === 1).forEach(t => {
      ctx.strokeStyle = colorHex;
      ctx.lineWidth = Math.max(1.2, t.w * state.scale); ctx.lineCap = 'round';
      const p1 = toPx(t.x1, t.y1), p2 = toPx(t.x2, t.y2);
      ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
    });
    DATA.pads.filter(p => !onlyTop || p.l === 1 || p.l === 12).forEach(p => drawPoly(p.pts, colorHex, '#b8fbff', 0.7));
    DATA.vias.forEach(v => {
      const [cx, cy] = toPx(v.x, v.y);
      ctx.beginPath(); ctx.arc(cx, cy, Math.max(1.5, v.od*0.5*state.scale), 0, Math.PI*2);
      ctx.fillStyle = colorHex; ctx.fill();
    });
  }
  ctx.restore();
}

function drawAnnotations() {
  // 1. Real GTO Strokes
  if (state.annot.real_gto && HAS_GERBER_GTO) {
    drawGerberPrimitives(DATA.gerber_gto, '#ff9f2e', '#ffae38', 0.94);
  }

  // 2. Pin Numbers
  if (state.annot.pin_nums && state.scale >= 22) {
    ctx.save();
    ctx.font = `bold ${Math.max(9, Math.min(13, Math.round(state.scale * 0.24)))}px Consolas`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    DATA.pads.forEach(p => {
      if (!p.pin) return;
      ctx.globalAlpha = netAlpha(p.net);
      const [cx, cy] = toPx(p.x, p.y);
      ctx.lineWidth = 2.6;
      ctx.strokeStyle = 'rgba(8,11,16,0.88)';
      ctx.strokeText(p.pin, cx, cy);
      ctx.fillStyle = '#ffffff';
      ctx.fillText(p.pin, cx, cy);
    });
    ctx.restore();
  }

  // 3. Pin-1 Markers (gold dot + directional triangle on pin 1 of multi-pin components)
  if (state.annot.pin1) {
    ctx.save();
    DATA.components.forEach(c => {
      if (!c.p1) return;
      const [px, py] = toPx(c.p1[0], c.p1[1]);
      const [cx, cy] = toPx(c.x, c.y);
      const dx = px - cx, dy = py - cy;
      const d = Math.hypot(dx, dy) || 1;
      const ux = dx / d, uy = dy / d;
      const r = Math.max(3.2, Math.min(6.5, state.scale * 0.12));

      // Gold dot right at Pin-1
      ctx.beginPath();
      ctx.arc(px, py, r, 0, Math.PI * 2);
      ctx.fillStyle = '#ffd700';
      ctx.fill();
      ctx.lineWidth = 1.4;
      ctx.strokeStyle = '#0b0e14';
      ctx.stroke();

      // Outward gold triangle indicator
      const tipX = px + ux * (r + 3), tipY = py + uy * (r + 3);
      const baseX = px + ux * (r + 10), baseY = py + uy * (r + 10);
      const nx = -uy, ny = ux;
      ctx.beginPath();
      ctx.moveTo(tipX, tipY);
      ctx.lineTo(baseX + nx * 4, baseY + ny * 4);
      ctx.lineTo(baseX - nx * 4, baseY - ny * 4);
      ctx.closePath();
      ctx.fillStyle = '#ffe047';
      ctx.fill();
      ctx.strokeStyle = '#0b0e14';
      ctx.lineWidth = 1.0;
      ctx.stroke();
    });
    ctx.restore();
  }

  // 4. Pure-Fact RefDes labels
  if (state.annot.refdes) {
    ctx.save();
    const fsz = Math.max(10, Math.min(14, Math.round(state.scale * 0.25)));
    ctx.font = `bold ${fsz}px Consolas`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    DATA.components.forEach(c => {
      if (!c.d) return;
      const [cx, cy] = toPx(c.x, c.y);
      const w = ctx.measureText(c.d).width + 6;
      const h = fsz + 4;
      ctx.fillStyle = 'rgba(11,16,24,0.78)';
      ctx.fillRect(cx - w / 2, cy - h / 2, w, h);
      ctx.strokeStyle = c.l === 2 ? '#59c7ff' : '#ffd866';
      ctx.lineWidth = 1;
      ctx.strokeRect(cx - w / 2, cy - h / 2, w, h);
      ctx.fillStyle = c.l === 2 ? '#a8e4ff' : '#fff0b3';
      ctx.fillText(c.d, cx, cy + 0.5);
    });
    ctx.restore();
  }

  // 5. CPL 0° / Rotation Arrows
  if (state.annot.cpl_arrows) {
    ctx.save();
    ctx.font = 'bold 10px Consolas';
    DATA.components.forEach(c => {
      const hasCpl = Boolean(c.cpl);
      const wx = hasCpl ? c.cpl[0] : c.x;
      const wy = hasCpl ? c.cpl[1] : c.y;
      const deg = hasCpl ? c.cpl[2] : (c.ang || 0);
      const bbW = Math.abs((c.bb[2] || 0) - (c.bb[0] || 0));
      const bbH = Math.abs((c.bb[3] || 0) - (c.bb[1] || 0));
      const lenMm = Math.max(0.6, Math.min(2.4, Math.max(bbW, bbH) * 0.42));
      const rad = deg * Math.PI / 180;
      const [sx, sy] = toPx(wx, wy);
      const [tx, ty] = toPx(wx + lenMm * Math.cos(rad), wy + lenMm * Math.sin(rad));
      const dx = tx - sx, dy = ty - sy;
      const dist = Math.hypot(dx, dy);
      if (dist < 4) return;
      const ux = dx / dist, uy = dy / dist;
      const nx = -uy, ny = ux;
      const col = hasCpl ? '#38f2ff' : '#ffd166';

      // Origin dot + shaft
      ctx.strokeStyle = col;
      ctx.fillStyle = col;
      ctx.lineWidth = 2.0;
      ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(tx, ty); ctx.stroke();
      ctx.beginPath(); ctx.arc(sx, sy, 2.5, 0, Math.PI * 2); ctx.fill();

      // Arrowhead
      const ah = Math.min(9, Math.max(5, dist * 0.32));
      ctx.beginPath();
      ctx.moveTo(tx, ty);
      ctx.lineTo(tx - ux * ah + nx * (ah * 0.55), ty - uy * ah + ny * (ah * 0.55));
      ctx.lineTo(tx - ux * ah - nx * (ah * 0.55), ty - uy * ah - ny * (ah * 0.55));
      ctx.closePath();
      ctx.fill();

      // Degree readout
      if (state.scale >= 16) {
        const lbl = `${Math.round(deg)}°`;
        ctx.fillStyle = 'rgba(9,13,20,0.82)';
        ctx.fillRect(tx + 3, ty - 8, lbl.length * 6.5 + 4, 13);
        ctx.fillStyle = col;
        ctx.fillText(lbl, tx + 5, ty + 2);
      }
    });
    ctx.restore();
  }
}

function draw() {
  ctx.fillStyle = '#0e1117';
  ctx.fillRect(0, 0, cv.width, cv.height);
  drawGrid();

  if (state.diffMode === 'onion') {
    if (state.layers.outline) {
      ctx.globalAlpha = opOf('outline');
      DATA.outline.forEach(r => drawPoly(r, null, '#8f4ca8', 1.6));
      ctx.globalAlpha = 1.0;
    }
    drawSourceMonochrome('#00e5ff', 0.78);
    drawCompareOverlay('#ff38a8', 0.80, true);
    drawAnnotations();
  } else if (state.diffMode === 'curtain') {
    const splitX = Math.round(cv.width * state.curtainPct / 100);

    // Left pane: Source stackup (or Top copper if bot_vs_top)
    ctx.save();
    ctx.beginPath(); ctx.rect(0, 0, splitX, cv.height); ctx.clip();
    if (state.diffTarget === 'bot_vs_top') {
      drawStandardStackup({ layerFilter: k => !['bot_pour','bot_cu','gbs','bot_silk'].includes(k) });
    } else {
      drawStandardStackup({ layerFilter: k => k !== 'gerber_overlay' });
    }
    drawAnnotations();
    ctx.restore();

    // Right pane: Compare board / Real Gerber / Bot copper
    ctx.save();
    ctx.beginPath(); ctx.rect(splitX, 0, cv.width - splitX, cv.height); ctx.clip();
    if (state.diffTarget === 'bot_vs_top') {
      drawStandardStackup({ layerFilter: k => !['top_pour','top_cu','gts','gtp','top_silk'].includes(k) });
    } else {
      if (state.layers.outline) {
        ctx.globalAlpha = opOf('outline');
        DATA.outline.forEach(r => drawPoly(r, null, '#f048eb', 2));
        ctx.globalAlpha = 1.0;
      }
      if (state.diffTarget === 'gerber_fab') {
        drawStandardStackup({ layerFilter: k => ['pads','vias','stiffener'].includes(k) });
        drawGerberPrimitives(DATA.gerber_gtp, '#ff24b2', '#ff82e2', 0.82);
        drawGerberPrimitives(DATA.gerber_gbs, '#3ec6ff', '#a8ebff', 0.65);
        drawGerberPrimitives(DATA.gerber_gto, '#ffae38', '#ffae38', 0.95);
      } else {
        drawCompareOverlay('#ff6b4a', 0.92, false);
      }
    }
    ctx.restore();

    // Crisp draggable vertical curtain bar
    ctx.save();
    ctx.strokeStyle = '#53ecff';
    ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(splitX, 0); ctx.lineTo(splitX, cv.height); ctx.stroke();
    const hy = cv.height / 2;
    ctx.fillStyle = '#0e1624';
    ctx.strokeStyle = '#53ecff';
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ctx.roundRect ? ctx.roundRect(splitX - 16, hy - 14, 32, 28, 6) : ctx.rect(splitX - 16, hy - 14, 32, 28);
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = '#9ff4ff';
    ctx.font = 'bold 11px Consolas';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText('◀▶', splitX, hy);
    ctx.restore();
  } else {
    drawStandardStackup();
    drawAnnotations();
  }

  if (state.focusReticle) {
    const [rx, ry] = toPx(state.focusReticle[0], state.focusReticle[1]);
    ctx.strokeStyle = '#ff3864'; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.arc(rx, ry, 14, 0, Math.PI*2); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(rx-22, ry); ctx.lineTo(rx+22, ry); ctx.moveTo(rx, ry-22); ctx.lineTo(rx, ry+22); ctx.stroke();
  }
}

function pickNetAt(mx, my) {
  let bestNet = '', bestD = 1.5;
  DATA.pads.forEach(p => {
    if (!p.net) return;
    const d = Math.hypot(p.x - mx, p.y - my);
    if (d < bestD) { bestD = d; bestNet = p.net; }
  });
  DATA.vias.forEach(v => {
    if (!v.net) return;
    const d = Math.hypot(v.x - mx, v.y - my);
    if (d < bestD) { bestD = d; bestNet = v.net; }
  });
  return bestNet;
}

function isNearCurtain(clientX) {
  if (state.diffMode !== 'curtain') return false;
  const rect = cv.getBoundingClientRect();
  const splitX = cv.width * state.curtainPct / 100;
  return Math.abs((clientX - rect.left) - splitX) <= 14;
}

function resize() {
  cv.width = wrap.clientWidth; cv.height = wrap.clientHeight;
  draw();
}
window.addEventListener('resize', resize);

cv.addEventListener('wheel', e => {
  e.preventDefault();
  const rect = cv.getBoundingClientRect();
  const px = e.clientX - rect.left, py = e.clientY - rect.top;
  const [mx, my] = toMm(px, py);
  const f = e.deltaY < 0 ? 1.18 : 0.85;
  state.scale = Math.max(2, Math.min(500, state.scale * f));
  const dir = state.mirrorX ? -1 : 1;
  state.ox = px - mx * dir * state.scale;
  state.oy = py + my * state.scale;
  draw();
});

cv.addEventListener('mousedown', e => {
  const rect = cv.getBoundingClientRect();
  if (e.ctrlKey) {
    const [mx, my] = toMm(e.clientX - rect.left, e.clientY - rect.top);
    const net = pickNetAt(mx, my);
    setHighlightNet(net === state.highlightNet ? '' : net);
    return;
  }
  if (isNearCurtain(e.clientX)) {
    state.draggingCurtain = true;
    return;
  }
  state.dragging = true;
  wrap.classList.add('dragging');
  state.lastX = e.clientX; state.lastY = e.clientY;
});

window.addEventListener('mouseup', () => {
  state.dragging = false;
  state.draggingCurtain = false;
  wrap.classList.remove('dragging');
});

window.addEventListener('mousemove', e => {
  const rect = cv.getBoundingClientRect();
  const lx = e.clientX - rect.left, ly = e.clientY - rect.top;
  const [mx, my] = toMm(lx, ly);
  const viewTag = state.mirrorX ? ' | MIRRORED' : '';
  hud.textContent = `X: ${mx.toFixed(2)} mm | Y: ${my.toFixed(2)} mm | Scale: ${state.scale.toFixed(1)} px/mm${viewTag}`;

  if (state.draggingCurtain) {
    setCurtainPct((lx / Math.max(1, cv.width)) * 100);
    return;
  }
  wrap.classList.toggle('curtain-hover', !state.dragging && isNearCurtain(e.clientX));
  if (state.dragging) {
    state.ox += e.clientX - state.lastX;
    state.oy += e.clientY - state.lastY;
    state.lastX = e.clientX; state.lastY = e.clientY;
    draw();
  }
});

window.addEventListener('keydown', e => {
  if (e.target && ['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName)) return;
  if (e.key === 'm' || e.key === 'M') toggleMirror();
  else if (e.key === 'Escape') { state.focusReticle = null; setHighlightNet(''); }
});

renderLayerControls();
renderAnnotationControls();
initDiffControls();
initStaticLists();
resize();
fitBoard();
</script>
</body>
</html>
"""


def generate_workbench_html(
    board: BoardModel,
    output_path: str | Path,
    fab_pack: Optional[FabPack] = None,
    verify_report: Optional[Dict[str, Any]] = None,
    ir_result: Optional[Any] = None,
    return_path_result: Optional[Any] = None,
    compare_board: Optional[BoardModel] = None,
) -> str:
    """Generate an interactive single-file HTML5 CAD microscope + physics workbench."""
    payload = _serialize_board_for_workbench(
        board,
        fab_pack=fab_pack,
        verify_report=verify_report,
        ir_result=ir_result,
        return_path_result=return_path_result,
        compare_board=compare_board,
    )
    safe_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    safe_title = html_lib.escape(board.title or "PCB")
    html = _HTML_TEMPLATE.replace("__TITLE__", safe_title).replace("__BOARD_JSON__", safe_json)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return str(out)
