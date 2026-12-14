"""Generator for four self-contained, synthetic eprj3-lens examples.

Every generated .epcb2 and .esch2 passes `lceda-pro format validate` with 0 ERRORs,
and every example includes a real RS-274X Gerber.zip + Excellon DRL + BOM/CPL CSVs.

Examples created:
  1. case1_ghost_writeback_and_wrong_layer
     - U1 QFN-16 EPAD: .epcb2 has 4-quadrant GTP paste, but .esch2 still has solid paste
       (ghost writeback trap!) and exported Gerber GTP has resurrected 100% solid paste!
     - U2 QFN-12 EPAD: custom paste drawn on layerId=9 (TOP_ASSEMBLY/GTA) instead of 7 (GTP),
       so format validate PASSES yet exported Gerber GTP has 0% paste!
     - Duplicate PTH drill file in Gerber.zip.
  2. case2_high_density_visual_inspection
     - Bottom GND plane fractured into 3 disconnected islands + hair-thin 0.18mm pseudo-neck
     - Non-EPAD same-net via-in-pad on R1.1 (VBUS)
     - Silkscreen stroke & text overlapping exposed GTS pad opening
     - FPC mechanical stiffener (L14 GME) edge straddled by C3 and crowded by R2
     - Clean multi-net routing (VBUS, SPI_CLK, SPI_MOSI, GND) for net-highlight & 6-view showcase
  3. case3_clean_production_ready
     - Matching footprint paste, four EPAD windows and a continuous GND plane.
       Exercises the full jlc-fpc profile without trace-to-mask exceptions.
  4. case4_physics_ir_thermal_return_path
     - Paired layouts for comparing voltage drop and signal return paths.
"""

from __future__ import annotations

import csv
import io
import json
import math
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MM_TO_MIL = 1.0 / 0.0254
MM_TO_10MIL = 1.0 / 0.254


def _rec(head: Dict[str, Any], body: Dict[str, Any]) -> str:
    return f"{json.dumps(head, separators=(',', ':'), ensure_ascii=False)}||{json.dumps(body, separators=(',', ':'), ensure_ascii=False)}|"


def _std_layers(start_ticket: int = 2) -> Tuple[List[str], int]:
    defs = [
        (1, "TOP", "Top Layer", "#ff0000"),
        (2, "BOTTOM", "Bottom Layer", "#0000ff"),
        (3, "TOP_SILK", "Top Silkscreen Layer", "#ffcc00"),
        (4, "BOT_SILK", "Bottom Silkscreen Layer", "#66cc33"),
        (5, "TOP_SOLDER_MASK", "Top Solder Mask Layer", "#800080"),
        (6, "BOT_SOLDER_MASK", "Bottom Solder Mask Layer", "#aa00ff"),
        (7, "TOP_PASTE_MASK", "Top Paste Mask Layer", "#808080"),
        (8, "BOT_PASTE_MASK", "Bottom Paste Mask Layer", "#800000"),
        (9, "TOP_ASSEMBLY", "Top Assembly Layer", "#6969e9"),
        (10, "BOT_ASSEMBLY", "Bottom Assembly Layer", "#9069e9"),
        (11, "OUTLINE", "Board Outline Layer", "#f022f0"),
        (12, "MULTI", "Multi-Layer", "#00cccc"),
        (13, "DOCUMENT", "Document Layer", "#66ccff"),
        (14, "MECHANICAL", "Mechanical Layer", "#33cc99"),
    ]
    lines: List[str] = []
    t = start_ticket
    for lid, ltype, lname, color in defs:
        lines.append(
            _rec(
                {"type": "LAYER", "ticket": t, "id": json.dumps(["LAYER", lid], separators=(",", ":"))},
                {
                    "layerId": lid,
                    "layerType": ltype,
                    "layerName": lname,
                    "use": True,
                    "show": True,
                    "locked": False,
                    "activeColor": color,
                    "activateTransparency": 1,
                    "inactiveColor": color,
                    "inactiveTransparency": 0.4,
                },
            )
        )
        t += 1
    return lines, t


def _rect_path_mil(cx_mm: float, cy_mm: float, w_mm: float, h_mm: float, scale: float = MM_TO_MIL) -> List[Any]:
    x1 = round((cx_mm - w_mm / 2.0) * scale, 3)
    y1 = round((cy_mm - h_mm / 2.0) * scale, 3)
    x2 = round((cx_mm + w_mm / 2.0) * scale, 3)
    y2 = round((cy_mm + h_mm / 2.0) * scale, 3)
    return [x1, y1, "L", x2, y1, x2, y2, x1, y2, x1, y1]


def _poly_path_mil(pts_mm: List[Tuple[float, float]], scale: float = MM_TO_MIL) -> List[Any]:
    out: List[Any] = [round(pts_mm[0][0] * scale, 3), round(pts_mm[0][1] * scale, 3), "L"]
    for x, y in pts_mm[1:]:
        out.extend([round(x * scale, 3), round(y * scale, 3)])
    return out


def _pcb_canvas(ticket: int) -> str:
    return _rec(
        {"type": "CANVAS", "ticket": ticket, "id": "CANVAS"},
        {
            "originX": 0,
            "originY": 0,
            "unit": "mm",
            "gridXSize": 5,
            "gridYSize": 5,
            "snapXSize": 5,
            "snapYSize": 5,
            "altSnapXSize": 5,
            "altSnapYSize": 5,
            "gridType": "NONE",
            "multiGridType": "NONE",
            "multiGridRatio": 5,
            "highlightValue": 0.5,
            "layerBrightness": "NORMAL",
        },
    )


