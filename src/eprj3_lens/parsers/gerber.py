"""RS-274X Gerber parser normalized to millimeters (mm).

Supports:
- Units: %MOMM*% (1.0), %MOIN*% (25.4), plus legacy G70/G71
- Format specification: %FSLA...*%, %FSTA...*%, incremental mode (I)
- Aperture macros (%AM<name>*...*%) with safe recursive-descent arithmetic
  expression evaluation (no eval()), local variables ($n=expr), and primitives
  1 (circle), 2/20 (vector line), 4 (outline polygon), 5 (regular polygon),
  7 (thermal), 21 (center-line rectangle), 22 (lower-left rectangle)
- Standard apertures: C (circle), R (rectangle), O (obround), P (regular polygon),
  with optional hole diameters, plus macro aperture instantiations (%ADD...%)
- Graphics state: %LPD*%, %LPC*%, %LM...%, %LR...%, %LS...%, G01/G02/G03,
  G74/G75 single/multi-quadrant arcs, G36/G37 contour regions (including D02
  sub-contours), D01/D02/D03, D10+/G54D10+, G04 comments, M02 EOF, X2 attributes
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from ..models import BBox, GerberLayer, GerberPrimitive, Point2D

INCH_TO_MM: float = 25.4
_ARC_STEP_DEG: float = 5.0
_OBROUND_ARC_SEGS: int = 16


# ---------------------------------------------------------------------------
# Layer role inference
# ---------------------------------------------------------------------------

_EXT_TO_ROLE: Dict[str, str] = {
    ".gtl": "GTL",
    ".gbl": "GBL",
    ".gto": "GTO",
    ".gbo": "GBO",
    ".gts": "GTS",
    ".gbs": "GBS",
    ".gtp": "GTP",
    ".gbp": "GBP",
    ".gko": "GKO",
    ".gm1": "GKO",
    ".gme": "GME",
    ".gdl": "GDL",
    ".gta": "GTA",
    ".gba": "GBA",
    ".g1": "G1",
    ".g2": "G2",
    ".g3": "G3",
    ".g4": "G4",
}

_STEM_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:^|[._\-])(gtl|f[._\-]?cu|top[._\-]?layer|top[._\-]?copper)(?:$|[._\-])", re.I), "GTL"),
    (re.compile(r"(?:^|[._\-])(gbl|b[._\-]?cu|bot(?:tom)?[._\-]?layer|bot(?:tom)?[._\-]?copper)(?:$|[._\-])", re.I), "GBL"),
    (re.compile(r"(?:^|[._\-])(gto|f[._\-]?silks?|top[._\-]?silk(?:screen)?)(?:$|[._\-])", re.I), "GTO"),
    (re.compile(r"(?:^|[._\-])(gbo|b[._\-]?silks?|bot(?:tom)?[._\-]?silk(?:screen)?)(?:$|[._\-])", re.I), "GBO"),
    (re.compile(r"(?:^|[._\-])(gts|f[._\-]?mask|top[._\-]?solder(?:mask)?|top[._\-]?mask)(?:$|[._\-])", re.I), "GTS"),
    (re.compile(r"(?:^|[._\-])(gbs|b[._\-]?mask|bot(?:tom)?[._\-]?solder(?:mask)?|bot(?:tom)?[._\-]?mask)(?:$|[._\-])", re.I), "GBS"),
    (re.compile(r"(?:^|[._\-])(gtp|f[._\-]?paste|top[._\-]?paste(?:mask)?)(?:$|[._\-])", re.I), "GTP"),
    (re.compile(r"(?:^|[._\-])(gbp|b[._\-]?paste|bot(?:tom)?[._\-]?paste(?:mask)?)(?:$|[._\-])", re.I), "GBP"),
    (re.compile(r"(?:^|[._\-])(gko|edge[._\-]?cuts?|board[._\-]?outline|outline|profile|keepout)(?:$|[._\-])", re.I), "GKO"),
    (re.compile(r"(?:^|[._\-])(gme|mechanical|mech)(?:$|[._\-])", re.I), "GME"),
    (re.compile(r"(?:^|[._\-])(gdl|document|doc)(?:$|[._\-])", re.I), "GDL"),
    (re.compile(r"(?:^|[._\-])(gta|f[._\-]?fab|top[._\-]?assembly)(?:$|[._\-])", re.I), "GTA"),
    (re.compile(r"(?:^|[._\-])(gba|b[._\-]?fab|bot(?:tom)?[._\-]?assembly)(?:$|[._\-])", re.I), "GBA"),
    (re.compile(r"(?:^|[._\-])(inner[._\-]?layer[._\-]?1|in1[._\-]?cu|g1)(?:$|[._\-])", re.I), "G1"),
    (re.compile(r"(?:^|[._\-])(inner[._\-]?layer[._\-]?2|in2[._\-]?cu|g2)(?:$|[._\-])", re.I), "G2"),
    (re.compile(r"(?:^|[._\-])(inner[._\-]?layer[._\-]?3|in3[._\-]?cu|g3)(?:$|[._\-])", re.I), "G3"),
    (re.compile(r"(?:^|[._\-])(inner[._\-]?layer[._\-]?4|in4[._\-]?cu|g4)(?:$|[._\-])", re.I), "G4"),
]


def infer_layer_role(filename: str) -> str:
    """Infer canonical Gerber layer role from a filename."""
    if not filename:
        return "OTHER"
    p = Path(filename)
    ext = p.suffix.lower()
    if ext in _EXT_TO_ROLE:
        return _EXT_TO_ROLE[ext]
    stem = p.stem
    for pattern, role in _STEM_PATTERNS:
        if pattern.search(stem):
            return role
    return "OTHER"


# ---------------------------------------------------------------------------
# Safe recursive-descent arithmetic expression evaluator for Aperture Macros
# ---------------------------------------------------------------------------

class _MacroExprError(ValueError):
    pass


class _MacroExprParser:
    """Recursive-descent evaluator for RS-274X aperture macro expressions.

    Grammar:
        expr    := term (('+' | '-') term)*
        term    := unary (('x' | 'X' | '/') unary)*
        unary   := ('+' | '-') unary | primary
        primary := NUMBER | '$' INTEGER | '(' expr ')'
    """

    def __init__(self, text: str, variables: Dict[int, float]) -> None:
        self._text = text
        self._n = len(text)
        self._pos = 0
        self._vars = variables

    def parse(self) -> float:
        self._skip_ws()
        if self._pos >= self._n:
            return 0.0
        val = self._parse_expr()
        self._skip_ws()
        if self._pos < self._n:
            raise _MacroExprError(
                f"Unexpected trailing character {self._text[self._pos]!r} in macro expression {self._text!r}"
            )
        return val

    def _skip_ws(self) -> None:
        while self._pos < self._n and self._text[self._pos].isspace():
            self._pos += 1

    def _peek(self) -> str:
        self._skip_ws()
        if self._pos >= self._n:
            return ""
        return self._text[self._pos]

    def _parse_expr(self) -> float:
        val = self._parse_term()
        while True:
            ch = self._peek()
            if ch == "+":
                self._pos += 1
                val += self._parse_term()
            elif ch == "-":
                self._pos += 1
                val -= self._parse_term()
            else:
                break
        return val

    def _parse_term(self) -> float:
        val = self._parse_unary()
        while True:
            ch = self._peek()
            if ch in ("x", "X", "*"):
                self._pos += 1
                val *= self._parse_unary()
            elif ch == "/":
                self._pos += 1
                denom = self._parse_unary()
                if abs(denom) < 1e-15:
                    val = 0.0
                else:
                    val /= denom
            else:
                break
        return val

    def _parse_unary(self) -> float:
        ch = self._peek()
        if ch == "+":
            self._pos += 1
            return self._parse_unary()
        if ch == "-":
            self._pos += 1
            return -self._parse_unary()
        return self._parse_primary()

    def _parse_primary(self) -> float:
        ch = self._peek()
        if ch == "(":
            self._pos += 1
            val = self._parse_expr()
            if self._peek() != ")":
                raise _MacroExprError(f"Unclosed '(' in macro expression {self._text!r}")
            self._pos += 1
            return val
        if ch == "$":
            self._pos += 1
            start = self._pos
            while self._pos < self._n and self._text[self._pos].isdigit():
                self._pos += 1
            if self._pos == start:
                raise _MacroExprError(f"Expected variable index after '$' in {self._text!r}")
            idx = int(self._text[start:self._pos])
            return self._vars.get(idx, 0.0)
        if ch.isdigit() or ch == ".":
            start = self._pos
            has_dot = False
            while self._pos < self._n:
                c = self._text[self._pos]
                if c.isdigit():
                    self._pos += 1
                elif c == "." and not has_dot:
                    has_dot = True
                    self._pos += 1
                else:
                    break
            # Optional scientific notation (e.g., 1e-5)
            if self._pos < self._n and self._text[self._pos] in ("e", "E"):
                exp_start = self._pos
                self._pos += 1
                if self._pos < self._n and self._text[self._pos] in ("+", "-"):
                    self._pos += 1
                dig_start = self._pos
                while self._pos < self._n and self._text[self._pos].isdigit():
                    self._pos += 1
                if self._pos == dig_start:
                    self._pos = exp_start
            return float(self._text[start:self._pos])
        raise _MacroExprError(f"Unexpected token {ch!r} in macro expression {self._text!r}")


def _eval_macro_expr(expr: str, variables: Dict[int, float]) -> float:
    return _MacroExprParser(expr, variables).parse()


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def _rotate_pt(x: float, y: float, angle_deg: float) -> Point2D:
    if abs(angle_deg) < 1e-12:
        return (x, y)
    rad = math.radians(angle_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return (x * c - y * s, x * s + y * c)


def _rotate_pts(pts: Sequence[Point2D], angle_deg: float) -> List[Point2D]:
    if abs(angle_deg) < 1e-12:
        return list(pts)
    rad = math.radians(angle_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return [(x * c - y * s, x * s + y * c) for x, y in pts]


def _make_rect_poly(cx: float, cy: float, w: float, h: float) -> List[Point2D]:
    hw = w * 0.5
    hh = h * 0.5
    return [
        (cx - hw, cy - hh),
        (cx + hw, cy - hh),
        (cx + hw, cy + hh),
        (cx - hw, cy + hh),
    ]


def _make_regular_polygon(
    cx: float, cy: float, outer_diam: float, n_verts: int, rotation_deg: float = 0.0
) -> List[Point2D]:
    n = max(3, int(round(n_verts)))
    r = outer_diam * 0.5
    base = math.radians(rotation_deg)
    pts: List[Point2D] = []
    for k in range(n):
        ang = base + (2.0 * math.pi * k) / n
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _make_obround_poly(cx: float, cy: float, w: float, h: float) -> List[Point2D]:
    """Build a stadium/capsule polygon centered at (cx, cy)."""
    pts: List[Point2D] = []
    segs = _OBROUND_ARC_SEGS
    if w >= h:
        r = h * 0.5
        dx = (w - h) * 0.5
        # Right semicircle: -90 deg to +90 deg
        for i in range(segs + 1):
            ang = -math.pi * 0.5 + (math.pi * i) / segs
            pts.append((cx + dx + r * math.cos(ang), cy + r * math.sin(ang)))
        # Left semicircle: +90 deg to +270 deg
        for i in range(segs + 1):
            ang = math.pi * 0.5 + (math.pi * i) / segs
            pts.append((cx - dx + r * math.cos(ang), cy + r * math.sin(ang)))
    else:
        r = w * 0.5
        dy = (h - w) * 0.5
        # Top semicircle: 0 to 180 deg
        for i in range(segs + 1):
            ang = (math.pi * i) / segs
            pts.append((cx + r * math.cos(ang), cy + dy + r * math.sin(ang)))
        # Bottom semicircle: 180 to 360 deg
        for i in range(segs + 1):
            ang = math.pi + (math.pi * i) / segs
            pts.append((cx + r * math.cos(ang), cy - dy + r * math.sin(ang)))
    return pts


def _make_vector_line_poly(
    x1: float, y1: float, x2: float, y2: float, width: float
) -> List[Point2D]:
    """RS-274X Primitive 20 vector line with flat/rectangular end caps."""
    dx = x2 - x1
    dy = y2 - y1
    length = math.hypot(dx, dy)
    hw = width * 0.5
    if length < 1e-12:
        return _make_rect_poly(x1, y1, width, width)
    nx = (-dy / length) * hw
    ny = (dx / length) * hw
    return [
        (x1 + nx, y1 + ny),
        (x2 + nx, y2 + ny),
        (x2 - nx, y2 - ny),
        (x1 - nx, y1 - ny),
    ]


def _convex_hull(points: Sequence[Point2D]) -> List[Point2D]:
    """Monotone-chain 2D convex hull for sweeping a rectangular aperture."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return list(pts)

    def cross(o: Point2D, a: Point2D, b: Point2D) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: List[Point2D] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0.0:
            lower.pop()
        lower.append(p)
    upper: List[Point2D] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0.0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _dedup_consecutive(pts: Sequence[Point2D], tol: float = 1e-9) -> List[Point2D]:
    out: List[Point2D] = []
    for p in pts:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > tol:
            out.append(p)
    if len(out) > 1 and math.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) <= tol:
        out.pop()
    return out


