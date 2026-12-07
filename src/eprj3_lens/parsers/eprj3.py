"""Parser for JLCPCB EasyEDA Pro v3/v4 (.eprj3 / .epcb2 / .esch2) record-stream files.

Normalizes all geometric coordinates to millimeters (mm) in a right-handed Y-up
PCB coordinate frame, replays record tombstones per DOCHEAD section, expands
embedded FOOTPRINT primitives into board space, and preserves both .epcb2 and
.esch2 footprint definitions for cross-file ghost-writeback verification.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from ..models import (
    MIL_TO_MM,
    TEN_MIL_TO_MM,
    BBox,
    BoardModel,
    Component,
    DesignRules,
    FillPolygon,
    FootprintDef,
    KeepoutRegion,
    LayerDef,
    Pad,
    Point2D,
    PolyStroke,
    PourRegion,
    TextItem,
    Track,
    Via,
)

# Top <-> Bottom layer swap table when a component is placed on Bottom Layer (2)
_BOT_LAYER_SWAP: Dict[int, int] = {
    1: 2,
    2: 1,
    3: 4,
    4: 3,
    5: 6,
    6: 5,
    7: 8,
    8: 7,
    9: 10,
    10: 9,
}

_EPAD_PIN_NAMES = frozenset({"EP", "EPAD", "TH", "PAD"})
_EPAD_GND_NETS = frozenset({"", "GND", "PGND", "AGND"})
_COMP_BBOX_LAYERS = frozenset({1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 48, 76})
_DNP_TOKEN_RE = re.compile(r"(?:^|[\s_\-/(\[,;:])DNP(?:$|[\s_\-/)\],;:])", re.IGNORECASE)
_BOM_FALSE_VALUES = frozenset({"no", "false", "0", "n", "off", "exclude", "excluded"})
_BOM_TRUE_VALUES = frozenset({"yes", "true", "1", "y", "on", "include", "included"})


def _parse_bom_and_dnp_flags(
    inline_attrs: Dict[str, Any],
    linked_attrs: Dict[str, str],
    device_name: str,
) -> Tuple[bool, bool]:
    """Extract EasyEDA Pro ``Add into BOM`` and explicit ``DNP`` flags from component attrs/device."""
    merged_lower: Dict[str, Any] = {}
    for src in (inline_attrs, linked_attrs):
        for k, v in src.items():
            if k is not None:
                merged_lower[str(k).strip().lower()] = v

    add_into_bom = True
    for bom_key in ("add into bom", "add_into_bom", "addintobom"):
        if bom_key in merged_lower and merged_lower[bom_key] is not None:
            raw = merged_lower[bom_key]
            if isinstance(raw, bool):
                add_into_bom = raw
                break
            val_s = str(raw).strip().lower()
            if val_s in _BOM_FALSE_VALUES:
                add_into_bom = False
                break
            if val_s in _BOM_TRUE_VALUES:
                add_into_bom = True
                break

    dnp = False
    for dnp_key in ("dnp", "do not populate", "do_not_populate", "donotpopulate", "not mounted", "exclude from bom", "exclude_from_bom"):
        if dnp_key in merged_lower and merged_lower[dnp_key] is not None:
            raw = merged_lower[dnp_key]
            if isinstance(raw, bool):
                dnp = raw
                break
            val_s = str(raw).strip().lower()
            if val_s in ("yes", "true", "1", "y", "on", "dnp"):
                dnp = True
                break
            if val_s in ("no", "false", "0", "n", "off"):
                dnp = False
                break

    if not dnp:
        marker_texts = [device_name]
        for mk in ("value", "name", "comment", "bom comment"):
            v = merged_lower.get(mk)
            if v:
                marker_texts.append(str(v))
        for txt in marker_texts:
            if txt and _DNP_TOKEN_RE.search(txt):
                dnp = True
                break

    return add_into_bom, dnp


# ---------------------------------------------------------------------------
# Low-level record-stream & path utilities
# ---------------------------------------------------------------------------


def parse_doc_sections(path: Union[str, Path]) -> List[Dict[str, Any]]:
    """Parse an EasyEDA Pro .epcb2 or .esch2 record-stream file into DOCHEAD sections.

    Each non-empty line has the form ``<head_json>||<body_json>|`` (deleted
    tombstones may appear as ``<head_json>|||``, ``<head_json>||``, or
    ``<head_json>||{}|``). Within each DOCHEAD section, tombstones are replayed
    in stream order keyed by ``(head["type"], head["id"])``.

    Returns a list of section dicts, each containing:
      - ``doc_type``: str (e.g. "PCB", "FOOTPRINT", "SYMBOL", "DEVICE", "SCH_PAGE")
      - ``uuid``: str
      - ``head``: DOCHEAD head dict
      - ``body``: DOCHEAD body dict
      - ``records``: dict mapping ``(type, id) -> (head, body)`` after tombstone replay
      - ``by_type``: dict mapping ``type -> [(head, body), ...]`` of live records
      - ``meta``: META body dict (or empty dict)
    """
    file_path = Path(path)
    sections: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None

    with file_path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or "||" not in line:
                continue

            head_str, rest = line.split("||", 1)
            body_str = rest.rstrip("|").strip()

            try:
                head = json.loads(head_str)
            except json.JSONDecodeError:
                continue

            if not body_str:
                body: Any = {}
            else:
                try:
                    body = json.loads(body_str)
                except json.JSONDecodeError:
                    continue

            if not isinstance(head, dict):
                continue

            rec_type = str(head.get("type", ""))
            if rec_type == "DOCHEAD":
                doc_body = body if isinstance(body, dict) else {}
                current = {
                    "doc_type": str(doc_body.get("docType", "")),
                    "uuid": str(doc_body.get("uuid", "")),
                    "head": head,
                    "body": doc_body,
                    "records": {},
                    "by_type": {},
                    "meta": {},
                }
                sections.append(current)
                continue

            if current is None:
                continue

            rec_id = str(head.get("id", rec_type))
            key = (rec_type, rec_id)
            if body == {} or body is None:
                current["records"].pop(key, None)
            else:
                current["records"][key] = (head, body)

    # Materialize per-type views and META convenience dict
    for sec in sections:
        by_type: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
        for (rec_type, _rec_id), pair in sec["records"].items():
            by_type.setdefault(rec_type, []).append(pair)
        sec["by_type"] = by_type
        meta_recs = by_type.get("META")
        if meta_recs and isinstance(meta_recs[-1][1], dict):
            sec["meta"] = meta_recs[-1][1]

    return sections


def _tessellate_arc(
    start: Point2D,
    end: Point2D,
    sweep_deg: float,
) -> List[Point2D]:
    """Tessellate an EasyEDA Pro arc from ``start`` to ``end`` with signed ``sweep_deg``.

    In EasyEDA Pro's Y-up PCB frame, ``sweep_deg > 0`` sweeps CCW and
    ``sweep_deg < 0`` sweeps CW. Returns intermediate points plus ``end``
    (does not duplicate ``start``).
    """
    x0, y0 = start
    x1, y1 = end
    dx = x1 - x0
    dy = y1 - y0
    chord = math.hypot(dx, dy)

    if chord < 1e-9 or abs(sweep_deg) < 1e-6 or abs(sweep_deg) >= 359.999:
        return [end]

    sweep_rad = math.radians(sweep_deg)
    half = sweep_rad * 0.5
    sin_half = math.sin(half)
    if abs(sin_half) < 1e-12:
        return [end]

    # Center lies along the left-normal of (start -> end) at distance (chord/2)*cot(sweep/2).
    cot_half_over_2 = 0.5 * math.cos(half) / sin_half
    mx = 0.5 * (x0 + x1)
    my = 0.5 * (y0 + y1)
    cx = mx - dy * cot_half_over_2
    cy = my + dx * cot_half_over_2

    radius = math.hypot(x0 - cx, y0 - cy)
    start_angle = math.atan2(y0 - cy, x0 - cx)

    n_steps = max(4, min(64, int(math.ceil(abs(sweep_deg) / 7.5))))
    pts: List[Point2D] = []
    for step in range(1, n_steps):
        ang = start_angle + sweep_rad * (step / n_steps)
        pts.append((cx + radius * math.cos(ang), cy + radius * math.sin(ang)))
    pts.append(end)
    return pts


def _tessellate_circle(cx: float, cy: float, r: float, segments: int = 32) -> List[Point2D]:
    """Return a closed polygon ring approximating a circle."""
    if r <= 0.0:
        return []
    pts: List[Point2D] = []
    two_pi = 2.0 * math.pi
    for i in range(segments):
        ang = two_pi * (i / segments)
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    pts.append(pts[0])
    return pts


def _tessellate_rect_token(tokens: Sequence[Any], scale: float) -> List[Point2D]:
    """Tessellate EasyEDA Pro ``["R", x, y, w, h, rot_deg?, radius?]`` token list.

    ``(x, y)`` is the top-left corner in Y-up coordinates, extending ``+w`` in X
    and ``-h`` in Y.
    """
    if len(tokens) < 5:
        return []
    x = float(tokens[1]) * scale
    y = float(tokens[2]) * scale
    w = float(tokens[3]) * scale
    h = float(tokens[4]) * scale
    rot_deg = float(tokens[5]) if len(tokens) > 5 and isinstance(tokens[5], (int, float)) else 0.0
    radius = float(tokens[6]) * scale if len(tokens) > 6 and isinstance(tokens[6], (int, float)) else 0.0

    r = max(0.0, min(radius, abs(w) * 0.5, abs(h) * 0.5))
    if r > 1e-6:
        # Rounded rectangle corners in CW order starting at top-left after fillet
        x0, x1 = x, x + w
        y_top, y_bot = y, y - h
        pts: List[Point2D] = [(x0 + r, y_top), (x1 - r, y_top)]
        pts.extend(_tessellate_arc((x1 - r, y_top), (x1, y_top - r), -90.0))
        pts.append((x1, y_bot + r))
        pts.extend(_tessellate_arc((x1, y_bot + r), (x1 - r, y_bot), -90.0))
        pts.append((x0 + r, y_bot))
        pts.extend(_tessellate_arc((x0 + r, y_bot), (x0, y_bot + r), -90.0))
        pts.append((x0, y_top - r))
        pts.extend(_tessellate_arc((x0, y_top - r), (x0 + r, y_top), -90.0))
    else:
        pts = [
            (x, y),
            (x + w, y),
            (x + w, y - h),
            (x, y - h),
            (x, y),
        ]

    if abs(rot_deg) > 1e-6:
        cx = x + w * 0.5
        cy = y - h * 0.5
        rad = math.radians(rot_deg)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        pts = [
            (cx + (px - cx) * cos_a - (py - cy) * sin_a, cy + (px - cx) * sin_a + (py - cy) * cos_a)
            for px, py in pts
        ]
    return pts


def _parse_single_path(tokens: Sequence[Any], scale: float) -> List[Point2D]:
    """Parse a single flat EasyEDA Pro path token sequence into a list of mm points."""
    if not tokens:
        return []

    first = tokens[0]
    if isinstance(first, str):
        cmd0 = first.upper()
        if cmd0 == "CIRCLE" and len(tokens) >= 4:
            cx = float(tokens[1]) * scale
            cy = float(tokens[2]) * scale
            r = abs(float(tokens[3])) * scale
            return _tessellate_circle(cx, cy, r, segments=32)
        if cmd0 == "R":
            return _tessellate_rect_token(tokens, scale)

    pts: List[Point2D] = []
    n = len(tokens)
    i = 0

    if n >= 2 and isinstance(tokens[0], (int, float)) and isinstance(tokens[1], (int, float)):
        cur: Point2D = (float(tokens[0]) * scale, float(tokens[1]) * scale)
        pts.append(cur)
        i = 2
    else:
        cur = (0.0, 0.0)

    mode = "L"
    while i < n:
        tok = tokens[i]
        if isinstance(tok, str):
            cmd = tok.upper()
            if cmd == "L":
                mode = "L"
                i += 1
                continue
            if cmd == "ARC":
                mode = "ARC"
                i += 1
                continue
            if cmd == "CIRCLE" and i + 3 < n:
                cx = float(tokens[i + 1]) * scale
                cy = float(tokens[i + 2]) * scale
                r = abs(float(tokens[i + 3])) * scale
                pts.extend(_tessellate_circle(cx, cy, r, segments=32))
                if pts:
                    cur = pts[-1]
                i += 4
                mode = "L"
                continue
            i += 1
            continue

        if isinstance(tok, (int, float)):
            if mode == "ARC":
                if i + 2 < n and isinstance(tokens[i + 1], (int, float)) and isinstance(tokens[i + 2], (int, float)):
                    sweep_deg = float(tok)
                    end_pt = (float(tokens[i + 1]) * scale, float(tokens[i + 2]) * scale)
                    pts.extend(_tessellate_arc(cur, end_pt, sweep_deg))
                    cur = end_pt
                    i += 3
                else:
                    break
            else:
                if i + 1 < n and isinstance(tokens[i + 1], (int, float)):
                    nxt = (float(tok) * scale, float(tokens[i + 1]) * scale)
                    pts.append(nxt)
                    cur = nxt
                    i += 2
                else:
                    break
        else:
            i += 1

    return pts


def parse_eda_path(path_tokens: Any, scale: float = MIL_TO_MM) -> List[List[Point2D]]:
    """Tessellate an EasyEDA Pro PCB path (flat or nested sub-paths) into mm point lists.

    Handles:
      - ``["CIRCLE", cx, cy, r]`` -> 32-segment closed polygon ring
      - ``["R", x, y, w, h, rot?, r?]`` -> closed rectangle ring
      - ``[x0, y0, "L", x1, y1, ..., "ARC", sweep_deg, ex, ey, ...]``
      - Nested lists of sub-paths ``[subpath1, subpath2, ...]`` (FILL / POUR / POURED / REGION)
      - Flat token lists (POLY / PAD.defaultPad)

    Always returns a list of non-empty point lists ``List[List[Point2D]]``.
    """
    if not isinstance(path_tokens, list) or not path_tokens:
        return []

    if isinstance(path_tokens[0], list):
        subpaths: List[List[Point2D]] = []
        for sub in path_tokens:
            if isinstance(sub, list) and sub:
                if isinstance(sub[0], list):
                    subpaths.extend(parse_eda_path(sub, scale))
                else:
                    pts = _parse_single_path(sub, scale)
                    if pts:
                        subpaths.append(pts)
        return subpaths

    pts = _parse_single_path(path_tokens, scale)
    return [pts] if pts else []


# ---------------------------------------------------------------------------
# Coordinate & geometry helpers
# ---------------------------------------------------------------------------


def _swap_layer_if_bottom(layer_id: int, is_bottom: bool) -> int:
    if not is_bottom:
        return layer_id
    return _BOT_LAYER_SWAP.get(layer_id, layer_id)


def _transform_point(
    lx: float,
    ly: float,
    comp_x: float,
    comp_y: float,
    comp_angle_deg: float,
    mirror_x: bool = False,
) -> Point2D:
    """Transform footprint-local (lx, ly) into board space.

    When placed on Bottom Layer (``mirror_x=True`` / bottom flip), EasyEDA Pro
    mirrors footprint-local Y (``ly = -ly``) and then rotates CCW by ``comp_angle_deg``
    before translating by ``(comp_x, comp_y)``.
    """
    if mirror_x:
        ly = -ly
    if abs(comp_angle_deg) > 1e-9:
        rad = math.radians(comp_angle_deg)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        rx = cos_a * lx - sin_a * ly
        ry = sin_a * lx + cos_a * ly
    else:
        rx, ry = lx, ly
    return (comp_x + rx, comp_y + ry)


def _rotate_2d(x: float, y: float, angle_deg: float) -> Point2D:
    if abs(angle_deg) <= 1e-9:
        return (x, y)
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    return (cos_a * x - sin_a * y, sin_a * x + cos_a * y)


def _opt_mil_to_mm(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(val) * MIL_TO_MM
    except (TypeError, ValueError):
        return None


def _is_ring_closed(pts: Sequence[Point2D], tol: float = 1e-4) -> bool:
    if len(pts) < 3:
        return False
    return math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= tol


def _ring_dedup_key(pts: Sequence[Point2D]) -> Tuple[Tuple[float, float], ...]:
    """Canonical winding- and start-vertex-invariant key for ring deduplication."""
    dedup: List[Tuple[float, float]] = []
    for x, y in pts:
        q = (round(x, 2), round(y, 2))
        if not dedup or dedup[-1] != q:
            dedup.append(q)
    if len(dedup) > 1 and dedup[0] == dedup[-1]:
        dedup.pop()
    if not dedup:
        return ()
    n = len(dedup)
    fwd_min = min(range(n), key=lambda i: dedup[i])
    fwd = tuple(dedup[fwd_min:] + dedup[:fwd_min])
    rev_list = list(reversed(dedup))
    rev_min = min(range(n), key=lambda i: rev_list[i])
    rev = tuple(rev_list[rev_min:] + rev_list[:rev_min])
    return min(fwd, rev)


def _polygon_area(pts: Sequence[Point2D]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return abs(acc) * 0.5


def _pad_area_mm2(pad: Pad) -> float:
    if pad.shape == "POLYGON" and len(pad.polygon_pts) >= 3:
        return _polygon_area(pad.polygon_pts)
    if pad.shape == "ELLIPSE":
        return math.pi * 0.25 * pad.width * pad.height
    return pad.width * pad.height


def _pad_bbox(pad: Pad) -> BBox:
    if pad.shape == "POLYGON" and pad.polygon_pts:
        xs = [p[0] for p in pad.polygon_pts]
        ys = [p[1] for p in pad.polygon_pts]
        return (min(xs), min(ys), max(xs), max(ys))
    hw = pad.width * 0.5
    hh = pad.height * 0.5
    rad = math.radians(pad.angle)
    c = abs(math.cos(rad))
    s = abs(math.sin(rad))
    ex = hw * c + hh * s
    ey = hw * s + hh * c
    return (pad.cx - ex, pad.cy - ey, pad.cx + ex, pad.cy + ey)


def _merge_bbox(cur: Optional[BBox], other: Optional[BBox]) -> Optional[BBox]:
    if other is None:
        return cur
    if cur is None:
        return other
    return (
        min(cur[0], other[0]),
        min(cur[1], other[1]),
        max(cur[2], other[2]),
        max(cur[3], other[3]),
    )


def _points_bbox(pts: Iterable[Point2D]) -> Optional[BBox]:
    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf
    any_pt = False
    for x, y in pts:
        any_pt = True
        if x < min_x:
            min_x = x
        if y < min_y:
            min_y = y
        if x > max_x:
            max_x = x
        if y > max_y:
            max_y = y
    return (min_x, min_y, max_x, max_y) if any_pt else None


def _parse_json_id(raw_id: str) -> Optional[List[Any]]:
    if not raw_id or not raw_id.startswith("["):
        return None
    try:
        parsed = json.loads(raw_id)
        return parsed if isinstance(parsed, list) else None
    except json.JSONDecodeError:
        return None


# ---------------------------------------------------------------------------
# Project discovery & footprint extraction
# ---------------------------------------------------------------------------


def discover_project_files(path: Union[str, Path]) -> Tuple[Path, List[Path]]:
    """Discover the primary ``.epcb2`` file and sibling ``.esch2`` files.

    Accepts:
      - an ``.epcb2`` file path
      - an ``.eprj3`` project descriptor file path
      - a project directory containing ``pcb/*.epcb2`` and ``sch/*/*.esch2``

    Returns ``(epcb_path, sorted_esch_paths)``.
    """
    p = Path(path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"Path does not exist: {p}")

    epcb_path: Optional[Path] = None
    project_root: Path

    if p.is_file():
        suffix = p.suffix.lower()
        if suffix == ".epcb2":
            epcb_path = p
            project_root = p.parent.parent if p.parent.name.lower() == "pcb" else p.parent
        elif suffix == ".eprj3":
            project_root = p.parent
        else:
            raise ValueError(f"Unsupported EasyEDA Pro input file: {p}")
    else:
        project_root = p

    if epcb_path is None:
        pcb_dir = project_root / "pcb"
        candidates: List[Path] = []
        if pcb_dir.is_dir():
            candidates = sorted(pcb_dir.rglob("*.epcb2"))
        if not candidates:
            candidates = sorted(project_root.rglob("*.epcb2"))
        if not candidates:
            raise FileNotFoundError(f"No .epcb2 file found under {project_root}")
        epcb_path = candidates[0]
        if epcb_path.parent.name.lower() == "pcb":
            project_root = epcb_path.parent.parent

    sch_dir = project_root / "sch"
    esch_files: List[Path] = []
    if sch_dir.is_dir():
        esch_files = sorted(sch_dir.rglob("*.esch2"))
    if not esch_files:
        esch_files = sorted(project_root.glob("*.esch2"))

    return epcb_path, esch_files


def _extract_footprints(
    sections: Sequence[Dict[str, Any]],
    source_file: str,
) -> Dict[str, FootprintDef]:
    """Extract all embedded FOOTPRINT DOCHEAD sections (post tombstone replay)."""
    footprints: Dict[str, FootprintDef] = {}
    for sec in sections:
        if sec.get("doc_type") != "FOOTPRINT":
            continue
        uuid = sec.get("uuid", "")
        if not uuid:
            continue
        meta = sec.get("meta") or {}
        title = str(meta.get("title", "") or "")
        by_type = sec.get("by_type") or {}

        def _collect(rec_type: str) -> List[Dict[str, Any]]:
            out: List[Dict[str, Any]] = []
            for head, body in by_type.get(rec_type, []):
                if isinstance(body, dict):
                    item = dict(body)
                    item["_id"] = str(head.get("id", ""))
                    out.append(item)
            return out

        footprints[uuid] = FootprintDef(
            uuid=uuid,
            title=title,
            source_file=source_file,
            raw_pads=_collect("PAD"),
            raw_fills=_collect("FILL"),
            raw_polys=_collect("POLY"),
            raw_lines=_collect("LINE"),
            raw_strings=_collect("STRING"),
        )
    return footprints


def _clean_semantic_str(val: Any) -> str:
    """Normalize a schematic/device attribute value, discarding null/blank or EasyEDA '={...}' templates."""
    if val is None or isinstance(val, bool):
        return ""
    s = str(val).strip()
    if not s:
        return ""
    if s.startswith("={") and s.endswith("}"):
        return ""
    return s


def _pick_first_semantic(
    sources: Sequence[Dict[str, Any]],
    keys: Sequence[str],
) -> str:
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key in keys:
            if key in src:
                cleaned = _clean_semantic_str(src.get(key))
                if cleaned:
                    return cleaned
    return ""


def _extract_symbol_pin_names(sec: Dict[str, Any]) -> Dict[str, str]:
    """Extract ``pin_num -> pin_name`` mapping from a single SYMBOL DOCHEAD section."""
    by_type = sec.get("by_type") or {}
    pin_recs = by_type.get("PIN", [])
    if not pin_recs:
        return {}

    pin_ids: set[str] = set()
    inline_pins: Dict[str, Dict[str, str]] = {}
    for head, body in pin_recs:
        pid = str(head.get("id", ""))
        if not pid:
            continue
        pin_ids.add(pid)
        if isinstance(body, dict):
            pnum = _clean_semantic_str(body.get("pinNumber") or body.get("Pin Number") or body.get("num"))
            pname = _clean_semantic_str(body.get("pinName") or body.get("Pin Name") or body.get("name"))
            if pnum or pname:
                inline_pins[pid] = {"num": pnum, "name": pname}

    attr_by_pin: Dict[str, Dict[str, str]] = {}
    for _head, body in by_type.get("ATTR", []):
        if not isinstance(body, dict):
            continue
        parent_id = str(body.get("parentId", "") or "")
        if parent_id not in pin_ids:
            continue
        key = str(body.get("key", "") or "").strip()
        val = _clean_semantic_str(body.get("value"))
        if key and val:
            attr_by_pin.setdefault(parent_id, {})[key] = val

    pin_map: Dict[str, str] = {}
    for pid in pin_ids:
        pa = attr_by_pin.get(pid, {})
        in_p = inline_pins.get(pid, {})
        pin_num = (
            pa.get("Pin Number")
            or pa.get("PinNumber")
            or pa.get("Number")
            or in_p.get("num", "")
        )
        pin_name = (
            pa.get("Pin Name")
            or pa.get("PinName")
            or pa.get("Name")
            or in_p.get("name", "")
        )
        if pin_num and pin_name:
            pin_map[pin_num] = pin_name
    return pin_map


def _extract_esch_component_semantics(
    esch_sections_all: Sequence[Dict[str, Any]],
    epcb_device_attrs: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Lightweight read-only extractor for component ``value``, ``mpn``, and ``pin_names`` from ``.esch2``."""
    if not esch_sections_all:
        return {}

    esch_device_attrs: Dict[str, Dict[str, Any]] = {}
    symbol_pins: Dict[str, Dict[str, str]] = {}

    for sec in esch_sections_all:
        dt = sec.get("doc_type")
        uuid = sec.get("uuid", "")
        if not uuid:
            continue
        if dt == "DEVICE":
            meta = sec.get("meta") or {}
            attrs = meta.get("attributes") if isinstance(meta.get("attributes"), dict) else {}
            if attrs:
                esch_device_attrs[uuid] = attrs
        elif dt == "SYMBOL":
            pmap = _extract_symbol_pin_names(sec)
            if pmap:
                existing = symbol_pins.setdefault(uuid, {})
                existing.update(pmap)

    semantics: Dict[str, Dict[str, Any]] = {}
    for sec in esch_sections_all:
        if sec.get("doc_type") not in ("SCH_PAGE", "SCHEMATIC_PAGE", "SCH"):
            continue
        by_type = sec.get("by_type") or {}
        attrs_by_parent: Dict[str, Dict[str, Any]] = {}
        for _head, body in by_type.get("ATTR", []):
            if not isinstance(body, dict):
                continue
            parent_id = str(body.get("parentId", "") or "")
            key = str(body.get("key", "") or "").strip()
            val = body.get("value")
            if parent_id and key and val is not None:
                sval = str(val).strip()
                if sval:
                    attrs_by_parent.setdefault(parent_id, {})[key] = sval

        for head, body in by_type.get("COMPONENT", []):
            if not isinstance(body, dict):
                continue
            comp_id = str(head.get("id", ""))
            inline_attrs = body.get("attrs") if isinstance(body.get("attrs"), dict) else {}
            linked_attrs = attrs_by_parent.get(comp_id, {})
            desig = _pick_first_semantic((linked_attrs, inline_attrs), ("Designator",))
            if not desig or desig.startswith("#"):
                continue

            dev_uuid = _pick_first_semantic((linked_attrs, inline_attrs), ("Device",))
            sym_uuid = _pick_first_semantic((linked_attrs, inline_attrs), ("Symbol",))
            dev_attrs = esch_device_attrs.get(dev_uuid) or epcb_device_attrs.get(dev_uuid) or {}
            if not sym_uuid and isinstance(dev_attrs, dict):
                sym_uuid = _clean_semantic_str(dev_attrs.get("Symbol"))

            sources = (linked_attrs, inline_attrs, dev_attrs)
            val = _pick_first_semantic(sources, ("Value", "value"))
            mpn = _pick_first_semantic(
                sources,
                ("Manufacturer Part", "MPN", "Part Number", "Supplier Part"),
            )
            pins = symbol_pins.get(sym_uuid, {}) if sym_uuid else {}

            key = desig.upper()
            entry = semantics.setdefault(
                key,
                {"designator": desig, "value": "", "mpn": "", "pin_names": {}},
            )
            if val and not entry["value"]:
                entry["value"] = val
            if mpn and not entry["mpn"]:
                entry["mpn"] = mpn
            if pins:
                entry["pin_names"].update(pins)

    return semantics


