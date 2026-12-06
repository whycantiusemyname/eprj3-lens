"""Reference-plane split detection & geodesic return-path detour analyzer on eprj3-lens BoardModel."""

from __future__ import annotations

import heapq
import math
import time
from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
from scipy import sparse
from scipy.sparse.csgraph import dijkstra

from ..models import BoardModel, Point2D
from .models import (
    ReturnPathResult,
    ReturnPathSpec,
    Severity,
    SplitCrossing,
)
from .rasterizer import RasterGrid, rasterize_net_from_board


def _ring_area(pts: Sequence[Point2D]) -> float:
    """Unsigned shoelace area (mm^2) of a 2D polygon ring."""
    n = len(pts)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return 0.5 * abs(acc)


def auto_detect_signal_and_ref_layers(
    board: BoardModel,
    signal_net: str,
    reference_net: str = "GND",
) -> Tuple[int, int]:
    """Auto-detect (signal_layer, reference_layer) for a signal/reference net pair.

    Picks the copper layer (1 or 2) with the most track length on ``signal_net``
    (falling back to other copper layers only if neither 1 nor 2 has tracks),
    and picks the opposite copper layer (2 if signal is on 1, else 1) if
    ``reference_net`` has copper there, otherwise whichever layer has the most
    ``reference_net`` copper.
    """
    sig_len_by_layer: Dict[int, float] = {1: 0.0, 2: 0.0}
    other_sig_len: Dict[int, float] = defaultdict(float)

    for tr in board.tracks:
        if tr.net != signal_net:
            continue
        seg_len = math.hypot(tr.x2 - tr.x1, tr.y2 - tr.y1)
        if tr.layer_id in (1, 2):
            sig_len_by_layer[tr.layer_id] += seg_len
        elif 15 <= tr.layer_id <= 46:
            other_sig_len[tr.layer_id] += seg_len

    if sig_len_by_layer[1] > 0.0 or sig_len_by_layer[2] > 0.0:
        signal_layer = 1 if sig_len_by_layer[1] >= sig_len_by_layer[2] else 2
    elif other_sig_len:
        signal_layer = max(other_sig_len.items(), key=lambda kv: kv[1])[0]
    else:
        signal_layer = 1

    # Measure layer-specific reference copper score (area proxy in mm^2)
    ref_copper: Dict[int, float] = defaultdict(float)
    for pour in board.pours:
        if pour.net != reference_net:
            continue
        if pour.filled_polygons:
            for poly_rings in pour.filled_polygons:
                if poly_rings:
                    area = _ring_area(poly_rings[0])
                    for hole in poly_rings[1:]:
                        area -= _ring_area(hole)
                    ref_copper[pour.layer_id] += max(area, 0.0)
        elif pour.boundary:
            ref_copper[pour.layer_id] += _ring_area(pour.boundary)

    for fill in board.fills:
        if fill.net != reference_net:
            continue
        if fill.rings:
            ref_copper[fill.layer_id] += _ring_area(fill.rings[0])

    for tr in board.tracks:
        if tr.net != reference_net:
            continue
        seg_len = math.hypot(tr.x2 - tr.x1, tr.y2 - tr.y1)
        ref_copper[tr.layer_id] += seg_len * max(tr.width, 0.1)

    for pad in board.pads:
        if pad.net != reference_net:
            continue
        if pad.layer_id in (1, 2) or 15 <= pad.layer_id <= 46:
            ref_copper[pad.layer_id] += max(pad.width * pad.height, 0.05)

    opp_layer = 2 if signal_layer == 1 else 1
    inner_ref_layers = sorted(
        lid for lid, score in ref_copper.items() if 15 <= lid <= 46 and score > 0.0
    )
    if inner_ref_layers:
        # On 4+ layer boards, pick the inner reference layer with dominant copper area
        # (preferring the physically adjacent inner layer when areas are comparable >= 50%).
        max_inner_lid = max(inner_ref_layers, key=lambda lid: ref_copper.get(lid, 0.0))
        max_inner_area = ref_copper.get(max_inner_lid, 0.0)
        adj_inner = inner_ref_layers[0] if signal_layer == 1 else inner_ref_layers[-1]
        preferred_inner = adj_inner if ref_copper.get(adj_inner, 0.0) >= 0.5 * max_inner_area else max_inner_lid
        if ref_copper.get(preferred_inner, 0.0) >= max(ref_copper.get(opp_layer, 0.0) * 0.25, 1.0):
            reference_layer = preferred_inner
        elif ref_copper.get(opp_layer, 0.0) > 0.0:
            reference_layer = opp_layer
        else:
            reference_layer = preferred_inner
    elif ref_copper.get(opp_layer, 0.0) > 0.0:
        reference_layer = opp_layer
    elif ref_copper:
        # Pick whichever copper layer has the most reference copper
        copper_candidates = [
            (lid, score)
            for lid, score in ref_copper.items()
            if (lid in (1, 2) or 15 <= lid <= 46) and score > 0.0
        ]
        if copper_candidates:
            reference_layer = max(copper_candidates, key=lambda kv: kv[1])[0]
        else:
            reference_layer = opp_layer
    else:
        reference_layer = opp_layer

    return signal_layer, reference_layer


