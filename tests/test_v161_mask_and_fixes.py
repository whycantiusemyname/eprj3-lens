"""Synthetic unit tests for v1.6.1 Minimal Universal Polish & Cross-Layer Mask Check Pack.

Covers all v1.6.1 changes with 0 new CLI subcommands, 0 new MCP tools, and 0 new rule IDs:
  1. `fab_pack.load_gerber_pack` empty/whitespace path guard + broken symlink OSError guard
  2. `geometry.gnd_islands` 3D stitched auxiliary-layer bottleneck downgrade to INFO
  3. `view --focus U1,U2` comma-separated union bbox + `--halo "mask:+0.15:#00e5ff"`
  4. `gerber.solder_mask_top/bottom` cross-layer mask checks:
     - Cross-component different-net merged opening (ERROR) & narrow dam (WARNING)
     - EPAD <-> different-net peripheral pin dam (WARNING) & merged opening (ERROR)
     - Same-component non-EPAD fine-pitch peripheral pins skipped (zero FP)
     - Same-layer different-net trace exposed in mask (ERROR) & near mask (WARNING)
     - Non-EPAD tented via in normal SMD pad mask no longer silently exempted (EPAD still exempted)
  5. `geometry.via_pad_clearance` `min_ring_to_mask_mm` (VIA_RING_IN_PAD_MASK & VIA_RING_NEAR_PAD_MASK)
  6. Profile declarative thresholds across `universal`, `jlc-2l-std`, `jlc-4l-std`, and `jlc-fpc`
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

import pytest
from PIL import Image

from eprj3_lens.cli import build_parser
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.models import (
    BoardModel,
    Component,
    DesignRules,
    FabPack,
    Pad,
    PourRegion,
    Track,
    Via,
)
from eprj3_lens.parsers import load_gerber_pack, parse_gerber_text
from eprj3_lens.renderer import RenderOptions, parse_halo_spec, render_board_view
from eprj3_lens.rules import DEFAULT_REGISTRY, load_profile, run_checks
from eprj3_lens.spatial import resolve_focus_bbox


def _rect_gerber_regions(rects: List[Tuple[float, float, float, float]]) -> str:
    """Build a minimal metric RS-274X Gerber string containing filled rectangular regions (mm)."""
    lines = ["%FSLAX45Y45*%", "%MOMM*%", "%LPD*%"]
    for x0, y0, x1, y1 in rects:
        ix0, iy0 = int(round(x0 * 100000)), int(round(y0 * 100000))
        ix1, iy1 = int(round(x1 * 100000)), int(round(y1 * 100000))
        lines.append("G36*")
        lines.append(f"G01X{ix0}Y{iy0}D02*")
        lines.append(f"X{ix1}Y{iy0}D01*")
        lines.append(f"X{ix1}Y{iy1}D01*")
        lines.append(f"X{ix0}Y{iy1}D01*")
        lines.append(f"X{ix0}Y{iy0}D01*")
        lines.append("G37*")
    lines.append("M02*")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 0. Surface-Area Discipline: 0 new CLI subcommands, 0 new MCP tools, 0 new rule IDs
# ---------------------------------------------------------------------------


def test_v161_zero_new_cli_mcp_or_rule_ids():
    parser = build_parser()
    top_choices = set()
    for act in parser._subparsers._actions:
        if hasattr(act, "choices") and isinstance(act.choices, dict):
            top_choices = set(act.choices.keys())
    assert top_choices == {"summary", "slice", "view", "check", "verify", "diff", "workbench", "physics", "mcp"}

    mcp = create_mcp_server()
    assert set(mcp._tool_manager._tools.keys()) == {
        "inspect_board_summary",
        "slice_region",
        "render_view",
        "run_checks",
        "generate_workbench",
        "analyze_physics",
        "diff_revisions",
    }

    # Still exact 18 built-in rules (0 new rule IDs)
    assert len(DEFAULT_REGISTRY) == 18


# ---------------------------------------------------------------------------
# 1. fab_pack.py empty path & broken symlink OSError guard
# ---------------------------------------------------------------------------


def test_v161_fab_pack_empty_path_and_broken_symlink_guard(tmp_path: Path, monkeypatch):
    with pytest.raises(FileNotFoundError):
        load_gerber_pack("")
    with pytest.raises(FileNotFoundError):
        load_gerber_pack("   \t  ")

    # Directory containing a valid GTS file plus a simulated broken symlink raising OSError on is_file()
    gdir = tmp_path / "gerbers"
    gdir.mkdir()
    gts_file = gdir / "Gerber_TopSolderMaskLayer.GTS"
    gts_file.write_text(_rect_gerber_regions([(1.0, 1.0, 2.0, 2.0)]), encoding="utf-8")
    broken = gdir / "broken_link.GTO"
    broken.write_text("dummy", encoding="utf-8")

    orig_is_file = Path.is_file

    def _flaky_is_file(self: Path) -> bool:
        if self.name == "broken_link.GTO":
            raise OSError("Simulated broken reparse point / symlink")
        return orig_is_file(self)

    monkeypatch.setattr(Path, "is_file", _flaky_is_file)
    pack = load_gerber_pack(gdir)
    assert "GTS" in pack.gerbers
    assert "GTO" not in pack.gerbers


# ---------------------------------------------------------------------------
# 2. geometry.gnd_islands 3D stitched auxiliary-layer bottleneck downgrade
# ---------------------------------------------------------------------------


def test_v161_gnd_islands_stitched_auxiliary_neck_downgraded_to_info():
    l2_full = [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0), (0.0, 0.0)]
    # Dumbbell-shaped L1 auxiliary GND pour with a 0.16 mm hair-thin neck (< 0.30 mm)
    l1_dumbbell = [
        (1.0, 1.0), (8.0, 1.0), (8.0, 4.92), (10.0, 4.92), (10.0, 1.0),
        (19.0, 1.0), (19.0, 9.0), (10.0, 9.0), (10.0, 5.08), (8.0, 5.08),
        (8.0, 9.0), (1.0, 9.0), (1.0, 1.0),
    ]

    # Case A: Unbroken L2 primary GND plane + L1 auxiliary dumbbell stitched with GND vias -> INFO!
    board_stitched = BoardModel(
        title="StitchedAuxNeck",
        epcb_path="",
        pours=[
            PourRegion("p_l2", "GND_L2", 2, "GND", l2_full, [[l2_full]]),
            PourRegion("p_l1", "GND_L1", 1, "GND", l2_full, [[l1_dumbbell]]),
        ],
        vias=[
            Via("v_g1", "GND", 4.0, 5.0, 0.5, 0.3),
            Via("v_g2", "GND", 15.0, 5.0, 0.5, 0.3),
        ],
        bbox=(0.0, 0.0, 20.0, 10.0),
    )
    rep_stitched = run_checks(board_stitched, select=["geometry.gnd_islands"], run_format_validate=False)
    necks = [f for f in rep_stitched["findings"] if f["metrics"].get("code") == "GND_PSEUDO_CONNECTION"]
    assert len(necks) == 1
    assert necks[0]["severity"] == "INFO"
    assert necks[0]["metrics"]["layer_id"] == 1
    assert necks[0]["metrics"]["stitched_to_primary_plane"] is True
    assert necks[0]["metrics"]["primary_plane_layer_id"] == 2
    assert rep_stitched["summary"]["warnings"] == 0
    assert rep_stitched["summary"]["errors"] == 0

    # Case B: Same dumbbell on primary L2 plane (no unbroken other-layer plane) -> strictly WARNING!
    board_primary = BoardModel(
        title="PrimaryNeck",
        epcb_path="",
        pours=[PourRegion("p_l2", "GND_L2", 2, "GND", l2_full, [[l1_dumbbell]])],
        vias=[
            Via("v_g1", "GND", 4.0, 5.0, 0.5, 0.3),
            Via("v_g2", "GND", 15.0, 5.0, 0.5, 0.3),
        ],
        bbox=(0.0, 0.0, 20.0, 10.0),
    )
    rep_primary = run_checks(board_primary, select=["geometry.gnd_islands"], run_format_validate=False)
    necks_p = [f for f in rep_primary["findings"] if f["metrics"].get("code") == "GND_PSEUDO_CONNECTION"]
    assert len(necks_p) == 1
    assert necks_p[0]["severity"] == "WARNING"
    assert necks_p[0]["metrics"]["stitched_to_primary_plane"] is False


# ---------------------------------------------------------------------------
# 3. view --focus U1,U2 multi-component union bbox + --halo "mask:+0.15:#00e5ff"
# ---------------------------------------------------------------------------


def test_v161_multi_component_focus_and_mask_halo(tmp_path: Path):
    p_u1 = Pad("p1", "c_u1", "U1", "1", "VCC", 1, 2.0, 3.0, "RECT", 1.0, 1.0, 0.0, top_solder_expansion=0.05)
    p_u2 = Pad("p2", "c_u2", "U2", "1", "GND", 1, 12.0, 8.0, "RECT", 1.0, 1.0, 0.0, top_solder_expansion=0.08)
    board = BoardModel(
        title="FocusHaloBoard",
        epcb_path="",
        components={
            "U1": Component("c_u1", "U1", "fp1", "QFN", "IC1", 1, 2.0, 3.0, 0.0, [p_u1], (1.0, 2.0, 3.0, 4.0)),
            "U2": Component("c_u2", "U2", "fp2", "QFN", "IC2", 1, 12.0, 8.0, 0.0, [p_u2], (11.0, 7.0, 13.0, 9.0)),
        },
        pads=[p_u1, p_u2],
        board_outline=[[(0.0, 0.0), (20.0, 0.0), (20.0, 12.0), (0.0, 12.0), (0.0, 0.0)]],
        bbox=(0.0, 0.0, 20.0, 12.0),
    )

    bb, label = resolve_focus_bbox(board, component="U1,U2", margin_mm=1.0)
    assert label == "components:U1,U2"
    assert bb == pytest.approx((0.0, 1.0, 14.0, 10.0), abs=1e-6)

    # Case-insensitive + whitespace tolerance
    bb2, label2 = resolve_focus_bbox(board, component=" u1 , u2 ", margin_mm=0.5)
    assert label2 == "components:U1,U2"
    assert bb2 == pytest.approx((0.5, 1.5, 13.5, 9.5), abs=1e-6)

    # Missing component raises clear error
    with pytest.raises(ValueError, match="U99"):
        resolve_focus_bbox(board, component="U1,U99")

    # parse_halo_spec supports "mask"
    halos = parse_halo_spec("mask:+0.15:#00e5ff,pad:+0.10:#ffaa00")
    assert halos == {"mask": 0.15, "pad": 0.10}

    # Render without Gerber (uses effective pad solder-mask expansion cleanly)
    out_png = tmp_path / "focus_mask_halo.png"
    res = render_board_view(
        board,
        RenderOptions(
            preset="top_check",
            focus_component="U1,U2",
            margin_mm=1.5,
            halo_spec="mask:+0.15:#00e5ff",
        ),
        output_path=out_png,
    )
    assert res.focus_label == "components:U1,U2"
    assert out_png.is_file() and out_png.stat().st_size > 2000
    with Image.open(out_png) as im:
        assert im.size == (res.width_px, res.height_px)


# ---------------------------------------------------------------------------
# 4. Cross-layer solder-mask checks in gerber.solder_mask_top / bottom
# ---------------------------------------------------------------------------


def test_v161_solder_mask_dam_merged_epad_and_fine_pitch_skip():
    # 1. Cross-component different-net merged opening: R1.1 (VCC) & R2.1 (GND) share one GTS polygon
    p_r1 = Pad("p_r1", "c_r1", "R1", "1", "VCC", 1, 2.0, 5.0, "RECT", 0.6, 0.6, 0.0)
    p_r2 = Pad("p_r2", "c_r2", "R2", "1", "GND", 1, 2.8, 5.0, "RECT", 0.6, 0.6, 0.0)

    # 2. Cross-component different-net narrow dam (0.06 mm gap between GTS openings): C1.1 (SDA) & C2.1 (SCL)
    #    C1.1 pad [5.0..5.6], GTS [4.95..5.65]; C2.1 pad [5.76..6.36], GTS [5.71..6.41] -> dam = 0.06 mm
    p_c1 = Pad("p_c1", "c_c1", "C1", "1", "SDA", 1, 5.30, 5.0, "RECT", 0.6, 0.6, 0.0)
    p_c2 = Pad("p_c2", "c_c2", "C2", "1", "SCL", 1, 6.06, 5.0, "RECT", 0.6, 0.6, 0.0)

    # 3. Same-component EPAD <-> different-net peripheral pin narrow dam (0.07 mm)
    #    U1.EPAD [10.0..12.0], GTS [9.95..12.05]; U1.1 [12.17..12.57], GTS [12.12..12.62] -> dam = 0.07 mm
    #    PLUS U1.2 [12.17..12.57] right next to U1.1 (fine-pitch peripheral pins sharing gang mask!) -> MUST BE SKIPPED!
    p_u1_ep = Pad("p_ep", "c_u1", "U1", "EP", "GND", 1, 11.0, 5.0, "RECT", 2.0, 2.0, 0.0, is_epad=True)
    p_u1_1 = Pad("p_u1_1", "c_u1", "U1", "1", "TX", 1, 12.37, 4.6, "RECT", 0.4, 0.25, 0.0)
    p_u1_2 = Pad("p_u1_2", "c_u1", "U1", "2", "RX", 1, 12.37, 5.0, "RECT", 0.4, 0.25, 0.0)

    # 4. Cross-component SAME-NET merged opening: R3.1 (GND) & R4.1 (GND) -> MUST BE SKIPPED!
    p_r3 = Pad("p_r3", "c_r3", "R3", "1", "GND", 1, 16.0, 5.0, "RECT", 0.6, 0.6, 0.0)
    p_r4 = Pad("p_r4", "c_r4", "R4", "1", "GND", 1, 16.7, 5.0, "RECT", 0.6, 0.6, 0.0)

    board = BoardModel(
        title="MaskDamTestBoard",
        epcb_path="",
        components={
            "R1": Component("c_r1", "R1", "fp", "R", "R", 1, 2.0, 5.0, 0.0, [p_r1], (1.7, 4.7, 2.3, 5.3)),
            "R2": Component("c_r2", "R2", "fp", "R", "R", 1, 2.8, 5.0, 0.0, [p_r2], (2.5, 4.7, 3.1, 5.3)),
            "C1": Component("c_c1", "C1", "fp", "C", "C", 1, 5.3, 5.0, 0.0, [p_c1], (5.0, 4.7, 5.6, 5.3)),
            "C2": Component("c_c2", "C2", "fp", "C", "C", 1, 6.06, 5.0, 0.0, [p_c2], (5.76, 4.7, 6.36, 5.3)),
            "U1": Component("c_u1", "U1", "fp", "QFN", "U", 1, 11.5, 5.0, 0.0, [p_u1_ep, p_u1_1, p_u1_2], (10.0, 4.0, 12.6, 6.0)),
            "R3": Component("c_r3", "R3", "fp", "R", "R", 1, 16.0, 5.0, 0.0, [p_r3], (15.7, 4.7, 16.3, 5.3)),
            "R4": Component("c_r4", "R4", "fp", "R", "R", 1, 16.7, 5.0, 0.0, [p_r4], (16.4, 4.7, 17.0, 5.3)),
        },
        pads=[p_r1, p_r2, p_c1, p_c2, p_u1_ep, p_u1_1, p_u1_2, p_r3, p_r4],
        bbox=(0.0, 0.0, 20.0, 10.0),
    )

    gts_text = _rect_gerber_regions(
        [
            # Merged opening covering R1.1 and R2.1
            (1.65, 4.65, 3.15, 5.35),
            # Separate openings for C1.1 and C2.1 with 0.06 mm dam
            (4.95, 4.65, 5.65, 5.35),
            (5.71, 4.65, 6.41, 5.35),
            # Separate opening for U1.EP
            (9.95, 3.95, 12.05, 6.05),
            # Gang opening covering fine-pitch peripheral pins U1.1 and U1.2 (0.07 mm from U1.EP opening!)
            (12.12, 4.42, 12.62, 5.18),
            # Same-net merged opening covering R3.1 and R4.1
            (15.65, 4.65, 17.05, 5.35),
        ]
    )
    fab = FabPack(source_path="dam.zip", gerbers={"GTS": parse_gerber_text(gts_text, "TopMask.GTS")})

    # Under universal (min_mask_dam_mm=0.0): ONLY real merged opening ERROR for (R1.1, R2.1); 0 narrow-dam warnings, 0 FP on U1.1/U1.2 or R3/R4!
    rep_uni = run_checks(board, fab=fab, profile="universal", select=["gerber.solder_mask_top"], run_format_validate=False)
    codes_uni = [(f["severity"], f["metrics"]["code"], f["metrics"].get("pad_a"), f["metrics"].get("pad_b")) for f in rep_uni["findings"]]
    assert codes_uni == [("ERROR", "GERBER_MASK_OPENING_MERGED", "R1.1", "R2.1")]
    assert rep_uni["findings"][0]["metrics"]["dam_mm"] == 0.0
    assert rep_uni["findings"][0]["metrics"]["gerber_role"] == "GTS"

    # Under jlc-2l-std (min_mask_dam_mm=0.10): catches R1/R2 merged (ERROR) + C1/C2 narrow dam (0.06 mm) + U1.EP <-> U1.1 & U1.2 (0.07 mm),
    # while STILL skipping fine-pitch peripheral pair (U1.1, U1.2) and same-net pair (R3.1, R4.1)!
    rep_2l = run_checks(board, fab=fab, profile="jlc-2l-std", select=["gerber.solder_mask_top"], run_format_validate=False)
    dam_findings = [f for f in rep_2l["findings"] if f["metrics"]["code"] == "GERBER_MASK_DAM_TOO_NARROW"]
    dam_pairs = {(f["metrics"]["pad_a"], f["metrics"]["pad_b"]) for f in dam_findings}
    assert ("C1.1", "C2.1") in dam_pairs
    assert ("U1.EP", "U1.1") in dam_pairs
    assert ("U1.EP", "U1.2") in dam_pairs
    assert ("U1.1", "U1.2") not in dam_pairs
    assert ("R3.1", "R4.1") not in dam_pairs
    assert all(f["severity"] == "WARNING" for f in dam_findings)


def test_v161_solder_mask_trace_exposed_near_and_non_epad_tented_via():
    # Pad U1.1 (VCC) at (5, 5), size 1.0 x 1.0 -> GTS opening [4.45..5.55, 4.45..5.55]
    # Pad U1.EP (GND) at (12, 5), size 2.0 x 2.0 -> GTS opening [10.95..13.05, 3.95..6.05]
    p_smd = Pad("p1", "c_u1", "U1", "1", "VCC", 1, 5.0, 5.0, "RECT", 1.0, 1.0, 0.0)
    p_epad = Pad("p_ep", "c_u1", "U1", "EP", "GND", 1, 12.0, 5.0, "RECT", 2.0, 2.0, 0.0, is_epad=True)

    # Track 1: same-layer (L1) different-net SPI_CLK passing INSIDE U1.1's GTS opening (y=5.48, w=0.20 -> overlaps [5.38..5.55]) -> ERROR!
    tr_exposed = Track("tr_exp", 1, "SPI_CLK", 4.0, 5.48, 6.0, 5.48, 0.20)
    # Track 2: same-layer (L1) different-net I2C_SDA running 0.04 mm from U1.1's GTS opening bottom edge (y=4.45 - 0.04 - 0.10 = 4.31) -> WARNING under jlc-2l-std!
    tr_near = Track("tr_near", 1, "I2C_SDA", 4.0, 4.31, 6.0, 4.31, 0.20)
    # Track 3: opposite-layer (L2) different-net UART_TX directly under U1.1 -> MUST BE SKIPPED!
    tr_bot = Track("tr_bot", 2, "UART_TX", 4.0, 5.0, 6.0, 5.0, 0.25)
    # Track 4: same-layer (L1) SAME-NET VCC entering U1.1 -> MUST BE SKIPPED!
    tr_same = Track("tr_same", 1, "VCC", 4.0, 5.0, 5.0, 5.0, 0.25)

    # Tented via 1 inside normal SMD pad U1.1's mask opening -> MUST NOT be silently exempted anymore!
    v_in_smd = Via("v_smd", "VCC", 5.0, 5.0, 0.5, 0.25, top_solder_expansion=-25.4)
    # Tented via 2 inside EPAD U1.EP's mask opening -> STILL exempted!
    v_in_epad = Via("v_epad", "GND", 12.0, 5.0, 0.5, 0.25, top_solder_expansion=-25.4)

    board = BoardModel(
        title="TraceAndViaMaskBoard",
        epcb_path="",
        components={"U1": Component("c_u1", "U1", "fp", "QFN", "U", 1, 8.5, 5.0, 0.0, [p_smd, p_epad], (4.5, 4.0, 13.0, 6.0))},
        pads=[p_smd, p_epad],
        tracks=[tr_exposed, tr_near, tr_bot, tr_same],
        vias=[v_in_smd, v_in_epad],
        design_rules=DesignRules(solder_via_top_expan_mm=-25.4),
        bbox=(0.0, 0.0, 20.0, 10.0),
    )

    gts_text = _rect_gerber_regions(
        [
            (4.45, 4.45, 5.55, 5.55),
            (10.95, 3.95, 13.05, 6.05),
        ]
    )
    fab = FabPack(source_path="trace_mask.zip", gerbers={"GTS": parse_gerber_text(gts_text, "TopMask.GTS")})

    # Universal: catches exposed trace ERROR + non-EPAD tented via WARNING; skips near trace, bot track, same-net track, and EPAD via!
    rep_uni = run_checks(board, fab=fab, profile="universal", select=["gerber.solder_mask_top"], run_format_validate=False)
    by_code = {f["metrics"]["code"]: f for f in rep_uni["findings"]}
    assert "GERBER_TRACE_EXPOSED_IN_MASK" in by_code
    exp_f = by_code["GERBER_TRACE_EXPOSED_IN_MASK"]
    assert exp_f["severity"] == "ERROR"
    assert exp_f["metrics"]["trace_net"] == "SPI_CLK"
    assert exp_f["metrics"]["pad"] == "U1.1"
    assert exp_f["metrics"]["pad_net"] == "VCC"
    assert exp_f["metrics"]["exposed_area_mm2"] > 0.001
    assert exp_f["metrics"]["gerber_role"] == "GTS"

    assert "GERBER_TRACE_NEAR_MASK_OPENING" not in by_code

    via_warns = [f for f in rep_uni["findings"] if f["metrics"]["code"] == "GERBER_TENTED_VIA_UNEXPECTED_OPENING"]
    assert [f["metrics"]["via_id"] for f in via_warns] == ["v_smd"]

    # jlc-2l-std (min_trace_to_mask_mm=0.08): also catches I2C_SDA near mask opening (0.04 mm < 0.08 mm)
    rep_2l = run_checks(board, fab=fab, profile="jlc-2l-std", select=["gerber.solder_mask_top"], run_format_validate=False)
    near_warns = [f for f in rep_2l["findings"] if f["metrics"]["code"] == "GERBER_TRACE_NEAR_MASK_OPENING"]
    assert len(near_warns) == 1
    assert near_warns[0]["severity"] == "WARNING"
    assert near_warns[0]["metrics"]["trace_net"] == "I2C_SDA"
    assert near_warns[0]["metrics"]["clearance_mm"] == pytest.approx(0.04, abs=0.01)


# ---------------------------------------------------------------------------
# 5. geometry.via_pad_clearance min_ring_to_mask_mm & profile thresholds
# ---------------------------------------------------------------------------


def test_v161_via_pad_clearance_ring_to_mask_and_profiles():
    # Pad R1.1 at (5.0, 5.0), width=1.0 (x in [4.5, 5.5]), solder expansion = 0.10 mm (mask edge at x = 5.60)
    p_r1 = Pad("p1", "c_r1", "R1", "1", "VCC", 1, 5.0, 5.0, "RECT", 1.0, 1.0, 0.0, top_solder_expansion=0.10)

    # Via 1 (OD=0.50 -> r=0.25) at x=5.82: ring_edge_to_pad = 5.82 - 0.25 - 5.5 = 0.07 mm (>= 0.05 copper ok!),
    #   but ring_to_mask = 0.07 - 0.10 = -0.03 mm (intrudes into pad mask opening!) -> VIA_RING_IN_PAD_MASK even in universal!
    v_in_mask = Via("v_in_mask", "VCC", 5.82, 5.0, 0.50, 0.25)

    # Via 2 (OD=0.50 -> r=0.25) at x=4.10: ring_edge_to_pad = 4.5 - (4.10 + 0.25) = 0.15 mm,
    #   ring_to_mask = 0.15 - 0.10 = 0.05 mm -> clean in universal (0.0), WARNING in jlc-2l-std (0.08) & jlc-fpc (0.15)!
    v_near_mask = Via("v_near_mask", "GND", 4.10, 5.0, 0.50, 0.25)

    board = BoardModel(
        title="ViaMaskClearanceBoard",
        epcb_path="",
        components={"R1": Component("c_r1", "R1", "fp", "R", "R", 1, 5.0, 5.0, 0.0, [p_r1], (4.5, 4.5, 5.5, 5.5))},
        pads=[p_r1],
        vias=[v_in_mask, v_near_mask],
        bbox=(0.0, 0.0, 12.0, 10.0),
    )

    rep_uni = run_checks(board, profile="universal", select=["geometry.via_pad_clearance"], run_format_validate=False)
    uni_items = [(f["severity"], f["metrics"]["code"], f["metrics"]["via_id"]) for f in rep_uni["findings"]]
    assert uni_items == [("WARNING", "VIA_RING_IN_PAD_MASK", "v_in_mask")]
    assert rep_uni["findings"][0]["metrics"]["ring_edge_to_mask_mm"] == pytest.approx(-0.03, abs=0.002)

    rep_2l = run_checks(board, profile="jlc-2l-std", select=["geometry.via_pad_clearance"], run_format_validate=False)
    items_2l = {(f["severity"], f["metrics"]["code"], f["metrics"]["via_id"]) for f in rep_2l["findings"]}
    assert items_2l == {
        ("WARNING", "VIA_RING_IN_PAD_MASK", "v_in_mask"),
        ("WARNING", "VIA_RING_NEAR_PAD_MASK", "v_near_mask"),
    }

    # Verify declarative YAML profile parameters directly
    p_2l = load_profile("jlc-2l-std")["rules"]
    p_4l = load_profile("jlc-4l-std")["rules"]
    p_fpc = load_profile("jlc-fpc")["rules"]
    for prof in (p_2l, p_4l):
        assert prof["geometry.via_pad_clearance"]["params"]["min_ring_to_mask_mm"] == 0.08
        assert prof["gerber.solder_mask_top"]["params"]["min_mask_dam_mm"] == 0.10
        assert prof["gerber.solder_mask_top"]["params"]["min_trace_to_mask_mm"] == 0.08
        assert prof["gerber.solder_mask_bottom"]["params"]["min_mask_dam_mm"] == 0.10
        assert prof["gerber.solder_mask_bottom"]["params"]["min_trace_to_mask_mm"] == 0.08
    assert p_fpc["geometry.via_pad_clearance"]["params"]["min_ring_to_mask_mm"] == 0.15
    assert p_fpc["gerber.solder_mask_top"]["params"]["min_mask_dam_mm"] == 0.30
    assert p_fpc["gerber.solder_mask_top"]["params"]["min_trace_to_mask_mm"] == 0.18
    assert p_fpc["gerber.solder_mask_bottom"]["params"]["min_mask_dam_mm"] == 0.30
    assert p_fpc["gerber.solder_mask_bottom"]["params"]["min_trace_to_mask_mm"] == 0.18