def _tessellate_arc(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    i_off: float,
    j_off: float,
    clockwise: bool,
    multi_quadrant: bool,
) -> Tuple[List[Point2D], float, float, float]:
    """Compute arc center, radius, and tessellated polyline from (x1, y1) to (x2, y2).

    Returns (points, cx, cy, radius).
    """
    same_pt = math.hypot(x2 - x1, y2 - y1) <= 1e-9

    if multi_quadrant:
        cx = x1 + i_off
        cy = y1 + j_off
        r = math.hypot(x1 - cx, y1 - cy)
        if r <= 1e-12:
            return ([(x1, y1), (x2, y2)], cx, cy, 0.0)
        start_ang = math.atan2(y1 - cy, x1 - cx)
        if same_pt:
            delta = -2.0 * math.pi if clockwise else 2.0 * math.pi
        else:
            end_ang = math.atan2(y2 - cy, x2 - cx)
            if clockwise:
                cw_span = (start_ang - end_ang) % (2.0 * math.pi)
                if cw_span <= 1e-9:
                    cw_span = 2.0 * math.pi
                delta = -cw_span
            else:
                ccw_span = (end_ang - start_ang) % (2.0 * math.pi)
                if ccw_span <= 1e-9:
                    ccw_span = 2.0 * math.pi
                delta = ccw_span
    else:
        # Single-quadrant mode (G74): I and J are unsigned magnitudes.
        if same_pt:
            cx = x1 + abs(i_off)
            cy = y1 + abs(j_off)
            return ([(x1, y1)], cx, cy, math.hypot(i_off, j_off))
        ai = abs(i_off)
        aj = abs(j_off)
        candidates = [
            (x1 + ai, y1 + aj),
            (x1 + ai, y1 - aj),
            (x1 - ai, y1 + aj),
            (x1 - ai, y1 - aj),
        ]
        best = None
        best_err = float("inf")
        for cand_cx, cand_cy in candidates:
            r1 = math.hypot(x1 - cand_cx, y1 - cand_cy)
            r2 = math.hypot(x2 - cand_cx, y2 - cand_cy)
            if r1 <= 1e-12:
                continue
            sa = math.atan2(y1 - cand_cy, x1 - cand_cx)
            ea = math.atan2(y2 - cand_cy, x2 - cand_cx)
            if clockwise:
                span = (sa - ea) % (2.0 * math.pi)
                cand_delta = -span
            else:
                span = (ea - sa) % (2.0 * math.pi)
                cand_delta = span
            if span <= math.pi * 0.5 + 1e-3:
                err = abs(r1 - r2)
                if err < best_err:
                    best_err = err
                    best = (cand_cx, cand_cy, r1, sa, cand_delta)
        if best is None:
            # Fallback to signed offset
            cx = x1 + i_off
            cy = y1 + j_off
            r = math.hypot(x1 - cx, y1 - cy)
            start_ang = math.atan2(y1 - cy, x1 - cx)
            end_ang = math.atan2(y2 - cy, x2 - cx)
            if clockwise:
                delta = -((start_ang - end_ang) % (2.0 * math.pi))
            else:
                delta = (end_ang - start_ang) % (2.0 * math.pi)
        else:
            cx, cy, r, start_ang, delta = best

    if r <= 1e-12 or abs(delta) <= 1e-12:
        return ([(x1, y1), (x2, y2)], cx, cy, r)

    step_rad = math.radians(_ARC_STEP_DEG)
    n_steps = max(2, int(math.ceil(abs(delta) / step_rad)))
    pts: List[Point2D] = [(x1, y1)]
    for k in range(1, n_steps):
        ang = start_ang + delta * (k / n_steps)
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    pts.append((x2, y2))
    return (pts, cx, cy, r)