def _dijkstra_tree_farthest(
    start: int,
    adj: Dict[int, List[Tuple[int, float]]],
) -> Tuple[int, float, Dict[int, int]]:
    """Run weighted Dijkstra from ``start`` on a small segment graph and return farthest node."""
    dist: Dict[int, float] = {start: 0.0}
    prev: Dict[int, int] = {}
    pq: List[Tuple[float, int]] = [(0.0, start)]

    while pq:
        d, u = heapq.heappop(pq)
        if d > dist.get(u, float("inf")):
            continue
        for v, w in adj[u]:
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(pq, (nd, v))

    far_node = start
    far_dist = -1.0
    for node, d in dist.items():
        if d > far_dist:
            far_dist = d
            far_node = node
    return far_node, far_dist, prev


def _chain_signal_polyline(
    board: BoardModel,
    signal_net: str,
    signal_layer: int,
    tol_mm: float = 0.15,
) -> List[Point2D]:
    """Chain tracks on ``(signal_net, signal_layer)`` into a continuous ordered polyline.

    Handles arbitrary multi-segment chains, T-branches, stubs, closed loops, and
    disconnected islands (e.g., when a signal changes layers via vias) cleanly by
    building a topological endpoint graph and extracting the longest continuous
    copper path without inventing air-wire jumps across unrelated branches.
    """
    raw_segs: List[Tuple[Point2D, Point2D, float]] = []
    for tr in board.tracks:
        if tr.net == signal_net and tr.layer_id == signal_layer:
            p0 = (tr.x1, tr.y1)
            p1 = (tr.x2, tr.y2)
            seg_len = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            if seg_len > 1e-6:
                raw_segs.append((p0, p1, seg_len))

    if not raw_segs:
        return []
    if len(raw_segs) == 1:
        return [raw_segs[0][0], raw_segs[0][1]]

    # Snap closely matching endpoints within tol_mm into canonical graph vertices
    node_pts: List[Point2D] = []

    def get_or_add_node(pt: Point2D) -> int:
        best_idx = -1
        best_d = tol_mm
        px, py = pt
        for idx, (nx, ny) in enumerate(node_pts):
            d = math.hypot(px - nx, py - ny)
            if d <= best_d:
                best_d = d
                best_idx = idx
        if best_idx >= 0:
            return best_idx
        node_pts.append(pt)
        return len(node_pts) - 1

    adj: Dict[int, List[Tuple[int, float]]] = defaultdict(list)
    edge_best: Dict[Tuple[int, int], float] = {}

    for p0, p1, seg_len in raw_segs:
        u = get_or_add_node(p0)
        v = get_or_add_node(p1)
        if u == v:
            continue
        key = (u, v) if u < v else (v, u)
        if key not in edge_best or seg_len < edge_best[key]:
            edge_best[key] = seg_len

    for (u, v), w in edge_best.items():
        adj[u].append((v, w))
        adj[v].append((u, w))

    # Also bridge track endpoints that land on the same pad of (signal_net, signal_layer|12)
    # when a trace enters one side of a pad and exits the other without meeting at the exact center.
    sig_pads = [
        pad
        for pad in board.pads
        if pad.net == signal_net and (pad.layer_id == signal_layer or pad.layer_id == 12)
    ]
    if sig_pads:
        for pad in sig_pads:
            rad = 0.5 * math.hypot(pad.width, pad.height) + tol_mm
            touching = [
                idx
                for idx, (nx, ny) in enumerate(node_pts)
                if math.hypot(nx - pad.cx, ny - pad.cy) <= rad
            ]
            if len(touching) >= 2:
                # Connect pairs not already directly linked
                for i in range(len(touching)):
                    for j in range(i + 1, len(touching)):
                        u, v = touching[i], touching[j]
                        key = (u, v) if u < v else (v, u)
                        if key not in edge_best:
                            d_uv = math.hypot(
                                node_pts[u][0] - node_pts[v][0],
                                node_pts[u][1] - node_pts[v][1],
                            )
                            if d_uv > 1e-6:
                                edge_best[key] = d_uv
                                adj[u].append((v, d_uv))
                                adj[v].append((u, d_uv))

    if not adj:
        return [raw_segs[0][0], raw_segs[0][1]]

    # Decompose into connected components and extract the longest continuous copper path
    visited: Set[int] = set()
    best_path_nodes: List[int] = []
    best_path_len = -1.0

    for seed in range(len(node_pts)):
        if seed in visited or seed not in adj:
            continue
        comp: List[int] = []
        stack = [seed]
        visited.add(seed)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nb, _ in adj[cur]:
                if nb not in visited:
                    visited.add(nb)
                    stack.append(nb)

        # Case A: pure simple cycle (all vertices have degree 2) -> walk the full loop
        if len(comp) >= 3 and all(len(adj[n]) == 2 for n in comp):
            start_n = comp[0]
            loop_nodes = [start_n]
            loop_len = 0.0
            prev_n = -1
            cur_n = start_n
            for _ in range(len(comp)):
                nxt_n, w = adj[cur_n][0]
                if nxt_n == prev_n:
                    nxt_n, w = adj[cur_n][1]
                loop_len += w
                loop_nodes.append(nxt_n)
                prev_n, cur_n = cur_n, nxt_n
                if cur_n == start_n:
                    break
            if loop_len > best_path_len:
                best_path_len = loop_len
                best_path_nodes = loop_nodes
            continue

        # Case B: general chain / branched tree -> 2-pass Dijkstra diameter
        leaves = [n for n in comp if len(adj[n]) == 1]
        probe = leaves[0] if leaves else comp[0]
        end_a, _, _ = _dijkstra_tree_farthest(probe, adj)
        end_b, path_len, prev_map = _dijkstra_tree_farthest(end_a, adj)

        path_nodes = [end_b]
        cur = end_b
        while cur != end_a and cur in prev_map:
            cur = prev_map[cur]
            path_nodes.append(cur)
        path_nodes.reverse()

        if path_len > best_path_len:
            best_path_len = path_len
            best_path_nodes = path_nodes

    if len(best_path_nodes) < 2:
        return [raw_segs[0][0], raw_segs[0][1]]

    return [node_pts[idx] for idx in best_path_nodes]