def _build_qfn_footprint(
    uuid: str,
    title: str,
    pins_per_side: int = 4,
    pitch_mm: float = 0.50,
    body_mm: float = 3.0,
    epad_mm: float = 1.60,
    epad_paste_mode: str = "quad_l7",  # "quad_l7", "solid_auto", "wrong_l9"
    silk_on_pad_bug: bool = False,
) -> Tuple[List[str], Dict[str, str]]:
    """Generate a valid EasyEDA Pro FOOTPRINT DOCHEAD section for a QFN IC + pin_num -> pad_id map."""
    lines: List[str] = []
    pad_ids: Dict[str, str] = {}
    t = 1
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 200, "id": "DOCHEAD"},
            {"docType": "FOOTPRINT", "client": "eprj3lens", "uuid": uuid, "updateTime": 1796512201000, "version": "1724175840000", "editVersion": "4.1.117", "user": {}},
        )
    )
    lines.append(_pcb_canvas(t))
    t += 1
    lines.append(_rec({"type": "META", "ticket": t, "id": "META"}, {"title": title, "description": title, "tags": ["QFN"], "source": ""}))
    t += 1
    layer_lines, t = _std_layers(t)
    lines.extend(layer_lines)

    # Perimeter SMD pads (4 sides, CCW starting top-left going down)
    half_span = (pins_per_side - 1) * pitch_mm / 2.0
    pad_len = 0.65
    pad_wid = 0.28
    pad_ring_r = body_mm / 2.0 + 0.10
    pin_idx = 1

    def add_pad(num: str, cx: float, cy: float, w: float, h: float, paste_exp: float = 0.0, solder_exp: float = 0.0508) -> None:
        nonlocal t
        pid = f"e{t}"
        pad_ids[num] = pid
        lines.append(
            _rec(
                {"type": "PAD", "ticket": t, "id": pid},
                {
                    "groupId": 0,
                    "netName": "",
                    "layerId": 1,
                    "num": num,
                    "centerX": round(cx * MM_TO_MIL, 3),
                    "centerY": round(cy * MM_TO_MIL, 3),
                    "padAngle": 0,
                    "hole": {"holeType": "ROUND", "width": 0, "height": 0},
                    "defaultPad": {
                        "padType": "RECT",
                        "width": round(w * MM_TO_MIL, 3),
                        "height": round(h * MM_TO_MIL, 3),
                        "radius": 0,
                    },
                    "specialPad": [],
                    "padOffsetX": 0,
                    "padOffsetY": 0,
                    "relativeAngle": 0,
                    "plated": True,
                    "padType": "NORMAL",
                    "topSolderExpansion": round(solder_exp * MM_TO_MIL, 3),
                    "bottomSolderExpansion": None,
                    "topPasteExpansion": round(paste_exp * MM_TO_MIL, 3),
                    "bottomPasteExpansion": None,
                    "locked": False,
                    "zIndex": t,
                    "connectMode": None,
                    "spokeSpace": None,
                    "spokeWidth": None,
                    "spokeAngle": None,
                    "padLen": 0,
                },
            )
        )
        t += 1

    # Left side (top to bottom)
    for i in range(pins_per_side):
        add_pad(str(pin_idx), -pad_ring_r, half_span - i * pitch_mm, pad_len, pad_wid)
        pin_idx += 1
    # Bottom side (left to right)
    for i in range(pins_per_side):
        add_pad(str(pin_idx), -half_span + i * pitch_mm, -pad_ring_r, pad_wid, pad_len)
        pin_idx += 1
    # Right side (bottom to top)
    for i in range(pins_per_side):
        add_pad(str(pin_idx), pad_ring_r, -half_span + i * pitch_mm, pad_len, pad_wid)
        pin_idx += 1
    # Top side (right to left)
    for i in range(pins_per_side):
        add_pad(str(pin_idx), half_span - i * pitch_mm, pad_ring_r, pad_wid, pad_len)
        pin_idx += 1

    # Center Thermal EPAD
    ep_paste_exp = 0.0 if epad_paste_mode == "solid_auto" else -25.4  # -1000 mil disables auto paste
    add_pad("EP", 0.0, 0.0, epad_mm, epad_mm, paste_exp=ep_paste_exp)

    # Custom 4-quadrant EPAD paste windows (~52% coverage) on layer 7 (GTP) or wrongly on layer 9 (GTA)!
    if epad_paste_mode in ("quad_l7", "wrong_l9"):
        target_lid = 7 if epad_paste_mode == "quad_l7" else 9
        q_size = epad_mm * 0.36  # 4 * (0.36)^2 = 51.8% area coverage!
        q_off = epad_mm * 0.24
        for sx in (-1, 1):
            for sy in (-1, 1):
                lines.append(
                    _rec(
                        {"type": "FILL", "ticket": t, "id": f"e{t}"},
                        {
                            "groupId": 0,
                            "netName": "",
                            "layerId": target_lid,
                            "width": 0.2,
                            "fillStyle": "SOLID",
                            "path": [_rect_path_mil(sx * q_off, sy * q_off, q_size, q_size)],
                            "locked": False,
                            "zIndex": t,
                        },
                    )
                )
                t += 1

    # Silkscreen corner marks (clean outside pads, OR intentionally overlapping pad 1 if silk_on_pad_bug)
    c_out = body_mm / 2.0 + 0.58
    if silk_on_pad_bug:
        # Bad silkscreen rectangle cutting straight across left-side pads!
        lines.append(
            _rec(
                {"type": "POLY", "ticket": t, "id": f"e{t}"},
                {
                    "groupId": 0,
                    "netName": "",
                    "layerId": 3,
                    "width": round(0.15 * MM_TO_MIL, 3),
                    "path": _poly_path_mil([(-pad_ring_r, half_span + 0.25), (-pad_ring_r, -half_span - 0.25)]),
                    "locked": False,
                    "zIndex": t,
                    "polyType": "NORMAL",
                },
            )
        )
        t += 1
    else:
        # Clean corner fiducials well outside all pads
        for sx in (-1, 1):
            for sy in (-1, 1):
                pts = [
                    (sx * (c_out - 0.35), sy * c_out),
                    (sx * c_out, sy * c_out),
                    (sx * c_out, sy * (c_out - 0.35)),
                ]
                lines.append(
                    _rec(
                        {"type": "POLY", "ticket": t, "id": f"e{t}"},
                        {
                            "groupId": 0,
                            "netName": "",
                            "layerId": 3,
                            "width": round(0.15 * MM_TO_MIL, 3),
                            "path": _poly_path_mil(pts),
                            "locked": False,
                            "zIndex": t,
                            "polyType": "NORMAL",
                        },
                    )
                )
                t += 1

    return lines, pad_ids


def _build_0603_footprint(uuid: str, title: str = "R0603") -> Tuple[List[str], Dict[str, str]]:
    """Generate a clean 0603 SMD passive footprint."""
    lines: List[str] = []
    pad_ids: Dict[str, str] = {}
    t = 1
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 100, "id": "DOCHEAD"},
            {"docType": "FOOTPRINT", "client": "eprj3lens", "uuid": uuid, "updateTime": 1796512201000, "version": "1724175840000", "editVersion": "4.1.117", "user": {}},
        )
    )
    lines.append(_pcb_canvas(t))
    t += 1
    lines.append(_rec({"type": "META", "ticket": t, "id": "META"}, {"title": title, "description": title, "tags": ["0603"], "source": ""}))
    t += 1
    layer_lines, t = _std_layers(t)
    lines.extend(layer_lines)

    for num, cx in (("1", -0.75), ("2", 0.75)):
        pid = f"e{t}"
        pad_ids[num] = pid
        lines.append(
            _rec(
                {"type": "PAD", "ticket": t, "id": pid},
                {
                    "groupId": 0,
                    "netName": "",
                    "layerId": 1,
                    "num": num,
                    "centerX": round(cx * MM_TO_MIL, 3),
                    "centerY": 0,
                    "padAngle": 0,
                    "hole": {"holeType": "ROUND", "width": 0, "height": 0},
                    "defaultPad": {"padType": "RECT", "width": round(0.75 * MM_TO_MIL, 3), "height": round(0.85 * MM_TO_MIL, 3), "radius": 0},
                    "specialPad": [],
                    "padOffsetX": 0,
                    "padOffsetY": 0,
                    "relativeAngle": 0,
                    "plated": True,
                    "padType": "NORMAL",
                    "topSolderExpansion": round(0.0508 * MM_TO_MIL, 3),
                    "bottomSolderExpansion": None,
                    "topPasteExpansion": 0,
                    "bottomPasteExpansion": None,
                    "locked": False,
                    "zIndex": t,
                    "connectMode": None,
                    "spokeSpace": None,
                    "spokeWidth": None,
                    "spokeAngle": None,
                    "padLen": 0,
                },
            )
        )
        t += 1

    # Clean top/bottom silkscreen bars (clear of pads)
    for sy in (-0.68, 0.68):
        lines.append(
            _rec(
                {"type": "POLY", "ticket": t, "id": f"e{t}"},
                {
                    "groupId": 0,
                    "netName": "",
                    "layerId": 3,
                    "width": round(0.12 * MM_TO_MIL, 3),
                    "path": _poly_path_mil([(-0.30, sy), (0.30, sy)]),
                    "locked": False,
                    "zIndex": t,
                    "polyType": "NORMAL",
                },
            )
        )
        t += 1
    return lines, pad_ids


def _build_header_footprint(uuid: str, title: str = "HDR_1x4_2.54", pins: int = 4) -> Tuple[List[str], Dict[str, str]]:
    """Generate a clean 4-pin 2.54mm PTH header footprint."""
    lines: List[str] = []
    pad_ids: Dict[str, str] = {}
    t = 1
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 100, "id": "DOCHEAD"},
            {"docType": "FOOTPRINT", "client": "eprj3lens", "uuid": uuid, "updateTime": 1796512201000, "version": "1724175840000", "editVersion": "4.1.117", "user": {}},
        )
    )
    lines.append(_pcb_canvas(t))
    t += 1
    lines.append(_rec({"type": "META", "ticket": t, "id": "META"}, {"title": title, "description": title, "tags": ["Header"], "source": ""}))
    t += 1
    layer_lines, t = _std_layers(t)
    lines.extend(layer_lines)

    for i in range(pins):
        cy = (i - (pins - 1) / 2.0) * 2.54
        num = str(i + 1)
        pid = f"e{t}"
        pad_ids[num] = pid
        lines.append(
            _rec(
                {"type": "PAD", "ticket": t, "id": pid},
                {
                    "groupId": 0,
                    "netName": "",
                    "layerId": 12,
                    "num": num,
                    "centerX": 0,
                    "centerY": round(cy * MM_TO_MIL, 3),
                    "padAngle": 0,
                    "hole": {"holeType": "ROUND", "width": round(0.90 * MM_TO_MIL, 3), "height": round(0.90 * MM_TO_MIL, 3)},
                    "defaultPad": {"padType": "RECT" if i == 0 else "ELLIPSE", "width": round(1.65 * MM_TO_MIL, 3), "height": round(1.65 * MM_TO_MIL, 3), "radius": 0},
                    "specialPad": [],
                    "padOffsetX": 0,
                    "padOffsetY": 0,
                    "relativeAngle": 0,
                    "plated": True,
                    "padType": "NORMAL",
                    "topSolderExpansion": round(0.0508 * MM_TO_MIL, 3),
                    "bottomSolderExpansion": round(0.0508 * MM_TO_MIL, 3),
                    "topPasteExpansion": -1000,
                    "bottomPasteExpansion": -1000,
                    "locked": False,
                    "zIndex": t,
                    "connectMode": None,
                    "spokeSpace": None,
                    "spokeWidth": None,
                    "spokeAngle": None,
                    "padLen": 0,
                },
            )
        )
        t += 1
    return lines, pad_ids


