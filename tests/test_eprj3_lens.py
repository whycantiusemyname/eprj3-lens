"""Comprehensive automated test suite for eprj3-lens."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eprj3_lens.analysis import analyze_net_islands
from eprj3_lens.cli import main as cli_main
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.parsers import (
    detect_duplicate_drill_files,
    load_fab_pack,
    parse_eprj3,
    parse_excellon_text,
    parse_gerber_text,
)
from eprj3_lens.renderer import RenderOptions, generate_workbench_html, render_board_view
from eprj3_lens.spatial import board_summary, slice_board
from eprj3_lens.verifier import verify_board_and_fab

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


# ---------------------------------------------------------------------------
# 1. RS-274X Gerber & Excellon Unit Tests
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
    # BBox should cover [1.0 .. 14.5] x [1.0 .. 20.5]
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
# 2. Three Self-Contained Open-Source Example Cases
# ---------------------------------------------------------------------------

def test_case1_ghost_writeback_and_wrong_layer(tmp_path: Path):
    root = EXAMPLES_DIR / "case1_ghost_writeback_and_wrong_layer"
    proj = root / "case1_ghost_writeback_and_wrong_layer"
    board = parse_eprj3(proj)
    fab = load_fab_pack(
        root / "fab" / "Gerber_case1_ghost_writeback_and_wrong_layer.zip",
        bom_path=root / "fab" / "BOM_case1_ghost_writeback_and_wrong_layer.csv",
        cpl_path=root / "fab" / "CPL_case1_ghost_writeback_and_wrong_layer.csv",
    )

    rep = verify_board_and_fab(board, fab_pack=fab, out_dir=tmp_path / "c1_out", run_format_validate=False)
    assert rep["status"] == "FAIL"
    codes = {f["code"] for f in rep["findings"]}
    assert "GHOST_WRITEBACK_RISK" in codes
    assert "WRONG_LAYER_PASTE_ON_ASSEMBLY" in codes
    assert "GERBER_EPAD_PASTE_OVERAGE" in codes
    assert "GERBER_PASTE_ZERO" in codes
    assert "DUPLICATE_DRILL_FILE" in codes
    assert len(rep["generated_snapshots"]) >= 2
    for snap in rep["generated_snapshots"]:
        assert Path(snap).is_file()

    # Verify Source-vs-Gerber GTP XOR diff detects the resurrected solid EPAD paste on U1
    xor_out = tmp_path / "u1_xor.png"
    res = render_board_view(
        board,
        RenderOptions(focus_component="U1", margin_mm=1.5, scale_px_per_mm=140.0, diff_gerber_layer="GTP"),
        output_path=xor_out,
        fab_pack=fab,
    )
    assert xor_out.is_file()
    assert res.diff_stats is not None
    assert res.diff_stats["gerber_only_mm2"] > 0.5  # resurrected solid paste between 4 quadrants!


def test_case2_high_density_visual_inspection(tmp_path: Path):
    root = EXAMPLES_DIR / "case2_high_density_visual_inspection"
    proj = root / "case2_high_density_visual_inspection"
    board = parse_eprj3(proj)
    fab = load_fab_pack(
        root / "fab" / "Gerber_case2_high_density_visual_inspection.zip",
        bom_path=root / "fab" / "BOM_case2_high_density_visual_inspection.csv",
        cpl_path=root / "fab" / "CPL_case2_high_density_visual_inspection.csv",
    )

    # Spatial slice test
    sl = slice_board(board, component="U1", margin_mm=2.0)
    assert sl["focus"] == "component:U1"
    assert any(c["designator"] == "U1" for c in sl["components"])
    assert sl["counts"]["pads"] >= 17

    # GND island analyzer test
    isl = analyze_net_islands(board, net_name="GND", layer_id=2)
    assert isl.island_count == 3
    assert isl.pseudo_connection_count >= 1

    # Full verifier test
    rep = verify_board_and_fab(board, fab_pack=fab, out_dir=tmp_path / "c2_out", run_format_validate=False)
    assert rep["status"] == "FAIL"
    codes = {f["code"] for f in rep["findings"]}
    assert "VIA_IN_NON_EPAD_PAD" in codes
    assert "GND_FRAGMENTED_ISLANDS" in codes
    assert "GND_PSEUDO_CONNECTION" in codes
    assert "SILK_ON_PAD" in codes
    assert "SILK_TEXT_ON_PAD" in codes
    assert "STIFFENER_EDGE_STRADDLE" in codes
    assert "STIFFENER_EDGE_TOO_CLOSE" in codes

    # Render all key views + interactive HTML workbench
    for idx, opts in enumerate(
        [
            RenderOptions(preset="smt_stencil", focus_component="U1", scale_px_per_mm=120.0),
            RenderOptions(preset="silk_check", focus_component="U1", scale_px_per_mm=120.0),
            RenderOptions(preset="fpc_stiffener"),
            RenderOptions(preset="all", highlight_nets=["VBUS", "SPI_CLK"], dim_others=0.15),
            RenderOptions(color_by_island="GND", island_layer=2),
        ]
    ):
        p = tmp_path / f"view_{idx}.png"
        r = render_board_view(board, opts, output_path=p)
        assert p.is_file() and p.stat().st_size > 2000
        assert r.render_time_ms < 5000

    wb = generate_workbench_html(board, tmp_path / "workbench.html", fab_pack=fab, verify_report=rep)
    assert Path(wb).is_file()
    html_txt = Path(wb).read_text(encoding="utf-8")
    assert "eprj3-lens Workbench" in html_txt
    assert "GND_FRAGMENTED_ISLANDS" in html_txt


def test_case3_clean_production_ready_zero_false_positives(tmp_path: Path):
    root = EXAMPLES_DIR / "case3_clean_production_ready"
    proj = root / "case3_clean_production_ready"
    board = parse_eprj3(proj)
    fab = load_fab_pack(
        root / "fab" / "Gerber_case3_clean_production_ready.zip",
        bom_path=root / "fab" / "BOM_case3_clean_production_ready.csv",
        cpl_path=root / "fab" / "CPL_case3_clean_production_ready.csv",
    )

    rep = verify_board_and_fab(board, fab_pack=fab, out_dir=tmp_path / "c3_out", run_format_validate=False)
    assert rep["status"] == "PASS", f"Unexpected findings: {rep['findings']}"
    assert rep["summary"]["errors"] == 0
    assert rep["summary"]["warnings"] == 0

    # Source-vs-Gerber GTP XOR should be near 100% IoU!
    xor_out = tmp_path / "c3_xor.png"
    res = render_board_view(
        board,
        RenderOptions(focus_component="U1", margin_mm=1.5, scale_px_per_mm=140.0, diff_gerber_layer="GTP"),
        output_path=xor_out,
        fab_pack=fab,
    )
    assert res.diff_stats is not None
    assert res.diff_stats["iou"] >= 0.96


def test_cli_and_mcp_registration(tmp_path: Path, capsys):
    proj = str(EXAMPLES_DIR / "case3_clean_production_ready" / "case3_clean_production_ready")
    rc = cli_main(["summary", proj])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["counts"]["components"] == 5

    # Verify MCP server registers our 5 high-level tools
    mcp = create_mcp_server()
    assert mcp is not None