# ---------------------------------------------------------------------------
# Aperture Macro & Aperture Definitions
# ---------------------------------------------------------------------------

@dataclass
class _MacroDef:
    name: str
    blocks: List[str] = field(default_factory=list)


@dataclass
class _LocalPrimitive:
    """Aperture-local primitive in mm, before translation/transform to flash center."""
    kind: str  # "circle" or "polygon"
    exposure: bool  # True=expose (1), False=clear (0)
    points: List[Point2D] = field(default_factory=list)
    cx: float = 0.0
    cy: float = 0.0
    radius: float = 0.0
    width: float = 0.0


@dataclass
class _ApertureDef:
    dcode: int
    kind: str  # "C", "R", "O", "P", "MACRO"
    params: List[float] = field(default_factory=list)  # in mm for standard, file units for MACRO
    macro_name: str = ""
    local_prims: List[_LocalPrimitive] = field(default_factory=list)
    stroke_width: float = 0.0  # mm, for D01 draws
    rect_size: Optional[Tuple[float, float]] = None  # (w, h) mm if standard R


def _instantiate_macro(
    macro: _MacroDef,
    raw_params: Sequence[float],
    unit_scale: float,
) -> List[_LocalPrimitive]:
    """Evaluate a macro definition with given file-unit parameters and return mm primitives."""
    variables: Dict[int, float] = {i + 1: v for i, v in enumerate(raw_params)}
    prims: List[_LocalPrimitive] = []
    s = unit_scale

    for raw_block in macro.blocks:
        blk = raw_block.strip()
        if not blk:
            continue
        # Macro comment: starts with '0' followed by space or end
        if blk == "0" or (blk[0] == "0" and (len(blk) == 1 or blk[1].isspace() or blk[1] == ",")):
            continue
        # Variable assignment: $n=expr
        if blk.startswith("$"):
            m_var = re.match(r"^\$(\d+)\s*=\s*(.+)$", blk)
            if m_var:
                var_idx = int(m_var.group(1))
                variables[var_idx] = _eval_macro_expr(m_var.group(2), variables)
            continue

        parts = [p.strip() for p in blk.split(",") if p.strip() != ""]
        if not parts:
            continue
        try:
            code = int(round(_eval_macro_expr(parts[0], variables)))
        except (ValueError, _MacroExprError):
            continue

        vals = [_eval_macro_expr(p, variables) for p in parts[1:]]

        if code == 1:
            # Circle: exposure, diameter, cx, cy [, rotation]
            if len(vals) < 4:
                continue
            exposure = int(round(vals[0])) != 0
            diam = abs(vals[1]) * s
            cx, cy = vals[2] * s, vals[3] * s
            rot = vals[4] if len(vals) >= 5 else 0.0
            rcx, rcy = _rotate_pt(cx, cy, rot)
            prims.append(
                _LocalPrimitive(
                    kind="circle",
                    exposure=exposure,
                    cx=rcx,
                    cy=rcy,
                    radius=diam * 0.5,
                    width=diam,
                )
            )
        elif code in (2, 20):
            # Vector line: exposure, width, x1, y1, x2, y2, rotation
            if len(vals) < 6:
                continue
            exposure = int(round(vals[0])) != 0
            w = abs(vals[1]) * s
            x1, y1 = vals[2] * s, vals[3] * s
            x2, y2 = vals[4] * s, vals[5] * s
            rot = vals[6] if len(vals) >= 7 else 0.0
            poly = _make_vector_line_poly(x1, y1, x2, y2, w)
            poly = _rotate_pts(poly, rot)
            prims.append(_LocalPrimitive(kind="polygon", exposure=exposure, points=poly))
        elif code == 4:
            # Outline polygon: exposure, n_verts, x0, y0, ..., xn, yn, rotation
            if len(vals) < 6:
                continue
            exposure = int(round(vals[0])) != 0
            n_verts = int(round(vals[1]))
            rest = vals[2:]
            # Spec has n_verts + 1 coordinate pairs (closing point) + 1 rotation
            if len(rest) >= 2 * (n_verts + 1) + 1:
                coord_count = 2 * (n_verts + 1)
                rot = rest[coord_count]
            elif len(rest) == 2 * (n_verts + 1):
                coord_count = 2 * (n_verts + 1)
                rot = 0.0
            elif len(rest) >= 2 * n_verts + 1:
                coord_count = 2 * n_verts
                rot = rest[coord_count]
            else:
                coord_count = (len(rest) // 2) * 2
                rot = 0.0
            pts: List[Point2D] = []
            for idx in range(0, coord_count, 2):
                pts.append((rest[idx] * s, rest[idx + 1] * s))
            pts = _dedup_consecutive(pts)
            if len(pts) >= 3:
                pts = _rotate_pts(pts, rot)
                prims.append(_LocalPrimitive(kind="polygon", exposure=exposure, points=pts))
        elif code == 5:
            # Regular polygon: exposure, n_verts, cx, cy, outer_diam, rotation
            if len(vals) < 5:
                continue
            exposure = int(round(vals[0])) != 0
            n_verts = int(round(vals[1]))
            cx, cy = vals[2] * s, vals[3] * s
            outer_d = abs(vals[4]) * s
            rot = vals[5] if len(vals) >= 6 else 0.0
            # Build at (cx, cy) with 0 deg then rotate around origin (0, 0) per RS-274X
            pts = _make_regular_polygon(cx, cy, outer_d, n_verts, 0.0)
            pts = _rotate_pts(pts, rot)
            prims.append(_LocalPrimitive(kind="polygon", exposure=exposure, points=pts))
        elif code == 21:
            # Center line rectangle: exposure, width, height, cx, cy, rotation
            if len(vals) < 5:
                continue
            exposure = int(round(vals[0])) != 0
            w = abs(vals[1]) * s
            h = abs(vals[2]) * s
            cx, cy = vals[3] * s, vals[4] * s
            rot = vals[5] if len(vals) >= 6 else 0.0
            pts = _make_rect_poly(cx, cy, w, h)
            pts = _rotate_pts(pts, rot)
            prims.append(_LocalPrimitive(kind="polygon", exposure=exposure, points=pts))
        elif code == 22:
            # Lower-left line rectangle: exposure, width, height, llx, lly, rotation
            if len(vals) < 5:
                continue
            exposure = int(round(vals[0])) != 0
            w = abs(vals[1]) * s
            h = abs(vals[2]) * s
            llx, lly = vals[3] * s, vals[4] * s
            rot = vals[5] if len(vals) >= 6 else 0.0
            pts = [
                (llx, lly),
                (llx + w, lly),
                (llx + w, lly + h),
                (llx, lly + h),
            ]
            pts = _rotate_pts(pts, rot)
            prims.append(_LocalPrimitive(kind="polygon", exposure=exposure, points=pts))
        elif code == 7:
            # Thermal: cx, cy, outer_d, inner_d, gap, rotation (exposure always dark)
            if len(vals) < 5:
                continue
            cx, cy = vals[0] * s, vals[1] * s
            outer_d = abs(vals[2]) * s
            inner_d = abs(vals[3]) * s
            gap = abs(vals[4]) * s
            rot = vals[5] if len(vals) >= 6 else 0.0
            rcx, rcy = _rotate_pt(cx, cy, rot)
            prims.append(
                _LocalPrimitive(
                    kind="circle",
                    exposure=True,
                    cx=rcx,
                    cy=rcy,
                    radius=outer_d * 0.5,
                    width=outer_d,
                )
            )
            if inner_d > 1e-9:
                prims.append(
                    _LocalPrimitive(
                        kind="circle",
                        exposure=False,
                        cx=rcx,
                        cy=rcy,
                        radius=inner_d * 0.5,
                        width=inner_d,
                    )
                )
            if gap > 1e-9 and outer_d > 1e-9:
                # Two orthogonal clear bars
                bar1 = _rotate_pts(_make_rect_poly(cx, cy, outer_d * 1.1, gap), rot)
                bar2 = _rotate_pts(_make_rect_poly(cx, cy, gap, outer_d * 1.1), rot)
                prims.append(_LocalPrimitive(kind="polygon", exposure=False, points=bar1))
                prims.append(_LocalPrimitive(kind="polygon", exposure=False, points=bar2))

    return prims


def _build_standard_aperture(
    dcode: int,
    ap_type: str,
    raw_params: Sequence[float],
    unit_scale: float,
) -> _ApertureDef:
    s = unit_scale
    prims: List[_LocalPrimitive] = []
    stroke_w = 0.0
    rect_size: Optional[Tuple[float, float]] = None

    if ap_type == "C":
        diam = abs(raw_params[0]) * s if raw_params else 0.0
        hole = abs(raw_params[1]) * s if len(raw_params) >= 2 else 0.0
        stroke_w = diam
        prims.append(
            _LocalPrimitive(kind="circle", exposure=True, cx=0.0, cy=0.0, radius=diam * 0.5, width=diam)
        )
        if hole > 1e-9:
            prims.append(
                _LocalPrimitive(kind="circle", exposure=False, cx=0.0, cy=0.0, radius=hole * 0.5, width=hole)
            )
    elif ap_type == "R":
        w = abs(raw_params[0]) * s if len(raw_params) >= 1 else 0.0
        h = abs(raw_params[1]) * s if len(raw_params) >= 2 else w
        hole = abs(raw_params[2]) * s if len(raw_params) >= 3 else 0.0
        stroke_w = max(w, h)
        rect_size = (w, h)
        prims.append(_LocalPrimitive(kind="polygon", exposure=True, points=_make_rect_poly(0.0, 0.0, w, h)))
        if hole > 1e-9:
            prims.append(
                _LocalPrimitive(kind="circle", exposure=False, cx=0.0, cy=0.0, radius=hole * 0.5, width=hole)
            )
    elif ap_type == "O":
        w = abs(raw_params[0]) * s if len(raw_params) >= 1 else 0.0
        h = abs(raw_params[1]) * s if len(raw_params) >= 2 else w
        hole = abs(raw_params[2]) * s if len(raw_params) >= 3 else 0.0
        stroke_w = min(w, h)
        if abs(w - h) <= 1e-9:
            prims.append(
                _LocalPrimitive(kind="circle", exposure=True, cx=0.0, cy=0.0, radius=w * 0.5, width=w)
            )
        else:
            prims.append(_LocalPrimitive(kind="polygon", exposure=True, points=_make_obround_poly(0.0, 0.0, w, h)))
        if hole > 1e-9:
            prims.append(
                _LocalPrimitive(kind="circle", exposure=False, cx=0.0, cy=0.0, radius=hole * 0.5, width=hole)
            )
    elif ap_type == "P":
        outer_d = abs(raw_params[0]) * s if len(raw_params) >= 1 else 0.0
        n_verts = int(round(raw_params[1])) if len(raw_params) >= 2 else 4
        rot = raw_params[2] if len(raw_params) >= 3 else 0.0
        hole = abs(raw_params[3]) * s if len(raw_params) >= 4 else 0.0
        stroke_w = outer_d
        prims.append(
            _LocalPrimitive(
                kind="polygon",
                exposure=True,
                points=_make_regular_polygon(0.0, 0.0, outer_d, n_verts, rot),
            )
        )
        if hole > 1e-9:
            prims.append(
                _LocalPrimitive(kind="circle", exposure=False, cx=0.0, cy=0.0, radius=hole * 0.5, width=hole)
            )

    return _ApertureDef(
        dcode=dcode,
        kind=ap_type,
        params=[p * s for p in raw_params],
        local_prims=prims,
        stroke_width=stroke_w,
        rect_size=rect_size,
    )


def _estimate_macro_stroke_width(prims: Sequence[_LocalPrimitive]) -> float:
    best = 0.0
    for lp in prims:
        if not lp.exposure:
            continue
        if lp.kind == "circle":
            best = max(best, lp.width)
        elif lp.points:
            xs = [p[0] for p in lp.points]
            ys = [p[1] for p in lp.points]
            best = max(best, max(xs) - min(xs), max(ys) - min(ys))
    return best


# ---------------------------------------------------------------------------
# Lexer & Parser
# ---------------------------------------------------------------------------

def _tokenize_gerber(text: str) -> List[Tuple[str, str]]:
    """Split RS-274X text into ('EXT', payload) and ('CMD', block) tokens."""
    tokens: List[Tuple[str, str]] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "%":
            end = text.find("%", i + 1)
            if end == -1:
                tokens.append(("EXT", text[i + 1 :]))
                break
            tokens.append(("EXT", text[i + 1 : end]))
            i = end + 1
        else:
            end = text.find("*", i)
            if end == -1:
                rem = text[i:].strip()
                if rem:
                    tokens.append(("CMD", rem))
                break
            blk = text[i:end].strip()
            if blk:
                tokens.append(("CMD", blk))
            i = end + 1
    return tokens


_RE_FS = re.compile(r"^FS([LT])([AI]).*?X(\d)(\d)Y(\d)(\d)", re.IGNORECASE)
_RE_ADD = re.compile(r"^ADD(\d+)([A-Za-z_.$][A-Za-z0-9_.$-]*)(?:,(.+))?$")
_RE_WORD = re.compile(r"([GDMXYIJ])([+-]?[0-9.]+)")


def _parse_coord(
    raw: str,
    int_digits: int,
    dec_digits: int,
    zero_omission: str,
    unit_scale: float,
) -> float:
    """Convert an RS-274X coordinate integer token to mm."""
    if "." in raw:
        return float(raw) * unit_scale
    sign = 1.0
    digits = raw
    if digits.startswith("-"):
        sign = -1.0
        digits = digits[1:]
    elif digits.startswith("+"):
        digits = digits[1:]
    if not digits:
        return 0.0
    if zero_omission == "T":
        total = int_digits + dec_digits
        if len(digits) < total:
            digits = digits.ljust(total, "0")
    val = int(digits) / (10 ** dec_digits)
    return sign * val * unit_scale


def _apply_aperture_transform(
    x: float,
    y: float,
    mirror: str,
    rotation_deg: float,
    scale: float,
) -> Point2D:
    if scale != 1.0:
        x *= scale
        y *= scale
    if mirror in ("X", "XY"):
        x = -x
    if mirror in ("Y", "XY"):
        y = -y
    if abs(rotation_deg) > 1e-12:
        x, y = _rotate_pt(x, y, rotation_deg)
    return (x, y)


def _compute_bbox(primitives: Sequence[GerberPrimitive]) -> BBox:
    min_x = float("inf")
    min_y = float("inf")
    max_x = float("-inf")
    max_y = float("-inf")
    found = False

    for prim in primitives:
        if prim.kind == "circle":
            r = prim.radius
            min_x = min(min_x, prim.cx - r)
            max_x = max(max_x, prim.cx + r)
            min_y = min(min_y, prim.cy - r)
            max_y = max(max_y, prim.cy + r)
            found = True
        elif prim.points:
            pad = prim.width * 0.5 if prim.kind in ("line", "arc") else 0.0
            for px, py in prim.points:
                min_x = min(min_x, px - pad)
                max_x = max(max_x, px + pad)
                min_y = min(min_y, py - pad)
                max_y = max(max_y, py + pad)
            found = True

    if not found:
        return (0.0, 0.0, 0.0, 0.0)
    return (min_x, min_y, max_x, max_y)


def parse_gerber_text(text: str, filename: str = "") -> GerberLayer:
    """Parse RS-274X Gerber text into a GerberLayer normalized to mm."""
    # Format state
    zero_omission = "L"  # 'L' = omit leading zeros (standard), 'T' = omit trailing
    coord_mode = "A"     # 'A' = absolute, 'I' = incremental
    x_int, x_dec = 4, 5
    y_int, y_dec = 4, 5
    unit_scale = 1.0     # 1.0 = MM, 25.4 = IN

    # Definitions
    macros: Dict[str, _MacroDef] = {}
    macro_order: List[str] = []
    apertures: Dict[int, _ApertureDef] = {}

    # Graphics state
    polarity = True          # True = LPD (dark), False = LPC (clear)
    mirror = "N"             # N, X, Y, XY (Gerber X2 %LM...%)
    ap_rotation = 0.0        # degrees (Gerber X2 %LR...%)
    ap_scale = 1.0           # scale factor (Gerber X2 %LS...%)
    interp = "G01"           # G01, G02, G03
    multi_quadrant = True    # G75 (True) vs G74 (False)
    in_region = False
    region_pts: List[Point2D] = []

    cur_x = 0.0
    cur_y = 0.0
    cur_ap: Optional[_ApertureDef] = None
    last_d_op: Optional[int] = None

    primitives: List[GerberPrimitive] = []

    def _flush_region_contour() -> None:
        nonlocal region_pts
        cleaned = _dedup_consecutive(region_pts)
        if len(cleaned) >= 3:
            primitives.append(
                GerberPrimitive(kind="polygon", polarity=polarity, points=cleaned)
            )
        region_pts = []

    def _emit_flash(x: float, y: float) -> None:
        if cur_ap is None:
            return
        for lp in cur_ap.local_prims:
            # Per RS-274X: exposure=0 erases within dark aperture; in LPC it does not paint dark
            if not polarity and not lp.exposure:
                continue
            eff_pol = polarity if lp.exposure else False
            if lp.kind == "circle":
                lx, ly = _apply_aperture_transform(lp.cx, lp.cy, mirror, ap_rotation, ap_scale)
                r = lp.radius * ap_scale
                primitives.append(
                    GerberPrimitive(
                        kind="circle",
                        polarity=eff_pol,
                        cx=x + lx,
                        cy=y + ly,
                        radius=r,
                        width=r * 2.0,
                    )
                )
            elif lp.kind == "polygon" and lp.points:
                pts = []
                for px, py in lp.points:
                    tx, ty = _apply_aperture_transform(px, py, mirror, ap_rotation, ap_scale)
                    pts.append((x + tx, y + ty))
                primitives.append(
                    GerberPrimitive(kind="polygon", polarity=eff_pol, points=pts)
                )

    def _emit_draw(x1: float, y1: float, x2: float, y2: float, i_val: float, j_val: float) -> None:
        if in_region:
            if not region_pts:
                region_pts.append((x1, y1))
            if interp == "G01":
                region_pts.append((x2, y2))
            else:
                arc_pts, _, _, _ = _tessellate_arc(
                    x1, y1, x2, y2, i_val, j_val,
                    clockwise=(interp == "G02"),
                    multi_quadrant=multi_quadrant,
                )
                region_pts.extend(arc_pts[1:])
            return

        w = (cur_ap.stroke_width * ap_scale) if cur_ap is not None else 0.0

        if interp == "G01":
            if cur_ap is not None and cur_ap.rect_size is not None:
                rw, rh = cur_ap.rect_size[0] * ap_scale, cur_ap.rect_size[1] * ap_scale
                if math.hypot(x2 - x1, y2 - y1) <= 1e-9:
                    poly = _make_rect_poly(x1, y1, rw, rh)
                else:
                    c1 = _make_rect_poly(x1, y1, rw, rh)
                    c2 = _make_rect_poly(x2, y2, rw, rh)
                    poly = _convex_hull(c1 + c2)
                primitives.append(
                    GerberPrimitive(kind="polygon", polarity=polarity, points=poly)
                )
            else:
                primitives.append(
                    GerberPrimitive(
                        kind="line",
                        polarity=polarity,
                        points=[(x1, y1), (x2, y2)],
                        width=w,
                    )
                )
        else:
            arc_pts, cx, cy, r = _tessellate_arc(
                x1, y1, x2, y2, i_val, j_val,
                clockwise=(interp == "G02"),
                multi_quadrant=multi_quadrant,
            )
            primitives.append(
                GerberPrimitive(
                    kind="arc",
                    polarity=polarity,
                    points=arc_pts,
                    width=w,
                    cx=cx,
                    cy=cy,
                    radius=r,
                )
            )

    def _handle_ext(payload: str) -> None:
        nonlocal zero_omission, coord_mode, x_int, x_dec, y_int, y_dec, unit_scale
        nonlocal polarity, mirror, ap_rotation, ap_scale

        stripped = payload.strip()
        if not stripped:
            return

        # Aperture Macro (%AM<name>*<blocks>*%)
        if stripped.startswith("AM"):
            parts = [p.strip() for p in stripped.split("*") if p.strip() != ""]
            if not parts:
                return
            macro_name = parts[0][2:].strip()
            macro_blocks = parts[1:]
            if macro_name:
                if macro_name not in macros:
                    macro_order.append(macro_name)
                macros[macro_name] = _MacroDef(name=macro_name, blocks=macro_blocks)
            return

        # Standard extended commands (may be multiple *-terminated blocks)
        for sub in stripped.split("*"):
            cmd = sub.strip()
            if not cmd:
                continue
            if cmd.startswith("MO"):
                unit_tok = cmd[2:4].upper()
                if unit_tok == "MM":
                    unit_scale = 1.0
                elif unit_tok == "IN":
                    unit_scale = INCH_TO_MM
            elif cmd.startswith("FS"):
                m = _RE_FS.match(cmd)
                if m:
                    zero_omission = m.group(1).upper()
                    coord_mode = m.group(2).upper()
                    x_int, x_dec = int(m.group(3)), int(m.group(4))
                    y_int, y_dec = int(m.group(5)), int(m.group(6))
            elif cmd.startswith("ADD"):
                m = _RE_ADD.match(cmd)
                if m:
                    dcode = int(m.group(1))
                    ap_name = m.group(2)
                    params_str = m.group(3)
                    raw_params: List[float] = []
                    if params_str:
                        for tok in re.split(r"[Xx]", params_str):
                            tok = tok.strip()
                            if tok:
                                try:
                                    raw_params.append(float(tok))
                                except ValueError:
                                    pass
                    if ap_name in ("C", "R", "O", "P") and ap_name not in macros:
                        apertures[dcode] = _build_standard_aperture(
                            dcode, ap_name, raw_params, unit_scale
                        )
                    elif ap_name in macros:
                        local_prims = _instantiate_macro(
                            macros[ap_name], raw_params, unit_scale
                        )
                        apertures[dcode] = _ApertureDef(
                            dcode=dcode,
                            kind="MACRO",
                            params=raw_params,
                            macro_name=ap_name,
                            local_prims=local_prims,
                            stroke_width=_estimate_macro_stroke_width(local_prims),
                        )
                    else:
                        # Unknown macro fallback
                        apertures[dcode] = _ApertureDef(
                            dcode=dcode,
                            kind="MACRO",
                            params=raw_params,
                            macro_name=ap_name,
                        )
            elif cmd.startswith("LP"):
                pol_ch = cmd[2:3].upper()
                if pol_ch == "D":
                    polarity = True
                elif pol_ch == "C":
                    polarity = False
            elif cmd.startswith("LM"):
                mirror = cmd[2:].upper() or "N"
            elif cmd.startswith("LR"):
                try:
                    ap_rotation = float(cmd[2:])
                except ValueError:
                    pass
            elif cmd.startswith("LS"):
                try:
                    ap_scale = float(cmd[2:])
                except ValueError:
                    pass
            # Ignore X2 attributes (TF, TA, TO, TD) and other directives cleanly

    for tok_type, payload in _tokenize_gerber(text):
        if tok_type == "EXT":
            _handle_ext(payload)
            continue

        # Standard command block (terminated by '*')
        blk = payload.strip()
        if not blk:
            continue
        # Comment G04 (must check before scanning words!)
        if blk.startswith("G04") or blk.startswith("G4 ") or blk == "G4":
            continue

        words = _RE_WORD.findall(blk)
        if not words:
            continue

        eof_reached = False
        new_x: Optional[float] = None
        new_y: Optional[float] = None
        i_val = 0.0
        j_val = 0.0
        has_coord = False
        d_op: Optional[int] = None
        end_region_after = False

        for letter, val_str in words:
            if letter == "M":
                try:
                    m_code = int(val_str)
                except ValueError:
                    continue
                if m_code in (0, 2):
                    eof_reached = True
            elif letter == "G":
                try:
                    g_code = int(val_str)
                except ValueError:
                    continue
                if g_code == 1:
                    interp = "G01"
                elif g_code == 2:
                    interp = "G02"
                elif g_code == 3:
                    interp = "G03"
                elif g_code == 36:
                    if in_region:
                        _flush_region_contour()
                    in_region = True
                    region_pts = []
                elif g_code == 37:
                    end_region_after = True
                elif g_code == 70:
                    unit_scale = INCH_TO_MM
                elif g_code == 71:
                    unit_scale = 1.0
                elif g_code == 74:
                    multi_quadrant = False
                elif g_code == 75:
                    multi_quadrant = True
                elif g_code == 90:
                    coord_mode = "A"
                elif g_code == 91:
                    coord_mode = "I"
                # G54/G55 (select aperture) handled via D10+ in same block
            elif letter == "X":
                v = _parse_coord(val_str, x_int, x_dec, zero_omission, unit_scale)
                new_x = (cur_x + v) if coord_mode == "I" else v
                has_coord = True
            elif letter == "Y":
                v = _parse_coord(val_str, y_int, y_dec, zero_omission, unit_scale)
                new_y = (cur_y + v) if coord_mode == "I" else v
                has_coord = True
            elif letter == "I":
                i_val = _parse_coord(val_str, x_int, x_dec, zero_omission, unit_scale)
                has_coord = True
            elif letter == "J":
                j_val = _parse_coord(val_str, y_int, y_dec, zero_omission, unit_scale)
                has_coord = True
            elif letter == "D":
                try:
                    d_code = int(val_str)
                except ValueError:
                    continue
                if d_code in (1, 2, 3):
                    d_op = d_code
                    last_d_op = d_code
                elif d_code >= 10:
                    cur_ap = apertures.get(d_code)

        if d_op is None and has_coord and last_d_op in (1, 2, 3):
            d_op = last_d_op

        if d_op is not None:
            tx = new_x if new_x is not None else cur_x
            ty = new_y if new_y is not None else cur_y
            if d_op == 1:
                _emit_draw(cur_x, cur_y, tx, ty, i_val, j_val)
            elif d_op == 2:
                if in_region:
                    _flush_region_contour()
                    region_pts = [(tx, ty)]
            elif d_op == 3:
                if not in_region:
                    _emit_flash(tx, ty)
            cur_x, cur_y = tx, ty

        if end_region_after:
            if in_region:
                _flush_region_contour()
                in_region = False

        if eof_reached:
            if in_region:
                _flush_region_contour()
                in_region = False
            break

    if in_region:
        _flush_region_contour()

    return GerberLayer(
        filename=filename,
        layer_role=infer_layer_role(filename),
        units="MM",
        primitives=primitives,
        bbox=_compute_bbox(primitives),
        aperture_count=len(apertures),
        macro_names=macro_order,
    )


def parse_gerber_file(path: str | Path) -> GerberLayer:
    """Read and parse an RS-274X Gerber file from disk."""
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    return parse_gerber_text(text, filename=p.name)