def _sample_polyline(pts: Sequence[Point2D], step_mm: float = 0.2) -> Tuple[List[Point2D], float]:
    """Uniformly sample polyline at ``step_mm`` and return ``(samples, total_length_mm)``."""
    if len(pts) < 2:
        return list(pts), 0.0
    samples: List[Point2D] = [pts[0]]
    total_len = 0.0
    step = max(step_mm, 1e-4)
    for a, b in zip(pts[:-1], pts[1:]):
        seg_len = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg_len < 1e-6:
            continue
        total_len += seg_len
        n = max(1, int(math.ceil(seg_len / step)))
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        for k in range(1, n + 1):
            t = k / n
            samples.append((a[0] + t * dx, a[1] + t * dy))
    return samples, total_len


def _build_8conn_graph(
    active: np.ndarray,
    pitch_mm: float,
) -> Tuple[sparse.csr_matrix, np.ndarray, np.ndarray, np.ndarray]:
    """Build 8-connected weighted geodesic graph on active 2D reference copper cells."""
    ny, nx = active.shape
    ids = np.full((ny, nx), -1, dtype=np.int32)
    ay, ax = np.where(active)
    n = len(ay)
    if n == 0:
        return sparse.csr_matrix((0, 0)), ids, ay, ax
    ids[ay, ax] = np.arange(n, dtype=np.int32)

    rows: List[np.ndarray] = []
    cols: List[np.ndarray] = []
    weights: List[np.ndarray] = []
    diag_w = pitch_mm * math.sqrt(2.0)

    offsets = (
        (0, 1, pitch_mm),
        (1, 0, pitch_mm),
        (1, 1, diag_w),
        (1, -1, diag_w),
    )
    for dy, dx, w in offsets:
        y0_s = slice(0, ny - dy if dy > 0 else ny)
        y1_s = slice(dy, ny)
        if dx >= 0:
            x0_s = slice(0, nx - dx if dx > 0 else nx)
            x1_s = slice(dx, nx)
        else:
            x0_s = slice(-dx, nx)
            x1_s = slice(0, nx + dx)
        u = ids[y0_s, x0_s]
        v = ids[y1_s, x1_s]
        m = (u >= 0) & (v >= 0)
        if np.any(m):
            uf = u[m]
            vf = v[m]
            wf = np.full(len(uf), w, dtype=np.float64)
            rows.extend([uf, vf])
            cols.extend([vf, uf])
            weights.extend([wf, wf])

    if not rows:
        return sparse.csr_matrix((n, n)), ids, ay, ax
    r_all = np.concatenate(rows)
    c_all = np.concatenate(cols)
    w_all = np.concatenate(weights)
    graph = sparse.csr_matrix((w_all, (r_all, c_all)), shape=(n, n))
    return graph, ids, ay, ax


