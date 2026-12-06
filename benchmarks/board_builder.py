"""Reusable EasyEDA Pro (.eprj3/.epcb2/.esch2) + RS-274X Gerber/Excellon/BOM/CPL builder
for the eprj3-lens-bench v1.0 open-source holdout benchmark suite.

Every generated .epcb2 and .esch2 conforms strictly to EasyEDA Pro v4 record-stream
schema and passes `lceda-pro format validate` with 0 errors and 0 warnings.
"""

from __future__ import annotations

import csv
import io
import json
import math
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

MM_TO_MIL = 1.0 / 0.0254
MM_TO_10MIL = 1.0 / 0.254


def _rec(head: Dict[str, Any], body: Dict[str, Any]) -> str:
    return (
        f"{json.dumps(head, separators=(',', ':'), ensure_ascii=False)}"
        f"||{json.dumps(body, separators=(',', ':'), ensure_ascii=False)}|"
    )


def _std_layers(start_ticket: int = 2, four_layer: bool = False) -> Tuple[List[str], int]:
    defs: List[Tuple[int, str, str, str]] = [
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
    if four_layer:
        defs.extend(
            [
                (15, "INNER", "Inner1 (GND)", "#00aa55"),
                (16, "INNER", "Inner2 (PWR)", "#cc8800"),
            ]
        )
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


def _poly_path_mil(pts_mm: Sequence[Tuple[float, float]], scale: float = MM_TO_MIL) -> List[Any]:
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


def _pad_record(
    ticket: int,
    pid: str,
    num: str,
    cx: float,
    cy: float,
    w: float,
    h: float,
    *,
    layer_id: int = 1,
    hole_mm: float = 0.0,
    shape: str = "RECT",
    solder_exp: Optional[float] = 0.0508,
    bot_solder_exp: Optional[float] = None,
    paste_exp: Optional[float] = 0.0,
    bot_paste_exp: Optional[float] = None,
) -> str:
    return _rec(
        {"type": "PAD", "ticket": ticket, "id": pid},
        {
            "groupId": 0,
            "netName": "",
            "layerId": layer_id,
            "num": num,
            "centerX": round(cx * MM_TO_MIL, 3),
            "centerY": round(cy * MM_TO_MIL, 3),
            "padAngle": 0,
            "hole": {
                "holeType": "ROUND",
                "width": round(hole_mm * MM_TO_MIL, 3) if hole_mm > 0 else 0,
                "height": round(hole_mm * MM_TO_MIL, 3) if hole_mm > 0 else 0,
            },
            "defaultPad": {
                "padType": shape,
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
            "topSolderExpansion": None if solder_exp is None else round(solder_exp * MM_TO_MIL, 3),
            "bottomSolderExpansion": None if bot_solder_exp is None else round(bot_solder_exp * MM_TO_MIL, 3),
            "topPasteExpansion": None if paste_exp is None else round(paste_exp * MM_TO_MIL, 3),
            "bottomPasteExpansion": None if bot_paste_exp is None else round(bot_paste_exp * MM_TO_MIL, 3),
            "locked": False,
            "zIndex": ticket,
            "connectMode": None,
            "spokeSpace": None,
            "spokeWidth": None,
            "spokeAngle": None,
            "padLen": 0,
        },
    )


def build_qfn_footprint(
    uuid: str,
    title: str,
    *,
    pins_per_side: int = 4,
    pitch_mm: float = 0.50,
    body_mm: float = 3.0,
    epad_mm: float = 1.60,
    epad_paste_mode: str = "quad_l7",  # "quad_l7" | "solid_auto" | "wrong_l9"
    silk_on_pad_bug: bool = False,
    inherit_solder_rule: bool = False,
    pin1_dot: bool = True,
) -> Tuple[List[str], Dict[str, str]]:
    """Generate a valid QFN footprint with optional Pin-1 silkscreen dot and EPAD paste modes."""
    lines: List[str] = []
    pad_ids: Dict[str, str] = {}
    t = 1
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 200, "id": "DOCHEAD"},
            {
                "docType": "FOOTPRINT",
                "client": "eprj3lens",
                "uuid": uuid,
                "updateTime": 1796512201000,
                "version": "1724175840000",
                "editVersion": "4.1.117",
                "user": {},
            },
        )
    )
    lines.append(_pcb_canvas(t))
    t += 1
    lines.append(_rec({"type": "META", "ticket": t, "id": "META"}, {"title": title, "description": title, "tags": ["QFN"], "source": ""}))
    t += 1
    layer_lines, t = _std_layers(t)
    lines.extend(layer_lines)

    half_span = (pins_per_side - 1) * pitch_mm / 2.0
    pad_len = 0.65
    pad_wid = 0.28
    pad_ring_r = body_mm / 2.0 + 0.10
    solder_exp = None if inherit_solder_rule else 0.0508
    pin_idx = 1

    def add_p(num: str, cx: float, cy: float, w: float, h: float, paste_exp: float = 0.0, s_exp: Optional[float] = solder_exp) -> None:
        nonlocal t
        pid = f"e{t}"
        pad_ids[num] = pid
        lines.append(_pad_record(t, pid, num, cx, cy, w, h, solder_exp=s_exp, paste_exp=paste_exp))
        t += 1

    # Left side (top to bottom) -> Pin 1 is top-left (-pad_ring_r, +half_span)
    for i in range(pins_per_side):
        add_p(str(pin_idx), -pad_ring_r, half_span - i * pitch_mm, pad_len, pad_wid)
        pin_idx += 1
    for i in range(pins_per_side):
        add_p(str(pin_idx), -half_span + i * pitch_mm, -pad_ring_r, pad_wid, pad_len)
        pin_idx += 1
    for i in range(pins_per_side):
        add_p(str(pin_idx), pad_ring_r, -half_span + i * pitch_mm, pad_len, pad_wid)
        pin_idx += 1
    for i in range(pins_per_side):
        add_p(str(pin_idx), half_span - i * pitch_mm, pad_ring_r, pad_wid, pad_len)
        pin_idx += 1

    ep_paste_exp = 0.0 if epad_paste_mode == "solid_auto" else -25.4
    add_p("EP", 0.0, 0.0, epad_mm, epad_mm, paste_exp=ep_paste_exp, s_exp=0.0508)

    if epad_paste_mode in ("quad_l7", "wrong_l9"):
        target_lid = 7 if epad_paste_mode == "quad_l7" else 9
        q_size = epad_mm * 0.36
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

    c_out = body_mm / 2.0 + 0.62
    if silk_on_pad_bug:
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
        if pin1_dot:
            # Prominent Pin-1 silkscreen diamond/dot well outside top-left corner (-c_out-0.35, +c_out+0.35)
            dx = -c_out - 0.28
            dy = c_out + 0.28
            r = 0.22
            dot_pts = [(dx - r, dy), (dx, dy + r), (dx + r, dy), (dx, dy - r), (dx - r, dy)]
            lines.append(
                _rec(
                    {"type": "POLY", "ticket": t, "id": f"e{t}"},
                    {
                        "groupId": 0,
                        "netName": "",
                        "layerId": 3,
                        "width": round(0.20 * MM_TO_MIL, 3),
                        "path": _poly_path_mil(dot_pts),
                        "locked": False,
                        "zIndex": t,
                        "polyType": "NORMAL",
                    },
                )
            )
            t += 1

    return lines, pad_ids