# ---------------------------------------------------------------------------
# Pad & Component expansion
# ---------------------------------------------------------------------------


def _build_pad(
    raw_pad: Dict[str, Any],
    comp_id: str,
    designator: str,
    comp_x: float,
    comp_y: float,
    comp_angle: float,
    is_bottom: bool,
    pad_net_by_elem: Dict[Tuple[str, str], str],
    pad_net_by_pin: Dict[Tuple[str, str], str],
) -> Pad:
    """Expand one raw footprint (or standalone PCB) PAD dict into board space."""
    elem_id = str(raw_pad.get("_id", ""))
    pad_id = f"{comp_id}:{elem_id}" if comp_id else elem_id
    pin_num = str(raw_pad.get("num", "") or "")

    net = (
        pad_net_by_elem.get((comp_id, elem_id))
        if comp_id and elem_id
        else None
    )
    if net is None and comp_id and pin_num:
        net = pad_net_by_pin.get((comp_id, pin_num))
    if net is None:
        net = str(raw_pad.get("netName", "") or "")

    raw_layer = int(raw_pad.get("layerId", 1) or 1)
    layer_id = _swap_layer_if_bottom(raw_layer, is_bottom)

    lx = float(raw_pad.get("centerX", 0.0) or 0.0) * MIL_TO_MM
    ly = float(raw_pad.get("centerY", 0.0) or 0.0) * MIL_TO_MM
    bx, by = _transform_point(lx, ly, comp_x, comp_y, comp_angle, mirror_x=is_bottom)

    pad_angle = float(raw_pad.get("padAngle", 0.0) or 0.0)
    # Mirror X negates local pad rotation on bottom layer; never double-add relativeAngle.
    total_angle = ((comp_angle - pad_angle) if is_bottom else (comp_angle + pad_angle)) % 360.0

    default_pad = raw_pad.get("defaultPad") or {}
    shape = str(default_pad.get("padType", "RECT") or "RECT").upper()

    width = float(default_pad.get("width", 0.0) or 0.0) * MIL_TO_MM
    height = float(default_pad.get("height", 0.0) or 0.0) * MIL_TO_MM
    corner_radius = float(default_pad.get("radius", 0.0) or 0.0) * MIL_TO_MM
    polygon_pts: List[Point2D] = []

    if shape == "POLYGON":
        rings = parse_eda_path(default_pad.get("path"), MIL_TO_MM)
        if rings:
            local_ring = rings[0]
            # Detect whether polygon vertices are absolute in footprint coordinates
            # around (lx, ly) or defined relative to (0, 0).
            unique_pts = local_ring[:-1] if _is_ring_closed(local_ring) and len(local_ring) > 1 else local_ring
            if unique_pts:
                gx = sum(p[0] for p in unique_pts) / len(unique_pts)
                gy = sum(p[1] for p in unique_pts) / len(unique_pts)
                xs = [p[0] for p in unique_pts]
                ys = [p[1] for p in unique_pts]
                span_x = max(xs) - min(xs)
                span_y = max(ys) - min(ys)
                span = max(span_x, span_y)

                center_mag = math.hypot(lx, ly)
                dist_origin = math.hypot(gx, gy)
                dist_center = math.hypot(gx - lx, gy - ly)

                if (
                    center_mag > max(0.05, 0.25 * span)
                    and dist_origin < dist_center
                    and dist_origin <= max(0.5, 0.35 * span)
                ):
                    adjusted_ring: List[Point2D] = []
                    for px, py in local_ring:
                        rx, ry = _rotate_2d(px, py, pad_angle)
                        adjusted_ring.append((lx + rx, ly + ry))
                    local_ring = adjusted_ring

                if width <= 1e-9:
                    width = span_x
                if height <= 1e-9:
                    height = span_y

            polygon_pts = [
                _transform_point(px, py, comp_x, comp_y, comp_angle, mirror_x=is_bottom)
                for px, py in local_ring
            ]

    hole = raw_pad.get("hole") or {}
    hole_diameter = float(hole.get("width", 0.0) or 0.0) * MIL_TO_MM
    hole_height = float(hole.get("height", 0.0) or 0.0) * MIL_TO_MM
    plated = bool(raw_pad.get("plated", True))

    top_solder = _opt_mil_to_mm(raw_pad.get("topSolderExpansion"))
    bot_solder = _opt_mil_to_mm(raw_pad.get("bottomSolderExpansion"))
    top_paste = _opt_mil_to_mm(raw_pad.get("topPasteExpansion"))
    bot_paste = _opt_mil_to_mm(raw_pad.get("bottomPasteExpansion"))

    if is_bottom:
        top_solder, bot_solder = bot_solder, top_solder
        top_paste, bot_paste = bot_paste, top_paste

    return Pad(
        pad_id=pad_id,
        component_id=comp_id,
        designator=designator,
        pin_num=pin_num,
        net=net,
        layer_id=layer_id,
        cx=bx,
        cy=by,
        shape=shape,
        width=width,
        height=height,
        angle=total_angle,
        corner_radius=corner_radius,
        hole_diameter=hole_diameter,
        hole_height=hole_height,
        plated=plated,
        top_solder_expansion=top_solder,
        bot_solder_expansion=bot_solder,
        top_paste_expansion=top_paste,
        bot_paste_expansion=bot_paste,
        polygon_pts=polygon_pts,
        is_epad=False,
    )


