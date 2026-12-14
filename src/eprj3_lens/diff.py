"""Pure read-only deterministic cross-revision diff primitive for eprj3-lens.

Compares Revision A vs Revision B across:
  - `.epcb2` / `.eprj3` semantic IR:
      * components (added, removed, moved, rotated, side_changed, package/device changed)
      * pads (added, removed, moved, resized, net/layer/expansion changed; grouped by component)
      * vias (added, removed, moved, drill/OD/net changed; annotated with nearest component <= 3 mm)
      * silkscreen (designator text position/angle diffs, footprint silkscreen primitive diffs like
        Pin-1 dots/arcs/strokes, standalone board silkscreen text/stroke/fill diffs)
  - Optional fabrication packs (`--gerber-a/b`, `--cpl-a/b`, `--bom-a/b`):
      * CPL row diffs (added, removed, XY shifts, rotation diffs, side changes)
      * BOM diffs (added, removed, part/footprint/comment diffs)
      * Per-layer Gerber/Excellon (`GTL/GBL/G1/G2/GTO/GBO/GTS/GBS/GTP/GBP/GKO/GME/DRL`) primitive
        counts, spatial hotspot bboxes, and explicit **source-vs-Gerber desync** diagnostics
        (`GERBER_ONLY_CHANGE` & `SOURCE_CHANGED_WITHOUT_GERBER_UPDATE`)
  - Ranked spatial hotspot clustering + automatic microscope visual rendering
    (`side_by_side`, `onion_diff`, or `both`, with auto per-side `--flip` for bottom hotspots
    and Gerber-source rendering for Gerber-only hotspots).
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from shapely.geometry import box
from shapely.strtree import STRtree

from .models import (
    BBox,
    BoardModel,
    Component,
    CplEntry,
    FabPack,
    FillPolygon,
    GerberLayer,
    GerberPrimitive,
    Pad,
    PolyStroke,
    TextItem,
    Via,
)
from .parsers import load_fab_pack, parse_eprj3
from .renderer import RenderOptions, render_board_view
from .spatial import expand_bbox, fill_to_polygon, pad_to_polygon, text_approx_bbox

GERBER_DIFF_ROLES: Tuple[str, ...] = (
    "GTL",
    "GBL",
    "G1",
    "G2",
    "GTO",
    "GBO",
    "GTS",
    "GBS",
    "GTP",
    "GBP",
    "GKO",
    "GME",
    "DRL",
)


def _norm_angle(deg: float) -> float:
    return float(deg) % 360.0


def _angle_delta(a_deg: float, b_deg: float) -> float:
    """Shortest signed angular difference (b - a) in (-180, 180]."""
    d = (float(b_deg) - float(a_deg) + 180.0) % 360.0 - 180.0
    if abs(d + 180.0) < 1e-6:
        return 180.0
    return d


def _natural_ref_key(ref: str) -> Tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]+)(\d+)(.*)$", (ref or "").strip())
    if m:
        return (m.group(1).upper(), int(m.group(2)), m.group(3).upper())
    return ((ref or "").strip().upper(), 0, "")


def _side_label(layer_id: int) -> str:
    return "BOT" if int(layer_id) == 2 else "TOP"


def _bbox_union(bboxes: Sequence[BBox]) -> BBox:
    return (
        min(b[0] for b in bboxes),
        min(b[1] for b in bboxes),
        max(b[2] for b in bboxes),
        max(b[3] for b in bboxes),
    )


def _point_to_bbox_dist(x: float, y: float, bb: BBox) -> float:
    dx = max(bb[0] - x, 0.0, x - bb[2])
    dy = max(bb[1] - y, 0.0, y - bb[3])
    return math.hypot(dx, dy)


def _bbox_gap(a: BBox, b: BBox) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def _nearest_component(
    board: BoardModel,
    x: float,
    y: float,
    *,
    max_dist_mm: float = 3.0,
    prefer_side: Optional[int] = None,
) -> Tuple[Optional[str], Optional[float]]:
    best_des: Optional[str] = None
    best_d = max_dist_mm + 1e-9
    for comp in board.components.values():
        if prefer_side is not None and int(comp.layer_id) != prefer_side:
            continue
        d = _point_to_bbox_dist(x, y, comp.bbox)
        if d < best_d or (abs(d - best_d) < 1e-6 and best_des is not None and _natural_ref_key(comp.designator) < _natural_ref_key(best_des)):
            best_d = d
            best_des = comp.designator
    if best_des is None and prefer_side is not None:
        return _nearest_component(board, x, y, max_dist_mm=max_dist_mm, prefer_side=None)
    if best_des is None or best_d > max_dist_mm:
        return None, None
    return best_des, round(best_d, 3)


def _components_near_bbox(board: BoardModel, bb: BBox, margin_mm: float = 1.5, limit: int = 8) -> List[str]:
    hits: List[Tuple[float, str]] = []
    for comp in board.components.values():
        g = _bbox_gap(bb, comp.bbox)
        if g <= margin_mm:
            hits.append((g, comp.designator))
    hits.sort(key=lambda item: (round(item[0], 3), _natural_ref_key(item[1])))
    return [d for _, d in hits[:limit]]


# ---------------------------------------------------------------------------
# 1. Component Diff
# ---------------------------------------------------------------------------

def _diff_components(board_a: BoardModel, board_b: BoardModel) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    keys_a = set(board_a.components.keys())
    keys_b = set(board_b.components.keys())
    added: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []
    moved: List[Dict[str, Any]] = []
    rotated: List[Dict[str, Any]] = []
    side_changed: List[Dict[str, Any]] = []
    metadata_changed: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []

    for des in sorted(keys_b - keys_a, key=_natural_ref_key):
        c = board_b.components[des]
        side = _side_label(c.layer_id)
        added.append(
            {
                "designator": des,
                "side": side,
                "device": c.device_name,
                "footprint": c.footprint_name,
                "x_mm": round(c.x, 3),
                "y_mm": round(c.y, 3),
                "angle_deg": round(_norm_angle(c.angle), 2),
                "pad_count": len(c.pads),
                "bbox_mm": [round(v, 3) for v in c.bbox],
            }
        )
        events.append({"bbox": c.bbox, "side": side, "components": {des}, "change_type": "component.added", "gerber_roles": {"GTL" if side == "TOP" else "GBL"}, "priority": 3})

    for des in sorted(keys_a - keys_b, key=_natural_ref_key):
        c = board_a.components[des]
        side = _side_label(c.layer_id)
        removed.append(
            {
                "designator": des,
                "side": side,
                "device": c.device_name,
                "footprint": c.footprint_name,
                "x_mm": round(c.x, 3),
                "y_mm": round(c.y, 3),
                "angle_deg": round(_norm_angle(c.angle), 2),
                "pad_count": len(c.pads),
                "bbox_mm": [round(v, 3) for v in c.bbox],
            }
        )
        events.append({"bbox": c.bbox, "side": side, "components": {des}, "change_type": "component.removed", "gerber_roles": {"GTL" if side == "TOP" else "GBL"}, "priority": 3})

    for des in sorted(keys_a & keys_b, key=_natural_ref_key):
        ca = board_a.components[des]
        cb = board_b.components[des]
        union_bb = _bbox_union([ca.bbox, cb.bbox])
        side_a, side_b = _side_label(ca.layer_id), _side_label(cb.layer_id)
        eff_side = side_b if side_a == side_b else "BOTH"

        dx = cb.x - ca.x
        dy = cb.y - ca.y
        dist = math.hypot(dx, dy)
        if dist > 0.01:
            moved.append(
                {
                    "designator": des,
                    "side": eff_side,
                    "dx_mm": round(dx, 3),
                    "dy_mm": round(dy, 3),
                    "dist_mm": round(dist, 3),
                    "xy_a_mm": [round(ca.x, 3), round(ca.y, 3)],
                    "xy_b_mm": [round(cb.x, 3), round(cb.y, 3)],
                    "bbox_mm": [round(v, 3) for v in union_bb],
                }
            )
            events.append({"bbox": union_bb, "side": eff_side, "components": {des}, "change_type": "component.moved", "gerber_roles": {"GTL" if eff_side == "TOP" else "GBL"}, "priority": 3})

        delta_ang = _angle_delta(ca.angle, cb.angle)
        if abs(delta_ang) > 0.1:
            rotated.append(
                {
                    "designator": des,
                    "side": eff_side,
                    "angle_a_deg": round(_norm_angle(ca.angle), 2),
                    "angle_b_deg": round(_norm_angle(cb.angle), 2),
                    "delta_deg": round(delta_ang, 2),
                    "xy_mm": [round(cb.x, 3), round(cb.y, 3)],
                    "bbox_mm": [round(v, 3) for v in union_bb],
                }
            )
            events.append({"bbox": union_bb, "side": eff_side, "components": {des}, "change_type": "component.rotated", "gerber_roles": {"GTL" if eff_side == "TOP" else "GBL"}, "priority": 4})

        if side_a != side_b:
            side_changed.append(
                {
                    "designator": des,
                    "side_a": side_a,
                    "side_b": side_b,
                    "xy_mm": [round(cb.x, 3), round(cb.y, 3)],
                    "bbox_mm": [round(v, 3) for v in union_bb],
                }
            )
            events.append({"bbox": union_bb, "side": "BOTH", "components": {des}, "change_type": "component.side_changed", "gerber_roles": {"GTL", "GBL"}, "priority": 4})

        if (ca.footprint_name != cb.footprint_name) or (ca.device_name != cb.device_name) or (ca.footprint_uuid != cb.footprint_uuid):
            metadata_changed.append(
                {
                    "designator": des,
                    "side": eff_side,
                    "footprint_a": ca.footprint_name,
                    "footprint_b": cb.footprint_name,
                    "device_a": ca.device_name,
                    "device_b": cb.device_name,
                    "footprint_uuid_changed": ca.footprint_uuid != cb.footprint_uuid,
                    "xy_mm": [round(cb.x, 3), round(cb.y, 3)],
                    "bbox_mm": [round(v, 3) for v in union_bb],
                }
            )
            events.append({"bbox": union_bb, "side": eff_side, "components": {des}, "change_type": "component.metadata_changed", "gerber_roles": {"GTL" if eff_side == "TOP" else "GBL"}, "priority": 2})

    return (
        {
            "counts": {
                "added": len(added),
                "removed": len(removed),
                "moved": len(moved),
                "rotated": len(rotated),
                "side_changed": len(side_changed),
                "metadata_changed": len(metadata_changed),
            },
            "added": added,
            "removed": removed,
            "moved": moved,
            "rotated": rotated,
            "side_changed": side_changed,
            "metadata_changed": metadata_changed,
        },
        events,
    )


# ---------------------------------------------------------------------------
# 2. Pad Diff (grouped by owning component)
# ---------------------------------------------------------------------------

def _group_pads(board: BoardModel) -> Dict[str, Dict[Tuple[str, int], Pad]]:
    grouped: Dict[str, List[Pad]] = {}
    for p in board.pads:
        owner = p.designator.strip() if p.designator else "<standalone>"
        grouped.setdefault(owner, []).append(p)
    out: Dict[str, Dict[Tuple[str, int], Pad]] = {}
    for owner, plist in grouped.items():
        plist_sorted = sorted(plist, key=lambda p: (str(p.pin_num), round(p.cx, 3), round(p.cy, 3), p.layer_id))
        pin_counts: Dict[str, int] = {}
        mapping: Dict[Tuple[str, int], Pad] = {}
        for p in plist_sorted:
            idx = pin_counts.get(p.pin_num, 0)
            pin_counts[p.pin_num] = idx + 1
            mapping[(p.pin_num, idx)] = p
        out[owner] = mapping
    return out


def _opt_diff(a: Optional[float], b: Optional[float], tol: float = 1e-3) -> bool:
    if a is None and b is None:
        return False
    if a is None or b is None:
        return True
    return abs(float(a) - float(b)) > tol


_LayerBoxes = Dict[str, Set[BBox]]


def _local_changes(source: _LayerBoxes, gerber: _LayerBoxes) -> List[Dict[str, Any]]:
    """Compare unclustered bounds. No proximity margin or implied one-to-one pairing."""
    def describe(items: Set[BBox], other: Set[BBox]) -> List[Dict[str, Any]]:
        tree = STRtree([box(*bb) for bb in other])
        rows = [
            {"bbox_mm": list(bb), "overlap": bool(tree.query(box(*bb)).size)}
            for bb in sorted(items)
        ]
        return sorted(rows, key=lambda row: row["overlap"])

    rows = []
    for layer in sorted(source.keys() & gerber.keys()):
        if source[layer] and gerber[layer]:
            src = describe(source[layer], gerber[layer])
            fab = describe(gerber[layer], source[layer])
            rows.append({
                "layer": layer, "overlap": any(row["overlap"] for row in src),
                "source_count": len(src), "gerber_count": len(fab), "source": src, "gerber": fab,
            })
    return rows


def _record_pad_bounds(local: _LayerBoxes, pad: Pad, roles: Set[str], bb: BBox) -> None:
    sides = {1: {"GTL", "GTS", "GTP"}, 2: {"GBL", "GBS", "GBP"},
             12: {"GTL", "GBL", "GTS", "GBS", "DRL"}}
    for role in roles & sides.get(pad.layer_id, set()):
        if role == "DRL":
            r = pad.hole_diameter / 2
            if r > 0:
                local[role].add((pad.cx - r, pad.cy - r, pad.cx + r, pad.cy + r))
        else:
            local[role].add(bb)


def _diff_pads(board_a: BoardModel, board_b: BoardModel, local: _LayerBoxes) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Set[str]]:
    pa_map = _group_pads(board_a)
    pb_map = _group_pads(board_b)
    owners = sorted(set(pa_map.keys()) | set(pb_map.keys()), key=_natural_ref_key)

    by_comp: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    counts = {"added": 0, "removed": 0, "moved": 0, "resized": 0, "net_changed": 0, "expansion_changed": 0, "layer_changed": 0}
    events: List[Dict[str, Any]] = []
    touched_gerber_roles: Set[str] = set()

    for owner in owners:
        ma = pa_map.get(owner, {})
        mb = pb_map.get(owner, {})
        comp_added: List[Dict[str, Any]] = []
        comp_removed: List[Dict[str, Any]] = []
        comp_mod: List[Dict[str, Any]] = []
        comp_bboxes: List[BBox] = []
        comp_sides: Set[str] = set()
        comp_roles: Set[str] = set()

        for key in sorted(set(mb.keys()) - set(ma.keys())):
            p = mb[key]
            counts["added"] += 1
            pb_bb = pad_to_polygon(p).bounds
            comp_bboxes.append(pb_bb)
            side = "BOTH" if p.layer_id == 12 else _side_label(p.layer_id)
            comp_sides.add(side)
            roles = {"GTL", "GBL", "GTS", "GBS", "DRL"} if p.layer_id == 12 else ({"GTL", "GTS", "GTP"} if p.layer_id == 1 else {"GBL", "GBS", "GBP"})
            comp_roles |= roles
            touched_gerber_roles |= roles
            _record_pad_bounds(local, p, roles, pb_bb)
            comp_added.append({"pin": p.pin_num, "net": p.net, "layer_id": p.layer_id, "xy_mm": [round(p.cx, 3), round(p.cy, 3)], "w_mm": round(p.width, 3), "h_mm": round(p.height, 3)})

        for key in sorted(set(ma.keys()) - set(mb.keys())):
            p = ma[key]
            counts["removed"] += 1
            pa_bb = pad_to_polygon(p).bounds
            comp_bboxes.append(pa_bb)
            side = "BOTH" if p.layer_id == 12 else _side_label(p.layer_id)
            comp_sides.add(side)
            roles = {"GTL", "GBL", "GTS", "GBS", "DRL"} if p.layer_id == 12 else ({"GTL", "GTS", "GTP"} if p.layer_id == 1 else {"GBL", "GBS", "GBP"})
            comp_roles |= roles
            touched_gerber_roles |= roles
            _record_pad_bounds(local, p, roles, pa_bb)
            comp_removed.append({"pin": p.pin_num, "net": p.net, "layer_id": p.layer_id, "xy_mm": [round(p.cx, 3), round(p.cy, 3)], "w_mm": round(p.width, 3), "h_mm": round(p.height, 3)})

        for key in sorted(set(ma.keys()) & set(mb.keys())):
            pa, pb = ma[key], mb[key]
            changes: List[str] = []
            detail: Dict[str, Any] = {"pin": pb.pin_num, "changes": changes}
            dist = math.hypot(pb.cx - pa.cx, pb.cy - pa.cy)
            if dist > 0.01:
                counts["moved"] += 1
                changes.append("moved")
                detail["dist_mm"] = round(dist, 3)
                detail["xy_a_mm"] = [round(pa.cx, 3), round(pa.cy, 3)]
                detail["xy_b_mm"] = [round(pb.cx, 3), round(pb.cy, 3)]
            if (
                abs(pb.width - pa.width) > 0.01
                or abs(pb.height - pa.height) > 0.01
                or abs(pb.hole_diameter - pa.hole_diameter) > 0.01
                or pa.shape != pb.shape
            ):
                counts["resized"] += 1
                changes.append("resized")
                detail["size_a_mm"] = [round(pa.width, 3), round(pa.height, 3), round(pa.hole_diameter, 3)]
                detail["size_b_mm"] = [round(pb.width, 3), round(pb.height, 3), round(pb.hole_diameter, 3)]
                if abs(pb.hole_diameter - pa.hole_diameter) > 0.01:
                    comp_roles.add("DRL")
                    touched_gerber_roles.add("DRL")
            if pa.net != pb.net:
                counts["net_changed"] += 1
                changes.append("net_changed")
                detail["net_a"] = pa.net
                detail["net_b"] = pb.net
            if pa.layer_id != pb.layer_id:
                counts["layer_changed"] += 1
                changes.append("layer_changed")
                detail["layer_a"] = pa.layer_id
                detail["layer_b"] = pb.layer_id
            exp_changed = (
                _opt_diff(pa.top_solder_expansion, pb.top_solder_expansion)
                or _opt_diff(pa.bot_solder_expansion, pb.bot_solder_expansion)
                or _opt_diff(pa.top_paste_expansion, pb.top_paste_expansion)
                or _opt_diff(pa.bot_paste_expansion, pb.bot_paste_expansion)
            )
            local_roles: Set[str] = set()
            if exp_changed:
                counts["expansion_changed"] += 1
                changes.append("expansion_changed")
                if _opt_diff(pa.top_paste_expansion, pb.top_paste_expansion):
                    local_roles.add("GTP")
                    comp_roles.add("GTP")
                    touched_gerber_roles.add("GTP")
                if _opt_diff(pa.bot_paste_expansion, pb.bot_paste_expansion):
                    local_roles.add("GBP")
                    comp_roles.add("GBP")
                    touched_gerber_roles.add("GBP")
                if _opt_diff(pa.top_solder_expansion, pb.top_solder_expansion):
                    local_roles.add("GTS")
                    comp_roles.add("GTS")
                    touched_gerber_roles.add("GTS")
                if _opt_diff(pa.bot_solder_expansion, pb.bot_solder_expansion):
                    local_roles.add("GBS")
                    comp_roles.add("GBS")
                    touched_gerber_roles.add("GBS")
            if changes:
                comp_mod.append(detail)
                comp_bboxes.append(_bbox_union([pad_to_polygon(pa).bounds, pad_to_polygon(pb).bounds]))
                is_pth = pa.layer_id == 12 or pb.layer_id == 12
                side = "BOTH" if (is_pth or pa.layer_id != pb.layer_id) else _side_label(pb.layer_id)
                comp_sides.add(side)
                if "moved" in changes or "resized" in changes or "layer_changed" in changes:
                    if is_pth:
                        r_set = {"GTL", "GBL", "GTS", "GBS", "DRL"}
                    elif side == "BOTH":
                        r_set = {"GTL", "GBL", "GTS", "GBS", "GTP", "GBP"}
                    elif side == "TOP":
                        r_set = {"GTL", "GTS", "GTP"}
                    else:
                        r_set = {"GBL", "GBS", "GBP"}
                    comp_roles |= r_set
                    touched_gerber_roles |= r_set
                    local_roles.update(r_set)
                if local_roles:
                    for pad in (pa, pb):
                        _record_pad_bounds(local, pad, local_roles, pad_to_polygon(pad).bounds)

        if comp_added or comp_removed or comp_mod:
            by_comp[owner] = {
                "added": comp_added,
                "removed": comp_removed,
                "modified": comp_mod,
            }
            eff_side = "BOTH" if ("BOTH" in comp_sides or len(comp_sides) > 1) else next(iter(comp_sides), "TOP")
            events.append(
                {
                    "bbox": _bbox_union(comp_bboxes),
                    "side": eff_side,
                    "components": {owner} if owner != "<standalone>" else set(),
                    "change_type": "pad.changed",
                    "gerber_roles": comp_roles or ({"GTL"} if eff_side == "TOP" else {"GBL"}),
                    "priority": 3,
                }
            )

    return {"counts": counts, "by_component": by_comp}, events, touched_gerber_roles


# ---------------------------------------------------------------------------
# 3. Via Diff (annotated with nearest component <= 3 mm)
# ---------------------------------------------------------------------------

def _diff_vias(board_a: BoardModel, board_b: BoardModel, local: _LayerBoxes) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    def record_via(via: Via) -> None:
        for role in ("DRL", "GTL", "GBL"):
            r = (via.hole_diameter if role == "DRL" else via.outer_diameter) / 2
            local[role].add((via.cx - r, via.cy - r, via.cx + r, via.cy + r))

    vias_a = list(board_a.vias)
    vias_b = list(board_b.vias)
    matched_a: Set[int] = set()
    matched_b: Set[int] = set()

    added: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []
    moved: List[Dict[str, Any]] = []
    modified: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []

    # Pass 1: exact/near position match (<= 0.02 mm)
    for ia, va in enumerate(vias_a):
        best_j = None
        best_d = 0.021
        for ib, vb in enumerate(vias_b):
            if ib in matched_b:
                continue
            d = math.hypot(va.cx - vb.cx, va.cy - vb.cy)
            if d < best_d:
                best_d = d
                best_j = ib
        if best_j is not None:
            matched_a.add(ia)
            matched_b.add(best_j)
            vb = vias_b[best_j]
            if (
                abs(va.hole_diameter - vb.hole_diameter) > 0.005
                or abs(va.outer_diameter - vb.outer_diameter) > 0.005
                or va.net != vb.net
            ):
                near_c, near_d = _nearest_component(board_b, vb.cx, vb.cy, max_dist_mm=3.0)
                r = max(0.3, vb.outer_diameter / 2.0)
                bb = (vb.cx - r, vb.cy - r, vb.cx + r, vb.cy + r)
                record_via(va)
                record_via(vb)
                modified.append(
                    {
                        "xy_mm": [round(vb.cx, 3), round(vb.cy, 3)],
                        "net_a": va.net,
                        "net_b": vb.net,
                        "drill_a_mm": round(va.hole_diameter, 3),
                        "drill_b_mm": round(vb.hole_diameter, 3),
                        "od_a_mm": round(va.outer_diameter, 3),
                        "od_b_mm": round(vb.outer_diameter, 3),
                        "nearest_component": near_c,
                        "nearest_component_dist_mm": near_d,
                    }
                )
                events.append(
                    {
                        "bbox": bb,
                        "side": "TOP",
                        "components": {near_c} if near_c else set(),
                        "change_type": "via.modified",
                        "gerber_roles": {"DRL", "GTL", "GBL"},
                        "priority": 4,
                    }
                )

    # Pass 2: moved vias (<= 0.50 mm, same net & geometry)
    for ia, va in enumerate(vias_a):
        if ia in matched_a:
            continue
        best_j = None
        best_d = 0.501
        for ib, vb in enumerate(vias_b):
            if ib in matched_b:
                continue
            if va.net != vb.net:
                continue
            if abs(va.hole_diameter - vb.hole_diameter) > 0.01 or abs(va.outer_diameter - vb.outer_diameter) > 0.01:
                continue
            d = math.hypot(va.cx - vb.cx, va.cy - vb.cy)
            if d < best_d:
                best_d = d
                best_j = ib
        if best_j is not None:
            matched_a.add(ia)
            matched_b.add(best_j)
            vb = vias_b[best_j]
            near_c, near_d = _nearest_component(board_b, vb.cx, vb.cy, max_dist_mm=3.0)
            r = max(0.3, vb.outer_diameter / 2.0)
            bb = (
                min(va.cx, vb.cx) - r,
                min(va.cy, vb.cy) - r,
                max(va.cx, vb.cx) + r,
                max(va.cy, vb.cy) + r,
            )
            record_via(va)
            record_via(vb)
            moved.append(
                {
                    "net": vb.net,
                    "xy_a_mm": [round(va.cx, 3), round(va.cy, 3)],
                    "xy_b_mm": [round(vb.cx, 3), round(vb.cy, 3)],
                    "dx_mm": round(vb.cx - va.cx, 3),
                    "dy_mm": round(vb.cy - va.cy, 3),
                    "dist_mm": round(best_d, 3),
                    "drill_mm": round(vb.hole_diameter, 3),
                    "od_mm": round(vb.outer_diameter, 3),
                    "nearest_component": near_c,
                    "nearest_component_dist_mm": near_d,
                }
            )
            near_side = _side_label(board_b.components[near_c].layer_id) if (near_c and near_c in board_b.components) else "TOP"
            events.append(
                {
                    "bbox": bb,
                    "side": near_side,
                    "components": {near_c} if near_c else set(),
                    "change_type": "via.moved",
                    "gerber_roles": {"DRL", "GTL", "GBL"},
                    "priority": 4,
                }
            )

    # Pass 3: added / removed vias
    for ib, vb in enumerate(vias_b):
        if ib in matched_b:
            continue
        near_c, near_d = _nearest_component(board_b, vb.cx, vb.cy, max_dist_mm=3.0)
        r = max(0.3, vb.outer_diameter / 2.0)
        bb = (vb.cx - r, vb.cy - r, vb.cx + r, vb.cy + r)
        record_via(vb)
        added.append(
            {
                "net": vb.net,
                "xy_mm": [round(vb.cx, 3), round(vb.cy, 3)],
                "drill_mm": round(vb.hole_diameter, 3),
                "od_mm": round(vb.outer_diameter, 3),
                "nearest_component": near_c,
                "nearest_component_dist_mm": near_d,
            }
        )
        near_side = _side_label(board_b.components[near_c].layer_id) if (near_c and near_c in board_b.components) else "TOP"
        events.append(
            {
                "bbox": bb,
                "side": near_side,
                "components": {near_c} if near_c else set(),
                "change_type": "via.added",
                "gerber_roles": {"DRL", "GTL", "GBL"},
                "priority": 4,
            }
        )

    for ia, va in enumerate(vias_a):
        if ia in matched_a:
            continue
        near_c, near_d = _nearest_component(board_a, va.cx, va.cy, max_dist_mm=3.0)
        r = max(0.3, va.outer_diameter / 2.0)
        bb = (va.cx - r, va.cy - r, va.cx + r, va.cy + r)
        record_via(va)
        removed.append(
            {
                "net": va.net,
                "xy_mm": [round(va.cx, 3), round(va.cy, 3)],
                "drill_mm": round(va.hole_diameter, 3),
                "od_mm": round(va.outer_diameter, 3),
                "nearest_component": near_c,
                "nearest_component_dist_mm": near_d,
            }
        )
        near_side = _side_label(board_a.components[near_c].layer_id) if (near_c and near_c in board_a.components) else "TOP"
        events.append(
            {
                "bbox": bb,
                "side": near_side,
                "components": {near_c} if near_c else set(),
                "change_type": "via.removed",
                "gerber_roles": {"DRL", "GTL", "GBL"},
                "priority": 4,
            }
        )

    return (
        {
            "counts": {
                "added": len(added),
                "removed": len(removed),
                "moved": len(moved),
                "modified": len(modified),
            },
            "added": added,
            "removed": removed,
            "moved": moved,
            "modified": modified,
        },
        events,
    )


# ---------------------------------------------------------------------------
# 4. Silkscreen Diff (Designators + Footprint Primitives + Standalone)
# ---------------------------------------------------------------------------

def _silk_poly_sig(poly: PolyStroke) -> Tuple[Any, ...]:
    pts = tuple((round(x, 2), round(y, 2)) for x, y in poly.points)
    return ("poly", poly.layer_id, round(poly.width, 2), pts)


def _silk_poly_bbox_centroid(poly: PolyStroke) -> Tuple[BBox, Tuple[float, float]]:
    xs = [p[0] for p in poly.points]
    ys = [p[1] for p in poly.points]
    bb = (min(xs), min(ys), max(xs), max(ys))
    return bb, ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)


def _silk_fill_sig(fill: FillPolygon) -> Tuple[Any, ...]:
    rings = tuple(tuple((round(x, 2), round(y, 2)) for x, y in r) for r in fill.rings)
    return ("fill", fill.layer_id, rings)


def _silk_fill_bbox_centroid(fill: FillPolygon) -> Tuple[BBox, Tuple[float, float]]:
    g = fill_to_polygon(fill)
    if g is not None and not g.is_empty:
        bb = g.bounds
        c = g.centroid
        return bb, (float(c.x), float(c.y))
    pts = [pt for r in fill.rings for pt in r]
    if not pts:
        return (0.0, 0.0, 0.0, 0.0), (0.0, 0.0)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    bb = (min(xs), min(ys), max(xs), max(ys))
    return bb, ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)


def _diff_silkscreen(board_a: BoardModel, board_b: BoardModel, local: _LayerBoxes) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Set[str]]:
    events: List[Dict[str, Any]] = []
    touched_roles: Set[str] = set()

    # --- 4a. Designator texts ---
    def _extract_des_texts(board: BoardModel) -> Dict[str, TextItem]:
        out: Dict[str, TextItem] = {}
        for t in board.texts:
            if not t.visible or t.layer_id not in (3, 4):
                continue
            owner = t.parent_component.strip() if t.parent_component else ""
            if owner and (t.key == "Designator" or t.text.strip().upper() == owner.upper()):
                out[owner] = t
            elif not owner and t.text.strip() in board.components:
                out.setdefault(t.text.strip(), t)
        return out

    dt_a = _extract_des_texts(board_a)
    dt_b = _extract_des_texts(board_b)
    des_changes: List[Dict[str, Any]] = []

    for des in sorted(set(dt_a.keys()) | set(dt_b.keys()), key=_natural_ref_key):
        ta = dt_a.get(des)
        tb = dt_b.get(des)
        if ta is None and tb is not None:
            side = "TOP" if tb.layer_id == 3 else "BOT"
            role = "GTO" if tb.layer_id == 3 else "GBO"
            touched_roles.add(role)
            bb = text_approx_bbox(tb)
            local[role].add(bb)
            des_changes.append({"designator": des, "change": "added", "side": side, "text_b": tb.text, "xy_b_mm": [round(tb.x, 3), round(tb.y, 3)], "angle_b_deg": round(tb.angle, 2)})
            events.append({"bbox": bb, "side": side, "components": {des}, "change_type": "silk.designator_added", "gerber_roles": {role}, "priority": 4})
        elif tb is None and ta is not None:
            side = "TOP" if ta.layer_id == 3 else "BOT"
            role = "GTO" if ta.layer_id == 3 else "GBO"
            touched_roles.add(role)
            bb = text_approx_bbox(ta)
            local[role].add(bb)
            des_changes.append({"designator": des, "change": "removed", "side": side, "text_a": ta.text, "xy_a_mm": [round(ta.x, 3), round(ta.y, 3)], "angle_a_deg": round(ta.angle, 2)})
            events.append({"bbox": bb, "side": side, "components": {des}, "change_type": "silk.designator_removed", "gerber_roles": {role}, "priority": 4})
        elif ta is not None and tb is not None:
            dist = math.hypot(tb.x - ta.x, tb.y - ta.y)
            ang_d = _angle_delta(ta.angle, tb.angle)
            if dist > 0.02 or abs(ang_d) > 0.5 or ta.layer_id != tb.layer_id or ta.text != tb.text or abs(ta.font_size - tb.font_size) > 0.02:
                side = "TOP" if tb.layer_id == 3 else "BOT"
                roles = {"GTO" if ta.layer_id == 3 else "GBO", "GTO" if tb.layer_id == 3 else "GBO"}
                touched_roles |= roles
                for text in (ta, tb):
                    local["GTO" if text.layer_id == 3 else "GBO"].add(text_approx_bbox(text))
                bb = _bbox_union([text_approx_bbox(ta), text_approx_bbox(tb)])
                if des in board_b.components:
                    bb = _bbox_union([bb, board_b.components[des].bbox])
                near_b, near_b_d = _nearest_component(board_b, tb.x, tb.y, max_dist_mm=5.0, prefer_side=(1 if tb.layer_id == 3 else 2))
                own_dist_b = round(_point_to_bbox_dist(tb.x, tb.y, board_b.components[des].bbox), 3) if des in board_b.components else None
                des_changes.append(
                    {
                        "designator": des,
                        "change": "moved_or_rotated",
                        "side": side,
                        "xy_a_mm": [round(ta.x, 3), round(ta.y, 3)],
                        "xy_b_mm": [round(tb.x, 3), round(tb.y, 3)],
                        "dx_mm": round(tb.x - ta.x, 3),
                        "dy_mm": round(tb.y - ta.y, 3),
                        "dist_mm": round(dist, 3),
                        "angle_a_deg": round(_norm_angle(ta.angle), 2),
                        "angle_b_deg": round(_norm_angle(tb.angle), 2),
                        "angle_delta_deg": round(ang_d, 2),
                        "nearest_component_b": near_b,
                        "nearest_component_dist_b_mm": near_b_d,
                        "dist_to_own_component_b_mm": own_dist_b,
                    }
                )
                comp_set = {des}
                if near_b:
                    comp_set.add(near_b)
                events.append({"bbox": bb, "side": side, "components": comp_set, "change_type": "silk.designator_moved", "gerber_roles": roles, "priority": 5})

    # --- 4b. Footprint silkscreen primitives (Pin-1 dots/arcs/strokes per component) ---
    fp_a: Dict[Tuple[str, int], List[Tuple[Tuple[Any, ...], BBox, Tuple[float, float], str]]] = {}
    fp_b: Dict[Tuple[str, int], List[Tuple[Tuple[Any, ...], BBox, Tuple[float, float], str]]] = {}

    for board, store in ((board_a, fp_a), (board_b, fp_b)):
        for poly in board.polys:
            if poly.layer_id in (3, 4) and poly.source_component and len(poly.points) >= 2:
                bb, c = _silk_poly_bbox_centroid(poly)
                store.setdefault((poly.source_component, poly.layer_id), []).append((_silk_poly_sig(poly), bb, c, "poly"))
        for fill in board.fills:
            if fill.layer_id in (3, 4) and fill.source_component:
                bb, c = _silk_fill_bbox_centroid(fill)
                store.setdefault((fill.source_component, fill.layer_id), []).append((_silk_fill_sig(fill), bb, c, "fill"))

    fp_diffs: List[Dict[str, Any]] = []
    for key in sorted(set(fp_a.keys()) | set(fp_b.keys()), key=lambda k: (_natural_ref_key(k[0]), k[1])):
        des, lid = key
        la = fp_a.get(key, [])
        lb = fp_b.get(key, [])
        ca_sig = Counter(x[0] for x in la)
        cb_sig = Counter(x[0] for x in lb)
        if ca_sig == cb_sig:
            continue
        rem_a = []
        used_a = Counter()
        for item in la:
            if used_a[item[0]] < cb_sig[item[0]]:
                used_a[item[0]] += 1
            else:
                rem_a.append(item)
        rem_b = []
        used_b = Counter()
        for item in lb:
            if used_b[item[0]] < ca_sig[item[0]]:
                used_b[item[0]] += 1
            else:
                rem_b.append(item)
        if not rem_a and not rem_b:
            continue
        side = "TOP" if lid == 3 else "BOT"
        role = "GTO" if lid == 3 else "GBO"
        touched_roles.add(role)
        all_bbs = [x[1] for x in rem_a] + [x[1] for x in rem_b]
        local[role].update(all_bbs)
        if des in board_b.components:
            all_bbs.append(board_b.components[des].bbox)
        union_bb = _bbox_union(all_bbs)

        centroid_a = [round(sum(x[2][0] for x in rem_a) / len(rem_a), 3), round(sum(x[2][1] for x in rem_a) / len(rem_a), 3)] if rem_a else None
        centroid_b = [round(sum(x[2][0] for x in rem_b) / len(rem_b), 3), round(sum(x[2][1] for x in rem_b) / len(rem_b), 3)] if rem_b else None
        shift = round(math.hypot(centroid_b[0] - centroid_a[0], centroid_b[1] - centroid_a[1]), 3) if (centroid_a and centroid_b) else None
        fp_diffs.append(
            {
                "designator": des,
                "side": side,
                "layer_id": lid,
                "removed_primitives": len(rem_a),
                "added_primitives": len(rem_b),
                "kinds": sorted({x[3] for x in rem_a + rem_b}),
                "removed_centroid_mm": centroid_a,
                "added_centroid_mm": centroid_b,
                "centroid_shift_mm": shift,
                "bbox_mm": [round(v, 3) for v in union_bb],
            }
        )
        events.append({"bbox": union_bb, "side": side, "components": {des}, "change_type": "silk.footprint_primitive_changed", "gerber_roles": {role}, "priority": 5})

    # --- 4c. Standalone board silkscreen (texts, strokes, fills) ---
    def _standalone_sigs(board: BoardModel) -> Tuple[Counter, Dict[Tuple[Any, ...], Tuple[BBox, int, str]]]:
        cnt: Counter = Counter()
        meta: Dict[Tuple[Any, ...], Tuple[BBox, int, str]] = {}
        for t in board.texts:
            if not t.visible or t.layer_id not in (3, 4):
                continue
            if t.parent_component or t.text.strip() in board.components:
                continue
            sig = ("text", t.layer_id, t.text, round(t.x, 2), round(t.y, 2), round(t.angle, 1), round(t.font_size, 2))
            cnt[sig] += 1
            meta[sig] = (text_approx_bbox(t), t.layer_id, f"text:{t.text[:24]}")
        for poly in board.polys:
            if poly.layer_id in (3, 4) and not poly.source_component and len(poly.points) >= 2:
                sig = _silk_poly_sig(poly)
                cnt[sig] += 1
                bb, _ = _silk_poly_bbox_centroid(poly)
                meta[sig] = (bb, poly.layer_id, "poly")
        for fill in board.fills:
            if fill.layer_id in (3, 4) and not fill.source_component:
                sig = _silk_fill_sig(fill)
                cnt[sig] += 1
                bb, _ = _silk_fill_bbox_centroid(fill)
                meta[sig] = (bb, fill.layer_id, "fill")
        return cnt, meta

    sa_cnt, sa_meta = _standalone_sigs(board_a)
    sb_cnt, sb_meta = _standalone_sigs(board_b)
    standalone_diffs: List[Dict[str, Any]] = []
    for sig in (sb_cnt - sa_cnt).elements():
        bb, lid, desc = sb_meta[sig]
        side = "TOP" if lid == 3 else "BOT"
        role = "GTO" if lid == 3 else "GBO"
        touched_roles.add(role)
        near_c, _ = _nearest_component(board_b, (bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0, max_dist_mm=3.0)
        local[role].add(bb)
        standalone_diffs.append({"change": "added", "side": side, "item": desc, "bbox_mm": [round(v, 3) for v in bb], "nearest_component": near_c})
        events.append({"bbox": bb, "side": side, "components": {near_c} if near_c else set(), "change_type": "silk.standalone_changed", "gerber_roles": {role}, "priority": 3})
    for sig in (sa_cnt - sb_cnt).elements():
        bb, lid, desc = sa_meta[sig]
        side = "TOP" if lid == 3 else "BOT"
        role = "GTO" if lid == 3 else "GBO"
        touched_roles.add(role)
        near_c, _ = _nearest_component(board_a, (bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0, max_dist_mm=3.0)
        local[role].add(bb)
        standalone_diffs.append({"change": "removed", "side": side, "item": desc, "bbox_mm": [round(v, 3) for v in bb], "nearest_component": near_c})
        events.append({"bbox": bb, "side": side, "components": {near_c} if near_c else set(), "change_type": "silk.standalone_changed", "gerber_roles": {role}, "priority": 3})

    return (
        {
            "counts": {
                "designator_changes": len(des_changes),
                "footprint_primitive_changes": len(fp_diffs),
                "standalone_changes": len(standalone_diffs),
            },
            "designator_texts": des_changes,
            "footprint_primitives": fp_diffs,
            "standalone": standalone_diffs,
        },
        events,
        touched_roles,
    )


# ---------------------------------------------------------------------------
# 5. CPL & BOM Diff
# ---------------------------------------------------------------------------

def _norm_cpl_side(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = raw.strip().upper()
    if s.startswith("B"):
        return "BOT"
    return "TOP"


def _diff_cpl(
    fab_a: Optional[FabPack],
    fab_b: Optional[FabPack],
    board_b: BoardModel,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    has_cpl_a = bool(fab_a and fab_a.cpl)
    has_cpl_b = bool(fab_b and fab_b.cpl)
    if not (has_cpl_a or has_cpl_b):
        return None, []
    if has_cpl_a != has_cpl_b:
        return (
            {
                "skipped": True,
                "reason": "CPL provided for only one revision; skipping asymmetric CPL diff.",
                "counts": {"added": 0, "removed": 0, "moved": 0, "rotated": 0, "side_changed": 0},
                "added": [],
                "removed": [],
                "moved": [],
                "rotated": [],
                "side_changed": [],
            },
            [],
        )
    ma: Dict[str, CplEntry] = {e.designator.strip().upper(): e for e in (fab_a.cpl if fab_a else []) if e.designator.strip()}
    mb: Dict[str, CplEntry] = {e.designator.strip().upper(): e for e in (fab_b.cpl if fab_b else []) if e.designator.strip()}
    comp_b_upper = {k.upper(): v for k, v in board_b.components.items()}

    added: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []
    moved: List[Dict[str, Any]] = []
    rotated: List[Dict[str, Any]] = []
    side_changed: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []

    def add_event(entry: CplEntry, change: str, priority: int) -> None:
        comp = comp_b_upper.get(entry.designator.strip().upper())
        if comp is not None and change != "removed":
            bb = comp.bbox
        elif entry.xy is not None:
            x, y = entry.xy
            bb = (x - 1.0, y - 1.0, x + 1.0, y + 1.0)
        else:
            return  # No known location. Never create a hotspot at the origin.
        side = "BOTH" if change == "side_changed" else _norm_cpl_side(entry.layer)
        events.append({"bbox": bb, "side": side or "BOTH", "components": {entry.designator},
                       "change_type": f"cpl.{change}", "gerber_roles": set(), "priority": priority})

    for old, new, rows, change in ((ma, mb, added, "added"), (mb, ma, removed, "removed")):
        for key in sorted(new.keys() - old.keys(), key=_natural_ref_key):
            e = new[key]
            rows.append({
                "designator": e.designator, "side": _norm_cpl_side(e.layer),
                "xy_mm": [round(v, 3) for v in e.xy] if e.xy else None,
                "rotation_deg": round(_norm_angle(e.rotation), 2) if e.rotation is not None else None,
            })
            add_event(e, change, 4)

    for key in sorted(set(ma.keys()) & set(mb.keys()), key=_natural_ref_key):
        ea, eb = ma[key], mb[key]
        side_a, side_b = _norm_cpl_side(ea.layer), _norm_cpl_side(eb.layer)
        c = comp_b_upper.get(key)
        dist = math.dist(ea.xy, eb.xy) if ea.xy and eb.xy else None
        if dist is not None and dist > 0.02:
            moved.append(
                {
                    "designator": eb.designator,
                    "side": side_b,
                    "xy_a_mm": [round(ea.mid_x, 3), round(ea.mid_y, 3)],
                    "xy_b_mm": [round(eb.mid_x, 3), round(eb.mid_y, 3)],
                    "dx_mm": round(eb.mid_x - ea.mid_x, 3),
                    "dy_mm": round(eb.mid_y - ea.mid_y, 3),
                    "dist_mm": round(dist, 3),
                }
            )
            add_event(eb, "moved", 5)

        d_rot = _angle_delta(ea.rotation, eb.rotation) if ea.rotation is not None and eb.rotation is not None else None
        if d_rot is not None and abs(d_rot) > 0.1:
            rotated.append(
                {
                    "designator": eb.designator,
                    "side": side_b,
                    "rotation_a_deg": round(_norm_angle(ea.rotation), 2),
                    "rotation_b_deg": round(_norm_angle(eb.rotation), 2),
                    "delta_deg": round(d_rot, 2),
                    "pcb_angle_b_deg": round(_norm_angle(c.angle), 2) if c is not None else None,
                    "xy_mm": [round(v, 3) for v in eb.xy] if eb.xy else None,
                }
            )
            add_event(eb, "rotated", 6)

        if side_a and side_b and side_a != side_b:
            side_changed.append({"designator": eb.designator, "side_a": side_a, "side_b": side_b})
            add_event(eb, "side_changed", 5)

    return (
        {
            "counts": {
                "added": len(added),
                "removed": len(removed),
                "moved": len(moved),
                "rotated": len(rotated),
                "side_changed": len(side_changed),
            },
            "added": added,
            "removed": removed,
            "moved": moved,
            "rotated": rotated,
            "side_changed": side_changed,
        },
        events,
    )


def _diff_bom(fab_a: Optional[FabPack], fab_b: Optional[FabPack]) -> Optional[Dict[str, Any]]:
    has_bom_a = bool(fab_a and fab_a.bom)
    has_bom_b = bool(fab_b and fab_b.bom)
    if not (has_bom_a or has_bom_b):
        return None
    if has_bom_a != has_bom_b:
        return {
            "skipped": True,
            "reason": "BOM provided for only one revision; skipping asymmetric BOM diff.",
            "counts": {"added": 0, "removed": 0, "changed": 0},
            "added": [],
            "removed": [],
            "changed": [],
        }

    def _expand(fab: Optional[FabPack]) -> Dict[str, Dict[str, str]]:
        out: Dict[str, Dict[str, str]] = {}
        if not fab:
            return out
        for row in fab.bom:
            for d in row.designators:
                ds = d.strip()
                if ds:
                    out[ds.upper()] = {
                        "designator": ds,
                        "comment": row.comment.strip(),
                        "footprint": row.footprint.strip(),
                        "lcsc_part": row.lcsc_part.strip(),
                    }
        return out

    ba = _expand(fab_a)
    bb = _expand(fab_b)
    added = [bb[k] for k in sorted(set(bb) - set(ba), key=_natural_ref_key)]
    removed = [ba[k] for k in sorted(set(ba) - set(bb), key=_natural_ref_key)]
    changed = []
    for k in sorted(set(ba) & set(bb), key=_natural_ref_key):
        ra, rb = ba[k], bb[k]
        if (ra["comment"], ra["footprint"], ra["lcsc_part"]) != (rb["comment"], rb["footprint"], rb["lcsc_part"]):
            changed.append({"designator": rb["designator"], "rev_a": ra, "rev_b": rb})
    return {
        "counts": {"added": len(added), "removed": len(removed), "changed": len(changed)},
        "added": added,
        "removed": removed,
        "changed": changed,
    }


# ---------------------------------------------------------------------------
# 6. Gerber & Excellon Diff + Source-vs-Gerber Desync Detection
# ---------------------------------------------------------------------------

def _gerber_layer_stats(gl: Optional[GerberLayer]) -> Dict[str, Any]:
    if gl is None:
        return {"present": False, "total_primitives": 0, "circle_flashes": 0, "polygon_regions": 0, "line_draws": 0, "arc_draws": 0, "clear_polarity": 0, "aperture_count": 0}
    c_cnt = sum(1 for p in gl.primitives if p.kind == "circle")
    p_cnt = sum(1 for p in gl.primitives if p.kind == "polygon")
    l_cnt = sum(1 for p in gl.primitives if p.kind == "line")
    a_cnt = sum(1 for p in gl.primitives if p.kind == "arc")
    clr_cnt = sum(1 for p in gl.primitives if not p.polarity)
    return {
        "present": True,
        "filename": gl.filename,
        "total_primitives": len(gl.primitives),
        "circle_flashes": c_cnt,
        "polygon_regions": p_cnt,
        "line_draws": l_cnt,
        "arc_draws": a_cnt,
        "clear_polarity": clr_cnt,
        "aperture_count": gl.aperture_count,
    }


def _gerber_prim_sig_and_bbox(p: GerberPrimitive, q: float = 0.005) -> Tuple[Tuple[Any, ...], BBox]:
    def _q(v: float) -> int:
        return int(round(v / q))

    if p.kind == "circle":
        sig: Tuple[Any, ...] = ("C", p.polarity, _q(p.cx), _q(p.cy), _q(p.radius))
        r = p.radius
        return sig, (p.cx - r, p.cy - r, p.cx + r, p.cy + r)
    pts_q = tuple((_q(x), _q(y)) for x, y in p.points)
    sig = (p.kind[0].upper(), p.polarity, _q(p.width), pts_q)
    if p.points:
        xs = [pt[0] for pt in p.points]
        ys = [pt[1] for pt in p.points]
        hw = p.width / 2.0
        return sig, (min(xs) - hw, min(ys) - hw, max(xs) + hw, max(ys) + hw)
    return sig, (0.0, 0.0, 0.0, 0.0)


def _cluster_bboxes(items: List[BBox], gap_mm: float = 2.0) -> List[Tuple[BBox, int]]:
    if not items:
        return []
    n = len(items)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    # Cap pairwise check for huge layer-wide diffs by coarse grid bucketing
    cell = max(gap_mm, 2.0)
    buckets: Dict[Tuple[int, int], List[int]] = {}
    for idx, bb in enumerate(items):
        gx0 = int(math.floor((bb[0] - gap_mm) / cell))
        gx1 = int(math.floor((bb[2] + gap_mm) / cell))
        gy0 = int(math.floor((bb[1] - gap_mm) / cell))
        gy1 = int(math.floor((bb[3] + gap_mm) / cell))
        # Guard against huge board-spanning primitives creating thousands of bucket entries
        if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) > 160:
            gx0 = gx1 = int(math.floor(((bb[0] + bb[2]) / 2.0) / cell))
            gy0 = gy1 = int(math.floor(((bb[1] + bb[3]) / 2.0) / cell))
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                for other in buckets.get((gx, gy), ()):
                    if _bbox_gap(bb, items[other]) <= gap_mm:
                        union(idx, other)
                buckets.setdefault((gx, gy), []).append(idx)

    groups: Dict[int, List[BBox]] = {}
    for idx, bb in enumerate(items):
        groups.setdefault(find(idx), []).append(bb)
    out = [(_bbox_union(bbs), len(bbs)) for bbs in groups.values()]
    out.sort(key=lambda item: (-item[1], round(item[0][0], 2), round(item[0][1], 2)))
    return out


def _ring_sig(ring: Sequence[Tuple[float, float]], digits: int = 2) -> Tuple[Tuple[float, float], ...]:
    q = [(round(x, digits), round(y, digits)) for x, y in ring]
    dedup: List[Tuple[float, float]] = []
    for pt in q:
        if not dedup or dedup[-1] != pt:
            dedup.append(pt)
    if len(dedup) > 1 and dedup[0] == dedup[-1]:
        dedup.pop()
    if not dedup:
        return ()
    n = len(dedup)
    f_i = min(range(n), key=lambda i: dedup[i])
    fwd = tuple(dedup[f_i:] + dedup[:f_i])
    rev_l = list(reversed(dedup))
    r_i = min(range(n), key=lambda i: rev_l[i])
    rev = tuple(rev_l[r_i:] + rev_l[:r_i])
    return min(fwd, rev)


def _diff_copper(
    board_a: BoardModel,
    board_b: BoardModel,
    local: _LayerBoxes,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Set[str]]:
    """Detect track/fill/pour copper/paste/mask changes per Gerber role and emit spatial events."""
    changed_roles: Set[str] = set()
    by_layer: Dict[str, Dict[str, int]] = {}
    events: List[Dict[str, Any]] = []
    lid_to_role = {1: "GTL", 2: "GBL", 15: "G1", 16: "G2", 5: "GTS", 6: "GBS", 7: "GTP", 8: "GBP", 11: "GKO", 14: "GME"}
    role_side = {
        "GTL": "TOP", "GTS": "TOP", "GTP": "TOP", "G1": "TOP", "GKO": "TOP", "GME": "TOP",
        "GBL": "BOT", "GBS": "BOT", "GBP": "BOT", "G2": "BOT",
    }

    def _track_sigs_and_bbs(b: BoardModel, lid: int) -> Tuple[Counter, Dict[Tuple[Any, ...], BBox]]:
        cnt: Counter = Counter()
        bbs: Dict[Tuple[Any, ...], BBox] = {}
        for t in b.tracks:
            if t.layer_id != lid:
                continue
            p1 = (round(t.x1, 2), round(t.y1, 2))
            p2 = (round(t.x2, 2), round(t.y2, 2))
            pts = (p1, p2) if p1 <= p2 else (p2, p1)
            sig = (pts[0], pts[1], round(t.width, 2))
            cnt[sig] += 1
            hw = t.width / 2.0
            bbs[sig] = (
                min(t.x1, t.x2) - hw,
                min(t.y1, t.y2) - hw,
                max(t.x1, t.x2) + hw,
                max(t.y1, t.y2) + hw,
            )
        return cnt, bbs

    def _fill_sigs_and_bbs(b: BoardModel, lid: int) -> Tuple[Counter, Dict[Tuple[Any, ...], BBox]]:
        cnt: Counter = Counter()
        bbs: Dict[Tuple[Any, ...], BBox] = {}
        for f in b.fills:
            if f.layer_id != lid:
                continue
            sig = tuple(tuple((round(x, 2), round(y, 2)) for x, y in r) for r in f.rings)
            cnt[sig] += 1
            xs = [x for r in f.rings for x, _ in r]
            ys = [y for r in f.rings for _, y in r]
            if xs and ys:
                bbs[sig] = (min(xs), min(ys), max(xs), max(ys))
        return cnt, bbs

    def _pour_sigs_and_bbs(b: BoardModel, lid: int) -> Tuple[Counter, Dict[Tuple[Any, ...], BBox]]:
        cnt: Counter = Counter()
        bbs: Dict[Tuple[Any, ...], BBox] = {}
        for p in b.pours:
            if p.layer_id != lid:
                continue
            # Keep each island's exterior paired with its unordered holes.
            islands = tuple(sorted(
                (_ring_sig(poly[0], 1), tuple(sorted(_ring_sig(hole, 1) for hole in poly[1:])))
                for poly in p.filled_polygons if poly
            ))
            sig = (p.net, islands, _ring_sig(p.boundary, 1))
            cnt[sig] += 1
            xs = [x for x, _ in p.boundary]
            ys = [y for _, y in p.boundary]
            if xs and ys:
                bbs[sig] = (min(xs), min(ys), max(xs), max(ys))
        return cnt, bbs

    total_tracks_added = 0
    total_tracks_removed = 0
    total_fills_changed = 0
    total_pours_changed = 0

    for lid, role in lid_to_role.items():
        ta, bba = _track_sigs_and_bbs(board_a, lid)
        tb, bbb = _track_sigs_and_bbs(board_b, lid)
        t_add = list((tb - ta).elements())
        t_rem = list((ta - tb).elements())

        fa, fbba = _fill_sigs_and_bbs(board_a, lid)
        fb, fbbb = _fill_sigs_and_bbs(board_b, lid)
        f_add = list((fb - fa).elements())
        f_rem = list((fa - fb).elements())

        p_add: List[Any] = []
        p_rem: List[Any] = []
        pbba: Dict[Tuple[Any, ...], BBox] = {}
        pbbb: Dict[Tuple[Any, ...], BBox] = {}
        if lid in (1, 2, 15, 16):
            pa_c, pbba = _pour_sigs_and_bbs(board_a, lid)
            pb_c, pbbb = _pour_sigs_and_bbs(board_b, lid)
            p_add = list((pb_c - pa_c).elements())
            p_rem = list((pa_c - pb_c).elements())

        if not (t_add or t_rem or f_add or f_rem or p_add or p_rem):
            continue

        changed_roles.add(role)
        total_tracks_added += len(t_add)
        total_tracks_removed += len(t_rem)
        total_fills_changed += len(f_add) + len(f_rem)
        total_pours_changed += len(p_add) + len(p_rem)
        by_layer[role] = {
            "tracks_added": len(t_add),
            "tracks_removed": len(t_rem),
            "fills_added": len(f_add),
            "fills_removed": len(f_rem),
            "pours_added": len(p_add),
            "pours_removed": len(p_rem),
        }

        diff_bbs: List[BBox] = []
        for s in t_add:
            if s in bbb:
                diff_bbs.append(bbb[s])
        for s in t_rem:
            if s in bba:
                diff_bbs.append(bba[s])
        for s in f_add:
            if s in fbbb:
                diff_bbs.append(fbbb[s])
        for s in f_rem:
            if s in fbba:
                diff_bbs.append(fbba[s])
        for s in p_add:
            if s in pbbb:
                diff_bbs.append(pbbb[s])
        for s in p_rem:
            if s in pbba:
                diff_bbs.append(pbba[s])

        side = role_side.get(role, "TOP")
        local[role].update(diff_bbs)
        for bb, _ in _cluster_bboxes(diff_bbs, gap_mm=2.5)[:8]:
            comps = set(_components_near_bbox(board_b, bb))
            events.append(
                {
                    "bbox": bb,
                    "side": side,
                    "components": comps,
                    "change_type": f"copper.{role.lower()}_changed",
                    "gerber_roles": {role},
                    "priority": 3,
                }
            )

    return (
        {
            "counts": {
                "changed_layers": len(changed_roles),
                "tracks_added": total_tracks_added,
                "tracks_removed": total_tracks_removed,
                "fills_changed": total_fills_changed,
                "pours_changed": total_pours_changed,
            },
            "changed_layers": sorted(changed_roles),
            "by_layer": by_layer,
        },
        events,
        changed_roles,
    )


def _diff_outlines(
    board_a: BoardModel,
    board_b: BoardModel,
    local: _LayerBoxes,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Set[str]]:
    """Compare Layer 11 board_outline (GKO) and Layer 14/58/59 stiffener_outlines (GME)."""
    allowed_roles: Set[str] = set()
    events: List[Dict[str, Any]] = []

    def _collect_rings(
        board: BoardModel,
        rings: Sequence[Sequence[Tuple[float, float]]],
        extra_layer_ids: Tuple[int, ...],
    ) -> Tuple[Counter, Dict[Tuple[Tuple[float, float], ...], BBox]]:
        cnt: Counter = Counter()
        bbs: Dict[Tuple[Tuple[float, float], ...], BBox] = {}
        seen_raw: Set[Tuple[Tuple[float, float], ...]] = set()
        all_rings: List[Sequence[Tuple[float, float]]] = list(rings)
        for poly in board.polys:
            if poly.layer_id in extra_layer_ids and len(poly.points) >= 2:
                all_rings.append(poly.points)
        for r in all_rings:
            if len(r) < 2:
                continue
            sig = _ring_sig(r)
            if not sig or sig in seen_raw:
                continue
            seen_raw.add(sig)
            cnt[sig] += 1
            xs = [p[0] for p in r]
            ys = [p[1] for p in r]
            bbs[sig] = (min(xs), min(ys), max(xs), max(ys))
        return cnt, bbs

    summary: Dict[str, Any] = {
        "board_outline_changed": False,
        "stiffener_outlines_changed": False,
        "gko_added": 0,
        "gko_removed": 0,
        "gme_added": 0,
        "gme_removed": 0,
    }

    for role, attr_name, extra_lids, flag_key, add_key, rem_key in (
        ("GKO", "board_outline", (11,), "board_outline_changed", "gko_added", "gko_removed"),
        ("GME", "stiffener_outlines", (14, 58, 59), "stiffener_outlines_changed", "gme_added", "gme_removed"),
    ):
        ca, bba = _collect_rings(board_a, getattr(board_a, attr_name), extra_lids)
        cb, bbb = _collect_rings(board_b, getattr(board_b, attr_name), extra_lids)
        added = list((cb - ca).elements())
        removed = list((ca - cb).elements())
        if not added and not removed:
            continue
        allowed_roles.add(role)
        summary[flag_key] = True
        summary[add_key] = len(added)
        summary[rem_key] = len(removed)
        diff_bbs = [bbb[s] for s in added if s in bbb] + [bba[s] for s in removed if s in bba]
        local[role].update(diff_bbs)
        for bb, _ in _cluster_bboxes(diff_bbs, gap_mm=2.5)[:6]:
            events.append(
                {
                    "bbox": bb,
                    "side": "TOP",
                    "components": set(_components_near_bbox(board_b, bb)),
                    "change_type": f"outline.{role.lower()}_changed",
                    "gerber_roles": {role},
                    "priority": 3,
                }
            )

    return summary, events, allowed_roles


def _side_has_source_openings(board: BoardModel, role: str) -> bool:
    """Return True if the board source has any real pads or mask/paste fills on the side for ``role``."""
    r = role.upper()
    if r == "GTS":
        if any(p.layer_id in (1, 12) for p in board.pads):
            return True
        return any(f.layer_id == 5 for f in board.fills)
    if r == "GBS":
        if any(p.layer_id in (2, 12) for p in board.pads):
            return True
        return any(f.layer_id == 6 for f in board.fills)
    if r == "GTP":
        if any(p.is_smd and p.layer_id == 1 and not p.paste_disabled for p in board.pads):
            return True
        return any(f.layer_id == 7 for f in board.fills)
    if r == "GBP":
        if any(p.is_smd and p.layer_id == 2 and not p.paste_disabled for p in board.pads):
            return True
        return any(f.layer_id == 8 for f in board.fills)
    return True


def _gerber_layer_is_semantically_empty(gl: Optional[GerberLayer]) -> bool:
    """Return True if a Gerber layer exists and contains zero dark openings/flashes."""
    if gl is None:
        return True
    return not any(pr.polarity for pr in gl.primitives)


def _diff_gerbers(
    fab_a: Optional[FabPack],
    fab_b: Optional[FabPack],
    board_b: BoardModel,
    expected_changed_roles: Set[str],
    local: _LayerBoxes,
    allowed_changed_roles: Optional[Set[str]] = None,
    board_a: Optional[BoardModel] = None,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    has_g_a = bool(fab_a and (fab_a.gerbers or fab_a.drill_files))
    has_g_b = bool(fab_b and (fab_b.gerbers or fab_b.drill_files))
    if not (has_g_a or has_g_b):
        return None, [], []
    if has_g_a != has_g_b:
        return (
            {
                "skipped": True,
                "reason": "Gerber pack provided for only one revision; skipping asymmetric Gerber diff.",
                "layers": {},
                "source_vs_gerber_desyncs": [],
            },
            [],
            [],
        )

    eff_allowed_roles = set(expected_changed_roles) | set(allowed_changed_roles or set())

    layers_report: Dict[str, Any] = {}
    desyncs: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []

    side_by_role = {
        "GTL": "TOP", "GTO": "TOP", "GTS": "TOP", "GTP": "TOP",
        "GBL": "BOT", "GBO": "BOT", "GBS": "BOT", "GBP": "BOT",
        "G1": "TOP", "G2": "BOT", "GKO": "TOP", "GME": "TOP", "DRL": "TOP",
    }

    for role in GERBER_DIFF_ROLES:
        if role == "DRL":
            hits_a = Counter(
                (round(h.x, 3), round(h.y, 3), round(h.diameter, 3), bool(h.plated))
                for df in (fab_a.drill_files if fab_a else [])
                for h in df.hits
            )
            hits_b = Counter(
                (round(h.x, 3), round(h.y, 3), round(h.diameter, 3), bool(h.plated))
                for df in (fab_b.drill_files if fab_b else [])
                for h in df.hits
            )
            if not hits_a and not hits_b:
                continue
            added_h = list((hits_b - hits_a).elements())
            removed_h = list((hits_a - hits_b).elements())
            changed_bbs = [(x - max(0.2, d / 2), y - max(0.2, d / 2), x + max(0.2, d / 2), y + max(0.2, d / 2)) for x, y, d, _ in (added_h + removed_h)]
            if fab_a and fab_b and fab_a.drill_files and fab_b.drill_files:
                for pack, changes in ((fab_a, set(removed_h)), (fab_b, set(added_h))):
                    for drill in pack.drill_files:
                        for h in drill.hits:
                            if (round(h.x, 3), round(h.y, 3), round(h.diameter, 3), bool(h.plated)) in changes:
                                r = h.diameter / 2
                                local[role].add((h.x - r, h.y - r, h.x + r, h.y + r))
            clusters = _cluster_bboxes(changed_bbs, gap_mm=2.0)
            gerber_changed = bool(added_h or removed_h)
            src_expected = "DRL" in expected_changed_roles
            src_allowed = "DRL" in eff_allowed_roles
            layers_report["DRL"] = {
                "rev_a": {"drill_hits": sum(hits_a.values()), "files": len(fab_a.drill_files) if fab_a else 0},
                "rev_b": {"drill_hits": sum(hits_b.values()), "files": len(fab_b.drill_files) if fab_b else 0},
                "added_drills": len(added_h),
                "removed_drills": len(removed_h),
                "changed": gerber_changed,
                "source_changed": src_allowed,
                "hotspot_bboxes": [
                    {"bbox_mm": [round(v, 3) for v in bb], "changed_count": cnt, "nearest_components": _components_near_bbox(board_b, bb)}
                    for bb, cnt in clusters[:12]
                ],
            }
            if gerber_changed and not src_allowed:
                desyncs.append({"code": "GERBER_ONLY_CHANGE", "layer": "DRL", "message": f"Excellon DRL changed (+{len(added_h)}/-{len(removed_h)} hits) with ZERO source .epcb2 via/hole changes."})
            elif src_expected and not gerber_changed and hits_a and hits_b:
                desyncs.append({"code": "SOURCE_CHANGED_WITHOUT_GERBER_UPDATE", "layer": "DRL", "message": "Source .epcb2 vias/holes changed but Excellon DRL files are identical (stale drill export!)."})
            for bb, cnt in clusters[:10]:
                comps = set(_components_near_bbox(board_b, bb))
                events.append(
                    {
                        "bbox": bb,
                        "side": "TOP",
                        "components": comps,
                        "change_type": "gerber.drl_only_changed" if not src_allowed else "gerber.drl_changed",
                        "gerber_roles": {"DRL"},
                        "is_gerber_only": not src_allowed,
                        "priority": 6 if not src_allowed else 3,
                    }
                )
            continue

        gla = fab_a.gerbers.get(role) if fab_a else None
        glb = fab_b.gerbers.get(role) if fab_b else None
        if gla is None and glb is None:
            continue

        st_a = _gerber_layer_stats(gla)
        st_b = _gerber_layer_stats(glb)
        cnt_a: Counter = Counter()
        cnt_b: Counter = Counter()
        bb_map_a: Dict[Tuple[Any, ...], BBox] = {}
        bb_map_b: Dict[Tuple[Any, ...], BBox] = {}
        if gla is not None:
            for pr in gla.primitives:
                sig, bb = _gerber_prim_sig_and_bbox(pr)
                cnt_a[sig] += 1
                bb_map_a[sig] = bb
        if glb is not None:
            for pr in glb.primitives:
                sig, bb = _gerber_prim_sig_and_bbox(pr)
                cnt_b[sig] += 1
                bb_map_b[sig] = bb

        added_sigs = list((cnt_b - cnt_a).elements())
        removed_sigs = list((cnt_a - cnt_b).elements())
        diff_bbs = [bb_map_b[s] for s in added_sigs] + [bb_map_a[s] for s in removed_sigs]
        if gla is not None and glb is not None:
            local[role].update(diff_bbs)
        clusters = _cluster_bboxes(diff_bbs, gap_mm=2.0)
        gerber_changed = bool(added_sigs or removed_sigs) or ((gla is None) != (glb is None))
        src_expected = role in expected_changed_roles
        src_allowed = role in eff_allowed_roles

        layers_report[role] = {
            "rev_a": st_a,
            "rev_b": st_b,
            "added_primitives": len(added_sigs),
            "removed_primitives": len(removed_sigs),
            "changed": gerber_changed,
            "source_changed": src_allowed,
            "hotspot_bboxes": [
                {"bbox_mm": [round(v, 3) for v in bb], "changed_count": cnt, "nearest_components": _components_near_bbox(board_b, bb)}
                for bb, cnt in clusters[:12]
            ],
        }

        if gerber_changed and not src_allowed:
            desyncs.append(
                {
                    "code": "GERBER_ONLY_CHANGE",
                    "layer": role,
                    "message": f"Gerber {role} changed (+{len(added_sigs)}/-{len(removed_sigs)} primitives) with ZERO corresponding .epcb2 source change!",
                    "hotspot_bboxes": [[round(v, 3) for v in bb] for bb, _ in clusters[:6]],
                }
            )
        elif src_expected and not gerber_changed and (gla is not None and glb is not None):
            # Suppress false stale-Gerber desync when a mask/paste side is semantically empty
            # on BOTH revisions in BOTH source (.epcb2) and Gerber files.
            is_empty_mask_paste_side = (
                role in ("GTS", "GBS", "GTP", "GBP")
                and _gerber_layer_is_semantically_empty(gla)
                and _gerber_layer_is_semantically_empty(glb)
                and not _side_has_source_openings(board_b, role)
                and (board_a is None or not _side_has_source_openings(board_a, role))
            )
            if not is_empty_mask_paste_side:
                desyncs.append(
                    {
                        "code": "SOURCE_CHANGED_WITHOUT_GERBER_UPDATE",
                        "layer": role,
                        "message": f"Source .epcb2 changed on {role}, but Rev A and Rev B Gerber {role} files are identical (stale Gerber export!).",
                    }
                )

        if gerber_changed:
            side = side_by_role.get(role, "TOP")
            for bb, cnt in clusters[:10]:
                comps = set(_components_near_bbox(board_b, bb))
                events.append(
                    {
                        "bbox": bb,
                        "side": side,
                        "components": comps,
                        "change_type": f"gerber.{role.lower()}_only_changed" if not src_allowed else f"gerber.{role.lower()}_changed",
                        "gerber_roles": {role},
                        "is_gerber_only": not src_allowed,
                        "priority": 6 if not src_allowed else 2,
                    }
                )

    return {"layers": layers_report, "source_vs_gerber_desyncs": desyncs}, events, desyncs


# ---------------------------------------------------------------------------
# 7. Hotspot Clustering & Visual Rendering
# ---------------------------------------------------------------------------

def _cluster_events_to_hotspots(events: List[Dict[str, Any]], gap_mm: float = 2.5) -> List[Dict[str, Any]]:
    if not events:
        return []
    n = len(events)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i in range(n):
        for j in range(i + 1, n):
            ei, ej = events[i], events[j]
            # Keep Gerber-only desync clusters cleanly grouped if overlapping on same side
            side_compat = (ei["side"] == ej["side"]) or (ei["side"] == "BOTH") or (ej["side"] == "BOTH")
            if not side_compat:
                continue
            shared_comp = bool(ei["components"] and ej["components"] and (ei["components"] & ej["components"]))
            if shared_comp or _bbox_gap(ei["bbox"], ej["bbox"]) <= gap_mm:
                union(i, j)

    groups: Dict[int, List[Dict[str, Any]]] = {}
    for i, ev in enumerate(events):
        groups.setdefault(find(i), []).append(ev)

    hotspots: List[Dict[str, Any]] = []
    for evs in groups.values():
        bb = _bbox_union([e["bbox"] for e in evs])
        sides = {e["side"] for e in evs}
        if "BOTH" in sides or ("TOP" in sides and "BOT" in sides):
            side = "BOTH"
        else:
            side = next(iter(sides), "TOP")
        comps = sorted(set().union(*(e["components"] for e in evs)), key=_natural_ref_key)
        ctypes = sorted({e["change_type"] for e in evs})
        groles = sorted(set().union(*(e.get("gerber_roles") or set() for e in evs)))
        is_gerber_only = all(bool(e.get("is_gerber_only", False)) for e in evs) and bool(groles)
        score = max(int(e.get("priority", 1)) for e in evs) * 10 + len(ctypes) * 2 + min(len(evs), 10)
        hotspots.append(
            {
                "hotspot_id": "",
                "side": side,
                "components": comps,
                "change_types": ctypes,
                "gerber_layers": groles,
                "is_gerber_only": is_gerber_only,
                "render_source": "gerber" if all(ct.startswith("gerber.") for ct in ctypes) else "eprj3",
                "bbox_mm": [round(v, 3) for v in bb],
                "event_count": len(evs),
                "rank_score": score,
                "rendered_images": [],
            }
        )

    hotspots.sort(key=lambda h: (-h["rank_score"], h["side"], h["components"][0] if h["components"] else "", h["bbox_mm"][0]))
    for idx, h in enumerate(hotspots, start=1):
        h["hotspot_id"] = f"HS-{idx:02d}"
    return hotspots


def _pick_onion_layer(hotspot: Dict[str, Any]) -> str:
    groles = set(hotspot.get("gerber_layers") or [])
    ctypes = hotspot.get("change_types") or []
    side = hotspot.get("side", "TOP")
    # Prioritize silkscreen / paste / drill / side copper
    for pref in ("GTP", "GBP", "GTO", "GBO", "DRL", "GTS", "GBS", "GBL", "GTL", "G1", "G2"):
        if pref in groles:
            return pref
    if hotspot.get("render_source") == "gerber" and groles:
        return sorted(groles)[0]
    if any(ct.startswith("silk.") for ct in ctypes):
        return "GBO" if side == "BOT" else "GTO"
    if any(ct.startswith("via.") for ct in ctypes):
        return "DRL"
    return "GBL" if side == "BOT" else "GTL"


def _render_diff_hotspots(
    board_a: BoardModel,
    board_b: BoardModel,
    fab_a: Optional[FabPack],
    fab_b: Optional[FabPack],
    hotspots: List[Dict[str, Any]],
    out_dir: Path,
    render_mode: str,
    max_hotspots: int,
) -> List[str]:
    if render_mode == "none" or max_hotspots <= 0:
        return []
    hs_dir = out_dir / "hotspots"
    hs_dir.mkdir(parents=True, exist_ok=True)
    generated: List[str] = []

    want_sbs = render_mode in ("side_by_side", "both")
    want_onion = render_mode in ("onion_diff", "both")

    for hs in hotspots[:max_hotspots]:
        hid = hs["hotspot_id"]
        side = hs["side"]
        flip_x = (side == "BOT")
        bb_raw = hs["bbox_mm"]
        bb: BBox = (float(bb_raw[0]), float(bb_raw[1]), float(bb_raw[2]), float(bb_raw[3]))
        # Ensure readable minimum window span
        span = max(bb[2] - bb[0], bb[3] - bb[1])
        margin = 1.8 if span < 8.0 else 2.2
        render_gerber = (hs.get("render_source") == "gerber") and (fab_a is not None and fab_b is not None)
        preset = "bottom_check" if side == "BOT" else ("top_check" if side == "TOP" else "all")
        comp_tag = "_".join(hs["components"][:2]) if hs["components"] else "region"
        safe_tag = re.sub(r"[^A-Za-z0-9_.-]+", "_", comp_tag)

        if want_sbs:
            sbs_path = hs_dir / f"{hid}_{safe_tag}_side_by_side.png"
            opts = RenderOptions(
                preset=preset,
                flip_x=flip_x,
                source_mode="gerber" if render_gerber else "eprj3",
                compare_mode="side_by_side",
                focus_bbox=bb,
                margin_mm=margin,
                annotate_spec=None if render_gerber else "pin1,pin_num,cpl_arrow",
                show_grid=True,
                show_legend=True,
            )
            res = render_board_view(
                board_a,
                opts,
                output_path=sbs_path,
                fab_pack=fab_a,
                compare_board=board_b,
                compare_fab=fab_b,
            )
            if res.output_path:
                hs["rendered_images"].append(res.output_path)
                generated.append(res.output_path)

        if want_onion:
            layer_role = _pick_onion_layer(hs)
            if render_gerber and not all(
                pack and (pack.drill_files if layer_role == "DRL" else layer_role in pack.gerbers)
                for pack in (fab_a, fab_b)
            ):
                hs["onion_skipped"] = f"Missing {layer_role} in one or both manufacturing packs"
                continue
            onion_path = hs_dir / f"{hid}_{safe_tag}_onion_{layer_role}.png"
            opts_o = RenderOptions(
                preset=preset,
                flip_x=flip_x,
                source_mode="gerber" if render_gerber else "eprj3",
                compare_mode="onion_diff",
                compare_layer=layer_role,
                focus_bbox=bb,
                margin_mm=margin,
                show_grid=True,
                show_legend=True,
            )
            res_o = render_board_view(
                board_a,
                opts_o,
                output_path=onion_path,
                fab_pack=fab_a,
                compare_board=board_b,
                compare_fab=fab_b if render_gerber else None,
            )
            if res_o.output_path:
                hs["rendered_images"].append(res_o.output_path)
                generated.append(res_o.output_path)

    return generated


# ---------------------------------------------------------------------------
# Regression Gate Helper (`diff --gate`)
# ---------------------------------------------------------------------------

_GateKey = Tuple[str, str, str, Optional[Tuple[float, float]], bool]


def _finding_gate_key(finding: Dict[str, Any]) -> _GateKey:
    """Deterministic key matching check findings across Rev A and Rev B."""
    rule_id = str(finding.get("rule_id") or "")
    metrics = finding.get("metrics") if isinstance(finding.get("metrics"), dict) else {}
    code = str(metrics.get("code") or "")
    comp = str(finding.get("component") or metrics.get("component") or "").strip()
    loc_raw = finding.get("location_mm")
    loc_key: Optional[Tuple[float, float]] = None
    if isinstance(loc_raw, (list, tuple)) and len(loc_raw) >= 2:
        try:
            loc_key = (round(float(loc_raw[0]), 1), round(float(loc_raw[1]), 1))
        except (TypeError, ValueError):
            loc_key = None
    # Only existing errors can offset errors in the new revision.
    return (rule_id, code, comp, loc_key, finding["severity"].upper() == "ERROR")


def _compact_gate_finding(finding: Dict[str, Any]) -> Dict[str, Any]:
    metrics = finding.get("metrics") if isinstance(finding.get("metrics"), dict) else {}
    comp = str(finding.get("component") or metrics.get("component") or "").strip() or None
    return {
        "rule_id": str(finding.get("rule_id") or ""),
        "severity": str(finding.get("severity") or "ERROR").upper(),
        "code": str(metrics.get("code") or ""),
        "component": comp,
        "location_mm": finding.get("location_mm"),
        "message": str(finding.get("message") or ""),
    }


def _evaluate_diff_gate(
    board_a: BoardModel,
    board_b: BoardModel,
    *,
    fab_a: Optional[FabPack] = None,
    fab_b: Optional[FabPack] = None,
    check_a: Optional[str | Path | Dict[str, Any]] = None,
    check_b: Optional[str | Path | Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compare Rev A vs Rev B deterministic check findings and classify resolved/persisted/regressed."""
    from .rules import run_checks

    def _load_or_run(
        option: str,
        src: Optional[str | Path | Dict[str, Any]],
        board: BoardModel,
        fab: Optional[FabPack],
    ) -> List[Dict[str, Any]]:
        if isinstance(src, dict):
            data = src
        elif src is not None:
            try:
                data = json.loads(Path(src).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot read {option} report {src}: {exc}") from exc
        else:
            data = run_checks(board=board, fab=fab, run_format_validate=False)
        raw_findings = data.get("findings") if isinstance(data, dict) else None
        if not isinstance(raw_findings, list) or any(
            not isinstance(f, dict)
            or not isinstance(f.get("rule_id"), str)
            or not f["rule_id"].strip()
            or not isinstance(f.get("severity"), str)
            or f["severity"].upper() not in ("INFO", "WARNING", "ERROR")
            for f in raw_findings
        ):
            raise ValueError(
                f"{option} requires a findings array with rule_id and severity for each finding. "
                "Use check --full-json --json-out FILE or check_report.json from --out-dir."
            )
        return raw_findings

    findings_a = _load_or_run("--check-a", check_a, board_a, fab_a)
    findings_b = _load_or_run("--check-b", check_b, board_b, fab_b)

    buckets_a: Dict[_GateKey, List[Dict[str, Any]]] = {}
    for fa in findings_a:
        buckets_a.setdefault(_finding_gate_key(fa), []).append(fa)

    persisted: List[Dict[str, Any]] = []
    regressed: List[Dict[str, Any]] = []
    for fb in findings_b:
        k = _finding_gate_key(fb)
        bucket = buckets_a.get(k)
        if bucket:
            bucket.pop(0)
            persisted.append(_compact_gate_finding(fb))
        else:
            regressed.append(_compact_gate_finding(fb))

    resolved: List[Dict[str, Any]] = []
    for rem in buckets_a.values():
        for fa in rem:
            resolved.append(_compact_gate_finding(fa))

    regressed_errors = sum(1 for item in regressed if item["severity"] == "ERROR")
    return {
        "passed": regressed_errors == 0,
        "resolved": resolved,
        "persisted": persisted,
        "regressed": regressed,
        "counts": {
            "resolved": len(resolved),
            "persisted": len(persisted),
            "regressed": len(regressed),
            "regressed_errors": regressed_errors,
        },
    }


# ---------------------------------------------------------------------------
# Public Entry Points
# ---------------------------------------------------------------------------

def diff_boards(
    board_a: BoardModel,
    board_b: BoardModel,
    *,
    fab_a: Optional[FabPack] = None,
    fab_b: Optional[FabPack] = None,
    out_dir: Optional[str | Path] = None,
    render: bool = False,
    render_mode: Optional[str] = None,
    max_hotspots: int = 8,
    gate: bool = False,
    check_a: Optional[str | Path | Dict[str, Any]] = None,
    check_b: Optional[str | Path | Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute a 100% read-only deterministic cross-revision diff report."""
    comp_diff, comp_events = _diff_components(board_a, board_b)
    source_boxes: _LayerBoxes = defaultdict(set)
    gerber_boxes: _LayerBoxes = defaultdict(set)
    pad_diff, pad_events, pad_roles = _diff_pads(board_a, board_b, source_boxes)
    via_diff, via_events = _diff_vias(board_a, board_b, source_boxes)
    silk_diff, silk_events, silk_roles = _diff_silkscreen(board_a, board_b, source_boxes)
    copper_diff, copper_events, copper_roles = _diff_copper(board_a, board_b, source_boxes)
    outline_diff, outline_events, outline_allowed_roles = _diff_outlines(board_a, board_b, source_boxes)
    cpl_diff, cpl_events = _diff_cpl(fab_a, fab_b, board_b)
    bom_diff = _diff_bom(fab_a, fab_b)

    # Separate required Gerber updates (expected) from legitimate co-changing layers (allowed)
    expected_changed_roles: Set[str] = set(pad_roles) | set(silk_roles) | set(copper_roles)
    allowed_changed_roles: Set[str] = set(expected_changed_roles) | set(outline_allowed_roles)
    if "DRL" in pad_roles:
        allowed_changed_roles |= {"G1", "G2", "GTS", "GBS"}
    if sum(via_diff["counts"].values()) > 0:
        expected_changed_roles |= {"DRL", "GTL", "GBL"}
        allowed_changed_roles |= {"DRL", "GTL", "GBL", "G1", "G2", "GTS", "GBS"}
    for ev in comp_events:
        ev_roles = set(ev.get("gerber_roles") or set())
        expected_changed_roles |= ev_roles
        allowed_changed_roles |= ev_roles
    if board_a.design_rules != board_b.design_rules:
        if board_a.design_rules.solder_pad_top_expan_mm != board_b.design_rules.solder_pad_top_expan_mm:
            allowed_changed_roles.add("GTS")
            if _side_has_source_openings(board_a, "GTS") or _side_has_source_openings(board_b, "GTS"):
                expected_changed_roles.add("GTS")
        if board_a.design_rules.solder_pad_bot_expan_mm != board_b.design_rules.solder_pad_bot_expan_mm:
            allowed_changed_roles.add("GBS")
            if _side_has_source_openings(board_a, "GBS") or _side_has_source_openings(board_b, "GBS"):
                expected_changed_roles.add("GBS")
        if board_a.design_rules.paste_pad_top_expan_mm != board_b.design_rules.paste_pad_top_expan_mm:
            allowed_changed_roles.add("GTP")
            if _side_has_source_openings(board_a, "GTP") or _side_has_source_openings(board_b, "GTP"):
                expected_changed_roles.add("GTP")
        if board_a.design_rules.paste_pad_bot_expan_mm != board_b.design_rules.paste_pad_bot_expan_mm:
            allowed_changed_roles.add("GBP")
            if _side_has_source_openings(board_a, "GBP") or _side_has_source_openings(board_b, "GBP"):
                expected_changed_roles.add("GBP")

    gerber_diff, gerber_events, desyncs = _diff_gerbers(
        fab_a,
        fab_b,
        board_b,
        expected_changed_roles,
        local=gerber_boxes,
        allowed_changed_roles=allowed_changed_roles,
        board_a=board_a,
    )

    all_events = comp_events + pad_events + via_events + silk_events + copper_events + outline_events + cpl_events + gerber_events
    hotspots = _cluster_events_to_hotspots(all_events)

    # Resolve effective render mode
    eff_render_mode = render_mode
    if eff_render_mode is None:
        eff_render_mode = "both" if render else "none"
    if render and eff_render_mode == "none":
        eff_render_mode = "both"

    generated_images: List[str] = []
    if eff_render_mode != "none":
        if out_dir is None:
            raise ValueError("Rendering diff hotspots (--render / --render-mode) requires --out-dir.")
        generated_images = _render_diff_hotspots(
            board_a,
            board_b,
            fab_a,
            fab_b,
            hotspots,
            Path(out_dir),
            eff_render_mode,
            max_hotspots=max_hotspots,
        )

    total_changes = (
        sum(comp_diff["counts"].values())
        + sum(pad_diff["counts"].values())
        + sum(via_diff["counts"].values())
        + sum(silk_diff["counts"].values())
        + sum(copper_diff["counts"].values())
        + (1 if outline_diff["board_outline_changed"] else 0)
        + (1 if outline_diff["stiffener_outlines_changed"] else 0)
        + (sum(cpl_diff["counts"].values()) if cpl_diff else 0)
        + (sum(bom_diff["counts"].values()) if bom_diff else 0)
        + (sum(1 for l in gerber_diff["layers"].values() if l.get("changed")) if gerber_diff else 0)
        + len(desyncs)
    )

    report: Dict[str, Any] = {
        "schema_version": "1.0",
        "rev_a": {"title": board_a.title, "epcb_path": board_a.epcb_path, "component_count": len(board_a.components), "via_count": len(board_a.vias)},
        "rev_b": {"title": board_b.title, "epcb_path": board_b.epcb_path, "component_count": len(board_b.components), "via_count": len(board_b.vias)},
        "has_changes": total_changes > 0,
        "summary": {
            "components": comp_diff["counts"],
            "pads": pad_diff["counts"],
            "vias": via_diff["counts"],
            "silkscreen": silk_diff["counts"],
            "copper": copper_diff["counts"],
            "outlines": outline_diff,
            "cpl": cpl_diff["counts"] if cpl_diff else None,
            "bom": bom_diff["counts"] if bom_diff else None,
            "gerber_changed_layers": sorted(r for r, v in (gerber_diff["layers"].items() if gerber_diff else []) if v.get("changed")),
            "source_vs_gerber_desync_count": len(desyncs),
            "hotspot_count": len(hotspots),
            "rendered_image_count": len(generated_images),
        },
        "components": comp_diff,
        "pads": pad_diff,
        "vias": via_diff,
        "silkscreen": silk_diff,
        "copper": copper_diff,
        "cpl": cpl_diff,
        "bom": bom_diff,
        "gerber": gerber_diff,
        "source_vs_gerber_desyncs": desyncs,
        "local_changes": _local_changes(source_boxes, gerber_boxes),
        "hotspots": hotspots,
        "generated_images": generated_images,
        "report_path": None,
    }

    if gate or check_a is not None or check_b is not None:
        report["gate"] = _evaluate_diff_gate(
            board_a,
            board_b,
            fab_a=fab_a,
            fab_b=fab_b,
            check_a=check_a,
            check_b=check_b,
        )

    if out_dir is not None:
        out_p = Path(out_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        rp = out_p / "diff_report.json"
        report["report_path"] = str(rp)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    return report


def diff_revisions(
    rev_a: str | Path,
    rev_b: str | Path,
    *,
    gerber_a: Optional[str | Path] = None,
    gerber_b: Optional[str | Path] = None,
    cpl_a: Optional[str | Path] = None,
    cpl_b: Optional[str | Path] = None,
    bom_a: Optional[str | Path] = None,
    bom_b: Optional[str | Path] = None,
    out_dir: Optional[str | Path] = None,
    render: bool = False,
    render_mode: Optional[str] = None,
    max_hotspots: int = 8,
    gate: bool = False,
    check_a: Optional[str | Path] = None,
    check_b: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Load Revision A & Revision B (`.eprj3`/`.epcb2` + optional fab packs) and run `diff_boards`."""
    board_a = parse_eprj3(rev_a)
    board_b = parse_eprj3(rev_b)
    fab_a = load_fab_pack(gerber_a, bom_path=bom_a, cpl_path=cpl_a) if (gerber_a or bom_a or cpl_a) else None
    fab_b = load_fab_pack(gerber_b, bom_path=bom_b, cpl_path=cpl_b) if (gerber_b or bom_b or cpl_b) else None
    return diff_boards(
        board_a,
        board_b,
        fab_a=fab_a,
        fab_b=fab_b,
        out_dir=out_dir,
        render=render,
        render_mode=render_mode,
        max_hotspots=max_hotspots,
        gate=gate,
        check_a=check_a,
        check_b=check_b,
    )


def summarize_diff_report(report: Dict[str, Any], *, max_items: int = 10) -> Dict[str, Any]:
    """Build a compact deterministic summary of a full diff report for LLM-friendly stdout."""
    def _clip(seq: Any) -> Any:
        if isinstance(seq, list):
            return seq[:max_items]
        return seq

    compact_gerber = None
    if isinstance(report.get("gerber"), dict):
        compact_gerber = {
            role: {
                "changed": info.get("changed"),
                "source_changed": info.get("source_changed"),
                "added": info.get("added_primitives", info.get("added_drills", 0)),
                "removed": info.get("removed_primitives", info.get("removed_drills", 0)),
                "hotspot_count": len(info.get("hotspot_bboxes") or []),
            }
            for role, info in (report["gerber"].get("layers") or {}).items()
            if info.get("changed") or info.get("source_changed")
        }

    out: Dict[str, Any] = {
        "schema_version": report.get("schema_version", "1.0"),
        "rev_a": report.get("rev_a"),
        "rev_b": report.get("rev_b"),
        "has_changes": report.get("has_changes", False),
        "report_path": report.get("report_path"),
        "summary": report.get("summary"),
        "source_vs_gerber_desyncs": report.get("source_vs_gerber_desyncs", []),
        "highlights": {
            "components_changed": {
                k: _clip(v)
                for k, v in (report.get("components") or {}).items()
                if k != "counts" and v
            },
            "vias_changed": {
                k: _clip(v)
                for k, v in (report.get("vias") or {}).items()
                if k != "counts" and v
            },
            "silkscreen_changed": {
                k: _clip(v)
                for k, v in (report.get("silkscreen") or {}).items()
                if k != "counts" and v
            },
            "cpl_changed": (
                {k: _clip(v) for k, v in report["cpl"].items() if k != "counts" and v}
                if isinstance(report.get("cpl"), dict)
                else None
            ),
            "gerber_changed_layers": compact_gerber,
        },
        "local_changes": [
            {**row, "source": row["source"][:min(3, max_items)], "gerber": row["gerber"][:min(3, max_items)]}
            for row in report.get("local_changes", [])
        ],
        "hotspots": _clip(report.get("hotspots") or []),
        "generated_images": report.get("generated_images") or [],
    }
    if "gate" in report:
        gate = dict(report["gate"])
        omitted = {}
        for key in ("regressed", "resolved", "persisted"):
            findings = gate.get(key) or []
            if len(findings) > max_items:
                ordered = sorted(findings, key=lambda f: f.get("severity") != "ERROR")
                gate[key] = _clip(ordered)
                omitted[key] = len(findings) - len(gate[key])
        if omitted:
            gate["truncated"] = omitted
        out["gate"] = gate
    return out
