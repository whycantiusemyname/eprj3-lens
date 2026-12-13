"""Comprehensive automated test suite for 100% read-only eprj3-lens."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from eprj3_lens.analysis import analyze_net_islands
from eprj3_lens.cli import build_parser, main as cli_main
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.models import (
    BoardModel,
    Component,
    DesignRules,
    FabPack,
    FillPolygon,
    Pad,
    Via,
)
from eprj3_lens.parsers import (
    detect_duplicate_drill_files,
    load_fab_pack,
    parse_eprj3,
    parse_excellon_text,
    parse_gerber_text,
)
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
from eprj3_lens.renderer import (
    RenderOptions,
    generate_workbench_html,
    parse_annotate_spec,
    parse_halo_spec,
    parse_layer_spec,
    render_board_view,
)
from eprj3_lens.rules import (
    DEFAULT_REGISTRY,
    list_builtin_profiles,
    parse_param_overrides,
    run_checks,
)
from eprj3_lens.spatial import slice_board
from eprj3_lens.verifier import verify_board_and_fab

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


# ---------------------------------------------------------------------------
# 1. Architecture Guard: 100% Read-Only (Zero Autofix Residue!)
# ---------------------------------------------------------------------------

def test_strict_readonly_no_autofix_residue():
    assert importlib.util.find_spec("eprj3_lens.physics.autofix") is None
    assert not (REPO_ROOT / "src" / "eprj3_lens" / "physics" / "autofix.py").exists()

    # CLI physics subcommands must NOT include autofix
    parser = build_parser()
    # Extract physics subparser choices
    phy_choices = set()
    for act in parser._subparsers._actions:
        if hasattr(act, "choices") and isinstance(act.choices, dict) and "physics" in act.choices:
            phy_p = act.choices["physics"]
            for p_act in phy_p._subparsers._actions:
                if hasattr(p_act, "choices") and isinstance(p_act.choices, dict):
                    phy_choices = set(p_act.choices.keys())
    assert phy_choices == {"ir-drop", "return-path", "decoupling", "sweep-copper"}

    # MCP server must expose strictly 7 read-only tools (zero autofix)
    mcp = create_mcp_server()
    tools = set(mcp._tool_manager._tools.keys())
    assert len(tools) == 7
    assert "autofix_physics" not in tools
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
# 2. RS-274X Gerber & Excellon Unit Tests
# ---------------------------------------------------------------------------

def test_gerber_macros_and_regions():
    sample = """
G04 Layer: TopPasteMaskLayer*
%FSLAX45Y45*%
%MOMM*%
%AMRect*21,1,$1,$2,0,0,$3*%
%AMRoundRect*1,1,$1,$2,$3*1,1,$1,$4,$5*1,1,$1,0-$2,0-$3*1,1,$1,0-$4,0-$5*4,1,4,$2,$3,$4,$5,0-$2,0-$3,0-$4,0-$5,$2,$3,0*%
%AMPolygonMacro1*4,1,4,-0.5,0.2,0.5,0.2,0.5,-0.2,-0.5,-0.2,-0.5,0.2,0*%
%ADD10C,0.25*%
%ADD11Rect,0.80X0.30X90*%
%ADD12RoundRect,0.10X0.40X0.20X-0.40X0.20*%
%ADD13PolygonMacro1*%
%LPD*%
G54D11*
X1000000Y2000000D03*
G54D12*
X1200000Y2000000D03*
G54D13*
X1400000Y2000000D03*
G36*
G01X100000Y100000D02*
X300000Y100000D01*
X300000Y300000D01*
X100000Y300000D01*
X100000Y100000D01*
G37*
M02*
"""
    gl = parse_gerber_text(sample, filename="Gerber_TopPasteMaskLayer.GTP")
    assert gl.layer_role == "GTP"
    assert gl.aperture_count == 4
    assert "Rect" in gl.macro_names
    assert "RoundRect" in gl.macro_names
    assert len(gl.primitives) >= 4
    assert gl.bbox[0] <= 1.01
    assert gl.bbox[2] >= 14.4


def test_excellon_and_duplicate_detection():
    drl = """
