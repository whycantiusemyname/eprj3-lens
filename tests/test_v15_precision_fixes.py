"""Comprehensive synthetic unit & integration tests for v1.5 Precision & Bug-Fix Pack (B1-B8).

Covers:
  B1. Unified CCW silkscreen text rotation sign (`spatial.py` + `builtin_universal.py`)
  B2. `diff.py` source tracking for L11 GKO / L14+L58+L59 GME & empty mask/paste side guard
  B3. `physics decoupling` stackup transparency/`--profile`, signal-net filter/`--nets`, & EPAD multi-point anchoring
  B4. Terminal-aware neck vs dead-end copper sliver distinction in `geometry.gnd_islands`
  B5. `fpc.stiffener_*` float tolerance, native L58/L59 parsing + dedup, & outer-conformal vs internal hinge edges
  B6. Actionable provenance fields on `geometry.silk_on_pad`
  B7. Universal `--json-out` (UTF-8 without BOM) & unified `check` JSON schema (`checks` + `rules` + top-level `component`)
  B8. Self-documenting `measurement_basis` on built-in rules, `--list-rules`, and `check --explain <rule_id>`
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from eprj3_lens.analysis import (
    analyze_fpc_stiffener_clearances,
    analyze_net_islands,
    find_stiffener_edge_violations,
)
from eprj3_lens.cli import main as cli_main
from eprj3_lens.diff import diff_boards
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.models import (
    LAYER_ID_TO_NAME,
    BoardModel,
    Component,
    DesignRules,
    FabPack,
    FillPolygon,
    Pad,
    PolyStroke,
    PourRegion,
    TextItem,
    Track,
    Via,
)
from eprj3_lens.parsers import parse_eprj3, parse_gerber_text
from eprj3_lens.physics import (
    StackupConfig,
    auto_discover_decoupling_specs,
    evaluate_all_decoupling_loops,
    is_signal_net_for_decoupling,
)
from eprj3_lens.rules import DEFAULT_REGISTRY, Finding, run_checks, summarize_check_report
from eprj3_lens.rules.builtin_universal import _silk_text_bbox_and_center
from eprj3_lens.spatial import text_approx_bbox, text_bbox_and_center


def _write_epcb2(path: Path, records: list[tuple[dict, dict]], *, include_default_header: bool = True) -> Path:
    lines: list[str] = []
    if include_default_header:
        lines.extend(
            [
                json.dumps({"type": "DOCHEAD", "id": "doc_pcb"})
                + "||"
                + json.dumps({"docType": "PCB", "uuid": "pcb_v15_test"})
                + "|",
                json.dumps({"type": "META", "id": "meta_pcb"})
                + "||"
                + json.dumps({"title": "V15SyntheticBoard"})
                + "|",
                json.dumps({"type": "CANVAS", "id": "can_1"})
                + "||"
                + json.dumps({"originX": 0, "originY": 0})
                + "|",
            ]
        )
    for head, body in records:
        lines.append(json.dumps(head) + "||" + json.dumps(body) + "|")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


# ---------------------------------------------------------------------------
# B1. Unified CCW silkscreen text rotation sign
# ---------------------------------------------------------------------------


def test_b1_silk_text_rotation_sign_unified_ccw():
    # 90 deg CCW: text starting at (10, 10) extends toward (-x, +y) -> x in [10 - h, 10], y in [10, 10 + w]
    txt_90 = TextItem("t90", 3, "ABCD", x=10.0, y=10.0, font_size=1.0, stroke_width=0.15, angle=90.0)
    bb90, ctr90 = text_bbox_and_center(txt_90)
    assert text_approx_bbox(txt_90) == bb90
    assert _silk_text_bbox_and_center(txt_90) == (bb90, ctr90)
    assert bb90[0] == pytest.approx(9.0, abs=1e-4)
    assert bb90[2] == pytest.approx(10.0, abs=1e-4)
    assert bb90[1] == pytest.approx(10.0, abs=1e-4)
    assert bb90[3] > 12.0  # extends upward (+Y)

    # 270 deg CCW: text starting at (10, 10) extends toward (+x, -y) -> x in [10, 10 + h], y in [10 - w, 10]
    txt_270 = TextItem("t270", 3, "RP2350", x=10.0, y=10.0, font_size=1.0, stroke_width=0.15, angle=270.0)
    bb270, ctr270 = text_bbox_and_center(txt_270)
    assert text_approx_bbox(txt_270) == bb270
    assert _silk_text_bbox_and_center(txt_270) == (bb270, ctr270)
    assert bb270[0] == pytest.approx(10.0, abs=1e-4)
    assert bb270[2] == pytest.approx(11.0, abs=1e-4)
    assert bb270[1] < 7.0  # extends downward (-Y)
    assert bb270[3] == pytest.approx(10.0, abs=1e-4)

    # Verify geometry.silk_on_pad flags pad in true +270 deg CCW footprint (10.5, 8.0),
    # and does NOT false-flag pad in the old negated -270 deg (+90 deg) direction (9.5, 12.0)!
    pad_hit = Pad("p_hit", "c_u1", "U1", "1", "VCC", 1, 10.5, 8.0, "RECT", 0.8, 0.8, 0.0)
    pad_miss = Pad("p_miss", "c_u2", "U2", "1", "GND", 1, 9.5, 12.0, "RECT", 0.8, 0.8, 0.0)
    board = BoardModel(
        title="SilkRotTest",
        epcb_path="",
        components={
            "U1": Component("c_u1", "U1", "fp1", "FP", "IC", 1, 10.5, 8.0, 0.0, [pad_hit], (10.1, 7.6, 10.9, 8.4)),
            "U2": Component("c_u2", "U2", "fp1", "FP", "IC", 1, 9.5, 12.0, 0.0, [pad_miss], (9.1, 11.6, 9.9, 12.4)),
        },
        pads=[pad_hit, pad_miss],
        texts=[txt_270],
        bbox=(0.0, 0.0, 20.0, 20.0),
    )
    rep = run_checks(board, select=["geometry.silk_on_pad"], run_format_validate=False)
    hit_pads = [f["metrics"]["pad"] for f in rep["findings"]]
    assert hit_pads == ["U1.1"]


# ---------------------------------------------------------------------------
# B2. diff.py false positive fixes (GME/GKO outline tracking & empty mask side)
# ---------------------------------------------------------------------------


def test_b2_diff_outline_stiffener_tracking_and_empty_mask_side():
    p_top = Pad("p1", "c_u1", "U1", "1", "VCC", 1, 5.0, 5.0, "RECT", 0.8, 0.8, 0.0)
    board_a = BoardModel(
        title="DiffV15A",
        epcb_path="",
        components={"U1": Component("c_u1", "U1", "fp", "FP", "IC", 1, 5.0, 5.0, 0.0, [p_top], (4.6, 4.6, 5.4, 5.4))},
        pads=[p_top],
        board_outline=[[(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0), (0.0, 0.0)]],
        stiffener_outlines=[[(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0)]],
        design_rules=DesignRules(solder_pad_top_expan_mm=0.05, solder_pad_bot_expan_mm=0.05),
        bbox=(0.0, 0.0, 20.0, 10.0),
    )

    gko_a = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.10*%\nG54D10*\nG01X0Y0D02*\nX2000000Y0D01*\nX2000000Y1000000D01*\nX0Y1000000D01*\nX0Y0D01*\nM02*\n"
    gko_b = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.10*%\nG54D10*\nG01X0Y0D02*\nX2200000Y0D01*\nX2200000Y1000000D01*\nX0Y1000000D01*\nX0Y0D01*\nM02*\n"
    gme_a = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.10*%\nG54D10*\nG01X0Y0D02*\nX1000000Y0D01*\nX1000000Y1000000D01*\nX0Y1000000D01*\nX0Y0D01*\nM02*\n"
    gme_b = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.10*%\nG54D10*\nG01X0Y0D02*\nX1200000Y0D01*\nX1200000Y1000000D01*\nX0Y1000000D01*\nX0Y0D01*\nM02*\n"
    empty_gbs = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\nM02*\n"
    nonempty_gbs = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.80*%\nG54D10*\nX500000Y500000D03*\nM02*\n"

    fab_a = FabPack(
        source_path="fab_a",
        gerbers={
            "GKO": parse_gerber_text(gko_a, "Outline.GKO"),
            "GME": parse_gerber_text(gme_a, "Stiffener.GME"),
            "GBS": parse_gerber_text(empty_gbs, "BotMask.GBS"),
        },
    )

    # (a) Source board_outline & stiffener_outlines change WITH synced GKO/GME + empty GBS rule change -> 0 desyncs!
    board_b = copy.deepcopy(board_a)
    board_b.board_outline = [[(0.0, 0.0), (22.0, 0.0), (22.0, 10.0), (0.0, 10.0), (0.0, 0.0)]]
    board_b.stiffener_outlines = [[(0.0, 0.0), (12.0, 0.0), (12.0, 10.0), (0.0, 10.0), (0.0, 0.0)]]
    board_b.design_rules.solder_pad_bot_expan_mm = 0.08  # TOP-only board: 0 bottom pads + empty GBS!
    fab_b = FabPack(
        source_path="fab_b",
        gerbers={
            "GKO": parse_gerber_text(gko_b, "Outline.GKO"),
            "GME": parse_gerber_text(gme_b, "Stiffener.GME"),
            "GBS": parse_gerber_text(empty_gbs, "BotMask.GBS"),
        },
    )
    rep_clean = diff_boards(board_a, board_b, fab_a=fab_a, fab_b=fab_b)
    assert rep_clean["has_changes"] is True
    assert rep_clean["summary"]["outlines"]["board_outline_changed"] is True
    assert rep_clean["summary"]["outlines"]["stiffener_outlines_changed"] is True
    assert rep_clean["source_vs_gerber_desyncs"] == []

    # (a2) Gerber GKO/GME changed with ZERO source outline/stiffener change -> MUST still flag GERBER_ONLY_CHANGE!
    rep_gonly = diff_boards(board_a, copy.deepcopy(board_a), fab_a=fab_a, fab_b=fab_b)
    gonly_pairs = {(d["code"], d["layer"]) for d in rep_gonly["source_vs_gerber_desyncs"]}
    assert ("GERBER_ONLY_CHANGE", "GKO") in gonly_pairs
    assert ("GERBER_ONLY_CHANGE", "GME") in gonly_pairs

    # (b2) Board WITH a real bottom pad + design_rules.solder_pad_bot_expan_mm change + identical stale GBS -> MUST flag!
    p_bot = Pad("p_bot", "c_r1", "R1", "1", "GND", 2, 5.0, 5.0, "RECT", 0.6, 0.6, 0.0)
    board_bot_a = copy.deepcopy(board_a)
    board_bot_a.pads.append(p_bot)
    board_bot_b = copy.deepcopy(board_bot_a)
    board_bot_b.design_rules.solder_pad_bot_expan_mm = 0.08
    fab_bot_a = FabPack(source_path="fa", gerbers={"GBS": parse_gerber_text(nonempty_gbs, "BotMask.GBS")})
    fab_bot_b = FabPack(source_path="fb", gerbers={"GBS": parse_gerber_text(nonempty_gbs, "BotMask.GBS")})
    rep_stale = diff_boards(board_bot_a, board_bot_b, fab_a=fab_bot_a, fab_b=fab_bot_b)
    assert ("SOURCE_CHANGED_WITHOUT_GERBER_UPDATE", "GBS") in {
        (d["code"], d["layer"]) for d in rep_stale["source_vs_gerber_desyncs"]
    }


# ---------------------------------------------------------------------------
# B3. physics decoupling: stackup/--profile, signal-net filter/--nets, & EPAD anchoring
# ---------------------------------------------------------------------------


def test_b3_physics_decoupling_profile_signal_filter_and_epad_anchoring(tmp_path: Path, capsys):
    # (b) Signal-net classifier sanity checks
    for sig in ("XTAL_P", "OSC_IN", "CLK_100M", "RF_LNA", "ANT1", "EN", "CHIP_EN", "NRST", "RST_N", "BOOT0", "USB_DP", "D+", "D-", "SWDIO", "I2C_SDA", "SPI_CLK", "UART_TX", "GPIO5", "IO12"):
        assert is_signal_net_for_decoupling(sig) is True, f"Expected signal net: {sig}"
    for pwr in ("+3V3", "+5V", "3V3", "5V", "1V8", "VCC", "VDD", "VDD_IO", "VDD_RF", "VBUS", "VBAT", "VOUT_3V3", "VIN", "VSYS", "AVDD", "DVDD", "PVDD", "PWR_IN", "QI_RECT", "QI_RECT_5V"):
        assert is_signal_net_for_decoupling(pwr) is False, f"Expected power rail: {pwr}"

    # Build a synthetic board with:
    # - U1: large 4x4 mm QFN thermal EPAD (is_epad=True) centered at (10, 10) [x=8..12, y=8..12]
    #   plus power pins (+3V3, QI_RECT) and signal pins (XTAL_P, RF_LNA, CHIP_EN)
    # - C1 (+3V3/GND) placed right beside EPAD right edge at x=12.6 (only 0.6 mm from EPAD edge, 2.6 mm from EPAD center!)
    # - C2 (QI_RECT/GND) at x=12.6, y=11.0
    # - C3 (XTAL_P/GND), C4 (RF_LNA/GND), C5 (CHIP_EN/GND) — signal caps that must be skipped by default!
    pads = [
        Pad("u1_ep", "c_u1", "U1", "EP", "GND", 1, 10.0, 10.0, "RECT", 4.0, 4.0, 0.0, is_epad=True),
        Pad("u1_3v3", "c_u1", "U1", "1", "+3V3", 1, 12.0, 9.0, "RECT", 0.5, 0.5, 0.0),
        Pad("u1_qi", "c_u1", "U1", "2", "QI_RECT", 1, 12.0, 11.0, "RECT", 0.5, 0.5, 0.0),
        Pad("u1_xtal", "c_u1", "U1", "3", "XTAL_P", 1, 8.0, 9.0, "RECT", 0.5, 0.5, 0.0),
        Pad("u1_rf", "c_u1", "U1", "4", "RF_LNA", 1, 8.0, 10.0, "RECT", 0.5, 0.5, 0.0),
        Pad("u1_en", "c_u1", "U1", "5", "CHIP_EN", 1, 8.0, 11.0, "RECT", 0.5, 0.5, 0.0),
        # C1 (+3V3 / GND) right beside EPAD edge at x=12.6
        Pad("c1_p", "c_c1", "C1", "1", "+3V3", 1, 12.6, 9.0, "RECT", 0.5, 0.5, 0.0),
        Pad("c1_g", "c_c1", "C1", "2", "GND", 1, 12.6, 10.0, "RECT", 0.5, 0.5, 0.0),
        # C2 (QI_RECT / GND)
        Pad("c2_p", "c_c2", "C2", "1", "QI_RECT", 1, 12.6, 11.0, "RECT", 0.5, 0.5, 0.0),
        Pad("c2_g", "c_c2", "C2", "2", "GND", 1, 12.6, 12.0, "RECT", 0.5, 0.5, 0.0),
        # Signal caps
        Pad("c3_s", "c_c3", "C3", "1", "XTAL_P", 1, 7.0, 9.0, "RECT", 0.5, 0.5, 0.0),
        Pad("c3_g", "c_c3", "C3", "2", "GND", 1, 7.0, 9.8, "RECT", 0.5, 0.5, 0.0),
        Pad("c4_s", "c_c4", "C4", "1", "RF_LNA", 1, 7.0, 10.2, "RECT", 0.5, 0.5, 0.0),
        Pad("c4_g", "c_c4", "C4", "2", "GND", 1, 7.0, 10.8, "RECT", 0.5, 0.5, 0.0),
        Pad("c5_s", "c_c5", "C5", "1", "CHIP_EN", 1, 7.0, 11.2, "RECT", 0.5, 0.5, 0.0),
        Pad("c5_g", "c_c5", "C5", "2", "GND", 1, 7.0, 11.8, "RECT", 0.5, 0.5, 0.0),
    ]
    tracks = [
        Track("t_3v3", 1, "+3V3", 12.0, 9.0, 12.6, 9.0, 0.4),
        Track("t_qi", 1, "QI_RECT", 12.0, 11.0, 12.6, 11.0, 0.4),
        Track("t_g1", 1, "GND", 12.0, 10.0, 12.6, 10.0, 0.5),
        Track("t_g2", 1, "GND", 12.0, 11.8, 12.6, 12.0, 0.5),
    ]
    board = BoardModel(
        title="DecouplingV15",
        epcb_path="",
        pads=pads,
        tracks=tracks,
        nets=["+3V3", "QI_RECT", "GND", "XTAL_P", "RF_LNA", "CHIP_EN"],
        bbox=(0.0, 0.0, 20.0, 20.0),
    )

    # Default auto-discovery skips XTAL_P / RF_LNA / CHIP_EN and keeps +3V3 / QI_RECT
    default_specs = auto_discover_decoupling_specs(board)
    assert {s.power_net for s in default_specs} == {"+3V3", "QI_RECT"}

    # Explicit nets filter restricts strictly to QI_RECT
    qi_specs = auto_discover_decoupling_specs(board, nets=["QI_RECT"])
    assert [s.power_net for s in qi_specs] == ["QI_RECT"]

    # Opt-in include_signal_nets=True includes all 5 caps
    all_sig_specs = auto_discover_decoupling_specs(board, include_signal_nets=True)
    assert {s.power_net for s in all_sig_specs} == {"+3V3", "QI_RECT", "XTAL_P", "RF_LNA", "CHIP_EN"}

    # (c) Large EPAD multi-point copper anchoring eliminates +2.0 mm center offset!
    stackup = StackupConfig.from_copper("1oz", "FPC_PI")
    loops = evaluate_all_decoupling_loops(board, stackup, pitch_mm=0.2)
    by_cap = {r.cap_ref: r for r in loops}
    # Without multi-point anchoring, center-to-center would be ~2.6 mm; with EPAD anchoring, <= 1.0 mm!
    assert by_cap["C1"].gnd_path_mm < 1.1, f"Expected EPAD perimeter anchoring (<1.1 mm), got {by_cap['C1'].gnd_path_mm}"

    # (a) CLI --profile jlc-fpc + substrate/board_thickness_mm transparency + --nets + --json-out
    epcb_lines = [
        json.dumps({"type": "DOCHEAD", "id": "doc_fp"}) + "||" + json.dumps({"docType": "FOOTPRINT", "uuid": "fp2"}) + "|",
        json.dumps({"type": "META", "id": "m_fp"}) + "||" + json.dumps({"title": "FP2"}) + "|",
        json.dumps({"type": "PAD", "id": "p1"}) + "||" + json.dumps({"num": "1", "layerId": 1, "centerX": 0, "centerY": 0, "defaultPad": {"padType": "RECT", "width": 20, "height": 20}}) + "|",
        json.dumps({"type": "PAD", "id": "p2"}) + "||" + json.dumps({"num": "2", "layerId": 1, "centerX": 0, "centerY": 40, "defaultPad": {"padType": "RECT", "width": 20, "height": 20}}) + "|",
        json.dumps({"type": "DOCHEAD", "id": "doc_pcb"}) + "||" + json.dumps({"docType": "PCB", "uuid": "pcb_dc15"}) + "|",
        json.dumps({"type": "META", "id": "m_pcb"}) + "||" + json.dumps({"title": "DecouplingProfileCLI"}) + "|",
        json.dumps({"type": "CANVAS", "id": "c1"}) + "||" + json.dumps({"originX": 0, "originY": 0}) + "|",
    ]
    for cid, des, x_mil, pnet in (
        ("cu1", "U1", 200, "+3V3"),
        ("cc1", "C1", 260, "+3V3"),
        ("cu2", "U2", 600, "XTAL_P"),
        ("cc2", "C2", 660, "XTAL_P"),
    ):
        epcb_lines.append(
            json.dumps({"type": "COMPONENT", "id": cid})
            + "||"
            + json.dumps({"layerId": 1, "x": x_mil, "y": 200, "angle": 0, "attrs": {"Designator": des, "Footprint": "fp2"}})
            + "|"
        )
        epcb_lines.append(json.dumps({"type": "PAD_NET", "id": json.dumps(["PAD_NET", cid, "1", "p1"])}) + "||" + json.dumps({"padNet": pnet}) + "|")
        epcb_lines.append(json.dumps({"type": "PAD_NET", "id": json.dumps(["PAD_NET", cid, "2", "p2"])}) + "||" + json.dumps({"padNet": "GND"}) + "|")
    epcb_p = tmp_path / "dc_profile.epcb2"
    epcb_p.write_text("\n".join(epcb_lines) + "\n", encoding="utf-8", newline="\n")

    dc_json = tmp_path / "dc_out.json"
    assert cli_main(["physics", "decoupling", str(epcb_p), "--profile", "jlc-fpc", "--json-out", str(dc_json)]) == 0
    out_fpc = json.loads(capsys.readouterr().out)
    assert out_fpc["substrate"] == "FPC_PI"
    assert out_fpc["board_thickness_mm"] == pytest.approx(0.15)
    assert out_fpc["count"] == 1  # XTAL_P skipped by default!
    assert out_fpc["decoupling_loops"][0]["power_net"] == "+3V3"
    assert json.loads(dc_json.read_text(encoding="utf-8")) == out_fpc

    # Explicit --substrate FR4 --board-thickness 0.8 overrides --profile jlc-fpc
    assert cli_main([
        "physics", "decoupling", str(epcb_p),
        "--profile", "jlc-fpc", "--substrate", "FR4", "--board-thickness", "0.8",
        "--include-signal-nets",
    ]) == 0
    out_ov = json.loads(capsys.readouterr().out)
    assert out_ov["substrate"] == "FR4"
    assert out_ov["board_thickness_mm"] == pytest.approx(0.8)
    assert out_ov["count"] == 2  # +3V3 and XTAL_P

    # MCP analyze_physics includes substrate & board_thickness_mm and supports profile="jlc-fpc"
    mcp = create_mcp_server()
    analyze_fn = mcp._tool_manager._tools["analyze_physics"].fn
    mcp_res = json.loads(analyze_fn(project_path=str(epcb_p), profile="jlc-fpc"))
    assert mcp_res["substrate"] == "FPC_PI"
    assert mcp_res["board_thickness_mm"] == pytest.approx(0.15)
    assert len(mcp_res["decoupling_loops"]) == 1


# ---------------------------------------------------------------------------
# B4. Terminal-aware neck vs dead-end copper sliver distinction
# ---------------------------------------------------------------------------


def test_b4_gnd_islands_sliver_ear_vs_genuine_neck():
    # Main copper body (0..10, 0..10) connected by a narrow 0.18 mm neck (10..11, 4.91..5.09)
    # to a smaller branch (11..13, 4..6) of area 4.0 mm^2.
    main_ring = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0)]
    neck_ring = [(9.9, 4.91), (11.1, 4.91), (11.1, 5.09), (9.9, 5.09), (9.9, 4.91)]
    ear_ring = [(11.0, 4.0), (13.0, 4.0), (13.0, 6.0), (11.0, 6.0), (11.0, 4.0)]

    pour = PourRegion(
        pour_id="gnd_p",
        name="BOT_GND",
        layer_id=2,
        net="GND",
        boundary=[(0.0, 0.0), (13.0, 0.0), (13.0, 10.0), (0.0, 10.0), (0.0, 0.0)],
        filled_polygons=[[main_ring], [neck_ring], [ear_ring]],
    )
    via_main = Via("v_main", "GND", 5.0, 5.0, 0.5, 0.25)

    # Case 1: Dead-end copper ear with 0 vias & 0 pads -> benign sliver_ear (INFO, pseudo_connected=False)
    board_sliver = BoardModel(
        title="GndSliverTest",
        epcb_path="",
        vias=[via_main],
        pours=[pour],
        nets=["GND"],
        bbox=(0.0, 0.0, 15.0, 12.0),
    )
    res_sliver = analyze_net_islands(board_sliver, "GND", layer_id=2, neck_threshold_mm=0.30)
    assert res_sliver.island_count == 1
    isl_s = res_sliver.islands[0]
    assert isl_s.pseudo_connected is False
    assert isl_s.neck_kind == "sliver_ear"
    assert isl_s.minor_subisland_vias == 0
    assert isl_s.minor_subisland_pads == 0
    assert isl_s.minor_subisland_area_mm2 is not None and isl_s.minor_subisland_area_mm2 > 1.0

    rep_sliver = run_checks(board_sliver, select=["geometry.gnd_islands"], run_format_validate=False)
    assert rep_sliver["status"] == "PASS"  # INFO only, NOT WARNING!
    assert rep_sliver["summary"]["warnings"] == 0
    assert len(rep_sliver["findings"]) == 1
    assert rep_sliver["findings"][0]["severity"] == "INFO"
    assert rep_sliver["findings"][0]["metrics"]["code"] == "GND_SLIVER_EAR"

    # Case 2: Place a GND via inside the minor branch -> genuine current-carrying pseudo-connection WARNING!
    board_neck = copy.deepcopy(board_sliver)
    board_neck.vias.append(Via("v_minor", "GND", 12.0, 5.0, 0.5, 0.25))
    res_neck = analyze_net_islands(board_neck, "GND", layer_id=2, neck_threshold_mm=0.30)
    isl_n = res_neck.islands[0]
    assert isl_n.pseudo_connected is True
    assert isl_n.neck_kind == "pseudo_connection"
    assert isl_n.minor_subisland_vias == 1
    assert isl_n.minor_subisland_pads == 0

    rep_neck = run_checks(board_neck, select=["geometry.gnd_islands"], run_format_validate=False)
    assert rep_neck["status"] == "WARN"
    warn_f = [f for f in rep_neck["findings"] if f["severity"] == "WARNING"][0]
    assert warn_f["metrics"]["code"] == "GND_PSEUDO_CONNECTION"
    assert warn_f["metrics"]["minor_subisland_vias"] == 1
    assert warn_f["metrics"]["minor_subisland_pads"] == 0
    assert warn_f["metrics"]["minor_subisland_area_mm2"] > 1.0


# ---------------------------------------------------------------------------
# B5. fpc.stiffener_* float tolerance, L58/L59 parsing + dedup, outer-conformal edge
# ---------------------------------------------------------------------------


def test_b5_fpc_stiffener_tolerance_l58_l59_and_outer_conformal(tmp_path: Path):
    # (b) LAYER_ID_TO_NAME + native L58/L59 parsing & deduplication with L14
    assert LAYER_ID_TO_NAME[58] == "TOP_STIFFENER"
    assert LAYER_ID_TO_NAME[59] == "BOT_STIFFENER"

    # Rectangle 0..1000 mil x 0..500 mil (25.4 x 12.7 mm) on BOTH L14 and L58 (duplicate!)
    # plus a distinct second stiffener on L59 FILL.
    epcb = _write_epcb2(
        tmp_path / "l58_59.epcb2",
        [
            ({"type": "POLY", "id": "s_l14"}, {"layerId": 14, "width": 5, "path": [0, 0, "L", 400, 0, 400, 400, 0, 400, 0, 0]}),
            ({"type": "POLY", "id": "s_l58_dup"}, {"layerId": 58, "width": 5, "path": [0, 400, "L", 400, 400, 400, 0, 0, 0, 0, 400]}),
            ({"type": "FILL", "id": "s_l59_new"}, {"layerId": 59, "path": [[600, 0, "L", 1000, 0, 1000, 400, 600, 400, 600, 0]]}),
        ],
    )
    parsed = parse_eprj3(epcb)
    # L14 and reversed/shifted L58 are deduplicated into 1 outline, plus distinct L59 = 2 outlines total!
    assert len(parsed.stiffener_outlines) == 2

    # (a) & (c) Exact 0.80 mm tolerance + outer-conformal vs internal rigid-to-flex hinge distinction
    # Board outline: [0, 0]..[20, 10]; Stiffener: [0, 0]..[10, 10]
    # Outer conformal edges: x=0, y=0, y=10; Internal hinge edge: x=10.
    def _mk_comp(des: str, cx: float, cy: float, w: float = 0.6, h: float = 0.6) -> tuple[Component, Pad]:
        p = Pad(f"p_{des}", f"c_{des}", des, "1", "N1", 1, cx, cy, "RECT", w, h, 0.0)
        c = Component(f"c_{des}", des, "fp", "R0402", "10k", 1, cx, cy, 0.0, [p], (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
        return c, p

    # R_EXACT: right edge at x = 9.20 -> exact 0.8000 mm from internal edge x=10 -> MUST NOT trigger!
    # R_INNER_CLOSE: right edge at x = 9.45 -> 0.55 mm from internal edge x=10 -> WARNING (internal_transition)
    # R_STRADDLE: crosses x = 10 -> ERROR (STIFFENER_EDGE_STRADDLE)
    # R_OUTER: strictly inside stiffener, left edge at x = 0.30 (0.30 mm from outer board-conformal edge x=0, > 8 mm from x=10) -> INFO (outer_conformal)
    c_exact, p_exact = _mk_comp("R_EXACT", 8.90, 5.0, w=0.60, h=0.60)  # 8.90 + 0.30 = 9.20 -> dist = 0.8000 mm
    c_close, p_close = _mk_comp("R_CLOSE", 9.15, 5.0, w=0.60, h=0.60)  # 9.15 + 0.30 = 9.45 -> dist = 0.55 mm
    c_strad, p_strad = _mk_comp("R_STRAD", 10.0, 5.0, w=0.60, h=0.60)
    c_outer, p_outer = _mk_comp("R_OUTER", 0.60, 5.0, w=0.60, h=0.60)  # 0.60 - 0.30 = 0.30 mm from x=0

    board_fpc = BoardModel(
        title="FpcStiffenerV15",
        epcb_path="",
        components={c.designator: c for c in (c_exact, c_close, c_strad, c_outer)},
        pads=[p_exact, p_close, p_strad, p_outer],
        vias=[
            Via("v_exact", "GND", 9.0, 2.0, outer_diameter=0.40, hole_diameter=0.20),  # edge at 9.20 -> exact 0.80 mm!
            Via("v_outer", "GND", 0.5, 2.0, outer_diameter=0.40, hole_diameter=0.20),  # 0.30 mm from outer x=0 -> INFO!
            Via("v_hinge", "GND", 9.4, 2.0, outer_diameter=0.40, hole_diameter=0.20),  # 0.40 mm from hinge x=10 -> WARN!
        ],
        board_outline=[[(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0), (0.0, 0.0)]],
        stiffener_outlines=[[(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0)]],
        bbox=(0.0, 0.0, 20.0, 10.0),
    )

    viols = analyze_fpc_stiffener_clearances(board_fpc, min_clearance_mm=0.80)
    by_c = {v["component"]: v for v in viols}
    assert "R_EXACT" not in by_c  # exact 0.80 mm float-tolerance pass!
    assert by_c["R_STRAD"]["severity"] == "ERROR" and by_c["R_STRAD"]["code"] == "STIFFENER_EDGE_STRADDLE"
    assert by_c["R_CLOSE"]["severity"] == "WARNING" and by_c["R_CLOSE"]["edge_kind"] == "internal_transition"
    assert by_c["R_OUTER"]["severity"] == "INFO" and by_c["R_OUTER"]["edge_kind"] == "outer_conformal"

    # Legacy opt-in include_outer_conformal=True flags R_OUTER as WARNING
    viols_legacy = find_stiffener_edge_violations(board_fpc, min_clearance_mm=0.80, include_outer_conformal=True)
    by_c_leg = {v["component"]: v for v in viols_legacy}
    assert by_c_leg["R_OUTER"]["severity"] == "WARNING"

    # Via clearance rule also respects exact 0.80 mm tolerance & outer-conformal INFO vs hinge WARNING
    rep_via = run_checks(board_fpc, select=["fpc.stiffener_via_clearance"], run_format_validate=False)
    by_v = {f["metrics"]["via_id"]: f for f in rep_via["findings"]}
    assert "v_exact" not in by_v
    assert by_v["v_hinge"]["severity"] == "WARNING" and by_v["v_hinge"]["metrics"]["edge_kind"] == "internal_transition"
    assert by_v["v_outer"]["severity"] == "INFO" and by_v["v_outer"]["metrics"]["edge_kind"] == "outer_conformal"


# ---------------------------------------------------------------------------
# B6. Actionable provenance fields on geometry.silk_on_pad
# ---------------------------------------------------------------------------


def test_b6_silk_on_pad_provenance(tmp_path: Path):
    # Parse a synthetic .epcb2 with footprint silk POLY (checking source_footprint_uuid propagation)
    epcb_lines = [
        json.dumps({"type": "DOCHEAD", "id": "doc_fp"}) + "||" + json.dumps({"docType": "FOOTPRINT", "uuid": "fp_silk_uuid_123"}) + "|",
        json.dumps({"type": "META", "id": "m_fp"}) + "||" + json.dumps({"title": "FP_SILK"}) + "|",
        json.dumps({"type": "PAD", "id": "pad1"}) + "||" + json.dumps({"num": "1", "layerId": 1, "centerX": 0, "centerY": 0, "defaultPad": {"padType": "RECT", "width": 40, "height": 40}}) + "|",
        json.dumps({"type": "POLY", "id": "silk_p1"}) + "||" + json.dumps({"layerId": 3, "width": 8, "path": [-30, 0, "L", 30, 0]}) + "|",
        json.dumps({"type": "DOCHEAD", "id": "doc_pcb"}) + "||" + json.dumps({"docType": "PCB", "uuid": "pcb_b6"}) + "|",
        json.dumps({"type": "META", "id": "m_pcb"}) + "||" + json.dumps({"title": "SilkProvTest"}) + "|",
        json.dumps({"type": "CANVAS", "id": "can1"}) + "||" + json.dumps({"originX": 0, "originY": 0}) + "|",
        json.dumps({"type": "COMPONENT", "id": "c_u1"}) + "||" + json.dumps({"layerId": 1, "x": 200, "y": 200, "angle": 0, "attrs": {"Designator": "U1", "Footprint": "fp_silk_uuid_123"}}) + "|",
    ]
    epcb_p = tmp_path / "silk_prov.epcb2"
    epcb_p.write_text("\n".join(epcb_lines) + "\n", encoding="utf-8", newline="\n")
    parsed = parse_eprj3(epcb_p)
    fp_polys = [pl for pl in parsed.polys if pl.source_component == "U1"]
    assert len(fp_polys) == 1
    assert fp_polys[0].source_footprint_uuid == "fp_silk_uuid_123"

    # Build a synthetic board covering ALL 6 origins + cross-component provenance
    pads = [
        Pad("p_u1", "c_u1", "U1", "1", "N1", 1, 5.0, 5.0, "RECT", 1.0, 1.0, 0.0),
        Pad("p_u2", "c_u2", "U2", "1", "N2", 1, 10.0, 5.0, "RECT", 1.0, 1.0, 0.0),
        Pad("p_u3", "c_u3", "U3", "1", "N3", 1, 15.0, 5.0, "RECT", 1.0, 1.0, 0.0),
        Pad("p_u4", "c_u4", "U4", "1", "N4", 1, 20.0, 5.0, "RECT", 1.0, 1.0, 0.0),
        Pad("p_u5", "c_u5", "U5", "1", "N5", 1, 25.0, 5.0, "RECT", 1.0, 1.0, 0.0),
        Pad("p_u6", "c_u6", "U6", "1", "N6", 1, 30.0, 5.0, "RECT", 1.0, 1.0, 0.0),
    ]
    board = BoardModel(
        title="AllSilkOrigins",
        epcb_path="",
        components={
            p.designator: Component(p.component_id, p.designator, f"uuid_{p.designator}", "FP", "IC", 1, p.cx, p.cy, 0.0, [p], (p.cx - 0.5, p.cy - 0.5, p.cx + 0.5, p.cy + 0.5))
            for p in pads
        },
        pads=pads,
        polys=[
            # Footprint stroke from R9 overlapping U1.1 (cross-component!)
            PolyStroke("c_r9:sp1", 3, "", 0.15, [(4.5, 5.0), (5.5, 5.0)], source_component="R9", source_footprint_uuid="fp_r9_uuid"),
            # Board-level stroke overlapping U2.1
            PolyStroke("brd_sp2", 3, "", 0.20, [(9.5, 5.0), (10.5, 5.0)]),
        ],
        fills=[
            # Footprint fill overlapping U3.1
            FillPolygon("c_u3:sf1", 3, "", [[(14.7, 4.7), (15.3, 4.7), (15.3, 5.3), (14.7, 5.3), (14.7, 4.7)]], source_component="U3", source_footprint_uuid="fp_u3_uuid"),
            # Board-level fill overlapping U4.1
            FillPolygon("brd_sf2", 3, "", [[(19.7, 4.7), (20.3, 4.7), (20.3, 5.3), (19.7, 5.3), (19.7, 4.7)]]),
        ],
        texts=[
            # Designator text overlapping U5.1
            TextItem("attr_u5", 3, "U5", 24.6, 4.7, 0.8, 0.12, angle=0.0, parent_component="U5", key="Designator", visible=True),
            # Board text overlapping U6.1
            TextItem("str_logo", 3, "REV1", 29.6, 4.7, 0.8, 0.12, angle=0.0, parent_component="", key="", visible=True),
        ],
        bbox=(0.0, 0.0, 35.0, 10.0),
    )

    rep = run_checks(board, select=["geometry.silk_on_pad"], run_format_validate=False)
    by_pad = {f["metrics"]["pad"]: f for f in rep["findings"]}
    assert set(by_pad.keys()) == {"U1.1", "U2.1", "U3.1", "U4.1", "U5.1", "U6.1"}

    m1 = by_pad["U1.1"]["metrics"]
    assert m1["origin"] == "footprint_stroke"
    assert m1["primitive_id"] == "c_r9:sp1"
    assert m1["footprint_uuid"] == "fp_r9_uuid"
    assert m1["stroke_width_mm"] == pytest.approx(0.15)
    assert m1["component"] == "U1" and m1["source_component"] == "R9"
    assert by_pad["U1.1"]["component"] == "U1"  # B7 top-level component!

    assert by_pad["U2.1"]["metrics"]["origin"] == "board_stroke"
    assert by_pad["U2.1"]["metrics"]["stroke_width_mm"] == pytest.approx(0.20)
    assert "footprint_uuid" not in by_pad["U2.1"]["metrics"]

    assert by_pad["U3.1"]["metrics"]["origin"] == "footprint_fill"
    assert by_pad["U3.1"]["metrics"]["footprint_uuid"] == "fp_u3_uuid"
    assert by_pad["U4.1"]["metrics"]["origin"] == "board_fill"
    assert by_pad["U5.1"]["metrics"]["origin"] == "designator_text"
    assert by_pad["U6.1"]["metrics"]["origin"] == "board_text"


# ---------------------------------------------------------------------------
# B7. Universal --json-out (UTF-8 no BOM) & unified check JSON schema
# ---------------------------------------------------------------------------


def test_b7_universal_json_out_and_unified_check_schema(tmp_path: Path, capsys):
    # Finding.to_dict() top-level component
    f_comp = Finding(rule_id="test.r", severity="WARNING", message="msg", metrics={"component": "U7", "code": "X"})
    fd = f_comp.to_dict()
    assert fd["component"] == "U7" and fd["metrics"]["component"] == "U7"

    # Build a small runnable synthetic .epcb2
    epcb = _write_epcb2(
        tmp_path / "cli_jsonout.epcb2",
        [
            ({"type": "PAD", "id": "p1"}, {"layerId": 1, "netName": "VBUS", "centerX": 100, "centerY": 100, "defaultPad": {"padType": "RECT", "width": 40, "height": 40}}),
            ({"type": "PAD", "id": "p2"}, {"layerId": 1, "netName": "VBUS", "centerX": 400, "centerY": 100, "defaultPad": {"padType": "RECT", "width": 40, "height": 40}}),
            ({"type": "LINE", "id": "l_vbus"}, {"layerId": 1, "netName": "VBUS", "startX": 100, "startY": 100, "endX": 400, "endY": 100, "width": 30}),
            ({"type": "LINE", "id": "l_sig"}, {"layerId": 1, "netName": "CLK", "startX": 100, "startY": 200, "endX": 400, "endY": 200, "width": 10}),
            ({"type": "FILL", "id": "f_gnd"}, {"layerId": 2, "netName": "GND", "path": [[0, 0, "L", 500, 0, 500, 300, 0, 300, 0, 0]]}),
        ],
    )

    def _assert_utf8_no_bom(p: Path) -> dict:
        raw = p.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"Unexpected UTF-8 BOM in {p}"
        return json.loads(raw.decode("utf-8"))

    # 1. summary --json-out
    j_sum = tmp_path / "summary.json"
    assert cli_main(["summary", str(epcb), "--json-out", str(j_sum)]) == 0
    capsys.readouterr()
    assert _assert_utf8_no_bom(j_sum)["title"] == "V15SyntheticBoard"

    # 2. slice --json-out
    j_sl = tmp_path / "slice.json"
    assert cli_main(["slice", str(epcb), "--net", "VBUS", "--json-out", str(j_sl)]) == 0
    capsys.readouterr()
    assert _assert_utf8_no_bom(j_sl)["focus"] == "net:VBUS"

    # 3. check --json-out + --out-dir unified check_report.json (both checks & rules)
    j_chk = tmp_path / "check_out.json"
    chk_dir = tmp_path / "chk_dir"
    rc = cli_main(["check", str(epcb), "--no-format-validate", "--out-dir", str(chk_dir), "--json-out", str(j_chk)])
    assert rc in (0, 2)
    capsys.readouterr()
    assert "rules" in _assert_utf8_no_bom(j_chk)
    disk_report = _assert_utf8_no_bom(chk_dir / "check_report.json")
    assert "checks" in disk_report and "rules" in disk_report
    assert disk_report["rules"] == summarize_check_report(disk_report)["rules"]

    # 4. diff --json-out
    j_diff = tmp_path / "diff_out.json"
    assert cli_main(["diff", str(epcb), str(epcb), "--json-out", str(j_diff)]) == 0
    capsys.readouterr()
    assert _assert_utf8_no_bom(j_diff)["has_changes"] is False

    # 5. physics return-path --json-out
    j_rp = tmp_path / "rp_out.json"
    rc_rp = cli_main(["physics", "return-path", str(epcb), "--signal", "CLK", "--ref", "GND", "--json-out", str(j_rp)])
    assert rc_rp in (0, 2)
    capsys.readouterr()
    assert _assert_utf8_no_bom(j_rp)["signal_net"] == "CLK"

    # 6. physics decoupling --json-out
    j_dc = tmp_path / "dc_out.json"
    assert cli_main(["physics", "decoupling", str(epcb), "--json-out", str(j_dc)]) == 0
    capsys.readouterr()
    dc_data = _assert_utf8_no_bom(j_dc)
    assert "substrate" in dc_data and "board_thickness_mm" in dc_data

    # 7. physics sweep-copper --json-out
    j_sw = tmp_path / "sw_out.json"
    assert cli_main([
        "physics", "sweep-copper", str(epcb),
        "--net", "VBUS", "--coppers", "1oz,2oz", "--pitch", "0.5", "--json-out", str(j_sw),
    ]) == 0
    capsys.readouterr()
    assert len(_assert_utf8_no_bom(j_sw)["sweep"]) == 2


# ---------------------------------------------------------------------------
# B8. Self-documenting rule measurement_basis & check --explain
# ---------------------------------------------------------------------------


def test_b8_rule_measurement_basis_and_explain_cli(tmp_path: Path, capsys):
    # Every built-in rule must carry a concise non-empty measurement_basis
    all_specs = DEFAULT_REGISTRY.list_rules()
    assert len(all_specs) >= 18
    for spec in all_specs:
        assert spec.measurement_basis.strip(), f"Rule '{spec.id}' missing measurement_basis"

    # check --list-rules includes measurement_basis on every rule
    assert cli_main(["check", "--list-rules"]) == 0
    list_out = json.loads(capsys.readouterr().out)
    assert all(r.get("measurement_basis") for r in list_out["rules"])

    # check --explain <rule_id> outputs full metadata, default_params, measurement_basis & profiles
    j_exp = tmp_path / "explain.json"
    assert cli_main(["check", "--explain", "geometry.gnd_islands", "--json-out", str(j_exp)]) == 0
    exp_out = json.loads(capsys.readouterr().out)
    assert exp_out["id"] == "geometry.gnd_islands"
    assert "neck_threshold_mm" in exp_out["default_params"]
    assert "erosion" in exp_out["measurement_basis"].lower()
    assert "universal" in exp_out["profiles"] and exp_out["profiles"]["universal"]["enabled"] is True
    assert json.loads(j_exp.read_text(encoding="utf-8")) == exp_out

    # fpc.stiffener_component_clearance enabled in jlc-fpc but disabled in universal
    assert cli_main(["check", "--explain", "fpc.stiffener_component_clearance"]) == 0
    exp_fpc = json.loads(capsys.readouterr().out)
    assert exp_fpc["profiles"]["universal"]["enabled"] is False
    assert exp_fpc["profiles"]["jlc-fpc"]["enabled"] is True

    # Unknown rule_id exits cleanly with code 1
    assert cli_main(["check", "--explain", "nonexistent.rule_id"]) == 1
    assert "unknown rule_id" in capsys.readouterr().err
