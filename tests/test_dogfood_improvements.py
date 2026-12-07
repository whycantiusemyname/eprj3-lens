"""Synthetic unit & integration tests for the 6 general-purpose dogfooding improvements:
  1. CLI argparse `%` escaping in `--help`
  2. `physics sweep-copper` substrate/thickness locking & monotonic IR-drop
  3. `physics decoupling` nearest-IC ownership vs `--all-pairs`
  4. `physics ir-drop` auto-sink inference deprioritizing high-ohm resistors
  5. `fab.bom_cpl_consistency` (`Add into BOM=no` / `DNP`) & `gerber.paste_coverage` small-pad excess paste
  6. `geometry.silk_designator_ownership` deterministic silkscreen ambiguity rule
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from eprj3_lens.cli import build_parser, main as cli_main
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.models import (
    BoardModel,
    BomEntry,
    Component,
    FabPack,
    FillPolygon,
    Pad,
    PourRegion,
    TextItem,
    Track,
    Via,
)
from eprj3_lens.parsers import parse_eprj3, parse_gerber_text
from eprj3_lens.physics import (
    RailConfig,
    StackupConfig,
    auto_discover_decoupling_specs,
    evaluate_all_decoupling_loops,
    infer_rail_ports,
    sweep_copper_weights,
)
from eprj3_lens.physics.ir_solver import _parse_resistance_ohm, _sink_tier
from eprj3_lens.rules import DEFAULT_REGISTRY, run_checks


def _write_minimal_epcb2(path: Path, extra_records: list[tuple[dict, dict]]) -> Path:
    """Write a minimal synthetic `.epcb2` record-stream file for parser/CLI tests."""
    lines = [
        json.dumps({"type": "DOCHEAD", "id": "doc_pcb"})
        + "||"
        + json.dumps({"docType": "PCB", "uuid": "pcb_uuid_001"})
        + "|",
        json.dumps({"type": "META", "id": "meta_pcb"})
        + "||"
        + json.dumps({"title": "SyntheticBoard"})
        + "|",
        json.dumps({"type": "CANVAS", "id": "canvas_1"})
        + "||"
        + json.dumps({"originX": 0, "originY": 0})
        + "|",
    ]
    for head, body in extra_records:
        lines.append(json.dumps(head) + "||" + json.dumps(body) + "|")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


# ---------------------------------------------------------------------------
# 1. CLI argparse `%` format-escape fix
# ---------------------------------------------------------------------------


def test_cli_help_no_argparse_percent_leak():
    parser = build_parser()
    top_help = parser.format_help()
    assert "100% read-only" in top_help
    assert "option_strings" not in top_help
    assert "100%%" not in top_help

    for cmd in ("--help", "physics --help", "physics sweep-copper --help", "physics decoupling --help"):
        proc = subprocess.run(
            [sys.executable, "-m", "eprj3_lens", *cmd.split()],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr
        assert "option_strings" not in proc.stdout
        assert "100%%" not in proc.stdout
    # Explicit check on top-level help text
    proc_top = subprocess.run(
        [sys.executable, "-m", "eprj3_lens", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert "100% read-only 2D quasi-static" in proc_top.stdout


# ---------------------------------------------------------------------------
# 2. `physics sweep-copper` substrate/thickness locking & monotonic IR-drop
# ---------------------------------------------------------------------------


def _make_via_dominated_board() -> BoardModel:
    """Create a 2-layer board where TOP plane feeds BOT plane through a single narrow via.

    When board thickness jumps from 0.15 mm (FPC_PI) to 1.6 mm (FR4) between 1/2oz and 1oz,
    the 10.7x via barrel resistance jump would otherwise exceed the sheet resistance drop!
    """
    p_src = Pad(
        pad_id="p_src", component_id="c_j1", designator="J1", pin_num="1", net="VBUS",
        layer_id=1, cx=2.0, cy=5.0, shape="RECT", width=2.0, height=2.0, angle=0.0,
    )
    p_snk = Pad(
        pad_id="p_snk", component_id="c_u1", designator="U1", pin_num="1", net="VBUS",
        layer_id=2, cx=12.0, cy=5.0, shape="RECT", width=2.0, height=2.0, angle=0.0,
    )
    top_plane = PourRegion(
        pour_id="pour_top", name="VBUS_TOP", layer_id=1, net="VBUS",
        boundary=[(0.5, 1.0), (8.0, 1.0), (8.0, 9.0), (0.5, 9.0), (0.5, 1.0)],
        filled_polygons=[[[(0.5, 1.0), (8.0, 1.0), (8.0, 9.0), (0.5, 9.0), (0.5, 1.0)]]],
    )
    bot_plane = PourRegion(
        pour_id="pour_bot", name="VBUS_BOT", layer_id=2, net="VBUS",
        boundary=[(6.0, 1.0), (13.5, 1.0), (13.5, 9.0), (6.0, 9.0), (6.0, 1.0)],
        filled_polygons=[[[(6.0, 1.0), (13.5, 1.0), (13.5, 9.0), (6.0, 9.0), (6.0, 1.0)]]],
    )
    via_bridge = Via(via_id="v_bridge", net="VBUS", cx=7.0, cy=5.0, outer_diameter=0.45, hole_diameter=0.20)
    return BoardModel(
        title="ViaDominatedSweepTest",
        epcb_path="",
        components={
            "J1": Component("c_j1", "J1", "fp_j", "HDR1", "CONN", 1, 2.0, 5.0, 0.0, [p_src], (1.0, 4.0, 3.0, 6.0)),
            "U1": Component("c_u1", "U1", "fp_u", "QFN", "LOAD_IC", 2, 12.0, 5.0, 0.0, [p_snk], (11.0, 4.0, 13.0, 6.0)),
        },
        pads=[p_src, p_snk],
        vias=[via_bridge],
        pours=[top_plane, bot_plane],
        nets=["VBUS"],
        board_outline=[[(0.0, 0.0), (14.0, 0.0), (14.0, 10.0), (0.0, 10.0), (0.0, 0.0)]],
        bbox=(0.0, 0.0, 14.0, 10.0),
    )


def test_sweep_copper_substrate_and_thickness_locking_monotonic(tmp_path: Path, capsys):
    board = _make_via_dominated_board()
    ports = infer_rail_ports(board, "VBUS", nominal_voltage_v=5.0, current_a=2.0, source_spec="J1", sink_spec="U1")
    rail = RailConfig(net_name="VBUS", nominal_voltage_v=5.0, ports=ports)
    base_fr4 = StackupConfig.from_copper("1oz", "FR4", grid_pitch_mm=0.25)

    # 1. Explicit FPC_PI lock: every spec keeps FPC_PI + 0.15 mm -> strictly monotonic IR-drop!
    sw_fpc = sweep_copper_weights(board, rail, base_stackup=base_fr4, substrate="FPC_PI")
    assert all(r["substrate"] == "FPC_PI" for r in sw_fpc)
    assert all(r["board_thickness_mm"] == pytest.approx(0.15) for r in sw_fpc)
    drops_fpc = [r["max_ir_drop_mv"] for r in sw_fpc]
    assert drops_fpc[0] > drops_fpc[1] > drops_fpc[2] > drops_fpc[3]

    # 2. Explicit FR4 lock with custom thickness: every spec keeps FR4 + 0.8 mm -> strictly monotonic!
    sw_fr4 = sweep_copper_weights(board, rail, base_stackup=base_fr4, substrate="FR4", board_thickness_mm=0.8)
    assert all(r["substrate"] == "FR4" for r in sw_fr4)
    assert all(r["board_thickness_mm"] == pytest.approx(0.8) for r in sw_fr4)
    drops_fr4 = [r["max_ir_drop_mv"] for r in sw_fr4]
    assert drops_fr4[0] > drops_fr4[1] > drops_fr4[2] > drops_fr4[3]

    # 3. Legacy auto_substrate=True switches <=18um to FPC_PI 0.15 mm and >=35um to FR4 1.6 mm
    sw_legacy = sweep_copper_weights(board, rail, base_stackup=base_fr4, auto_substrate=True)
    assert [(r["spec"], r["substrate"], r["board_thickness_mm"]) for r in sw_legacy] == [
        ("1/3oz", "FPC_PI", 0.15),
        ("1/2oz", "FPC_PI", 0.15),
        ("1oz", "FR4", 1.6),
        ("2oz", "FR4", 1.6),
    ]

    # 4. CLI `physics sweep-copper --substrate FPC_PI` & MCP `analyze_physics` on a synthetic `.epcb2`
    epcb = _write_minimal_epcb2(
        tmp_path / "sweep_test.epcb2",
        [
            (
                {"type": "PAD", "id": "p1"},
                {"layerId": 1, "netName": "VBUS", "centerX": 100, "centerY": 200, "defaultPad": {"padType": "RECT", "width": 80, "height": 80}},
            ),
            (
                {"type": "PAD", "id": "p2"},
                {"layerId": 2, "netName": "VBUS", "centerX": 500, "centerY": 200, "defaultPad": {"padType": "RECT", "width": 80, "height": 80}},
            ),
            (
                {"type": "LINE", "id": "l1"},
                {"layerId": 1, "netName": "VBUS", "startX": 100, "startY": 200, "endX": 300, "endY": 200, "width": 80},
            ),
            (
                {"type": "LINE", "id": "l2"},
                {"layerId": 2, "netName": "VBUS", "startX": 300, "startY": 200, "endX": 500, "endY": 200, "width": 80},
            ),
            (
                {"type": "VIA", "id": "v1"},
                {"netName": "VBUS", "centerX": 300, "centerY": 200, "viaDiameter": 18, "holeDiameter": 8},
            ),
        ],
    )
    rc = cli_main([
        "physics", "sweep-copper", str(epcb),
        "--net", "VBUS", "--current", "2.0", "--pitch", "0.25",
        "--substrate", "FPC_PI",
    ])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    cli_rows = cli_out["sweep"]
    assert all(r["substrate"] == "FPC_PI" and r["board_thickness_mm"] == pytest.approx(0.15) for r in cli_rows)
    assert [r["max_ir_drop_mv"] for r in cli_rows] == sorted([r["max_ir_drop_mv"] for r in cli_rows], reverse=True)
    assert cli_rows[0]["max_ir_drop_mv"] > cli_rows[-1]["max_ir_drop_mv"]

    # MCP analyze_physics respects locked substrate & board_thickness_mm during sweep
    mcp = create_mcp_server()
    analyze_fn = mcp._tool_manager._tools["analyze_physics"].fn
    mcp_res = json.loads(
        analyze_fn(
            project_path=str(epcb),
            power_net="VBUS",
            current_a=2.0,
            substrate="FPC_PI",
            board_thickness_mm=0.20,
            sweep_coppers=True,
            include_decoupling=False,
        )
    )
    mcp_rows = mcp_res["copper_sweep"]
    assert all(r["substrate"] == "FPC_PI" and r["board_thickness_mm"] == pytest.approx(0.20) for r in mcp_rows)
    assert mcp_rows[0]["max_ir_drop_mv"] > mcp_rows[1]["max_ir_drop_mv"] > mcp_rows[2]["max_ir_drop_mv"] > mcp_rows[3]["max_ir_drop_mv"]


# ---------------------------------------------------------------------------
# 3. `physics decoupling` multi-IC nearest-IC ownership vs `--all-pairs`
# ---------------------------------------------------------------------------


def _make_multi_ic_decoupling_board() -> BoardModel:
    """Two distant ICs (U1 at x=10, U2 at x=70) sharing +3V3 and GND, each with its own local cap."""
    pads = [
        # U1 at x=10
        Pad("u1_v", "c_u1", "U1", "1", "+3V3", 1, 10.0, 10.0, "RECT", 0.8, 0.8, 0.0),
        Pad("u1_g", "c_u1", "U1", "2", "GND", 1, 10.0, 12.0, "RECT", 0.8, 0.8, 0.0),
        # C1 right next to U1 (2 mm away)
        Pad("c1_v", "c_c1", "C1", "1", "+3V3", 1, 12.0, 10.0, "RECT", 0.6, 0.6, 0.0),
        Pad("c1_g", "c_c1", "C1", "2", "GND", 1, 12.0, 12.0, "RECT", 0.6, 0.6, 0.0),
        # U2 at x=70 (60 mm away)
        Pad("u2_v", "c_u2", "U2", "1", "+3V3", 1, 70.0, 10.0, "RECT", 0.8, 0.8, 0.0),
        Pad("u2_g", "c_u2", "U2", "2", "GND", 1, 70.0, 12.0, "RECT", 0.8, 0.8, 0.0),
        # C2 right next to U2 (2 mm away)
        Pad("c2_v", "c_c2", "C2", "1", "+3V3", 1, 72.0, 10.0, "RECT", 0.6, 0.6, 0.0),
        Pad("c2_g", "c_c2", "C2", "2", "GND", 1, 72.0, 12.0, "RECT", 0.6, 0.6, 0.0),
    ]
    tracks = [
        Track("t_vcc", 1, "+3V3", 10.0, 10.0, 72.0, 10.0, 0.5),
        Track("t_gnd", 1, "GND", 10.0, 12.0, 72.0, 12.0, 0.8),
    ]
    return BoardModel(
        title="MultiICDecoupling",
        epcb_path="",
        components={
            "U1": Component("c_u1", "U1", "fp1", "SO8", "MCU", 1, 10.0, 11.0, 0.0, pads[0:2], (9.5, 9.5, 10.5, 12.5)),
            "C1": Component("c_c1", "C1", "fp2", "C0402", "100nF", 1, 12.0, 11.0, 0.0, pads[2:4], (11.5, 9.5, 12.5, 12.5)),
            "U2": Component("c_u2", "U2", "fp1", "SO8", "SENSOR", 1, 70.0, 11.0, 0.0, pads[4:6], (69.5, 9.5, 70.5, 12.5)),
            "C2": Component("c_c2", "C2", "fp2", "C0402", "100nF", 1, 72.0, 11.0, 0.0, pads[6:8], (71.5, 9.5, 72.5, 12.5)),
        },
        pads=pads,
        tracks=tracks,
        nets=["+3V3", "GND"],
        board_outline=[[(0.0, 0.0), (80.0, 0.0), (80.0, 20.0), (0.0, 20.0), (0.0, 0.0)]],
        bbox=(0.0, 0.0, 80.0, 20.0),
    )


def test_decoupling_nearest_ic_ownership_vs_all_pairs(tmp_path: Path, capsys):
    board = _make_multi_ic_decoupling_board()
    stackup = StackupConfig.from_copper("1oz", "FR4")

    # Default nearest-IC ownership: exactly 2 owned pairs, zero false ~120mm cross-IC BLOCKERs
    owned_specs = auto_discover_decoupling_specs(board)
    assert [(s.ic_ref, s.cap_ref, s.assigned_ic) for s in owned_specs] == [
        ("U1", "C1", "U1"),
        ("U2", "C2", "U2"),
    ]
    owned_loops = evaluate_all_decoupling_loops(board, stackup, pitch_mm=0.5)
    assert len(owned_loops) == 2
    assert all(r.severity == "OK" for r in owned_loops)
    assert {r.cap_ref: r.assigned_ic for r in owned_loops} == {"C1": "U1", "C2": "U2"}
    assert all(r.to_summary_dict()["assigned_ic"] == r.ic_ref for r in owned_loops)

    # Opt-in all_pairs=True: full 4-pair Cartesian product, still recording true assigned_ic
    all_specs = auto_discover_decoupling_specs(board, all_pairs=True)
    assert len(all_specs) == 4
    all_loops = evaluate_all_decoupling_loops(board, stackup, pitch_mm=0.5, all_pairs=True)
    assert len(all_loops) == 4
    cross_loops = [r for r in all_loops if r.ic_ref != r.assigned_ic]
    assert len(cross_loops) == 2
    assert all(r.severity == "BLOCKER" and r.total_loop_mm > 100.0 for r in cross_loops)

    # CLI `physics decoupling` vs `--all-pairs` on a synthetic `.epcb2` with 2 ICs + 2 caps
    epcb_records = [
        # Minimal 2-pin footprint
        ({"type": "DOCHEAD", "id": "doc_fp"}, {"docType": "FOOTPRINT", "uuid": "fp_2p"}),
        ({"type": "META", "id": "meta_fp"}, {"title": "FP2P"}),
        ({"type": "PAD", "id": "pad1"}, {"num": "1", "layerId": 1, "centerX": 0, "centerY": 0, "defaultPad": {"padType": "RECT", "width": 30, "height": 30}}),
        ({"type": "PAD", "id": "pad2"}, {"num": "2", "layerId": 1, "centerX": 0, "centerY": 80, "defaultPad": {"padType": "RECT", "width": 30, "height": 30}}),
    ]
    # Build PCB section after footprint section
    pcb_lines = [
        json.dumps(h) + "||" + json.dumps(b) + "|" for h, b in epcb_records
    ] + [
        json.dumps({"type": "DOCHEAD", "id": "doc_pcb"}) + "||" + json.dumps({"docType": "PCB", "uuid": "pcb_dc"}) + "|",
        json.dumps({"type": "META", "id": "meta_pcb"}) + "||" + json.dumps({"title": "DecouplingCLI"}) + "|",
        json.dumps({"type": "CANVAS", "id": "can1"}) + "||" + json.dumps({"originX": 0, "originY": 0}) + "|",
    ]
    for cid, des, x_mil in (("c1", "U1", 400), ("c2", "C1", 480), ("c3", "U2", 2800), ("c4", "C2", 2880)):
        pcb_lines.append(
            json.dumps({"type": "COMPONENT", "id": cid})
            + "||"
            + json.dumps({"layerId": 1, "x": x_mil, "y": 400, "angle": 0, "attrs": {"Designator": des, "Footprint": "fp_2p"}})
            + "|"
        )
        pcb_lines.append(
            json.dumps({"type": "PAD_NET", "id": json.dumps(["PAD_NET", cid, "1", "pad1"])})
            + "||" + json.dumps({"padNet": "+3V3"}) + "|"
        )
        pcb_lines.append(
            json.dumps({"type": "PAD_NET", "id": json.dumps(["PAD_NET", cid, "2", "pad2"])})
            + "||" + json.dumps({"padNet": "GND"}) + "|"
        )
    pcb_lines.append(
        json.dumps({"type": "LINE", "id": "l_vcc"})
        + "||" + json.dumps({"layerId": 1, "netName": "+3V3", "startX": 400, "startY": 400, "endX": 2880, "endY": 400, "width": 20}) + "|"
    )
    pcb_lines.append(
        json.dumps({"type": "LINE", "id": "l_gnd"})
        + "||" + json.dumps({"layerId": 1, "netName": "GND", "startX": 400, "startY": 480, "endX": 2880, "endY": 480, "width": 30}) + "|"
    )
    epcb_dc = tmp_path / "decoupling_cli.epcb2"
    epcb_dc.write_text("\n".join(pcb_lines) + "\n", encoding="utf-8", newline="\n")

    assert cli_main(["physics", "decoupling", str(epcb_dc)]) == 0
    out_owned = json.loads(capsys.readouterr().out)
    assert out_owned["ownership_mode"] == "nearest_ic"
    assert out_owned["count"] == 2

    assert cli_main(["physics", "decoupling", str(epcb_dc), "--all-pairs"]) == 0
    out_all = json.loads(capsys.readouterr().out)
    assert out_all["ownership_mode"] == "all_pairs"
    assert out_all["count"] == 4


# ---------------------------------------------------------------------------
# 4. `physics ir-drop` auto-sink inference deprioritizing high-ohm resistors
# ---------------------------------------------------------------------------


def test_ir_drop_auto_sink_deprioritizes_high_ohm_resistors():
    assert _parse_resistance_ohm("20kΩ") == pytest.approx(20_000.0)
    assert _parse_resistance_ohm("4K7") == pytest.approx(4_700.0)
    assert _parse_resistance_ohm("1.5MOhm") == pytest.approx(1_500_000.0)
    assert _parse_resistance_ohm("10mΩ") == pytest.approx(0.01)
    assert _parse_resistance_ohm("100Ω") == pytest.approx(100.0)

    def _board_with(entries: list[tuple[str, str, float]]) -> BoardModel:
        pads: list[Pad] = []
        comps: dict[str, Component] = {}
        for idx, (des, dev, x) in enumerate(entries):
            p = Pad(f"p{idx}", f"c{idx}", des, "1", "VBUS", 1, x, 5.0, "RECT", 0.8, 0.8, 0.0)
            pads.append(p)
            comps[des] = Component(
                f"c{idx}", des, "fp", "FP", dev, 1, x, 5.0, 0.0, [p], (x - 0.5, 4.5, x + 0.5, 5.5)
            )
        return BoardModel(title="SinkTierTest", epcb_path="", components=comps, pads=pads, nets=["VBUS"])

    # Tier 3 IC beats distant 20kOhm resistor and inductor/cap
    b1 = _board_with([("J1", "USB_C", 0.0), ("U2", "BUCK_IC", 15.0), ("L1", "4.7uH", 25.0), ("C1", "10uF", 35.0), ("R1", "20kΩ", 50.0)])
    assert _sink_tier("U2", b1) == 3
    assert _sink_tier("L1", b1) == 2
    assert _sink_tier("C1", b1) == 1
    assert _sink_tier("R1", b1) == -1
    ports1 = infer_rail_ports(b1, "VBUS", nominal_voltage_v=5.0, current_a=1.0)
    assert ports1[0].name == "J1" and ports1[1].name == "U2"

    # Without IC, Tier 2 power magnetic beats bulk cap and distant 20kOhm resistor
    b2 = _board_with([("J1", "USB_C", 0.0), ("L1", "4.7uH", 15.0), ("C1", "10uF", 30.0), ("R6", "10k", 50.0)])
    ports2 = infer_rail_ports(b2, "VBUS", nominal_voltage_v=5.0, current_a=1.0)
    assert ports2[1].name == "L1"

    # Without IC/magnetic, Tier 1 bulk cap beats distant high-ohm resistor
    b3 = _board_with([("J1", "USB_C", 0.0), ("C1", "22uF", 15.0), ("R6", "4.7kΩ", 50.0)])
    ports3 = infer_rail_ports(b3, "VBUS", nominal_voltage_v=5.0, current_a=1.0)
    assert ports3[1].name == "C1"

    # Low-ohm current-sense resistor (tier 0) beats distant high-ohm pull-up resistor (tier -1)
    b4 = _board_with([("J1", "USB_C", 0.0), ("R_SHUNT", "10mΩ", 15.0), ("R_PU", "10kΩ", 50.0)])
    assert _sink_tier("R_SHUNT", b4) == 0
    assert _sink_tier("R_PU", b4) == -1
    ports4 = infer_rail_ports(b4, "VBUS", nominal_voltage_v=5.0, current_a=1.0)
    assert ports4[1].name == "R_SHUNT"


# ---------------------------------------------------------------------------
# 5a. `fab.bom_cpl_consistency` (`Add into BOM=no` / `DNP`)
# ---------------------------------------------------------------------------


def test_bom_excluded_and_dnp_parsing_and_rule(tmp_path: Path):
    epcb = _write_minimal_epcb2(
        tmp_path / "bom_dnp.epcb2",
        [
            (
                {"type": "COMPONENT", "id": "c_u1"},
                {"layerId": 1, "x": 100, "y": 100, "angle": 0, "attrs": {"Designator": "U1", "Name": "MCU_IC", "Add into BOM": "yes"}},
            ),
            (
                {"type": "COMPONENT", "id": "c_nobom"},
                {"layerId": 1, "x": 200, "y": 100, "angle": 0, "attrs": {"Designator": "R_NOBOM", "Name": "0R"}},
            ),
            (
                {"type": "ATTR", "id": "a_nobom"},
                {"parentId": "c_nobom", "key": "Add into BOM", "value": "no", "keyVisible": False, "valueVisible": False},
            ),
            (
                {"type": "COMPONENT", "id": "c_dnp"},
                {"layerId": 1, "x": 300, "y": 100, "angle": 0, "attrs": {"Designator": "C_DNP", "Name": "100nF (DNP)"}},
            ),
            (
                {"type": "COMPONENT", "id": "c_dnp_attr"},
                {"layerId": 1, "x": 350, "y": 100, "angle": 0, "attrs": {"Designator": "R_DNP2", "Name": "10k", "DNP": "true"}},
            ),
        ],
    )
    board = parse_eprj3(epcb)
    assert board.components["U1"].add_into_bom is True and board.components["U1"].dnp is False
    assert board.components["R_NOBOM"].add_into_bom is False
    assert board.components["C_DNP"].dnp is True
    assert board.components["R_DNP2"].dnp is True

    # Only U1 is in BOM -> intentionally excluded parts produce INFO (not ERROR) and rule PASSes!
    fab_clean = FabPack(source_path="bom.csv", bom=[BomEntry(["U1"], "MCU_IC", "QFN", "C100", 1)])
    rep_clean = run_checks(board, fab=fab_clean, select=["fab.bom_cpl_consistency"], run_format_validate=False)
    assert rep_clean["status"] == "PASS"
    assert rep_clean["summary"]["errors"] == 0
    assert rep_clean["summary"]["infos"] == 1
    info_f = rep_clean["findings"][0]
    assert info_f["severity"] == "INFO"
    assert info_f["metrics"]["code"] == "BOM_EXCLUDED_COMPONENTS"
    assert set(info_f["metrics"]["excluded_components"]) == {"R_NOBOM", "C_DNP", "R_DNP2"}

    # Add a normal component missing from BOM -> real ERROR fires ONLY for that component!
    board.components["R_REAL"] = Component("c_real", "R_REAL", "fp", "R0402", "10k", 1, 10.0, 5.0, 0.0)
    rep_err = run_checks(board, fab=fab_clean, select=["fab.bom_cpl_consistency"], run_format_validate=False)
    assert rep_err["status"] == "FAIL"
    err_f = [f for f in rep_err["findings"] if f["severity"] == "ERROR"][0]
    assert err_f["metrics"]["code"] == "BOM_PCB_MISMATCH"
    assert err_f["metrics"]["missing_in_bom"] == ["R_REAL"]


# ---------------------------------------------------------------------------
# 5b. `gerber.paste_coverage` small-pad excess paste WARNING vs EPAD / 0% ERROR
# ---------------------------------------------------------------------------


def test_gerber_paste_coverage_small_pad_excess_vs_errors():
    # Pad 1: EPAD (2x2 = 4.0 mm²), disabled auto-paste + 50% L7 fill, Gerber has 100% -> MUST be ERROR (GERBER_EPAD_PASTE_OVERAGE)
    p_epad = Pad(
        "p_ep", "c_u1", "U1", "EP", "GND", 1, 5.0, 5.0, "RECT", 2.0, 2.0, 0.0,
        top_paste_expansion=-10.0, is_epad=True,
    )
    fill_epad = FillPolygon(
        "f_ep", 7, "", [[(4.3, 4.3), (5.7, 4.3), (5.7, 5.7), (4.3, 5.7), (4.3, 4.3)]], source_component="U1"
    )

    # Pad 2: Small non-EPAD pad (0.3x0.3 = 0.09 mm² <= 0.15 mm²), 0% Gerber -> MUST be ERROR (GERBER_PASTE_ZERO)
    p_zero = Pad("p_z", "c_r1", "R1", "1", "N1", 1, 10.0, 5.0, "RECT", 0.3, 0.3, 0.0)

    # Pad 3: Small non-EPAD pad (0.3x0.3 = 0.09 mm²), src=50% (L7 partial fill), Gerber=100% -> WARNING (GERBER_SOURCE_PASTE_EXCESS_SMALL_PAD)
    p_small_excess = Pad(
        "p_se", "c_r2", "R2", "1", "N2", 1, 15.0, 5.0, "RECT", 0.3, 0.3, 0.0,
        top_paste_expansion=-10.0,
    )
    fill_small = FillPolygon(
        "f_se", 7, "", [[(14.85, 4.925), (15.15, 4.925), (15.15, 5.075), (14.85, 5.075), (14.85, 4.925)]],
        source_component="R2",
    )

    # Pad 4: Small non-EPAD pad (0.3x0.3 = 0.09 mm²), src=100%, Gerber=50% (under-paste!) -> MUST stay ERROR
    p_small_under = Pad("p_su", "c_r3", "R3", "1", "N3", 1, 20.0, 5.0, "RECT", 0.3, 0.3, 0.0)

    # Pad 5: Large non-EPAD pad (1.0x1.0 = 1.0 mm² > 0.15 mm²), src=50%, Gerber=100% -> MUST stay ERROR
    p_large_excess = Pad(
        "p_le", "c_r4", "R4", "1", "N4", 1, 25.0, 5.0, "RECT", 1.0, 1.0, 0.0,
        top_paste_expansion=-10.0,
    )
    fill_large = FillPolygon(
        "f_le", 7, "", [[(24.5, 4.75), (25.5, 4.75), (25.5, 5.25), (24.5, 5.25), (24.5, 4.75)]],
        source_component="R4",
    )

    board = BoardModel(
        title="PasteSeverityTest",
        epcb_path="",
        components={
            "U1": Component("c_u1", "U1", "fp", "QFN", "IC", 1, 5.0, 5.0, 0.0, [p_epad], (4.0, 4.0, 6.0, 6.0)),
            "R1": Component("c_r1", "R1", "fp", "R0201", "10k", 1, 10.0, 5.0, 0.0, [p_zero], (9.8, 4.8, 10.2, 5.2)),
            "R2": Component("c_r2", "R2", "fp", "R0201", "10k", 1, 15.0, 5.0, 0.0, [p_small_excess], (14.8, 4.8, 15.2, 5.2)),
            "R3": Component("c_r3", "R3", "fp", "R0201", "10k", 1, 20.0, 5.0, 0.0, [p_small_under], (19.8, 4.8, 20.2, 5.2)),
            "R4": Component("c_r4", "R4", "fp", "R0805", "10k", 1, 25.0, 5.0, 0.0, [p_large_excess], (24.5, 4.5, 25.5, 5.5)),
        },
        pads=[p_epad, p_zero, p_small_excess, p_small_under, p_large_excess],
        fills=[fill_epad, fill_small, fill_large],
        bbox=(0.0, 0.0, 30.0, 10.0),
    )

    # Real Gerber GTP regions:
    # - EPAD at (5,5): 2x2 full (100%)
    # - R1 at (10,5): NONE (0%)
    # - R2 at (15,5): 0.3x0.3 full (100%)
    # - R3 at (20,5): 0.3x0.15 half (50%)
    # - R4 at (25,5): 1.0x1.0 full (100%)
    def _rect_g36(x0: float, y0: float, x1: float, y1: float) -> str:
        s = lambda v: int(round(v * 100000))
        return (
            f"G36*\nG01X{s(x0)}Y{s(y0)}D02*\nX{s(x1)}Y{s(y0)}D01*\n"
            f"X{s(x1)}Y{s(y1)}D01*\nX{s(x0)}Y{s(y1)}D01*\nX{s(x0)}Y{s(y0)}D01*\nG37*\n"
        )

    gtp_txt = (
        "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n"
        + _rect_g36(4.0, 4.0, 6.0, 6.0)
        + _rect_g36(14.85, 4.85, 15.15, 5.15)
        + _rect_g36(19.85, 4.925, 20.15, 5.075)
        + _rect_g36(24.5, 4.5, 25.5, 5.5)
        + "M02*\n"
    )
    fab = FabPack(source_path="gtp.zip", gerbers={"GTP": parse_gerber_text(gtp_txt, "TopPaste.GTP")})

    rep = run_checks(board, fab=fab, select=["gerber.paste_coverage"], run_format_validate=False)
    by_comp = {f["metrics"]["component"]: f for f in rep["findings"]}

    assert by_comp["U1"]["severity"] == "ERROR"
    assert by_comp["U1"]["metrics"]["code"] == "GERBER_EPAD_PASTE_OVERAGE"

    assert by_comp["R1"]["severity"] == "ERROR"
    assert by_comp["R1"]["metrics"]["code"] == "GERBER_PASTE_ZERO"

    assert by_comp["R2"]["severity"] == "WARNING"
    assert by_comp["R2"]["metrics"]["code"] == "GERBER_SOURCE_PASTE_EXCESS_SMALL_PAD"

    assert by_comp["R3"]["severity"] == "ERROR"
    assert by_comp["R3"]["metrics"]["code"] == "GERBER_SOURCE_PASTE_MISMATCH"

    assert by_comp["R4"]["severity"] == "ERROR"
    assert by_comp["R4"]["metrics"]["code"] == "GERBER_SOURCE_PASTE_MISMATCH"


# ---------------------------------------------------------------------------
# 6. `geometry.silk_designator_ownership` TP + dense-array TN + profiles
# ---------------------------------------------------------------------------


def test_silk_designator_ownership_tp_and_dense_array_tn():
    # Registered in DEFAULT_REGISTRY and enabled across universal / jlc profiles
    assert "geometry.silk_designator_ownership" in DEFAULT_REGISTRY

    # 6a. True Positive: R1 designator drifted next to same-side neighbor R2 (TOP),
    #     plus BOT C1 drifted next to BOT C2; opposite-side component ignored.
    board_tp = BoardModel(
        title="SilkAmbiguousTP",
        epcb_path="",
        components={
            "R1": Component("c1", "R1", "fp", "R0402", "10k", 1, 5.0, 5.0, 0.0, [], (4.5, 4.7, 5.5, 5.3)),
            "R2": Component("c2", "R2", "fp", "R0402", "10k", 1, 9.5, 5.0, 0.0, [], (9.0, 4.7, 10.0, 5.3)),
            "C1": Component("c3", "C1", "fp", "C0402", "100nF", 2, 5.0, 15.0, 0.0, [], (4.5, 14.7, 5.5, 15.3)),
            "C2": Component("c4", "C2", "fp", "C0402", "100nF", 2, 9.5, 15.0, 0.0, [], (9.0, 14.7, 10.0, 15.3)),
            # Opposite-side component right under R1's drifted label (must NOT be selected as TOP neighbor!)
            "U_BOT": Component("c5", "U_BOT", "fp", "QFN", "IC", 2, 9.5, 6.2, 0.0, [], (9.0, 5.8, 10.0, 6.6)),
            # Dummy component with empty bbox (must be ignored safely!)
            "DUMMY": Component("c6", "DUMMY", "fp", "NONE", "", 1, 9.5, 6.0, 0.0, [], (9.5, 6.0, 9.5, 6.0)),
        },
        texts=[
            # R1 label sits directly above R2 (d_self ~ 4.0mm > 1.5, d_neighbor ~ 0.9mm)
            TextItem("t1", 3, "R1", 9.0, 5.8, 0.8, 0.12, angle=0.0, parent_component="R1", key="Designator", visible=True),
            # R2 label sits neatly on R2 (no false positive!)
            TextItem("t2", 3, "R2", 9.0, 3.8, 0.8, 0.12, angle=0.0, parent_component="R2", key="Designator", visible=True),
            # BOT C1 label rotated 90 deg right beside BOT C2
            TextItem("t3", 4, "C1", 9.8, 15.6, 0.8, 0.12, angle=90.0, parent_component="C1", key="Designator", visible=True),
            # Hidden label should be ignored
            TextItem("t4", 3, "R1", 9.0, 5.8, 0.8, 0.12, angle=0.0, parent_component="R1", key="Designator", visible=False),
        ],
        bbox=(0.0, 0.0, 20.0, 20.0),
    )

    rep_tp = run_checks(board_tp, profile="universal", select=["geometry.silk_designator_ownership"], run_format_validate=False)
    assert rep_tp["status"] == "WARN"
    assert len(rep_tp["findings"]) == 2
    by_comp = {f["metrics"]["component"]: f for f in rep_tp["findings"]}

    f_r1 = by_comp["R1"]
    assert f_r1["severity"] == "WARNING"
    assert f_r1["metrics"]["code"] == "SILK_DESIGNATOR_AMBIGUOUS"
    assert f_r1["metrics"]["neighbor"] == "R2"
    assert f_r1["metrics"]["layer_id"] == 3
    assert f_r1["metrics"]["d_self_mm"] > 1.8
    assert f_r1["metrics"]["d_neighbor_mm"] + 0.35 < f_r1["metrics"]["d_self_mm"]
    assert f_r1["location_mm"] is not None and f_r1["bbox_mm"] is not None
    assert f_r1["suggested_view"] == {"component": "R1"}

    f_c1 = by_comp["C1"]
    assert f_c1["metrics"]["neighbor"] == "C2"
    assert f_c1["metrics"]["layer_id"] == 4
    assert f_c1["suggested_view"] == {"component": "C1"}

    # 6b. True Negative: dense 0402 array with clean local designators -> 0 warnings!
    # Also verify a long label whose raw left-bottom anchor is closer to a neighbor,
    # while its estimated bbox center sits over its own component, does NOT false-positive.
    comps_dense: dict[str, Component] = {}
    texts_dense: list[TextItem] = []
    for idx in range(5):
        x = 5.0 + idx * 1.3
        des = f"R{10 + idx}"
        comps_dense[des] = Component(
            f"cd_{idx}", des, "fp", "R0402", "10k", 1, x, 5.0, 0.0, [], (x - 0.5, 4.7, x + 0.5, 5.3)
        )
        # Centered ~0.7 mm above each resistor (d_self ~ 0.8 mm <= 1.5 mm)
        texts_dense.append(
            TextItem(f"td_{idx}", 3, des, x - 0.6, 5.7, 0.7, 0.10, angle=0.0, parent_component=des, key="Designator", visible=True)
        )
    comps_dense["R100"] = Component("cd_100", "R100", "fp", "R0402", "10k", 1, 15.0, 5.0, 0.0, [], (14.5, 4.7, 15.5, 5.3))
    comps_dense["R101"] = Component("cd_101", "R101", "fp", "R0402", "10k", 1, 12.5, 5.0, 0.0, [], (12.0, 4.7, 13.0, 5.3))
    # Raw anchor (13.2, 6.2) is closer to R101, but text center (~14.4, 6.7) is closer to R100
    texts_dense.append(
        TextItem("td_100", 3, "R100", 13.2, 6.2, 1.0, 0.12, angle=0.0, parent_component="R100", key="Designator", visible=True)
    )
    board_dense = BoardModel(
        title="DenseArrayTN",
        epcb_path="",
        components=comps_dense,
        texts=texts_dense,
        bbox=(0.0, 0.0, 20.0, 10.0),
    )
    for prof in ("universal", "jlc-2l-std", "jlc-4l-std", "jlc-fpc"):
        rep_tn = run_checks(board_dense, profile=prof, run_format_validate=False)
        assert "geometry.silk_designator_ownership" in rep_tn["rules_executed"]
        silk_own = [f for f in rep_tn["findings"] if f["rule_id"] == "geometry.silk_designator_ownership"]
        assert silk_own == [], f"Unexpected false positive on dense array under {prof}: {silk_own}"
