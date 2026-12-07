"""Decoupling capacitor to IC power/GND 3D physical loop distance & inductance evaluator."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np
from scipy import sparse
from scipy.sparse.csgraph import dijkstra

from ..models import BoardModel, Pad, Point2D
from .models import (
    DecouplingLoopResult,
    DecouplingSpec,
    Severity,
    StackupConfig,
)
from .rasterizer import RasterGrid, rasterize_net_from_board

_GND_NET_NAMES = frozenset({"GND", "PGND", "AGND", "DGND"})
_IC_REF_RE = re.compile(r"^U(?:\d|_|$)", re.IGNORECASE)
_CAP_REF_RE = re.compile(r"^C(?:P)?(?:\d|_|$)", re.IGNORECASE)


def _is_gnd_net(net_name: str) -> bool:
    return bool(net_name) and net_name.strip().upper() in _GND_NET_NAMES


def _natural_sort_key(text: str) -> Tuple[Tuple[int, str], ...]:
    parts = re.split(r"(\d+)", text.upper())
    return tuple((0, f"{int(p):08d}") if p.isdigit() else (1, p) for p in parts if p)


@dataclass
class _NetCopperGraph:
    """Cached 3D multi-layer copper connectivity graph for a single net."""

    net_name: str
    grid: RasterGrid
    graph: sparse.csr_matrix
    node_maps: Dict[int, np.ndarray]  # layer_id -> (ny, nx) int32 node id or -1
    node_x_mm: np.ndarray  # float64 (n_total,)
    node_y_mm: np.ndarray  # float64 (n_total,)
    board_thickness_mm: float
    _dist_cache: Dict[int, np.ndarray] = field(default_factory=dict)

    @property
    def n_nodes(self) -> int:
        return int(self.graph.shape[0])

    def snap_node(self, pt_mm: Point2D, preferred_layer: Optional[int] = None) -> Optional[int]:
        """Snap a 2D board coordinate to its copper graph node (O(1) on active copper)."""
        if self.n_nodes == 0:
            return None
        iy, ix = self.grid.xy_to_ij(pt_mm[0], pt_mm[1])
        if preferred_layer is not None and preferred_layer in self.node_maps:
            nid = int(self.node_maps[preferred_layer][iy, ix])
            if nid >= 0:
                return nid
        for lid in self.grid.layers:
            nid = int(self.node_maps[lid][iy, ix])
            if nid >= 0:
                return nid
        # Vectorized fallback to nearest active copper cell across all layers
        d2 = (self.node_x_mm - pt_mm[0]) ** 2 + (self.node_y_mm - pt_mm[1]) ** 2
        return int(np.argmin(d2))

    def shortest_distance(
        self,
        p1_mm: Point2D,
        p2_mm: Point2D,
        p1_layer: Optional[int] = None,
        p2_layer: Optional[int] = None,
    ) -> float:
        """Compute shortest 3D physical copper path (mm) between ``p1_mm`` and ``p2_mm``."""
        if self.n_nodes == 0:
            return math.hypot(p2_mm[0] - p1_mm[0], p2_mm[1] - p1_mm[1])

        n1 = self.snap_node(p1_mm, preferred_layer=p1_layer)
        n2 = self.snap_node(p2_mm, preferred_layer=p2_layer)
        if n1 is None or n2 is None:
            return math.hypot(p2_mm[0] - p1_mm[0], p2_mm[1] - p1_mm[1]) + self.board_thickness_mm
        if n1 == n2:
            return 0.0

        # Graph is undirected: reuse cached Dijkstra distances from either endpoint
        if n1 in self._dist_cache:
            d = float(self._dist_cache[n1][n2])
        elif n2 in self._dist_cache:
            d = float(self._dist_cache[n2][n1])
        else:
            dist_arr = dijkstra(self.graph, directed=False, indices=n1)
            self._dist_cache[n1] = dist_arr
            d = float(dist_arr[n2])

        if math.isfinite(d):
            return d
        return math.hypot(p2_mm[0] - p1_mm[0], p2_mm[1] - p1_mm[1]) + self.board_thickness_mm


def _build_net_copper_graph(
    board: BoardModel,
    net_name: str,
    board_thickness_mm: float = 1.6,
    pitch_mm: float = 0.25,
) -> _NetCopperGraph:
    """Rasterize ``net_name`` across copper layers and construct a vectorized 3D sparse graph."""
    grid = rasterize_net_from_board(board, net_name, pitch_mm=pitch_mm)
    eff_pitch = grid.pitch_mm
    ny, nx = grid.ny, grid.nx
    xs, ys = grid.coords_1d()

    node_maps: Dict[int, np.ndarray] = {}
    x_chunks: List[np.ndarray] = []
    y_chunks: List[np.ndarray] = []
    n_total = 0

    for lid in grid.layers:
        active = grid.coverage[lid] > 0.2
        ids = np.full((ny, nx), -1, dtype=np.int32)
        ay, ax = np.where(active)
        cnt = len(ay)
        if cnt > 0:
            ids[ay, ax] = np.arange(n_total, n_total + cnt, dtype=np.int32)
            x_chunks.append(xs[ax])
            y_chunks.append(ys[ay])
            n_total += cnt
        node_maps[lid] = ids

    if n_total == 0:
        empty_f = np.empty(0, dtype=np.float64)
        return _NetCopperGraph(
            net_name=net_name,
            grid=grid,
            graph=sparse.csr_matrix((0, 0)),
            node_maps=node_maps,
            node_x_mm=empty_f,
            node_y_mm=empty_f,
            board_thickness_mm=board_thickness_mm,
        )

    node_x_mm = np.concatenate(x_chunks)
    node_y_mm = np.concatenate(y_chunks)

    rows_arrs: List[np.ndarray] = []
    cols_arrs: List[np.ndarray] = []
    weights_arrs: List[np.ndarray] = []
    diag_w = eff_pitch * math.sqrt(2.0)

    # 1. In-plane 8-connected edges (vectorized per layer)
    offsets = (
        (0, 1, eff_pitch),
        (1, 0, eff_pitch),
        (1, 1, diag_w),
        (1, -1, diag_w),
    )
    for lid in grid.layers:
        ids = node_maps[lid]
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
                rows_arrs.extend([uf, vf])
                cols_arrs.extend([vf, uf])
                weights_arrs.extend([wf, wf])

    # 2. Vertical edges at vias and plated multi-layer PTH pads (cost = board_thickness_mm)
    v_rows: List[int] = []
    v_cols: List[int] = []
    v_weights: List[float] = []

    def _add_vertical_at(cx: float, cy: float) -> None:
        iy, ix = grid.xy_to_ij(cx, cy)
        present = [int(node_maps[lid][iy, ix]) for lid in grid.layers if node_maps[lid][iy, ix] >= 0]
        if len(present) < 2:
            return
        for a_i in range(len(present)):
            for b_i in range(a_i + 1, len(present)):
                u_n, v_n = present[a_i], present[b_i]
                v_rows.extend((u_n, v_n))
                v_cols.extend((v_n, u_n))
                v_weights.extend((board_thickness_mm, board_thickness_mm))

    for via in board.vias:
        if via.net == net_name:
            _add_vertical_at(via.cx, via.cy)

    for pad in board.pads:
        if pad.net == net_name and (pad.layer_id == 12 or (pad.hole_diameter > 1e-6 and pad.plated)):
            _add_vertical_at(pad.cx, pad.cy)

    if v_rows:
        rows_arrs.append(np.asarray(v_rows, dtype=np.int32))
        cols_arrs.append(np.asarray(v_cols, dtype=np.int32))
        weights_arrs.append(np.asarray(v_weights, dtype=np.float64))

    if rows_arrs:
        r_all = np.concatenate(rows_arrs)
        c_all = np.concatenate(cols_arrs)
        w_all = np.concatenate(weights_arrs)
        graph = sparse.csr_matrix((w_all, (r_all, c_all)), shape=(n_total, n_total))
    else:
        graph = sparse.csr_matrix((n_total, n_total))

    return _NetCopperGraph(
        net_name=net_name,
        grid=grid,
        graph=graph,
        node_maps=node_maps,
        node_x_mm=node_x_mm,
        node_y_mm=node_y_mm,
        board_thickness_mm=board_thickness_mm,
    )


def _closest_pad_pair(pads_a: List[Pad], pads_b: List[Pad]) -> Tuple[Pad, Pad, float]:
    """Return the pair ``(pad_a, pad_b, distance_mm)`` with minimum Euclidean separation."""
    best_a = pads_a[0]
    best_b = pads_b[0]
    best_d = float("inf")
    for pa in pads_a:
        for pb in pads_b:
            d = math.hypot(pa.cx - pb.cx, pa.cy - pb.cy)
            if d < best_d:
                best_d = d
                best_a = pa
                best_b = pb
    return best_a, best_b, best_d


def auto_discover_decoupling_specs(
    board: BoardModel,
    *,
    all_pairs: bool = False,
) -> List[DecouplingSpec]:
    """Auto-discover IC (U*) and decoupling capacitor (C*) pairs sharing a power net and GND net.

    Deduplicates multiple pads of the same ``(ic_ref, cap_ref, power_net)`` by
    selecting the closest power pad pair and closest shared GND pad pair.

    By default (``all_pairs=False``), each ``(cap_ref, power_net)`` is deterministically
    assigned to its single nearest IC by closest power-pad Euclidean distance (with
    same-layer preference, GND-pad distance, and natural IC designator tie-breaking)
    to eliminate multi-IC Cartesian product noise. Pass ``all_pairs=True`` to retain
    every IC-cap combination while still populating ``assigned_ic`` on each spec.
    """
    by_ref: Dict[str, List[Pad]] = {}
    for pad in board.pads:
        if pad.designator:
            by_ref.setdefault(pad.designator, []).append(pad)

    ics = {ref: pads for ref, pads in by_ref.items() if _IC_REF_RE.match(ref)}
    caps = {ref: pads for ref, pads in by_ref.items() if _CAP_REF_RE.match(ref)}

    # Collect all candidate (rank_key, spec) grouped by (cap_ref, power_net)
    candidates_by_cap_rail: Dict[Tuple[str, str], List[Tuple[Tuple[float, int, float, Tuple[Tuple[int, str], ...]], DecouplingSpec]]] = {}

    for ic_ref in sorted(ics, key=_natural_sort_key):
        ic_pads = ics[ic_ref]
        ic_gnd_by_net: Dict[str, List[Pad]] = {}
        ic_pwr_by_net: Dict[str, List[Pad]] = {}

        for pad in ic_pads:
            if not pad.net:
                continue
            if _is_gnd_net(pad.net):
                ic_gnd_by_net.setdefault(pad.net, []).append(pad)
            else:
                ic_pwr_by_net.setdefault(pad.net, []).append(pad)

        if not ic_gnd_by_net or not ic_pwr_by_net:
            continue

        for cap_ref in sorted(caps, key=_natural_sort_key):
            cap_pads = caps[cap_ref]
            cap_gnd_by_net: Dict[str, List[Pad]] = {}
            cap_pwr_by_net: Dict[str, List[Pad]] = {}

            for pad in cap_pads:
                if not pad.net:
                    continue
                if _is_gnd_net(pad.net):
                    cap_gnd_by_net.setdefault(pad.net, []).append(pad)
                else:
                    cap_pwr_by_net.setdefault(pad.net, []).append(pad)

            shared_gnd_nets = [net for net in ic_gnd_by_net if net in cap_gnd_by_net]
            if not shared_gnd_nets:
                continue

            shared_pwr_nets = sorted(net for net in ic_pwr_by_net if net in cap_pwr_by_net)
            if not shared_pwr_nets:
                continue

            # Pick the closest shared GND pad pair once for this (IC, cap) pair
            best_gnd_net = shared_gnd_nets[0]
            best_ic_gnd, best_cap_gnd, best_gnd_d = _closest_pad_pair(
                ic_gnd_by_net[best_gnd_net], cap_gnd_by_net[best_gnd_net]
            )
            for gnet in shared_gnd_nets[1:]:
                ig, cg, gd = _closest_pad_pair(ic_gnd_by_net[gnet], cap_gnd_by_net[gnet])
                if gd < best_gnd_d:
                    best_gnd_net = gnet
                    best_ic_gnd = ig
                    best_cap_gnd = cg
                    best_gnd_d = gd

            # Deduplicate per (ic_ref, cap_ref, power_net) using closest power pad pair
            for pwr_net in shared_pwr_nets:
                best_ic_pwr, best_cap_pwr, best_pwr_d = _closest_pad_pair(
                    ic_pwr_by_net[pwr_net], cap_pwr_by_net[pwr_net]
                )
                same_layer = (
                    best_ic_pwr.layer_id == best_cap_pwr.layer_id
                    or best_ic_pwr.layer_id == 12
                    or best_cap_pwr.layer_id == 12
                )
                rank_key = (
                    round(best_pwr_d, 6),
                    0 if same_layer else 1,
                    round(best_gnd_d, 6),
                    _natural_sort_key(ic_ref),
                )
                spec = DecouplingSpec(
                    ic_ref=ic_ref,
                    cap_ref=cap_ref,
                    power_net=pwr_net,
                    gnd_net=best_gnd_net,
                    ic_pwr_xy_mm=(best_ic_pwr.cx, best_ic_pwr.cy),
                    ic_gnd_xy_mm=(best_ic_gnd.cx, best_ic_gnd.cy),
                    cap_pwr_xy_mm=(best_cap_pwr.cx, best_cap_pwr.cy),
                    cap_gnd_xy_mm=(best_cap_gnd.cx, best_cap_gnd.cy),
                )
                candidates_by_cap_rail.setdefault((cap_ref, pwr_net), []).append((rank_key, spec))

    specs: List[DecouplingSpec] = []
    for (_cap_ref, _pwr_net), cand_list in candidates_by_cap_rail.items():
        cand_list.sort(key=lambda item: item[0])
        owner_ic = cand_list[0][1].ic_ref
        if all_pairs:
            for _, sp in cand_list:
                sp.assigned_ic = owner_ic
                specs.append(sp)
        else:
            winner = cand_list[0][1]
            winner.assigned_ic = owner_ic
            specs.append(winner)

    specs.sort(key=lambda s: (_natural_sort_key(s.ic_ref), _natural_sort_key(s.cap_ref), s.power_net))
    return specs


def _resolve_pad_pair(
    board: BoardModel,
    ic_ref: str,
    cap_ref: str,
    net_name: str,
    ic_xy: Optional[Point2D],
    cap_xy: Optional[Point2D],
) -> Tuple[Optional[Point2D], Optional[int], Optional[Point2D], Optional[int]]:
    """Resolve missing pad coordinates and copper layers from ``board.pads``."""
    ic_ref_u = ic_ref.upper()
    cap_ref_u = cap_ref.upper()

    ic_pads = [p for p in board.pads if p.designator.upper() == ic_ref_u and p.net == net_name]
    cap_pads = [p for p in board.pads if p.designator.upper() == cap_ref_u and p.net == net_name]

    def _pad_layer(pad: Pad) -> Optional[int]:
        return pad.layer_id if pad.layer_id != 12 else None

    def _match_layer(pads: List[Pad], xy: Point2D) -> Optional[int]:
        best_l: Optional[int] = None
        best_d = 0.5
        for p in pads:
            d = math.hypot(p.cx - xy[0], p.cy - xy[1])
            if d < best_d:
                best_d = d
                best_l = _pad_layer(p)
        return best_l

    if ic_xy is not None and cap_xy is not None:
        return ic_xy, _match_layer(ic_pads, ic_xy), cap_xy, _match_layer(cap_pads, cap_xy)

    if ic_xy is None and cap_xy is None:
        if not ic_pads or not cap_pads:
            return None, None, None, None
        pa, pb, _ = _closest_pad_pair(ic_pads, cap_pads)
        return (pa.cx, pa.cy), _pad_layer(pa), (pb.cx, pb.cy), _pad_layer(pb)

    if ic_xy is None:
        if not ic_pads:
            return None, None, cap_xy, _match_layer(cap_pads, cap_xy) if cap_xy else None
        assert cap_xy is not None
        best_ic = min(ic_pads, key=lambda p: math.hypot(p.cx - cap_xy[0], p.cy - cap_xy[1]))
        return (best_ic.cx, best_ic.cy), _pad_layer(best_ic), cap_xy, _match_layer(cap_pads, cap_xy)

    # cap_xy is None
    if not cap_pads:
        return ic_xy, _match_layer(ic_pads, ic_xy), None, None
    best_cap = min(cap_pads, key=lambda p: math.hypot(p.cx - ic_xy[0], p.cy - ic_xy[1]))
    return ic_xy, _match_layer(ic_pads, ic_xy), (best_cap.cx, best_cap.cy), _pad_layer(best_cap)


def evaluate_decoupling_loop(
    board: BoardModel,
    spec: DecouplingSpec,
    stackup: StackupConfig,
    pitch_mm: float = 0.25,
    *,
    _graph_cache: Optional[Dict[Tuple[str, float, float], _NetCopperGraph]] = None,
) -> DecouplingLoopResult:
    """Measure 3D copper decoupling loop length and first-order loop inductance."""
    ic_pwr, ic_pwr_layer, cap_pwr, cap_pwr_layer = _resolve_pad_pair(
        board, spec.ic_ref, spec.cap_ref, spec.power_net, spec.ic_pwr_xy_mm, spec.cap_pwr_xy_mm
    )
    ic_gnd, ic_gnd_layer, cap_gnd, cap_gnd_layer = _resolve_pad_pair(
        board, spec.ic_ref, spec.cap_ref, spec.gnd_net, spec.ic_gnd_xy_mm, spec.cap_gnd_xy_mm
    )

    if not (ic_pwr and ic_gnd and cap_pwr and cap_gnd):
        raise ValueError(
            f"Missing pad coordinates for decoupling check {spec.ic_ref}<->{spec.cap_ref} "
            f"({spec.power_net}/{spec.gnd_net})"
        )

    def _get_graph(net_name: str) -> _NetCopperGraph:
        key = (net_name, stackup.board_thickness_mm, pitch_mm)
        if _graph_cache is not None and key in _graph_cache:
            return _graph_cache[key]
        g = _build_net_copper_graph(
            board,
            net_name,
            board_thickness_mm=stackup.board_thickness_mm,
            pitch_mm=pitch_mm,
        )
        if _graph_cache is not None:
            _graph_cache[key] = g
        return g

    pwr_graph = _get_graph(spec.power_net)
    gnd_graph = _get_graph(spec.gnd_net)

    # Pass IC pad first so multiple caps sharing an IC pin reuse the same cached Dijkstra tree
    pwr_len = pwr_graph.shortest_distance(
        ic_pwr, cap_pwr, p1_layer=ic_pwr_layer, p2_layer=cap_pwr_layer
    )
    gnd_len = gnd_graph.shortest_distance(
        ic_gnd, cap_gnd, p1_layer=ic_gnd_layer, p2_layer=cap_gnd_layer
    )

    total_loop = pwr_len + gnd_len
    # First-order PCB trace/via decoupling loop inductance ~ 0.75 nH/mm
    est_inductance_nh = 0.75 * total_loop

    severity: Severity = "OK"
    if total_loop > 15.0:
        severity = "BLOCKER"
    elif total_loop > 8.0:
        severity = "WARN"

    if severity == "OK":
        rec = (
            f"{spec.cap_ref} is well-placed near {spec.ic_ref} on {spec.power_net}/{spec.gnd_net} "
            f"(loop {total_loop:.2f} mm, ~{est_inductance_nh:.1f} nH)."
        )
    else:
        rec = (
            f"Decoupling loop {spec.cap_ref}<->{spec.ic_ref} on {spec.power_net}/{spec.gnd_net} "
            f"is {total_loop:.2f} mm (power {pwr_len:.2f} mm + GND {gnd_len:.2f} mm, ~{est_inductance_nh:.1f} nH). "
            f"Move {spec.cap_ref} closer to {spec.ic_ref} pins and add an adjacent {spec.gnd_net} via."
        )

    return DecouplingLoopResult(
        ic_ref=spec.ic_ref,
        cap_ref=spec.cap_ref,
        power_net=spec.power_net,
        gnd_net=spec.gnd_net,
        pwr_path_mm=pwr_len,
        gnd_path_mm=gnd_len,
        total_loop_mm=total_loop,
        estimated_inductance_nh=est_inductance_nh,
        severity=severity,
        ic_pwr_mm=ic_pwr,
        cap_pwr_mm=cap_pwr,
        recommendation=rec,
        assigned_ic=spec.assigned_ic,
    )


def evaluate_all_decoupling_loops(
    board: BoardModel,
    stackup: StackupConfig,
    specs: Optional[List[DecouplingSpec]] = None,
    pitch_mm: float = 0.25,
    *,
    all_pairs: bool = False,
) -> List[DecouplingLoopResult]:
    """Evaluate explicit or auto-discovered decoupling specs with per-net graph caching."""
    use_specs = specs if specs is not None else auto_discover_decoupling_specs(board, all_pairs=all_pairs)
    graph_cache: Dict[Tuple[str, float, float], _NetCopperGraph] = {}
    results = [
        evaluate_decoupling_loop(
            board,
            spec,
            stackup,
            pitch_mm=pitch_mm,
            _graph_cache=graph_cache,
        )
        for spec in use_specs
    ]
    if specs is None:
        results.sort(key=lambda r: r.total_loop_mm, reverse=True)
    return results
