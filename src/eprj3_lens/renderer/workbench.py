"""Interactive single-file HTML5 CAD Microscope Workbench generator (View #6).

Zero external CDN dependencies — opens offline in any browser with real-time
pan/zoom, layer toggles, view presets, net highlighting, GND island coloring,
Gerber XOR overlay, and click-to-focus verification findings.
"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from PIL import Image

from ..analysis import analyze_net_islands
from ..models import BoardModel, FabPack
from ..spatial import fill_to_polygon, pad_to_polygon, pour_to_polygons
from .raster import _THERMAL_LUT


def _poly_coords(poly: Any) -> List[List[float]]:
    if poly is None or poly.is_empty:
        return []
    if poly.geom_type == "MultiPolygon":
        out = []
        for g in poly.geoms:
            out.extend(_poly_coords(g))
        return out
    if poly.geom_type != "Polygon":
        return []
    return [[round(x, 3), round(y, 3)] for x, y in poly.exterior.coords]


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
            {"x": round(v.x_mm, 3), "y": round(v.y_mm, 3), "i": round(v.current_a, 2), "dt": round(v.delta_t_c, 1), "sev": v.severity}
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
) -> Dict[str, Any]:
    """Serialize board geometry into compact JSON for smooth HTML5 Canvas rendering."""
    pads_js = []
    for p in board.pads:
        pg = pad_to_polygon(p)
        sm_exp = p.top_solder_expansion if p.layer_id == 1 else p.bot_solder_expansion
        sm_pg = pad_to_polygon(p, expansion_mm=(sm_exp if sm_exp is not None else 0.0508))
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
                "sm": _poly_coords(sm_pg),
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
        if p.layer_id in (3, 4, 11, 13, 14) and len(p.points) >= 2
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

    comps_js = [
        {
            "d": c.designator,
            "dev": c.device_name,
            "fp": c.footprint_name,
            "l": c.layer_id,
            "x": round(c.x, 3),
            "y": round(c.y, 3),
            "bb": [round(v, 3) for v in c.bbox],
            "n": len(c.pads),
        }
        for c in sorted(board.components.values(), key=lambda c: c.designator)
    ]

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

    # Optional Gerber GTP layer primitives for interactive overlay
    gerber_gtp_js = []
    if fab_pack and "GTP" in fab_pack.gerbers:
        for prim in fab_pack.gerbers["GTP"].primitives:
            if not prim.polarity:
                continue
            if prim.kind == "polygon" and len(prim.points) >= 3:
                gerber_gtp_js.append({"k": "p", "pts": [[round(x, 3), round(y, 3)] for x, y in prim.points]})
            elif prim.kind == "circle":
                gerber_gtp_js.append({"k": "c", "x": round(prim.cx, 3), "y": round(prim.cy, 3), "r": round(prim.radius, 3)})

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
        "fills": fills_js,
        "pours": pours_js,
        "polys": polys_js,
        "texts": texts_js,
        "gnd_islands": islands_js,
        "gerber_gtp": gerber_gtp_js,
        "findings": findings_js,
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
  #sidebar { width: 310px; background: #111620; border-right: 1px solid #233044; display: flex; flex-direction: column; overflow-y: auto; padding: 12px; gap: 12px; }
  #main { flex: 1; display: flex; flex-direction: column; position: relative; }
  #topbar { height: 46px; background: #10151f; border-bottom: 1px solid #233044; display: flex; align-items: center; padding: 0 14px; gap: 10px; }
  #canvas-wrap { flex: 1; position: relative; overflow: hidden; background: #0e1117; cursor: grab; }
  #canvas-wrap:active { cursor: grabbing; }
  canvas { display: block; width: 100%; height: 100%; }
  h1 { font-size: 15px; color: #7cd4ff; letter-spacing: 0.4px; }
  h2 { font-size: 12px; text-transform: uppercase; color: #8aa3c2; margin-bottom: 6px; letter-spacing: 0.6px; }
  .card { background: #161d2b; border: 1px solid #243247; border-radius: 7px; padding: 10px; }
  .preset-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
  button { background: #1e293b; color: #dbe6f5; border: 1px solid #32445e; border-radius: 5px; padding: 6px 8px; font-size: 12px; cursor: pointer; transition: 0.12s; }
  button:hover { background: #293850; border-color: #5ea8e8; }
  button.active { background: #124873; border-color: #53c6ff; color: #fff; font-weight: 600; }
  .layer-row { display: flex; align-items: center; gap: 8px; padding: 3px 0; font-size: 12px; cursor: pointer; }
  .swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; border: 1px solid rgba(255,255,255,0.3); }
  select, input { width: 100%; background: #0e131d; color: #dbe6f5; border: 1px solid #2d3e56; border-radius: 5px; padding: 5px 8px; font-size: 12px; }
  .list-scroll { max-height: 170px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px; margin-top: 6px; }
  .item-btn { text-align: left; padding: 5px 7px; font-size: 11px; display: flex; justify-content: space-between; align-items: center; }
  .badge-err { background: #6b152a; color: #ff809f; padding: 1px 5px; border-radius: 3px; font-weight: 700; font-size: 10px; }
  .badge-warn { background: #5a410b; color: #ffd059; padding: 1px 5px; border-radius: 3px; font-weight: 700; font-size: 10px; }
  #hud { position: absolute; bottom: 12px; left: 12px; background: rgba(10,14,20,0.88); border: 1px solid #30425c; border-radius: 6px; padding: 6px 10px; font-family: Consolas, monospace; font-size: 12px; color: #a7d8ff; pointer-events: none; }
</style>
</head>
<body>
<div id="sidebar">
  <div>
    <h1>eprj3-lens Workbench</h1>
    <div style="font-size:11px;color:#7e97b4;margin-top:2px;" id="board-meta"></div>
  </div>

  <div class="card">
    <h2>View Presets (Shift+S)</h2>
    <div class="preset-grid">
      <button onclick="applyPreset('all')" id="btn-all" class="active">All Stackup</button>
      <button onclick="applyPreset('smt_stencil')" id="btn-smt_stencil">SMT Stencil</button>
      <button onclick="applyPreset('silk_check')" id="btn-silk_check">Silk Check</button>
      <button onclick="applyPreset('fpc_stiffener')" id="btn-fpc_stiffener">FPC Stiffener</button>
      <button onclick="applyPreset('copper_top')" id="btn-copper_top">Top Copper</button>
      <button onclick="applyPreset('copper_bot')" id="btn-copper_bot">Bot Copper</button>
      <button onclick="applyPreset('gnd_islands')" id="btn-gnd_islands">GND Islands</button>
      <button onclick="applyPreset('gerber_gtp')" id="btn-gerber_gtp">Gerber GTP Diff</button>
      <button onclick="applyPreset('ir_drop')" id="btn-ir_drop">IR-Drop Thermal</button>
      <button onclick="applyPreset('return_path')" id="btn-return_path">Return Path</button>
    </div>
    <div id="physics-badge" style="font-size:11px;color:#ffb86c;margin-top:6px;"></div>
  </div>

  <div class="card">
    <h2>Layers</h2>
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
    <strong style="font-size:13px;" id="top-title"></strong>
    <button onclick="fitBoard()">Fit Board</button>
    <button onclick="zoomBy(1.35)">Zoom +</button>
    <button onclick="zoomBy(0.74)">Zoom -</button>
    <span style="margin-left:auto;font-size:11px;color:#8aa3c2;">Scroll: Zoom | Drag: Pan | Click finding/component to focus</span>
  </div>
  <div id="canvas-wrap">
    <canvas id="cv"></canvas>
    <div id="hud">X: 0.00 mm | Y: 0.00 mm | Scale: 20 px/mm</div>
  </div>
</div>

<script>
const DATA = __BOARD_JSON__;

const LAYERS = [
  { key: 'outline', label: 'Board Outline (GKO)', color: '#f048eb', on: true },
  { key: 'stiffener', label: 'FPC Stiffener (GME)', color: '#2ddca5', on: true },
  { key: 'stiffener_danger', label: '0.8mm Stiffener Danger', color: '#ff3048', on: false },
  { key: 'bot_pour', label: 'Bot Pour (GBL)', color: '#235fc8', on: true },
  { key: 'bot_cu', label: 'Bot Copper (GBL)', color: '#3484ff', on: true },
  { key: 'top_pour', label: 'Top Pour (GTL)', color: '#c32d37', on: true },
  { key: 'top_cu', label: 'Top Copper (GTL)', color: '#eb4444', on: true },
  { key: 'pads', label: 'Pads (SMD / PTH)', color: '#ff664a', on: true },
  { key: 'vias', label: 'Vias & Drills', color: '#d2dae4', on: true },
  { key: 'gts', label: 'Top Solder Mask (GTS)', color: '#9b59ff', on: true },
  { key: 'gtp', label: 'Top Paste Source (GTP L7)', color: '#66f0da', on: false },
  { key: 'gta', label: 'Layer 9 Assembly (GTA!)', color: '#ffa500', on: false },
  { key: 'gerber_gtp', label: 'Real Gerber GTP Overlay', color: '#ff24b2', on: false },
  { key: 'silk', label: 'Silkscreen (GTO/GBO)', color: '#ffe05c', on: true },
  { key: 'islands', label: 'GND Islands Fluorescent', color: '#00ffa8', on: false },
  { key: 'ir_drop', label: '2D IR-Drop Thermal Map', color: '#fca616', on: Boolean(DATA.physics_ir) },
  { key: 'return_path', label: 'Geodesic Return Path', color: '#00f5ff', on: Boolean(DATA.physics_rp) },
];
const ISLAND_COLORS = ['#00ffa8','#ff2aa8','#ffd600','#00c8ff','#ff7000','#b85cff','#a0ff28'];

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
  dragging: false,
  lastX: 0,
  lastY: 0,
  highlightNet: '',
  focusReticle: null,
  layers: Object.fromEntries(LAYERS.map(l => [l.key, l.on])),
};

const cv = document.getElementById('cv');
const ctx = cv.getContext('2d');
const hud = document.getElementById('hud');

document.getElementById('top-title').textContent = DATA.title;
document.getElementById('board-meta').textContent =
  `${DATA.components.length} comps | ${DATA.pads.length} pads | ${DATA.tracks.length} tracks | ${DATA.vias.length} vias`;
document.getElementById('comp-count').textContent = DATA.components.length;
document.getElementById('finding-count').textContent = DATA.findings.length;

function buildUI() {
  const lt = document.getElementById('layer-toggles');
  lt.innerHTML = '';
  LAYERS.forEach(l => {
    const row = document.createElement('label');
    row.className = 'layer-row';
    row.innerHTML = `<input type="checkbox" ${state.layers[l.key]?'checked':''} onchange="state.layers['${l.key}']=this.checked;draw();" style="width:auto;" />
      <span class="swatch" style="background:${l.color}"></span><span>${l.label}</span>`;
    lt.appendChild(row);
  });

  const ns = document.getElementById('net-select');
  DATA.nets.forEach(n => {
    const opt = document.createElement('option');
    opt.value = n; opt.textContent = n;
    ns.appendChild(opt);
  });

  const fl = document.getElementById('findings-list');
  if (!DATA.findings.length) {
    fl.innerHTML = '<div style="font-size:11px;color:#54d694;padding:4px;">0 findings — Clean!</div>';
  } else {
    DATA.findings.forEach((f, idx) => {
      const btn = document.createElement('button');
      btn.className = 'item-btn';
      const cls = f.sev === 'ERROR' ? 'badge-err' : 'badge-warn';
      btn.innerHTML = `<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:210px;" title="${f.msg}">${f.code}</span><span class="${cls}">${f.sev}</span>`;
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
  DATA.components.filter(c => !q || c.d.toUpperCase().includes(q) || c.dev.toUpperCase().includes(q)).slice(0, 120).forEach(c => {
    const btn = document.createElement('button');
    btn.className = 'item-btn';
    btn.innerHTML = `<strong>${c.d}</strong><span style="color:#8aa3c2;">${c.n}p</span>`;
    btn.onclick = () => { focusBBox(c.bb, 2.0); state.focusReticle = [c.x, c.y]; draw(); };
    cl.appendChild(btn);
  });
}

function applyPreset(name) {
  document.querySelectorAll('.preset-grid button').forEach(b => b.classList.remove('active'));
  const el = document.getElementById('btn-' + name);
  if (el) el.classList.add('active');
  const set = (keys) => LAYERS.forEach(l => state.layers[l.key] = keys.includes(l.key));
  if (name === 'all') set(['outline','stiffener','bot_pour','bot_cu','top_pour','top_cu','pads','vias','gts','silk']);
  else if (name === 'smt_stencil') set(['outline','top_cu','pads','vias','gts','gtp','gta']);
  else if (name === 'silk_check') set(['outline','pads','vias','gts','silk']);
  else if (name === 'fpc_stiffener') set(['outline','stiffener','stiffener_danger','top_cu','bot_cu','pads','vias','silk']);
  else if (name === 'copper_top') set(['outline','top_pour','top_cu','pads','vias']);
  else if (name === 'copper_bot') set(['outline','bot_pour','bot_cu','pads','vias']);
  else if (name === 'gnd_islands') set(['outline','islands','vias','pads']);
  else if (name === 'gerber_gtp') set(['outline','pads','gtp','gerber_gtp','gta']);
  else if (name === 'ir_drop') set(['outline','pads','vias','ir_drop']);
  else if (name === 'return_path') set(['outline','bot_pour','pads','return_path']);
  buildUI();
  draw();
}

function setHighlightNet(n) { state.highlightNet = n; draw(); }

function toPx(x, y) { return [x * state.scale + state.ox, -y * state.scale + state.oy]; }
function toMm(px, py) { return [(px - state.ox) / state.scale, -(py - state.oy) / state.scale]; }

function focusBBox(bb, margin=2.0) {
  const x0 = bb[0] - margin, y0 = bb[1] - margin, x1 = bb[2] + margin, y1 = bb[3] + margin;
  const w = Math.max(0.5, x1 - x0), h = Math.max(0.5, y1 - y0);
  const s = Math.min((cv.width - 60) / w, (cv.height - 60) / h);
  state.scale = Math.max(2, Math.min(400, s));
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  state.ox = cv.width / 2 - cx * state.scale;
  state.oy = cv.height / 2 + cy * state.scale;
  draw();
}
function fitBoard() { focusBBox(DATA.bbox, 2.5); }
function zoomBy(f) {
  const cx = cv.width / 2, cy = cv.height / 2;
  const [mx, my] = toMm(cx, cy);
  state.scale = Math.max(2, Math.min(500, state.scale * f));
  state.ox = cx - mx * state.scale;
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

function netAlpha(net) {
  if (!state.highlightNet) return 1.0;
  return net === state.highlightNet ? 1.0 : 0.14;
}

function draw() {
  ctx.fillStyle = '#0e1117';
  ctx.fillRect(0, 0, cv.width, cv.height);

  // Subtle mm grid
  const step = state.scale > 40 ? 1 : (state.scale > 15 ? 5 : 10);
  const [gx0, gy1] = toMm(0, 0);
  const [gx1, gy0] = toMm(cv.width, cv.height);
  ctx.strokeStyle = '#1b2330'; ctx.lineWidth = 1;
  ctx.beginPath();
  for (let x = Math.floor(gx0/step)*step; x <= gx1; x += step) {
    const px = x * state.scale + state.ox;
    ctx.moveTo(px, 0); ctx.lineTo(px, cv.height);
  }
  for (let y = Math.floor(gy0/step)*step; y <= gy1; y += step) {
    const py = -y * state.scale + state.oy;
    ctx.moveTo(0, py); ctx.lineTo(cv.width, py);
  }
  ctx.stroke();

  if (state.layers.stiffener) {
    DATA.stiffener.forEach(r => {
      drawPoly(r, 'rgba(45,220,165,0.18)', '#2ddca5', 2);
      if (state.layers.stiffener_danger) {
        drawPoly(r, null, 'rgba(255,48,72,0.45)', Math.max(4, 1.6 * state.scale));
        drawPoly(r, null, '#2ddca5', 2);
      }
    });
  }

  if (state.layers.islands) {
    DATA.gnd_islands.forEach((isl, i) => {
      const col = ISLAND_COLORS[i % ISLAND_COLORS.length];
      ctx.globalAlpha = 0.78;
      drawPoly(isl.pts, col, '#ffffff', 1.5);
      ctx.globalAlpha = 1.0;
      const [px, py] = toPx(isl.cx, isl.cy);
      ctx.fillStyle = '#0a0e14'; ctx.fillRect(px-45, py-11, 90, 18);
      ctx.fillStyle = col; ctx.font = 'bold 11px Consolas';
      ctx.fillText(`#${isl.id} ${isl.pct}%`, px-40, py+2);
    });
  }

  if (state.layers.bot_pour) DATA.pours.filter(p=>p.l===2).forEach(p => { ctx.globalAlpha = 0.42 * netAlpha(p.net); drawPoly(p.pts, state.highlightNet===p.net?'#00ffc4':'#235fc8', null); });
  if (state.layers.bot_cu) {
    DATA.fills.filter(f=>f.l===2).forEach(f => { ctx.globalAlpha = 0.85 * netAlpha(f.net); drawPoly(f.pts, state.highlightNet===f.net?'#00ffc4':'#3484ff', null); });
    DATA.tracks.filter(t=>t.l===2).forEach(t => {
      ctx.globalAlpha = 0.88 * netAlpha(t.net);
      ctx.strokeStyle = state.highlightNet===t.net?'#00ffc4':'#3484ff';
      ctx.lineWidth = Math.max(1, t.w * state.scale); ctx.lineCap = 'round';
      const p1 = toPx(t.x1, t.y1), p2 = toPx(t.x2, t.y2);
      ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
    });
  }
  if (state.layers.top_pour) DATA.pours.filter(p=>p.l===1).forEach(p => { ctx.globalAlpha = 0.42 * netAlpha(p.net); drawPoly(p.pts, state.highlightNet===p.net?'#00ffc4':'#c32d37', null); });
  if (state.layers.top_cu) {
    DATA.fills.filter(f=>f.l===1).forEach(f => { ctx.globalAlpha = 0.85 * netAlpha(f.net); drawPoly(f.pts, state.highlightNet===f.net?'#00ffc4':'#eb4444', null); });
    DATA.tracks.filter(t=>t.l===1).forEach(t => {
      ctx.globalAlpha = 0.92 * netAlpha(t.net);
      ctx.strokeStyle = state.highlightNet===t.net?'#00ffc4':'#eb4444';
      ctx.lineWidth = Math.max(1, t.w * state.scale); ctx.lineCap = 'round';
      const p1 = toPx(t.x1, t.y1), p2 = toPx(t.x2, t.y2);
      ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
    });
  }
  ctx.globalAlpha = 1.0;

  if (state.layers.pads) {
    DATA.pads.forEach(p => {
      ctx.globalAlpha = netAlpha(p.net);
      const col = state.highlightNet===p.net ? '#00ffc4' : (p.l===12?'#f5c644':(p.l===1?'#ff664a':'#4ea2ff'));
      drawPoly(p.pts, col, 'rgba(255,255,255,0.35)', 1);
      if (p.hd > 0) {
        const [cx, cy] = toPx(p.x, p.y);
        ctx.beginPath(); ctx.arc(cx, cy, Math.max(1, p.hd*0.5*state.scale), 0, Math.PI*2);
        ctx.fillStyle = '#0a0c10'; ctx.fill();
      }
      if (state.scale >= 38) {
        const [cx, cy] = toPx(p.x, p.y);
        ctx.fillStyle = '#ffffff'; ctx.font = 'bold 10px Consolas';
        ctx.fillText(p.pin, cx - 4, cy + 3);
      }
    });
    ctx.globalAlpha = 1.0;
  }

  if (state.layers.gts) DATA.pads.forEach(p => drawPoly(p.sm, 'rgba(155,89,255,0.42)', 'rgba(190,140,255,0.75)', 1));
  if (state.layers.gtp) {
    DATA.pads.forEach(p => { if (p.pm.length) drawPoly(p.pm, 'rgba(102,240,218,0.62)', '#a0fff0', 1.5); });
    DATA.fills.filter(f=>f.l===7).forEach(f => drawPoly(f.pts, 'rgba(102,240,218,0.65)', '#a0fff0', 1.5));
  }
  if (state.layers.gta) {
    DATA.fills.filter(f=>f.l===9).forEach(f => drawPoly(f.pts, 'rgba(255,165,0,0.62)', '#ffd040', 2));
  }
  if (state.layers.gerber_gtp) {
    DATA.gerber_gtp.forEach(g => {
      if (g.k === 'p') drawPoly(g.pts, 'rgba(255,36,178,0.52)', '#ff5cd2', 2);
      else if (g.k === 'c') {
        const [cx, cy] = toPx(g.x, g.y);
        ctx.beginPath(); ctx.arc(cx, cy, g.r*state.scale, 0, Math.PI*2);
        ctx.fillStyle = 'rgba(255,36,178,0.52)'; ctx.fill();
      }
    });
  }

  if (state.layers.vias) {
    DATA.vias.forEach(v => {
      ctx.globalAlpha = netAlpha(v.net);
      const [cx, cy] = toPx(v.x, v.y);
      ctx.beginPath(); ctx.arc(cx, cy, Math.max(1.5, v.od*0.5*state.scale), 0, Math.PI*2);
      ctx.fillStyle = state.highlightNet===v.net?'#00ffc4':'#d2dae4'; ctx.fill();
      ctx.beginPath(); ctx.arc(cx, cy, Math.max(0.8, v.hd*0.5*state.scale), 0, Math.PI*2);
      ctx.fillStyle = '#0a0c10'; ctx.fill();
    });
    ctx.globalAlpha = 1.0;
  }

  if (state.layers.silk) {
    DATA.polys.filter(p=>p.l===3||p.l===4).forEach(p => drawPoly(p.pts, null, p.l===3?'#ffe05c':'#6ee182', Math.max(1, p.w*state.scale)));
    DATA.texts.forEach(t => {
      const [px, py] = toPx(t.x, t.y);
      ctx.fillStyle = t.l===3?'#ffe05c':'#6ee182';
      ctx.font = `${Math.max(9, Math.min(24, Math.round(t.sz*state.scale)))}px Consolas`;
      ctx.fillText(t.txt, px, py);
    });
  }

  if (state.layers.outline) DATA.outline.forEach(r => drawPoly(r, null, '#f048eb', 2));

  if (state.layers.ir_drop && DATA.physics_ir && irImg && irImg.complete) {
    const bb = DATA.physics_ir.bbox;
    const pTL = toPx(bb[0], bb[3]);
    const pBR = toPx(bb[2], bb[1]);
    ctx.save();
    ctx.globalAlpha = 0.86;
    ctx.drawImage(irImg, pTL[0], pTL[1], pBR[0] - pTL[0], pBR[1] - pTL[1]);
    ctx.restore();
    (DATA.physics_ir.vias || []).forEach(v => {
      const [vx, vy] = toPx(v.x, v.y);
      ctx.strokeStyle = v.sev === 'BLOCKER' ? '#ff3456' : '#ffd040';
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(vx, vy, 7, 0, Math.PI*2); ctx.stroke();
      ctx.fillStyle = '#0b1018'; ctx.fillRect(vx+8, vy-10, 78, 15);
      ctx.fillStyle = '#fff'; ctx.font = 'bold 10px Consolas';
      ctx.fillText(`${v.i}A ${v.dt}C`, vx+11, vy+1);
    });
  }

  if (state.layers.return_path && DATA.physics_rp) {
    const rp = DATA.physics_rp;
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
  }

  if (state.focusReticle) {
    const [rx, ry] = toPx(state.focusReticle[0], state.focusReticle[1]);
    ctx.strokeStyle = '#ff3864'; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.arc(rx, ry, 14, 0, Math.PI*2); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(rx-22, ry); ctx.lineTo(rx+22, ry); ctx.moveTo(rx, ry-22); ctx.lineTo(rx, ry+22); ctx.stroke();
  }
}

function resize() {
  const wrap = document.getElementById('canvas-wrap');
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
  state.ox = px - mx * state.scale;
  state.oy = py + my * state.scale;
  draw();
});
cv.addEventListener('mousedown', e => { state.dragging = true; state.lastX = e.clientX; state.lastY = e.clientY; });
window.addEventListener('mouseup', () => state.dragging = false);
window.addEventListener('mousemove', e => {
  const rect = cv.getBoundingClientRect();
  const [mx, my] = toMm(e.clientX - rect.left, e.clientY - rect.top);
  hud.textContent = `X: ${mx.toFixed(2)} mm | Y: ${my.toFixed(2)} mm | Scale: ${state.scale.toFixed(1)} px/mm`;
  if (state.dragging) {
    state.ox += e.clientX - state.lastX;
    state.oy += e.clientY - state.lastY;
    state.lastX = e.clientX; state.lastY = e.clientY;
    draw();
  }
});

buildUI();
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
) -> str:
    """Generate an interactive single-file HTML5 CAD microscope + physics workbench."""
    payload = _serialize_board_for_workbench(
        board,
        fab_pack=fab_pack,
        verify_report=verify_report,
        ir_result=ir_result,
        return_path_result=return_path_result,
    )
    html = _HTML_TEMPLATE.replace("__TITLE__", board.title).replace(
        "__BOARD_JSON__", json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return str(out)