def _flag_epads(comp_pads: List[Pad]) -> None:
    """Heuristically flag exposed/thermal pads (EPADs) on a component."""
    if not comp_pads:
        return

    areas = [_pad_area_mm2(p) for p in comp_pads]
    smd_areas = [a for p, a in zip(comp_pads, areas) if p.is_smd]
    max_smd_area = max(smd_areas) if smd_areas else 0.0
    largest_smd_count = sum(1 for a in smd_areas if a >= max_smd_area - 1e-6)
    pad_count = len(comp_pads)
    pad_count_str = str(pad_count)

    for pad, area in zip(comp_pads, areas):
        if pad.pin_num.upper() in _EPAD_PIN_NAMES:
            pad.is_epad = True
            continue
        if (
            pad_count >= 8
            and largest_smd_count == 1
            and pad.is_smd
            and area >= 1.5
            and area >= max_smd_area - 1e-6
            and (pad.net.upper() in _EPAD_GND_NETS or pad.pin_num == pad_count_str)
        ):
            pad.is_epad = True


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def parse_eprj3(
    path: Union[str, Path],
    esch_paths: Optional[List[Union[str, Path]]] = None,
) -> BoardModel:
    """Parse an EasyEDA Pro project (``.epcb2``, ``.eprj3``, or project directory)
    into a unified millimeter-normalized ``BoardModel``.
    """
    epcb_path, discovered_esch = discover_project_files(path)
    resolved_esch: List[Path] = (
        [Path(p).resolve() for p in esch_paths]
        if esch_paths is not None
        else discovered_esch
    )

    epcb_sections = parse_doc_sections(epcb_path)
    epcb_footprints = _extract_footprints(epcb_sections, source_file="epcb2")

    # Map DEVICE uuid -> META title and META attributes from .epcb2
    device_titles: Dict[str, str] = {}
    epcb_device_attrs: Dict[str, Dict[str, Any]] = {}
    for sec in epcb_sections:
        if sec.get("doc_type") == "DEVICE" and sec.get("uuid"):
            meta = sec.get("meta") or {}
            title = str(meta.get("title", "") or "")
            if title:
                device_titles[sec["uuid"]] = title
            attrs = meta.get("attributes") if isinstance(meta.get("attributes"), dict) else {}
            if attrs:
                epcb_device_attrs[sec["uuid"]] = attrs

    # Extract embedded FOOTPRINT definitions and lightweight component semantics from sibling .esch2 files
    esch_footprints: Dict[str, FootprintDef] = {}
    esch_sections_all: List[Dict[str, Any]] = []
    for esch_file in resolved_esch:
        if not esch_file.exists():
            continue
        esch_sections = parse_doc_sections(esch_file)
        esch_footprints.update(_extract_footprints(esch_sections, source_file="esch2"))
        esch_sections_all.extend(esch_sections)

    esch_comp_semantics = _extract_esch_component_semantics(esch_sections_all, epcb_device_attrs)

    # Locate the PCB DOCHEAD section
    pcb_section: Optional[Dict[str, Any]] = None
    for sec in epcb_sections:
        if sec.get("doc_type") == "PCB":
            pcb_section = sec
            break
    if pcb_section is None:
        raise ValueError(f"No PCB DOCHEAD section found in {epcb_path}")

    pcb_meta = pcb_section.get("meta") or {}
    board_title = str(pcb_meta.get("title", "") or epcb_path.stem)
    by_type: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = pcb_section.get("by_type") or {}

    board = BoardModel(
        title=board_title,
        epcb_path=str(epcb_path),
        esch_paths=[str(p) for p in resolved_esch],
        epcb_footprints=epcb_footprints,
        esch_footprints=esch_footprints,
    )

    net_set: set[str] = set()

    # 1. Layers
    for head, body in by_type.get("LAYER", []):
        if not isinstance(body, dict):
            continue
        parsed_id = _parse_json_id(str(head.get("id", "")))
        layer_id: Optional[int] = None
        if parsed_id and len(parsed_id) >= 2:
            try:
                layer_id = int(parsed_id[1])
            except (TypeError, ValueError):
                layer_id = None
        if layer_id is None:
            continue
        board.layers[layer_id] = LayerDef(
            layer_id=layer_id,
            layer_type=str(body.get("layerType", "") or ""),
            layer_name=str(body.get("layerName", "") or ""),
            active_color=str(body.get("activeColor", "#cccccc") or "#cccccc"),
            use=bool(body.get("use", True)),
            show=bool(body.get("show", True)),
        )

    # 2. Declared NET records
    for head, _body in by_type.get("NET", []):
        parsed_id = _parse_json_id(str(head.get("id", "")))
        if parsed_id and len(parsed_id) >= 2 and parsed_id[1]:
            net_set.add(str(parsed_id[1]))

    # 3. Index PAD_NET records: id = '["PAD_NET","<comp_id>","<pin_num>","<pad_elem_id>"]'
    pad_net_by_elem: Dict[Tuple[str, str], str] = {}
    pad_net_by_pin: Dict[Tuple[str, str], str] = {}
    for head, body in by_type.get("PAD_NET", []):
        if not isinstance(body, dict):
            continue
        pad_net = str(body.get("padNet", "") or "")
        parsed_id = _parse_json_id(str(head.get("id", "")))
        if not parsed_id or len(parsed_id) < 3:
            continue
        comp_id = str(parsed_id[1])
        pin_num = str(parsed_id[2])
        if pin_num:
            pad_net_by_pin[(comp_id, pin_num)] = pad_net
        if len(parsed_id) >= 4 and parsed_id[3]:
            pad_net_by_elem[(comp_id, str(parsed_id[3]))] = pad_net
        if pad_net:
            net_set.add(pad_net)

    # 4. Group PCB ATTR records by parentId
    attrs_by_parent: Dict[str, Dict[str, str]] = {}
    all_attr_records: List[Tuple[Dict[str, Any], Dict[str, Any]]] = by_type.get("ATTR", [])
    for _head, body in all_attr_records:
        if not isinstance(body, dict):
            continue
        parent_id = str(body.get("parentId", "") or "")
        key = str(body.get("key", "") or "")
        val = "" if body.get("value") is None else str(body.get("value"))
        if parent_id and key:
            attrs_by_parent.setdefault(parent_id, {})[key] = val

    # 5. Expand COMPONENTs and their embedded FOOTPRINT primitives
    comp_id_to_designator: Dict[str, str] = {}
    for head, body in by_type.get("COMPONENT", []):
        if not isinstance(body, dict):
            continue
        comp_id = str(head.get("id", ""))
        inline_attrs = body.get("attrs") if isinstance(body.get("attrs"), dict) else {}
        linked_attrs = attrs_by_parent.get(comp_id, {})

        designator = linked_attrs.get("Designator") or str(inline_attrs.get("Designator", "") or "")
        if not designator:
            designator = comp_id

        fp_uuid = linked_attrs.get("Footprint") or str(inline_attrs.get("Footprint", "") or "")
        device_uuid = linked_attrs.get("Device") or str(inline_attrs.get("Device", "") or "")

        device_name = linked_attrs.get("Name") or str(inline_attrs.get("Name", "") or "")
        if not device_name and inline_attrs.get("DeviceName"):
            raw_dn = inline_attrs["DeviceName"]
            if isinstance(raw_dn, str) and raw_dn.startswith("{"):
                try:
                    dn_obj = json.loads(raw_dn)
                    if isinstance(dn_obj, dict):
                        device_name = str(dn_obj.get("name", "") or "")
                except json.JSONDecodeError:
                    device_name = raw_dn
            else:
                device_name = str(raw_dn)
        if not device_name and device_uuid:
            device_name = device_titles.get(device_uuid, "")

        comp_layer = int(body.get("layerId", 1) or 1)
        is_bottom = comp_layer == 2
        comp_x = float(body.get("x", 0.0) or 0.0) * MIL_TO_MM
        comp_y = float(body.get("y", 0.0) or 0.0) * MIL_TO_MM
        comp_angle = float(body.get("angle", 0.0) or 0.0)

        fp_def = epcb_footprints.get(fp_uuid) or esch_footprints.get(fp_uuid)
        fp_name = fp_def.title if fp_def else ""

        comp_key = designator
        if comp_key in board.components:
            comp_key = f"{designator}_{comp_id}"
        comp_id_to_designator[comp_id] = comp_key

        comp_pads: List[Pad] = []
        comp_bbox: Optional[BBox] = None

        if fp_def is not None:
            # 5a. Pads
            for raw_pad in fp_def.raw_pads:
                pad = _build_pad(
                    raw_pad=raw_pad,
                    comp_id=comp_id,
                    designator=comp_key,
                    comp_x=comp_x,
                    comp_y=comp_y,
                    comp_angle=comp_angle,
                    is_bottom=is_bottom,
                    pad_net_by_elem=pad_net_by_elem,
                    pad_net_by_pin=pad_net_by_pin,
                )
                comp_pads.append(pad)
                board.pads.append(pad)
                if pad.net:
                    net_set.add(pad.net)
                comp_bbox = _merge_bbox(comp_bbox, _pad_bbox(pad))

            _flag_epads(comp_pads)

            # 5b. Footprint FILLs (custom paste windows, wrong-layer GTA paste, copper shapes, etc.)
            for raw_fill in fp_def.raw_fills:
                fill_layer = _swap_layer_if_bottom(int(raw_fill.get("layerId", 1) or 1), is_bottom)
                local_rings = parse_eda_path(raw_fill.get("path"), MIL_TO_MM)
                if not local_rings:
                    continue
                board_rings = [
                    [
                        _transform_point(px, py, comp_x, comp_y, comp_angle, mirror_x=is_bottom)
                        for px, py in ring
                    ]
                    for ring in local_rings
                ]
                fill_net = str(raw_fill.get("netName", "") or "")
                if fill_net:
                    net_set.add(fill_net)
                fill_obj = FillPolygon(
                    fill_id=f"{comp_id}:{raw_fill.get('_id', '')}",
                    layer_id=fill_layer,
                    net=fill_net,
                    rings=board_rings,
                    fill_style=str(raw_fill.get("fillStyle", "SOLID") or "SOLID"),
                    source_component=comp_key,
                    source_footprint_uuid=fp_uuid,
                )
                board.fills.append(fill_obj)
                if fill_layer in _COMP_BBOX_LAYERS:
                    for ring in board_rings:
                        comp_bbox = _merge_bbox(comp_bbox, _points_bbox(ring))

            # 5c. Footprint POLYs (silkscreen, assembly, courtyard, etc.)
            for raw_poly in fp_def.raw_polys:
                poly_layer = _swap_layer_if_bottom(int(raw_poly.get("layerId", 3) or 3), is_bottom)
                local_paths = parse_eda_path(raw_poly.get("path"), MIL_TO_MM)
                width = float(raw_poly.get("width", 0.0) or 0.0) * MIL_TO_MM
                poly_net = str(raw_poly.get("netName", "") or "")
                base_id = f"{comp_id}:{raw_poly.get('_id', '')}"
                for sub_idx, local_pts in enumerate(local_paths):
                    board_pts = [
                        _transform_point(px, py, comp_x, comp_y, comp_angle, mirror_x=is_bottom)
                        for px, py in local_pts
                    ]
                    pid = base_id if len(local_paths) == 1 else f"{base_id}#{sub_idx}"
                    board.polys.append(
                        PolyStroke(
                            poly_id=pid,
                            layer_id=poly_layer,
                            net=poly_net,
                            width=width,
                            points=board_pts,
                            closed=_is_ring_closed(board_pts),
                            source_component=comp_key,
                            source_footprint_uuid=fp_uuid,
                        )
                    )
                    if poly_layer in _COMP_BBOX_LAYERS:
                        comp_bbox = _merge_bbox(comp_bbox, _points_bbox(board_pts))

            # 5d. Footprint LINEs
            for raw_line in fp_def.raw_lines:
                line_layer = _swap_layer_if_bottom(int(raw_line.get("layerId", 3) or 3), is_bottom)
                p1 = _transform_point(
                    float(raw_line.get("startX", 0.0) or 0.0) * MIL_TO_MM,
                    float(raw_line.get("startY", 0.0) or 0.0) * MIL_TO_MM,
                    comp_x,
                    comp_y,
                    comp_angle,
                    mirror_x=is_bottom,
                )
                p2 = _transform_point(
                    float(raw_line.get("endX", 0.0) or 0.0) * MIL_TO_MM,
                    float(raw_line.get("endY", 0.0) or 0.0) * MIL_TO_MM,
                    comp_x,
                    comp_y,
                    comp_angle,
                    mirror_x=is_bottom,
                )
                line_width = float(raw_line.get("width", 0.0) or 0.0) * MIL_TO_MM
                line_net = str(raw_line.get("netName", "") or "")
                lid = f"{comp_id}:{raw_line.get('_id', '')}"
                if line_layer in (1, 2):
                    board.tracks.append(
                        Track(
                            track_id=lid,
                            layer_id=line_layer,
                            net=line_net,
                            x1=p1[0],
                            y1=p1[1],
                            x2=p2[0],
                            y2=p2[1],
                            width=line_width,
                        )
                    )
                else:
                    board.polys.append(
                        PolyStroke(
                            poly_id=lid,
                            layer_id=line_layer,
                            net=line_net,
                            width=line_width,
                            points=[p1, p2],
                            closed=False,
                            source_component=comp_key,
                            source_footprint_uuid=fp_uuid,
                        )
                    )
                if line_layer in _COMP_BBOX_LAYERS:
                    comp_bbox = _merge_bbox(comp_bbox, _points_bbox((p1, p2)))

            # 5e. Footprint STRINGs
            for raw_str in fp_def.raw_strings:
                text_val = str(raw_str.get("text", "") or "")
                if not text_val:
                    continue
                str_layer = _swap_layer_if_bottom(int(raw_str.get("layerId", 3) or 3), is_bottom)
                tx, ty = _transform_point(
                    float(raw_str.get("x", 0.0) or 0.0) * MIL_TO_MM,
                    float(raw_str.get("y", 0.0) or 0.0) * MIL_TO_MM,
                    comp_x,
                    comp_y,
                    comp_angle,
                    mirror_x=is_bottom,
                )
                raw_ang = float(raw_str.get("angle", 0.0) or 0.0)
                board.texts.append(
                    TextItem(
                        text_id=f"{comp_id}:{raw_str.get('_id', '')}",
                        layer_id=str_layer,
                        text=text_val,
                        x=tx,
                        y=ty,
                        font_size=float(raw_str.get("fontSize", 0.0) or 0.0) * MIL_TO_MM,
                        stroke_width=float(raw_str.get("strokeWidth", 0.0) or 0.0) * MIL_TO_MM,
                        angle=(comp_angle + raw_ang) % 360.0,
                        parent_component=comp_key,
                        key="",
                        visible=True,
                    )
                )

        if comp_bbox is None:
            comp_bbox = (comp_x, comp_y, comp_x, comp_y)

        add_into_bom, is_dnp = _parse_bom_and_dnp_flags(inline_attrs, linked_attrs, device_name)

        sch_sem = esch_comp_semantics.get(designator.upper()) or {}
        pcb_dev_attrs = epcb_device_attrs.get(device_uuid, {}) if device_uuid else {}
        comp_value = str(sch_sem.get("value") or "") or _pick_first_semantic(
            (linked_attrs, inline_attrs, pcb_dev_attrs),
            ("Value", "value"),
        )
        comp_mpn = str(sch_sem.get("mpn") or "") or _pick_first_semantic(
            (linked_attrs, inline_attrs, pcb_dev_attrs),
            ("Manufacturer Part", "MPN", "Part Number", "Supplier Part"),
        )
        comp_pin_names: Dict[str, str] = dict(sch_sem.get("pin_names") or {})
        if comp_pin_names:
            for pad in comp_pads:
                pname = comp_pin_names.get(pad.pin_num, "")
                if pname:
                    pad.pin_name = pname

        board.components[comp_key] = Component(
            comp_id=comp_id,
            designator=comp_key,
            footprint_uuid=fp_uuid,
            footprint_name=fp_name,
            device_name=device_name,
            layer_id=comp_layer,
            x=comp_x,
            y=comp_y,
            angle=comp_angle,
            pads=comp_pads,
            bbox=comp_bbox,
            add_into_bom=add_into_bom,
            dnp=is_dnp,
            value=comp_value,
            mpn=comp_mpn,
            pin_names=comp_pin_names,
        )

    # 6. Standalone board-level PADs (if present)
    for head, body in by_type.get("PAD", []):
        if not isinstance(body, dict):
            continue
        raw_pad = dict(body)
        raw_pad["_id"] = str(head.get("id", ""))
        pad = _build_pad(
            raw_pad=raw_pad,
            comp_id="",
            designator="",
            comp_x=0.0,
            comp_y=0.0,
            comp_angle=0.0,
            is_bottom=False,
            pad_net_by_elem=pad_net_by_elem,
            pad_net_by_pin=pad_net_by_pin,
        )
        board.pads.append(pad)
        if pad.net:
            net_set.add(pad.net)

    # 7. Board-level LINE -> Track
    for head, body in by_type.get("LINE", []):
        if not isinstance(body, dict):
            continue
        net = str(body.get("netName", "") or "")
        if net:
            net_set.add(net)
        board.tracks.append(
            Track(
                track_id=str(head.get("id", "")),
                layer_id=int(body.get("layerId", 1) or 1),
                net=net,
                x1=float(body.get("startX", 0.0) or 0.0) * MIL_TO_MM,
                y1=float(body.get("startY", 0.0) or 0.0) * MIL_TO_MM,
                x2=float(body.get("endX", 0.0) or 0.0) * MIL_TO_MM,
                y2=float(body.get("endY", 0.0) or 0.0) * MIL_TO_MM,
                width=float(body.get("width", 0.0) or 0.0) * MIL_TO_MM,
            )
        )

    # 8. Board-level VIA -> Via
    for head, body in by_type.get("VIA", []):
        if not isinstance(body, dict):
            continue
        net = str(body.get("netName", "") or "")
        if net:
            net_set.add(net)
        board.vias.append(
            Via(
                via_id=str(head.get("id", "")),
                net=net,
                cx=float(body.get("centerX", 0.0) or 0.0) * MIL_TO_MM,
                cy=float(body.get("centerY", 0.0) or 0.0) * MIL_TO_MM,
                outer_diameter=float(body.get("viaDiameter", 0.0) or 0.0) * MIL_TO_MM,
                hole_diameter=float(body.get("holeDiameter", 0.0) or 0.0) * MIL_TO_MM,
                top_solder_expansion=_opt_mil_to_mm(body.get("topSolderExpansion")),
                bot_solder_expansion=_opt_mil_to_mm(body.get("bottomSolderExpansion")),
            )
        )

    # 9. Board-level POLY -> PolyStroke (+ board_outline / stiffener_outlines on L14/L58/L59)
    seen_stiffener_keys: set[Tuple[Tuple[float, float], ...]] = set()

    def _add_stiffener_ring(ring: List[Point2D]) -> None:
        if len(ring) < 2:
            return
        k = _ring_dedup_key(ring)
        if k and k not in seen_stiffener_keys:
            seen_stiffener_keys.add(k)
            board.stiffener_outlines.append(ring)

    for head, body in by_type.get("POLY", []):
        if not isinstance(body, dict):
            continue
        poly_id = str(head.get("id", ""))
        layer_id = int(body.get("layerId", 3) or 3)
        net = str(body.get("netName", "") or "")
        if net:
            net_set.add(net)
        width = float(body.get("width", 0.0) or 0.0) * MIL_TO_MM
        paths = parse_eda_path(body.get("path"), MIL_TO_MM)
        for sub_idx, pts in enumerate(paths):
            pid = poly_id if len(paths) == 1 else f"{poly_id}#{sub_idx}"
            board.polys.append(
                PolyStroke(
                    poly_id=pid,
                    layer_id=layer_id,
                    net=net,
                    width=width,
                    points=pts,
                    closed=_is_ring_closed(pts),
                    source_component="",
                    source_footprint_uuid="",
                )
            )
            if layer_id == 11:
                board.board_outline.append(pts)
            elif layer_id in (14, 58, 59):
                _add_stiffener_ring(pts)

    # 10. Board-level FILL -> FillPolygon (+ stiffener_outlines on L14/L58/L59)
    for head, body in by_type.get("FILL", []):
        if not isinstance(body, dict):
            continue
        layer_id = int(body.get("layerId", 1) or 1)
        net = str(body.get("netName", "") or "")
        if net:
            net_set.add(net)
        rings = parse_eda_path(body.get("path"), MIL_TO_MM)
        if not rings:
            continue
        board.fills.append(
            FillPolygon(
                fill_id=str(head.get("id", "")),
                layer_id=layer_id,
                net=net,
                rings=rings,
                fill_style=str(body.get("fillStyle", "SOLID") or "SOLID"),
                source_component="",
                source_footprint_uuid="",
            )
        )
        if layer_id in (14, 58, 59):
            for ring in rings:
                _add_stiffener_ring(ring)

    # 11. Board-level STRING & visible ATTR -> TextItem
    for head, body in by_type.get("STRING", []):
        if not isinstance(body, dict):
            continue
        text_val = str(body.get("text", "") or "")
        if not text_val:
            continue
        board.texts.append(
            TextItem(
                text_id=str(head.get("id", "")),
                layer_id=int(body.get("layerId", 3) or 3),
                text=text_val,
                x=float(body.get("x", 0.0) or 0.0) * MIL_TO_MM,
                y=float(body.get("y", 0.0) or 0.0) * MIL_TO_MM,
                font_size=float(body.get("fontSize", 0.0) or 0.0) * MIL_TO_MM,
                stroke_width=float(body.get("strokeWidth", 0.0) or 0.0) * MIL_TO_MM,
                angle=float(body.get("angle", 0.0) or 0.0),
                parent_component="",
                key="",
                visible=True,
            )
        )

    for head, body in all_attr_records:
        if not isinstance(body, dict):
            continue
        key_vis = bool(body.get("keyVisible", False))
        val_vis = bool(body.get("valueVisible", False))
        if not (key_vis or val_vis):
            continue
        raw_x = body.get("x")
        raw_y = body.get("y")
        if raw_x is None or raw_y is None:
            continue
        attr_key = str(body.get("key", "") or "")
        attr_val = "" if body.get("value") is None else str(body.get("value"))
        if key_vis and val_vis:
            text_val = f"{attr_key}={attr_val}"
        elif val_vis:
            text_val = attr_val
        else:
            text_val = attr_key
        if not text_val:
            continue
        parent_id = str(body.get("parentId", "") or "")
        parent_desig = comp_id_to_designator.get(parent_id, parent_id)
        board.texts.append(
            TextItem(
                text_id=str(head.get("id", "")),
                layer_id=int(body.get("layerId", 3) or 3),
                text=text_val,
                x=float(raw_x) * MIL_TO_MM,
                y=float(raw_y) * MIL_TO_MM,
                font_size=float(body.get("fontSize", 0.0) or 0.0) * MIL_TO_MM,
                stroke_width=float(body.get("strokeWidth", 0.0) or 0.0) * MIL_TO_MM,
                angle=float(body.get("angle", 0.0) or 0.0),
                parent_component=parent_desig,
                key=attr_key,
                visible=True,
            )
        )

    # 12. POUR + POURED -> PourRegion
    # Live POUR boundaries are in 1 mil; POURED.pourFill[].path are in 10 mil!
    live_pours: Dict[str, PourRegion] = {}
    for head, body in by_type.get("POUR", []):
        if not isinstance(body, dict):
            continue
        pour_id = str(head.get("id", ""))
        net = str(body.get("netName", "") or "")
        if net:
            net_set.add(net)
        boundary_rings = parse_eda_path(body.get("path"), MIL_TO_MM)
        boundary = boundary_rings[0] if boundary_rings else []
        region = PourRegion(
            pour_id=pour_id,
            name=str(body.get("name", "") or ""),
            layer_id=int(body.get("layerId", 1) or 1),
            net=net,
            boundary=boundary,
            filled_polygons=[],
        )
        live_pours[pour_id] = region
        board.pours.append(region)

    for head, body in by_type.get("POURED", []):
        if not isinstance(body, dict):
            continue
        parsed_id = _parse_json_id(str(head.get("id", "")))
        if not parsed_id or len(parsed_id) < 2:
            continue
        pour_id = str(parsed_id[1])
        # Ignore orphaned POURED records belonging to deleted POURs
        target_pour = live_pours.get(pour_id)
        if target_pour is None:
            continue
        for fill_entry in body.get("pourFill") or []:
            if not isinstance(fill_entry, dict):
                continue
            raw_path = fill_entry.get("path")
            if not raw_path:
                continue
            rings = parse_eda_path(raw_path, TEN_MIL_TO_MM)
            if rings:
                target_pour.filled_polygons.append(rings)

    # 13. REGION -> KeepoutRegion
    for head, body in by_type.get("REGION", []):
        if not isinstance(body, dict):
            continue
        region_id = str(head.get("id", ""))
        name = str(body.get("name", "") or "")
        layer_id = int(body.get("layerId", 1) or 1)
        prohibit_raw = body.get("prohibitType") or []
        prohibit_types = [str(x) for x in prohibit_raw if x is not None]
        rings = parse_eda_path(body.get("path"), MIL_TO_MM)
        for sub_idx, pts in enumerate(rings):
            rid = region_id if len(rings) == 1 else f"{region_id}#{sub_idx}"
            board.keepouts.append(
                KeepoutRegion(
                    region_id=rid,
                    name=name,
                    layer_id=layer_id,
                    prohibit_types=prohibit_types,
                    points=pts,
                )
            )

    # 13b. RULE -> DesignRules (inherited solder/paste expansions, min track/via/clearance)
    dr = DesignRules()
    for head, body in by_type.get("RULE", []):
        if not isinstance(body, dict):
            continue
        parsed_id = _parse_json_id(str(head.get("id", "")))
        rule_kind = str(parsed_id[1]).upper() if (parsed_id and len(parsed_id) >= 2) else ""
        rule_name = str(parsed_id[2]) if (parsed_id and len(parsed_id) >= 3) else str(head.get("id", ""))
        ctx = body.get("ruleContext") if isinstance(body.get("ruleContext"), dict) else {}
        dr.raw_rules[f"{rule_kind}:{rule_name}"] = ctx

        def _rule_mil_to_mm(val: Any) -> Optional[float]:
            if val is None or isinstance(val, bool):
                return None
            try:
                return float(val) * MIL_TO_MM
            except (TypeError, ValueError):
                return None

        if rule_kind == "SOLDER":
            if dr.solder_pad_top_expan_mm is None:
                dr.solder_pad_top_expan_mm = _rule_mil_to_mm(ctx.get("padTopExpan"))
            if dr.solder_pad_bot_expan_mm is None:
                dr.solder_pad_bot_expan_mm = _rule_mil_to_mm(ctx.get("padBotExpan"))
            if dr.solder_via_top_expan_mm is None:
                dr.solder_via_top_expan_mm = _rule_mil_to_mm(ctx.get("viaTopExpan"))
            if dr.solder_via_bot_expan_mm is None:
                dr.solder_via_bot_expan_mm = _rule_mil_to_mm(ctx.get("viaBotExpan"))
        elif rule_kind == "PASTE":
            if dr.paste_pad_top_expan_mm is None:
                dr.paste_pad_top_expan_mm = _rule_mil_to_mm(ctx.get("padTopExpan"))
            if dr.paste_pad_bot_expan_mm is None:
                dr.paste_pad_bot_expan_mm = _rule_mil_to_mm(ctx.get("padBotExpan"))
        elif rule_kind == "TRACK":
            trk_obj = ctx.get("track") if isinstance(ctx.get("track"), dict) else {}
            for row in trk_obj.get("content") or []:
                if isinstance(row, dict):
                    mv = _rule_mil_to_mm(row.get("stroMin"))
                    if mv is not None and mv > 0:
                        dr.min_track_width_mm = mv if dr.min_track_width_mm is None else min(dr.min_track_width_mm, mv)
        elif rule_kind == "RADIUS":
            mr = _rule_mil_to_mm(ctx.get("minRadius"))
            mi = _rule_mil_to_mm(ctx.get("minInner"))
            if mr is not None and mr > 0:
                dr.min_via_outer_radius_mm = mr
            if mi is not None and mi > 0:
                dr.min_via_hole_radius_mm = mi
        elif rule_kind == "OTHER":
            hc = _rule_mil_to_mm(ctx.get("holeClearance"))
            if hc is not None and hc > 0:
                dr.hole_clearance_mm = hc
        elif rule_kind == "SAFE":
            for entry in ctx.get("safeSpacing") or []:
                if isinstance(entry, dict):
                    for row in entry.get("content") or []:
                        if isinstance(row, list):
                            for val in row:
                                mv = _rule_mil_to_mm(val)
                                if mv is not None and mv > 0:
                                    dr.min_safe_spacing_mm = mv if dr.min_safe_spacing_mm is None else min(dr.min_safe_spacing_mm, mv)
    board.design_rules = dr

    board.nets = sorted(net_set)

    # 13c. Shift all board-space coordinates by PCB CANVAS (originX, originY) so .epcb2 aligns
    # identically with EasyEDA Pro Gerber, Excellon, and CPL exports (which are origin-relative).
    canvas_recs = by_type.get("CANVAS") or []
    if canvas_recs and isinstance(canvas_recs[-1][1], dict):
        c_body = canvas_recs[-1][1]
        ox_mm = float(c_body.get("originX", 0.0) or 0.0) * MIL_TO_MM
        oy_mm = float(c_body.get("originY", 0.0) or 0.0) * MIL_TO_MM
        if abs(ox_mm) > 1e-9 or abs(oy_mm) > 1e-9:
            def _sp(pts: List[Point2D]) -> List[Point2D]:
                return [(px - ox_mm, py - oy_mm) for px, py in pts]

            for comp in board.components.values():
                comp.x -= ox_mm
                comp.y -= oy_mm
                comp.bbox = (
                    comp.bbox[0] - ox_mm,
                    comp.bbox[1] - oy_mm,
                    comp.bbox[2] - ox_mm,
                    comp.bbox[3] - oy_mm,
                )
            for pad in board.pads:
                pad.cx -= ox_mm
                pad.cy -= oy_mm
                if pad.polygon_pts:
                    pad.polygon_pts = _sp(pad.polygon_pts)
            for trk in board.tracks:
                trk.x1 -= ox_mm
                trk.y1 -= oy_mm
                trk.x2 -= ox_mm
                trk.y2 -= oy_mm
            for via in board.vias:
                via.cx -= ox_mm
                via.cy -= oy_mm
            for poly in board.polys:
                poly.points = _sp(poly.points)
            for fill in board.fills:
                fill.rings = [_sp(r) for r in fill.rings]
            for txt in board.texts:
                txt.x -= ox_mm
                txt.y -= oy_mm
            for pour in board.pours:
                pour.boundary = _sp(pour.boundary)
                pour.filled_polygons = [[_sp(r) for r in poly_rings] for poly_rings in pour.filled_polygons]
            for ko in board.keepouts:
                ko.points = _sp(ko.points)
            board.board_outline = [_sp(r) for r in board.board_outline]
            board.stiffener_outlines = [_sp(r) for r in board.stiffener_outlines]

    # 14. Board bounding box (prefer board_outline if non-empty, else union of primitives)
    outline_bbox: Optional[BBox] = None
    for ring in board.board_outline:
        outline_bbox = _merge_bbox(outline_bbox, _points_bbox(ring))

    if outline_bbox is not None:
        board.bbox = outline_bbox
    else:
        union_bbox: Optional[BBox] = None
        for pad in board.pads:
            union_bbox = _merge_bbox(union_bbox, _pad_bbox(pad))
        for trk in board.tracks:
            hw = trk.width * 0.5
            union_bbox = _merge_bbox(
                union_bbox,
                (
                    min(trk.x1, trk.x2) - hw,
                    min(trk.y1, trk.y2) - hw,
                    max(trk.x1, trk.x2) + hw,
                    max(trk.y1, trk.y2) + hw,
                ),
            )
        for via in board.vias:
            r = via.outer_diameter * 0.5
            union_bbox = _merge_bbox(union_bbox, (via.cx - r, via.cy - r, via.cx + r, via.cy + r))
        for poly in board.polys:
            union_bbox = _merge_bbox(union_bbox, _points_bbox(poly.points))
        for fill in board.fills:
            for ring in fill.rings:
                union_bbox = _merge_bbox(union_bbox, _points_bbox(ring))
        for pour in board.pours:
            union_bbox = _merge_bbox(union_bbox, _points_bbox(pour.boundary))
        for ko in board.keepouts:
            union_bbox = _merge_bbox(union_bbox, _points_bbox(ko.points))
        if union_bbox is not None:
            board.bbox = union_bbox

    return board