def build_smd_2pin_footprint(
    uuid: str,
    title: str = "R0402",
    *,
    pad_pitch_x: float = 1.0,
    pad_w: float = 0.55,
    pad_h: float = 0.60,
    silk_bar_y: float = 0.56,
) -> Tuple[List[str], Dict[str, str]]:
    """Generate a clean 0402/0603/inductor 2-pad SMD footprint."""
    lines: List[str] = []
    pad_ids: Dict[str, str] = {}
    t = 1
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 100, "id": "DOCHEAD"},
            {
                "docType": "FOOTPRINT",
                "client": "eprj3lens",
                "uuid": uuid,
                "updateTime": 1796512201000,
                "version": "1724175840000",
                "editVersion": "4.1.117",
                "user": {},
            },
        )
    )
    lines.append(_pcb_canvas(t))
    t += 1
    lines.append(_rec({"type": "META", "ticket": t, "id": "META"}, {"title": title, "description": title, "tags": ["SMD"], "source": ""}))
    t += 1
    layer_lines, t = _std_layers(t)
    lines.extend(layer_lines)

    for num, cx in (("1", -pad_pitch_x / 2.0), ("2", pad_pitch_x / 2.0)):
        pid = f"e{t}"
        pad_ids[num] = pid
        lines.append(_pad_record(t, pid, num, cx, 0.0, pad_w, pad_h))
        t += 1

    bar_half = min(0.25, pad_pitch_x * 0.25)
    for sy in (-silk_bar_y, silk_bar_y):
        lines.append(
            _rec(
                {"type": "POLY", "ticket": t, "id": f"e{t}"},
                {
                    "groupId": 0,
                    "netName": "",
                    "layerId": 3,
                    "width": round(0.12 * MM_TO_MIL, 3),
                    "path": _poly_path_mil([(-bar_half, sy), (bar_half, sy)]),
                    "locked": False,
                    "zIndex": t,
                    "polyType": "NORMAL",
                },
            )
        )
        t += 1
    return lines, pad_ids