def _build_sch_page(uuid: str, title: str, sch_footprints: List[Tuple[List[str], Dict[str, str]]]) -> str:
    """Build a valid .esch2 file embedding the schematic-side FOOTPRINT sections."""
    lines: List[str] = []
    for fp_lines, _ in sch_footprints:
        lines.extend(fp_lines)
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 10, "id": "DOCHEAD"},
            {"docType": "SCH_PAGE", "client": "eprj3lens", "uuid": uuid, "updateTime": 1796512201000, "version": "1724175840000", "editVersion": "4.1.117", "user": {}},
        )
    )
    lines.append(_rec({"type": "CANVAS", "ticket": 1, "id": "CANVAS"}, {"originX": 0, "originY": 0, "yAxisDirection": "up"}))
    lines.append(_rec({"type": "META", "ticket": 2, "id": "META"}, {"title": title, "source": "", "schematic": f"s_{uuid}", "zIndex": 1}))
    return "\n".join(lines) + "\n"


def _gerber_coord(mm: float) -> int:
    return int(round(mm * 100000))


def _write_gerber_regions(layer_name: str, polygons_mm: List[List[Tuple[float, float]]], lines_mm: Optional[List[Tuple[float, float, float, float, float]]] = None) -> str:
    """Emit a genuine standard RS-274X Gerber file (4.5 mm format) with G36/G37 regions and D01 tracks."""
    out = [
        f"G04 Layer: {layer_name}*",
        "G04 Generated by eprj3-lens open-source example builder*",
        "%FSLAX45Y45*%",
        "%MOMM*%",
        "%LPD*%",
        "%ADD10C,0.15000*%",
        "%ADD11C,0.25000*%",
        "%ADD12C,0.40000*%",
        "G75*",
    ]
    for poly in polygons_mm:
        if len(poly) < 3:
            continue
        out.append("G36*")
        x0, y0 = poly[0]
        out.append(f"G01X{_gerber_coord(x0)}Y{_gerber_coord(y0)}D02*")
        for x, y in poly[1:]:
            out.append(f"X{_gerber_coord(x)}Y{_gerber_coord(y)}D01*")
        out.append(f"X{_gerber_coord(x0)}Y{_gerber_coord(y0)}D01*")
        out.append("G37*")

    if lines_mm:
        for x1, y1, x2, y2, w in lines_mm:
            ap = "D10" if w <= 0.18 else ("D11" if w <= 0.30 else "D12")
            out.append(f"G54{ap}*")
            out.append(f"G01X{_gerber_coord(x1)}Y{_gerber_coord(y1)}D02*")
            out.append(f"X{_gerber_coord(x2)}Y{_gerber_coord(y2)}D01*")

    out.append("M02*")
    return "\n".join(out) + "\n"


def _write_excellon_drl(hits: List[Tuple[float, float, float]], comment: str = "PTH Drill") -> str:
    tools_map: Dict[float, str] = {}
    by_tool: Dict[str, List[Tuple[float, float]]] = {}
    for x, y, d in hits:
        rd = round(d, 3)
        if rd not in tools_map:
            tname = f"T{len(tools_map)+1:02d}"
            tools_map[rd] = tname
            by_tool[tname] = []
        by_tool[tools_map[rd]].append((x, y))

    out = ["M48", f";{comment}", "METRIC,TZ", "FMAT,2"]
    for d, tname in tools_map.items():
        out.append(f"{tname}C{d:.4f}")
    out.extend(["%", "G90", "G05"])
    for tname, pts in by_tool.items():
        out.append(tname)
        for x, y in pts:
            out.append(f"X{x:.4f}Y{y:.4f}")
    out.append("M30")
    return "\n".join(out) + "\n"


def _rect_pts(cx: float, cy: float, w: float, h: float) -> List[Tuple[float, float]]:
    hw, hh = w / 2.0, h / 2.0
    return [(cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)]


def _circle_pts(cx: float, cy: float, r: float, segs: int = 20) -> List[Tuple[float, float]]:
    return [(cx + r * math.cos(2 * math.pi * i / segs), cy + r * math.sin(2 * math.pi * i / segs)) for i in range(segs)]


