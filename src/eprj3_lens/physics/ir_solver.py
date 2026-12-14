"""2D finite-difference + multi-layer via/PTH sparse Kirchhoff DC IR-Drop solver.

Operates directly on eprj3-lens ``BoardModel`` with anti-aliased SDF rasterization,
explicit mid-plane nodes for vias and plated through-hole (PTH) pads, IPC-2152
thermal rise estimation, automatic port inference, and fast copper-weight sweeps.
"""

from __future__ import annotations

import math
import re
import time
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import spsolve

from ..models import BoardModel, Pad, Track, Via
from .formulas import (
    classify_thermal_severity,
    ipc2152_trace_delta_t,
    ipc2152_via_delta_t,
    sheet_resistance_ohm,
    via_barrel_area_mm2,
    via_barrel_resistance_ohm,
)
from .models import (
    PortSpec,
    RailConfig,
    RailIRResult,
    Severity,
    StackupConfig,
    SubstrateType,
    TraceThermalResult,
    ViaCurrentResult,
    parse_copper_spec_um,
)
from .rasterizer import RasterGrid, rasterize_net_from_board


_GND_NET_NAMES = {"GND", "AGND", "DGND", "PGND"}


def _parse_layer_token(token: str) -> int:
    """Parse layer specifiers like 'L1', '1', 'TOP', 'L2', 'BOT', 'BOTTOM' into layer_id."""
    s = token.strip().upper()
    if s in ("1", "L1", "TOP", "TOP_COPPER", "GTL", "F.CU"):
        return 1
    if s in ("2", "L2", "BOT", "BOTTOM", "BOT_COPPER", "GBL", "B.CU"):
        return 2
    m = re.fullmatch(r"L?(\d+)", s)
    if m:
        return int(m.group(1))
    raise ValueError(f"Unrecognized layer specifier: '{token}'")


def _pads_to_port_spec(
    pads: Sequence[Pad],
    name: str,
    kind: Literal["voltage_source", "current_sink"],
    value: float,
) -> PortSpec:
    """Convert one or more matching component pads into a PortSpec."""
    cx = sum(p.cx for p in pads) / len(pads)
    cy = sum(p.cy for p in pads) / len(pads)
    layer_id = 1
    for p in pads:
        if p.layer_id in (1, 2):
            layer_id = p.layer_id
            break
    pad_max_dim = max(max(p.width, p.height) for p in pads)
    radius_mm = max(0.6, pad_max_dim / 2.0)
    return PortSpec(
        name=name,
        kind=kind,
        x_mm=cx,
        y_mm=cy,
        radius_mm=radius_mm,
        layer_id=layer_id,
        voltage_v=float(value) if kind == "voltage_source" else None,
        current_a=float(value) if kind == "current_sink" else None,
    )


def resolve_port_spec(
    board: BoardModel,
    net_name: str,
    spec: str,
    kind: Literal["voltage_source", "current_sink"],
    value: float,
) -> PortSpec:
    """Resolve a flexible port specification string into a ``PortSpec`` on ``board``.

    Supported formats for ``spec``:
      - ``"x,y"`` or ``"x,y,L1"`` (or ``"x,y,2"``, ``"x,y,BOT"``): explicit mm coordinates
      - ``"U1"``, ``"J1"``: component designator (centroid of its pads on ``net_name``)
      - ``"U1.1"``, ``"J1:2"``: specific component pin on ``net_name``
    """
    raw = spec.strip()
    if not raw:
        raise ValueError("Port specification cannot be empty.")

    # 1. Explicit coordinate format: "x,y" or "x,y,L1"
    if "," in raw:
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) not in (2, 3):
            raise ValueError(f"Invalid coordinate port spec '{spec}'. Expected 'x,y' or 'x,y,L1'.")
        try:
            x_mm = float(parts[0])
            y_mm = float(parts[1])
        except ValueError as exc:
            raise ValueError(f"Invalid coordinate numbers in port spec '{spec}'.") from exc
        layer_id = _parse_layer_token(parts[2]) if len(parts) == 3 else 1
        return PortSpec(
            name=raw,
            kind=kind,
            x_mm=x_mm,
            y_mm=y_mm,
            radius_mm=0.8,
            layer_id=layer_id,
            voltage_v=float(value) if kind == "voltage_source" else None,
            current_a=float(value) if kind == "current_sink" else None,
        )

    # 2. Component / pin reference: "U1", "U1.1", "J1", "J1:2"
    desig = raw
    pin_query: Optional[str] = None
    # Only split on '.' or ':' if the whole string is not itself a known component designator
    upper_comps = {k.upper(): k for k in board.components}
    if raw.upper() not in upper_comps:
        m = re.match(r"^([^.:]+)[.:](.+)$", raw)
        if m:
            desig = m.group(1).strip()
            pin_query = m.group(2).strip()

    desig_u = desig.upper()
    comp_pads = [p for p in board.pads if p.designator.upper() == desig_u]
    if not comp_pads:
        raise ValueError(f"Component '{desig}' not found on board '{board.title}'.")

    if pin_query is not None:
        pin_u = pin_query.upper()
        matched = [
            p for p in comp_pads
            if str(p.pin_num).upper() == pin_u and p.net == net_name
        ]
        if not matched:
            # Allow explicit pin lookup if the pin exists on the component with an untagged net
            pin_only = [p for p in comp_pads if str(p.pin_num).upper() == pin_u]
            if pin_only and all(not p.net for p in pin_only):
                matched = pin_only
            else:
                avail = sorted({f"{p.pin_num}({p.net})" for p in comp_pads if p.net})
                raise ValueError(
                    f"Pin '{desig}.{pin_query}' is not on net '{net_name}'. "
                    f"Available pins on {desig}: {', '.join(avail[:12])}"
                )
        return _pads_to_port_spec(matched, raw, kind, value)

    matched = [p for p in comp_pads if p.net == net_name]
    if not matched:
        avail_nets = sorted({p.net for p in comp_pads if p.net})
        raise ValueError(
            f"Component '{desig}' has no pads on net '{net_name}'. "
            f"Nets on {desig}: {', '.join(avail_nets[:12])}"
        )
    return _pads_to_port_spec(matched, raw, kind, value)


def _designator_prefix(designator: str) -> str:
    m = re.match(r"^([A-Za-z]+)", designator.strip())
    return m.group(1).upper() if m else ""