def build_smd_connector_footprint(
    uuid: str,
    title: str = "CONN_SMD_10P",
    *,
    pins: int = 10,
    pitch_mm: float = 0.50,
    pad_w: float = 0.30,
    pad_h: float = 1.00,
) -> Tuple[List[str], Dict[str, str]]:
    """Generate a single-row fine-pitch SMD connector (FPC / USB-C style) with Pin-1 mark."""
    lines: List[str] = []
    pad_ids: Dict[str, str] = {}
    t = 1
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 120, "id": "DOCHEAD"},
            {
                "docType": "FOOTPRINT",
                "client": "eprj3lens",
                "uuid": uuid,
                "updateTime": 1796512201000,
                "version": "1724175840000",
                "editVersion": "4.1.117",
                "user": {},
            },
        )
    )
    lines.append(_pcb_canvas(t))
    t += 1
    lines.append(_rec({"type": "META", "ticket": t, "id": "META"}, {"title": title, "description": title, "tags": ["CONN"], "source": ""}))
    t += 1
    layer_lines, t = _std_layers(t)
    lines.extend(layer_lines)

    half_span = (pins - 1) * pitch_mm / 2.0
    for i in range(pins):
        num = str(i + 1)
        pid = f"e{t}"
        pad_ids[num] = pid
        cx = -half_span + i * pitch_mm
        lines.append(_pad_record(t, pid, num, cx, 0.0, pad_w, pad_h))
        t += 1

    # Silkscreen body outline clear of pads + Pin-1 triangle at left
    y_back = -pad_h / 2.0 - 0.55
    x_left = -half_span - 0.65
    x_right = half_span + 0.65
    lines.append(
        _rec(
            {"type": "POLY", "ticket": t, "id": f"e{t}"},
            {
                "groupId": 0,
                "netName": "",
                "layerId": 3,
                "width": round(0.15 * MM_TO_MIL, 3),
                "path": _poly_path_mil([(x_left, y_back), (x_right, y_back)]),
                "locked": False,
                "zIndex": t,
                "polyType": "NORMAL",
            },
        )
    )
    t += 1
    p1x = -half_span
    p1y = pad_h / 2.0 + 0.55
    lines.append(
        _rec(
            {"type": "POLY", "ticket": t, "id": f"e{t}"},
            {
                "groupId": 0,
                "netName": "",
                "layerId": 3,
                "width": round(0.15 * MM_TO_MIL, 3),
                "path": _poly_path_mil([(p1x - 0.18, p1y + 0.20), (p1x + 0.18, p1y + 0.20), (p1x, p1y), (p1x - 0.18, p1y + 0.20)]),
                "locked": False,
                "zIndex": t,
                "polyType": "NORMAL",
            },
        )
    )
    t += 1
    return lines, pad_ids