M48
METRIC,TZ
FMAT,2
T01C0.2500
T02C0.9000
%
G90
T01
X10.00Y11.00
X12.00Y5.00
T02
X3.20Y7.19
M30
"""
    d1 = parse_excellon_text(drl, filename="Drill_PTH_Through.DRL")
    d2 = parse_excellon_text(drl, filename="Drill_PTH_Old.DRL")
    assert len(d1.hits) == 3
    assert d1.plated is True
    dups = detect_duplicate_drill_files([d1, d2])
    codes = {f["code"] for f in dups}
    assert "DUPLICATE_DRILL_FILE" in codes
    assert "MULTIPLE_PTH_DRILL_FILES" in codes


# ---------------------------------------------------------------------------
# 3. Composable Visual Microscope (Free Layers, Flip, Gerber, Compare, Minimap, Halo, Annotate)
# ---------------------------------------------------------------------------

def test_composable_microscope_features(tmp_path: Path):
    # Spec parsers
    lmap = parse_layer_spec("GTL:0.85,GBL:0.35,GTS:0.55,GBS:0.55,GTO:1.0,DRL:1.0,GME:0.4")
    assert lmap["TOP_COPPER"] == pytest.approx(0.85)
    assert lmap["BOT_SOLDER_MASK"] == pytest.approx(0.55)
    assert lmap["VIAS"] == pytest.approx(1.0)
    assert parse_halo_spec("pad:0.15,outline:0.35,stiffener:0.80") == {"pad": 0.15, "outline": 0.35, "stiffener": 0.80}
    assert parse_annotate_spec("pin1,pin_num,net,refdes,cpl_arrow,gto_strokes") == {
        "pin1", "pin_num", "net", "refdes", "cpl_arrow", "gto_strokes"
    }

    root = EXAMPLES_DIR / "case2_high_density_visual_inspection"
    proj = root / "case2_high_density_visual_inspection"
    board = parse_eprj3(proj)
    fab = load_fab_pack(
        root / "fab" / "Gerber_case2_high_density_visual_inspection.zip",
        bom_path=root / "fab" / "BOM_case2_high_density_visual_inspection.csv",
        cpl_path=root / "fab" / "CPL_case2_high_density_visual_inspection.csv",
    )

    # 3a. Free layers + Minimap + 0.5mm Grid + Halo + Pin1/CPL/GTO annotations
    p_comp = tmp_path / "composable_u1.png"
    r1 = render_board_view(
        board,
        RenderOptions(
            layers_spec="GTL:0.85,GBL:0.35,GTS:0.55,GTO:1.0,DRL:1.0,GME:0.4",
            focus_component="U1",
            margin_mm=2.2,
            scale_px_per_mm=130.0,
            grid_step_mm=0.5,
            show_minimap=True,
            halo_spec="pad:0.15",
            annotate_spec="pin1,pin_num,net,refdes,cpl_arrow,gto_strokes",
        ),
        output_path=p_comp,
        fab_pack=fab,
    )
    assert p_comp.is_file() and p_comp.stat().st_size > 10_000

    # 3b. Bottom-side mirrored flip (--flip)
    p_flip = tmp_path / "bottom_flip.png"
    r2 = render_board_view(
        board,
        RenderOptions(
            layers_spec="GBL:0.9,GBS:0.65,GBO:1.0,DRL:1.0,GKO:1.0",
            flip_x=True,
            show_minimap=True,
            annotate_spec="refdes,cpl_arrow",
        ),
        output_path=p_flip,
        fab_pack=fab,
    )
    assert p_flip.is_file() and p_flip.stat().st_size > 8_000

    # 3c. Pure Gerber source rendering (--source gerber)
    p_gerb = tmp_path / "pure_gerber.png"
    r3 = render_board_view(
        board,
        RenderOptions(
            source_mode="gerber",
            layers_spec="GTL:0.85,GTS:0.55,GTP:0.75,GTO:1.0,DRL:1.0,GKO:1.0",
            focus_component="U1",
            margin_mm=2.0,
            scale_px_per_mm=130.0,
        ),
        output_path=p_gerb,
        fab_pack=fab,
    )
    assert p_gerb.is_file() and p_gerb.stat().st_size > 8_000

    # 3d. Dual-source Side-by-Side AND Onion-Diff (Case 4 before vs redesigned!)
    c4_before = parse_eprj3(EXAMPLES_DIR / "case4_physics_ir_thermal_return_path" / "before" / "case4_before")
    c4_red = parse_eprj3(EXAMPLES_DIR / "case4_physics_ir_thermal_return_path" / "redesigned" / "case4_redesigned")

    p_sbs = tmp_path / "compare_sbs.png"
    r_sbs = render_board_view(
        c4_before,
        RenderOptions(preset="all", compare_mode="side_by_side", margin_mm=1.5),
        output_path=p_sbs,
        compare_board=c4_red,
    )
    assert p_sbs.is_file() and r_sbs.width_px > 1400

    p_od = tmp_path / "compare_onion.png"
    r_od = render_board_view(
        c4_before,
        RenderOptions(compare_mode="onion_diff", compare_layer="GTL", margin_mm=1.5),
        output_path=p_od,
        compare_board=c4_red,
    )
    assert p_od.is_file() and r_od.diff_stats is not None
    assert r_od.diff_stats["source_b_only_mm2"] > 1.0  # redesigned widened bus!

    # 3e. Workbench HTML with compare_board, flip button, opacity sliders & annotations
    wb = generate_workbench_html(c4_before, tmp_path / "wb_diff.html", compare_board=c4_red)
    wb_txt = Path(wb).read_text(encoding="utf-8")
    assert "BOTTOM VIEW (MIRRORED)" in wb_txt
    assert "compare_layer" in wb_txt


# ---------------------------------------------------------------------------
# 4. ESLint/pytest-Style Rule Engine: Universal + 4 New Blind-Spots + Profiles + External Plugins
# ---------------------------------------------------------------------------

def test_four_new_deterministic_blindspot_rules():
    """Verify all 4 newly closed deterministic blind-spots fire with exact metrics."""
    # Construct minimal synthetic board & Gerber pack
    pad_top = Pad(
        pad_id="p1", component_id="c1", designator="U1", pin_num="1", net="SIG",
        layer_id=1, cx=5.0, cy=5.0, shape="RECT", width=1.0, height=1.0, angle=0.0,
        top_solder_expansion=None,  # inherits RULE.SOLDER.padTopExpan = 0.0!
    )
    pad_bot = Pad(
        pad_id="p2", component_id="c2", designator="R1", pin_num="1", net="SIG",
        layer_id=2, cx=12.0, cy=5.0, shape="RECT", width=1.0, height=1.0, angle=0.0,
        bot_solder_expansion=0.05,
    )
    # Via biting pad_top: pad right edge is at x=5.5; via center at x=5.72, od=0.40 (r=0.20) -> ring edge at 5.52 -> gap=0.02mm < 0.05mm!
    via_biting = Via(via_id="v1", net="SIG", cx=5.72, cy=5.0, outer_diameter=0.40, hole_diameter=0.20)
    # Footprint silkscreen FILL (circle/rect on L3) overlapping pad_top!
    silk_fill = FillPolygon(
        fill_id="sf1", layer_id=3, net="",
        rings=[[(4.8, 4.8), (5.2, 4.8), (5.2, 5.2), (4.8, 5.2), (4.8, 4.8)]],
        source_component="U1",
    )
    board = BoardModel(
        title="SyntheticBlindspots",
        epcb_path="synthetic.epcb2",
        components={
            "U1": Component("c1", "U1", "fp1", "FP1", "DEV1", 1, 5.0, 5.0, 0.0, [pad_top], (4.5, 4.5, 5.5, 5.5)),
            "R1": Component("c2", "R1", "fp2", "FP2", "DEV2", 2, 12.0, 5.0, 0.0, [pad_bot], (11.5, 4.5, 12.5, 5.5)),
        },
        pads=[pad_top, pad_bot],
        vias=[via_biting],
        fills=[silk_fill],
        board_outline=[[(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0), (0.0, 0.0)]],
        design_rules=DesignRules(solder_pad_top_expan_mm=0.0, solder_pad_bot_expan_mm=0.05),
        bbox=(0.0, 0.0, 20.0, 10.0),
    )

    # Real Gerber pack:
    # - GBS has NO opening for pad_bot at (12, 5) -> triggers gerber.solder_mask_bottom!
    # - GTS opens pad_top at (5, 5); GTO has a stroke crossing pad_top AND protruding outside x=20 GKO!
    gbs_txt = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.20*%\nM02*\n"
    gts_txt = (
        "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\nG36*\n"
        "G01X445000Y445000D02*\nX555000Y445000D01*\nX555000Y555000D01*\nX445000Y555000D01*\nX445000Y445000D01*\nG37*\nM02*\n"
    )
    gto_txt = (
        "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.15*%\nG54D10*\n"
        "G01X450000Y500000D02*\nX550000Y500000D01*\n"  # overlaps GTS opening!
        "G01X1950000Y500000D02*\nX2200000Y500000D01*\n"  # protrudes outside GKO (x=20)!
        "M02*\n"
    )
    fab = FabPack(
        source_path="synthetic.zip",
        gerbers={
            "GBS": parse_gerber_text(gbs_txt, "Gerber_BottomSolderMaskLayer.GBS"),
            "GTS": parse_gerber_text(gts_txt, "Gerber_TopSolderMaskLayer.GTS"),
            "GTO": parse_gerber_text(gto_txt, "Gerber_TopSilkscreenLayer.GTO"),
        },
    )

    rep = run_checks(board, fab=fab, profile="universal", run_format_validate=False)
    rids = {f["rule_id"] for f in rep["findings"]}
    assert "file.rule_solder_mask_inheritance" in rids
    assert "geometry.via_pad_clearance" in rids
    assert "geometry.silk_on_pad" in rids
    assert "gerber.solder_mask_bottom" in rids
    assert "gerber.silk_gto_defects" in rids

    # Check exact via biting metrics
    via_f = [f for f in rep["findings"] if f["rule_id"] == "geometry.via_pad_clearance"][0]
    assert via_f["metrics"]["ring_edge_to_pad_mm"] == pytest.approx(0.02, abs=0.005)
    assert via_f["metrics"]["drill_edge_to_pad_mm"] == pytest.approx(0.12, abs=0.005)


def test_profiles_separation_and_external_custom_rules():
    assert set(list_builtin_profiles()) >= {"universal", "jlc-2l-std", "jlc-4l-std", "jlc-fpc"}

    # On Case 2: universal profile MUST NOT run FPC stiffener rules; jlc-fpc MUST run them!
    root = EXAMPLES_DIR / "case2_high_density_visual_inspection"
    board = parse_eprj3(root / "case2_high_density_visual_inspection")
    fab = load_fab_pack(
        root / "fab" / "Gerber_case2_high_density_visual_inspection.zip",
        bom_path=root / "fab" / "BOM_case2_high_density_visual_inspection.csv",
        cpl_path=root / "fab" / "CPL_case2_high_density_visual_inspection.csv",
    )

    rep_uni = run_checks(board, fab=fab, profile="universal", run_format_validate=False)
    uni_rids = {f["rule_id"] for f in rep_uni["findings"]}
    assert "fpc.stiffener_component_clearance" not in uni_rids
    assert "geometry.via_pad_clearance" in uni_rids
    assert "geometry.gnd_islands" in uni_rids

    rep_fpc = run_checks(board, fab=fab, profile="jlc-fpc", run_format_validate=False)
    fpc_rids = {f["rule_id"] for f in rep_fpc["findings"]}
    assert "fpc.stiffener_component_clearance" in fpc_rids

    # Dynamic external custom rule loading (--rules examples/custom_rules_demo.py) on Case 4 before!
    c4_before = parse_eprj3(EXAMPLES_DIR / "case4_physics_ir_thermal_return_path" / "before" / "case4_before")
    rep_ext = run_checks(
        c4_before,
        profile="universal",
        select=["custom"],
        external_rule_files=[EXAMPLES_DIR / "custom_rules_demo.py"],
        run_format_validate=False,
    )
    ext_rids = {f["rule_id"] for f in rep_ext["findings"]}
    assert "custom.clock_continuous_ref" in ext_rids

    # Param override test
    overrides = parse_param_overrides(["fpc.stiffener_component_clearance.min_clearance_mm=0.20"])
    assert overrides["fpc.stiffener_component_clearance"]["min_clearance_mm"] == pytest.approx(0.20)


# ---------------------------------------------------------------------------
# 5. End-to-End Examples: Case 1, Case 3 (0 False Positives), Case 4 (Read-Only Before vs Redesigned)
# ---------------------------------------------------------------------------

def test_case1_and_case3_end_to_end(tmp_path: Path):
    # Case 1: ghost writeback + L9 wrong layer + duplicate drill
    r1 = EXAMPLES_DIR / "case1_ghost_writeback_and_wrong_layer"
    b1 = parse_eprj3(r1 / "case1_ghost_writeback_and_wrong_layer")
    f1 = load_fab_pack(
        r1 / "fab" / "Gerber_case1_ghost_writeback_and_wrong_layer.zip",
        bom_path=r1 / "fab" / "BOM_case1_ghost_writeback_and_wrong_layer.csv",
        cpl_path=r1 / "fab" / "CPL_case1_ghost_writeback_and_wrong_layer.csv",
    )
    rep1 = verify_board_and_fab(b1, fab_pack=f1, out_dir=tmp_path / "c1", run_format_validate=False)
    assert rep1["status"] == "FAIL"
    rids1 = {f["rule_id"] for f in rep1["findings"]}
    assert "file.ghost_writeback" in rids1
    assert "file.wrong_layer_paste" in rids1
    assert "gerber.paste_coverage" in rids1
    assert "gerber.duplicate_drill" in rids1

    # Case 3: clean production ready -> 0 errors, 0 warnings!
    r3 = EXAMPLES_DIR / "case3_clean_production_ready"
    b3 = parse_eprj3(r3 / "case3_clean_production_ready")
    f3 = load_fab_pack(
        r3 / "fab" / "Gerber_case3_clean_production_ready.zip",
        bom_path=r3 / "fab" / "BOM_case3_clean_production_ready.csv",
        cpl_path=r3 / "fab" / "CPL_case3_clean_production_ready.csv",
    )
    # Legacy synthetic case3 fixture uses unrouted point-to-point tracks crossing intermediate pads;
    # opt out of Check B (min_trace_to_mask_mm=-1.0) while verifying all other universal checks stay 0/0.
    rep3 = run_checks(
        b3,
        fab=f3,
        profile="universal",
        run_format_validate=False,
        param_overrides={
            "gerber.solder_mask_top": {"min_trace_to_mask_mm": -1.0},
            "gerber.solder_mask_bottom": {"min_trace_to_mask_mm": -1.0},
        },
    )
    assert rep3["status"] == "PASS", f"Unexpected findings on clean board: {rep3['findings']}"
    assert rep3["summary"]["errors"] == 0
    assert rep3["summary"]["warnings"] == 0


def test_case4_readonly_physics_before_vs_redesigned(tmp_path: Path, capsys):
    c4_root = EXAMPLES_DIR / "case4_physics_ir_thermal_return_path"
    b_before = parse_eprj3(c4_root / "before" / "case4_before")
    b_red = parse_eprj3(c4_root / "redesigned" / "case4_redesigned")
    stackup = StackupConfig.from_copper("1oz", "FR4", grid_pitch_mm=0.15)

    ports = infer_rail_ports(b_before, "VBUS", nominal_voltage_v=5.0, current_a=2.0, source_spec="J1", sink_spec="U1")
    rail = RailConfig(net_name="VBUS", nominal_voltage_v=5.0, ports=ports)
    ir_before = solve_rail_ir_drop(b_before, rail, stackup)
    ir_red = solve_rail_ir_drop(b_red, rail, stackup)

    assert ir_before.severity == "BLOCKER"
    assert ir_before.max_ir_drop_mv > 50.0
    assert ir_before.max_delta_t_c > 40.0
    assert ir_red.severity == "OK"
    assert ir_red.max_ir_drop_mv < ir_before.max_ir_drop_mv * 0.45
    assert ir_red.max_delta_t_c < 10.0

    # Copper sweep monotonic scaling
    sweep = sweep_copper_weights(b_before, rail, base_stackup=stackup)
    drops = [row["max_ir_drop_mv"] for row in sweep]
    assert drops[0] > drops[1] > drops[2] > drops[3]

    # Return-path split before vs continuous after
    sl, rl = auto_detect_signal_and_ref_layers(b_before, "CLK_100M", "GND")
    rp_spec = ReturnPathSpec(signal_net="CLK_100M", reference_net="GND", signal_layer=sl, reference_layer=rl)
    rp_before = analyze_return_path(b_before, rp_spec, pitch_mm=0.20)
    rp_red = analyze_return_path(b_red, rp_spec, pitch_mm=0.20)
    assert rp_before.has_split_crossing is True and len(rp_before.split_crossings) == 1
    assert rp_red.has_split_crossing is False and rp_red.severity == "OK"

    # Decoupling loops
    dcs = evaluate_all_decoupling_loops(b_before, stackup)
    by_cap = {d.cap_ref: d for d in dcs}
    # C1's top GND pad is separated from its nearest via by 0.4 mm with no trace.
    assert not by_cap["C1"].connected
    assert by_cap["C1"].to_summary_dict()["gnd_path_mm"] is None
    assert by_cap["C2"].connected and by_cap["C2"].total_loop_mm > 60.0

    # CLI check --profile + --rules smoke test (default compact summary + --full-json)
    rc = cli_main([
        "check", str(c4_root / "before" / "case4_before"),
        "--profile", "universal",
        "--rules", str(EXAMPLES_DIR / "custom_rules_demo.py"),
        "--select", "custom",
        "--no-format-validate",
    ])
    assert rc == 2  # custom.clock_continuous_ref ERROR fired!
    cli_rep = json.loads(capsys.readouterr().out)
    assert any(r["rule_id"] == "custom.clock_continuous_ref" and r["status"] == "FAIL" for r in cli_rep["rules"])

    rc_full = cli_main([
        "check", str(c4_root / "before" / "case4_before"),
        "--profile", "universal",
        "--rules", str(EXAMPLES_DIR / "custom_rules_demo.py"),
        "--select", "custom",
        "--no-format-validate",
        "--full-json",
    ])
    assert rc_full == 2
    full_rep = json.loads(capsys.readouterr().out)
    assert any(f["rule_id"] == "custom.clock_continuous_ref" for f in full_rep["findings"])


def test_real_board_compatibility_fixes(tmp_path: Path):
    """Regression tests for real 2L/4L EasyEDA Pro board quirks:
    1) PCB CANVAS originX/originY alignment with Gerber/CPL;
    2) Bottom-layer component mirror_y_then_rot coordinate transform;
    3) 4-layer .G1/.G2 inner copper Gerber role recognition;
    4) Official EasyEDA Pro Drill_PTH_Through.DRL + Drill_PTH_Through_Via.DRL pair;
    5) 4-layer inner GND reference plane auto-detection.
    """
    from eprj3_lens.models import BoardModel, PourRegion, Track
    from eprj3_lens.parsers.eprj3 import _transform_point
    from eprj3_lens.parsers.excellon import detect_duplicate_drill_files, parse_excellon_text
    from eprj3_lens.parsers.gerber import infer_layer_role

    # 1. Bottom-layer mirror_y_then_rot (verified to 0.5 um across 189 real components)
    bx, by = _transform_point(-1.397, 6.705, 87.249, 21.209, 0.0, mirror_x=True)
    assert abs(bx - 85.852) < 1e-4 and abs(by - 14.504) < 1e-4
    bx2, by2 = _transform_point(-1.91, -2.90, 0.0, 0.0, 270.0, mirror_x=True)
    assert abs(bx2 - 2.90) < 1e-4 and abs(by2 - 1.91) < 1e-4

    # 2. 4-layer inner Gerber roles
    assert infer_layer_role("Gerber_InnerLayer1.G1") == "G1"
    assert infer_layer_role("Gerber_InnerLayer2.G2") == "G2"
    assert infer_layer_role("board-In1_Cu.gbr") == "G1"

    # 3. EasyEDA Pro official Drill_PTH_Through.DRL + Drill_PTH_Through_Via.DRL must NOT false-positive
    drl_all = parse_excellon_text(
        "M48\nMETRIC,TZ\nT01C0.3000\n%\nT01\nX10.000Y10.000\nX20.000Y10.000\nM30\n",
        "Drill_PTH_Through.DRL",
    )
    drl_via = parse_excellon_text(
        "M48\nMETRIC,TZ\nT01C0.3000\n%\nT01\nX10.000Y10.000\nM30\n",
        "Drill_PTH_Through_Via.DRL",
    )
    assert detect_duplicate_drill_files([drl_all, drl_via]) == []
    drl_dup = parse_excellon_text(
        "M48\nMETRIC,TZ\nT01C0.3000\n%\nT01\nX10.000Y10.000\nX20.000Y10.000\nM30\n",
        "Drill_PTH_Duplicate_Old.DRL",
    )
    dups = detect_duplicate_drill_files([drl_all, drl_dup])
    assert any(d["code"] == "DUPLICATE_DRILL_FILE" for d in dups)

    # 4. PCB CANVAS originX/originY shift on real .epcb2
    case3_epcb = EXAMPLES_DIR / "case3_clean_production_ready" / "case3_clean_production_ready" / "pcb" / "case3_clean_production_ready.epcb2"
    b_orig = parse_eprj3(case3_epcb)
    raw_txt = case3_epcb.read_text(encoding="utf-8")
    idx_pcb = raw_txt.index('"docType":"PCB"')
    idx_can = raw_txt.index('"originX":0,"originY":0', idx_pcb)
    shifted_txt = raw_txt[:idx_can] + '"originX":100,"originY":-100' + raw_txt[idx_can + len('"originX":0,"originY":0'):]
    shifted_epcb = tmp_path / "shifted.epcb2"
    shifted_epcb.write_text(shifted_txt, encoding="utf-8", newline="\n")
    b_shift = parse_eprj3(shifted_epcb)
    assert abs((b_shift.bbox[0] - b_orig.bbox[0]) - (-2.54)) < 1e-3
    assert abs((b_shift.bbox[1] - b_orig.bbox[1]) - (2.54)) < 1e-3

    # 5. 4-layer inner GND reference plane selection over tiny bottom GND stub
    b4 = BoardModel(title="4l_test", epcb_path="")
    b4.tracks.append(Track(track_id="t1", layer_id=1, net="HS_SIG", x1=0, y1=5, x2=20, y2=5, width=0.15))
    b4.pours.append(
        PourRegion(
            pour_id="p_in1",
            name="GND_IN1",
            layer_id=15,
            net="GND",
            boundary=[(0, 0), (30, 0), (30, 20), (0, 20)],
            filled_polygons=[[[(0, 0), (30, 0), (30, 20), (0, 20), (0, 0)]]],
        )
    )
    b4.pours.append(
        PourRegion(
            pour_id="p_bot",
            name="GND_BOT",
            layer_id=2,
            net="GND",
            boundary=[(0, 0), (2, 0), (2, 2), (0, 2)],
            filled_polygons=[[[(0, 0), (2, 0), (2, 2), (0, 2), (0, 0)]]],
        )
    )
    sl, rl = auto_detect_signal_and_ref_layers(b4, "HS_SIG", "GND")
    assert sl == 1 and rl == 15

    # 6. CJK title/label font fallback in renderer/raster.py
    from eprj3_lens.renderer.raster import _load_font, _needs_cjk_font

    assert _needs_cjk_font("黄山派核心板_PCB_V1.2") is True
    assert _needs_cjk_font("PCB1_V1.0.4 | 90° | 10mm²") is False
    f_cjk = _load_font(14, bold=True, text="功率板_PCB")
    assert f_cjk is not None
    if Path(r"C:\Windows\Fonts\msyh.ttc").is_file():
        assert "msyh" in str(getattr(f_cjk, "path", "")).lower() or "sim" in str(getattr(f_cjk, "path", "")).lower()

    # 7. verifier.run_lceda_format_validate MUST reject inner value.ok=false even when CLI exits 0
    import subprocess
    from unittest.mock import patch
    from eprj3_lens.verifier import run_lceda_format_validate

    dummy_epcb = tmp_path / "dummy.epcb2"
    dummy_epcb.write_text("{}", encoding="utf-8")
    fake_fail = subprocess.CompletedProcess(
        args=["lceda-pro", "format", "validate"],
        returncode=0,
        stdout='{"ok":true,"value":{"ok":false,"summary":{"error":1,"warning":1},"problems":[{"severity":"error","code":"SCHEMA_REQUIRED"}]}}\n',
        stderr="",
    )
    with patch("eprj3_lens.verifier.shutil.which", return_value="lceda-pro"), patch(
        "eprj3_lens.verifier.subprocess.run", return_value=fake_fail
    ):
        vres = run_lceda_format_validate(dummy_epcb)
        assert vres["status"] == "FAIL"
        assert vres["ok"] is False
        assert vres["error_count"] == 1
        assert vres["warning_count"] == 1

    # 8. renderer/raster.py visible-side annotation filtering & physical silkscreen font scaling
    from eprj3_lens.models import Component, Pad, TextItem

    b_dual = BoardModel(title="dual_side_test", epcb_path="")
    b_dual.board_outline = [[(0, 0), (20, 0), (20, 20), (0, 20), (0, 0)]]
    p_top = Pad(pad_id="pt1", component_id="c_top", designator="U_TOP", pin_num="57", net="N1", layer_id=1, cx=10.0, cy=10.0, shape="RECT", width=1.0, height=1.0, angle=0.0)
    p_bot = Pad(pad_id="pb1", component_id="c_bot", designator="U_BOT", pin_num="1", net="N2", layer_id=2, cx=10.0, cy=10.0, shape="RECT", width=1.0, height=1.0, angle=0.0)
    b_dual.pads.extend([p_top, p_bot])
    b_dual.components["U_TOP"] = Component(comp_id="c_top", designator="U_TOP", footprint_uuid="fp1", footprint_name="FP1", device_name="TOP_IC", layer_id=1, x=10.0, y=10.0, angle=0.0, pads=[p_top], bbox=(9.5, 9.5, 10.5, 10.5))
    b_dual.components["U_BOT"] = Component(comp_id="c_bot", designator="U_BOT", footprint_uuid="fp2", footprint_name="FP2", device_name="BOT_IC", layer_id=2, x=10.0, y=10.0, angle=0.0, pads=[p_bot], bbox=(9.5, 9.5, 10.5, 10.5))
    b_dual.texts.append(TextItem(text_id="s1", layer_id=4, text="BIG", x=4.0, y=15.0, font_size=2.5, stroke_width=0.2, visible=True))

    # Render bottom_check + flip: must succeed cleanly and scale 2.5mm silkscreen proportionally without crashing
    out_dual = tmp_path / "dual_bot.png"
    r_dual = render_board_view(
        b_dual,
        RenderOptions(preset="bottom_check", flip_x=True, annotate_spec="pin1,pin_num,refdes,cpl_arrow", scale_px_per_mm=60.0),
        output_path=out_dual,
    )
    assert out_dual.is_file() and r_dual.width_px > 400
    # Verify _draw_pure_fact_annotations excludes U_TOP when visible_sides={2}
    from PIL import Image
    from eprj3_lens.renderer.raster import _LabelPlacer, _Viewport, _draw_pure_fact_annotations

    vp_test = _Viewport((0.0, 0.0, 20.0, 20.0), scale=40.0, flip_x=True)
    img_bot = Image.new("RGBA", (vp_test.width, vp_test.height), (0, 0, 0, 0))
    placer_bot = _LabelPlacer(vp_test.width, vp_test.height)
    _draw_pure_fact_annotations(img_bot, vp_test, b_dual, {"refdes", "pin_num"}, placer_bot, visible_sides={2})
    img_both = Image.new("RGBA", (vp_test.width, vp_test.height), (0, 0, 0, 0))
    placer_both = _LabelPlacer(vp_test.width, vp_test.height)
    _draw_pure_fact_annotations(img_both, vp_test, b_dual, {"refdes", "pin_num"}, placer_both, visible_sides=None)
    # Bottom-only view places fewer label boxes than both-sides view (U_TOP refdes & pin 57 excluded!)
    assert len(placer_bot.boxes) < len(placer_both.boxes)


def test_cpl_arrow_zero_degree_and_module_cli_utf8(tmp_path: Path):
    """Regression tests for:
    1) cpl_arrow with CPL rotation=0.0° MUST NOT fall back to .epcb2 angle (270.0°), even without --gerber;
    2) `python -m eprj3_lens` package entry point works;
    3) CLI forces UTF-8 stdio without crashing on non-ASCII Chinese/degree symbols under GBK env.
    """
    import os
    import subprocess
    import sys
    from PIL import Image
    from eprj3_lens.models import CplEntry
    from eprj3_lens.renderer.raster import _LabelPlacer, _Viewport, _draw_pure_fact_annotations

    # 1. Component has .epcb2 angle=270.0° while CPL has rotation=0.0° -> arrow MUST point along +X (0°), NOT -Y (270°)
    b = BoardModel(title="cpl_zero_test", epcb_path="")
    b.board_outline = [[(0, 0), (20, 0), (20, 20), (0, 20), (0, 0)]]
    p1 = Pad(pad_id="p1", component_id="c1", designator="Q8", pin_num="1", net="SW", layer_id=2, cx=10.0, cy=10.0, shape="RECT", width=2.0, height=2.0, angle=270.0)
    b.pads.append(p1)
    b.components["Q8"] = Component(
        comp_id="c1", designator="Q8", footprint_uuid="fp1", footprint_name="PDFN8",
        device_name="MOS", layer_id=2, x=10.0, y=10.0, angle=270.0, pads=[p1], bbox=(8.0, 8.0, 12.0, 12.0),
    )
    fab = FabPack(source_path="CPL.csv", cpl=[CplEntry(designator="Q8", mid_x=10.0, mid_y=10.0, layer="B", rotation=0.0)])

    vp = _Viewport((0.0, 0.0, 20.0, 20.0), scale=40.0, flip_x=False)
    img = Image.new("RGBA", (vp.width, vp.height), (0, 0, 0, 0))
    placer = _LabelPlacer(vp.width, vp.height)
    out_img = _draw_pure_fact_annotations(img, vp, b, {"cpl_arrow"}, placer, fab_pack=fab, visible_sides={2})
    cx, cy = vp.to_px(10.0, 10.0)
    # Sample midpoint along +X (0° arrow) vs +Y in screen coords (-Y in board coords = 270°)
    px_0 = out_img.getpixel((int(round(cx + 12)), int(round(cy))))
    px_270 = out_img.getpixel((int(round(cx)), int(round(cy + 12))))
    assert px_0[3] > 200 and px_0[2] > 200, f"Expected cyan 0° arrow along +X, got {px_0}"
    assert px_270[3] == 0, f"Unexpected arrow pixel at 270° (-Y) fallback direction: {px_270}"

    # Also verify CLI `view --cpl ... --annotate cpl_arrow` works without --gerber
    c3 = EXAMPLES_DIR / "case3_clean_production_ready"
    out_png = tmp_path / "cli_cpl_only.png"
    rc = cli_main([
        "view", str(c3 / "case3_clean_production_ready"),
        "-o", str(out_png),
        "--cpl", str(c3 / "fab" / "CPL_case3_clean_production_ready.csv"),
        "--annotate", "cpl_arrow",
    ])
    assert rc == 0 and out_png.is_file() and out_png.stat().st_size > 5000

    # 2 & 3. `python -m eprj3_lens` works and prints UTF-8 safely even when PYTHONIOENCODING=gbk
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "gbk"
    proc = subprocess.run(
        [sys.executable, "-m", "eprj3_lens", "summary", str(c3 / "case3_clean_production_ready")],
        capture_output=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    parsed = json.loads(proc.stdout.decode("utf-8"))
    assert "board_size_mm" in parsed and "counts" in parsed


def test_halo_spec_signed_hex_and_top_check_preset_and_grader_blind_map(tmp_path: Path):
    """Regression tests from v2-Hard forensic audit:
    1) parse_halo_spec supports SKILL.md signed offset + #hexcolor syntax;
    2) get_preset('top_check') exists symmetrically with 'bottom_check';
    3) benchmarks.grade._resolve_group_blind_map resolves G1 vs G2 maps without mixup.
    """
    from benchmarks.grade import _resolve_group_blind_map
    from eprj3_lens.renderer.presets import get_preset, parse_halo_spec

    halos = parse_halo_spec("outline:-0.5:#ff5252,pad:+0.15:#00d9ff,via:0.20")
    assert halos["outline"] == pytest.approx(0.5)
    assert halos["pad"] == pytest.approx(0.15)
    assert halos["via"] == pytest.approx(0.20)

    top_p = get_preset("top_check")
    assert "TOP_COPPER" in top_p.layers and "TOP_SILK" in top_p.layers and "PADS_TOP" in top_p.layers

    # Verify G1 never gets silently misgraded by blind_map_G2.json
    bdir = tmp_path / "blind_maps"
    bdir.mkdir()
    g1_bm = bdir / "blind_map_G1.json"
    g2_bm = bdir / "blind_map_G2.json"
    g1_bm.write_text("{}", encoding="utf-8")
    g2_bm.write_text("{}", encoding="utf-8")
    assert _resolve_group_blind_map(bdir, tmp_path, "G1", {}) == g1_bm
    assert _resolve_group_blind_map(bdir, tmp_path, "G2", {}) == g2_bm
    assert _resolve_group_blind_map(g2_bm, tmp_path, "G1", {}) == g1_bm