def _source_priority(board: BoardModel, designator: str, pads: Sequence[Pad]) -> Tuple[int, int, float]:
    """Higher tuple => stronger preference as rail voltage_source."""
    desig_u = designator.strip().upper()
    prefix = _designator_prefix(desig_u)
    comp = board.components.get(designator)
    meta = ""
    if comp is not None:
        meta = f"{comp.device_name} {comp.footprint_name}".upper()

    is_conn_desig = prefix in ("J", "CN", "CON", "P", "USB", "VIN", "PWR", "DC", "BT", "BAT")
    is_conn_meta = any(k in meta for k in ("USB", "TYPE-C", "TYPEC", "HEADER", "CONN", "JACK", "DCIN", "BARREL", "TERMINAL"))
    is_pmic_meta = any(k in meta for k in ("LDO", "BUCK", "BOOST", "REG", "PMIC", "AMS1117", "1117", "TPS", "MP1", "MP2", "SY8", "ME62", "XC62", "RT9", "LM"))

    if is_conn_desig or is_conn_meta:
        tier = 5 if any(k in desig_u or k in meta for k in ("USB", "VIN", "PWR", "DC", "BAT")) else 4
    elif desig_u in ("U1", "VR1", "REG1", "IC1") or (prefix in ("U", "VR", "REG", "IC") and is_pmic_meta):
        tier = 3
    elif prefix in ("U", "F", "FB", "D", "Q"):
        tier = 2
    elif prefix in ("L", "R", "TP", "H"):
        tier = 1
    else:
        tier = 0

    max_dim = max((max(p.width, p.height) for p in pads), default=0.0)
    return (tier, len(pads), max_dim)


_HIGH_OHM_MEG_RE = re.compile(r"(?:^|[^A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(?:M(?:EG|eg)?)(?:[Ωω]|ohm|OHM|Ohm|R)?(?=$|[^A-Za-z0-9])")
_HIGH_OHM_MEG_EU_RE = re.compile(r"(?:^|[^A-Za-z0-9.])(\d+)M(\d+)(?=$|[^A-Za-z0-9])")
_HIGH_OHM_K_RE = re.compile(r"(?:^|[^A-Za-z0-9.])(\d+(?:\.\d+)?)\s*[kK](?:[Ωω]|ohm|OHM|Ohm|R)?(?=$|[^A-Za-z0-9])")
_HIGH_OHM_K_EU_RE = re.compile(r"(?:^|[^A-Za-z0-9.])(\d+)[kK](\d+)(?=$|[^A-Za-z0-9])")
_MILLIOHM_RE = re.compile(r"(?:^|[^A-Za-z0-9.])(\d+(?:\.\d+)?)\s*m(?:[Ωω]|ohm|OHM|Ohm)(?=$|[^A-Za-z0-9])")
_PLAIN_OHM_RE = re.compile(r"(?:^|[^A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(?:[Ωω]|ohm|OHM|Ohm)(?=$|[^A-Za-z0-9])")


def _parse_resistance_ohm(text: str) -> Optional[float]:
    """Parse an explicit resistance value in Ohms from component metadata text (returns None if unclear)."""
    if not text:
        return None
    m = _MILLIOHM_RE.search(text)
    if m:
        return float(m.group(1)) * 1e-3
    m = _HIGH_OHM_MEG_RE.search(text)
    if m:
        return float(m.group(1)) * 1e6
    m = _HIGH_OHM_MEG_EU_RE.search(text)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}") * 1e6
    m = _HIGH_OHM_K_RE.search(text)
    if m:
        return float(m.group(1)) * 1e3
    m = _HIGH_OHM_K_EU_RE.search(text)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}") * 1e3
    m = _PLAIN_OHM_RE.search(text)
    if m:
        return float(m.group(1))
    return None


def _is_high_ohm_resistor(board: Optional[BoardModel], designator: str) -> bool:
    """Return True if ``designator`` has schematic value or device metadata indicating resistance >= 1 kOhm."""
    if board is None:
        return False
    comp = board.components.get(designator)
    if comp is None:
        return False
    ohm = _parse_resistance_ohm(comp.value or "")
    if ohm is None:
        ohm = _parse_resistance_ohm(comp.device_name or "")
    return ohm is not None and ohm >= 1000.0


def _sink_tier(designator: str, board: Optional[BoardModel] = None) -> int:
    """Preference tier for rail current_sink:
      - Tier 3: active ICs / switches / motors (U, IC, Q, M, K)
      - Tier 2: power magnetics / diodes / connectors (L, FB, D, LED, J, CN, CON, P, LS, BZ)
      - Tier 1: bulk / decoupling capacitors (C, CP)
      - Tier 0: low-ohm / unspecified resistors, testpoints, generic passives (R, TP, H, other)
      - Tier -1: high-ohm sensing/pull-up/LED-limiting resistors (>= 1 kOhm)
    """
    prefix = _designator_prefix(designator)
    if prefix in ("U", "IC", "Q", "M", "K"):
        return 3
    if prefix in ("L", "FB", "D", "LED", "J", "CN", "CON", "P", "LS", "BZ"):
        return 2
    if prefix in ("C", "CP"):
        return 1
    if prefix == "R" and _is_high_ohm_resistor(board, designator):
        return -1
    if prefix in ("R", "TP", "H"):
        return 0
    return 0