def build_header_footprint(uuid: str, title: str = "HDR_1x4_2.54", pins: int = 4) -> Tuple[List[str], Dict[str, str]]:
    """Generate a clean 2.54 mm PTH pin header footprint."""
    lines: List[str] = []
    pad_ids: Dict[str, str] = {}
    t = 1
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 100, "id": "DOCHEAD"},
            {
                "docType": "FOOTPRINT",
                "client": "eprj3lens",
                "uuid": uuid,
                "updateTime": 1796512201000,
                "version": "1724175840000",
                "editVersion": "4.1.117",
                "user": {},
            },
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
            _pad_record(
                t,
                pid,
                num,
                0.0,
                cy,
                1.65,
                1.65,
                layer_id=12,
                hole_mm=0.90,
                shape="RECT" if i == 0 else "ELLIPSE",
                solder_exp=0.0508,
                bot_solder_exp=0.0508,
                paste_exp=-25.4,
                bot_paste_exp=-25.4,
            )
        )
        t += 1
    return lines, pad_ids


def _build_sch_page(uuid: str, title: str, sch_footprints: List[Tuple[List[str], Dict[str, str]]]) -> str:
    lines: List[str] = []
    for fp_lines, _ in sch_footprints:
        lines.extend(fp_lines)
    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 10, "id": "DOCHEAD"},
            {
                "docType": "SCH_PAGE",
                "client": "eprj3lens",
                "uuid": uuid,
                "updateTime": 1796512201000,
                "version": "1724175840000",
                "editVersion": "4.1.117",
                "user": {},
            },
        )
    )
    lines.append(_rec({"type": "CANVAS", "ticket": 1, "id": "CANVAS"}, {"originX": 0, "originY": 0, "yAxisDirection": "up"}))
    lines.append(_rec({"type": "META", "ticket": 2, "id": "META"}, {"title": title, "source": "", "schematic": f"s_{uuid}", "zIndex": 1}))
    return "\n".join(lines) + "\n"


def _gerber_coord(mm: float) -> int:
    return int(round(mm * 100000))