def _nearest_active_node(
    grid: RasterGrid,
    ids: np.ndarray,
    ay: np.ndarray,
    ax: np.ndarray,
    x_mm: float,
    y_mm: float,
) -> Optional[int]:
    if len(ay) == 0:
        return None
    iy, ix = grid.xy_to_ij(x_mm, y_mm)
    if ids[iy, ix] >= 0:
        return int(ids[iy, ix])
    xs, ys = grid.coords_1d()
    d2 = (xs[ax] - x_mm) ** 2 + (ys[ay] - y_mm) ** 2
    best = int(np.argmin(d2))
    return int(ids[ay[best], ax[best]])


def analyze_return_path(
    board: BoardModel,
    spec: ReturnPathSpec,
    pitch_mm: float = 0.20,
) -> ReturnPathResult:
    """Detect reference-plane splits and compute geodesic return-path detour ratio."""
    t0 = time.perf_counter()

    sig_poly = _chain_signal_polyline(board, spec.signal_net, spec.signal_layer)
    if len(sig_poly) < 2:
        raise ValueError(
            f"Signal net '{spec.signal_net}' has no trace on layer {spec.signal_layer}"
        )

    ref_grid = rasterize_net_from_board(
        board,
        spec.reference_net,
        pitch_mm=pitch_mm,
        layers=[spec.reference_layer],
    )
    eff_pitch = ref_grid.pitch_mm
    samples, sig_len = _sample_polyline(sig_poly, step_mm=eff_pitch)

    ref_cov = ref_grid.coverage[spec.reference_layer]
    ref_active = ref_cov > 0.25

    # Check continuous reference copper directly underneath each centerline sample point
    missing_flags: List[bool] = []
    for sx, sy in samples:
        iy, ix = ref_grid.xy_to_ij(sx, sy)
        missing_flags.append(not bool(ref_active[iy, ix]))

    # Extract contiguous split crossing intervals, filtering single-pixel edge jitter
    split_crossings: List[SplitCrossing] = []
    i = 0
    while i < len(missing_flags):
        if not missing_flags[i]:
            i += 1
            continue
        j = i
        while j < len(missing_flags) and missing_flags[j]:
            j += 1
        p_start = samples[i]
        p_end = samples[j - 1]
        gap_len = math.hypot(p_end[0] - p_start[0], p_end[1] - p_start[1])
        if (j - i) >= 2 or gap_len >= eff_pitch * 1.1:
            mid = samples[(i + j - 1) // 2]
            split_crossings.append(
                SplitCrossing(
                    start_mm=p_start,
                    end_mm=p_end,
                    center_mm=mid,
                    gap_length_mm=max(gap_len, eff_pitch),
                )
            )
        i = j

    # Geodesic shortest return path on active reference copper via 8-connected Dijkstra
    graph, ids, ay, ax = _build_8conn_graph(ref_active, eff_pitch)
    start_node = _nearest_active_node(ref_grid, ids, ay, ax, sig_poly[0][0], sig_poly[0][1])
    end_node = _nearest_active_node(ref_grid, ids, ay, ax, sig_poly[-1][0], sig_poly[-1][1])

    connected = False
    return_len = float("inf")
    return_pts: List[Point2D] = []

    if start_node is not None and end_node is not None and graph.shape[0] > 0:
        if start_node == end_node:
            connected = True
            return_len = 0.0
            return_pts = [ref_grid.ij_to_xy(int(ay[start_node]), int(ax[start_node]))]
        else:
            dist_arr, preds = dijkstra(
                graph,
                directed=False,
                indices=start_node,
                return_predecessors=True,
            )
            d_val = float(dist_arr[end_node])
            if math.isfinite(d_val):
                connected = True
                return_len = d_val
                cur = end_node
                path_nodes = [cur]
                while cur != start_node and cur >= 0:
                    cur = int(preds[cur])
                    if cur < 0:
                        break
                    path_nodes.append(cur)
                path_nodes.reverse()
                return_pts = [ref_grid.ij_to_xy(int(ay[nid]), int(ax[nid])) for nid in path_nodes]

    detour_ratio = (return_len / max(sig_len, 1e-6)) if connected else float("inf")
    has_split = len(split_crossings) > 0

    severity: Severity = "OK"
    if not connected or detour_ratio > spec.max_detour_ratio_blocker:
        severity = "BLOCKER"
    elif has_split or detour_ratio > spec.max_detour_ratio_warn:
        severity = "WARN"

    if not connected:
        rec = (
            f"Reference net '{spec.reference_net}' is completely split between signal endpoints! "
            f"Add a continuous {spec.reference_net} bridge on layer {spec.reference_layer} across the gap."
        )
    elif has_split:
        c0 = split_crossings[0]
        rec = (
            f"Signal '{spec.signal_net}' crosses {len(split_crossings)} split(s) in '{spec.reference_net}' "
            f"(primary gap at ({c0.center_mm[0]:.2f}, {c0.center_mm[1]:.2f}) mm, width ~{c0.gap_length_mm:.2f} mm), "
            f"forcing return current to detour {detour_ratio:.2f}x ({return_len:.2f} mm vs {sig_len:.2f} mm). "
            f"Bridge the reference plane across ({c0.center_mm[0]:.2f}, {c0.center_mm[1]:.2f}) mm or add stitching vias/caps."
        )
    elif detour_ratio > spec.max_detour_ratio_warn:
        rec = (
            f"Return path detour ratio is {detour_ratio:.2f}x ({return_len:.2f} mm vs {sig_len:.2f} mm). "
            f"Fill voids under '{spec.signal_net}' on layer {spec.reference_layer}."
        )
    else:
        rec = (
            f"Continuous '{spec.reference_net}' reference plane under '{spec.signal_net}' "
            f"(detour ratio {detour_ratio:.2f}x <= {spec.max_detour_ratio_warn:.2f}x)."
        )

    solve_time_ms = (time.perf_counter() - t0) * 1000.0

    return ReturnPathResult(
        signal_net=spec.signal_net,
        reference_net=spec.reference_net,
        signal_layer=spec.signal_layer,
        reference_layer=spec.reference_layer,
        signal_length_mm=sig_len,
        return_length_mm=return_len,
        detour_ratio=detour_ratio,
        has_split_crossing=has_split,
        connected=connected,
        split_crossings=split_crossings,
        severity=severity,
        solve_time_ms=solve_time_ms,
        signal_points_mm=sig_poly,
        return_points_mm=return_pts,
        ref_copper_mask=ref_active,
        grid_origin_mm=(ref_grid.origin_x_mm, ref_grid.origin_y_mm),
        grid_pitch_mm=eff_pitch,
        recommendation=rec,
    )