def infer_rail_ports(
    board: BoardModel,
    net_name: str,
    nominal_voltage_v: float = 5.0,
    current_a: float = 1.0,
    source_spec: Optional[str] = None,
    sink_spec: Optional[str] = None,
) -> List[PortSpec]:
    """Resolve or automatically infer realistic source and sink ports for ``net_name``.

    If ``source_spec`` / ``sink_spec`` are omitted:
      - Collects candidate component pads on ``net_name`` (or track endpoints if no pads exist).
      - Prefers connectors/power-inputs/PMICs (``J*``, ``CN*``, ``P*``, ``U1``, ``VIN``, ``USB``)
        for ``voltage_source``.
      - Picks the farthest distinct component pad (preferring ``U*``, ``L*``, ``R*``, ``D*``)
        at least 1.0 mm away for ``current_sink``.
    """
    src_port = (
        resolve_port_spec(board, net_name, source_spec, "voltage_source", nominal_voltage_v)
        if source_spec
        else None
    )
    sink_port = (
        resolve_port_spec(board, net_name, sink_spec, "current_sink", current_a)
        if sink_spec
        else None
    )
    if src_port is not None and sink_port is not None:
        return [src_port, sink_port]

    # Build component-grouped pad candidates on net_name
    # Each candidate: (key, designator, cx, cy, layer_id, radius_mm, pads_list)
    grouped: Dict[str, List[Pad]] = {}
    standalone_idx = 0
    for pad in board.pads:
        if pad.net != net_name:
            continue
        if pad.designator:
            grouped.setdefault(pad.designator, []).append(pad)
        else:
            standalone_idx += 1
            grouped[f"PAD_{standalone_idx}"] = [pad]

    candidates: List[Dict[str, Any]] = []
    for desig, pads in grouped.items():
        cx = sum(p.cx for p in pads) / len(pads)
        cy = sum(p.cy for p in pads) / len(pads)
        layer_id = next((p.layer_id for p in pads if p.layer_id in (1, 2)), 1)
        pad_max_dim = max(max(p.width, p.height) for p in pads)
        candidates.append(
            {
                "name": desig,
                "designator": desig if desig in board.components or any(p.designator == desig for p in pads) else "",
                "cx": cx,
                "cy": cy,
                "layer_id": layer_id,
                "radius_mm": max(0.6, pad_max_dim / 2.0),
                "pads": pads,
                "is_pad": True,
            }
        )

    # Also gather track endpoints as fallback candidates when pads are missing or single-component
    track_pts: List[Dict[str, Any]] = []
    seen_pts: set[Tuple[int, int, int]] = set()
    for tr in board.tracks:
        if tr.net != net_name:
            continue
        lid = tr.layer_id if tr.layer_id in (1, 2) else 1
        for px, py in ((tr.x1, tr.y1), (tr.x2, tr.y2)):
            key = (int(round(px * 10)), int(round(py * 10)), lid)
            if key in seen_pts:
                continue
            seen_pts.add(key)
            track_pts.append(
                {
                    "name": f"TRACK({px:.2f},{py:.2f})",
                    "designator": "",
                    "cx": px,
                    "cy": py,
                    "layer_id": lid,
                    "radius_mm": max(0.6, tr.width / 2.0),
                    "pads": [],
                    "is_pad": False,
                }
            )

    # Last-resort fallback: vias or pour boundary vertices if no pads and no tracks exist
    if not candidates and not track_pts:
        for via in board.vias:
            if via.net == net_name:
                track_pts.append(
                    {
                        "name": f"VIA({via.cx:.2f},{via.cy:.2f})",
                        "designator": "",
                        "cx": via.cx,
                        "cy": via.cy,
                        "layer_id": 1,
                        "radius_mm": max(0.6, via.outer_diameter / 2.0),
                        "pads": [],
                        "is_pad": False,
                    }
                )
        if not track_pts:
            for pour in board.pours:
                if pour.net == net_name and pour.boundary:
                    lid = pour.layer_id if pour.layer_id in (1, 2) else 1
                    for px, py in (pour.boundary[0], pour.boundary[len(pour.boundary) // 2]):
                        track_pts.append(
                            {
                                "name": f"POUR({px:.2f},{py:.2f})",
                                "designator": "",
                                "cx": px,
                                "cy": py,
                                "layer_id": lid,
                                "radius_mm": 0.8,
                                "pads": [],
                                "is_pad": False,
                            }
                        )

    pool = candidates if candidates else track_pts
    if not pool:
        raise ValueError(f"No pads, tracks, vias, or pours found on net '{net_name}' to infer ports.")

    def _make_port(cand: Dict[str, Any], kind: Literal["voltage_source", "current_sink"], val: float) -> PortSpec:
        return PortSpec(
            name=cand["name"],
            kind=kind,
            x_mm=cand["cx"],
            y_mm=cand["cy"],
            radius_mm=cand["radius_mm"],
            layer_id=cand["layer_id"],
            voltage_v=float(val) if kind == "voltage_source" else None,
            current_a=float(val) if kind == "current_sink" else None,
        )

    def _dist(cand: Dict[str, Any], x: float, y: float) -> float:
        return math.hypot(cand["cx"] - x, cand["cy"] - y)

    # Infer voltage_source if omitted
    if src_port is None:
        exclude_desig = sink_port.name.split(".")[0].split(":")[0].upper() if sink_port else ""
        src_pool = list(pool)
        if sink_port is not None:
            far_distinct = [
                c for c in src_pool
                if _dist(c, sink_port.x_mm, sink_port.y_mm) >= 1.0
                and (not exclude_desig or c["designator"].upper() != exclude_desig)
            ]
            if far_distinct:
                src_pool = far_distinct
            else:
                far_any = [c for c in src_pool if _dist(c, sink_port.x_mm, sink_port.y_mm) >= 1.0]
                if far_any:
                    src_pool = far_any
                elif track_pts:
                    far_tr = [c for c in track_pts if _dist(c, sink_port.x_mm, sink_port.y_mm) >= 1.0]
                    if far_tr:
                        src_pool = far_tr

        if any(c["is_pad"] for c in src_pool):
            pad_cands = [c for c in src_pool if c["is_pad"]]
            best_src = max(
                pad_cands,
                key=lambda c: (
                    _source_priority(board, c["designator"], c["pads"]),
                    -c["cx"],  # deterministic tie-break: left-most first
                    c["name"],
                ),
            )
        else:
            # Track/via fallback: pick an extreme point (or farthest from sink if known)
            if sink_port is not None:
                best_src = max(src_pool, key=lambda c: _dist(c, sink_port.x_mm, sink_port.y_mm))
            else:
                # Pick one endpoint of the maximum-diameter pair
                best_src = min(src_pool, key=lambda c: (c["cx"], c["cy"]))
        src_port = _make_port(best_src, "voltage_source", nominal_voltage_v)
        src_port.selection_basis = (
            "auto_pad_priority" if best_src["is_pad"] else
            "auto_farthest_from_sink" if sink_port else "auto_leftmost_endpoint"
        )

    # Infer current_sink if omitted
    if sink_port is None:
        src_desig = src_port.name.split(".")[0].split(":")[0].upper()

        # Prefer distinct-component pads >= 1.0 mm from source
        distinct_far_pads = [
            c for c in candidates
            if _dist(c, src_port.x_mm, src_port.y_mm) >= 1.0
            and (not src_desig or c["designator"].upper() != src_desig)
        ]

        chosen_sink: Optional[Dict[str, Any]] = None
        if distinct_far_pads:
            # Prefer highest sink tier (ICs > power magnetics/diodes/connectors > bulk caps > resistors > high-ohm resistors),
            # then pick farthest distance within the winning tier
            max_tier = max(_sink_tier(c["designator"], board) for c in distinct_far_pads)
            pick_from = [c for c in distinct_far_pads if _sink_tier(c["designator"], board) == max_tier]
            chosen_sink = max(pick_from, key=lambda c: (_dist(c, src_port.x_mm, src_port.y_mm), c["name"]))
            sink_basis = "auto_tier_then_distance"
        else:
            # Check individual pads (even same component) or track endpoints >= 1.0 mm away
            indiv_far: List[Dict[str, Any]] = []
            for p in board.pads:
                if p.net == net_name and math.hypot(p.cx - src_port.x_mm, p.cy - src_port.y_mm) >= 1.0:
                    indiv_far.append(
                        {
                            "name": f"{p.designator}.{p.pin_num}" if p.designator else p.pad_id,
                            "designator": p.designator,
                            "cx": p.cx,
                            "cy": p.cy,
                            "layer_id": p.layer_id if p.layer_id in (1, 2) else 1,
                            "radius_mm": max(0.6, max(p.width, p.height) / 2.0),
                            "pads": [p],
                            "is_pad": True,
                        }
                    )
            if indiv_far:
                chosen_sink = max(indiv_far, key=lambda c: _dist(c, src_port.x_mm, src_port.y_mm))
                sink_basis = "auto_farthest_pad"
            else:
                far_tracks = [c for c in track_pts if _dist(c, src_port.x_mm, src_port.y_mm) >= 1.0]
                if far_tracks:
                    chosen_sink = max(far_tracks, key=lambda c: _dist(c, src_port.x_mm, src_port.y_mm))
                    sink_basis = "auto_farthest_endpoint"
                else:
                    # Last resort: farthest candidate > 0 mm from source
                    all_fallback = [c for c in (candidates + track_pts) if _dist(c, src_port.x_mm, src_port.y_mm) > 1e-3]
                    if all_fallback:
                        chosen_sink = max(all_fallback, key=lambda c: _dist(c, src_port.x_mm, src_port.y_mm))
                        sink_basis = "auto_farthest_candidate"

        if chosen_sink is None:
            # Degenerate single-point net: place sink slightly offset so solver still runs cleanly
            sink_port = PortSpec(
                name=f"{net_name}_SINK",
                selection_basis="auto_synthetic_offset",
                kind="current_sink",
                x_mm=src_port.x_mm + 0.5,
                y_mm=src_port.y_mm,
                radius_mm=0.6,
                layer_id=src_port.layer_id,
                current_a=float(current_a),
            )
        else:
            sink_port = _make_port(chosen_sink, "current_sink", current_a)
            sink_port.selection_basis = sink_basis

    return [src_port, sink_port]


def _find_port_nodes(
    grid: RasterGrid,
    node_ids: Dict[int, np.ndarray],
    port: PortSpec,
) -> List[Tuple[int, float]]:
    """Return list of (global_node_id, coverage_weight) inside port radius (or nearest active cell)."""
    lid = port.layer_id if port.layer_id in node_ids else grid.layers[0]
    nid_arr = node_ids[lid]
    cov_arr = grid.coverage[lid]
    xs, ys = grid.coords_1d()

    ix0 = max(0, int(math.floor((port.x_mm - port.radius_mm - grid.origin_x_mm) / grid.pitch_mm)) - 1)
    ix1 = min(grid.nx, int(math.ceil((port.x_mm + port.radius_mm - grid.origin_x_mm) / grid.pitch_mm)) + 2)
    iy0 = max(0, int(math.floor((port.y_mm - port.radius_mm - grid.origin_y_mm) / grid.pitch_mm)) - 1)
    iy1 = min(grid.ny, int(math.ceil((port.y_mm + port.radius_mm - grid.origin_y_mm) / grid.pitch_mm)) + 2)

    hits: List[Tuple[int, float]] = []
    if ix0 < ix1 and iy0 < iy1:
        sub_nid = nid_arr[iy0:iy1, ix0:ix1]
        sub_cov = cov_arr[iy0:iy1, ix0:ix1]
        xx, yy = np.meshgrid(xs[ix0:ix1], ys[iy0:iy1])
        dist = np.hypot(xx - port.x_mm, yy - port.y_mm)
        mask = (sub_nid >= 0) & (dist <= max(port.radius_mm, grid.pitch_mm * 0.75))
        if np.any(mask):
            for n, c in zip(sub_nid[mask].tolist(), sub_cov[mask].tolist()):
                hits.append((int(n), float(c)))
            return hits

    if ix0 >= ix1 or iy0 >= iy1:
        return []  # Port search window is entirely outside the grid.

    # Fallback: snap to nearest active copper cell on that layer (or any layer)
    active_iy, active_ix = np.where(nid_arr >= 0)
    if len(active_iy) == 0:
        for alt_lid in grid.layers:
            active_iy, active_ix = np.where(node_ids[alt_lid] >= 0)
            if len(active_iy) > 0:
                nid_arr = node_ids[alt_lid]
                cov_arr = grid.coverage[alt_lid]
                break
    if len(active_iy) == 0:
        return []
    dx = xs[active_ix] - port.x_mm
    dy = ys[active_iy] - port.y_mm
    best = int(np.argmin(dx * dx + dy * dy))
    by, bx = int(active_iy[best]), int(active_ix[best])
    return [(int(nid_arr[by, bx]), float(cov_arr[by, bx]))]


def _collect_ring_cells(
    grid: RasterGrid,
    node_ids: Dict[int, np.ndarray],
    xs: np.ndarray,
    ys: np.ndarray,
    cx: float,
    cy: float,
    r_ring: float,
) -> Dict[int, List[Tuple[int, float]]]:
    """Find active copper cells within ``r_ring`` of ``(cx, cy)`` on each copper layer."""
    h = grid.pitch_mm
    nx, ny = grid.nx, grid.ny
    ix0 = max(0, int(math.floor((cx - r_ring - grid.origin_x_mm) / h)) - 1)
    ix1 = min(nx, int(math.ceil((cx + r_ring - grid.origin_x_mm) / h)) + 2)
    iy0 = max(0, int(math.floor((cy - r_ring - grid.origin_y_mm) / h)) - 1)
    iy1 = min(ny, int(math.ceil((cy + r_ring - grid.origin_y_mm) / h)) + 2)

    if ix0 < ix1 and iy0 < iy1:
        xx, yy = np.meshgrid(xs[ix0:ix1], ys[iy0:iy1])
        dist = np.hypot(xx - cx, yy - cy)
        in_ring = dist <= r_ring
    else:
        in_ring = None

    layer_cells: Dict[int, List[Tuple[int, float]]] = {}
    for lid in grid.layers:
        ids = node_ids[lid]
        cov = grid.coverage[lid]
        cells: List[Tuple[int, float]] = []
        if in_ring is not None:
            sub_id = ids[iy0:iy1, ix0:ix1]
            sub_cov = cov[iy0:iy1, ix0:ix1]
            m = (sub_id >= 0) & in_ring
            if np.any(m):
                for n_i, c_i in zip(sub_id[m].tolist(), sub_cov[m].tolist()):
                    cells.append((int(n_i), float(c_i)))
        if not cells:
            cy_i, cx_i = grid.xy_to_ij(cx, cy)
            if ids[cy_i, cx_i] >= 0:
                cells.append((int(ids[cy_i, cx_i]), float(cov[cy_i, cx_i])))
        if cells:
            layer_cells[lid] = cells
    return layer_cells


def _evaluate_tracks(
    tracks: Sequence[Track],
    net_name: str,
    grid: RasterGrid,
    voltage_maps: Dict[int, np.ndarray],
    jx_maps: Dict[int, np.ndarray],
    jy_maps: Dict[int, np.ndarray],
    stackup: StackupConfig,
    has_gnd_plane: bool,
) -> List[TraceThermalResult]:
    """Extract solved current, current density, ΔV, and IPC-2152 ΔT per Track segment."""
    results: List[TraceThermalResult] = []
    h = grid.pitch_mm

    for tr in tracks:
        if tr.net != net_name or tr.layer_id not in voltage_maps:
            continue

        dx = tr.x2 - tr.x1
        dy = tr.y2 - tr.y1
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-4:
            continue

        v_map = voltage_maps[tr.layer_id]
        jx_map = jx_maps[tr.layer_id]
        jy_map = jy_maps[tr.layer_id]
        cov_map = grid.coverage[tr.layer_id]
        t_um = stackup.layer_thickness_um(tr.layer_id)
        t_mm = t_um * 1e-3
        is_internal = tr.layer_id not in (1, 2)

        tx, ty = dx / seg_len, dy / seg_len
        nx_v, ny_v = -ty, tx

        # Sample 3 stations (25%, 50%, 75%) and integrate J·t across trace width
        station_currents: List[float] = []
        half_w = tr.width / 2.0
        n_across = max(3, int(math.ceil(tr.width / (h * 0.5))) + 1)
        offsets = np.linspace(-half_w, half_w, n_across)
        ds = (2.0 * half_w) / max(n_across - 1, 1)

        for frac in (0.25, 0.5, 0.75):
            cx = tr.x1 + frac * dx
            cy = tr.y1 + frac * dy
            flux = 0.0
            valid_w = 0.0
            for idx_off, off in enumerate(offsets):
                px = cx + float(off) * nx_v
                py = cy + float(off) * ny_v
                iy, ix = grid.xy_to_ij(px, py)
                if cov_map[iy, ix] > 1e-3 and not np.isnan(jx_map[iy, ix]):
                    j_along = jx_map[iy, ix] * tx + jy_map[iy, ix] * ty
                    w_trap = 0.5 if (idx_off == 0 or idx_off == n_across - 1) else 1.0
                    flux += j_along * (ds * w_trap) * t_mm
                    valid_w += ds * w_trap
            if valid_w > 0.0:
                station_currents.append(abs(flux))

        i_flux = float(np.median(station_currents)) if station_currents else 0.0

        # Voltage drop between trace endpoints
        sy, sx = grid.xy_to_ij(tr.x1, tr.y1)
        ey, ex = grid.xy_to_ij(tr.x2, tr.y2)
        v_start = float(v_map[sy, sx]) if not np.isnan(v_map[sy, sx]) else 0.0
        v_end = float(v_map[ey, ex]) if not np.isnan(v_map[ey, ex]) else v_start
        dv_mv = abs(v_start - v_end) * 1000.0

        # Analytical Ohm cross-check for slender traces
        r_sheet = sheet_resistance_ohm(t_um, stackup.ambient_temp_c)
        r_seg = r_sheet * (seg_len / max(tr.width, 0.02))
        i_ohm = (dv_mv * 1e-3) / r_seg if r_seg > 1e-9 else 0.0

        if seg_len >= 2.0 * tr.width and i_ohm > 0.0 and i_flux > 0.0:
            ratio = i_flux / max(i_ohm, 1e-6)
            if 0.6 <= ratio <= 1.5:
                i_est = 0.5 * (i_flux + i_ohm)
            else:
                i_est = min(i_flux, i_ohm) if i_flux > i_ohm * 1.5 else i_flux
        elif i_flux <= 1e-9 and seg_len >= 2.0 * tr.width and i_ohm > 0.0:
            i_est = i_ohm
        else:
            i_est = i_flux

        area_mm2 = max(tr.width * t_mm, 1e-6)
        j_avg = i_est / area_mm2
        dt_c = ipc2152_trace_delta_t(
            i_est,
            tr.width,
            t_um,
            is_internal=is_internal,
            substrate=stackup.substrate,
            has_adjacent_plane=has_gnd_plane,
        )
        results.append(
            TraceThermalResult(
                record_id=tr.track_id,
                layer_id=tr.layer_id,
                net_name=net_name,
                width_mm=tr.width,
                length_mm=seg_len,
                start_mm=(tr.x1, tr.y1),
                end_mm=(tr.x2, tr.y2),
                copper_um=t_um,
                current_a=i_est,
                current_density_a_mm2=j_avg,
                voltage_drop_mv=dv_mv,
                delta_t_c=dt_c,
                severity=classify_thermal_severity(dt_c),
            )
        )

    results.sort(key=lambda r: r.delta_t_c, reverse=True)
    return results


def solve_rail_ir_drop(
    board: BoardModel,
    rail: RailConfig,
    stackup: StackupConfig,
    precomputed_grid: Optional[RasterGrid] = None,
) -> RailIRResult:
    """Solve 2D multi-layer copper + via + PTH Kirchhoff sparse linear system for a DC rail."""
    t0 = time.perf_counter()
    grid = precomputed_grid or rasterize_net_from_board(
        board,
        rail.net_name,
        pitch_mm=stackup.grid_pitch_mm,
    )
    ny, nx = grid.ny, grid.nx
    h = grid.pitch_mm

    # Assign contiguous integer node IDs to active copper cells per layer
    node_ids: Dict[int, np.ndarray] = {}
    n_grid_nodes = 0
    for lid in grid.layers:
        cov = grid.coverage[lid]
        active = cov > 1e-3
        ids = np.full((ny, nx), -1, dtype=np.int32)
        count = int(np.count_nonzero(active))
        if count > 0:
            ids[active] = np.arange(n_grid_nodes, n_grid_nodes + count, dtype=np.int32)
            n_grid_nodes += count
        node_ids[lid] = ids

    if n_grid_nodes == 0:
        raise ValueError(f"No copper found for rail net '{rail.net_name}' in {board.epcb_path}")

    rail_vias: List[Via] = [v for v in board.vias if v.net == rail.net_name]
    rail_pth_pads: List[Pad] = [
        p for p in board.pads
        if p.layer_id == 12 and p.net == rail.net_name and p.hole_diameter > 1e-6 and p.plated
    ]
    n_vias = len(rail_vias)
    n_pth = len(rail_pth_pads)
    n_total = n_grid_nodes + n_vias + n_pth

    # Collect COO edge blocks as numpy arrays for fast assembly
    row_chunks: List[np.ndarray] = []
    col_chunks: List[np.ndarray] = []
    val_chunks: List[np.ndarray] = []
    diag = np.zeros(n_total, dtype=np.float64)

    # 1. In-plane 2D finite-difference conductances per copper layer (vectorized)
    for lid in grid.layers:
        ids = node_ids[lid]
        cov = grid.coverage[lid]
        g_sheet = 1.0 / sheet_resistance_ohm(stackup.layer_thickness_um(lid), stackup.ambient_temp_c)

        # Horizontal edges: (iy, ix) <-> (iy, ix+1)
        u_h = ids[:, :-1]
        v_h = ids[:, 1:]
        m_h = (u_h >= 0) & (v_h >= 0)
        if np.any(m_h):
            c1 = cov[:, :-1][m_h]
            c2 = cov[:, 1:][m_h]
            g_h = g_sheet * (2.0 * c1 * c2 / (c1 + c2))
            u_flat = u_h[m_h]
            v_flat = v_h[m_h]
            row_chunks.extend((u_flat, v_flat))
            col_chunks.extend((v_flat, u_flat))
            val_chunks.extend((-g_h, -g_h))
            np.add.at(diag, u_flat, g_h)
            np.add.at(diag, v_flat, g_h)

        # Vertical edges: (iy, ix) <-> (iy+1, ix)
        u_v = ids[:-1, :]
        v_v = ids[1:, :]
        m_v = (u_v >= 0) & (v_v >= 0)
        if np.any(m_v):
            c1 = cov[:-1, :][m_v]
            c2 = cov[1:, :][m_v]
            g_v = g_sheet * (2.0 * c1 * c2 / (c1 + c2))
            u_flat = u_v[m_v]
            v_flat = v_v[m_v]
            row_chunks.extend((u_flat, v_flat))
            col_chunks.extend((v_flat, u_flat))
            val_chunks.extend((-g_v, -g_v))
            np.add.at(diag, u_flat, g_v)
            np.add.at(diag, v_flat, g_v)

    # Scalar edge buffers for via & PTH vertical barrel branches
    v_rows: List[int] = []
    v_cols: List[int] = []
    v_vals: List[float] = []

    def add_vertical_edge(u: int, v: int, g: float) -> None:
        if g <= 0.0 or u == v:
            return
        v_rows.append(u)
        v_cols.append(v)
        v_vals.append(-g)
        v_rows.append(v)
        v_cols.append(u)
        v_vals.append(-g)
        diag[u] += g
        diag[v] += g

    xs, ys = grid.coords_1d()

    # 2a. Via vertical barrel coupling (explicit mid-plane internal node per via)
    via_layer_links: List[Dict[int, List[Tuple[int, float]]]] = []
    via_r_ohm: List[float] = []

    for k, via in enumerate(rail_vias):
        v_node = n_grid_nodes + k
        r_barrel = via_barrel_resistance_ohm(
            via.hole_diameter,
            board_thickness_mm=stackup.board_thickness_mm,
            plating_um=stackup.via_plating_um,
            temp_c=stackup.ambient_temp_c,
        )
        via_r_ohm.append(r_barrel)
        g_half = 2.0 / r_barrel
        r_ring = max(via.outer_diameter / 2.0, h * 0.75)

        ring_cells = _collect_ring_cells(grid, node_ids, xs, ys, via.cx, via.cy, r_ring)
        links_k: Dict[int, List[Tuple[int, float]]] = {}
        for lid, cells in ring_cells.items():
            w_sum = sum(w for _, w in cells)
            if w_sum <= 0.0:
                continue
            layer_branches: List[Tuple[int, float]] = []
            for n_i, w_i in cells:
                g_br = g_half * (w_i / w_sum)
                add_vertical_edge(n_i, v_node, g_br)
                layer_branches.append((n_i, g_br))
            links_k[lid] = layer_branches
        via_layer_links.append(links_k)

    # 2b. Multi-layer PTH pad barrel coupling so through-hole headers/pads conduct between layers
    for m, pad in enumerate(rail_pth_pads):
        p_node = n_grid_nodes + n_vias + m
        r_barrel = via_barrel_resistance_ohm(
            pad.hole_diameter,
            board_thickness_mm=stackup.board_thickness_mm,
            plating_um=stackup.via_plating_um,
            temp_c=stackup.ambient_temp_c,
        )
        g_half = 2.0 / r_barrel
        r_ring = max(min(pad.width, pad.height) / 2.0, pad.hole_diameter / 2.0 + 0.1, h * 0.75)

        ring_cells = _collect_ring_cells(grid, node_ids, xs, ys, pad.cx, pad.cy, r_ring)
        for _lid, cells in ring_cells.items():
            w_sum = sum(w for _, w in cells)
            if w_sum <= 0.0:
                continue
            for n_i, w_i in cells:
                g_br = g_half * (w_i / w_sum)
                add_vertical_edge(n_i, p_node, g_br)

    if v_rows:
        row_chunks.append(np.asarray(v_rows, dtype=np.int32))
        col_chunks.append(np.asarray(v_cols, dtype=np.int32))
        val_chunks.append(np.asarray(v_vals, dtype=np.float64))

    # 3. Boundary conditions: Dirichlet voltage sources & Neumann current sinks
    dirichlet_nodes: Dict[int, float] = {}
    rhs = np.zeros(n_total, dtype=np.float64)
    total_sink_current = 0.0

    for port in rail.ports:
        if port.kind == "voltage_source":
            v_val = rail.nominal_voltage_v if port.voltage_v is None else float(port.voltage_v)
            hits = _find_port_nodes(grid, node_ids, port)
            if not hits:
                raise ValueError(f"Voltage source port '{port.name}' has no active copper on '{rail.net_name}'.")
            for nid, _ in hits:
                dirichlet_nodes[nid] = v_val

    if not dirichlet_nodes:
        raise ValueError(f"Rail '{rail.net_name}' has no active voltage_source port connected to copper.")

    for port in rail.ports:
        if port.kind == "current_sink":
            i_val = float(port.current_a or 0.0)
            if i_val == 0.0:
                continue
            hits = [(n, w) for n, w in _find_port_nodes(grid, node_ids, port) if n not in dirichlet_nodes]
            w_sum = sum(w for _, w in hits)
            if w_sum <= 0.0:
                raise ValueError(
                    f"Cannot apply {i_val:g} A at sink port '{port.name}' on '{rail.net_name}': "
                    "no active copper nodes outside the voltage source."
                )
            total_sink_current += abs(i_val)
            for nid, w in hits:
                rhs[nid] -= i_val * (w / w_sum)

    v_src_max = max(dirichlet_nodes.values())

    # Tiny leakage on every non-Dirichlet node prevents singular matrix on disconnected islands
    leakage = 1e-11
    diag += leakage
    rhs += leakage * v_src_max

    # Exact Dirichlet row replacement in COO before CSR conversion
    all_nodes = np.arange(n_total, dtype=np.int32)
    row_chunks.append(all_nodes)
    col_chunks.append(all_nodes)
    val_chunks.append(diag)

    rows_arr = np.concatenate(row_chunks)
    cols_arr = np.concatenate(col_chunks)
    vals_arr = np.concatenate(val_chunks)

    dir_idx = np.fromiter(dirichlet_nodes.keys(), dtype=np.int32, count=len(dirichlet_nodes))
    dir_vals = np.fromiter(dirichlet_nodes.values(), dtype=np.float64, count=len(dirichlet_nodes))
    is_dirichlet = np.zeros(n_total, dtype=bool)
    is_dirichlet[dir_idx] = True

    keep = ~is_dirichlet[rows_arr]
    rows_final = np.concatenate((rows_arr[keep], dir_idx))
    cols_final = np.concatenate((cols_arr[keep], dir_idx))
    vals_final = np.concatenate((vals_arr[keep], np.ones(len(dir_idx), dtype=np.float64)))
    rhs[dir_idx] = dir_vals

    mat = sparse.coo_matrix((vals_final, (rows_final, cols_final)), shape=(n_total, n_total), dtype=np.float64).tocsr()

    # Solve sparse linear system G * V = I
    v_sol = np.asarray(spsolve(mat, rhs), dtype=np.float64)

    # 4. Reconstruct 2D voltage, IR-drop, and current density maps per layer
    voltage_maps: Dict[int, np.ndarray] = {}
    ir_drop_mv_maps: Dict[int, np.ndarray] = {}
    jx_maps: Dict[int, np.ndarray] = {}
    jy_maps: Dict[int, np.ndarray] = {}
    j_mag_maps: Dict[int, np.ndarray] = {}
    copper_masks: Dict[int, np.ndarray] = {}

    min_voltage = v_src_max
    max_j_mag = 0.0
    hotspot_xy = (grid.origin_x_mm, grid.origin_y_mm)
    hotspot_layer = grid.layers[0]
    fallback_j_mag = 0.0
    fallback_xy = hotspot_xy
    fallback_layer = hotspot_layer

    for lid in grid.layers:
        ids = node_ids[lid]
        cov = grid.coverage[lid]
        active = ids >= 0
        copper_masks[lid] = active

        v_map = np.full((ny, nx), np.nan, dtype=np.float64)
        v_map[active] = v_sol[ids[active]]
        voltage_maps[lid] = v_map

        drop_mv = np.where(active, (v_src_max - v_map) * 1000.0, np.nan)
        ir_drop_mv_maps[lid] = drop_mv

        if np.any(active):
            layer_min_v = float(np.nanmin(v_map))
            if layer_min_v < min_voltage:
                min_voltage = layer_min_v

        # Nodal current density (Jx, Jy) in A/mm^2
        t_mm = stackup.layer_thickness_um(lid) * 1e-3
        g_sheet = 1.0 / sheet_resistance_ohm(stackup.layer_thickness_um(lid), stackup.ambient_temp_c)

        ix_flow = np.zeros((ny, nx), dtype=np.float64)
        ix_cnt = np.zeros((ny, nx), dtype=np.float64)
        m_h = active[:, :-1] & active[:, 1:]
        if np.any(m_h):
            c1 = cov[:, :-1]
            c2 = cov[:, 1:]
            g_h = np.where(m_h, g_sheet * (2.0 * c1 * c2 / np.maximum(c1 + c2, 1e-12)), 0.0)
            i_edge = np.where(m_h, g_h * (v_map[:, :-1] - v_map[:, 1:]), 0.0)
            ix_flow[:, :-1] += i_edge
            ix_cnt[:, :-1] += m_h.astype(np.float64)
            ix_flow[:, 1:] += i_edge
            ix_cnt[:, 1:] += m_h.astype(np.float64)
        ix_avg = np.where(ix_cnt > 0, ix_flow / np.maximum(ix_cnt, 1.0), 0.0)

        iy_flow = np.zeros((ny, nx), dtype=np.float64)
        iy_cnt = np.zeros((ny, nx), dtype=np.float64)
        m_v = active[:-1, :] & active[1:, :]
        if np.any(m_v):
            c1 = cov[:-1, :]
            c2 = cov[1:, :]
            g_v = np.where(m_v, g_sheet * (2.0 * c1 * c2 / np.maximum(c1 + c2, 1e-12)), 0.0)
            i_edge = np.where(m_v, g_v * (v_map[:-1, :] - v_map[1:, :]), 0.0)
            iy_flow[:-1, :] += i_edge
            iy_cnt[:-1, :] += m_v.astype(np.float64)
            iy_flow[1:, :] += i_edge
            iy_cnt[1:, :] += m_v.astype(np.float64)
        iy_avg = np.where(iy_cnt > 0, iy_flow / np.maximum(iy_cnt, 1.0), 0.0)

        eff_area = np.maximum(cov * h * t_mm, 1e-9)
        jx = np.where(active, ix_avg / eff_area, np.nan)
        jy = np.where(active, iy_avg / eff_area, np.nan)
        jmag = np.where(active, np.hypot(jx, jy), np.nan)

        jx_maps[lid] = jx
        jy_maps[lid] = jy
        j_mag_maps[lid] = jmag

        # Track hotspot on well-filled cells (cov >= 0.4) to suppress sub-pixel edge noise
        core_mask = active & (cov >= 0.4)
        if np.any(core_mask):
            j_core = np.where(core_mask, jmag, -1.0)
            flat_idx = int(np.argmax(j_core))
            hy, hx = divmod(flat_idx, nx)
            peak_j = float(j_core[hy, hx])
            if peak_j > max_j_mag:
                max_j_mag = peak_j
                hotspot_xy = grid.ij_to_xy(hy, hx)
                hotspot_layer = lid
        elif np.any(active):
            j_any = np.where(active, jmag, -1.0)
            flat_idx = int(np.argmax(j_any))
            hy, hx = divmod(flat_idx, nx)
            peak_j = float(j_any[hy, hx])
            if peak_j > fallback_j_mag:
                fallback_j_mag = peak_j
                fallback_xy = grid.ij_to_xy(hy, hx)
                fallback_layer = lid

    if max_j_mag <= 0.0 and fallback_j_mag > 0.0:
        max_j_mag = fallback_j_mag
        hotspot_xy = fallback_xy
        hotspot_layer = fallback_layer

    # 5. Per-via current and IPC-2152 thermal rise
    via_results: List[ViaCurrentResult] = []
    for k, via in enumerate(rail_vias):
        v_node = n_grid_nodes + k
        v_mid = float(v_sol[v_node])
        links_k = via_layer_links[k]
        layer_currents = [
            sum(g_br * (float(v_sol[n_i]) - v_mid) for n_i, g_br in branches)
            for branches in links_k.values()
        ]
        i_via = 0.5 * sum(abs(x) for x in layer_currents)
        r_via = via_r_ohm[k]
        dv_via_mv = i_via * r_via * 1000.0
        a_via = via_barrel_area_mm2(via.hole_diameter, stackup.via_plating_um)
        j_via = i_via / max(a_via, 1e-9)
        dt_via = ipc2152_via_delta_t(
            i_via,
            via.hole_diameter,
            plating_um=stackup.via_plating_um,
            substrate=stackup.substrate,
        )
        via_results.append(
            ViaCurrentResult(
                record_id=via.via_id,
                net_name=via.net,
                x_mm=via.cx,
                y_mm=via.cy,
                hole_diameter_mm=via.hole_diameter,
                via_diameter_mm=via.outer_diameter,
                current_a=i_via,
                resistance_mohm=r_via * 1000.0,
                voltage_drop_mv=dv_via_mv,
                current_density_a_mm2=j_via,
                delta_t_c=dt_via,
                severity=classify_thermal_severity(dt_via),
            )
        )
    via_results.sort(key=lambda r: r.current_a, reverse=True)

    # 6. Per-track current & IPC-2152 ΔT
    has_gnd_plane = any(
        p.net.upper() in _GND_NET_NAMES for p in board.pours
    ) or any(
        f.net.upper() in _GND_NET_NAMES and f.layer_id in (1, 2) for f in board.fills
    )
    trace_results = _evaluate_tracks(
        board.tracks,
        rail.net_name,
        grid,
        voltage_maps,
        jx_maps,
        jy_maps,
        stackup,
        has_gnd_plane=has_gnd_plane,
    )

    max_ir_drop_mv = max(0.0, (v_src_max - min_voltage) * 1000.0)
    r_eff_mohm = (max_ir_drop_mv / total_sink_current) if total_sink_current > 1e-6 else 0.0
    max_dt = max(
        [0.0]
        + [tr.delta_t_c for tr in trace_results]
        + [vr.delta_t_c for vr in via_results]
    )

    sev: Severity = classify_thermal_severity(max_dt)
    if max_ir_drop_mv > rail.max_ir_drop_mv * 1.5:
        sev = "BLOCKER"
    elif max_ir_drop_mv > rail.max_ir_drop_mv and sev == "OK":
        sev = "WARN"

    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    return RailIRResult(
        net_name=rail.net_name,
        nominal_voltage_v=rail.nominal_voltage_v,
        total_current_a=total_sink_current,
        max_ir_drop_mv=max_ir_drop_mv,
        min_voltage_v=min_voltage,
        effective_resistance_mohm=r_eff_mohm,
        max_current_density_a_mm2=max_j_mag,
        max_delta_t_c=max_dt,
        severity=sev,
        solve_time_ms=elapsed_ms,
        grid_pitch_mm=h,
        grid_origin_mm=(grid.origin_x_mm, grid.origin_y_mm),
        grid_shape=(ny, nx),
        layers=grid.layers,
        copper_um=stackup.layer_thickness_um(1),
        substrate=stackup.substrate,
        voltage_maps=voltage_maps,
        ir_drop_mv_maps=ir_drop_mv_maps,
        j_mag_maps=j_mag_maps,
        copper_masks=copper_masks,
        via_results=via_results,
        trace_results=trace_results,
        hotspot_xy_mm=hotspot_xy,
        hotspot_layer=hotspot_layer,
        ports=list(rail.ports),
    )


def sweep_copper_weights(
    board: BoardModel,
    rail: RailConfig,
    copper_specs: Sequence[str] = ("1/3oz", "1/2oz", "1oz", "2oz"),
    base_stackup: Optional[StackupConfig] = None,
    auto_substrate: Optional[bool] = None,
    substrate: Optional[SubstrateType] = None,
    board_thickness_mm: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Sweep copper weights on a single precomputed ``RasterGrid`` for fast comparison.

    When ``auto_substrate=True`` (default when neither ``substrate`` nor
    ``board_thickness_mm`` is explicitly passed), specs with copper thickness
    ``<= 18 um`` (e.g. ``1/3oz``, ``1/2oz``) automatically use ``FPC_PI``
    (polyimide flex) and 0.15 mm board thickness unless the base stackup already
    specifies a thinner board.

    When ``auto_substrate=False`` OR explicit ``substrate`` / ``board_thickness_mm``
    are supplied, substrate and board thickness are strictly locked across every
    swept copper weight so via barrel lengths stay constant and IR-drop scales
    monotonically with copper thickness.
    """
    base = base_stackup or StackupConfig()
    explicit_lock = (substrate is not None) or (board_thickness_mm is not None)
    use_auto_substrate = (not explicit_lock) if auto_substrate is None else bool(auto_substrate)

    locked_substrate: SubstrateType = substrate if substrate is not None else base.substrate
    if board_thickness_mm is not None:
        locked_board_t_mm = float(board_thickness_mm)
    elif substrate is not None:
        if base_stackup is not None and base.substrate == substrate:
            locked_board_t_mm = base.board_thickness_mm
        else:
            locked_board_t_mm = 0.15 if substrate == "FPC_PI" else 1.6
    else:
        locked_board_t_mm = base.board_thickness_mm

    precomputed_grid = rasterize_net_from_board(
        board,
        rail.net_name,
        pitch_mm=base.grid_pitch_mm,
    )

    sweep_results: List[Dict[str, Any]] = []
    for spec in copper_specs:
        cu_um = parse_copper_spec_um(spec)
        if use_auto_substrate and cu_um <= 18.0:
            eff_substrate: SubstrateType = "FPC_PI"
            board_t_mm = 0.15 if locked_board_t_mm > 0.4 else locked_board_t_mm
        else:
            eff_substrate = locked_substrate
            board_t_mm = locked_board_t_mm

        cu_map = {lid: cu_um for lid in precomputed_grid.layers}
        cu_map.setdefault(1, cu_um)
        cu_map.setdefault(2, cu_um)

        stackup = StackupConfig(
            copper_thickness_um=cu_map,
            board_thickness_mm=board_t_mm,
            via_plating_um=base.via_plating_um,
            ambient_temp_c=base.ambient_temp_c,
            substrate=eff_substrate,
            grid_pitch_mm=precomputed_grid.pitch_mm,
        )
        res = solve_rail_ir_drop(
            board,
            rail,
            stackup,
            precomputed_grid=precomputed_grid,
        )
        sweep_results.append(
            {
                "spec": str(spec),
                "copper_um": round(cu_um, 1),
                "substrate": eff_substrate,
                "board_thickness_mm": round(board_t_mm, 3),
                "max_ir_drop_mv": round(res.max_ir_drop_mv, 3),
                "effective_resistance_mohm": round(res.effective_resistance_mohm, 3),
                "max_current_density_a_mm2": round(res.max_current_density_a_mm2, 2),
                "max_delta_t_c": round(res.max_delta_t_c, 2),
                "severity": res.severity,
                "solve_time_ms": round(res.solve_time_ms, 2),
                "result": res,
            }
        )

    return sweep_results
