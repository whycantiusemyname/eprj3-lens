"""Shared internal geometry and pad/outline helpers for built-in rules."""

from __future__ import annotations

import math
from typing import Any, List, Optional

from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

from ..models import BoardModel, Pad


def _extract_polygons(geom: Any) -> List[Polygon]:
    if geom is None or geom.is_empty:
        return []
    gtype = geom.geom_type
    if gtype == "Polygon":
        return [geom]
    if gtype == "MultiPolygon":
        return list(geom.geoms)
    if gtype == "GeometryCollection":
        out: List[Polygon] = []
        for g in geom.geoms:
            out.extend(_extract_polygons(g))
        return out
    return []


def _effective_solder_expansion_mm(board: BoardModel, pad: Pad, side: int) -> float:
    """Resolve effective solder mask expansion for a pad on side 1 (TOP) or 2 (BOT)."""
    if side == 1:
        if pad.top_solder_expansion is not None:
            return pad.top_solder_expansion
        if board.design_rules.solder_pad_top_expan_mm is not None:
            return board.design_rules.solder_pad_top_expan_mm
    else:
        if pad.bot_solder_expansion is not None:
            return pad.bot_solder_expansion
        if board.design_rules.solder_pad_bot_expan_mm is not None:
            return board.design_rules.solder_pad_bot_expan_mm
    return 0.0508


def _extract_board_outline_polygon(ctx: CheckContext) -> Tuple[Optional[Any], str]:
    """Build board interior polygon from real Gerber GKO first, falling back to board.board_outline."""
    gko = ctx.fab_layer("GKO")
    if gko is not None and gko.primitives:
        polys: List[Polygon] = []
        lines: List[LineString] = []
        for prim in gko.primitives:
            if not prim.polarity:
                continue
            if prim.kind == "polygon" and len(prim.points) >= 3:
                p = Polygon(prim.points)
                if not p.is_valid:
                    p = p.buffer(0)
                if not p.is_empty and p.area > 0.5:
                    polys.append(p)
            elif prim.kind in ("line", "arc") and len(prim.points) >= 2:
                pts = list(prim.points)
                # Direct closed ring check
                if len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 0.05:
                    p = Polygon(pts)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if not p.is_empty and p.area > 0.5:
                        polys.append(p)
                        continue
                # Split into 2-point segments so polygonize handles shared endpoints cleanly
                for i in range(len(pts) - 1):
                    if math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) > 1e-6:
                        lines.append(LineString([pts[i], pts[i + 1]]))

        if lines:
            # Snap coordinates slightly (0.001mm grid) to close tiny RS-274X rounding gaps
            snapped_lines = [
                LineString([(round(x, 3), round(y, 3)) for x, y in ls.coords])
                for ls in lines
            ]
            merged_lines = unary_union(snapped_lines)
            for p in polygonize(merged_lines):
                if not p.is_valid:
                    p = p.buffer(0)
                if not p.is_empty and p.area > 0.5:
                    polys.append(p)

        if polys:
            u = unary_union(polys)
            if not u.is_empty:
                return u, "GKO"

    # Fallback: BoardModel.board_outline (layer 11)
    if ctx.board.board_outline:
        b_polys: List[Polygon] = []
        b_lines: List[LineString] = []
        for ring in ctx.board.board_outline:
            if len(ring) >= 3:
                if math.hypot(ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]) <= 0.05 or len(ring) >= 3:
                    p = Polygon(ring)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if not p.is_empty and p.area > 0.5:
                        b_polys.append(p)
                        continue
            if len(ring) >= 2:
                for i in range(len(ring) - 1):
                    b_lines.append(LineString([ring[i], ring[i + 1]]))
        if b_lines:
            for p in polygonize(unary_union(b_lines)):
                if not p.is_valid:
                    p = p.buffer(0)
                if not p.is_empty and p.area > 0.5:
                    b_polys.append(p)
        if b_polys:
            u = unary_union(b_polys)
            if not u.is_empty:
                return u, "board_outline"

    return None, "none"


def _is_checkable_solder_mask_pad(pad: Pad, side: int) -> bool:
    """Return True if a pad should have a solder mask opening on side 1 (TOP) or 2 (BOT)."""
    if pad.layer_id == side:
        return True
    if pad.layer_id == 12:
        # Plated through-hole pad (skip pure non-plated mounting holes with no copper pad)
        if not pad.plated:
            return False
        if pad.hole_diameter > 0.0 and pad.hole_diameter >= min(pad.width, pad.height) - 1e-3:
            return False
        return True
    return False

