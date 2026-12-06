"""Excellon drill file (.DRL / .TXT) parser normalized to millimeters (mm).

Supports:
- Header (M48 .. % or M95): METRIC / INCH, TZ / LZ, explicit format specifiers
  (e.g. METRIC,000.000, ;FILE_FORMAT=3:3), FMAT,2, ICI, ; comments, and tool
  definitions (T01C0.2000 with optional F/S/H/B tokens in any order)
- Body: M71/M72 unit switch, G90/G91 absolute/incremental mode, tool switches
  (T01 / T1 / T00), coordinate hits with explicit decimals or fixed-format
  integers (METRIC 3.3 / INCH 2.4 fallback), modal X/Y reuse, G85 routed slots
  (X1Y1G85X2Y2), and G00/M15/G01/M16 routed slots
- Plated vs non-plated detection from filename (NPTH -> plated=False)
- Duplicate / overlapping drill file detection across a Gerber package
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..models import DrillFile, DrillHit, Point2D

INCH_TO_MM: float = 25.4

_RE_FILE_FORMAT_COMMENT = re.compile(r"FILE_FORMAT\s*=\s*(\d+)\s*:\s*(\d+)", re.IGNORECASE)
_RE_KI_FORMAT_COMMENT = re.compile(r"FORMAT\s*=\s*\{\s*(\d+)\s*:\s*(\d+)", re.IGNORECASE)
_RE_ZERO_FMT = re.compile(r"(0+)\.(0+)")
_RE_TOOL_DEF = re.compile(r"^T(\d+)(?:[^;]*?)C([+-]?(?:\d+\.?\d*|\.\d+))", re.IGNORECASE)
_RE_TOOL_SEL = re.compile(r"^T(\d+)\s*$", re.IGNORECASE)
_RE_TOOL_PREFIX = re.compile(r"^T(\d+)", re.IGNORECASE)
_RE_G00 = re.compile(r"^G0?0(?=\D|$)", re.IGNORECASE)
_RE_G01 = re.compile(r"^G0?1(?=\D|$)", re.IGNORECASE)
_RE_COORD_X = re.compile(r"X([+-]?(?:\d+\.?\d*|\.\d+))", re.IGNORECASE)
_RE_COORD_Y = re.compile(r"Y([+-]?(?:\d+\.?\d*|\.\d+))", re.IGNORECASE)


def _infer_plated(filename: str) -> bool:
    """Detect whether a drill file is plated (PTH) or non-plated (NPTH)."""
    low = Path(filename).name.lower() if filename else ""
    if "npth" in low or "non_plated" in low or "non-plated" in low or "nonplated" in low:
        return False
    return True


def _parse_excellon_coord(
    raw: str,
    int_digits: int,
    dec_digits: int,
    zero_mode: str,
    unit_scale: float,
) -> float:
    """Convert an Excellon coordinate token to mm.

    Excellon convention:
    - Explicit decimal point (e.g. 57.42): float(raw) * unit_scale.
    - TZ (trailing zeros kept, leading zeros omitted — default): divide integer by 10^dec_digits.
    - LZ (leading zeros kept, trailing zeros omitted): right-pad digits to int_digits + dec_digits,
      then divide by 10^dec_digits.
    """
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

    if zero_mode == "LZ":
        total = int_digits + dec_digits
        if len(digits) < total:
            digits = digits.ljust(total, "0")
    val = int(digits) / (10 ** dec_digits)
    return sign * val * unit_scale


def _extract_xy(
    segment: str,
    cur_x: float,
    cur_y: float,
    int_digits: int,
    dec_digits: int,
    zero_mode: str,
    unit_scale: float,
    incremental: bool,
) -> Tuple[float, float, bool]:
    """Extract X and/or Y from a command segment, reusing modal coordinates when omitted."""
    mx = _RE_COORD_X.search(segment)
    my = _RE_COORD_Y.search(segment)
    if not mx and not my:
        return (cur_x, cur_y, False)

    x = cur_x
    y = cur_y
    if mx:
        vx = _parse_excellon_coord(mx.group(1), int_digits, dec_digits, zero_mode, unit_scale)
        x = (cur_x + vx) if incremental else vx
    if my:
        vy = _parse_excellon_coord(my.group(1), int_digits, dec_digits, zero_mode, unit_scale)
        y = (cur_y + vy) if incremental else vy
    return (x, y, True)


def parse_excellon_text(text: str, filename: str = "") -> DrillFile:
    """Parse an Excellon drill file string into a DrillFile normalized to mm."""
    plated = _infer_plated(filename)

    # Defaults (METRIC 3.3, TZ)
    unit_scale = 1.0
    int_digits = 3
    dec_digits = 3
    zero_mode = "TZ"  # 'TZ' = trailing zeros kept (leading omitted), 'LZ' = leading kept
    format_explicit = False
    units_explicit = False
    incremental = False

    in_header = False
    header_done = False

    # Tool tables: raw diameters in file units + normalized mm diameters
    raw_tools: Dict[str, float] = {}
    tools_mm: Dict[str, float] = {}
    tool_key_by_num: Dict[int, str] = {}

    cur_tool = ""
    cur_diam = 0.0
    cur_x = 0.0
    cur_y = 0.0

    # For G00 / M15 / G01 / M16 routed slots
    routing_down = False
    route_start: Optional[Point2D] = None

    hits: List[DrillHit] = []

    def _set_units(is_metric: bool, from_header: bool) -> None:
        nonlocal unit_scale, int_digits, dec_digits, units_explicit
        new_scale = 1.0 if is_metric else INCH_TO_MM
        if not format_explicit:
            if is_metric:
                int_digits, dec_digits = 3, 3
            else:
                int_digits, dec_digits = 2, 4
        # If body M71/M72 specifies units when header omitted METRIC/INCH, rescale header tools
        if not from_header and not units_explicit and raw_tools:
            for tk, rdiam in raw_tools.items():
                tools_mm[tk] = rdiam * new_scale
            if cur_tool and cur_tool in tools_mm:
                nonlocal cur_diam
                cur_diam = tools_mm[cur_tool]
        unit_scale = new_scale
        if from_header:
            units_explicit = True

    def _register_tool(num_str: str, diam_raw: float) -> str:
        t_num = int(num_str)
        t_key = f"T{num_str}"
        raw_tools[t_key] = diam_raw
        tools_mm[t_key] = diam_raw * unit_scale
        tool_key_by_num[t_num] = t_key
        return t_key

    def _select_tool(num_str: str) -> None:
        nonlocal cur_tool, cur_diam
        t_num = int(num_str)
        if t_num == 0:
            cur_tool = ""
            cur_diam = 0.0
            return
        t_key = tool_key_by_num.get(t_num)
        if t_key is None:
            t_key = f"T{num_str}"
            tool_key_by_num[t_num] = t_key
        cur_tool = t_key
        cur_diam = tools_mm.get(t_key, 0.0)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # Handle ';' comments (also inspect for format hints before stripping)
        if ";" in line:
            comment_part = line[line.index(";") + 1 :]
            m_ff = _RE_FILE_FORMAT_COMMENT.search(comment_part) or _RE_KI_FORMAT_COMMENT.search(comment_part)
            if m_ff:
                int_digits = int(m_ff.group(1))
                dec_digits = int(m_ff.group(2))
                format_explicit = True
            line = line[: line.index(";")].strip()
            if not line:
                continue

        upper = line.upper()

        # Header delimiters
        if upper == "M48":
            in_header = True
            continue
        if upper in ("%", "M95"):
            in_header = False
            header_done = True
            continue
        if upper in ("M30", "M00"):
            break

        # Unit / format directives (can appear in header or top of file)
        if upper.startswith("METRIC") or upper.startswith("INCH"):
            is_metric = upper.startswith("METRIC")
            parts = [p.strip() for p in upper.split(",")]
            for p in parts[1:]:
                if p == "TZ":
                    zero_mode = "TZ"
                elif p == "LZ":
                    zero_mode = "LZ"
                else:
                    mz = _RE_ZERO_FMT.fullmatch(p)
                    if mz:
                        int_digits = len(mz.group(1))
                        dec_digits = len(mz.group(2))
                        format_explicit = True
            _set_units(is_metric=is_metric, from_header=(in_header or not header_done))
            continue

        if upper in ("TZ", "LZ"):
            zero_mode = upper
            continue
        if upper.startswith("FMAT"):
            continue
        if upper.startswith("ICI"):
            incremental = "ON" in upper
            continue
        if upper.startswith(("VER", "DETECT", "ATC", "R,")):
            continue

        # Tool definition (T01C0.2000, T01F00S00C0.8000, etc.)
        m_tdef = _RE_TOOL_DEF.match(line)
        if m_tdef:
            t_key = _register_tool(m_tdef.group(1), float(m_tdef.group(2)))
            if not in_header and header_done:
                _select_tool(m_tdef.group(1))
            continue

        if in_header:
            # Ignore other header-only metadata lines
            continue

        # Body commands
        if upper == "M71":
            _set_units(is_metric=True, from_header=False)
            continue
        if upper == "M72":
            _set_units(is_metric=False, from_header=False)
            continue
        if upper == "G90":
            incremental = False
            continue
        if upper == "G91":
            incremental = True
            continue
        if upper in ("G05", "G5"):
            routing_down = False
            route_start = None
            continue
        if upper == "M15":
            routing_down = True
            route_start = (cur_x, cur_y)
            continue
        if upper in ("M16", "M17"):
            routing_down = False
            route_start = None
            continue

        # Standalone tool selection (e.g. T01, T1, T00)
        m_tsel = _RE_TOOL_SEL.match(line)
        if m_tsel:
            _select_tool(m_tsel.group(1))
            continue

        # Tool prefix combined with coordinates on same line (rare)
        work_line = line
        m_tpre = _RE_TOOL_PREFIX.match(work_line)
        if m_tpre:
            _select_tool(m_tpre.group(1))
            work_line = work_line[m_tpre.end() :].strip()
            if not work_line:
                continue

        work_upper = work_line.upper()

        # G85 routed slot: X1Y1G85X2Y2 (modal X/Y supported on both sides)
        if "G85" in work_upper:
            idx = work_upper.index("G85")
            left = work_line[:idx]
            right = work_line[idx + 3 :]
            x1, y1, has1 = _extract_xy(
                left, cur_x, cur_y, int_digits, dec_digits, zero_mode, unit_scale, incremental
            )
            x2, y2, has2 = _extract_xy(
                right, x1, y1, int_digits, dec_digits, zero_mode, unit_scale, incremental
            )
            if has1 or has2:
                hits.append(
                    DrillHit(
                        x=x1,
                        y=y1,
                        diameter=cur_diam,
                        tool=cur_tool,
                        plated=plated,
                        source_file=filename,
                        slot_end=(x2, y2),
                    )
                )
                cur_x, cur_y = x2, y2
            continue

        # G00 rapid move (used before M15 routed slots)
        m_g00 = _RE_G00.match(work_line)
        if m_g00:
            rest = work_line[m_g00.end() :]
            nx, ny, has_xy = _extract_xy(
                rest, cur_x, cur_y, int_digits, dec_digits, zero_mode, unit_scale, incremental
            )
            if has_xy:
                cur_x, cur_y = nx, ny
            continue

        # G01 linear rout (between M15 and M16)
        m_g01 = _RE_G01.match(work_line)
        if m_g01:
            rest = work_line[m_g01.end() :]
            nx, ny, has_xy = _extract_xy(
                rest, cur_x, cur_y, int_digits, dec_digits, zero_mode, unit_scale, incremental
            )
            if has_xy:
                if routing_down:
                    sx, sy = route_start if route_start is not None else (cur_x, cur_y)
                    hits.append(
                        DrillHit(
                            x=sx,
                            y=sy,
                            diameter=cur_diam,
                            tool=cur_tool,
                            plated=plated,
                            source_file=filename,
                            slot_end=(nx, ny),
                        )
                    )
                    route_start = (nx, ny)
                cur_x, cur_y = nx, ny
            continue

        # Standard coordinate hit (X...Y..., X..., or Y...)
        nx, ny, has_xy = _extract_xy(
            work_line, cur_x, cur_y, int_digits, dec_digits, zero_mode, unit_scale, incremental
        )
        if has_xy:
            hits.append(
                DrillHit(
                    x=nx,
                    y=ny,
                    diameter=cur_diam,
                    tool=cur_tool,
                    plated=plated,
                    source_file=filename,
                )
            )
            cur_x, cur_y = nx, ny

    return DrillFile(
        filename=filename,
        units="MM",
        plated=plated,
        tools=tools_mm,
        hits=hits,
    )


def parse_excellon_file(path: str | Path) -> DrillFile:
    """Read and parse an Excellon drill file from disk."""
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    return parse_excellon_text(text, filename=p.name)


# ---------------------------------------------------------------------------
# Duplicate / overlapping drill file detection
# ---------------------------------------------------------------------------

def _count_overlapping_hits(
    hits_a: List[DrillHit],
    hits_b: List[DrillHit],
    tol_mm: float = 0.05,
) -> int:
    """Count hits in the smaller list that lie within tol_mm of any hit in the larger list."""
    if not hits_a or not hits_b:
        return 0
    if len(hits_a) <= len(hits_b):
        small, large = hits_a, hits_b
    else:
        small, large = hits_b, hits_a

    cell = max(tol_mm, 1e-4)
    grid: Dict[Tuple[int, int], List[Tuple[float, float]]] = {}
    for h in large:
        gx = int(math.floor(h.x / cell))
        gy = int(math.floor(h.y / cell))
        grid.setdefault((gx, gy), []).append((h.x, h.y))

    tol_sq = tol_mm * tol_mm
    matched = 0
    for h in small:
        gx = int(math.floor(h.x / cell))
        gy = int(math.floor(h.y / cell))
        found = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                bucket = grid.get((gx + dx, gy + dy))
                if not bucket:
                    continue
                for lx, ly in bucket:
                    ddx = h.x - lx
                    ddy = h.y - ly
                    if ddx * ddx + ddy * ddy <= tol_sq:
                        found = True
                        break
                if found:
                    break
            if found:
                break
        if found:
            matched += 1
    return matched


def _is_lceda_via_split_pair(df_a: DrillFile, df_b: DrillFile) -> bool:
    """EasyEDA Pro v4 one-click Gerber export emits both `Drill_PTH_Through.DRL`
    (all PTH holes: pads + vias) and `Drill_PTH_Through_Via.DRL` (the via-only
    subset for optional via-plugging fab instructions). Recognize this official
    companion pair so it is not falsely flagged as a duplicate legacy drill file.
    """
    if not (df_a.plated and df_b.plated):
        return False
    na = Path(df_a.filename).stem.lower()
    nb = Path(df_b.filename).stem.lower()
    if na == f"{nb}_via" and len(df_a.hits) <= len(df_b.hits):
        return True
    if nb == f"{na}_via" and len(df_b.hits) <= len(df_a.hits):
        return True
    return False


def detect_duplicate_drill_files(
    drill_files: List[DrillFile],
    overlap_threshold: float = 0.5,
    tol_mm: float = 0.05,
) -> List[Dict[str, Any]]:
    """Detect duplicate or conflicting drill files inside a Gerber fabrication package.

    Flags:
    1. Multiple PTH (plated) drill files in the same package (excluding the official
       EasyEDA Pro `Drill_PTH_Through.DRL` + `Drill_PTH_Through_Via.DRL` pair).
    2. Any pair of drill files sharing > 50% (default `overlap_threshold=0.5`)
       overlapping drill hit coordinates within `tol_mm`.
    """
    findings: List[Dict[str, Any]] = []
    if len(drill_files) < 2:
        return findings

    # 1. Pairwise overlapping hit check across all drill files
    overlapping_pairs = set()
    via_companion_indices = set()
    n = len(drill_files)
    for i in range(n):
        df_a = drill_files[i]
        for j in range(i + 1, n):
            df_b = drill_files[j]
            if _is_lceda_via_split_pair(df_a, df_b):
                via_idx = i if Path(df_a.filename).stem.lower().endswith("_via") else j
                via_companion_indices.add(via_idx)
                continue
            min_hits = min(len(df_a.hits), len(df_b.hits))
            if min_hits == 0:
                continue
            matched = _count_overlapping_hits(df_a.hits, df_b.hits, tol_mm=tol_mm)
            ratio = matched / min_hits
            if ratio > overlap_threshold:
                overlapping_pairs.add((i, j))
                findings.append(
                    {
                        "code": "DUPLICATE_DRILL_FILE",
                        "kind": "overlapping_drill_hits",
                        "severity": "ERROR",
                        "files": [df_a.filename, df_b.filename],
                        "plated": [df_a.plated, df_b.plated],
                        "hit_counts": [len(df_a.hits), len(df_b.hits)],
                        "overlap_count": matched,
                        "overlap_ratio": round(ratio, 4),
                        "message": (
                            f"Drill files '{df_a.filename}' and '{df_b.filename}' share "
                            f"{matched}/{min_hits} ({ratio * 100:.1f}%) overlapping hits "
                            f"(within {tol_mm} mm)."
                        ),
                    }
                )

    # 2. Multiple PTH drill files check (ignoring recognized EasyEDA via-only companion)
    pth_files = [
        df for idx, df in enumerate(drill_files) if df.plated and idx not in via_companion_indices
    ]
    if len(pth_files) > 1:
        has_pth_overlap = any(
            drill_files[i].plated and drill_files[j].plated for i, j in overlapping_pairs
        )
        findings.append(
            {
                "code": "MULTIPLE_PTH_DRILL_FILES",
                "kind": "multiple_pth_drill_files",
                "severity": "ERROR" if has_pth_overlap else "WARNING",
                "files": [df.filename for df in pth_files],
                "hit_counts": [len(df.hits) for df in pth_files],
                "message": (
                    f"Found {len(pth_files)} PTH drill files in the same package: "
                    f"{', '.join(df.filename for df in pth_files)}."
                ),
            }
        )

    return findings
