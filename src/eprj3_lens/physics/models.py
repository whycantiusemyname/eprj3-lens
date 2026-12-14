"""Data models for 2D quasi-static DC IR-drop, IPC-2152 thermal, return-path, and decoupling physics."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Tuple

Severity = Literal["OK", "WARN", "BLOCKER"]
SubstrateType = Literal["FR4", "FPC_PI"]

COPPER_OZ_TO_UM: Dict[str, float] = {
    "1/3": 12.0,
    "0.33": 12.0,
    "1/2": 18.0,
    "0.5": 18.0,
    "1": 35.0,
    "1.0": 35.0,
    "2": 70.0,
    "2.0": 70.0,
    "3": 105.0,
}


def parse_copper_spec_um(spec: str | float | int) -> float:
    """Parse copper weight spec like '1/3oz', '0.5oz', '1oz', '2oz', '35um', or numeric um into um."""
    if isinstance(spec, (int, float)):
        v = float(spec)
        return v * 35.0 if v <= 4.0 else v
    s = str(spec).strip().lower().replace(" ", "")
    if not s:
        return 35.0
    if s.endswith("um") or s.endswith("μm"):
        num = re.sub(r"(um|μm)$", "", s)
        return float(num)
    if s.endswith("oz"):
        key = s[:-2]
        if key in COPPER_OZ_TO_UM:
            return COPPER_OZ_TO_UM[key]
        if "/" in key:
            a, b = key.split("/", 1)
            return 35.0 * (float(a) / float(b))
        return 35.0 * float(key)
    if s in COPPER_OZ_TO_UM:
        return COPPER_OZ_TO_UM[s]
    if "/" in s:
        a, b = s.split("/", 1)
        return 35.0 * (float(a) / float(b))
    v = float(s)
    return v * 35.0 if v <= 4.0 else v


@dataclass
class StackupConfig:
    """Physical stackup and copper parameters."""

    copper_thickness_um: Dict[int, float] = field(default_factory=lambda: {1: 35.0, 2: 35.0})
    board_thickness_mm: float = 1.6
    via_plating_um: float = 20.0
    ambient_temp_c: float = 25.0
    substrate: SubstrateType = "FR4"
    grid_pitch_mm: float = 0.15

    @classmethod
    def from_copper(
        cls,
        copper: str | float = "1oz",
        substrate: SubstrateType = "FR4",
        board_thickness_mm: Optional[float] = None,
        grid_pitch_mm: float = 0.15,
        ambient_temp_c: float = 25.0,
        via_plating_um: float = 20.0,
    ) -> "StackupConfig":
        um = parse_copper_spec_um(copper)
        if board_thickness_mm is None:
            board_thickness_mm = 0.15 if substrate == "FPC_PI" else 1.6
        return cls(
            copper_thickness_um={1: um, 2: um},
            board_thickness_mm=board_thickness_mm,
            via_plating_um=via_plating_um,
            ambient_temp_c=ambient_temp_c,
            substrate=substrate,
            grid_pitch_mm=grid_pitch_mm,
        )

    def layer_thickness_um(self, layer_id: int) -> float:
        if layer_id in self.copper_thickness_um:
            return self.copper_thickness_um[layer_id]
        return self.copper_thickness_um.get(1, 35.0)


@dataclass
class PortSpec:
    """Electrical boundary condition on a power net."""

    name: str
    kind: Literal["voltage_source", "current_sink"]
    x_mm: float
    y_mm: float
    radius_mm: float = 0.8
    layer_id: int = 1
    voltage_v: Optional[float] = None
    current_a: Optional[float] = None
    selection_basis: str = "explicit"


@dataclass
class RailConfig:
    """Simulation configuration for a single DC power rail."""

    net_name: str
    nominal_voltage_v: float
    ports: List[PortSpec]
    max_ir_drop_mv: float = 50.0


@dataclass
class ReturnPathSpec:
    """Specification for checking a signal net against its reference plane."""

    signal_net: str
    reference_net: str = "GND"
    signal_layer: int = 1
    reference_layer: int = 2
    max_detour_ratio_warn: float = 1.15
    max_detour_ratio_blocker: float = 1.35


@dataclass
class DecouplingSpec:
    """Explicit or auto-detected IC-to-decoupling-cap check specification."""

    ic_ref: str
    cap_ref: str
    power_net: str
    gnd_net: str = "GND"
    ic_pwr_xy_mm: Optional[Tuple[float, float]] = None
    ic_gnd_xy_mm: Optional[Tuple[float, float]] = None
    cap_pwr_xy_mm: Optional[Tuple[float, float]] = None
    cap_gnd_xy_mm: Optional[Tuple[float, float]] = None
    assigned_ic: Optional[str] = None
    assignment_basis: str = "explicit"


@dataclass
class ViaCurrentResult:
    record_id: str
    net_name: str
    x_mm: float
    y_mm: float
    hole_diameter_mm: float
    via_diameter_mm: float
    current_a: float
    resistance_mohm: float
    voltage_drop_mv: float
    current_density_a_mm2: float
    delta_t_c: float
    severity: Severity


@dataclass
class TraceThermalResult:
    record_id: str
    layer_id: int
    net_name: str
    width_mm: float
    length_mm: float
    start_mm: Tuple[float, float]
    end_mm: Tuple[float, float]
    copper_um: float
    current_a: float
    current_density_a_mm2: float
    voltage_drop_mv: float
    delta_t_c: float
    severity: Severity


@dataclass
class RailIRResult:
    """2D DC IR-Drop + Current Density + IPC-2152 Thermal result for a power rail."""

    net_name: str
    nominal_voltage_v: float
    total_current_a: float
    max_ir_drop_mv: float
    min_voltage_v: float
    effective_resistance_mohm: float
    max_current_density_a_mm2: float
    max_delta_t_c: float
    severity: Severity
    solve_time_ms: float
    grid_pitch_mm: float
    grid_origin_mm: Tuple[float, float]
    grid_shape: Tuple[int, int]  # (ny, nx)
    layers: List[int]
    copper_um: float = 35.0
    substrate: SubstrateType = "FR4"
    voltage_maps: Dict[int, Any] = field(default_factory=dict)
    ir_drop_mv_maps: Dict[int, Any] = field(default_factory=dict)
    j_mag_maps: Dict[int, Any] = field(default_factory=dict)
    copper_masks: Dict[int, Any] = field(default_factory=dict)
    via_results: List[ViaCurrentResult] = field(default_factory=list)
    trace_results: List[TraceThermalResult] = field(default_factory=list)
    hotspot_xy_mm: Tuple[float, float] = (0.0, 0.0)
    hotspot_layer: int = 1
    ports: List[PortSpec] = field(default_factory=list)

    def to_summary_dict(self) -> Dict[str, Any]:
        return {
            "net_name": self.net_name,
            "nominal_voltage_v": self.nominal_voltage_v,
            "copper_um": round(self.copper_um, 1),
            "substrate": self.substrate,
            "total_current_a": round(self.total_current_a, 4),
            "max_ir_drop_mv": round(self.max_ir_drop_mv, 3),
            "min_voltage_v": round(self.min_voltage_v, 5),
            "effective_resistance_mohm": round(self.effective_resistance_mohm, 3),
            "max_current_density_a_mm2": round(self.max_current_density_a_mm2, 2),
            "max_delta_t_c": round(self.max_delta_t_c, 2),
            "severity": self.severity,
            "solve_time_ms": round(self.solve_time_ms, 2),
            "grid_pitch_mm": self.grid_pitch_mm,
            "grid_shape": list(self.grid_shape),
            "hotspot_xy_mm": [round(self.hotspot_xy_mm[0], 3), round(self.hotspot_xy_mm[1], 3)],
            "hotspot_layer": self.hotspot_layer,
            "ports": [
                {
                    "name": p.name,
                    "kind": p.kind,
                    "selection_basis": p.selection_basis,
                    "xy_mm": [round(p.x_mm, 3), round(p.y_mm, 3)],
                    "layer_id": p.layer_id,
                    "voltage_v": p.voltage_v,
                    "current_a": p.current_a,
                }
                for p in self.ports
            ],
            "top_vias": [
                {
                    "id": v.record_id,
                    "xy_mm": [round(v.x_mm, 3), round(v.y_mm, 3)],
                    "hole_mm": round(v.hole_diameter_mm, 3),
                    "current_a": round(v.current_a, 4),
                    "resistance_mohm": round(v.resistance_mohm, 3),
                    "delta_t_c": round(v.delta_t_c, 2),
                    "severity": v.severity,
                }
                for v in self.via_results[:15]
            ],
            "top_traces": [
                {
                    "id": t.record_id,
                    "layer_id": t.layer_id,
                    "width_mm": round(t.width_mm, 3),
                    "length_mm": round(t.length_mm, 2),
                    "current_a": round(t.current_a, 3),
                    "current_density_a_mm2": round(t.current_density_a_mm2, 2),
                    "voltage_drop_mv": round(t.voltage_drop_mv, 2),
                    "delta_t_c": round(t.delta_t_c, 2),
                    "severity": t.severity,
                }
                for t in self.trace_results[:20]
            ],
        }


@dataclass
class SplitCrossing:
    start_mm: Tuple[float, float]
    end_mm: Tuple[float, float]
    center_mm: Tuple[float, float]
    gap_length_mm: float


@dataclass
class ReturnPathResult:
    signal_net: str
    reference_net: str
    signal_layer: int
    reference_layer: int
    signal_length_mm: float
    return_length_mm: float
    detour_ratio: float
    has_split_crossing: bool
    connected: bool
    split_crossings: List[SplitCrossing]
    severity: Severity
    solve_time_ms: float = 0.0
    signal_points_mm: List[Tuple[float, float]] = field(default_factory=list)
    return_points_mm: List[Tuple[float, float]] = field(default_factory=list)
    ref_copper_mask: Any = None
    grid_origin_mm: Tuple[float, float] = (0.0, 0.0)
    grid_pitch_mm: float = 0.2
    recommendation: str = ""

    def to_summary_dict(self) -> Dict[str, Any]:
        return {
            "signal_net": self.signal_net,
            "reference_net": self.reference_net,
            "signal_layer": self.signal_layer,
            "reference_layer": self.reference_layer,
            "signal_length_mm": round(self.signal_length_mm, 3),
            "return_length_mm": round(self.return_length_mm, 3) if self.connected else None,
            "detour_ratio": round(self.detour_ratio, 3) if self.connected else None,
            "has_split_crossing": self.has_split_crossing,
            "connected": self.connected,
            "severity": self.severity,
            "solve_time_ms": round(self.solve_time_ms, 2),
            "split_crossings": [
                {
                    "start_mm": [round(c.start_mm[0], 3), round(c.start_mm[1], 3)],
                    "end_mm": [round(c.end_mm[0], 3), round(c.end_mm[1], 3)],
                    "center_mm": [round(c.center_mm[0], 3), round(c.center_mm[1], 3)],
                    "gap_length_mm": round(c.gap_length_mm, 3),
                }
                for c in self.split_crossings
            ],
            "recommendation": self.recommendation,
        }


@dataclass
class DecouplingLoopResult:
    ic_ref: str
    cap_ref: str
    power_net: str
    gnd_net: str
    pwr_path_mm: float
    gnd_path_mm: float
    total_loop_mm: float
    estimated_inductance_nh: float
    severity: Severity
    ic_pwr_mm: Tuple[float, float]
    cap_pwr_mm: Tuple[float, float]
    recommendation: str = ""
    assigned_ic: Optional[str] = None
    ic_gnd_mm: Optional[Tuple[float, float]] = None
    cap_gnd_mm: Optional[Tuple[float, float]] = None
    power_path_pts_mm: List[Tuple[float, float]] = field(default_factory=list)
    gnd_path_pts_mm: List[Tuple[float, float]] = field(default_factory=list)
    assignment_basis: str = "explicit"

    @property
    def connected(self) -> bool:
        return math.isfinite(self.total_loop_mm)

    def to_summary_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "ic_ref": self.ic_ref,
            "cap_ref": self.cap_ref,
            "assignment_basis": self.assignment_basis,
            "power_net": self.power_net,
            "gnd_net": self.gnd_net,
            "connected": self.connected,
            "pwr_path_mm": round(self.pwr_path_mm, 3) if math.isfinite(self.pwr_path_mm) else None,
            "gnd_path_mm": round(self.gnd_path_mm, 3) if math.isfinite(self.gnd_path_mm) else None,
            "total_loop_mm": round(self.total_loop_mm, 3) if self.connected else None,
            "estimated_inductance_nh": round(self.estimated_inductance_nh, 2) if self.connected else None,
            "severity": self.severity,
            "ic_pwr_mm": [round(self.ic_pwr_mm[0], 3), round(self.ic_pwr_mm[1], 3)],
            "cap_pwr_mm": [round(self.cap_pwr_mm[0], 3), round(self.cap_pwr_mm[1], 3)],
            "recommendation": self.recommendation,
        }
        if self.assigned_ic is not None:
            out["assigned_ic"] = self.assigned_ic
        return out