def _emit_project(
    root_dir: Path,
    name: str,
    width_mm: float,
    height_mm: float,
    pcb_footprints: List[Tuple[List[str], Dict[str, str]]],
    sch_footprints: List[Tuple[List[str], Dict[str, str]]],
    components: List[Dict[str, Any]],
    tracks: List[Dict[str, Any]],
    vias: List[Dict[str, Any]],
    pours: List[Dict[str, Any]],
    extra_polys: List[Dict[str, Any]],
    extra_texts: List[Dict[str, Any]],
    gerber_gtp_override: Optional[List[List[Tuple[float, float]]]] = None,
    duplicate_drill: bool = False,
) -> Path:
    """Write a complete .eprj3 folder project + real RS-274X Gerber.zip + BOM/CPL."""
    proj_dir = root_dir / name
    pcb_dir = proj_dir / "pcb"
    sch_dir = proj_dir / "sch" / name
    fab_dir = root_dir / "fab"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    sch_dir.mkdir(parents=True, exist_ok=True)
    fab_dir.mkdir(parents=True, exist_ok=True)

    # .eprj3 & project2.json
    (proj_dir / f"{name}.eprj3").write_text(
        json.dumps({"name": name, "format": "folder", "pcb_count": 1, "boards": []}, indent=2),
        encoding="utf-8",
    )
    (proj_dir / "project2.json").write_text(
        json.dumps({"title": name, "editorVersion": "4.1.117", "description": f"eprj3-lens open-source example: {name}"}, indent=2),
        encoding="utf-8",
    )

    # .esch2 (LF line endings)
    sch_path = sch_dir / f"{name}_Main.esch2"
    with sch_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(_build_sch_page(f"sch_{name[:12]}", f"{name}_Main", sch_footprints))

    # Map fp_uuid -> {pin_num: pad_elem_id}
    fp_pad_map: Dict[str, Dict[str, str]] = {}
    lines: List[str] = []
    for fp_lines, pmap in pcb_footprints:
        # extract uuid from DOCHEAD line
        dh_body = json.loads(fp_lines[0].split("||", 1)[1][:-1])
        fp_pad_map[dh_body["uuid"]] = pmap
        lines.extend(fp_lines)

    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 5000, "id": "DOCHEAD"},
            {"docType": "PCB", "client": "eprj3lens", "uuid": f"pcb_{name[:12]}", "updateTime": 1796512201000, "version": "1724175840000", "editVersion": "4.1.117", "user": {}},
        )
    )
    t = 1
    lines.append(_pcb_canvas(t))
    t += 1
    lines.append(_rec({"type": "META", "ticket": t, "id": "META"}, {"title": name, "parent": "", "source": "", "board": f"brd_{name[:10]}", "zIndex": None}))
    t += 1
    layer_lines, t = _std_layers(t)
    lines.extend(layer_lines)

    # Collect unique nets
    nets = set(["GND", "VBUS"])
    for c in components:
        for net in c.get("pin_nets", {}).values():
            if net:
                nets.add(net)
    for tr in tracks:
        if tr.get("net"):
            nets.add(tr["net"])
    for v in vias:
        if v.get("net"):
            nets.add(v["net"])
    for n in sorted(nets):
        lines.append(
            _rec(
                {"type": "NET", "ticket": t, "id": json.dumps(["NET", n], separators=(",", ":"))},
                {
                    "netType": None,
                    "specialColor": None,
                    "retLine": True,
                    "differentialName": None,
                    "isPositiveNet": False,
                    "equalLengthGroupName": None,
                },
            )
        )
        t += 1

    # Board outline (layer 11)
    outline_pts = [(0.0, 0.0), (width_mm, 0.0), (width_mm, height_mm), (0.0, height_mm), (0.0, 0.0)]
    lines.append(
        _rec(
            {"type": "POLY", "ticket": t, "id": "outline_main"},
            {"partitionId": "", "groupId": 0, "netName": "", "layerId": 11, "width": round(0.15 * MM_TO_MIL, 3), "path": _poly_path_mil(outline_pts), "locked": False, "zIndex": 1, "polyType": "NORMAL"},
        )
    )
    t += 1

    # Extra polys (stiffener layer 14, silkscreen layer 3, etc.)
    for idx, ep in enumerate(extra_polys):
        lines.append(
            _rec(
                {"type": "POLY", "ticket": t, "id": f"poly_{idx}"},
                {
                    "partitionId": "",
                    "groupId": 0,
                    "netName": "",
                    "layerId": ep["layer_id"],
                    "width": round(ep.get("width_mm", 0.15) * MM_TO_MIL, 3),
                    "path": _poly_path_mil(ep["pts"]),
                    "locked": False,
                    "zIndex": t,
                    "polyType": "NORMAL",
                },
            )
        )
        t += 1

    # Components + ATTR (Footprint, Designator) + PAD_NET
    for idx, c in enumerate(components):
        cid = f"comp_{idx:03d}"
        lines.append(
            _rec(
                {"type": "COMPONENT", "ticket": t, "id": cid},
                {
                    "partitionId": "",
                    "groupId": 0,
                    "layerId": c.get("layer_id", 1),
                    "x": round(c["x"] * MM_TO_MIL, 3),
                    "y": round(c["y"] * MM_TO_MIL, 3),
                    "angle": c.get("angle", 0),
                    "attrs": {"DeviceName": json.dumps({"name": c["device"], "source": "", "uuid": f"dev_{idx}"})},
                    "locked": False,
                    "zIndex": -1,
                    "footprintPrimitives": True,
                },
            )
        )
        t += 1
        lines.append(
            _rec(
                {"type": "ATTR", "ticket": t, "id": f"{cid}_fp"},
                {
                    "partitionId": "",
                    "groupID": 0,
                    "parentId": cid,
                    "layerId": 3,
                    "x": None,
                    "y": None,
                    "key": "Footprint",
                    "value": c["fp_uuid"],
                    "keyVisible": False,
                    "valueVisible": False,
                    "fontFamily": "default",
                    "fontSize": 35,
                    "strokeWidth": 5,
                    "bold": 0,
                    "italic": 0,
                    "origin": "LEFT_BOTTOM",
                    "angle": 0,
                    "reverse": False,
                    "expansion": 0,
                    "mirror": False,
                    "locked": False,
                    "zIndex": t,
                },
            )
        )
        t += 1
        tx_mm = c.get("des_x", c["x"] - 0.8)
        ty_mm = c.get("des_y", c["y"] + c.get("des_dy", 1.8))
        lines.append(
            _rec(
                {"type": "ATTR", "ticket": t, "id": f"{cid}_des"},
                {
                    "partitionId": "",
                    "groupID": 0,
                    "parentId": cid,
                    "layerId": 3,
                    "x": round(tx_mm * MM_TO_MIL, 3),
                    "y": round(ty_mm * MM_TO_MIL, 3),
                    "key": "Designator",
                    "value": c["designator"],
                    "keyVisible": False,
                    "valueVisible": True,
                    "fontFamily": "default",
                    "fontSize": round(0.95 * MM_TO_MIL, 3),
                    "strokeWidth": round(0.15 * MM_TO_MIL, 3),
                    "bold": 0,
                    "italic": 0,
                    "origin": "LEFT_BOTTOM",
                    "angle": 0,
                    "reverse": False,
                    "expansion": 0,
                    "mirror": False,
                    "locked": False,
                    "zIndex": t,
                },
            )
        )
        t += 1
        pmap = fp_pad_map.get(c["fp_uuid"], {})
        for pin_num, net_name in c.get("pin_nets", {}).items():
            pad_elem_id = pmap.get(str(pin_num))
            if not pad_elem_id:
                continue
            lines.append(
                _rec(
                    {"type": "PAD_NET", "ticket": t, "id": json.dumps(["PAD_NET", cid, str(pin_num), pad_elem_id], separators=(",", ":"))},
                    {"partitionId": "", "padNet": net_name, "padLen": None, "propagationDelay": None, "attrsMap": {}},
                )
            )
            t += 1

    # Tracks
    for idx, tr in enumerate(tracks):
        lines.append(
            _rec(
                {"type": "LINE", "ticket": t, "id": f"trk_{idx:04d}"},
                {
                    "partitionId": "",
                    "groupId": 0,
                    "netName": tr["net"],
                    "layerId": tr["layer_id"],
                    "startX": round(tr["x1"] * MM_TO_MIL, 3),
                    "startY": round(tr["y1"] * MM_TO_MIL, 3),
                    "endX": round(tr["x2"] * MM_TO_MIL, 3),
                    "endY": round(tr["y2"] * MM_TO_MIL, 3),
                    "width": round(tr["w"] * MM_TO_MIL, 3),
                    "locked": False,
                    "zIndex": -1,
                },
            )
        )
        t += 1

    # Vias
    for idx, v in enumerate(vias):
        lines.append(
            _rec(
                {"type": "VIA", "ticket": t, "id": f"via_{idx:04d}"},
                {
                    "partitionId": "",
                    "groupId": 0,
                    "netName": v["net"],
                    "ruleName": "",
                    "centerX": round(v["x"] * MM_TO_MIL, 3),
                    "centerY": round(v["y"] * MM_TO_MIL, 3),
                    "holeDiameter": round(v.get("hd", 0.25) * MM_TO_MIL, 3),
                    "viaDiameter": round(v.get("od", 0.55) * MM_TO_MIL, 3),
                    "viaType": "NORMAL",
                    "topSolderExpansion": None,
                    "bottomSolderExpansion": None,
                    "locked": False,
                    "unusedInnerLayers": [],
                    "propagationDelay": 0,
                },
            )
        )
        t += 1

    # Copper Pours (POUR in 1 mil + POURED in 10 mil matching EasyEDA Pro!)
    for idx, pr in enumerate(pours):
        pid = f"pour_{idx:03d}"
        lines.append(
            _rec(
                {"type": "POUR", "ticket": t, "id": pid},
                {
                    "partitionId": "",
                    "groupId": 0,
                    "netName": pr["net"],
                    "layerId": pr["layer_id"],
                    "width": 0.2,
                    "name": pr["name"],
                    "order": 1,
                    "path": [_poly_path_mil(pr["boundary"], MM_TO_MIL)],
                    "pourType": {"pourType": "SOLID", "fineness": 8},
                    "keepIsland": False,
                    "locked": False,
                    "zIndex": -1,
                },
            )
        )
        t += 1
        pour_fills = []
        for poly_pts in pr["islands"]:
            pour_fills.append({"strokeWidth": 0, "fill": True, "path": [_poly_path_mil(poly_pts, MM_TO_10MIL)]})
        lines.append(
            _rec(
                {"type": "POURED", "ticket": t, "id": json.dumps(["POURED", pid], separators=(",", ":"))},
                {"pourFill": pour_fills},
            )
        )
        t += 1

    # Free silkscreen strings
    for idx, st in enumerate(extra_texts):
        lines.append(
            _rec(
                {"type": "STRING", "ticket": t, "id": f"str_{idx:03d}"},
                {
                    "partitionId": "",
                    "groupId": 0,
                    "layerId": st.get("layer_id", 3),
                    "x": round(st["x"] * MM_TO_MIL, 3),
                    "y": round(st["y"] * MM_TO_MIL, 3),
                    "text": st["text"],
                    "fontFamily": "default",
                    "fontSize": round(st.get("size_mm", 1.0) * MM_TO_MIL, 3),
                    "strokeWidth": round(0.15 * MM_TO_MIL, 3),
                    "bold": 0,
                    "italic": 0,
                    "origin": "LEFT_BOTTOM",
                    "angle": 0,
                    "reverse": False,
                    "expansion": 0,
                    "mirror": False,
                    "locked": False,
                    "zIndex": -1,
                },
            )
        )
        t += 1

    epcb_path = pcb_dir / f"{name}.epcb2"
    with epcb_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    # Parse back with our own parser to emit 100% accurate RS-274X Gerber.zip!
    from eprj3_lens.parsers.eprj3 import parse_eprj3
    from eprj3_lens.spatial import fill_to_polygon, pad_to_polygon

    board = parse_eprj3(epcb_path)

    gtl_polys: List[List[Tuple[float, float]]] = []
    gbl_polys: List[List[Tuple[float, float]]] = []
    gts_polys: List[List[Tuple[float, float]]] = []
    gbs_polys: List[List[Tuple[float, float]]] = []
    gtp_polys: List[List[Tuple[float, float]]] = []
    gto_lines: List[Tuple[float, float, float, float, float]] = []
    drill_hits: List[Tuple[float, float, float]] = []

    for p in board.pads:
        pg = pad_to_polygon(p)
        coords = list(pg.exterior.coords)
        if p.layer_id in (1, 12):
            gtl_polys.append(coords)
            sm_exp = p.top_solder_expansion if p.top_solder_expansion is not None else 0.0508
            gts_polys.append(list(pad_to_polygon(p, expansion_mm=sm_exp).exterior.coords))
        if p.layer_id in (2, 12):
            gbl_polys.append(coords)
            sm_exp_b = p.bot_solder_expansion if p.bot_solder_expansion is not None else 0.0508
            gbs_polys.append(list(pad_to_polygon(p, expansion_mm=sm_exp_b).exterior.coords))
        if p.layer_id == 1 and p.is_smd and not p.paste_disabled:
            gtp_polys.append(list(pad_to_polygon(p, expansion_mm=(p.top_paste_expansion or 0.0)).exterior.coords))
        if p.hole_diameter > 0:
            drill_hits.append((p.cx, p.cy, p.hole_diameter))

    for poly in board.polys:
        if poly.layer_id == 3 and len(poly.points) >= 2:
            for a, b in zip(poly.points[:-1], poly.points[1:]):
                gto_lines.append((a[0], a[1], b[0], b[1], max(0.12, poly.width)))

    for f in board.fills:
        g = fill_to_polygon(f)
        if g is None:
            continue
        sub_geoms = list(g.geoms) if g.geom_type == "MultiPolygon" else [g]
        for sg in sub_geoms:
            coords = list(sg.exterior.coords)
            if f.layer_id == 1:
                gtl_polys.append(coords)
            elif f.layer_id == 2:
                gbl_polys.append(coords)
            elif f.layer_id == 7:
                gtp_polys.append(coords)

    for v in board.vias:
        ring = _circle_pts(v.cx, v.cy, v.outer_diameter / 2.0)
        gtl_polys.append(ring)
        gbl_polys.append(ring)
        drill_hits.append((v.cx, v.cy, v.hole_diameter))

    for pr in pours:
        for poly_pts in pr["islands"]:
            if pr["layer_id"] == 1:
                gtl_polys.append(poly_pts)
            elif pr["layer_id"] == 2:
                gbl_polys.append(poly_pts)

    if gerber_gtp_override is not None:
        gtp_polys.extend(gerber_gtp_override)

    gtl_lines = [(tr.x1, tr.y1, tr.x2, tr.y2, tr.width) for tr in board.tracks if tr.layer_id == 1]
    gbl_lines = [(tr.x1, tr.y1, tr.x2, tr.y2, tr.width) for tr in board.tracks if tr.layer_id == 2]
    gko_lines = [(outline_pts[i][0], outline_pts[i][1], outline_pts[i + 1][0], outline_pts[i + 1][1], 0.15) for i in range(len(outline_pts) - 1)]

    gz_path = fab_dir / f"Gerber_{name}.zip"
    with zipfile.ZipFile(gz_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Gerber_TopLayer.GTL", _write_gerber_regions("TopLayer", gtl_polys, gtl_lines))
        zf.writestr("Gerber_BottomLayer.GBL", _write_gerber_regions("BottomLayer", gbl_polys, gbl_lines))
        zf.writestr("Gerber_TopSolderMaskLayer.GTS", _write_gerber_regions("TopSolderMaskLayer", gts_polys))
        zf.writestr("Gerber_BottomSolderMaskLayer.GBS", _write_gerber_regions("BottomSolderMaskLayer", gbs_polys))
        zf.writestr("Gerber_TopPasteMaskLayer.GTP", _write_gerber_regions("TopPasteMaskLayer", gtp_polys))
        zf.writestr("Gerber_TopSilkscreenLayer.GTO", _write_gerber_regions("TopSilkscreenLayer", [], gto_lines))
        zf.writestr("Gerber_BoardOutlineLayer.GKO", _write_gerber_regions("BoardOutlineLayer", [], gko_lines))
        zf.writestr("Drill_PTH_Through.DRL", _write_excellon_drl(drill_hits, "Primary PTH Drill"))
        if duplicate_drill:
            zf.writestr("Drill_PTH_Duplicate_Old.DRL", _write_excellon_drl(drill_hits, "Duplicate overlapping PTH Drill!"))

    # BOM & CPL CSVs
    bom_buf = io.StringIO()
    bw = csv.writer(bom_buf)
    bw.writerow(["Comment", "Designator", "Footprint", "LCSC Part #", "Quantity"])
    for c in components:
        bw.writerow([c["device"], c["designator"], c["fp_name"], c.get("lcsc", "C100000"), 1])
    (fab_dir / f"BOM_{name}.csv").write_text(bom_buf.getvalue(), encoding="utf-8")

    cpl_buf = io.StringIO()
    cw = csv.writer(cpl_buf)
    cw.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
    for c in components:
        cw.writerow([c["designator"], f"{c['x']:.3f}mm", f"{c['y']:.3f}mm", "Top" if c.get("layer_id", 1) == 1 else "Bottom", c.get("angle", 0)])
    (fab_dir / f"CPL_{name}.csv").write_text(cpl_buf.getvalue(), encoding="utf-8")

    return epcb_path


def generate_all(base_dir: Path) -> Dict[str, Path]:
    created: Dict[str, Path] = {}

    # =========================================================================
    # CASE 1: Ghost Writeback (.esch2 -> .epcb2) + Wrong Layer (L9 GTA -> 0% GTP)
    # =========================================================================
    fp_u1_uuid = "fp_qfn16_u1_demo01"
    fp_u2_uuid = "fp_qfn12_u2_demo02"
    fp_0603_uuid = "fp_0603_std_demo03"
    fp_hdr_uuid = "fp_hdr4_std_demo04"

    # In .epcb2: U1 has clean 4-quadrant L7 paste; U2 has WRONG layerId=9 paste!
    c1_pcb_fps = [
        _build_qfn_footprint(fp_u1_uuid, "QFN16_3x3_EPAD", pins_per_side=4, body_mm=3.0, epad_mm=1.60, epad_paste_mode="quad_l7"),
        _build_qfn_footprint(fp_u2_uuid, "QFN12_2.5x2.5_EPAD", pins_per_side=3, body_mm=2.5, epad_mm=1.30, epad_paste_mode="wrong_l9"),
        _build_0603_footprint(fp_0603_uuid, "R0603"),
        _build_header_footprint(fp_hdr_uuid, "HDR_1x4"),
    ]
    # In .esch2: U1 STILL has the OLD solid auto-paste (ghost writeback trap!)
    c1_sch_fps = [
        _build_qfn_footprint(fp_u1_uuid, "QFN16_3x3_EPAD", pins_per_side=4, body_mm=3.0, epad_mm=1.60, epad_paste_mode="solid_auto"),
        _build_qfn_footprint(fp_u2_uuid, "QFN12_2.5x2.5_EPAD", pins_per_side=3, body_mm=2.5, epad_mm=1.30, epad_paste_mode="wrong_l9"),
        _build_0603_footprint(fp_0603_uuid, "R0603"),
        _build_header_footprint(fp_hdr_uuid, "HDR_1x4"),
    ]
    c1_comps = [
        {"designator": "U1", "device": "SENSOR_PMIC_QFN16", "fp_uuid": fp_u1_uuid, "fp_name": "QFN16_3x3_EPAD", "x": 10.0, "y": 11.0, "angle": 0, "des_dy": 2.4,
         "pin_nets": {"1": "VBUS", "2": "SPI_CLK", "3": "SPI_MOSI", "4": "GND", "9": "V3V3", "16": "GND", "EP": "GND"}},
        {"designator": "U2", "device": "IMU_QFN12", "fp_uuid": fp_u2_uuid, "fp_name": "QFN12_2.5x2.5_EPAD", "x": 21.0, "y": 11.0, "angle": 0, "des_dy": 2.2,
         "pin_nets": {"1": "V3V3", "2": "SPI_CLK", "3": "SPI_MOSI", "6": "GND", "EP": "GND"}},
        {"designator": "C1", "device": "100nF_0603", "fp_uuid": fp_0603_uuid, "fp_name": "R0603", "x": 10.0, "y": 5.0, "angle": 0, "des_dy": 1.2, "pin_nets": {"1": "VBUS", "2": "GND"}},
        {"designator": "R1", "device": "10k_0603", "fp_uuid": fp_0603_uuid, "fp_name": "R0603", "x": 15.5, "y": 16.5, "angle": 0, "des_dy": 1.2, "pin_nets": {"1": "V3V3", "2": "SPI_CLK"}},
        {"designator": "J1", "device": "HDR_1x4", "fp_uuid": fp_hdr_uuid, "fp_name": "HDR_1x4", "x": 3.2, "y": 11.0, "angle": 0, "des_dy": 5.4, "pin_nets": {"1": "VBUS", "2": "SPI_CLK", "3": "SPI_MOSI", "4": "GND"}},
    ]
    c1_tracks = [
        {"net": "VBUS", "layer_id": 1, "x1": 3.2, "y1": 7.19, "x2": 8.4, "y2": 11.75, "w": 0.35},
        {"net": "SPI_CLK", "layer_id": 1, "x1": 11.6, "y1": 11.25, "x2": 19.65, "y2": 11.0, "w": 0.20},
        {"net": "SPI_MOSI", "layer_id": 1, "x1": 11.6, "y1": 10.75, "x2": 19.65, "y2": 10.5, "w": 0.20},
        {"net": "V3V3", "layer_id": 1, "x1": 10.0, "y1": 12.6, "x2": 14.75, "y2": 16.5, "w": 0.25},
        {"net": "V3V3", "layer_id": 1, "x1": 14.75, "y1": 16.5, "x2": 19.65, "y2": 11.5, "w": 0.25},
    ]
    c1_vias = [
        {"net": "GND", "x": 10.0, "y": 11.0, "od": 0.50, "hd": 0.25},  # EPAD thermal via (allowed!)
        {"net": "GND", "x": 21.0, "y": 11.0, "od": 0.50, "hd": 0.25},  # EPAD thermal via (allowed!)
        {"net": "GND", "x": 12.0, "y": 5.0, "od": 0.55, "hd": 0.25},
    ]
    c1_pours = [
        {"name": "BOT_GND_MAIN", "net": "GND", "layer_id": 2, "boundary": _rect_pts(15.0, 11.0, 29.0, 21.0), "islands": [_rect_pts(15.0, 11.0, 29.0, 21.0)]}
    ]
    # Simulate what happens when GUI ghost-writes back solid 100% paste onto U1.EP in exported Gerber GTP!
    ghost_resurrected_u1_epad = [_rect_pts(10.0, 11.0, 1.60, 1.60)]
    created["case1"] = _emit_project(
        base_dir / "case1_ghost_writeback_and_wrong_layer",
        "case1_ghost_writeback_and_wrong_layer",
        width_mm=30.0,
        height_mm=22.0,
        pcb_footprints=c1_pcb_fps,
        sch_footprints=c1_sch_fps,
        components=c1_comps,
        tracks=c1_tracks,
        vias=c1_vias,
        pours=c1_pours,
        extra_polys=[],
        extra_texts=[{"x": 5.0, "y": 19.6, "text": "CASE1: GHOST WRITEBACK + L9 GTA TRAP", "size_mm": 1.0}],
        gerber_gtp_override=ghost_resurrected_u1_epad,
        duplicate_drill=True,
    )

    # =========================================================================
    # CASE 2: High-Density Visual Inspection (3 GND islands + thin neck +
    #         same-net via-in-pad + silk-on-pad + FPC stiffener straddle)
    # =========================================================================
    fp_c2_u1 = "fp_qfn16_silkbug_c2"
    fp_c2_0603 = "fp_0603_c2"
    fp_c2_hdr = "fp_hdr4_c2"

    c2_fps = [
        _build_qfn_footprint(fp_c2_u1, "QFN16_SILKBUG", pins_per_side=4, body_mm=3.0, epad_mm=1.60, epad_paste_mode="quad_l7", silk_on_pad_bug=True),
        _build_0603_footprint(fp_c2_0603, "R0603"),
        _build_header_footprint(fp_c2_hdr, "HDR_1x4"),
    ]
    c2_comps = [
        {"designator": "U1", "device": "MCU_QFN16", "fp_uuid": fp_c2_u1, "fp_name": "QFN16_SILKBUG", "x": 12.0, "y": 13.0, "angle": 0, "des_dy": 2.4,
         "pin_nets": {"1": "VBUS", "2": "SPI_CLK", "3": "SPI_MOSI", "4": "GND", "8": "V3V3", "12": "SPI_CLK", "EP": "GND"}},
        # R1.1 is at (18.25, 19.0) -> we plant a SAME-NET VBUS via directly inside R1.1!
        {"designator": "R1", "device": "4.7k_0603", "fp_uuid": fp_c2_0603, "fp_name": "R0603", "x": 19.0, "y": 19.0, "angle": 0, "des_dy": 1.2, "pin_nets": {"1": "VBUS", "2": "SPI_CLK"}},
        # C1 has its silkscreen Designator text sitting directly on top of pad 2!
        {"designator": "C1", "device": "10uF_0603", "fp_uuid": fp_c2_0603, "fp_name": "R0603", "x": 19.0, "y": 7.0, "angle": 0, "des_x": 19.35, "des_y": 6.75, "pin_nets": {"1": "VBUS", "2": "GND"}},
        # C3 STRADDLES the FPC stiffener hard edge at x=26.0 mm!
        {"designator": "C3", "device": "1uF_0603", "fp_uuid": fp_c2_0603, "fp_name": "R0603", "x": 26.0, "y": 13.0, "angle": 0, "des_dy": 1.2, "pin_nets": {"1": "SPI_CLK", "2": "GND"}},
        # R2 is only ~0.35mm from the stiffener edge at x=26.0 (inside 0.8mm danger band!)
        {"designator": "R2", "device": "22R_0603", "fp_uuid": fp_c2_0603, "fp_name": "R0603", "x": 24.5, "y": 19.0, "angle": 0, "des_dy": 1.2, "pin_nets": {"1": "SPI_MOSI", "2": "SPI_MOSI_OUT"}},
        {"designator": "C4", "device": "100nF_0603", "fp_uuid": fp_c2_0603, "fp_name": "R0603", "x": 34.0, "y": 13.0, "angle": 0, "des_dy": 1.2, "pin_nets": {"1": "V3V3", "2": "GND"}},
        # Bottom-side resistor R3 (layer_id=2) to demonstrate --flip bottom-side mirrored inspection!
        {"designator": "R3", "device": "1k_0603_BOT", "fp_uuid": fp_c2_0603, "fp_name": "R0603", "layer_id": 2, "x": 12.0, "y": 6.5, "angle": 90, "des_dy": 1.3, "pin_nets": {"1": "SPI_MOSI", "2": "GND"}},
        {"designator": "J1", "device": "FPC_HDR_4P", "fp_uuid": fp_c2_hdr, "fp_name": "HDR_1x4", "x": 4.0, "y": 13.0, "angle": 0, "des_dy": 5.4, "pin_nets": {"1": "VBUS", "2": "SPI_CLK", "3": "SPI_MOSI", "4": "GND"}},
    ]
    c2_tracks = [
        {"net": "VBUS", "layer_id": 1, "x1": 4.0, "y1": 9.19, "x2": 10.4, "y2": 13.75, "w": 0.40},
        {"net": "VBUS", "layer_id": 1, "x1": 10.4, "y1": 13.75, "x2": 18.25, "y2": 19.0, "w": 0.35},
        {"net": "VBUS", "layer_id": 1, "x1": 18.25, "y1": 19.0, "x2": 18.25, "y2": 7.0, "w": 0.35},
        {"net": "SPI_CLK", "layer_id": 1, "x1": 4.0, "y1": 11.73, "x2": 10.4, "y2": 13.25, "w": 0.20},
        {"net": "SPI_CLK", "layer_id": 1, "x1": 13.6, "y1": 13.25, "x2": 19.75, "y2": 19.0, "w": 0.20},
        {"net": "SPI_CLK", "layer_id": 1, "x1": 19.75, "y1": 19.0, "x2": 25.25, "y2": 13.0, "w": 0.20},
        {"net": "SPI_MOSI", "layer_id": 1, "x1": 4.0, "y1": 14.27, "x2": 10.4, "y2": 12.75, "w": 0.20},
        {"net": "SPI_MOSI", "layer_id": 2, "x1": 16.0, "y1": 23.0, "x2": 23.75, "y2": 19.0, "w": 0.22},
        {"net": "V3V3", "layer_id": 1, "x1": 12.0, "y1": 11.4, "x2": 33.25, "y2": 13.0, "w": 0.30},
    ]
    c2_vias = [
        {"net": "GND", "x": 12.0, "y": 13.0, "od": 0.50, "hd": 0.25},  # EPAD thermal via
        {"net": "VBUS", "x": 18.25, "y": 19.0, "od": 0.50, "hd": 0.25},  # BUG: SAME-NET VIA-IN-PAD on R1.1!
        {"net": "GND", "x": 18.8, "y": 4.5, "od": 0.55, "hd": 0.25},
        {"net": "GND", "x": 35.5, "y": 13.0, "od": 0.55, "hd": 0.25},
    ]
    # Bottom GND fragmented into 3 disconnected islands + hair-thin 0.18mm pseudo-neck in Island #1!
    island1_dumbell_with_thin_neck = [
        (1.0, 1.0), (14.5, 1.0), (14.5, 12.91), (15.8, 12.91), (15.8, 1.0), (20.0, 1.0),
        (20.0, 25.0), (15.8, 25.0), (15.8, 13.09), (14.5, 13.09), (14.5, 25.0), (1.0, 25.0), (1.0, 1.0),
    ]
    island2_mid = _rect_pts(25.0, 13.0, 7.2, 23.0)
    island3_right = _rect_pts(34.5, 13.0, 8.5, 23.0)
    c2_pours = [
        {
            "name": "BOT_GND_FRAGMENTED",
            "net": "GND",
            "layer_id": 2,
            "boundary": _rect_pts(20.0, 13.0, 38.5, 24.5),
            "islands": [island1_dumbell_with_thin_neck, island2_mid, island3_right],
        }
    ]
    # FPC Stiffener on left stiffened zone [0.8 .. 26.0] x [0.8 .. 25.2] (C3 straddles x=26.0!)
    stiffener_ring = [(0.8, 0.8), (26.0, 0.8), (26.0, 25.2), (0.8, 25.2), (0.8, 0.8)]
    created["case2"] = _emit_project(
        base_dir / "case2_high_density_visual_inspection",
        "case2_high_density_visual_inspection",
        width_mm=40.0,
        height_mm=26.0,
        pcb_footprints=c2_fps,
        sch_footprints=c2_fps,
        components=c2_comps,
        tracks=c2_tracks,
        vias=c2_vias,
        pours=c2_pours,
        extra_polys=[{"layer_id": 14, "width_mm": 0.20, "pts": stiffener_ring}],
        extra_texts=[{"x": 2.0, "y": 23.8, "text": "FPC STIFFENER ZONE (0.15mm PI)", "size_mm": 0.9}],
    )

    # =========================================================================
    # CASE 3: Positive control for the jlc-fpc profile
    # =========================================================================
    fp_c3_u1 = "fp_qfn16_clean_c3"
    fp_c3_0603 = "fp_0603_clean_c3"
    fp_c3_hdr = "fp_hdr4_clean_c3"

    c3_fps = [
        _build_qfn_footprint(fp_c3_u1, "QFN16_CLEAN_QUAD_GTP", pins_per_side=4, body_mm=3.0, epad_mm=1.60, epad_paste_mode="quad_l7", silk_on_pad_bug=False),
        _build_0603_footprint(fp_c3_0603, "R0603_CLEAN"),
        _build_header_footprint(fp_c3_hdr, "HDR_1x4_CLEAN"),
    ]
    c3_comps = [
        {"designator": "U1", "device": "SENSOR_MCU_QFN16", "fp_uuid": fp_c3_u1, "fp_name": "QFN16_CLEAN_QUAD_GTP", "x": 14.0, "y": 11.0, "angle": 0, "des_dy": 2.6,
         "pin_nets": {"1": "VBUS", "2": "SPI_CLK", "3": "SPI_MOSI", "4": "GND", "9": "V3V3", "16": "GND", "EP": "GND"}},
        {"designator": "C1", "device": "100nF_0603", "fp_uuid": fp_c3_0603, "fp_name": "R0603_CLEAN", "x": 14.0, "y": 5.2, "angle": 0, "des_dy": 1.4, "pin_nets": {"1": "VBUS", "2": "GND"}},
        {"designator": "R1", "device": "10k_0603", "fp_uuid": fp_c3_0603, "fp_name": "R0603_CLEAN", "x": 22.0, "y": 15.0, "angle": 0, "des_dy": 1.4, "pin_nets": {"1": "V3V3", "2": "SPI_CLK"}},
        {"designator": "C2", "device": "1uF_0603", "fp_uuid": fp_c3_0603, "fp_name": "R0603_CLEAN", "x": 22.0, "y": 7.0, "angle": 0, "des_dy": 1.4, "pin_nets": {"1": "V3V3", "2": "GND"}},
        {"designator": "J1", "device": "HDR_1x4", "fp_uuid": fp_c3_hdr, "fp_name": "HDR_1x4_CLEAN", "x": 4.2, "y": 11.0, "angle": 0, "des_dy": 5.8, "pin_nets": {"1": "VBUS", "2": "SPI_CLK", "3": "SPI_MOSI", "4": "GND"}},
    ]
    c3_tracks = []

    def route(net: str, layer: int, width: float, *points: Tuple[float, float]) -> None:
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            c3_tracks.append({"net": net, "layer_id": layer, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": width})

    # J1 and U1 have opposite pin orders. Escape J1 on both layers, keeping
    # the bottom plane clear of the three non-ground through holes and fanout.
    route("VBUS", 1, 0.25, (4.2, 7.19), (6.19, 5.2), (13.25, 5.2))
    route("VBUS", 2, 0.25, (4.2, 7.19), (2.8, 7.19), (2, 7.99), (2, 12.75), (2.8, 13.55), (7.2, 13.55))
    route("VBUS", 1, 0.25, (7.2, 13.55), (9.4, 13.55), (11.2, 11.75), (12.4, 11.75))
    route("SPI_CLK", 1, 0.15, (4.2, 9.73), (5.25, 9.73), (6.77, 11.25), (12.4, 11.25))
    route("SPI_CLK", 1, 0.15, (4.2, 9.73), (2.8, 9.73), (2, 10.53), (2, 16), (3, 17), (20.75, 17), (22.75, 15))
    route("SPI_MOSI", 2, 0.15, (4.2, 12.27), (5.58, 12.27), (7.3, 10.55))
    route("SPI_MOSI", 1, 0.15, (7.3, 10.55), (7.5, 10.75), (12.4, 10.75))
    route("V3V3", 1, 0.25, (15.6, 10.25), (21.25, 10.25))
    route("V3V3", 1, 0.25, (21.25, 15), (21.25, 10.25), (21.25, 7))
    route("GND", 1, 0.25, (4.2, 14.81), (10.5, 14.81))
    route("GND", 1, 0.25, (14.75, 5.2), (16.5, 5.2))
    route("GND", 1, 0.25, (22.75, 7), (24.5, 7))
    route("GND", 1, 0.25, (10.7, 9.65), (11.3, 10.25), (12.4, 10.25), (13.25, 10.25), (14, 11))
    route("GND", 1, 0.25, (13.25, 12.6), (13.25, 11.75), (14, 11))
    c3_vias = [
        {"net": "VBUS", "x": 7.2, "y": 13.55, "od": 0.55, "hd": 0.25},
        {"net": "SPI_MOSI", "x": 7.3, "y": 10.55, "od": 0.55, "hd": 0.25},
        {"net": "GND", "x": 10.7, "y": 9.65, "od": 0.55, "hd": 0.25},
        {"net": "GND", "x": 16.5, "y": 5.2, "od": 0.55, "hd": 0.25},
        {"net": "GND", "x": 24.5, "y": 7.0, "od": 0.55, "hd": 0.25},
        {"net": "GND", "x": 10.5, "y": 14.81, "od": 0.55, "hd": 0.25},
    ]
    c3_plane = [(8, 0.75), (31.25, 0.75), (31.25, 21.25), (0.75, 21.25), (0.75, 14.1), (8, 14.1)]
    c3_pours = [
        {"name": "BOT_GND_UNIFIED", "net": "GND", "layer_id": 2, "boundary": c3_plane, "islands": [c3_plane]}
    ]
    # Clean stiffener covering [0.5 .. 31.5] x [0.5 .. 21.5] -> all components setback >= 2.0 mm!
    c3_stiff = [(0.5, 0.5), (31.5, 0.5), (31.5, 21.5), (0.5, 21.5), (0.5, 0.5)]
    created["case3"] = _emit_project(
        base_dir / "case3_clean_production_ready",
        "case3_clean_production_ready",
        width_mm=32.0,
        height_mm=22.0,
        pcb_footprints=c3_fps,
        sch_footprints=c3_fps,
        components=c3_comps,
        tracks=c3_tracks,
        vias=c3_vias,
        pours=c3_pours,
        extra_polys=[{"layer_id": 14, "width_mm": 0.20, "pts": c3_stiff}],
        extra_texts=[{"x": 10.0, "y": 19.6, "text": "CASE3: FPC CHECK", "size_mm": 0.9}],
    )

    # =========================================================================
    # CASE 4: Read-Only 2D Physics Comparison — Static `before` vs `redesigned`
    #         (Narrow Neck + Single Overloaded Via + Split GND vs Clean Bus +
    #          3-Via Cluster + Continuous GND Bridge; 100% read-only, no autofix)
    # =========================================================================
    fp_c4_u1 = "fp_qfn16_phys_c4"
    fp_c4_0603 = "fp_0603_phys_c4"
    fp_c4_hdr = "fp_hdr4_phys_c4"

    c4_fps = [
        _build_qfn_footprint(fp_c4_u1, "QFN16_PWR_LOAD", pins_per_side=4, body_mm=3.0, epad_mm=1.60, epad_paste_mode="quad_l7", silk_on_pad_bug=False),
        _build_0603_footprint(fp_c4_0603, "C0603_DECAP"),
        _build_header_footprint(fp_c4_hdr, "HDR_PWR_IN"),
    ]
    c4_comps = [
        {"designator": "J1", "device": "PWR_IN_HDR4", "fp_uuid": fp_c4_hdr, "fp_name": "HDR_PWR_IN", "x": 4.5, "y": 14.0, "angle": 0, "des_dy": 5.8,
         "pin_nets": {"1": "GND", "2": "CLK_100M", "3": "VBUS", "4": "VBUS"}},
        {"designator": "U1", "device": "SOC_LOAD_QFN16", "fp_uuid": fp_c4_u1, "fp_name": "QFN16_PWR_LOAD", "x": 38.0, "y": 14.0, "angle": 0, "des_dy": 2.6,
         "pin_nets": {"1": "VBUS", "2": "VBUS", "3": "CLK_100M", "4": "GND", "9": "GND", "16": "VBUS", "EP": "GND"}},
        {"designator": "C1", "device": "100nF_NEAR", "fp_uuid": fp_c4_0603, "fp_name": "C0603_DECAP", "x": 38.0, "y": 9.2, "angle": 0, "des_dy": 1.3,
         "pin_nets": {"1": "VBUS", "2": "GND"}},
        {"designator": "C2", "device": "10uF_FAR", "fp_uuid": fp_c4_0603, "fp_name": "C0603_DECAP", "x": 11.5, "y": 23.0, "angle": 0, "des_dy": 1.3,
         "pin_nets": {"1": "VBUS", "2": "GND"}},
    ]
    # --- 4A: BEFORE (narrow 0.25/0.30mm neck, single 0.20mm vias, split GND slot) ---
    c4_before_tracks = [
        {"net": "VBUS", "layer_id": 1, "x1": 4.5, "y1": 15.27, "x2": 14.0, "y2": 19.5, "w": 1.80},
        {"net": "VBUS", "layer_id": 1, "x1": 4.5, "y1": 17.81, "x2": 14.0, "y2": 19.5, "w": 1.80},
        {"net": "VBUS", "layer_id": 1, "x1": 14.0, "y1": 19.5, "x2": 22.0, "y2": 19.5, "w": 0.25},
        {"net": "VBUS", "layer_id": 2, "x1": 22.0, "y1": 19.5, "x2": 30.0, "y2": 19.5, "w": 0.30},
        {"net": "VBUS", "layer_id": 1, "x1": 30.0, "y1": 19.5, "x2": 36.4, "y2": 14.75, "w": 1.40},
        {"net": "VBUS", "layer_id": 1, "x1": 36.4, "y1": 14.75, "x2": 36.4, "y2": 14.25, "w": 0.60},
        {"net": "VBUS", "layer_id": 1, "x1": 36.4, "y1": 14.25, "x2": 37.25, "y2": 9.2, "w": 0.50},
        {"net": "VBUS", "layer_id": 1, "x1": 10.75, "y1": 23.0, "x2": 14.0, "y2": 19.5, "w": 0.50},
        {"net": "CLK_100M", "layer_id": 1, "x1": 4.5, "y1": 12.73, "x2": 12.0, "y2": 9.0, "w": 0.20},
        {"net": "CLK_100M", "layer_id": 1, "x1": 12.0, "y1": 9.0, "x2": 32.0, "y2": 9.0, "w": 0.20},
        {"net": "CLK_100M", "layer_id": 1, "x1": 32.0, "y1": 9.0, "x2": 36.4, "y2": 13.75, "w": 0.20},
    ]
    c4_before_vias = [
        {"net": "VBUS", "x": 22.0, "y": 19.5, "od": 0.50, "hd": 0.20},
        {"net": "VBUS", "x": 30.0, "y": 19.5, "od": 0.50, "hd": 0.20},
        {"net": "GND", "x": 38.0, "y": 14.0, "od": 0.50, "hd": 0.25},
        {"net": "GND", "x": 39.8, "y": 9.2, "od": 0.55, "hd": 0.25},
        {"net": "GND", "x": 12.8, "y": 23.0, "od": 0.55, "hd": 0.25},
    ]
    gnd_u_shape = [
        (1.0, 1.0), (20.8, 1.0), (20.8, 22.2), (25.2, 22.2), (25.2, 1.0), (45.0, 1.0),
        (45.0, 27.0), (1.0, 27.0), (1.0, 1.0),
    ]
    c4_before_pours = [
        {"name": "BOT_GND_WITH_SPLIT_SLOT", "net": "GND", "layer_id": 2, "boundary": _rect_pts(23.0, 14.0, 44.0, 26.0), "islands": [gnd_u_shape]}
    ]
    c4_root = base_dir / "case4_physics_ir_thermal_return_path"
    created["case4_before"] = _emit_project(
        c4_root / "before",
        "case4_before",
        width_mm=46.0,
        height_mm=28.0,
        pcb_footprints=c4_fps,
        sch_footprints=c4_fps,
        components=c4_comps,
        tracks=c4_before_tracks,
        vias=c4_before_vias,
        pours=c4_before_pours,
        extra_polys=[],
        extra_texts=[{"x": 14.0, "y": 25.0, "text": "CASE4 BEFORE: NARROW NECK + SPLIT GND", "size_mm": 0.9}],
    )

    # --- 4B: REDESIGNED (1.4mm bus + 3-via clusters + continuous GND plane) ---
    c4_red_tracks = [
        {"net": "VBUS", "layer_id": 1, "x1": 4.5, "y1": 15.27, "x2": 14.0, "y2": 19.5, "w": 1.80},
        {"net": "VBUS", "layer_id": 1, "x1": 4.5, "y1": 17.81, "x2": 14.0, "y2": 19.5, "w": 1.80},
        {"net": "VBUS", "layer_id": 1, "x1": 14.0, "y1": 19.5, "x2": 22.0, "y2": 19.5, "w": 1.40},
        {"net": "VBUS", "layer_id": 1, "x1": 22.0, "y1": 18.6, "x2": 22.0, "y2": 20.4, "w": 0.90},
        {"net": "VBUS", "layer_id": 2, "x1": 22.0, "y1": 18.6, "x2": 22.0, "y2": 20.4, "w": 0.90},
        {"net": "VBUS", "layer_id": 2, "x1": 22.0, "y1": 19.5, "x2": 30.0, "y2": 19.5, "w": 1.40},
        {"net": "VBUS", "layer_id": 1, "x1": 30.0, "y1": 18.6, "x2": 30.0, "y2": 20.4, "w": 0.90},
        {"net": "VBUS", "layer_id": 2, "x1": 30.0, "y1": 18.6, "x2": 30.0, "y2": 20.4, "w": 0.90},
        {"net": "VBUS", "layer_id": 1, "x1": 30.0, "y1": 19.5, "x2": 36.4, "y2": 14.75, "w": 1.80},
        {"net": "VBUS", "layer_id": 1, "x1": 36.4, "y1": 14.75, "x2": 36.4, "y2": 14.25, "w": 0.80},
        {"net": "VBUS", "layer_id": 1, "x1": 36.4, "y1": 14.25, "x2": 37.25, "y2": 9.2, "w": 0.60},
        {"net": "VBUS", "layer_id": 1, "x1": 10.75, "y1": 23.0, "x2": 14.0, "y2": 19.5, "w": 0.50},
        {"net": "CLK_100M", "layer_id": 1, "x1": 4.5, "y1": 12.73, "x2": 12.0, "y2": 9.0, "w": 0.20},
        {"net": "CLK_100M", "layer_id": 1, "x1": 12.0, "y1": 9.0, "x2": 32.0, "y2": 9.0, "w": 0.20},
        {"net": "CLK_100M", "layer_id": 1, "x1": 32.0, "y1": 9.0, "x2": 36.4, "y2": 13.75, "w": 0.20},
    ]
    c4_red_vias = [
        {"net": "VBUS", "x": 22.0, "y": 19.5, "od": 0.60, "hd": 0.30},
        {"net": "VBUS", "x": 22.0, "y": 20.35, "od": 0.60, "hd": 0.30},
        {"net": "VBUS", "x": 22.0, "y": 18.65, "od": 0.60, "hd": 0.30},
        {"net": "VBUS", "x": 30.0, "y": 19.5, "od": 0.60, "hd": 0.30},
        {"net": "VBUS", "x": 30.0, "y": 20.35, "od": 0.60, "hd": 0.30},
        {"net": "VBUS", "x": 30.0, "y": 18.65, "od": 0.60, "hd": 0.30},
        {"net": "GND", "x": 38.0, "y": 14.0, "od": 0.50, "hd": 0.25},
        {"net": "GND", "x": 39.8, "y": 9.2, "od": 0.55, "hd": 0.25},
        {"net": "GND", "x": 12.8, "y": 23.0, "od": 0.55, "hd": 0.25},
    ]
    c4_red_pours = [
        {"name": "BOT_GND_CONTINUOUS", "net": "GND", "layer_id": 2, "boundary": _rect_pts(23.0, 14.0, 44.0, 26.0), "islands": [_rect_pts(23.0, 14.0, 44.0, 26.0)]}
    ]
    created["case4_redesigned"] = _emit_project(
        c4_root / "redesigned",
        "case4_redesigned",
        width_mm=46.0,
        height_mm=28.0,
        pcb_footprints=c4_fps,
        sch_footprints=c4_fps,
        components=c4_comps,
        tracks=c4_red_tracks,
        vias=c4_red_vias,
        pours=c4_red_pours,
        extra_polys=[],
        extra_texts=[{"x": 14.0, "y": 25.0, "text": "CASE4 REDESIGNED: 1.4mm BUS + 3-VIA + CONTINUOUS GND", "size_mm": 0.9}],
    )

    return created


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    res = generate_all(here)
    for k, p in res.items():
        print(f"Generated {k}: {p}")
