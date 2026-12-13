"""Comprehensive synthetic & public-fixture tests for v1.6 Universal Merged Enhancement Pack.

Covers all 4 merged enhancements with 0 new CLI subcommands and 0 new MCP tools:
  1. Spatial truth queries in `slice` (`--refs`, `--at`/`--radius`, `--layer`, rotated pad `bbox_mm`)
     + deterministic `island_blockers` in `analyze_net_islands` & `geometry.gnd_islands`
  2. 3D via-stitched auxiliary GND awareness vs dead copper in `geometry.gnd_islands`
     + real Gerber `GBO` silkscreen symmetry & `GBS`/`GTS` via-tenting stats/unexpected opening
  3. `physics decoupling -o <png>` visual path overlay (CLI + MCP)
     + lightweight `diff --gate` CI regression gate (auto-check & `--check-a`/`--check-b`, exit 1/0)
  4. Lightweight `.esch2` read-only semantic extraction (`value`, `mpn`, `pin_names`, `pad.pin_name`)
     feeding `slice_board`, `ir-drop` `_sink_tier`, and `contact_sheet` tile metadata.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from eprj3_lens.analysis import analyze_net_islands
from eprj3_lens.cli import build_parser, main as cli_main
from eprj3_lens.diff import diff_boards
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.models import (
    BoardModel,
    Component,
    DesignRules,
    FabPack,
    FillPolygon,
    Pad,
    PourRegion,
    TextItem,
    Track,
    Via,
)
from eprj3_lens.parsers import parse_eprj3, parse_gerber_text
from eprj3_lens.physics import StackupConfig, evaluate_all_decoupling_loops
from eprj3_lens.physics.ir_solver import _sink_tier
from eprj3_lens.renderer import ContactSheetOptions, render_contact_sheet
from eprj3_lens.rules import run_checks
from eprj3_lens.spatial import slice_board

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE4_BEFORE = REPO_ROOT / "examples" / "case4_physics_ir_thermal_return_path" / "before" / "case4_before"


def _write_jsonl_doc(path: Path, records: list[tuple[dict, dict]]) -> Path:
    lines = [json.dumps(h, ensure_ascii=False) + "||" + json.dumps(b, ensure_ascii=False) + "|" for h, b in records]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


def _make_minimal_epcb2(
    path: Path,
    *,
    with_via_in_pad: bool = False,
    device_name: str = "RES_0402",
) -> Path:
    fp_uuid = "fp_r0402_v16"
    recs: list[tuple[dict, dict]] = [
        ({"type": "DOCHEAD", "id": "doc_fp"}, {"docType": "FOOTPRINT", "uuid": fp_uuid}),
        ({"type": "META", "id": "meta_fp"}, {"title": "R0402"}),
        (
            {"type": "PAD", "id": "p1"},
            {
                "num": "1",
                "layerId": 1,
                "centerX": -20.0,
                "centerY": 0.0,
                "padAngle": 0.0,
                "defaultPad": {"padType": "RECT", "width": 24.0, "height": 28.0},
            },
        ),
        (
            {"type": "PAD", "id": "p2"},
            {
                "num": "2",
                "layerId": 1,
                "centerX": 20.0,
                "centerY": 0.0,
                "padAngle": 0.0,
                "defaultPad": {"padType": "RECT", "width": 24.0, "height": 28.0},
            },
        ),
        ({"type": "DOCHEAD", "id": "doc_pcb"}, {"docType": "PCB", "uuid": "pcb_v16"}),
        ({"type": "META", "id": "meta_pcb"}, {"title": "V16SyntheticBoard"}),
        ({"type": "CANVAS", "id": "can_1"}, {"originX": 0, "originY": 0}),
        (
            {"type": "POLY", "id": "outline_1"},
            {"layerId": 11, "width": 4.0, "path": [0, 0, "L", 800, 0, 800, 400, 0, 400, 0, 0]},
        ),
        (
            {"type": "COMPONENT", "id": "comp_r1"},
            {"layerId": 1, "x": 200.0, "y": 200.0, "angle": 0.0, "attrs": {"Designator": "R1", "Footprint": fp_uuid, "Name": device_name}},
        ),
        ({"type": "PAD_NET", "id": '["PAD_NET","comp_r1","1","p1"]'}, {"padNet": "VBUS"}),
        ({"type": "PAD_NET", "id": '["PAD_NET","comp_r1","2","p2"]'}, {"padNet": "GND"}),
    ]
    if with_via_in_pad:
        # Place via drill directly inside R1 pad 1 at (200 - 20 = 180 mil, 200 mil)
        recs.append(
            (
                {"type": "VIA", "id": "via_bad_1"},
                {"netName": "VBUS", "centerX": 180.0, "centerY": 200.0, "viaDiameter": 18.0, "holeDiameter": 10.0},
            )
        )
    return _write_jsonl_doc(path, recs)


# ---------------------------------------------------------------------------
# 0. Surface-Area Discipline: 0 new CLI subcommands, 0 new MCP tools
# ---------------------------------------------------------------------------


def test_v16_zero_new_cli_subcommands_and_zero_new_mcp_tools():
    parser = build_parser()
    top_choices = set()
    phy_choices = set()
    for act in parser._subparsers._actions:
        if hasattr(act, "choices") and isinstance(act.choices, dict):
            top_choices = set(act.choices.keys())
            if "physics" in act.choices:
                for p_act in act.choices["physics"]._subparsers._actions:
                    if hasattr(p_act, "choices") and isinstance(p_act.choices, dict):
                        phy_choices = set(p_act.choices.keys())
    assert top_choices == {"summary", "slice", "view", "check", "verify", "diff", "workbench", "physics", "mcp"}
    assert phy_choices == {"ir-drop", "return-path", "decoupling", "sweep-copper"}

    mcp = create_mcp_server()
    tools = set(mcp._tool_manager._tools.keys())
    assert tools == {
        "inspect_board_summary",
        "slice_region",
        "render_view",
        "run_checks",
        "generate_workbench",
        "analyze_physics",
        "diff_revisions",
    }


# ---------------------------------------------------------------------------
# 1a. Spatial Truth Queries in `slice` (`--refs`, `--at`/`--radius`, `--layer`, rotated pad `bbox_mm`)
# ---------------------------------------------------------------------------


def test_v16_1a_slice_refs_at_layer_and_rotated_pad_bbox(tmp_path: Path, capsys):
    # U1 has a 90-deg rotated pad: width=2.0, height=0.6, angle=90 -> rotated bbox should be ~0.6 wide x 2.0 tall!
    pad_u1_1 = Pad("p_u1_1", "c_u1", "U1", "1", "VIN", 1, 5.0, 5.0, "RECT", 2.0, 0.6, 90.0, pin_name="VIN")
    pad_u1_pth = Pad("p_u1_2", "c_u1", "U1", "2", "GND", 12, 6.2, 5.0, "ELLIPSE", 1.2, 1.2, 0.0, hole_diameter=0.6, pin_name="GND")
    pad_u3 = Pad("p_u3_1", "c_u3", "U3", "1", "SDA", 2, 25.0, 15.0, "RECT", 0.8, 0.8, 0.0)
    pad_c27 = Pad("p_c27_1", "c_c27", "C27", "1", "VIN", 1, 35.0, 5.0, "RECT", 0.6, 0.6, 0.0)

    board = BoardModel(
        title="SliceV16Board",
        epcb_path="",
        components={
            "U1": Component("c_u1", "U1", "fp_u1", "QFN", "REG", 1, 5.5, 5.0, 90.0, [pad_u1_1, pad_u1_pth], (4.5, 4.0, 6.8, 6.0), value="3.3V", mpn="ME6217"),
            "U3": Component("c_u3", "U3", "fp_u3", "SOIC", "MCU", 2, 25.0, 15.0, 0.0, [pad_u3], (24.5, 14.5, 25.5, 15.5)),
            "C27": Component("c_c27", "C27", "fp_c", "C0402", "CAP", 1, 35.0, 5.0, 0.0, [pad_c27], (34.5, 4.5, 35.5, 5.5), value="100nF"),
        },
        pads=[pad_u1_1, pad_u1_pth, pad_u3, pad_c27],
        tracks=[
            Track("t_l1", 1, "VIN", 5.0, 5.0, 7.0, 5.0, 0.3),
            Track("t_l2", 2, "GND", 5.0, 5.0, 7.0, 5.0, 0.4),
        ],
        vias=[Via("v1", "GND", 5.8, 5.0, 0.5, 0.3)],
        fills=[
            FillPolygon("f_l1", 1, "VIN", [[(4.8, 4.8), (5.2, 4.8), (5.2, 5.2), (4.8, 5.2), (4.8, 4.8)]]),
            FillPolygon("f_l2", 2, "GND", [[(4.8, 4.8), (5.2, 4.8), (5.2, 5.2), (4.8, 5.2), (4.8, 4.8)]]),
        ],
        pours=[
            PourRegion("pour_l2", "GND_L2", 2, "GND", [(0, 0), (40, 0), (40, 20), (0, 20), (0, 0)]),
        ],
        texts=[
            TextItem("tx_l3", 3, "U1", 5.0, 6.2, 0.8, 0.15, 0.0, "U1", "Designator", True),
            TextItem("tx_l4", 4, "B1", 5.0, 6.2, 0.8, 0.15, 0.0, "U1", "Designator", True),
        ],
        bbox=(0.0, 0.0, 40.0, 20.0),
    )

    # 1. Batch --refs lookup (returns strictly U1 & C27, not U3 in the middle!)
    sl_refs = slice_board(board, refs=["U1", "C27"])
    assert [c["designator"] for c in sl_refs["components"]] == ["C27", "U1"]
    u1_comp = next(c for c in sl_refs["components"] if c["designator"] == "U1")
    assert u1_comp["value"] == "3.3V"
    assert u1_comp["mpn"] == "ME6217"

    # Verify rotated board-space bbox_mm and pin_name on pad U1.1
    u1_p1 = next(p for p in sl_refs["pads"] if p["designator"] == "U1" and p["pin"] == "1")
    assert u1_p1["pin_name"] == "VIN"
    bb = u1_p1["bbox_mm"]
    assert (bb[2] - bb[0]) == pytest.approx(0.6, abs=0.02)
    assert (bb[3] - bb[1]) == pytest.approx(2.0, abs=0.02)

    # 2. Radial --at X,Y --radius R query
    sl_at = slice_board(board, at_xy_mm=(5.5, 5.0), radius_mm=1.5)
    assert [c["designator"] for c in sl_at["components"]] == ["U1"]
    assert len(sl_at["vias"]) == 1
    assert sl_at["focus"].startswith("at(5.500,5.000,r=1.500mm)")

    # 3. Layer filter --layer 2: keeps L2 tracks/fills/pours + retains vias & multi-layer PTH pad (L12), drops L1 SMD pad & L1 track & L3/L4 silk
    sl_l2 = slice_board(board, at_xy_mm=(5.5, 5.0), radius_mm=2.0, layer_id=2)
    assert sl_l2["layer_filter"] == 2
    assert {t["layer_id"] for t in sl_l2["tracks_by_net_layer"]} == {2}
    assert len(sl_l2["vias"]) == 1
    assert [p["pin"] for p in sl_l2["pads"]] == ["2"]  # PTH pad retained, L1 SMD pad filtered out
    assert list(sl_l2["fills_by_layer"].keys()) == ["L2:BOT_COPPER"]
    assert len(sl_l2["pours"]) == 1 and sl_l2["pours"][0]["layer_id"] == 2
    assert sl_l2["silkscreen_texts"] == []

    # Silk layer filter --layer 3: keeps L3 text only, drops L4 text, copper tracks, vias
    sl_l3 = slice_board(board, at_xy_mm=(5.5, 5.0), radius_mm=2.0, layer_id=3)
    assert [t["text"] for t in sl_l3["silkscreen_texts"]] == ["U1"]
    assert sl_l3["tracks_by_net_layer"] == []
    assert sl_l3["vias"] == []

    # 4. CLI & MCP smoke on real file
    epcb = _make_minimal_epcb2(tmp_path / "slice_cli.epcb2")
    out_json = tmp_path / "slice_out.json"
    rc = cli_main(["slice", str(epcb), "--refs", "R1", "--layer", "1", "--json-out", str(out_json)])
    assert rc == 0
    capsys.readouterr()
    cli_data = json.loads(out_json.read_text(encoding="utf-8"))
    assert [c["designator"] for c in cli_data["components"]] == ["R1"]
    assert all("bbox_mm" in p for p in cli_data["pads"])

    mcp = create_mcp_server()
    slice_tool = mcp._tool_manager._tools["slice_region"].fn
    mcp_res = json.loads(slice_tool(str(epcb), at_xy_mm=[5.08, 5.08], radius_mm=1.5, layer_id=1))
    assert mcp_res["layer_filter"] == 1
    assert len(mcp_res["components"]) == 1


# ---------------------------------------------------------------------------
# 1b. Deterministic `island_blockers` in `analyze_net_islands` & `geometry.gnd_islands`
# ---------------------------------------------------------------------------


def test_v16_1b_island_blockers_split_and_bottleneck():
    # Two disconnected L2 GND islands at x=[0,8] and x=[10,18] sliced by L2 track SPI_CLK along x=9
    isl_left = [(0.0, 0.0), (8.0, 0.0), (8.0, 10.0), (0.0, 10.0), (0.0, 0.0)]
    isl_right = [(10.0, 0.0), (18.0, 0.0), (18.0, 10.0), (10.0, 10.0), (10.0, 0.0)]
    board_split = BoardModel(
        title="SplitBlockerBoard",
        epcb_path="",
        pours=[PourRegion("p_gnd", "GND_L2", 2, "GND", [(0, 0), (18, 0), (18, 10), (0, 10), (0, 0)], [[isl_left], [isl_right]])],
        tracks=[
            Track("tr_slice_spi", 2, "SPI_CLK", 9.0, 0.5, 9.0, 9.5, 0.25),
            Track("tr_other_layer", 1, "VBUS", 9.0, 0.5, 9.0, 9.5, 0.50),
            Track("tr_far_away", 2, "UART_TX", 17.5, 0.5, 17.5, 9.5, 0.25),
        ],
        vias=[Via("via_slice_sig", "USB_DP", 9.0, 5.0, 0.5, 0.3)],
        bbox=(0.0, 0.0, 18.0, 10.0),
    )
    res = analyze_net_islands(board_split, net_name="GND", layer_id=2)
    assert res.island_count == 2
    assert len(res.island_blockers) >= 1
    blocker_ids = [b["primitive_id"] for b in res.island_blockers]
    assert "tr_slice_spi" in blocker_ids
    assert "tr_other_layer" not in blocker_ids
    assert "tr_far_away" not in blocker_ids
    top_b = res.island_blockers[0]
    assert top_b["net"] in ("SPI_CLK", "USB_DP")
    assert top_b["layer_id"] == 2
    assert top_b["crosses_bridge"] is True

    rep = run_checks(board_split, select=["geometry.gnd_islands"], run_format_validate=False)
    frag_f = [f for f in rep["findings"] if f["metrics"].get("code") == "GND_FRAGMENTED_ISLANDS"][0]
    assert frag_f["severity"] == "ERROR"
    assert any(b["primitive_id"] == "tr_slice_spi" for b in frag_f["metrics"]["island_blockers"])

    # Narrow neck bottleneck pinched by a nearby non-net track on L2
    dumbbell = [
        (0.0, 0.0), (8.0, 0.0), (8.0, 4.92), (10.0, 4.92), (10.0, 0.0),
        (18.0, 0.0), (18.0, 10.0), (10.0, 10.0), (10.0, 5.08), (8.0, 5.08),
        (8.0, 10.0), (0.0, 10.0), (0.0, 0.0),
    ]
    board_neck = BoardModel(
        title="NeckBlockerBoard",
        epcb_path="",
        pours=[PourRegion("p_neck", "GND_L2", 2, "GND", [(0, 0), (18, 0), (18, 10), (0, 10), (0, 0)], [[dumbbell]])],
        vias=[
            Via("v_g1", "GND", 4.0, 5.0, 0.5, 0.3),
            Via("v_g2", "GND", 14.0, 5.0, 0.5, 0.3),
        ],
        tracks=[Track("tr_pinch", 2, "I2C_SCL", 9.0, 5.5, 9.0, 9.0, 0.2)],
        bbox=(0.0, 0.0, 18.0, 10.0),
    )
    rep_neck = run_checks(board_neck, select=["geometry.gnd_islands"], run_format_validate=False)
    neck_f = [f for f in rep_neck["findings"] if f["metrics"].get("code") == "GND_PSEUDO_CONNECTION"][0]
    assert neck_f["severity"] == "WARNING"
    assert any(b["primitive_id"] == "tr_pinch" for b in neck_f["metrics"]["island_blockers"])


# ---------------------------------------------------------------------------
# 2a. 3D Via-Stitched Auxiliary GND vs Floating Dead Copper
# ---------------------------------------------------------------------------


def test_v16_2a_gnd_3d_via_stitched_auxiliary_vs_dead_copper():
    l2_full = [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0), (0.0, 0.0)]
    l1_left = [(1.0, 1.0), (8.0, 1.0), (8.0, 9.0), (1.0, 9.0), (1.0, 1.0)]
    l1_right = [(12.0, 1.0), (19.0, 1.0), (19.0, 9.0), (12.0, 9.0), (12.0, 1.0)]

    # Case A: Both L1 auxiliary islands stitched to unbroken L2 GND plane via GND vias -> INFO!
    board_stitched = BoardModel(
        title="StitchedAuxGND",
        epcb_path="",
        pours=[
            PourRegion("p_l2", "GND_L2", 2, "GND", l2_full, [[l2_full]]),
            PourRegion("p_l1", "GND_L1", 1, "GND", l2_full, [[l1_left], [l1_right]]),
        ],
        vias=[
            Via("v_stitch_1", "GND", 4.0, 5.0, 0.5, 0.3),
            Via("v_stitch_2", "GND", 15.0, 5.0, 0.5, 0.3),
            Via("v_stitch_3", "GND", 16.0, 5.0, 0.5, 0.3),
        ],
        bbox=(0.0, 0.0, 20.0, 10.0),
    )
    rep_stitched = run_checks(board_stitched, select=["geometry.gnd_islands"], run_format_validate=False)
    assert rep_stitched["summary"]["errors"] == 0
    assert rep_stitched["summary"]["warnings"] == 0
    assert len(rep_stitched["findings"]) == 1
    f_info = rep_stitched["findings"][0]
    assert f_info["severity"] == "INFO"
    assert f_info["metrics"]["stitched_to_primary_plane"] is True
    assert f_info["metrics"]["via_stitched_count"] == 3
    assert f_info["metrics"]["primary_plane_layer_id"] == 2

    # Case B: Island #2 on L1 has 0 vias and 0 pads (true floating dead copper) -> stays WARNING!
    board_dead = BoardModel(
        title="DeadCopperAuxGND",
        epcb_path="",
        pours=[
            PourRegion("p_l2", "GND_L2", 2, "GND", l2_full, [[l2_full]]),
            PourRegion("p_l1", "GND_L1", 1, "GND", l2_full, [[l1_left], [l1_right]]),
        ],
        vias=[Via("v_stitch_1", "GND", 4.0, 5.0, 0.5, 0.3)],  # island 2 has 0 vias & 0 pads!
        bbox=(0.0, 0.0, 20.0, 10.0),
    )
    rep_dead = run_checks(board_dead, select=["geometry.gnd_islands"], run_format_validate=False)
    assert rep_dead["summary"]["warnings"] == 1
    f_warn = rep_dead["findings"][0]
    assert f_warn["severity"] == "WARNING"
    assert f_warn["metrics"]["stitched_to_primary_plane"] is False
    assert len(f_warn["metrics"]["dead_copper_island_ids"]) == 1


# ---------------------------------------------------------------------------
# 2b. Real Gerber Symmetry: GBO Bottom Silkscreen + GBS/GTS Via Tenting
# ---------------------------------------------------------------------------


def test_v16_2b_gerber_gbo_symmetry_and_via_tenting():
    pad_bot = Pad("pb1", "c_r2", "R2", "1", "VCC", 2, 10.0, 5.0, "RECT", 1.0, 1.0, 0.0)
    via_tented = Via("v_tented", "GND", 5.0, 5.0, 0.6, 0.3, top_solder_expansion=-25.4, bot_solder_expansion=-25.4)
    via_untented = Via("v_open", "VCC", 15.0, 5.0, 0.6, 0.3, top_solder_expansion=0.05, bot_solder_expansion=0.05)

    board = BoardModel(
        title="GerberSymmetryBoard",
        epcb_path="",
        components={"R2": Component("c_r2", "R2", "fp_r", "R0603", "RES", 2, 10.0, 5.0, 0.0, [pad_bot], (9.5, 4.5, 10.5, 5.5))},
        pads=[pad_bot],
        vias=[via_tented, via_untented],
        board_outline=[[(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0), (0.0, 0.0)]],
        design_rules=DesignRules(solder_via_top_expan_mm=-25.4, solder_via_bot_expan_mm=-25.4),
        bbox=(0.0, 0.0, 20.0, 10.0),
    )

    # 1. Clean GBS: opens pad_bot (10,5) and intentionally untented via_untented (15,5); tents via_tented (5,5)
    gbs_clean = (
        "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.70*%\n"
        "G36*\nG01X945000Y445000D02*\nX1055000Y445000D01*\nX1055000Y555000D01*\nX945000Y555000D01*\nX945000Y445000D01*\nG37*\n"
        "G54D10*\nX1500000Y500000D03*\n"
        "M02*\n"
    )
    # GBO silkscreen stroke overlaps pad_bot GBS opening AND protrudes past x=20 board outline!
    gbo_bad = (
        "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.15*%\nG54D10*\n"
        "G01X950000Y500000D02*\nX1050000Y500000D01*\n"
        "G01X1950000Y500000D02*\nX2200000Y500000D01*\n"
        "M02*\n"
    )
    fab_clean_vias = FabPack(
        source_path="sym.zip",
        gerbers={
            "GBS": parse_gerber_text(gbs_clean, "Gerber_BottomSolderMaskLayer.GBS"),
            "GBO": parse_gerber_text(gbo_bad, "Gerber_BottomSilkscreenLayer.GBO"),
        },
    )

    rep1 = run_checks(
        board,
        fab=fab_clean_vias,
        select=["gerber.solder_mask_bottom", "gerber.silk_gto_defects"],
        run_format_validate=False,
    )
    # Intentionally untented via produces 0 warnings; deterministic stats are recorded!
    gbs_check = rep1["checks"]["gerber.solder_mask_bottom"]
    assert gbs_check["status"] == "PASS"
    assert gbs_check["stats"]["tented_vias"] == 1
    assert gbs_check["stats"]["untented_vias"] == 1
    assert gbs_check["stats"]["via_tented_pct"] == pytest.approx(50.0, abs=0.1)

    # GBO findings are detected and tagged with gerber_role="GBO"
    silk_findings = [f for f in rep1["findings"] if f["rule_id"] == "gerber.silk_gto_defects"]
    assert len(silk_findings) == 2
    assert all(f["metrics"]["gerber_role"] == "GBO" for f in silk_findings)
    assert {f["metrics"]["code"] for f in silk_findings} == {
        "GERBER_GBO_ON_GBS_OPENING",
        "GERBER_GBO_OUTSIDE_OUTLINE",
    }

    # 2. Bad GBS: unexpectedly opens explicitly tented via at (5, 5) -> WARNING!
    gbs_unexpected = gbs_clean.replace("M02*", "X500000Y500000D03*\nM02*")
    fab_bad_via = FabPack(
        source_path="sym_bad.zip",
        gerbers={"GBS": parse_gerber_text(gbs_unexpected, "Gerber_BottomSolderMaskLayer.GBS")},
    )
    rep2 = run_checks(board, fab=fab_bad_via, select=["gerber.solder_mask_bottom"], run_format_validate=False)
    assert rep2["summary"]["warnings"] == 1
    assert rep2["findings"][0]["metrics"]["code"] == "GERBER_TENTED_VIA_UNEXPECTED_OPENING"
    assert rep2["findings"][0]["metrics"]["via_id"] == "v_tented"
    assert rep2["checks"]["gerber.solder_mask_bottom"]["stats"]["tented_vias"] == 0
    assert rep2["checks"]["gerber.solder_mask_bottom"]["stats"]["untented_vias"] == 2


# ---------------------------------------------------------------------------
# 3a. `physics decoupling -o <png>` Visualization (CLI + MCP)
# ---------------------------------------------------------------------------


def test_v16_3a_physics_decoupling_visual_overlay_cli_and_mcp(tmp_path: Path, capsys):
    board = parse_eprj3(CASE4_BEFORE)
    dcs = evaluate_all_decoupling_loops(board, StackupConfig.from_copper("1oz", "FR4"))
    by_cap = {d.cap_ref: d for d in dcs}
    assert len(by_cap["C2"].power_path_pts_mm) >= 2
    assert len(by_cap["C2"].gnd_path_pts_mm) >= 2
    assert by_cap["C1"].power_path_pts_mm and not by_cap["C1"].gnd_path_pts_mm
    # Summary JSON stays compact (no verbose polyline arrays)
    summary = by_cap["C2"].to_summary_dict()
    assert "power_path_pts_mm" not in summary

    png_cli = tmp_path / "decoupling_cli.png"
    json_cli = tmp_path / "decoupling_cli.json"
    rc = cli_main(["physics", "decoupling", str(CASE4_BEFORE), "-o", str(png_cli), "--json-out", str(json_cli)])
    assert rc == 0
    capsys.readouterr()
    assert png_cli.is_file() and png_cli.stat().st_size > 5000
    with Image.open(png_cli) as im:
        assert im.width >= 600 and im.height >= 400
    payload = json.loads(json_cli.read_text(encoding="utf-8"))
    assert payload["overlay_png"] == str(png_cli)

    # MCP analyze_physics with output_path
    png_mcp = tmp_path / "decoupling_mcp.png"
    mcp = create_mcp_server()
    phy_tool = mcp._tool_manager._tools["analyze_physics"].fn
    mcp_out = json.loads(phy_tool(str(CASE4_BEFORE), include_decoupling=True, output_path=str(png_mcp)))
    assert mcp_out["decoupling_overlay_png"] == str(png_mcp)
    assert png_mcp.is_file() and png_mcp.stat().st_size > 5000


# ---------------------------------------------------------------------------
# 3b. Lightweight `diff --gate` CI Regression Gate
# ---------------------------------------------------------------------------


def test_v16_3b_diff_gate_pass_fail_and_check_json_inputs(tmp_path: Path, capsys):
    rev_clean = _make_minimal_epcb2(tmp_path / "rev_clean.epcb2", with_via_in_pad=False)
    rev_regressed = _make_minimal_epcb2(tmp_path / "rev_regressed.epcb2", with_via_in_pad=True)

    # 1. Introducing an ERROR triggers exit code 1 under --gate
    out_fail = tmp_path / "diff_fail.json"
    rc_fail = cli_main(["diff", str(rev_clean), str(rev_regressed), "--gate", "--json-out", str(out_fail)])
    assert rc_fail == 1
    capsys.readouterr()
    data_fail = json.loads(out_fail.read_text(encoding="utf-8"))
    assert data_fail["gate"]["passed"] is False
    assert data_fail["gate"]["counts"]["regressed_errors"] >= 1
    assert any(item["code"] == "VIA_IN_NON_EPAD_PAD" for item in data_fail["gate"]["regressed"])

    # 2. Fixing the ERROR passes under --gate (exit code 0) with resolved count >= 1
    out_pass = tmp_path / "diff_pass.json"
    rc_pass = cli_main(["diff", str(rev_regressed), str(rev_clean), "--gate", "--json-out", str(out_pass)])
    assert rc_pass == 0
    capsys.readouterr()
    data_pass = json.loads(out_pass.read_text(encoding="utf-8"))
    assert data_pass["gate"]["passed"] is True
    assert data_pass["gate"]["counts"]["resolved"] >= 1
    assert data_pass["gate"]["counts"]["regressed_errors"] == 0

    # 3. Without --gate, legacy exit code 0 is preserved even with regression
    rc_legacy = cli_main(["diff", str(rev_clean), str(rev_regressed)])
    assert rc_legacy == 0
    legacy_stdout = json.loads(capsys.readouterr().out)
    assert "gate" not in legacy_stdout

    # 4. Consuming pre-computed --check-a / --check-b JSON files
    chk_a = tmp_path / "check_a.json"
    chk_b = tmp_path / "check_b.json"
    chk_a.write_text(
        json.dumps(
            {
                "findings": [
                    {"rule_id": "geometry.via_pad_clearance", "severity": "ERROR", "location_mm": [10.02, 5.01], "metrics": {"code": "VIA_IN_NON_EPAD_PAD", "component": "R1"}, "message": "persisted"},
                    {"rule_id": "geometry.silk_on_pad", "severity": "WARNING", "location_mm": [2.0, 2.0], "metrics": {"code": "SILK_ON_PAD", "component": "U1"}, "message": "resolved"},
                ]
            }
        ),
        encoding="utf-8",
    )
    chk_b.write_text(
        json.dumps(
            {
                "findings": [
                    {"rule_id": "geometry.via_pad_clearance", "severity": "ERROR", "location_mm": [10.04, 5.02], "metrics": {"code": "VIA_IN_NON_EPAD_PAD", "component": "R1"}, "message": "persisted"},
                    {"rule_id": "geometry.silk_on_pad", "severity": "WARNING", "location_mm": [8.0, 8.0], "metrics": {"code": "SILK_ON_PAD", "component": "U2"}, "message": "new warning"},
                ]
            }
        ),
        encoding="utf-8",
    )
    out_pre = tmp_path / "diff_pre.json"
    rc_pre = cli_main(
        ["diff", str(rev_clean), str(rev_clean), "--gate", "--check-a", str(chk_a), "--check-b", str(chk_b), "--json-out", str(out_pre)]
    )
    # Only a new WARNING (0 regressed ERRORs) -> passes with exit 0!
    assert rc_pre == 0
    capsys.readouterr()
    pre_data = json.loads(out_pre.read_text(encoding="utf-8"))
    assert pre_data["gate"]["passed"] is True
    assert pre_data["gate"]["counts"] == {"resolved": 1, "persisted": 1, "regressed": 1, "regressed_errors": 0}

    # 5. MCP diff_revisions with gate=True
    mcp = create_mcp_server()
    diff_tool = mcp._tool_manager._tools["diff_revisions"].fn
    mcp_diff = json.loads(diff_tool(str(rev_clean), str(rev_regressed), gate=True))
    assert mcp_diff["gate"]["passed"] is False


# ---------------------------------------------------------------------------
# 4. Lightweight `.esch2` Read-Only Semantic Extraction
# ---------------------------------------------------------------------------


def test_v16_4_esch2_semantic_extraction_feeds_slice_ir_and_contact_sheet(tmp_path: Path):
    proj_dir = tmp_path / "esch_sem_proj"
    pcb_path = proj_dir / "pcb" / "board.epcb2"
    sch_path = proj_dir / "sch" / "Main" / "P1.esch2"

    fp_r = "fp_r0402_sem"
    fp_d = "fp_sod323_sem"
    pcb_recs: list[tuple[dict, dict]] = [
        ({"type": "DOCHEAD", "id": "doc_fp_r"}, {"docType": "FOOTPRINT", "uuid": fp_r}),
        ({"type": "META", "id": "m_fp_r"}, {"title": "R0402"}),
        ({"type": "PAD", "id": "rp1"}, {"num": "1", "layerId": 1, "centerX": -20.0, "centerY": 0.0, "defaultPad": {"padType": "RECT", "width": 20.0, "height": 20.0}}),
        ({"type": "PAD", "id": "rp2"}, {"num": "2", "layerId": 1, "centerX": 20.0, "centerY": 0.0, "defaultPad": {"padType": "RECT", "width": 20.0, "height": 20.0}}),
        ({"type": "DOCHEAD", "id": "doc_fp_d"}, {"docType": "FOOTPRINT", "uuid": fp_d}),
        ({"type": "META", "id": "m_fp_d"}, {"title": "SOD-323"}),
        ({"type": "PAD", "id": "dp1"}, {"num": "1", "layerId": 1, "centerX": -30.0, "centerY": 0.0, "defaultPad": {"padType": "RECT", "width": 24.0, "height": 24.0}}),
        ({"type": "PAD", "id": "dp2"}, {"num": "2", "layerId": 1, "centerX": 30.0, "centerY": 0.0, "defaultPad": {"padType": "RECT", "width": 24.0, "height": 24.0}}),
        ({"type": "DOCHEAD", "id": "doc_pcb"}, {"docType": "PCB", "uuid": "pcb_sem"}),
        ({"type": "META", "id": "m_pcb"}, {"title": "EschSemanticBoard"}),
        ({"type": "CANVAS", "id": "c1"}, {"originX": 0, "originY": 0}),
        ({"type": "POLY", "id": "out1"}, {"layerId": 11, "width": 4.0, "path": [0, 0, "L", 800, 0, 800, 400, 0, 400, 0, 0]}),
        # R1 has generic device_name="RES_0402" in .epcb2; its real Value="20k" lives ONLY in .esch2!
        ({"type": "COMPONENT", "id": "comp_r1"}, {"layerId": 1, "x": 200.0, "y": 200.0, "angle": 0.0, "attrs": {"Designator": "R1", "Footprint": fp_r, "Name": "RES_0402"}}),
        ({"type": "COMPONENT", "id": "comp_d1"}, {"layerId": 1, "x": 500.0, "y": 200.0, "angle": 0.0, "attrs": {"Designator": "D1", "Footprint": fp_d, "Name": "DIODE_SOD323"}}),
        ({"type": "PAD_NET", "id": '["PAD_NET","comp_r1","1","rp1"]'}, {"padNet": "VBUS"}),
        ({"type": "PAD_NET", "id": '["PAD_NET","comp_r1","2","rp2"]'}, {"padNet": "GND"}),
        ({"type": "PAD_NET", "id": '["PAD_NET","comp_d1","1","dp1"]'}, {"padNet": "VBUS"}),
        ({"type": "PAD_NET", "id": '["PAD_NET","comp_d1","2","dp2"]'}, {"padNet": "GND"}),
    ]
    _write_jsonl_doc(pcb_path, pcb_recs)

    # First verify graceful no-op when .esch2 is absent
    board_no_sch = parse_eprj3(pcb_path, esch_paths=[])
    assert board_no_sch.components["R1"].value == ""
    assert board_no_sch.components["D1"].pin_names == {}
    assert _sink_tier("R1", board_no_sch) == 0  # unknown resistance without .esch2

    # Now write sibling .esch2 with SYMBOL pins, DEVICE attributes, and SCH_PAGE components
    sym_d_uuid = "sym_diode_v16"
    dev_r_uuid = "dev_r20k_v16"
    dev_d_uuid = "dev_d_v16"
    sch_recs: list[tuple[dict, dict]] = [
        ({"type": "DOCHEAD", "id": "doc_sym_d"}, {"docType": "SYMBOL", "uuid": sym_d_uuid}),
        ({"type": "META", "id": "m_sym_d"}, {"title": "DIODE"}),
        ({"type": "PIN", "id": "pin_k"}, {"x": -20, "y": 0}),
        ({"type": "ATTR", "id": "a_pk_num"}, {"parentId": "pin_k", "key": "Pin Number", "value": "1"}),
        ({"type": "ATTR", "id": "a_pk_name"}, {"parentId": "pin_k", "key": "Pin Name", "value": "K"}),
        ({"type": "PIN", "id": "pin_a"}, {"x": 20, "y": 0}),
        ({"type": "ATTR", "id": "a_pa_num"}, {"parentId": "pin_a", "key": "Pin Number", "value": "2"}),
        ({"type": "ATTR", "id": "a_pa_name"}, {"parentId": "pin_a", "key": "Pin Name", "value": "A"}),
        ({"type": "DOCHEAD", "id": "doc_dev_r"}, {"docType": "DEVICE", "uuid": dev_r_uuid}),
        ({"type": "META", "id": "m_dev_r"}, {"title": "RC0402FR-0720KL", "attributes": {"Value": "20k", "Manufacturer Part": "RC0402FR-0720KL", "Supplier Part": "C25765"}}),
        ({"type": "DOCHEAD", "id": "doc_dev_d"}, {"docType": "DEVICE", "uuid": dev_d_uuid}),
        ({"type": "META", "id": "m_dev_d"}, {"title": "B5819W", "attributes": {"Value": "40V/1A", "Manufacturer Part": "B5819W", "Symbol": sym_d_uuid}}),
        ({"type": "DOCHEAD", "id": "doc_sch"}, {"docType": "SCH_PAGE", "uuid": "page_1"}),
        ({"type": "COMPONENT", "id": "sc_r1"}, {"x": 0, "y": 0, "attrs": {}}),
        ({"type": "ATTR", "id": "ar1_des"}, {"parentId": "sc_r1", "key": "Designator", "value": "R1"}),
        ({"type": "ATTR", "id": "ar1_val"}, {"parentId": "sc_r1", "key": "Value", "value": None}),  # inherits from DEVICE!
        ({"type": "ATTR", "id": "ar1_dev"}, {"parentId": "sc_r1", "key": "Device", "value": dev_r_uuid}),
        ({"type": "COMPONENT", "id": "sc_d1"}, {"x": 100, "y": 0, "attrs": {}}),
        ({"type": "ATTR", "id": "ad1_des"}, {"parentId": "sc_d1", "key": "Designator", "value": "D1"}),
        ({"type": "ATTR", "id": "ad1_dev"}, {"parentId": "sc_d1", "key": "Device", "value": dev_d_uuid}),
    ]
    _write_jsonl_doc(sch_path, sch_recs)

    board = parse_eprj3(proj_dir)
    # 1. Component & Pad fields populated
    assert board.components["R1"].value == "20k"
    assert board.components["R1"].mpn == "RC0402FR-0720KL"
    assert board.components["D1"].value == "40V/1A"
    assert board.components["D1"].mpn == "B5819W"
    assert board.components["D1"].pin_names == {"1": "K", "2": "A"}
    d1_p1 = next(p for p in board.components["D1"].pads if p.pin_num == "1")
    assert d1_p1.pin_name == "K"

    # 2. slice_board exposes value, mpn, and pad pin_name
    sl = slice_board(board, refs=["D1", "R1"])
    d1_sl = next(c for c in sl["components"] if c["designator"] == "D1")
    assert d1_sl["value"] == "40V/1A"
    assert d1_sl["mpn"] == "B5819W"
    d1_pad_sl = next(p for p in sl["pads"] if p["designator"] == "D1" and p["pin"] == "1")
    assert d1_pad_sl["pin_name"] == "K"

    # 3. ir_solver _sink_tier detects high-ohm resistor via comp.value="20k"
    assert _sink_tier("R1", board) == -1

    # 4. contact_sheet tile metadata includes value and pin1_name
    cs = render_contact_sheet(
        board,
        ContactSheetOptions(focus_grid=["D1", "R1"], tile_size=320),
        output_path=tmp_path / "cs_sem.png",
    )
    tiles_by_des = {t["designator"]: t for t in cs.tiles}
    assert tiles_by_des["D1"]["pin1_name"] == "K"
    assert tiles_by_des["D1"]["value"] == "40V/1A"
    assert tiles_by_des["R1"]["value"] == "20k"
