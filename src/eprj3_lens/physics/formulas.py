"""Quasi-static copper physics & IPC-2152 steady-state thermal rise models."""

from __future__ import annotations

import math

from ..models import MIL_TO_MM
from .models import Severity, SubstrateType

# Annealed copper electrical resistivity at 20°C (Ohm*m) & tempco (1/K)
COPPER_RHO_20C: float = 1.724e-8
COPPER_ALPHA_TC: float = 0.00393

# IPC-2152 / IPC-2221 universal cross-section curve exponents
IPC_EXP_DT: float = 0.44
IPC_EXP_AREA: float = 0.725
IPC_K_EXTERNAL: float = 0.048
IPC_K_INTERNAL: float = 0.024
IPC_K_VIA: float = 0.036

THERMAL_WARN_C: float = 10.0
THERMAL_BLOCKER_C: float = 25.0


def copper_resistivity(temp_c: float = 25.0) -> float:
    """Return copper bulk resistivity rho(T) in Ohm*m."""
    return COPPER_RHO_20C * (1.0 + COPPER_ALPHA_TC * (temp_c - 20.0))


def sheet_resistance_ohm(copper_um: float, temp_c: float = 25.0) -> float:
    """Return sheet resistance R_sheet = rho(T) / t_Cu in Ohm/sq."""
    t_m = max(copper_um, 1.0) * 1e-6
    return copper_resistivity(temp_c) / t_m


def via_barrel_area_mm2(hole_diameter_mm: float, plating_um: float = 20.0) -> float:
    """Return plated copper via barrel cross-sectional area in mm^2."""
    d = max(hole_diameter_mm, 0.05)
    t = max(plating_um, 5.0) * 1e-3  # mm
    r_out = d / 2.0
    r_in = max(0.0, r_out - t)
    return math.pi * (r_out * r_out - r_in * r_in)


def via_barrel_resistance_ohm(
    hole_diameter_mm: float,
    board_thickness_mm: float = 1.6,
    plating_um: float = 20.0,
    temp_c: float = 25.0,
) -> float:
    """Return DC resistance (Ohm) of a plated through-hole via barrel."""
    area_m2 = via_barrel_area_mm2(hole_diameter_mm, plating_um) * 1e-6
    length_m = max(board_thickness_mm, 0.05) * 1e-3
    return copper_resistivity(temp_c) * length_m / area_m2


def classify_thermal_severity(delta_t_c: float) -> Severity:
    if delta_t_c > THERMAL_BLOCKER_C:
        return "BLOCKER"
    if delta_t_c > THERMAL_WARN_C:
        return "WARN"
    return "OK"


def _effective_ipc_k(
    copper_um: float,
    is_internal: bool,
    substrate: SubstrateType,
    has_adjacent_plane: bool,
) -> float:
    k = IPC_K_INTERNAL if is_internal else IPC_K_EXTERNAL
    if substrate == "FPC_PI":
        k *= 0.84
    elif copper_um >= 65.0:
        k *= 1.05
    elif copper_um <= 15.0:
        k *= 0.90
    if has_adjacent_plane and not is_internal:
        k *= 1.15
    return k


def ipc2152_trace_delta_t(
    current_a: float,
    width_mm: float,
    copper_um: float,
    is_internal: bool = False,
    substrate: SubstrateType = "FR4",
    has_adjacent_plane: bool = False,
) -> float:
    """Estimate trace steady-state temperature rise ΔT (°C) using IPC-2152."""
    i_abs = abs(current_a)
    if i_abs < 1e-6:
        return 0.0
    t_mm = max(copper_um, 1.0) * 1e-3
    area_mm2 = max(width_mm, 0.02) * t_mm
    area_mil2 = area_mm2 / (MIL_TO_MM * MIL_TO_MM)
    k = _effective_ipc_k(copper_um, is_internal, substrate, has_adjacent_plane)
    denom = k * (area_mil2 ** IPC_EXP_AREA)
    if denom <= 1e-12:
        return 999.0
    dt = (i_abs / denom) ** (1.0 / IPC_EXP_DT)
    return float(min(dt, 500.0))


def ipc2152_trace_max_current(
    target_delta_t_c: float,
    width_mm: float,
    copper_um: float,
    is_internal: bool = False,
    substrate: SubstrateType = "FR4",
    has_adjacent_plane: bool = False,
) -> float:
    """Invert IPC-2152 to get max allowable current (A) for target ΔT."""
    t_mm = max(copper_um, 1.0) * 1e-3
    area_mil2 = (max(width_mm, 0.02) * t_mm) / (MIL_TO_MM * MIL_TO_MM)
    k = _effective_ipc_k(copper_um, is_internal, substrate, has_adjacent_plane)
    return float(k * (max(target_delta_t_c, 0.1) ** IPC_EXP_DT) * (area_mil2 ** IPC_EXP_AREA))


def ipc2152_recommended_width_mm(
    current_a: float,
    target_delta_t_c: float,
    copper_um: float,
    is_internal: bool = False,
    substrate: SubstrateType = "FR4",
    has_adjacent_plane: bool = False,
    min_width_mm: float = 0.25,
) -> float:
    """Compute minimum trace width (mm) so IPC-2152 ΔT <= target_delta_t_c."""
    i_abs = abs(current_a)
    if i_abs < 1e-6:
        return min_width_mm
    k = _effective_ipc_k(copper_um, is_internal, substrate, has_adjacent_plane)
    area_mil2 = (i_abs / (k * (max(target_delta_t_c, 0.5) ** IPC_EXP_DT))) ** (1.0 / IPC_EXP_AREA)
    area_mm2 = area_mil2 * (MIL_TO_MM * MIL_TO_MM)
    t_mm = max(copper_um, 1.0) * 1e-3
    return float(max(min_width_mm, area_mm2 / t_mm))


def ipc2152_via_delta_t(
    current_a: float,
    hole_diameter_mm: float,
    plating_um: float = 20.0,
    substrate: SubstrateType = "FR4",
) -> float:
    """Estimate plated via barrel steady-state ΔT (°C) using IPC-2152 barrel cross-section."""
    i_abs = abs(current_a)
    if i_abs < 1e-6:
        return 0.0
    area_mm2 = via_barrel_area_mm2(hole_diameter_mm, plating_um)
    area_mil2 = area_mm2 / (MIL_TO_MM * MIL_TO_MM)
    k = IPC_K_VIA * (0.85 if substrate == "FPC_PI" else 1.0)
    denom = k * (area_mil2 ** IPC_EXP_AREA)
    if denom <= 1e-12:
        return 999.0
    dt = (i_abs / denom) ** (1.0 / IPC_EXP_DT)
    return float(min(dt, 500.0))


def ipc2152_via_max_current(
    target_delta_t_c: float,
    hole_diameter_mm: float,
    plating_um: float = 20.0,
    substrate: SubstrateType = "FR4",
) -> float:
    """Maximum current per via (A) for target ΔT (°C)."""
    area_mm2 = via_barrel_area_mm2(hole_diameter_mm, plating_um)
    area_mil2 = area_mm2 / (MIL_TO_MM * MIL_TO_MM)
    k = IPC_K_VIA * (0.85 if substrate == "FPC_PI" else 1.0)
    return float(k * (max(target_delta_t_c, 0.5) ** IPC_EXP_DT) * (area_mil2 ** IPC_EXP_AREA))