def _write_gerber_regions(
    layer_name: str,
    polygons_mm: List[List[Tuple[float, float]]],
    lines_mm: Optional[List[Tuple[float, float, float, float, float]]] = None,
) -> str:
    out = [
        f"G04 Layer: {layer_name}*",
        "G04 Generated by eprj3-lens-bench open-source benchmark builder*",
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
            tname = f"T{len(tools_map) + 1:02d}"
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


def rect_pts(cx: float, cy: float, w: float, h: float) -> List[Tuple[float, float]]:
    hw, hh = w / 2.0, h / 2.0
    return [(cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)]


def circle_pts(cx: float, cy: float, r: float, segs: int = 20) -> List[Tuple[float, float]]:
    return [(cx + r * math.cos(2 * math.pi * i / segs), cy + r * math.sin(2 * math.pi * i / segs)) for i in range(segs)]


def emit_benchmark_board(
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
    *,
    four_layer: bool = False,
    extra_polys: Optional[List[Dict[str, Any]]] = None,
    extra_texts: Optional[List[Dict[str, Any]]] = None,
    rule_solder_top_mm: float = 0.0508,
    rule_solder_bot_mm: float = 0.0508,
    gerber_gtp_override: Optional[List[List[Tuple[float, float]]]] = None,
    gerber_gbs_exclude_components: Optional[Sequence[str]] = None,
    extra_gerber_gto_lines: Optional[List[Tuple[float, float, float, float, float]]] = None,
    duplicate_drill: bool = False,
    cpl_overrides: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Path]:
    """Write a complete .eprj3 project + RS-274X Gerber.zip + BOM/CPL.

    Returns paths dict: epcb, esch, gerber_zip, bom, cpl, project_dir.
    """
    extra_polys = extra_polys or []
    extra_texts = extra_texts or []
    gerber_gbs_exclude_components = set(gerber_gbs_exclude_components or [])
    extra_gerber_gto_lines = extra_gerber_gto_lines or []
    cpl_overrides = cpl_overrides or {}

    proj_dir = root_dir / name
    pcb_dir = proj_dir / "pcb"
    sch_dir = proj_dir / "sch" / name
    fab_dir = root_dir / "fab"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    sch_dir.mkdir(parents=True, exist_ok=True)
    fab_dir.mkdir(parents=True, exist_ok=True)

    (proj_dir / f"{name}.eprj3").write_text(
        json.dumps({"name": name, "format": "folder", "pcb_count": 1, "boards": []}, indent=2),
        encoding="utf-8",
    )
    (proj_dir / "project2.json").write_text(
        json.dumps({"title": name, "editorVersion": "4.1.117", "description": f"eprj3-lens-bench board: {name}"}, indent=2),
        encoding="utf-8",
    )

    sch_path = sch_dir / f"{name}_Main.esch2"
    with sch_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(_build_sch_page(f"sch_{name[:14]}", f"{name}_Main", sch_footprints))

    fp_pad_map: Dict[str, Dict[str, str]] = {}
    lines: List[str] = []
    for fp_lines, pmap in pcb_footprints:
        dh_body = json.loads(fp_lines[0].split("||", 1)[1][:-1])
        fp_pad_map[dh_body["uuid"]] = pmap
        lines.extend(fp_lines)

    lines.append(
        _rec(
            {"type": "DOCHEAD", "ticket": 5000, "id": "DOCHEAD"},
            {
                "docType": "PCB",
                "client": "eprj3lens",
                "uuid": f"pcb_{name[:14]}",
                "updateTime": 1796512201000,
                "version": "1724175840000",
                "editVersion": "4.1.117",
                "user": {},
            },
        )
    )
    t = 1
    lines.append(_pcb_canvas(t))
    t += 1
    lines.append(_rec({"type": "META", "ticket": t, "id": "META"}, {"title": name, "parent": "", "source": "", "board": f"brd_{name[:10]}", "zIndex": None}))
    t += 1
    layer_lines, t = _std_layers(t, four_layer=four_layer)
    lines.extend(layer_lines)

    # RULE.SOLDER block (valid EasyEDA Pro schema)
    lines.append(
        _rec(
            {"type": "RULE", "ticket": t, "id": json.dumps(["RULE", "SOLDER", "default"], separators=(",", ":"))},
            {
                "ruleState": True,
                "ruleContext": {
                    "padTopExpan": round(rule_solder_top_mm * MM_TO_MIL, 3),
                    "padBotExpan": round(rule_solder_bot_mm * MM_TO_MIL, 3),
                    "viaTopExpan": -1000,
                    "viaBotExpan": -1000,
                },
            },
        )
    )
    t += 1

    nets = set(["GND"])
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
    for pr in pours:
        if pr.get("net"):
            nets.add(pr["net"])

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

    outline_pts = [(0.0, 0.0), (width_mm, 0.0), (width_mm, height_mm), (0.0, height_mm), (0.0, 0.0)]
    lines.append(
        _rec(
            {"type": "POLY", "ticket": t, "id": "outline_main"},
            {
                "partitionId": "",
                "groupId": 0,
                "netName": "",
                "layerId": 11,
                "width": round(0.15 * MM_TO_MIL, 3),
                "path": _poly_path_mil(outline_pts),
                "locked": False,
                "zIndex": 1,
                "polyType": "NORMAL",
            },
        )
    )
    t += 1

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

    for idx, c in enumerate(components):
        cid = f"comp_{idx:03d}"
        comp_layer = int(c.get("layer_id", 1))
        silk_layer = 4 if comp_layer == 2 else 3
        lines.append(
            _rec(
                {"type": "COMPONENT", "ticket": t, "id": cid},
                {
                    "partitionId": "",
                    "groupId": 0,
                    "layerId": comp_layer,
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
                    "layerId": silk_layer,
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
                    "layerId": silk_layer,
                    "x": round(tx_mm * MM_TO_MIL, 3),
                    "y": round(ty_mm * MM_TO_MIL, 3),
                    "key": "Designator",
                    "value": c["designator"],
                    "keyVisible": False,
                    "valueVisible": True,
                    "fontFamily": "default",
                    "fontSize": round(c.get("des_size_mm", 0.90) * MM_TO_MIL, 3),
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
        pour_fills = [
            {"strokeWidth": 0, "fill": True, "path": [_poly_path_mil(poly_pts, MM_TO_10MIL)]}
            for poly_pts in pr["islands"]
        ]
        lines.append(
            _rec(
                {"type": "POURED", "ticket": t, "id": json.dumps(["POURED", pid], separators=(",", ":"))},
                {"pourFill": pour_fills},
            )
        )
        t += 1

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
                    "fontSize": round(st.get("size_mm", 0.95) * MM_TO_MIL, 3),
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

    # Parse back with eprj3-lens to emit geometrically exact RS-274X Gerber + Excellon
    from eprj3_lens.parsers.eprj3 import parse_eprj3
    from eprj3_lens.spatial import fill_to_polygon, pad_to_polygon

    board = parse_eprj3(proj_dir)

    gtl_polys: List[List[Tuple[float, float]]] = []
    gbl_polys: List[List[Tuple[float, float]]] = []
    gts_polys: List[List[Tuple[float, float]]] = []
    gbs_polys: List[List[Tuple[float, float]]] = []
    gtp_polys: List[List[Tuple[float, float]]] = []
    gbp_polys: List[List[Tuple[float, float]]] = []
    gtl_lines: List[Tuple[float, float, float, float, float]] = []
    gbl_lines: List[Tuple[float, float, float, float, float]] = []
    gto_lines: List[Tuple[float, float, float, float, float]] = []
    gbo_lines: List[Tuple[float, float, float, float, float]] = []
    gko_lines: List[Tuple[float, float, float, float, float]] = [
        (0.0, 0.0, width_mm, 0.0, 0.15),
        (width_mm, 0.0, width_mm, height_mm, 0.15),
        (width_mm, height_mm, 0.0, height_mm, 0.15),
        (0.0, height_mm, 0.0, 0.0, 0.15),
    ]
    drill_hits: List[Tuple[float, float, float]] = []

    for pad in board.pads:
        pg = pad_to_polygon(pad, expansion_mm=0.0)
        coords = list(pg.exterior.coords)
        if pad.layer_id in (1, 12):
            gtl_polys.append(coords)
            s_exp = pad.top_solder_expansion if pad.top_solder_expansion is not None else rule_solder_top_mm
            if s_exp > -10.0:
                gts_polys.append(list(pad_to_polygon(pad, expansion_mm=max(0.0, s_exp)).exterior.coords))
            if pad.layer_id == 1 and (pad.top_paste_expansion is None or pad.top_paste_expansion > -10.0):
                gtp_polys.append(list(pad_to_polygon(pad, expansion_mm=pad.top_paste_expansion or 0.0).exterior.coords))
        if pad.layer_id in (2, 12):
            gbl_polys.append(coords)
            if pad.designator not in gerber_gbs_exclude_components:
                bs_exp = pad.bot_solder_expansion if pad.bot_solder_expansion is not None else rule_solder_bot_mm
                if bs_exp > -10.0:
                    gbs_polys.append(list(pad_to_polygon(pad, expansion_mm=max(0.0, bs_exp)).exterior.coords))
            if pad.layer_id == 2 and (pad.bot_paste_expansion is None or pad.bot_paste_expansion > -10.0):
                gbp_polys.append(list(pad_to_polygon(pad, expansion_mm=pad.bot_paste_expansion or 0.0).exterior.coords))
        if pad.hole_diameter > 0:
            drill_hits.append((pad.cx, pad.cy, pad.hole_diameter))

    for fl in board.fills:
        if fl.layer_id == 7:
            g = fill_to_polygon(fl)
            if g and not g.is_empty:
                for p in (g.geoms if hasattr(g, "geoms") else [g]):
                    gtp_polys.append(list(p.exterior.coords))
        elif fl.layer_id == 8:
            g = fill_to_polygon(fl)
            if g and not g.is_empty:
                for p in (g.geoms if hasattr(g, "geoms") else [g]):
                    gbp_polys.append(list(p.exterior.coords))

    if gerber_gtp_override is not None:
        gtp_polys = list(gerber_gtp_override)

    for tr in board.tracks:
        if tr.layer_id == 1:
            gtl_lines.append((tr.x1, tr.y1, tr.x2, tr.y2, tr.width))
        elif tr.layer_id == 2:
            gbl_lines.append((tr.x1, tr.y1, tr.x2, tr.y2, tr.width))

    for v in board.vias:
        gtl_polys.append(circle_pts(v.cx, v.cy, v.outer_diameter / 2.0))
        gbl_polys.append(circle_pts(v.cx, v.cy, v.outer_diameter / 2.0))
        drill_hits.append((v.cx, v.cy, v.hole_diameter))

    for pr in board.pours:
        for rings in pr.filled_polygons:
            if not rings:
                continue
            outer = rings[0]
            if pr.layer_id == 1:
                gtl_polys.append(outer)
            elif pr.layer_id == 2:
                gbl_polys.append(outer)

    for poly in board.polys:
        if poly.layer_id == 3 and len(poly.points) >= 2:
            for a, b in zip(poly.points[:-1], poly.points[1:]):
                gto_lines.append((a[0], a[1], b[0], b[1], max(0.12, poly.width)))
        elif poly.layer_id == 4 and len(poly.points) >= 2:
            for a, b in zip(poly.points[:-1], poly.points[1:]):
                gbo_lines.append((a[0], a[1], b[0], b[1], max(0.12, poly.width)))
    gto_lines.extend(extra_gerber_gto_lines)

    zip_path = fab_dir / f"Gerber_{name}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Gerber_TopLayer.GTL", _write_gerber_regions("TopLayer", gtl_polys, gtl_lines))
        zf.writestr("Gerber_BottomLayer.GBL", _write_gerber_regions("BottomLayer", gbl_polys, gbl_lines))
        zf.writestr("Gerber_TopSolderMaskLayer.GTS", _write_gerber_regions("TopSolderMask", gts_polys))
        zf.writestr("Gerber_BottomSolderMaskLayer.GBS", _write_gerber_regions("BottomSolderMask", gbs_polys))
        zf.writestr("Gerber_TopPasteMaskLayer.GTP", _write_gerber_regions("TopPasteMask", gtp_polys))
        if gbp_polys:
            zf.writestr("Gerber_BottomPasteMaskLayer.GBP", _write_gerber_regions("BottomPasteMask", gbp_polys))
        zf.writestr("Gerber_TopSilkscreenLayer.GTO", _write_gerber_regions("TopSilkscreen", [], gto_lines))
        if gbo_lines:
            zf.writestr("Gerber_BottomSilkscreenLayer.GBO", _write_gerber_regions("BottomSilkscreen", [], gbo_lines))
        zf.writestr("Gerber_BoardOutlineLayer.GKO", _write_gerber_regions("BoardOutline", [], gko_lines))
        zf.writestr("Drill_PTH_Through.DRL", _write_excellon_drl(drill_hits, "Primary PTH Drill"))
        if duplicate_drill:
            zf.writestr("Drill_PTH_Duplicate_Old.DRL", _write_excellon_drl(drill_hits, "Duplicate Legacy PTH Drill"))

    # BOM & CPL
    bom_buf = io.StringIO()
    bw = csv.writer(bom_buf)
    bw.writerow(["Comment", "Designator", "Footprint", "Quantity"])
    for c in components:
        bw.writerow([c["device"], c["designator"], c.get("fp_name", c["device"]), 1])
    bom_path = fab_dir / f"BOM_{name}.csv"
    bom_path.write_text(bom_buf.getvalue(), encoding="utf-8")

    cpl_buf = io.StringIO()
    cw = csv.writer(cpl_buf)
    cw.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
    for c in components:
        des = c["designator"]
        ov = cpl_overrides.get(des, {})
        cx = float(ov.get("x", c["x"]))
        cy = float(ov.get("y", c["y"]))
        rot = float(ov.get("angle", c.get("angle", 0))) % 360.0
        layer_str = "Bottom" if int(c.get("layer_id", 1)) == 2 else "Top"
        cw.writerow([des, f"{cx:.3f}mm", f"{cy:.3f}mm", layer_str, f"{rot:.1f}"])
    cpl_path = fab_dir / f"CPL_{name}.csv"
    cpl_path.write_text(cpl_buf.getvalue(), encoding="utf-8")

    return {
        "project_dir": proj_dir,
        "epcb": epcb_path,
        "esch": sch_path,
        "gerber_zip": zip_path,
        "bom": bom_path,
        "cpl": cpl_path,
    }
