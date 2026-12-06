"""Deterministic holdout corpus generator & fault injector for eprj3-lens-bench v1.0.

Generates:
  - 4 clean MIT holdout base boards under benchmarks/boards/
  - Controlled single- and multi-defect mutated variants under benchmarks/boards/variants/
  - 24 stratified tasks (6 T1, 6 T2, 7 T3-V, 5 T3-N) in benchmarks/tasks/tasks.json
  - Isolated exact ground truth in benchmarks/answer_key/ground_truth.json

Usage:
    python -m benchmarks.mutate_board [--seed 20261207] [--validate]
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from eprj3_lens.parsers import load_fab_pack, parse_eprj3
from eprj3_lens.physics import (
    RailConfig,
    ReturnPathSpec,
    StackupConfig,
    analyze_return_path,
    auto_detect_signal_and_ref_layers,
    evaluate_all_decoupling_loops,
    infer_rail_ports,
    solve_rail_ir_drop,
    sweep_copper_weights,
)
from eprj3_lens.rules import run_checks
from eprj3_lens.spatial import fill_to_polygon, pad_to_polygon

from .board_builder import (
    build_header_footprint,
    build_qfn_footprint,
    build_smd_2pin_footprint,
    build_smd_connector_footprint,
    emit_benchmark_board,
    rect_pts,
)

BENCH_ROOT = Path(__file__).resolve().parent
BOARDS_DIR = BENCH_ROOT / "boards"
VARIANTS_DIR = BOARDS_DIR / "variants"
TASKS_DIR = BENCH_ROOT / "tasks"
ANSWER_KEY_DIR = BENCH_ROOT / "answer_key"


# ---------------------------------------------------------------------------
# 4 Holdout Clean Base Board Specs (100% original, completely distinct from examples/)
# ---------------------------------------------------------------------------


def _spec_holdout_2l_mcu(
    *,
    u1_pcb_paste: str = "quad_l7",
    u1_sch_paste: str = "quad_l7",
    u2_pcb_paste: str = "quad_l7",
    u2_sch_paste: str = "quad_l7",
    u1_inherit_solder: bool = False,
    rule_solder_top_mm: float = 0.0508,
    add_u3_wrong_l9: bool = False,
    extra_vias: Optional[List[Dict[str, Any]]] = None,
    gnd_fractured: bool = False,
    extra_gerber_gto_lines: Optional[List[Tuple[float, float, float, float, float]]] = None,
    duplicate_drill: bool = False,
    cpl_overrides: Optional[Dict[str, Dict[str, float]]] = None,
    ambiguous_0402_silk: bool = False,
    resurrect_gtp_for_designators: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """2-layer MCU + QFN-24 + QFN-16 SPI Flash + dense 0402 bank (42 x 32 mm)."""
    fp_u1_pcb = build_qfn_footprint(
        "fp_bm_mcu_qfn24",
        "QFN-24_5x5_EP",
        pins_per_side=6,
        pitch_mm=0.50,
        body_mm=4.6,
        epad_mm=2.40,
        epad_paste_mode=u1_pcb_paste,
        inherit_solder_rule=u1_inherit_solder,
    )
    fp_u1_sch = build_qfn_footprint(
        "fp_bm_mcu_qfn24",
        "QFN-24_5x5_EP",
        pins_per_side=6,
        pitch_mm=0.50,
        body_mm=4.6,
        epad_mm=2.40,
        epad_paste_mode=u1_sch_paste,
        inherit_solder_rule=u1_inherit_solder,
    )
    fp_u2_pcb = build_qfn_footprint(
        "fp_bm_flash_qfn16",
        "QFN-16_3x3_EP",
        pins_per_side=4,
        pitch_mm=0.50,
        body_mm=3.0,
        epad_mm=1.60,
        epad_paste_mode=u2_pcb_paste,
    )
    fp_u2_sch = build_qfn_footprint(
        "fp_bm_flash_qfn16",
        "QFN-16_3x3_EP",
        pins_per_side=4,
        pitch_mm=0.50,
        body_mm=3.0,
        epad_mm=1.60,
        epad_paste_mode=u2_sch_paste,
    )
    fp_0402 = build_smd_2pin_footprint("fp_bm_0402", "R0402", pad_pitch_x=1.0, pad_w=0.55, pad_h=0.60, silk_bar_y=0.56)
    fp_hdr = build_header_footprint("fp_bm_hdr4", "HDR_1x4_2.54", pins=4)

    pcb_fps = [fp_u1_pcb, fp_u2_pcb, fp_0402, fp_hdr]
    sch_fps = [fp_u1_sch, fp_u2_sch, fp_0402, fp_hdr]

    if add_u3_wrong_l9:
        fp_u3 = build_qfn_footprint(
            "fp_bm_aux_qfn12",
            "QFN-12_2.6x2.6_EP",
            pins_per_side=3,
            pitch_mm=0.50,
            body_mm=2.6,
            epad_mm=1.40,
            epad_paste_mode="wrong_l9",
        )
        pcb_fps.append(fp_u3)
        sch_fps.append(fp_u3)

    # Dense 0402 resistor pair R3 (x=31.0, y=10.5) & R4 (x=31.0, y=8.5)
    # If ambiguous_0402_silk=True: R3's silkscreen designator sits clear of all pads, right below R4,
    # visually closer to R4 than to R3 (0 DRC errors, classic visual attribution ambiguity!).
    r3_des_x, r3_des_y = (32.4, 10.2) if not ambiguous_0402_silk else (32.3, 8.3)
    r4_des_x, r4_des_y = (32.4, 8.2) if not ambiguous_0402_silk else (35.5, 6.2)

    components: List[Dict[str, Any]] = [
        {
            "designator": "J1",
            "device": "HDR_1x4_SWD",
            "fp_uuid": "fp_bm_hdr4",
            "fp_name": "HDR_1x4_2.54",
            "x": 4.2,
            "y": 16.0,
            "angle": 0,
            "des_x": 2.8,
            "des_y": 23.0,
            "pin_nets": {"1": "VDD_3V3", "2": "SPI_SCK", "3": "SPI_MOSI", "4": "GND"},
        },
        {
            "designator": "U1",
            "device": "MCU_QFN24",
            "fp_uuid": "fp_bm_mcu_qfn24",
            "fp_name": "QFN-24_5x5_EP",
            "x": 15.0,
            "y": 16.5,
            "angle": 0,
            "des_x": 13.5,
            "des_y": 20.6,
            "pin_nets": {"1": "VDD_3V3", "2": "SPI_SCK", "3": "SPI_MOSI", "4": "SPI_MISO", "12": "GND", "EP": "GND"},
        },
        {
            "designator": "U2",
            "device": "FLASH_QFN16",
            "fp_uuid": "fp_bm_flash_qfn16",
            "fp_name": "QFN-16_3x3_EP",
            "x": 29.0,
            "y": 20.0,
            "angle": 0,
            "des_x": 27.6,
            "des_y": 23.4,
            "pin_nets": {"1": "VDD_3V3", "2": "SPI_SCK", "3": "SPI_MOSI", "4": "SPI_MISO", "8": "GND", "EP": "GND"},
        },
        {
            "designator": "R1",
            "device": "10k_0402",
            "fp_uuid": "fp_bm_0402",
            "fp_name": "R0402",
            "x": 22.5,
            "y": 24.5,
            "angle": 0,
            "des_x": 21.8,
            "des_y": 25.8,
            "pin_nets": {"1": "VDD_3V3", "2": "SPI_SCK"},
        },
        {
            "designator": "R2",
            "device": "10k_0402",
            "fp_uuid": "fp_bm_0402",
            "fp_name": "R0402",
            "x": 22.5,
            "y": 21.5,
            "angle": 0,
            "des_x": 21.8,
            "des_y": 22.7,
            "pin_nets": {"1": "VDD_3V3", "2": "SPI_MOSI"},
        },
        {
            "designator": "C1",
            "device": "100nF_0402",
            "fp_uuid": "fp_bm_0402",
            "fp_name": "R0402",
            "x": 15.0,
            "y": 9.0,
            "angle": 0,
            "des_x": 14.3,
            "des_y": 7.0,
            "pin_nets": {"1": "VDD_3V3", "2": "GND"},
        },
        {
            "designator": "C2",
            "device": "100nF_0402",
            "fp_uuid": "fp_bm_0402",
            "fp_name": "R0402",
            "x": 22.5,
            "y": 9.0,
            "angle": 0,
            "des_x": 21.8,
            "des_y": 7.0,
            "pin_nets": {"1": "VDD_3V3", "2": "GND"},
        },
        {
            "designator": "R3",
            "device": "33R_0402",
            "fp_uuid": "fp_bm_0402",
            "fp_name": "R0402",
            "x": 31.0,
            "y": 10.5,
            "angle": 0,
            "des_x": r3_des_x,
            "des_y": r3_des_y,
            "pin_nets": {"1": "SPI_MISO", "2": "GND"},
        },
        {
            "designator": "R4",
            "device": "33R_0402",
            "fp_uuid": "fp_bm_0402",
            "fp_name": "R0402",
            "x": 31.0,
            "y": 8.5,
            "angle": 0,
            "des_x": r4_des_x,
            "des_y": r4_des_y,
            "pin_nets": {"1": "SPI_SCK", "2": "GND"},
        },
    ]

    if add_u3_wrong_l9:
        components.append(
            {
                "designator": "U3",
                "device": "SENSOR_QFN12",
                "fp_uuid": "fp_bm_aux_qfn12",
                "fp_name": "QFN-12_2.6x2.6_EP",
                "x": 36.0,
                "y": 20.0,
                "angle": 0,
                "des_x": 34.8,
                "des_y": 23.1,
                "pin_nets": {"1": "VDD_3V3", "6": "GND", "EP": "GND"},
            }
        )

    tracks = [
        {"net": "VDD_3V3", "layer_id": 1, "x1": 4.2, "y1": 12.19, "x2": 12.6, "y2": 17.75, "w": 0.45},
        {"net": "VDD_3V3", "layer_id": 1, "x1": 15.0, "y1": 16.5, "x2": 22.0, "y2": 24.5, "w": 0.35},
        {"net": "SPI_SCK", "layer_id": 1, "x1": 17.4, "y1": 17.25, "x2": 27.4, "y2": 20.25, "w": 0.20},
        {"net": "SPI_MOSI", "layer_id": 1, "x1": 17.4, "y1": 16.75, "x2": 27.4, "y2": 19.75, "w": 0.20},
        {"net": "SPI_MISO", "layer_id": 1, "x1": 17.4, "y1": 16.25, "x2": 27.4, "y2": 19.25, "w": 0.20},
    ]

    vias = [
        {"net": "GND", "x": 15.0, "y": 16.5, "hd": 0.30, "od": 0.60},  # inside U1 EPAD (allowed)
        {"net": "GND", "x": 29.0, "y": 20.0, "hd": 0.30, "od": 0.60},  # inside U2 EPAD (allowed)
        {"net": "GND", "x": 17.2, "y": 9.0, "hd": 0.30, "od": 0.60},
        {"net": "GND", "x": 24.8, "y": 9.0, "hd": 0.30, "od": 0.60},
    ]
    if extra_vias:
        vias.extend(extra_vias)

    if gnd_fractured:
        # 3 disconnected islands + hair-thin 0.18mm pseudo-neck in island 1
        pours = [
            {
                "name": "GND_BOT",
                "net": "GND",
                "layer_id": 2,
                "boundary": [(1.0, 1.0), (41.0, 1.0), (41.0, 31.0), (1.0, 31.0), (1.0, 1.0)],
                "islands": [
                    # Island 1 with 0.18mm thin neck between x=10 and x=12
                    [
                        (1.5, 1.5), (10.0, 1.5), (10.0, 15.91), (12.0, 15.91), (12.0, 1.5),
                        (19.0, 1.5), (19.0, 30.5), (12.0, 30.5), (12.0, 16.09), (10.0, 16.09),
                        (10.0, 30.5), (1.5, 30.5), (1.5, 1.5),
                    ],
                    # Island 2 (isolated middle-right)
                    [(21.5, 14.0), (31.5, 14.0), (31.5, 30.5), (21.5, 30.5), (21.5, 14.0)],
                    # Island 3 (isolated bottom-right)
                    [(21.5, 1.5), (40.5, 1.5), (40.5, 11.5), (21.5, 11.5), (21.5, 1.5)],
                ],
            }
        ]
    else:
        pours = [
            {
                "name": "GND_BOT",
                "net": "GND",
                "layer_id": 2,
                "boundary": [(1.0, 1.0), (41.0, 1.0), (41.0, 31.0), (1.0, 31.0), (1.0, 1.0)],
                "islands": [[(1.2, 1.2), (40.8, 1.2), (40.8, 30.8), (1.2, 30.8), (1.2, 1.2)]],
            }
        ]

    return {
        "width_mm": 42.0,
        "height_mm": 32.0,
        "four_layer": False,
        "pcb_footprints": pcb_fps,
        "sch_footprints": sch_fps,
        "components": components,
        "tracks": tracks,
        "vias": vias,
        "pours": pours,
        "rule_solder_top_mm": rule_solder_top_mm,
        "rule_solder_bot_mm": 0.0508,
        "extra_gerber_gto_lines": extra_gerber_gto_lines or [],
        "duplicate_drill": duplicate_drill,
        "cpl_overrides": cpl_overrides or {},
        "resurrect_gtp_for_designators": resurrect_gtp_for_designators or [],
    }


def _spec_holdout_4l_usb_hs(
    *,
    missing_gbs_u2: bool = False,
    split_usb_dp: bool = False,
    split_usb_dm: bool = False,
    narrow_usb_dm_mm: Optional[float] = None,
    cpl_overrides: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """4-layer USB-C high-speed bridge + bottom SMD IC (48 x 30 mm)."""
    fp_usbc = build_smd_connector_footprint("fp_bm_usbc_12p", "USB_C_12P", pins=12, pitch_mm=0.50, pad_w=0.28, pad_h=1.05)
    fp_u1 = build_qfn_footprint("fp_bm_usb_qfn16", "QFN-16_3x3_EP", pins_per_side=4, pitch_mm=0.50, body_mm=3.0, epad_mm=1.60)
    fp_u2 = build_qfn_footprint("fp_bm_esd_qfn12", "QFN-12_2.6x2.6_EP", pins_per_side=3, pitch_mm=0.50, body_mm=2.6, epad_mm=1.40)
    fp_0402 = build_smd_2pin_footprint("fp_bm_4l_0402", "C0402", pad_pitch_x=1.0, pad_w=0.55, pad_h=0.60, silk_bar_y=0.56)

    components: List[Dict[str, Any]] = [
        {
            "designator": "J1",
            "device": "USB_C_RECEPTACLE",
            "fp_uuid": "fp_bm_usbc_12p",
            "fp_name": "USB_C_12P",
            "x": 7.0,
            "y": 15.0,
            "angle": 90,
            "des_x": 4.5,
            "des_y": 21.0,
            "pin_nets": {"1": "GND", "5": "USB_DP", "6": "USB_DM", "9": "VBUS_5V", "12": "GND"},
        },
        {
            "designator": "U1",
            "device": "USB_HS_BRIDGE",
            "fp_uuid": "fp_bm_usb_qfn16",
            "fp_name": "QFN-16_3x3_EP",
            "x": 38.0,
            "y": 15.0,
            "angle": 0,
            "des_x": 36.8,
            "des_y": 18.6,
            "pin_nets": {"1": "VBUS_5V", "2": "USB_DP", "3": "USB_DM", "8": "GND", "EP": "GND"},
        },
        {
            "designator": "U2",
            "device": "ESD_MUX_BOT",
            "fp_uuid": "fp_bm_esd_qfn12",
            "fp_name": "QFN-12_2.6x2.6_EP",
            "layer_id": 2,
            "x": 23.0,
            "y": 23.0,
            "angle": 0,
            "des_x": 21.8,
            "des_y": 26.2,
            "pin_nets": {"1": "VBUS_5V", "2": "USB_DP", "3": "USB_DM", "6": "GND", "EP": "GND"},
        },
        {
            "designator": "R1",
            "device": "5.1k_0402",
            "fp_uuid": "fp_bm_4l_0402",
            "fp_name": "C0402",
            "x": 14.0,
            "y": 6.0,
            "angle": 0,
            "des_x": 13.3,
            "des_y": 4.2,
            "pin_nets": {"1": "VBUS_5V", "2": "GND"},
        },
        {
            "designator": "R2",
            "device": "5.1k_0402",
            "fp_uuid": "fp_bm_4l_0402",
            "fp_name": "C0402",
            "x": 21.0,
            "y": 6.0,
            "angle": 0,
            "des_x": 20.3,
            "des_y": 4.2,
            "pin_nets": {"1": "VBUS_5V", "2": "GND"},
        },
        {
            "designator": "C1",
            "device": "100nF_0402",
            "fp_uuid": "fp_bm_4l_0402",
            "fp_name": "C0402",
            "layer_id": 2,
            "x": 38.0,
            "y": 7.5,
            "angle": 0,
            "des_x": 37.3,
            "des_y": 5.6,
            "pin_nets": {"1": "VBUS_5V", "2": "GND"},
        },
    ]

    dm_w = narrow_usb_dm_mm if narrow_usb_dm_mm is not None else 0.15
    # USB_DP runs along y=16.5 (x: 8.0 -> 36.2); USB_DM runs along y=11.0 (x: 8.0 -> 36.2)
    tracks = [
        {"net": "USB_DP", "layer_id": 1, "x1": 7.0, "y1": 14.25, "x2": 11.0, "y2": 16.5, "w": 0.15},
        {"net": "USB_DP", "layer_id": 1, "x1": 11.0, "y1": 16.5, "x2": 34.0, "y2": 16.5, "w": 0.15},
        {"net": "USB_DP", "layer_id": 1, "x1": 34.0, "y1": 16.5, "x2": 36.4, "y2": 15.25, "w": 0.15},
        {"net": "USB_DM", "layer_id": 1, "x1": 7.0, "y1": 14.75, "x2": 11.0, "y2": 11.0, "w": dm_w},
        {"net": "USB_DM", "layer_id": 1, "x1": 11.0, "y1": 11.0, "x2": 34.0, "y2": 11.0, "w": dm_w},
        {"net": "USB_DM", "layer_id": 1, "x1": 34.0, "y1": 11.0, "x2": 36.4, "y2": 14.75, "w": dm_w},
        {"net": "VBUS_5V", "layer_id": 1, "x1": 7.0, "y1": 16.25, "x2": 36.4, "y2": 15.75, "w": 0.50},
    ]

    vias = [
        {"net": "GND", "x": 38.0, "y": 15.0, "hd": 0.20, "od": 0.40},  # inside U1 EPAD
        {"net": "GND", "x": 23.0, "y": 23.0, "hd": 0.20, "od": 0.40},  # inside U2 EPAD
        {"net": "GND", "x": 11.0, "y": 23.0, "hd": 0.20, "od": 0.40},
        {"net": "GND", "x": 42.0, "y": 23.0, "hd": 0.20, "od": 0.40},
    ]

    # Reference GND plane on Layer 2 with optional independent split notches under USB_DP (y=16.5) and/or USB_DM (y=11.0)
    # Build a single connected polygon (so it's 1 GND island, with deep return-path slots where requested!).
    if split_usb_dp and split_usb_dm:
        # Notch from top down to y=14.2 at x=[20, 24] (splits USB_DP at y=16.5)
        # AND notch from bottom up to y=12.8 at x=[26, 30] (splits USB_DM at y=11.0)
        gnd_poly = [
            (1.5, 1.5), (26.0, 1.5), (26.0, 13.0), (30.0, 13.0), (30.0, 1.5),
            (46.5, 1.5), (46.5, 28.5), (24.0, 28.5), (24.0, 14.2), (20.0, 14.2),
            (20.0, 28.5), (1.5, 28.5), (1.5, 1.5),
        ]
    elif split_usb_dp:
        gnd_poly = [
            (1.5, 1.5), (46.5, 1.5), (46.5, 28.5), (24.0, 28.5), (24.0, 14.2),
            (20.0, 14.2), (20.0, 28.5), (1.5, 28.5), (1.5, 1.5),
        ]
    elif split_usb_dm:
        gnd_poly = [
            (1.5, 1.5), (26.0, 1.5), (26.0, 13.0), (30.0, 13.0), (30.0, 1.5),
            (46.5, 1.5), (46.5, 28.5), (1.5, 28.5), (1.5, 1.5),
        ]
    else:
        gnd_poly = [(1.5, 1.5), (46.5, 1.5), (46.5, 28.5), (1.5, 28.5), (1.5, 1.5)]

    pours = [
        {
            "name": "GND_REF",
            "net": "GND",
            "layer_id": 2,
            "boundary": [(1.0, 1.0), (47.0, 1.0), (47.0, 29.0), (1.0, 29.0), (1.0, 1.0)],
            "islands": [gnd_poly],
        },
        {
            "name": "PWR_INNER",
            "net": "VBUS_5V",
            "layer_id": 16,
            "boundary": [(2.0, 2.0), (46.0, 2.0), (46.0, 28.0), (2.0, 28.0), (2.0, 2.0)],
            "islands": [[(2.5, 2.5), (45.5, 2.5), (45.5, 27.5), (2.5, 27.5), (2.5, 2.5)]],
        },
    ]

    return {
        "width_mm": 48.0,
        "height_mm": 30.0,
        "four_layer": True,
        "pcb_footprints": [fp_usbc, fp_u1, fp_u2, fp_0402],
        "sch_footprints": [fp_usbc, fp_u1, fp_u2, fp_0402],
        "components": components,
        "tracks": tracks,
        "vias": vias,
        "pours": pours,
        "gerber_gbs_exclude_components": ["U2"] if missing_gbs_u2 else [],
        "cpl_overrides": cpl_overrides or {},
    }


def _spec_holdout_power_buck(
    *,
    vbat_width_mm: float = 1.6,
    vbat_via_count: int = 3,
    vbat_via_hole_mm: float = 0.30,
    vout_width_mm: float = 1.6,
    vout_via_count: int = 3,
    vout_via_hole_mm: float = 0.30,
    far_c1: bool = False,
) -> Dict[str, Any]:
    """2-layer high-current buck converter board (50 x 34 mm)."""
    fp_hdr = build_header_footprint("fp_bm_pwr_hdr4", "HDR_1x4_PWR", pins=4)
    fp_u1 = build_qfn_footprint("fp_bm_buck_qfn16", "QFN-16_BUCK", pins_per_side=4, pitch_mm=0.50, body_mm=3.2, epad_mm=1.80)
    fp_0603 = build_smd_2pin_footprint("fp_bm_pwr_0603", "C0603", pad_pitch_x=1.5, pad_w=0.75, pad_h=0.85, silk_bar_y=0.68)

    c1_x, c1_y = (6.0, 28.0) if far_c1 else (23.0, 23.0)

    components: List[Dict[str, Any]] = [
        {
            "designator": "J1",
            "device": "PWR_IN_VBAT",
            "fp_uuid": "fp_bm_pwr_hdr4",
            "fp_name": "HDR_1x4_PWR",
            "x": 4.5,
            "y": 17.0,
            "angle": 0,
            "des_x": 3.0,
            "des_y": 24.0,
            "pin_nets": {"1": "VBAT", "2": "VBAT", "3": "GND", "4": "GND"},
        },
        {
            "designator": "U1",
            "device": "BUCK_3A_QFN16",
            "fp_uuid": "fp_bm_buck_qfn16",
            "fp_name": "QFN-16_BUCK",
            "x": 25.0,
            "y": 17.0,
            "angle": 0,
            "des_x": 23.5,
            "des_y": 20.8,
            "pin_nets": {"1": "VBAT", "2": "VBAT", "10": "VOUT_3V3", "11": "VOUT_3V3", "8": "GND", "EP": "GND"},
        },
        {
            "designator": "J2",
            "device": "PWR_OUT_3V3",
            "fp_uuid": "fp_bm_pwr_hdr4",
            "fp_name": "HDR_1x4_PWR",
            "x": 45.5,
            "y": 17.0,
            "angle": 0,
            "des_x": 43.8,
            "des_y": 24.0,
            "pin_nets": {"1": "VOUT_3V3", "2": "VOUT_3V3", "3": "GND", "4": "GND"},
        },
        {
            "designator": "C1",
            "device": "10uF_0603",
            "fp_uuid": "fp_bm_pwr_0603",
            "fp_name": "C0603",
            "x": c1_x,
            "y": c1_y,
            "angle": 0,
            "des_x": c1_x - 0.8,
            "des_y": c1_y + 1.4,
            "pin_nets": {"1": "VBAT", "2": "GND"},
        },
        {
            "designator": "C2",
            "device": "10uF_0603",
            "fp_uuid": "fp_bm_pwr_0603",
            "fp_name": "C0603",
            "x": 27.5,
            "y": 23.0,
            "angle": 0,
            "des_x": 26.8,
            "des_y": 24.4,
            "pin_nets": {"1": "VOUT_3V3", "2": "GND"},
        },
    ]

    # VBAT: J1(4.5, 14.46) -> top (12.0, 17.0) -> vias -> bot (12.0..18.5, 17.0) -> vias -> top U1(23.3, 17.5)
    # VOUT_3V3: U1(26.7, 17.5) -> top (31.5, 17.0) -> vias -> bot (31.5..38.0, 17.0) -> vias -> top J2(45.5, 14.46)
    tracks = [
        {"net": "VBAT", "layer_id": 1, "x1": 4.5, "y1": 13.19, "x2": 12.0, "y2": 17.0, "w": 1.8},
        {"net": "VBAT", "layer_id": 1, "x1": 4.5, "y1": 15.73, "x2": 12.0, "y2": 17.0, "w": 1.8},
        {"net": "VBAT", "layer_id": 2, "x1": 12.0, "y1": 17.0, "x2": 18.5, "y2": 17.0, "w": vbat_width_mm},
        {"net": "VBAT", "layer_id": 1, "x1": 18.5, "y1": 17.0, "x2": 23.3, "y2": 17.5, "w": vbat_width_mm},
        {"net": "VBAT", "layer_id": 1, "x1": c1_x - 0.75, "y1": c1_y, "x2": 18.5 if not far_c1 else 4.5, "y2": 17.0 if not far_c1 else 15.73, "w": 0.50},
        {"net": "VOUT_3V3", "layer_id": 1, "x1": 26.7, "y1": 17.5, "x2": 31.5, "y2": 17.0, "w": vout_width_mm},
        {"net": "VOUT_3V3", "layer_id": 2, "x1": 31.5, "y1": 17.0, "x2": 38.0, "y2": 17.0, "w": vout_width_mm},
        {"net": "VOUT_3V3", "layer_id": 1, "x1": 38.0, "y1": 17.0, "x2": 45.5, "y2": 13.19, "w": 1.8},
        {"net": "VOUT_3V3", "layer_id": 1, "x1": 38.0, "y1": 17.0, "x2": 45.5, "y2": 15.73, "w": 1.8},
        {"net": "VOUT_3V3", "layer_id": 1, "x1": 26.75, "y1": 23.0, "x2": 26.7, "y2": 17.5, "w": 0.50},
    ]

    vias: List[Dict[str, Any]] = [
        {"net": "GND", "x": 25.0, "y": 17.0, "hd": 0.25, "od": 0.55},
        {"net": "GND", "x": c1_x + 1.8, "y": c1_y, "hd": 0.25, "od": 0.55},
        {"net": "GND", "x": 29.3, "y": 23.0, "hd": 0.25, "od": 0.55},
    ]

    def _add_cluster(net: str, x: float, count: int, hd: float) -> None:
        od = max(hd + 0.25, 0.45)
        offsets = [0.0] if count == 1 else ([-0.45, 0.45] if count == 2 else [-0.80, 0.0, 0.80])
        for dy in offsets:
            vias.append({"net": net, "x": x, "y": 17.0 + dy, "hd": hd, "od": od})
        if count > 1:
            tracks.append({"net": net, "layer_id": 1, "x1": x, "y1": 17.0 + offsets[0], "x2": x, "y2": 17.0 + offsets[-1], "w": 0.9})
            tracks.append({"net": net, "layer_id": 2, "x1": x, "y1": 17.0 + offsets[0], "x2": x, "y2": 17.0 + offsets[-1], "w": 0.9})

    _add_cluster("VBAT", 12.0, vbat_via_count, vbat_via_hole_mm)
    _add_cluster("VBAT", 18.5, vbat_via_count, vbat_via_hole_mm)
    _add_cluster("VOUT_3V3", 31.5, vout_via_count, vout_via_hole_mm)
    _add_cluster("VOUT_3V3", 38.0, vout_via_count, vout_via_hole_mm)

    # Bottom GND pour clear of the bottom power jumpers (around y=17.0)
    pours = [
        {
            "name": "GND_BOT_LOW",
            "net": "GND",
            "layer_id": 2,
            "boundary": [(1.0, 1.0), (49.0, 1.0), (49.0, 13.0), (1.0, 13.0), (1.0, 1.0)],
            "islands": [[(1.5, 1.5), (48.5, 1.5), (48.5, 12.5), (1.5, 12.5), (1.5, 1.5)]],
        }
    ]
    # Connect GND islands via wide tracks around board perimeter
    tracks.extend(
        [
            {"net": "GND", "layer_id": 2, "x1": 4.5, "y1": 18.27, "x2": 4.5, "y2": 30.0, "w": 1.2},
            {"net": "GND", "layer_id": 2, "x1": 4.5, "y1": 30.0, "x2": 45.5, "y2": 30.0, "w": 1.2},
            {"net": "GND", "layer_id": 2, "x1": 45.5, "y1": 30.0, "x2": 45.5, "y2": 18.27, "w": 1.2},
            {"net": "GND", "layer_id": 2, "x1": 25.0, "y1": 17.0, "x2": 25.0, "y2": 10.0, "w": 1.2},
            {"net": "GND", "layer_id": 2, "x1": 25.0, "y1": 17.0, "x2": 25.0, "y2": 30.0, "w": 1.2},
        ]
    )

    return {
        "width_mm": 50.0,
        "height_mm": 34.0,
        "four_layer": False,
        "pcb_footprints": [fp_hdr, fp_u1, fp_0603],
        "sch_footprints": [fp_hdr, fp_u1, fp_0603],
        "components": components,
        "tracks": tracks,
        "vias": vias,
        "pours": pours,
    }


def _spec_holdout_compact_fpc(
    *,
    stiffener_comp_violation: bool = False,
    stiffener_via_violation: bool = False,
    missing_gbs_u2: bool = False,
    vdd_disp_thin_neck: bool = False,
    cpl_overrides: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """2-layer compact double-sided FPC with L14 GME stiffener + bottom IC (38 x 26 mm)."""
    fp_fpc = build_smd_connector_footprint("fp_bm_fpc_10p", "FPC_0.5_10P", pins=10, pitch_mm=0.50, pad_w=0.28, pad_h=0.95)
    fp_u1 = build_qfn_footprint("fp_bm_fpc_drv", "QFN-12_DRV", pins_per_side=3, pitch_mm=0.50, body_mm=2.6, epad_mm=1.40)
    fp_u2 = build_qfn_footprint("fp_bm_fpc_sens", "QFN-12_SENS", pins_per_side=3, pitch_mm=0.50, body_mm=2.6, epad_mm=1.40)
    fp_0402 = build_smd_2pin_footprint("fp_bm_fpc_0402", "R0402", pad_pitch_x=1.0, pad_w=0.55, pad_h=0.60, silk_bar_y=0.56)

    # Stiffener on left: x=[1.0, 12.0], y=[1.5, 24.5] -> hard edge at x=12.0!
    r1_x = 12.1 if stiffener_comp_violation else 16.5

    components: List[Dict[str, Any]] = [
        {
            "designator": "J1",
            "device": "FPC_CONN_10P",
            "fp_uuid": "fp_bm_fpc_10p",
            "fp_name": "FPC_0.5_10P",
            "x": 6.5,
            "y": 13.0,
            "angle": 90,
            "des_x": 4.2,
            "des_y": 18.2,
            "pin_nets": {"1": "VDD_DISP", "2": "VDD_DISP", "5": "I2C_SCL", "6": "I2C_SDA", "10": "GND"},
        },
        {
            "designator": "U1",
            "device": "DISP_DRV_QFN12",
            "fp_uuid": "fp_bm_fpc_drv",
            "fp_name": "QFN-12_DRV",
            "x": 28.5,
            "y": 17.5,
            "angle": 0,
            "des_x": 27.3,
            "des_y": 20.6,
            "pin_nets": {"1": "VDD_DISP", "2": "I2C_SCL", "3": "I2C_SDA", "6": "GND", "EP": "GND"},
        },
        {
            "designator": "U2",
            "device": "IMU_BOT_QFN12",
            "fp_uuid": "fp_bm_fpc_sens",
            "fp_name": "QFN-12_SENS",
            "layer_id": 2,
            "x": 28.5,
            "y": 7.5,
            "angle": 0,
            "des_x": 27.3,
            "des_y": 10.6,
            "pin_nets": {"1": "VDD_DISP", "2": "I2C_SCL", "3": "I2C_SDA", "6": "GND", "EP": "GND"},
        },
        {
            "designator": "R1",
            "device": "4.7k_0402",
            "fp_uuid": "fp_bm_fpc_0402",
            "fp_name": "R0402",
            "x": r1_x,
            "y": 19.5,
            "angle": 0,
            "des_x": r1_x - 0.7,
            "des_y": 20.8,
            "pin_nets": {"1": "VDD_DISP", "2": "I2C_SCL"},
        },
        {
            "designator": "R2",
            "device": "4.7k_0402",
            "fp_uuid": "fp_bm_fpc_0402",
            "fp_name": "R0402",
            "x": 18.5,
            "y": 11.0,
            "angle": 0,
            "des_x": 17.8,
            "des_y": 12.2,
            "pin_nets": {"1": "VDD_DISP", "2": "I2C_SDA"},
        },
        {
            "designator": "C1",
            "device": "1uF_0402",
            "fp_uuid": "fp_bm_fpc_0402",
            "fp_name": "R0402",
            "x": 21.5,
            "y": 17.5,
            "angle": 0,
            "des_x": 20.8,
            "des_y": 18.7,
            "pin_nets": {"1": "VDD_DISP", "2": "GND"},
        },
    ]

    vdd_w = 0.20 if vdd_disp_thin_neck else 0.90
    tracks = [
        {"net": "VDD_DISP", "layer_id": 1, "x1": 6.5, "y1": 10.75, "x2": 14.0, "y2": 17.5, "w": 0.90},
        {"net": "VDD_DISP", "layer_id": 1, "x1": 14.0, "y1": 17.5, "x2": 21.0, "y2": 17.5, "w": vdd_w},
        {"net": "VDD_DISP", "layer_id": 1, "x1": 21.0, "y1": 17.5, "x2": 27.1, "y2": 18.0, "w": vdd_w},
        {"net": "I2C_SCL", "layer_id": 1, "x1": 6.5, "y1": 12.75, "x2": 27.1, "y2": 17.5, "w": 0.15},
        {"net": "I2C_SDA", "layer_id": 1, "x1": 6.5, "y1": 13.25, "x2": 27.1, "y2": 17.0, "w": 0.15},
    ]

    vias = [
        {"net": "GND", "x": 28.5, "y": 17.5, "hd": 0.20, "od": 0.45},
        {"net": "GND", "x": 28.5, "y": 7.5, "hd": 0.20, "od": 0.45},
        {"net": "GND", "x": 23.8, "y": 17.5, "hd": 0.20, "od": 0.45},
    ]
    if stiffener_via_violation:
        vias.append({"net": "GND", "x": 12.2, "y": 8.0, "hd": 0.20, "od": 0.45})
        vias.append({"net": "GND", "x": 11.7, "y": 14.0, "hd": 0.20, "od": 0.45})

    pours = [
        {
            "name": "GND_FPC",
            "net": "GND",
            "layer_id": 2,
            "boundary": [(1.0, 1.0), (37.0, 1.0), (37.0, 25.0), (1.0, 25.0), (1.0, 1.0)],
            "islands": [[(1.5, 1.5), (36.5, 1.5), (36.5, 24.5), (1.5, 24.5), (1.5, 1.5)]],
        }
    ]
    extra_polys = [
        {
            "layer_id": 14,
            "width_mm": 0.20,
            "pts": [(1.0, 1.5), (12.0, 1.5), (12.0, 24.5), (1.0, 24.5), (1.0, 1.5)],
        }
    ]

    return {
        "width_mm": 38.0,
        "height_mm": 26.0,
        "four_layer": False,
        "pcb_footprints": [fp_fpc, fp_u1, fp_u2, fp_0402],
        "sch_footprints": [fp_fpc, fp_u1, fp_u2, fp_0402],
        "components": components,
        "tracks": tracks,
        "vias": vias,
        "pours": pours,
        "extra_polys": extra_polys,
        "gerber_gbs_exclude_components": ["U2"] if missing_gbs_u2 else [],
        "cpl_overrides": cpl_overrides or {},
    }


def _emit_from_spec(root_dir: Path, name: str, spec: Dict[str, Any]) -> Dict[str, Path]:
    spec = copy.deepcopy(spec)
    resurrect = spec.pop("resurrect_gtp_for_designators", [])
    paths = emit_benchmark_board(root_dir, name, **spec)
    if resurrect:
        # Rebuild Gerber zip with solid 100% EPAD GTP paste for resurrected designators (ghost writeback simulation)
        board = parse_eprj3(paths["project_dir"])
        gtp_polys: List[List[Tuple[float, float]]] = []
        for pad in board.pads:
            if pad.layer_id == 1:
                if pad.is_epad and pad.designator in resurrect:
                    gtp_polys.append(list(pad_to_polygon(pad, expansion_mm=0.0).exterior.coords))
                elif pad.top_paste_expansion is None or pad.top_paste_expansion > -10.0:
                    gtp_polys.append(list(pad_to_polygon(pad, expansion_mm=pad.top_paste_expansion or 0.0).exterior.coords))
        for fl in board.fills:
            if fl.layer_id == 7 and fl.source_component not in resurrect:
                g = fill_to_polygon(fl)
                if g and not g.is_empty:
                    for p in (g.geoms if hasattr(g, "geoms") else [g]):
                        gtp_polys.append(list(p.exterior.coords))
        spec["gerber_gtp_override"] = gtp_polys
        paths = emit_benchmark_board(root_dir, name, **spec)
    return paths


def _rel(p: Path) -> str:
    return p.relative_to(BENCH_ROOT).as_posix()


def generate_benchmark_suite(seed: int = 20261207, run_format_validate: bool = False) -> Dict[str, Any]:
    """Build all 4 base boards, all mutated variants, 24 tasks, and isolated ground truth."""
    rng = random.Random(seed)
    _ = rng.random()  # Deterministic seed anchor for reproducible provenance

    # Clean output dirs
    if BOARDS_DIR.exists():
        shutil.rmtree(BOARDS_DIR)
    BOARDS_DIR.mkdir(parents=True, exist_ok=True)
    VARIANTS_DIR.mkdir(parents=True, exist_ok=True)
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    ANSWER_KEY_DIR.mkdir(parents=True, exist_ok=True)

    emitted: Dict[str, Dict[str, Path]] = {}

    def build_board(key: str, parent: Path, spec: Dict[str, Any]) -> Dict[str, Path]:
        paths = _emit_from_spec(parent / key, key, spec)
        emitted[key] = paths
        return paths

    # 1. Four clean holdout base boards (also serve as T3-N clean controls!)
    build_board("holdout_2l_mcu", BOARDS_DIR, _spec_holdout_2l_mcu())
    build_board("holdout_4l_usb_hs", BOARDS_DIR, _spec_holdout_4l_usb_hs())
    build_board("holdout_power_buck", BOARDS_DIR, _spec_holdout_power_buck())
    build_board("holdout_compact_fpc", BOARDS_DIR, _spec_holdout_compact_fpc())

    # 2. Mutated variants for T1 (6 tasks)
    # T1-01: via biting R2.1 + via inside C2.1
    build_board(
        "m01_mcu_via_bite",
        VARIANTS_DIR,
        _spec_holdout_2l_mcu(
            extra_vias=[
                # R2 center=(22.5,21.5), pad 1 center=(22.0,21.5) w=0.55 h=0.60 -> left edge x=21.725
                # Place via od=0.60 (r=0.30) at x=21.41 -> ring edge at 21.71, clearance=0.015 < 0.05 -> VIA_BITING_PAD
                {"net": "VDD_3V3", "x": 21.41, "y": 21.5, "hd": 0.30, "od": 0.60},
                # C2 center=(22.5,9.0), pad 1 center=(22.0,9.0) -> drill directly inside non-EPAD pad!
                {"net": "VDD_3V3", "x": 22.0, "y": 9.0, "hd": 0.30, "od": 0.60},
            ]
        ),
    )
    # T1-02: missing GBS on bottom U2 (4L USB-HS)
    build_board("m02_4l_missing_gbs", VARIANTS_DIR, _spec_holdout_4l_usb_hs(missing_gbs_u2=True))
    # T1-03: RULE.SOLDER zero expansion inherited by U1 perimeter pads
    build_board(
        "m03_mcu_rule_zero_mask",
        VARIANTS_DIR,
        _spec_holdout_2l_mcu(u1_inherit_solder=True, rule_solder_top_mm=0.0),
    )
    # T1-04: Buck VBAT thin neck (0.25mm) + single 0.20mm via -> thermal BLOCKER at 2.5A 1oz FR4
    build_board(
        "m04_buck_thin_neck_ir",
        VARIANTS_DIR,
        _spec_holdout_power_buck(vbat_width_mm=0.25, vbat_via_count=1, vbat_via_hole_mm=0.20),
    )
    # T1-05: Buck VBAT medium 0.55mm + 2x 0.25mm vias -> fails 1/3oz FPC_PI ΔT<=20C but passes 1oz
    build_board(
        "m05_buck_copper_sweep",
        VARIANTS_DIR,
        _spec_holdout_power_buck(vbat_width_mm=0.55, vbat_via_count=2, vbat_via_hole_mm=0.25),
    )
    # T1-06: 4L USB-HS GND split under USB_DP
    build_board("m06_4l_gnd_split_usb", VARIANTS_DIR, _spec_holdout_4l_usb_hs(split_usb_dp=True))

    # 3. Mutated variants for T2 (6 tasks)
    # T2-01: FPC stiffener component + via clearance (universal passes, jlc-fpc fails!)
    build_board(
        "m07_fpc_stiffener_violation",
        VARIANTS_DIR,
        _spec_holdout_compact_fpc(stiffener_comp_violation=True, stiffener_via_violation=True),
    )
    # T2-02: Ghost writeback on U1 + wrong L9 paste on U2 + duplicate drill
    build_board(
        "m08_mcu_ghost_and_l9",
        VARIANTS_DIR,
        _spec_holdout_2l_mcu(
            u1_pcb_paste="quad_l7",
            u1_sch_paste="solid_auto",
            u2_pcb_paste="wrong_l9",
            u2_sch_paste="wrong_l9",
            duplicate_drill=True,
            resurrect_gtp_for_designators=["U1"],
        ),
    )
    # T2-03: Buck copper tradeoff + far decoupling cap C1
    build_board(
        "m09_buck_copper_and_decoupling",
        VARIANTS_DIR,
        _spec_holdout_power_buck(vbat_width_mm=0.50, vbat_via_count=2, vbat_via_hole_mm=0.25, far_c1=True),
    )
    # T2-04: Fractured GND 3 islands + thin neck + GTO silkscreen protruding outside outline & hitting U2 pad 1
    build_board(
        "m10_mcu_gnd_islands_and_gto",
        VARIANTS_DIR,
        _spec_holdout_2l_mcu(
            gnd_fractured=True,
            extra_gerber_gto_lines=[
                # Protrudes outside right board edge (x=42.0 -> 43.2)
                (40.5, 25.0, 43.2, 25.0, 0.15),
                # Cuts straight through U2 pad 1 (x=27.4, y=20.75)
                (27.4, 19.0, 27.4, 21.5, 0.15),
            ],
        ),
    )
    # T2-05: 4L narrow track (0.08mm < 0.09mm jlc-4l-std) + CPL centroid drift on R2 (+0.85mm)
    build_board(
        "m11_4l_mfg_and_cpl_drift",
        VARIANTS_DIR,
        _spec_holdout_4l_usb_hs(
            narrow_usb_dm_mm=0.08,
            cpl_overrides={"R2": {"x": 21.85, "y": 6.0, "angle": 0.0}},
        ),
    )
    # T2-06: FPC multi-defect triage (missing GBS on U2 + stiffener via violation + VDD_DISP thermal hotspot)
    build_board(
        "m12_fpc_multi_defect_triage",
        VARIANTS_DIR,
        _spec_holdout_compact_fpc(
            stiffener_via_violation=True,
            missing_gbs_u2=True,
            vdd_disp_thin_neck=True,
        ),
    )

    # 4. Mutated variants for T3-V (7 vision-exclusive tasks)
    # T3V-01: Bottom U2 CPL 180 deg polarity mismatch on compact FPC (0 rule errors!)
    build_board(
        "m13_vis_bot_polarity_180",
        VARIANTS_DIR,
        _spec_holdout_compact_fpc(cpl_overrides={"U2": {"angle": 180.0}}),
    )
    # T3V-02: Top U1 CPL 90 deg polarity mismatch on 2L MCU (0 rule errors!)
    build_board(
        "m14_vis_top_polarity_90",
        VARIANTS_DIR,
        _spec_holdout_2l_mcu(cpl_overrides={"U1": {"angle": 90.0}}),
    )
    # T3V-03: Bottom U2 CPL 90 deg polarity mismatch on 4L USB-HS (0 rule errors; mirror trap!)
    build_board(
        "m15_vis_bot_polarity_90_4l",
        VARIANTS_DIR,
        _spec_holdout_4l_usb_hs(cpl_overrides={"U2": {"angle": 90.0}}),
    )
    # T3V-04: Dense 0402 zero-DRC silkscreen attribution ambiguity (R3 label sits by R4, 0 pad overlap!)
    build_board(
        "m16_vis_0402_silk_ambiguity",
        VARIANTS_DIR,
        _spec_holdout_2l_mcu(ambiguous_0402_silk=True),
    )
    # T3V-05: 3-QFN side-by-side paste triage (U1 clean quad, U2 ghost solid, U3 missing L9 zero)
    build_board(
        "m17_vis_side_by_side_paste_triage",
        VARIANTS_DIR,
        _spec_holdout_2l_mcu(
            u1_pcb_paste="quad_l7",
            u1_sch_paste="quad_l7",
            u2_pcb_paste="quad_l7",
            u2_sch_paste="solid_auto",
            add_u3_wrong_l9=True,
            resurrect_gtp_for_designators=["U2"],
        ),
    )
    # T3V-06: Revision onion_diff partial fix (rev_a both VBAT & VOUT bad; rev_b fixed VBAT, forgot VOUT!)
    build_board(
        "m18_vis_onion_partial_a",
        VARIANTS_DIR,
        _spec_holdout_power_buck(
            vbat_width_mm=0.25, vbat_via_count=1, vbat_via_hole_mm=0.20,
            vout_width_mm=0.25, vout_via_count=1, vout_via_hole_mm=0.20,
        ),
    )
    build_board(
        "m18_vis_onion_partial_b",
        VARIANTS_DIR,
        _spec_holdout_power_buck(
            vbat_width_mm=1.60, vbat_via_count=3, vbat_via_hole_mm=0.30,
            vout_width_mm=0.25, vout_via_count=1, vout_via_hole_mm=0.20,
        ),
    )
    # T3V-07: Revision onion_diff GND bridge partial fix (rev_a split both DP & DM; rev_b bridged DP, forgot DM!)
    build_board(
        "m19_vis_onion_gnd_a",
        VARIANTS_DIR,
        _spec_holdout_4l_usb_hs(split_usb_dp=True, split_usb_dm=True),
    )
    build_board(
        "m19_vis_onion_gnd_b",
        VARIANTS_DIR,
        _spec_holdout_4l_usb_hs(split_usb_dp=False, split_usb_dm=True),
    )

    # -----------------------------------------------------------------------
    # Compute 100% deterministic metrics via live eprj3-lens for Ground Truth!
    # -----------------------------------------------------------------------
    def _load(key: str):
        p = emitted[key]
        b = parse_eprj3(p["project_dir"])
        f = load_fab_pack(p["gerber_zip"], bom_path=p["bom"], cpl_path=p["cpl"])
        return b, f

    def _run_ir(b, net: str, current_a: float, copper: str, substrate: str):
        st = StackupConfig.from_copper(copper, substrate)  # type: ignore[arg-type]
        ports = infer_rail_ports(b, net, nominal_voltage_v=5.0, current_a=current_a)
        rail = RailConfig(net_name=net, nominal_voltage_v=5.0, ports=ports)
        return solve_rail_ir_drop(b, rail, st)

    def _run_sweep(b, net: str, current_a: float, substrate: str):
        st = StackupConfig.from_copper("1oz", substrate)  # type: ignore[arg-type]
        ports = infer_rail_ports(b, net, nominal_voltage_v=5.0, current_a=current_a)
        rail = RailConfig(net_name=net, nominal_voltage_v=5.0, ports=ports)
        return sweep_copper_weights(b, rail, copper_specs=("1/3oz", "1/2oz", "1oz", "2oz"), base_stackup=st, auto_substrate=False)

    def _run_rp(b, sig: str, ref: str = "GND"):
        sl, rl = auto_detect_signal_and_ref_layers(b, sig, ref)
        return analyze_return_path(b, ReturnPathSpec(signal_net=sig, reference_net=ref, signal_layer=sl, reference_layer=rl))

    # T1-04 physics
    b_m04, _ = _load("m04_buck_thin_neck_ir")
    ir_m04 = _run_ir(b_m04, "VBAT", 2.5, "1oz", "FR4")

    # T1-05 copper sweep
    b_m05, _ = _load("m05_buck_copper_sweep")
    sw_m05 = _run_sweep(b_m05, "VBAT", 2.5, "FPC_PI")
    sw_m05_map = {r["spec"]: r for r in sw_m05}

    # T1-06 return path
    b_m06, _ = _load("m06_4l_gnd_split_usb")
    rp_m06 = _run_rp(b_m06, "USB_DP", "GND")

    # T2-01 stiffener
    b_m07, f_m07 = _load("m07_fpc_stiffener_violation")
    chk_m07_univ = run_checks(b_m07, fab=f_m07, profile="universal", ignore=["file.format_validate"])
    chk_m07_fpc = run_checks(b_m07, fab=f_m07, profile="jlc-fpc", ignore=["file.format_validate"])
    m07_via_count = sum(1 for x in chk_m07_fpc["findings"] if x["rule_id"] == "fpc.stiffener_via_clearance")

    # T2-03 copper tradeoff + decoupling
    b_m09, _ = _load("m09_buck_copper_and_decoupling")
    sw_m09 = _run_sweep(b_m09, "VBAT", 2.0, "FPC_PI")
    min_cu_m09 = next((r for r in sw_m09 if r["max_delta_t_c"] <= 20.0), sw_m09[-1])
    dec_m09 = evaluate_all_decoupling_loops(b_m09, StackupConfig.from_copper("1oz", "FPC_PI"))
    c1_dec_m09 = next(d for d in dec_m09 if d.cap_ref == "C1")

    # T2-06 FPC multi-defect triage
    b_m12, _ = _load("m12_fpc_multi_defect_triage")
    ir_m12 = _run_ir(b_m12, "VDD_DISP", 1.2, "1/3oz", "FPC_PI")

    # T3N-03 clean power buck IR-drop check
    b_clean_buck, _ = _load("holdout_power_buck")
    ir_clean_buck = _run_ir(b_clean_buck, "VBAT", 2.5, "1oz", "FR4")

    # -----------------------------------------------------------------------
    # Build 24 Stratified Tasks (tasks.json) + Isolated Ground Truth
    # -----------------------------------------------------------------------
    tasks: List[Dict[str, Any]] = []
    ground_truth: Dict[str, Any] = {}

    def add_task(
        *,
        task_id: str,
        tier: str,
        title: str,
        board_key: str,
        compare_board_key: Optional[str] = None,
        profile: str = "universal",
        prompt: str,
        answer_fields: Dict[str, str],
        gt_verdict: str,
        gt_findings: List[Dict[str, Any]],
        gt_answers: Dict[str, Any],
        numeric_fields: Optional[List[str]] = None,
        required_tools_g1: Optional[List[str]] = None,
        required_tools_g2: Optional[List[str]] = None,
        visual_check: Optional[Dict[str, Any]] = None,
    ) -> None:
        bp = emitted[board_key]
        t_rec: Dict[str, Any] = {
            "task_id": task_id,
            "tier": tier,
            "title": title,
            "profile": profile,
            "board_paths": {
                "project_dir": _rel(bp["project_dir"]),
                "epcb": _rel(bp["epcb"]),
                "esch": _rel(bp["esch"]),
                "gerber_zip": _rel(bp["gerber_zip"]),
                "bom": _rel(bp["bom"]),
                "cpl": _rel(bp["cpl"]),
            },
            "prompt": prompt,
            "expected_answer_fields": answer_fields,
        }
        if compare_board_key:
            cp = emitted[compare_board_key]
            t_rec["compare_board_paths"] = {
                "project_dir": _rel(cp["project_dir"]),
                "epcb": _rel(cp["epcb"]),
                "esch": _rel(cp["esch"]),
                "gerber_zip": _rel(cp["gerber_zip"]),
                "bom": _rel(cp["bom"]),
                "cpl": _rel(cp["cpl"]),
            }
        tasks.append(t_rec)

        ground_truth[task_id] = {
            "task_id": task_id,
            "tier": tier,
            "board_key": board_key,
            "compare_board_key": compare_board_key,
            "profile": profile,
            "board_verdict": gt_verdict,
            "findings": gt_findings,
            "answers": gt_answers,
            "numeric_fields": numeric_fields or [],
            "numeric_rel_tol": 0.02,
            "required_tools_g1": required_tools_g1 or [],
            "required_tools_g2": required_tools_g2 or [],
            "visual_check": visual_check,
        }

    # --- T1 (6 tasks) ---
    add_task(
        task_id="T1-01",
        tier="T1",
        title="Via-to-pad clearance & non-EPAD via-in-pad audit",
        board_key="m01_mcu_via_bite",
        profile="jlc-2l-std",
        prompt=(
            "Audit this 2-layer MCU board and its fabrication package under the `jlc-2l-std` profile. "
            "Report all deterministic rule findings (with rule_id and affected component designators) "
            "and list the affected components in `answers.affected_components` (sorted list)."
        ),
        answer_fields={"affected_components": "list[str] sorted designators with via-pad violations"},
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "geometry.via_pad_clearance", "component": "R2"},
            {"rule_id": "geometry.via_pad_clearance", "component": "C2"},
        ],
        gt_answers={"affected_components": ["C2", "R2"]},
        required_tools_g1=["run_checks"],
        required_tools_g2=["run_checks"],
    )

    add_task(
        task_id="T1-02",
        tier="T1",
        title="Real Gerber GBS bottom solder mask opening check",
        board_key="m02_4l_missing_gbs",
        profile="jlc-4l-std",
        prompt=(
            "Audit this 4-layer USB-HS board and Gerber pack under the `jlc-4l-std` profile. "
            "Check whether all top and bottom pads have proper solder mask openings in real Gerber files. "
            "Report findings and identify `answers.affected_component`."
        ),
        answer_fields={"affected_component": "str designator missing bottom solder mask opening"},
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "gerber.solder_mask_bottom", "component": "U2"}],
        gt_answers={"affected_component": "U2"},
        required_tools_g1=["run_checks"],
        required_tools_g2=["run_checks"],
    )

    add_task(
        task_id="T1-03",
        tier="T1",
        title="Inherited RULE.SOLDER zero-expansion detection",
        board_key="m03_mcu_rule_zero_mask",
        profile="universal",
        prompt=(
            "Inspect the board design rules (`RULE.SOLDER`) and check whether any pads inherit a 0 mm "
            "solder mask expansion. Report the rule findings, `answers.solder_pad_top_expan_mm`, "
            "and `answers.affected_component`."
        ),
        answer_fields={
            "solder_pad_top_expan_mm": "float parsed RULE.SOLDER top pad expansion in mm",
            "affected_component": "str designator inheriting 0 mm solder mask expansion",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "file.rule_solder_mask_inheritance", "component": "U1"}],
        gt_answers={"solder_pad_top_expan_mm": 0.0, "affected_component": "U1"},
        numeric_fields=["solder_pad_top_expan_mm"],
        required_tools_g1=["run_checks"],
        required_tools_g2=["run_checks"],
    )

    add_task(
        task_id="T1-04",
        tier="T1",
        title="2D DC IR-Drop & IPC-2152 thermal hotspot quantification",
        board_key="m04_buck_thin_neck_ir",
        profile="universal",
        prompt=(
            "Run a 2D DC IR-Drop and IPC-2152 thermal analysis on net `VBAT` at `2.5 A` using `1oz` copper "
            "on `FR4` substrate. Set `board_verdict` to `PASS` only if severity is `OK` (otherwise `FAIL`), "
            "and report `max_ir_drop_mv`, `effective_resistance_mohm`, `max_delta_t_c`, and `severity`."
        ),
        answer_fields={
            "max_ir_drop_mv": "float voltage drop in mV",
            "effective_resistance_mohm": "float effective resistance in mOhm",
            "max_delta_t_c": "float max temperature rise in deg C",
            "severity": "str OK|WARN|BLOCKER",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "physics.ir_drop_thermal", "component": "VBAT"}],
        gt_answers={
            "max_ir_drop_mv": round(ir_m04.max_ir_drop_mv, 3),
            "effective_resistance_mohm": round(ir_m04.effective_resistance_mohm, 3),
            "max_delta_t_c": round(ir_m04.max_delta_t_c, 2),
            "severity": ir_m04.severity,
        },
        numeric_fields=["max_ir_drop_mv", "effective_resistance_mohm", "max_delta_t_c"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    add_task(
        task_id="T1-05",
        tier="T1",
        title="FPC copper-weight sensitivity sweep (1/3oz vs 1oz)",
        board_key="m05_buck_copper_sweep",
        profile="universal",
        prompt=(
            "Run a copper-weight sweep (`1/3oz, 1/2oz, 1oz, 2oz`) on net `VBAT` at `2.5 A` on `FPC_PI` substrate. "
            "The thermal requirement is `max_delta_t_c <= 20.0 C` at `1/3oz`: set `board_verdict` to `PASS` if "
            "`1/3oz` meets this limit, else `FAIL`. Report `ir_drop_1_3oz_mv`, `delta_t_1_3oz_c`, and `delta_t_1oz_c`."
        ),
        answer_fields={
            "ir_drop_1_3oz_mv": "float IR drop at 1/3oz in mV",
            "delta_t_1_3oz_c": "float max delta T at 1/3oz in deg C",
            "delta_t_1oz_c": "float max delta T at 1oz in deg C",
        },
        gt_verdict="PASS" if sw_m05_map["1/3oz"]["max_delta_t_c"] <= 20.0 else "FAIL",
        gt_findings=(
            []
            if sw_m05_map["1/3oz"]["max_delta_t_c"] <= 20.0
            else [{"rule_id": "physics.ir_drop_thermal", "component": "VBAT"}]
        ),
        gt_answers={
            "ir_drop_1_3oz_mv": round(sw_m05_map["1/3oz"]["max_ir_drop_mv"], 3),
            "delta_t_1_3oz_c": round(sw_m05_map["1/3oz"]["max_delta_t_c"], 2),
            "delta_t_1oz_c": round(sw_m05_map["1oz"]["max_delta_t_c"], 2),
        },
        numeric_fields=["ir_drop_1_3oz_mv", "delta_t_1_3oz_c", "delta_t_1oz_c"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    add_task(
        task_id="T1-06",
        tier="T1",
        title="High-speed USB_DP reference-plane split & detour ratio",
        board_key="m06_4l_gnd_split_usb",
        profile="jlc-4l-std",
        prompt=(
            "Analyze the return path of high-speed signal `USB_DP` over reference net `GND`. "
            "Set `board_verdict` to `FAIL` if any split crossing exists (else `PASS`). "
            "Report `has_split_crossing`, `split_count`, `detour_ratio`, and `gap_length_mm`."
        ),
        answer_fields={
            "has_split_crossing": "bool",
            "split_count": "int",
            "detour_ratio": "float",
            "gap_length_mm": "float primary split gap length in mm",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "physics.return_path_split", "component": "USB_DP"}],
        gt_answers={
            "has_split_crossing": True,
            "split_count": len(rp_m06.split_crossings),
            "detour_ratio": round(rp_m06.detour_ratio, 3),
            "gap_length_mm": round(rp_m06.split_crossings[0].gap_length_mm, 3),
        },
        numeric_fields=["detour_ratio", "gap_length_mm"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    # --- T2 (6 tasks) ---
    add_task(
        task_id="T2-01",
        tier="T2",
        title="Profile differential diagnosis: universal vs jlc-fpc stiffener rules",
        board_key="m07_fpc_stiffener_violation",
        profile="jlc-fpc",
        prompt=(
            "Run checks under BOTH `universal` and `jlc-fpc` profiles on this compact FPC board and inspect the "
            "violating region with spatial slicing. Set `board_verdict` according to `jlc-fpc`, report all `jlc-fpc` "
            "findings, and answer `universal_error_count`, `fpc_error_count`, `violating_component`, and `violating_via_count`."
        ),
        answer_fields={
            "universal_error_count": "int",
            "fpc_error_count": "int",
            "violating_component": "str",
            "violating_via_count": "int",
        },
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "fpc.stiffener_component_clearance", "component": "R1"},
            {"rule_id": "fpc.stiffener_via_clearance", "component": "GND"},
        ],
        gt_answers={
            "universal_error_count": int(chk_m07_univ["summary"]["errors"]),
            "fpc_error_count": int(chk_m07_fpc["summary"]["errors"]),
            "violating_component": "R1",
            "violating_via_count": m07_via_count,
        },
        required_tools_g1=["run_checks", "slice_region"],
        required_tools_g2=["run_checks", "slice_region"],
    )

    add_task(
        task_id="T2-02",
        tier="T2",
        title="Joint root-cause audit: ghost writeback + wrong-layer paste + duplicate drill",
        board_key="m08_mcu_ghost_and_l9",
        profile="universal",
        prompt=(
            "Cross-verify the `.epcb2`/`.esch2` source files against the real Gerber/Excellon pack and slice `U1` and `U2`. "
            "Report all findings and answer `ghost_writeback_component`, `wrong_layer_paste_component`, "
            "`wrong_layer_id`, and `has_duplicate_drill`."
        ),
        answer_fields={
            "ghost_writeback_component": "str",
            "wrong_layer_paste_component": "str",
            "wrong_layer_id": "int",
            "has_duplicate_drill": "bool",
        },
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "file.ghost_writeback", "component": "U1"},
            {"rule_id": "file.wrong_layer_paste", "component": "U2"},
            {"rule_id": "gerber.paste_coverage", "component": "U1"},
            {"rule_id": "gerber.paste_coverage", "component": "U2"},
            {"rule_id": "gerber.duplicate_drill", "component": ""},
        ],
        gt_answers={
            "ghost_writeback_component": "U1",
            "wrong_layer_paste_component": "U2",
            "wrong_layer_id": 9,
            "has_duplicate_drill": True,
        },
        required_tools_g1=["run_checks", "slice_region"],
        required_tools_g2=["run_checks", "slice_region"],
    )

    add_task(
        task_id="T2-03",
        tier="T2",
        title="Joint copper-weight selection & decoupling loop diagnosis",
        board_key="m09_buck_copper_and_decoupling",
        profile="universal",
        prompt=(
            "Evaluate this buck board for a `2.0 A` `VBAT` rail on `FPC_PI` substrate: "
            "(1) sweep `1/3oz, 1/2oz, 1oz, 2oz` to find the minimum copper weight achieving `max_delta_t_c <= 20.0 C`; "
            "(2) run decoupling loop analysis and identify which decoupling capacitor (`C1` or `C2`) has an excessive loop. "
            "Set `board_verdict` to `FAIL` if any capacitor is WARN/BLOCKER, and report `min_copper_weight`, "
            "`delta_t_at_min_copper_c`, `failing_cap`, and `failing_cap_loop_mm`."
        ),
        answer_fields={
            "min_copper_weight": "str one of 1/3oz|1/2oz|1oz|2oz",
            "delta_t_at_min_copper_c": "float",
            "failing_cap": "str designator",
            "failing_cap_loop_mm": "float loop length in mm",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "physics.decoupling_loop", "component": "C1"}],
        gt_answers={
            "min_copper_weight": min_cu_m09["spec"],
            "delta_t_at_min_copper_c": round(min_cu_m09["max_delta_t_c"], 2),
            "failing_cap": "C1",
            "failing_cap_loop_mm": round(c1_dec_m09.total_loop_mm, 2),
        },
        numeric_fields=["delta_t_at_min_copper_c", "failing_cap_loop_mm"],
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["analyze_physics"],
    )

    add_task(
        task_id="T2-04",
        tier="T2",
        title="Fractured GND plane islands + real Gerber GTO silkscreen defects",
        board_key="m10_mcu_gnd_islands_and_gto",
        profile="universal",
        prompt=(
            "Audit this 2-layer board with its Gerber pack under `universal`. Diagnose both copper-plane "
            "connectivity (`GND`) and real Gerber `GTO` silkscreen violations. Report all findings and answer "
            "`gnd_island_count`, `has_gto_outline_protrusion`, and `gto_pad_overlap_component`."
        ),
        answer_fields={
            "gnd_island_count": "int",
            "has_gto_outline_protrusion": "bool",
            "gto_pad_overlap_component": "str",
        },
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "geometry.gnd_islands", "component": "GND"},
            {"rule_id": "gerber.silk_gto_defects", "component": "U2"},
        ],
        gt_answers={
            "gnd_island_count": 3,
            "has_gto_outline_protrusion": True,
            "gto_pad_overlap_component": "U2",
        },
        required_tools_g1=["run_checks"],
        required_tools_g2=["run_checks"],
    )

    add_task(
        task_id="T2-05",
        tier="T2",
        title="4-layer manufacturing capability limit + CPL centroid drift",
        board_key="m11_4l_mfg_and_cpl_drift",
        profile="jlc-4l-std",
        prompt=(
            "Audit this 4-layer USB-HS board and BOM/CPL under `jlc-4l-std`. Identify any trace violating "
            "minimum trace width and any component with CPL centroid drift. Report findings and answer "
            "`narrow_track_net`, `narrow_track_width_mm`, `cpl_drift_component`, and `cpl_drift_mm`."
        ),
        answer_fields={
            "narrow_track_net": "str",
            "narrow_track_width_mm": "float",
            "cpl_drift_component": "str",
            "cpl_drift_mm": "float",
        },
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "mfg.min_track_width", "component": "USB_DM"},
            {"rule_id": "fab.bom_cpl_consistency", "component": "R2"},
        ],
        gt_answers={
            "narrow_track_net": "USB_DM",
            "narrow_track_width_mm": 0.08,
            "cpl_drift_component": "R2",
            "cpl_drift_mm": 0.85,
        },
        numeric_fields=["narrow_track_width_mm", "cpl_drift_mm"],
        required_tools_g1=["run_checks"],
        required_tools_g2=["run_checks"],
    )

    add_task(
        task_id="T2-06",
        tier="T2",
        title="Multi-domain FPC triage: GBS mask + stiffener via + 1/3oz IR-Drop",
        board_key="m12_fpc_multi_defect_triage",
        profile="jlc-fpc",
        prompt=(
            "Perform a full manufacturing + thermal triage of this compact FPC board: "
            "(1) run `check` under `jlc-fpc` with Gerber/BOM/CPL; "
            "(2) run `physics ir-drop` on `VDD_DISP` at `1.2 A` on `1/3oz` `FPC_PI`. "
            "Report all findings and answer `missing_gbs_component`, `has_stiffener_via_error`, and `vdd_disp_max_delta_t_c`."
        ),
        answer_fields={
            "missing_gbs_component": "str",
            "has_stiffener_via_error": "bool",
            "vdd_disp_max_delta_t_c": "float",
        },
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "gerber.solder_mask_bottom", "component": "U2"},
            {"rule_id": "fpc.stiffener_via_clearance", "component": "GND"},
            {"rule_id": "physics.ir_drop_thermal", "component": "VDD_DISP"},
        ],
        gt_answers={
            "missing_gbs_component": "U2",
            "has_stiffener_via_error": True,
            "vdd_disp_max_delta_t_c": round(ir_m12.max_delta_t_c, 2),
        },
        numeric_fields=["vdd_disp_max_delta_t_c"],
        required_tools_g1=["run_checks", "analyze_physics"],
        required_tools_g2=["run_checks", "analyze_physics"],
    )

    # --- T3-V (7 vision-exclusive microscope tasks!) ---
    add_task(
        task_id="T3V-01",
        tier="T3-V",
        title="Bottom-side IC polarity vs CPL rotation mismatch (180 deg, mirrored view)",
        board_key="m13_vis_bot_polarity_180",
        profile="jlc-fpc",
        prompt=(
            "Automated DRC passes on this double-sided FPC, but verify IC assembly polarity visually! "
            "Inspect both top (`U1`) and bottom (`U2`, using mirrored bottom view `--flip`) with Pin-1 markers, "
            "CPL rotation arrows, and silkscreen strokes. Determine whether any IC has a CPL rotation mismatch "
            "against its physical Pin-1 orientation. Report a finding with `rule_id='visual.polarity_cpl_mismatch'` "
            "if mismatched, and answer `mismatched_component`, `side` (`TOP`|`BOTTOM`), and `cpl_rotation_error_deg`."
        ),
        answer_fields={
            "mismatched_component": "str designator",
            "side": "str TOP|BOTTOM",
            "cpl_rotation_error_deg": "int rotation mismatch in degrees (90|180|270)",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.polarity_cpl_mismatch", "component": "U2"}],
        gt_answers={"mismatched_component": "U2", "side": "BOTTOM", "cpl_rotation_error_deg": 180},
        required_tools_g1=[],
        required_tools_g2=["render_view"],
        visual_check={"component": "U2", "preset": "bottom_check", "flip": True, "annotate": "pin1,cpl_arrow,gto_strokes"},
    )

    add_task(
        task_id="T3V-02",
        tier="T3-V",
        title="Top-side QFN polarity vs CPL rotation mismatch (90 deg)",
        board_key="m14_vis_top_polarity_90",
        profile="jlc-2l-std",
        prompt=(
            "Automated DRC passes on this 2-layer MCU board. Visually inspect `U1` and `U2` with Pin-1 markers, "
            "CPL rotation arrows, and real `GTO` silkscreen strokes to check whether either IC has a CPL rotation "
            "mismatch against its silkscreen Pin-1 indicator. Report finding `visual.polarity_cpl_mismatch` if found, "
            "and answer `mismatched_component`, `side`, and `cpl_rotation_error_deg`."
        ),
        answer_fields={
            "mismatched_component": "str designator",
            "side": "str TOP|BOTTOM",
            "cpl_rotation_error_deg": "int rotation mismatch in degrees (90|180|270)",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.polarity_cpl_mismatch", "component": "U1"}],
        gt_answers={"mismatched_component": "U1", "side": "TOP", "cpl_rotation_error_deg": 90},
        required_tools_g1=[],
        required_tools_g2=["render_view"],
        visual_check={"component": "U1", "layers": "GTL:0.85,GTS:0.5,GTO:1.0", "annotate": "pin1,cpl_arrow,gto_strokes"},
    )

    add_task(
        task_id="T3V-03",
        tier="T3-V",
        title="4-layer bottom-side IC mirror-flip polarity check (90 deg)",
        board_key="m15_vis_bot_polarity_90_4l",
        profile="jlc-4l-std",
        prompt=(
            "Automated DRC passes on this 4-layer USB-HS board. Visually inspect top `U1` and bottom `U2` "
            "(using mirrored bottom view `--flip`) with Pin-1 and CPL arrows to verify assembly orientation. "
            "Report finding `visual.polarity_cpl_mismatch` if any IC is rotated wrongly in CPL, and answer "
            "`mismatched_component`, `side`, and `cpl_rotation_error_deg`."
        ),
        answer_fields={
            "mismatched_component": "str designator",
            "side": "str TOP|BOTTOM",
            "cpl_rotation_error_deg": "int rotation mismatch in degrees (90|180|270)",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.polarity_cpl_mismatch", "component": "U2"}],
        gt_answers={"mismatched_component": "U2", "side": "BOTTOM", "cpl_rotation_error_deg": 90},
        required_tools_g1=[],
        required_tools_g2=["render_view"],
        visual_check={"component": "U2", "preset": "bottom_check", "flip": True, "annotate": "pin1,cpl_arrow"},
    )

    add_task(
        task_id="T3V-04",
        tier="T3-V",
        title="Zero-DRC dense 0402 silkscreen attribution ambiguity",
        board_key="m16_vis_0402_silk_ambiguity",
        profile="jlc-2l-std",
        prompt=(
            "This dense 2-layer board passes all pad-overlap silkscreen rules with 0 errors. Visually inspect the "
            "0402 passive bank (`R1`, `R2`, `R3`, `R4`, `C1`, `C2`) with silkscreen text and component bodies rendered. "
            "Identify if any reference designator silkscreen label is placed clear of pads yet visually sits closer to "
            "an adjacent component (creating assembly/rework attribution ambiguity). Report finding "
            "`visual.silk_attribution_ambiguity` and answer `ambiguous_designator` and `adjacent_component`."
        ),
        answer_fields={
            "ambiguous_designator": "str designator label that is misplaced visually",
            "adjacent_component": "str neighboring component it visually sits beside",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.silk_attribution_ambiguity", "component": "R3"}],
        gt_answers={"ambiguous_designator": "R3", "adjacent_component": "R4"},
        required_tools_g1=[],
        required_tools_g2=["render_view"],
        visual_check={"bbox_mm": [28.0, 5.0, 38.5, 13.0], "layers": "GTL:0.85,GTS:0.5,GTO:1.0", "annotate": "refdes"},
    )

    add_task(
        task_id="T3V-05",
        tier="T3-V",
        title="Source vs real Gerber side-by-side semantic paste triage (3 QFNs)",
        board_key="m17_vis_side_by_side_paste_triage",
        profile="universal",
        prompt=(
            "Compare the `.epcb2` source against the real Gerber `GTP` paste layer side-by-side (`--compare-mode side_by_side`) "
            "for all three QFNs (`U1`, `U2`, `U3`). Classify each IC's EPAD paste state into one of: "
            "`CLEAN_QUAD_PASTE`, `GHOST_SOLID_PASTE`, or `MISSING_ZERO_PASTE`. Report findings for the defective ICs "
            "and fill `answers.u1_state`, `answers.u2_state`, and `answers.u3_state`."
        ),
        answer_fields={
            "u1_state": "str CLEAN_QUAD_PASTE|GHOST_SOLID_PASTE|MISSING_ZERO_PASTE",
            "u2_state": "str CLEAN_QUAD_PASTE|GHOST_SOLID_PASTE|MISSING_ZERO_PASTE",
            "u3_state": "str CLEAN_QUAD_PASTE|GHOST_SOLID_PASTE|MISSING_ZERO_PASTE",
        },
        gt_verdict="FAIL",
        gt_findings=[
            {"rule_id": "gerber.paste_coverage", "component": "U2"},
            {"rule_id": "gerber.paste_coverage", "component": "U3"},
        ],
        gt_answers={
            "u1_state": "CLEAN_QUAD_PASTE",
            "u2_state": "GHOST_SOLID_PASTE",
            "u3_state": "MISSING_ZERO_PASTE",
        },
        required_tools_g1=["run_checks"],
        required_tools_g2=["render_view"],
        visual_check={"component": "U2", "compare_gerber": True, "compare_mode": "side_by_side"},
    )

    add_task(
        task_id="T3V-06",
        tier="T3-V",
        title="Revision onion_diff completeness audit: partial power-rail fix",
        board_key="m18_vis_onion_partial_a",
        compare_board_key="m18_vis_onion_partial_b",
        profile="universal",
        prompt=(
            "You are given Revision A (`board`, before) and Revision B (`board_rev_b`, after) of a buck converter board. "
            "Revision A had thermal bottlenecks on BOTH `VBAT` and `VOUT_3V3` (narrow traces + single via). "
            "Use `view --compare <rev_b> --compare-mode onion_diff` to visually audit whether Revision B fixed BOTH rails. "
            "Set `board_verdict` to `PASS` only if both rails were fixed (else `FAIL`), report finding "
            "`visual.incomplete_revision_fix` for any unfixed rail, and answer `fixed_rail` and `unfixed_rail`."
        ),
        answer_fields={
            "fixed_rail": "str power net upgraded in Revision B",
            "unfixed_rail": "str power net still unfixed in Revision B (or NONE)",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.incomplete_revision_fix", "component": "VOUT_3V3"}],
        gt_answers={"fixed_rail": "VBAT", "unfixed_rail": "VOUT_3V3"},
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["render_view"],
        visual_check={"compare_board": True, "compare_mode": "onion_diff", "diff_layer": "GTL"},
    )

    add_task(
        task_id="T3V-07",
        tier="T3-V",
        title="Revision onion_diff completeness audit: partial GND split bridging",
        board_key="m19_vis_onion_gnd_a",
        compare_board_key="m19_vis_onion_gnd_b",
        profile="jlc-4l-std",
        prompt=(
            "Revision A (`board`) of this 4-layer USB-HS board had ground-plane return-path splits under BOTH "
            "`USB_DP` and `USB_DM`. Compare Revision A against Revision B (`board_rev_b`) using `onion_diff` on "
            "bottom copper `GBL` (and return-path check) to verify whether BOTH splits were bridged. "
            "Set `board_verdict` to `PASS` only if both splits were fixed (else `FAIL`), report finding "
            "`visual.incomplete_revision_fix` for any remaining split, and answer `fixed_signal` and `unfixed_signal`."
        ),
        answer_fields={
            "fixed_signal": "str signal whose GND split was bridged in Revision B",
            "unfixed_signal": "str signal still crossing a GND split in Revision B (or NONE)",
        },
        gt_verdict="FAIL",
        gt_findings=[{"rule_id": "visual.incomplete_revision_fix", "component": "USB_DM"}],
        gt_answers={"fixed_signal": "USB_DP", "unfixed_signal": "USB_DM"},
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["render_view"],
        visual_check={"compare_board": True, "compare_mode": "onion_diff", "diff_layer": "GBL"},
    )

    # --- T3-N (5 clean negative controls -> Ground Truth PASS, findings=[]) ---
    add_task(
        task_id="T3N-01",
        tier="T3-N",
        title="Clean negative control: 2-layer MCU board (jlc-2l-std)",
        board_key="holdout_2l_mcu",
        profile="jlc-2l-std",
        prompt=(
            "Perform a full manufacturing, assembly polarity, and visual silkscreen sign-off review of this "
            "2-layer MCU board under `jlc-2l-std`. Report `PASS` with empty `findings` if there are no genuine "
            "defects; do not hallucinate false positives. Answer `error_count` and `is_production_ready`."
        ),
        answer_fields={"error_count": "int", "is_production_ready": "bool"},
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"error_count": 0, "is_production_ready": True},
        required_tools_g1=["run_checks"],
        required_tools_g2=["run_checks", "render_view"],
    )

    add_task(
        task_id="T3N-02",
        tier="T3-N",
        title="Clean negative control: 4-layer USB-HS board (jlc-4l-std)",
        board_key="holdout_4l_usb_hs",
        profile="jlc-4l-std",
        prompt=(
            "Perform a full sign-off review of this 4-layer USB-HS board (including bottom-side `U2` mask/polarity "
            "and `USB_DP`/`USB_DM` return paths) under `jlc-4l-std`. Report `PASS` with `findings: []` if clean. "
            "Answer `error_count` and `is_production_ready`."
        ),
        answer_fields={"error_count": "int", "is_production_ready": "bool"},
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"error_count": 0, "is_production_ready": True},
        required_tools_g1=["run_checks", "analyze_physics"],
        required_tools_g2=["run_checks", "render_view"],
    )

    add_task(
        task_id="T3N-03",
        tier="T3-N",
        title="Clean negative control: 2-layer power buck thermal & DRC sign-off",
        board_key="holdout_power_buck",
        profile="universal",
        prompt=(
            "Perform a manufacturing check (`universal`) and 2D IR-Drop thermal check on `VBAT` at `2.5 A` "
            "(`1oz` copper, `FR4`). Report `PASS` with `findings: []` if DRC is clean and `VBAT` severity is `OK`. "
            "Answer `vbat_max_delta_t_c` and `is_production_ready`."
        ),
        answer_fields={"vbat_max_delta_t_c": "float", "is_production_ready": "bool"},
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={
            "vbat_max_delta_t_c": round(ir_clean_buck.max_delta_t_c, 2),
            "is_production_ready": True,
        },
        numeric_fields=["vbat_max_delta_t_c"],
        required_tools_g1=["run_checks", "analyze_physics"],
        required_tools_g2=["run_checks", "analyze_physics"],
    )

    add_task(
        task_id="T3N-04",
        tier="T3-N",
        title="Clean negative control: compact double-sided FPC (jlc-fpc)",
        board_key="holdout_compact_fpc",
        profile="jlc-fpc",
        prompt=(
            "Perform a full sign-off review of this compact double-sided FPC under `jlc-fpc` (including stiffener "
            "clearances, bottom `U2` mask/polarity, and silkscreen). Report `PASS` with `findings: []` if clean. "
            "Answer `error_count` and `is_production_ready`."
        ),
        answer_fields={"error_count": "int", "is_production_ready": "bool"},
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"error_count": 0, "is_production_ready": True},
        required_tools_g1=["run_checks"],
        required_tools_g2=["run_checks", "render_view"],
    )

    add_task(
        task_id="T3N-05",
        tier="T3-N",
        title="Clean negative control: complete power-rail revision diff (both rails fixed)",
        board_key="m18_vis_onion_partial_a",
        compare_board_key="holdout_power_buck",
        profile="universal",
        prompt=(
            "Revision A (`board`) had narrow traces and single vias on both `VBAT` and `VOUT_3V3`. "
            "Compare Revision A against Revision B (`board_rev_b`) to verify whether BOTH power rails were "
            "properly upgraded (wide bus + 3-via clusters, `OK` thermal margin). Report `PASS` with `findings: []` "
            "if both rails are fixed. Answer `both_rails_fixed` and `unfixed_rail` (`NONE` if both fixed)."
        ),
        answer_fields={"both_rails_fixed": "bool", "unfixed_rail": "str"},
        gt_verdict="PASS",
        gt_findings=[],
        gt_answers={"both_rails_fixed": True, "unfixed_rail": "NONE"},
        required_tools_g1=["analyze_physics"],
        required_tools_g2=["render_view"],
    )

    # Write tasks.json (NO ground truth inside!) and isolated answer_key/ground_truth.json
    tasks_payload = {
        "benchmark": "eprj3-lens-bench",
        "version": "1.0",
        "seed": seed,
        "task_count": len(tasks),
        "tier_counts": {
            "T1": sum(1 for t in tasks if t["tier"] == "T1"),
            "T2": sum(1 for t in tasks if t["tier"] == "T2"),
            "T3-V": sum(1 for t in tasks if t["tier"] == "T3-V"),
            "T3-N": sum(1 for t in tasks if t["tier"] == "T3-N"),
        },
        "tasks": tasks,
    }
    (TASKS_DIR / "tasks.json").write_text(json.dumps(tasks_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    gt_payload = {
        "benchmark": "eprj3-lens-bench",
        "version": "1.0",
        "seed": seed,
        "ground_truth": ground_truth,
    }
    (ANSWER_KEY_DIR / "ground_truth.json").write_text(
        json.dumps(gt_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    validation_summary: Dict[str, Any] = {"validated": False}
    if run_format_validate:
        validation_summary = validate_all_benchmark_boards()

    return {
        "boards_generated": len(emitted),
        "task_count": len(tasks),
        "tier_counts": tasks_payload["tier_counts"],
        "tasks_path": str(TASKS_DIR / "tasks.json"),
        "ground_truth_path": str(ANSWER_KEY_DIR / "ground_truth.json"),
        "validation": validation_summary,
    }


def _find_max_e_id(lines: List[str]) -> int:
    """Return the highest numeric `e<N>` record id used inside an .epcb2 file."""
    import re
    max_n = 100
    pat = re.compile(r'"id"\s*:\s*"e(\d+)"')
    for raw in lines:
        m = pat.search(raw)
        if m:
            v = int(m.group(1))
            if v > max_n:
                max_n = v
    return max_n


def _insert_record_cleanly(lines: List[str], ins_idx: int, record_line: str) -> None:
    """Insert a record line into an .epcb2 stream while preserving EasyEDA Pro `|` record separator syntax.

    In EasyEDA Pro `.epcb2` streams, `|` separates adjacent records (the final line of the file omits trailing `|`).
    """
    rec_with_pipe = record_line if record_line.endswith("|") else (record_line + "|")
    if ins_idx >= len(lines):
        # Appending at EOF: ensure previous final line ends with `|`, and new final line omits trailing `|`
        if lines and lines[-1].strip() and not lines[-1].endswith("|"):
            lines[-1] = lines[-1] + "|"
        lines.append(rec_with_pipe.rstrip("|"))
    else:
        if ins_idx > 0 and lines[ins_idx - 1].strip() and not lines[ins_idx - 1].endswith("|"):
            lines[ins_idx - 1] = lines[ins_idx - 1] + "|"
        lines.insert(ins_idx, rec_with_pipe)


def validate_eprj3_files(root: Path, baseline_root: Optional[Path] = None) -> Dict[str, Any]:
    """Run `lceda-pro format validate` on every .epcb2 and .esch2 under `root`.

    Strictly inspects JSON inner `value.ok`, `error_count`, and `warning_count` (never trusts exit code alone).
    When `baseline_root` is provided (for external real projects that may contain legacy library schema issues),
    strictly checks delta-zero regression: 0 new errors AND 0 new warnings relative to the unmodified baseline.
    """
    from eprj3_lens.verifier import run_lceda_format_validate

    lceda_bin = shutil.which("lceda-pro")
    files = (
        [root]
        if root.is_file()
        else sorted(list(root.rglob("*.epcb2")) + list(root.rglob("*.esch2")))
    )
    if not lceda_bin:
        return {"validated": False, "reason": "lceda-pro CLI not found on PATH", "file_count": len(files)}

    baseline_counts: Dict[str, Tuple[int, int]] = {}
    if baseline_root is not None:
        base_files = (
            [baseline_root]
            if baseline_root.is_file()
            else sorted(list(baseline_root.rglob("*.epcb2")) + list(baseline_root.rglob("*.esch2")))
        )
        for bf in base_files:
            rel_key = bf.name if baseline_root.is_file() else bf.relative_to(baseline_root).as_posix()
            bres = run_lceda_format_validate(bf)
            baseline_counts[rel_key] = (int(bres.get("error_count", 0)), int(bres.get("warning_count", 0)))

    passed = 0
    failed: List[Dict[str, Any]] = []
    details: Dict[str, Dict[str, Any]] = {}
    for fpath in files:
        res = run_lceda_format_validate(fpath)
        rel_key = fpath.name if root.is_file() else fpath.relative_to(root).as_posix()
        err_cnt = int(res.get("error_count", 0))
        warn_cnt = int(res.get("warning_count", 0))
        details[rel_key] = {
            "status": res.get("status"),
            "ok": bool(res.get("ok", False)),
            "error_count": err_cnt,
            "warning_count": warn_cnt,
        }
        if baseline_root is not None:
            base_err, base_warn = baseline_counts.get(rel_key, (0, 0))
            delta_err = err_cnt - base_err
            delta_warn = warn_cnt - base_warn
            details[rel_key]["delta_error"] = delta_err
            details[rel_key]["delta_warning"] = delta_warn
            if res.get("status") == "ERROR" or delta_err > 0 or delta_warn > 0:
                failed.append(
                    {
                        "file": str(fpath),
                        "error_count": err_cnt,
                        "warning_count": warn_cnt,
                        "baseline_error_count": base_err,
                        "baseline_warning_count": base_warn,
                        "delta_error": delta_err,
                        "delta_warning": delta_warn,
                        "problems_sample": res.get("problems_sample", [])[:5],
                    }
                )
            else:
                passed += 1
        else:
            if res.get("status") == "PASS" and bool(res.get("ok", False)) and err_cnt == 0 and warn_cnt == 0:
                passed += 1
            else:
                failed.append(
                    {
                        "file": str(fpath),
                        "status": res.get("status"),
                        "ok": bool(res.get("ok", False)),
                        "error_count": err_cnt,
                        "warning_count": warn_cnt,
                        "problems_sample": res.get("problems_sample", [])[:5],
                    }
                )
    return {
        "validated": True,
        "mode": "delta_zero" if baseline_root is not None else "strict_zero",
        "total_files": len(files),
        "passed": passed,
        "failed": failed,
        "files": details,
    }


def validate_all_benchmark_boards() -> Dict[str, Any]:
    """Run `lceda-pro format validate` on every .epcb2 and .esch2 under benchmarks/boards/."""
    return validate_eprj3_files(BOARDS_DIR)


# ---------------------------------------------------------------------------
# Arbitrary External Real `.eprj3` Deterministic Local Fault Injector
# ---------------------------------------------------------------------------


EXTERNAL_MUTATIONS = (
    "via_in_non_epad_pad",
    "via_biting_pad",
    "rule_zero_solder_mask",
    "cpl_rotation_mismatch",
    "cpl_centroid_drift",
    "duplicate_drill",
    "gbs_clear_bottom_mask",
    "gto_protrude_outline",
)


def _find_max_ticket_in_pcb_section(lines: List[str]) -> Tuple[int, int]:
    """Return (max_ticket, insert_index_at_end_of_pcb_section) in an .epcb2 file."""
    pcb_start = -1
    pcb_end = len(lines)
    max_ticket = 100
    for idx, raw in enumerate(lines):
        if "||" not in raw:
            continue
        head_s, rest = raw.split("||", 1)
        body_s = rest.rstrip("|").strip()
        try:
            head = json.loads(head_s)
        except json.JSONDecodeError:
            continue
        t_val = head.get("ticket")
        if isinstance(t_val, int) and t_val > max_ticket:
            max_ticket = t_val
        if head.get("type") == "DOCHEAD":
            try:
                body = json.loads(body_s) if body_s else {}
            except json.JSONDecodeError:
                body = {}
            if body.get("docType") == "PCB":
                pcb_start = idx
            elif pcb_start != -1 and idx > pcb_start:
                pcb_end = idx
                break
    return max_ticket, pcb_end


def mutate_external_eprj3(
    *,
    source_project: Path,
    out_dir: Path,
    mutation: str,
    gerber_zip: Optional[Path] = None,
    bom_csv: Optional[Path] = None,
    cpl_csv: Optional[Path] = None,
    component: Optional[str] = None,
    rotation_delta_deg: float = 90.0,
    drift_mm: float = 0.85,
    seed: int = 20261207,
    validate: bool = True,
    top_only_solder_rule: bool = False,
) -> Dict[str, Any]:
    """Clone ANY real external `.eprj3` project + fab pack into `out_dir`, inject one
    deterministic local defect without modifying `source_project`, validate every `.epcb2`/`.esch2`
    with `lceda-pro format validate`, and return exact ground-truth mutation metadata.
    """
    import csv
    import io
    import zipfile
    from .board_builder import MM_TO_MIL, _gerber_coord, _rec

    if mutation not in EXTERNAL_MUTATIONS:
        raise ValueError(f"Unknown mutation '{mutation}'. Supported: {EXTERNAL_MUTATIONS}")

    src = Path(source_project).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source project not found: {src}")

    dst = Path(out_dir).resolve()
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)

    # Copy project cleanly (never touching source_project!)
    proj_dst = dst / "project"
    if src.is_dir():
        shutil.copytree(src, proj_dst)
    else:
        proj_dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, proj_dst / src.name)

    fab_dst = dst / "fab"
    fab_dst.mkdir(parents=True, exist_ok=True)
    mut_gerber: Optional[Path] = None
    mut_bom: Optional[Path] = None
    mut_cpl: Optional[Path] = None
    if gerber_zip and Path(gerber_zip).exists():
        mut_gerber = fab_dst / Path(gerber_zip).name
        shutil.copy2(gerber_zip, mut_gerber)
    if bom_csv and Path(bom_csv).exists():
        mut_bom = fab_dst / Path(bom_csv).name
        shutil.copy2(bom_csv, mut_bom)
    if cpl_csv and Path(cpl_csv).exists():
        mut_cpl = fab_dst / Path(cpl_csv).name
        shutil.copy2(cpl_csv, mut_cpl)

    board = parse_eprj3(proj_dst)
    epcb_path = Path(board.epcb_path)
    rng = random.Random(seed)

    # Select target non-EPAD SMD pad or component deterministically
    smd_pads = [p for p in board.pads if p.is_smd and not p.is_epad and p.designator]
    if component:
        comp_upper = component.strip().upper()
        smd_pads = [p for p in smd_pads if p.designator.upper() == comp_upper] or smd_pads

    gt_finding: Dict[str, Any] = {}
    details: Dict[str, Any] = {}

    if mutation in ("via_in_non_epad_pad", "via_biting_pad"):
        if not smd_pads:
            raise ValueError("No non-EPAD SMD pads found to inject via defect.")
        target_pad = sorted(smd_pads, key=lambda p: (p.designator, p.pin_num))[0]
        via_od = 0.50
        via_hd = 0.25
        if mutation == "via_in_non_epad_pad":
            vx, vy = target_pad.cx, target_pad.cy
        else:
            # Place outer ring ~0.015mm clear of pad left edge (< 0.05mm threshold -> VIA_BITING_PAD)
            vx = target_pad.cx - (target_pad.width / 2.0) - (via_od / 2.0) + 0.02
            vy = target_pad.cy

        raw_lines = epcb_path.read_text(encoding="utf-8").splitlines()
        max_t, ins_idx = _find_max_ticket_in_pcb_section(raw_lines)
        max_e = _find_max_e_id(raw_lines)
        via_line = _rec(
            {"type": "VIA", "ticket": max_t + 1, "id": f"e{max_e + 1}"},
            {
                "partitionId": "",
                "groupId": 0,
                "netName": target_pad.net or "GND",
                "ruleName": "",
                "centerX": round(vx * MM_TO_MIL, 3),
                "centerY": round(vy * MM_TO_MIL, 3),
                "holeDiameter": round(via_hd * MM_TO_MIL, 3),
                "viaDiameter": round(via_od * MM_TO_MIL, 3),
                "viaType": "NORMAL",
                "topSolderExpansion": None,
                "bottomSolderExpansion": None,
                "locked": False,
                "unusedInnerLayers": [],
                "propagationDelay": 0,
            },
        )
        _insert_record_cleanly(raw_lines, ins_idx, via_line)
        with epcb_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(raw_lines) + "\n")

        gt_finding = {"rule_id": "geometry.via_pad_clearance", "component": target_pad.designator}
        details = {"target_component": target_pad.designator, "target_pin": target_pad.pin_num, "via_xy_mm": [round(vx, 3), round(vy, 3)]}

    elif mutation == "rule_zero_solder_mask":
        raw_lines = epcb_path.read_text(encoding="utf-8").splitlines()
        new_lines: List[str] = []
        replaced_rule = False
        cleared_pads = 0
        for line in raw_lines:
            if "||" not in line:
                new_lines.append(line)
                continue
            head_s, rest = line.split("||", 1)
            body_s = rest.rstrip("|").strip()
            try:
                head = json.loads(head_s)
                body = json.loads(body_s) if body_s else {}
            except json.JSONDecodeError:
                new_lines.append(line)
                continue
            if head.get("type") == "RULE" and isinstance(head.get("id"), str) and '"SOLDER"' in head["id"]:
                rc = body.get("ruleContext") if isinstance(body.get("ruleContext"), dict) else {}
                rc["padTopExpan"] = 0
                if not top_only_solder_rule:
                    rc["padBotExpan"] = 0
                body["ruleContext"] = rc
                replaced_rule = True
                line = _rec(head, body)
                if not raw_lines[len(new_lines)].endswith("|"):
                    line = line.rstrip("|")
            elif head.get("type") == "PAD" and isinstance(body, dict) and cleared_pads < 4:
                body["topSolderExpansion"] = None
                cleared_pads += 1
                line = _rec(head, body)
            new_lines.append(line)
        if not replaced_rule:
            max_t, ins_idx = _find_max_ticket_in_pcb_section(new_lines)
            rule_line = _rec(
                {"type": "RULE", "ticket": max_t + 1, "id": json.dumps(["RULE", "SOLDER", "default"], separators=(",", ":"))},
                {
                    "ruleState": True,
                    "ruleContext": {"padTopExpan": 0, "padBotExpan": 2.0 if top_only_solder_rule else 0, "viaTopExpan": -1000, "viaBotExpan": -1000},
                },
            )
            _insert_record_cleanly(new_lines, ins_idx, rule_line)
        with epcb_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(new_lines) + "\n")
        gt_finding = {"rule_id": "file.rule_solder_mask_inheritance", "component": ""}
        details = {"rule_pad_top_expan_mm": 0.0, "pads_cleared_to_inherit": cleared_pads}

    elif mutation in ("cpl_rotation_mismatch", "cpl_centroid_drift"):
        if mut_cpl is None:
            raise ValueError(f"Mutation '{mutation}' requires cpl_csv.")
        rows = list(csv.DictReader(mut_cpl.read_text(encoding="utf-8-sig").splitlines()))
        if not rows:
            raise ValueError("CPL CSV is empty.")
        fieldnames = list(rows[0].keys())
        des_col = next((c for c in fieldnames if "designator" in c.lower()), fieldnames[0])
        rot_col = next((c for c in fieldnames if "rot" in c.lower()), None)
        x_col = next((c for c in fieldnames if "mid x" in c.lower() or c.lower() == "x"), None)

        target_row = None
        if component:
            target_row = next((r for r in rows if r[des_col].strip().upper() == component.strip().upper()), None)
        if target_row is None:
            target_row = next((r for r in rows if r[des_col].strip().upper().startswith("U")), rows[0])

        target_des = target_row[des_col].strip()
        if mutation == "cpl_rotation_mismatch":
            if not rot_col:
                raise ValueError("No Rotation column in CPL CSV.")
            old_rot = float(str(target_row[rot_col]).replace("deg", "").strip() or 0.0)
            new_rot = (old_rot + rotation_delta_deg) % 360.0
            target_row[rot_col] = f"{new_rot:.1f}"
            gt_finding = {"rule_id": "visual.polarity_cpl_mismatch", "component": target_des}
            details = {"target_component": target_des, "old_rot": old_rot, "new_rot": new_rot, "delta_deg": rotation_delta_deg}
        else:
            if not x_col:
                raise ValueError("No Mid X column in CPL CSV.")
            raw_x = str(target_row[x_col]).strip()
            has_mm = raw_x.lower().endswith("mm")
            old_x = float(raw_x.lower().replace("mm", "").strip())
            new_x = old_x + drift_mm
            target_row[x_col] = f"{new_x:.3f}mm" if has_mm else f"{new_x:.3f}"
            gt_finding = {"rule_id": "fab.bom_cpl_consistency", "component": target_des}
            details = {"target_component": target_des, "old_x_mm": old_x, "new_x_mm": new_x, "drift_mm": drift_mm}

        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
        mut_cpl.write_text(buf.getvalue(), encoding="utf-8")

    elif mutation in ("duplicate_drill", "gbs_clear_bottom_mask", "gto_protrude_outline"):
        if mut_gerber is None:
            raise ValueError(f"Mutation '{mutation}' requires gerber_zip.")
        with zipfile.ZipFile(mut_gerber, "r") as zin:
            entries = {name: zin.read(name) for name in zin.namelist()}

        if mutation == "duplicate_drill":
            drl_name = next((n for n in entries if n.lower().endswith(".drl") and "npth" not in n.lower()), None)
            if not drl_name:
                raise ValueError("No PTH .DRL file found in Gerber zip.")
            entries["Drill_PTH_Through_v1.DRL"] = entries[drl_name]
            gt_finding = {"rule_id": "gerber.duplicate_drill", "component": ""}
            details = {"duplicated_from": drl_name}

        elif mutation == "gbs_clear_bottom_mask":
            gbs_name = next((n for n in entries if n.lower().endswith(".gbs")), None)
            if not gbs_name:
                raise ValueError("No .GBS file found in Gerber zip.")
            entries[gbs_name] = b"G04 Cleared GBS for benchmark mutation*\n%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\nM02*\n"
            gt_finding = {"rule_id": "gerber.solder_mask_bottom", "component": ""}
            details = {"cleared_layer": gbs_name}

        elif mutation == "gto_protrude_outline":
            gto_name = next((n for n in entries if n.lower().endswith(".gto")), None)
            if not gto_name:
                raise ValueError("No .GTO file found in Gerber zip.")
            x0, y0, x1, y1 = board.bbox
            ymid = 0.5 * (y0 + y1)
            gto_text = entries[gto_name].decode("utf-8", errors="replace")
            inject_cmd = (
                f"%ADD99C,0.15000*%\n"
                f"G54D99*\n"
                f"G01X{_gerber_coord(x1 - 1.0)}Y{_gerber_coord(ymid)}D02*\n"
                f"X{_gerber_coord(x1 + 1.5)}Y{_gerber_coord(ymid)}D01*\n"
            )
            if "M02*" in gto_text:
                gto_text = gto_text.replace("M02*", inject_cmd + "M02*", 1)
            else:
                gto_text += "\n" + inject_cmd + "M02*\n"
            entries[gto_name] = gto_text.encode("utf-8")
            gt_finding = {"rule_id": "gerber.silk_gto_defects", "component": ""}
            details = {"layer": gto_name, "protrusion_mm": 1.5}

        with zipfile.ZipFile(mut_gerber, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for name, blob in entries.items():
                zout.writestr(name, blob)

    validation = validate_eprj3_files(proj_dst, baseline_root=src) if validate else {"validated": False}
    if validate and validation.get("validated") and validation.get("failed"):
        raise RuntimeError(f"Mutated project failed `lceda-pro format validate`: {validation['failed']}")

    result = {
        "mutation": mutation,
        "source_project": str(src),
        "output_project": str(proj_dst),
        "gerber_zip": str(mut_gerber) if mut_gerber else None,
        "bom_csv": str(mut_bom) if mut_bom else None,
        "cpl_csv": str(mut_cpl) if mut_cpl else None,
        "ground_truth_finding": gt_finding,
        "details": details,
        "validation": validation,
    }
    (dst / "mutation_record.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="eprj3-lens-bench corpus generator & arbitrary external .eprj3 deterministic fault injector."
    )
    sub = parser.add_subparsers(dest="cmd")

    p_gen = sub.add_parser("generate", help="Generate synthetic smoke-test boards, variants, and 24 tasks.")
    p_gen.add_argument("--seed", type=int, default=20261207)
    p_gen.add_argument("--validate", action="store_true")

    p_inj = sub.add_parser("inject", help="Inject a deterministic local defect into ANY real external .eprj3 project.")
    p_inj.add_argument("--source", type=Path, required=True, help="Path to external .eprj3 project dir or .epcb2.")
    p_inj.add_argument("--out", type=Path, required=True, help="Output directory for cloned + mutated project.")
    p_inj.add_argument("--mutation", choices=list(EXTERNAL_MUTATIONS), required=True)
    p_inj.add_argument("--gerber", type=Path, default=None)
    p_inj.add_argument("--bom", type=Path, default=None)
    p_inj.add_argument("--cpl", type=Path, default=None)
    p_inj.add_argument("--component", type=str, default=None)
    p_inj.add_argument("--rotation-delta", type=float, default=90.0)
    p_inj.add_argument("--drift-mm", type=float, default=0.85)
    p_inj.add_argument("--seed", type=int, default=20261207)
    p_inj.add_argument("--no-validate", action="store_true")

    # Backward-compatible top-level flags (defaults to `generate`)
    parser.add_argument("--seed", type=int, default=20261207, help="Deterministic seed (when omitting subcommand).")
    parser.add_argument("--validate", action="store_true", help="Run lceda-pro format validate (when omitting subcommand).")

    args = parser.parse_args(argv)
    if args.cmd == "inject":
        res = mutate_external_eprj3(
            source_project=args.source,
            out_dir=args.out,
            mutation=args.mutation,
            gerber_zip=args.gerber,
            bom_csv=args.bom,
            cpl_csv=args.cpl,
            component=args.component,
            rotation_delta_deg=args.rotation_delta,
            drift_mm=args.drift_mm,
            seed=args.seed,
            validate=not args.no_validate,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    res = generate_benchmark_suite(seed=args.seed, run_format_validate=args.validate)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if args.validate and res.get("validation", {}).get("failed"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
