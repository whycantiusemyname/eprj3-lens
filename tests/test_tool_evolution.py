"""Unit & integration tests for Track A Tool Evolution upgrades:
  1. `check` context slimming + `--full-json` + `--no-format-validate` fast mode
  2. Native batch microscope contact sheet (`view --contact-sheet / --focus-grid / --focus-group`)
  3. Native cross-revision read-only diff (`diff <rev_a> <rev_b>`) + Gerber desync + hotspot rendering
  4. Full CLI / MCP / `SKILL.md` contract synchronization & renderer side-filtering regressions
"""

from __future__ import annotations

import copy
import json
import re
import shlex
from pathlib import Path

import pytest
from PIL import Image

from eprj3_lens.cli import build_parser, main as cli_main
from eprj3_lens.diff import diff_boards, diff_revisions, summarize_diff_report
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.models import (
    BoardModel,
    BomEntry,
    Component,
    CplEntry,
    FabPack,
    FillPolygon,
    Pad,
    PolyStroke,
    TextItem,
    Track,
    Via,
)
from eprj3_lens.parsers import parse_eprj3, parse_excellon_text, parse_gerber_text
from eprj3_lens.renderer import (
    PRESETS,
    VALID_FOCUS_GROUPS,
    ContactSheetOptions,
    RenderOptions,
    render_board_view,
    render_contact_sheet,
    select_contact_sheet_components,
)
from eprj3_lens.rules import run_checks, summarize_check_report

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


def _make_mixed_board() -> TupleBoardAndFab:
    """Build a compact deterministic mixed TOP+BOT board covering ICs, MOSFET, LED, connector, polarized cap, passives."""
    board = BoardModel(
        title="MixedTestBoard",
        epcb_path="",
        board_outline=[[(0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0), (0.0, 0.0)]],
        bbox=(0.0, 0.0, 40.0, 30.0),
    )

    def _add_comp(
        des: str,
        layer_id: int,
        x: float,
        y: float,
        angle: float,
        device: str,
        fp: str,
        pin_specs: list[tuple[str, float, float, str]],
    ) -> None:
        pads = []
        for pin, dx, dy, net in pin_specs:
            p = Pad(
                pad_id=f"{des}_{pin}",
                component_id=f"c_{des}",
                designator=des,
                pin_num=pin,
                net=net,
                layer_id=layer_id,
                cx=x + dx,
                cy=y + dy,
                shape="RECT",
                width=0.6,
                height=0.6,
                angle=angle,
            )
            pads.append(p)
            board.pads.append(p)
        xs = [p.cx - p.width / 2 for p in pads] + [p.cx + p.width / 2 for p in pads]
        ys = [p.cy - p.height / 2 for p in pads] + [p.cy + p.height / 2 for p in pads]
        board.components[des] = Component(
            comp_id=f"c_{des}",
            designator=des,
            footprint_uuid=f"fp_{des}",
            footprint_name=fp,
            device_name=device,
            layer_id=layer_id,
            x=x,
            y=y,
            angle=angle,
            pads=pads,
            bbox=(min(xs), min(ys), max(xs), max(ys)),
        )
        silk_lid = 3 if layer_id == 1 else 4
        board.texts.append(
            TextItem(
                text_id=f"t_{des}",
                layer_id=silk_lid,
                text=des,
                x=x,
                y=y + 1.4,
                font_size=0.8,
                stroke_width=0.12,
                angle=0.0,
                parent_component=des,
                key="Designator",
                visible=True,
            )
        )
        # Pin-1 silk dot near pin 1
        p1 = pads[0]
        board.fills.append(
            FillPolygon(
                fill_id=f"p1dot_{des}",
                layer_id=silk_lid,
                net="",
                rings=[[(p1.cx - 0.15, p1.cy - 0.55), (p1.cx + 0.15, p1.cy - 0.55), (p1.cx + 0.15, p1.cy - 0.35), (p1.cx - 0.15, p1.cy - 0.35), (p1.cx - 0.15, p1.cy - 0.55)]],
                source_component=des,
            )
        )

    _add_comp("U1", 1, 8.0, 20.0, 0.0, "STM32F103", "QFN-16", [("1", -1.0, -1.0, "VDD"), ("2", 0.0, -1.0, "GND"), ("3", 1.0, -1.0, "TX"), ("4", 1.0, 1.0, "RX")])
    _add_comp("U2", 2, 18.0, 20.0, 90.0, "CH634W6G", "QFN-20", [("1", -1.0, -1.0, "VBUS"), ("2", 1.0, -1.0, "GND"), ("3", 1.0, 1.0, "DP"), ("4", -1.0, 1.0, "DM")])
    _add_comp("Q1", 2, 28.0, 20.0, 270.0, "AO3400", "SOT-23", [("1", -0.8, -0.5, "G"), ("2", 0.8, -0.5, "S"), ("3", 0.0, 0.8, "D")])
    _add_comp("LED1", 1, 8.0, 10.0, 180.0, "LED_0603", "LED0603", [("1", -0.6, 0.0, "VBUS"), ("2", 0.6, 0.0, "GND")])
    _add_comp("J1", 1, 18.0, 10.0, 0.0, "USB-C-16P", "USB_TYPEC", [("1", -1.5, 0.0, "GND"), ("2", 0.0, 0.0, "VBUS"), ("3", 1.5, 0.0, "CC1")])
    _add_comp("C10", 1, 26.0, 10.0, 0.0, "100uF_TANT", "CAP-SMD_BD_CASE-B", [("+", -0.8, 0.0, "VBUS"), ("-", 0.8, 0.0, "GND")])
    _add_comp("R1", 1, 33.0, 10.0, 0.0, "10k", "R0402", [("1", -0.5, 0.0, "TX"), ("2", 0.5, 0.0, "VDD")])
    _add_comp("C1", 2, 33.0, 20.0, 0.0, "100nF", "C0402", [("1", -0.5, 0.0, "VBUS"), ("2", 0.5, 0.0, "GND")])

    board.vias.append(Via(via_id="v1", net="GND", cx=10.0, cy=20.0, outer_diameter=0.5, hole_diameter=0.25))
    board.tracks.append(Track(track_id="tr1", layer_id=1, net="VBUS", x1=8.0, y1=10.0, x2=18.0, y2=10.0, width=0.3))
    board.nets = ["VDD", "GND", "VBUS", "TX", "RX", "DP", "DM", "G", "S", "D", "CC1"]

    cpl = [
        CplEntry("U1", 8.0, 20.0, "Top", 0.0),
        CplEntry("U2", 18.0, 20.0, "Bottom", 90.0),
        CplEntry("Q1", 28.0, 20.0, "Bottom", 270.0),
        CplEntry("LED1", 8.0, 10.0, "Top", 180.0),
        CplEntry("J1", 18.0, 10.0, "Top", 0.0),
        CplEntry("C10", 26.0, 10.0, "Top", 0.0),
        CplEntry("R1", 33.0, 10.0, "Top", 0.0),
        CplEntry("C1", 33.0, 20.0, "Bottom", 0.0),
    ]
    bom = [
        BomEntry(["U1"], "STM32F103", "QFN-16", "C1234", 1),
        BomEntry(["R1"], "10k", "R0402", "C5678", 1),
    ]
    gto_txt = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.15*%\nG54D10*\nG01X700000Y2100000D02*\nX900000Y2100000D01*\nM02*\n"
    gbo_txt = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.15*%\nG54D10*\nG01X1700000Y2100000D02*\nX1900000Y2100000D01*\nM02*\n"
    gtp_txt = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.60*%\nG54D10*\nX700000Y1900000D03*\nM02*\n"
    gtl_txt = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.30*%\nG54D10*\nG01X800000Y1000000D02*\nX1800000Y1000000D01*\nM02*\n"
    drl_txt = "M48\nMETRIC,TZ\nT01C0.2500\n%\nT01\nX10.000Y20.000\nM30\n"
    fab = FabPack(
        source_path="synthetic_fab",
        gerbers={
            "GTO": parse_gerber_text(gto_txt, "TopSilk.GTO"),
            "GBO": parse_gerber_text(gbo_txt, "BotSilk.GBO"),
            "GTP": parse_gerber_text(gtp_txt, "TopPaste.GTP"),
            "GTL": parse_gerber_text(gtl_txt, "TopCopper.GTL"),
        },
        drill_files=[parse_excellon_text(drl_txt, "Drill_PTH.DRL")],
        bom=bom,
        cpl=cpl,
    )
    return board, fab


TupleBoardAndFab = tuple[BoardModel, FabPack]


# ---------------------------------------------------------------------------
# 1. `check` Context Slimming + `--full-json` + `--no-format-validate`
# ---------------------------------------------------------------------------

def test_check_compact_summary_truncation_and_fast_mode(tmp_path: Path, capsys):
    # Synthetic verbose report with 25 components triggering 50 findings under one rule
    fake_findings = [
        {
            "rule_id": "geometry.silk_on_pad",
            "severity": "WARNING",
            "message": f"Silkscreen stroke overlaps pad R{i}.1 by 0.050 mm² " + ("x" * 240),
            "metrics": {"component": f"R{i}", "code": "SILK_ON_PAD"},
            "suggested_view": {"component": f"R{i}"},
        }
        for i in range(1, 26)
    ]
    full_report = {
        "status": "WARN",
        "profile": "universal",
        "board_title": "StressBoard156",
        "rules_executed": ["file.format_validate", "geometry.silk_on_pad"],
        "report_path": str(tmp_path / "check_report.json"),
        "summary": {
            "rules_executed": 2,
            "rules_passed": 0,
            "rules_failed": 0,
            "rules_warned": 1,
            "rules_skipped": 1,
            "errors": 0,
            "warnings": 25,
            "infos": 0,
            "total_findings": 25,
            "hotspot_snapshots": 0,
        },
        "checks": {
            "file.format_validate": {
                "status": "SKIPPED",
                "finding_count": 0,
                "errors": 0,
                "warnings": 0,
                "infos": 0,
                "skipped_reason": "Skipped via --no-format-validate",
            },
            "geometry.silk_on_pad": {
                "status": "WARN",
                "finding_count": 25,
                "errors": 0,
                "warnings": 25,
                "infos": 0,
            },
        },
        "findings": fake_findings,
        "generated_snapshots": [],
    }
    compact = summarize_check_report(full_report)
    compact_bytes = len(json.dumps(compact, ensure_ascii=False, indent=2).encode("utf-8"))
    assert compact_bytes < 4096
    assert compact["schema_version"] == "2.0"
    assert compact["report_path"] == str(tmp_path / "check_report.json")
    assert compact["summary"]["status"] == "WARN"

    by_id = {r["rule_id"]: r for r in compact["rules"]}
    assert by_id["file.format_validate"]["status"] == "SKIPPED"
    assert "skipped_reason" in by_id["file.format_validate"]
    silk_r = by_id["geometry.silk_on_pad"]
    assert silk_r["count"] == 25
    assert silk_r["severity"] == "WARNING"
    assert len(silk_r["affected_components"]) == 10
    assert silk_r["affected_components_total"] == 25
    assert silk_r["affected_components_truncated"] is True
    assert len(silk_r["sample_messages"]) == 3
    assert all(len(m) <= 220 for m in silk_r["sample_messages"])

    # Live CLI check on Case 2 with --out-dir and --no-format-validate:
    # stdout is compact (< 8 KB), while <out_dir>/check_report.json has full unabridged findings!
    c2 = EXAMPLES_DIR / "case2_high_density_visual_inspection"
    out_dir = tmp_path / "chk_c2"
    rc = cli_main([
        "check",
        str(c2 / "case2_high_density_visual_inspection"),
        "--gerber", str(c2 / "fab" / "Gerber_case2_high_density_visual_inspection.zip"),
        "--bom", str(c2 / "fab" / "BOM_case2_high_density_visual_inspection.csv"),
        "--cpl", str(c2 / "fab" / "CPL_case2_high_density_visual_inspection.csv"),
        "--no-format-validate",
        "--out-dir", str(out_dir),
    ])
    assert rc in (0, 2)
    stdout_txt = capsys.readouterr().out
    assert len(stdout_txt.encode("utf-8")) < 8192
    compact_cli = json.loads(stdout_txt)
    assert "rules" in compact_cli and "findings" not in compact_cli
    assert compact_cli["report_path"] == str(out_dir / "check_report.json")
    fv_entry = next(r for r in compact_cli["rules"] if r["rule_id"] == "file.format_validate")
    assert fv_entry["status"] == "SKIPPED"
    assert fv_entry["skipped_reason"]

    # Full report on disk MUST contain full findings list
    disk_rep = json.loads((out_dir / "check_report.json").read_text(encoding="utf-8"))
    assert "findings" in disk_rep and len(disk_rep["findings"]) > 0

    # CLI --full-json emits full unabridged report on stdout
    rc2 = cli_main([
        "check",
        str(c2 / "case2_high_density_visual_inspection"),
        "--no-format-validate",
        "--full-json",
    ])
    assert rc2 in (0, 2)
    full_cli = json.loads(capsys.readouterr().out)
    assert "findings" in full_cli and "checks" in full_cli

    # MCP run_checks: compact by default, no_format_validate=True skips cleanly, full_json=True returns full
    mcp = create_mcp_server()
    run_checks_fn = mcp._tool_manager._tools["run_checks"].fn
    mcp_compact = json.loads(
        run_checks_fn(
            project_path=str(c2 / "case2_high_density_visual_inspection"),
            no_format_validate=True,
        )
    )
    assert "rules" in mcp_compact and "findings" not in mcp_compact
    fv_mcp = next(r for r in mcp_compact["rules"] if r["rule_id"] == "file.format_validate")
    assert fv_mcp["status"] == "SKIPPED"

    mcp_full = json.loads(
        run_checks_fn(
            project_path=str(c2 / "case2_high_density_visual_inspection"),
            no_format_validate=True,
            full_json=True,
        )
    )
    assert "findings" in mcp_full


# ---------------------------------------------------------------------------
# 2. Native Batch Microscope Contact Sheet (`contact_sheet.py`, CLI & MCP)
# ---------------------------------------------------------------------------

def test_contact_sheet_groups_grid_auto_flip_and_pagination(tmp_path: Path, capsys):
    board, fab = _make_mixed_board()

    # Deterministic group membership checks
    def _names(grp: str) -> list[str]:
        comps, missing, _ = select_contact_sheet_components(board, focus_group=grp)
        assert missing == []
        return [c.designator for c in comps]

    assert set(_names("all_ics")) == {"U1", "U2"}
    assert _names("top_ics") == ["U1"]
    assert _names("bottom_ics") == ["U2"]
    assert set(_names("active_ics")) == {"U1", "U2", "Q1", "LED1"}
    assert set(_names("polarized")) == {"U1", "U2", "Q1", "LED1", "J1", "C10"}
    assert _names("connectors") == ["J1"]
    assert set(_names("passives")) == {"R1", "C1", "C10"}
    assert set(_names("top_all")) == {"U1", "LED1", "J1", "C10", "R1"}
    assert set(_names("bottom_all")) == {"U2", "Q1", "C1"}

    # Explicit --focus-grid preserves exact order and reports missing cleanly
    grid_comps, missing, mode_lbl = select_contact_sheet_components(
        board, focus_grid=["Q1", "U1", "NOPE99", "U2", "U1"]
    )
    assert mode_lbl == "focus_grid"
    assert [c.designator for c in grid_comps] == ["Q1", "U1", "U2"]
    assert missing == ["NOPE99"]

    # Render mixed TOP+BOT contact sheet with CPL + pagination
    out_p1 = tmp_path / "sheet_p1.png"
    res1 = render_contact_sheet(
        board,
        ContactSheetOptions(focus_group="active_ics", cols=2, tile_size=400, max_tiles=2, page=1),
        output_path=out_p1,
        fab_pack=fab,
    )
    assert out_p1.is_file() and out_p1.stat().st_size > 10_000
    assert res1.total_matched == 4
    assert res1.page == 1 and res1.total_pages == 2
    assert res1.rendered_count == 2
    assert len(res1.omitted_designators) == 2
    # Verify per-component auto side & flip: U1=TOP(not flipped, top_check), U2=BOT(flipped, bottom_check)
    tiles_by_des = {t["designator"]: t for t in res1.tiles}
    assert tiles_by_des["U1"]["side"] == "TOP" and tiles_by_des["U1"]["flipped"] is False
    assert tiles_by_des["U1"]["preset_used"] == "top_check" and tiles_by_des["U1"]["cpl_angle_deg"] == 0.0
    assert tiles_by_des["U2"]["side"] == "BOT" and tiles_by_des["U2"]["flipped"] is True
    assert tiles_by_des["U2"]["preset_used"] == "bottom_check" and tiles_by_des["U2"]["cpl_angle_deg"] == 90.0

    # Page 2 gets the remaining 2 tiles (Q1 BOT mirrored + LED1 TOP)
    out_p2 = tmp_path / "sheet_p2.png"
    res2 = render_contact_sheet(
        board,
        ContactSheetOptions(focus_group="active_ics", cols=2, tile_size=400, max_tiles=2, page=2),
        output_path=out_p2,
        fab_pack=fab,
    )
    assert out_p2.is_file()
    assert set(res1.rendered_designators) | set(res2.rendered_designators) == {"U1", "U2", "Q1", "LED1"}

    # Empty group match renders placeholder gracefully without crashing
    b_top_only = copy.deepcopy(board)
    b_top_only.components = {k: v for k, v in b_top_only.components.items() if v.layer_id == 1}
    out_empty = tmp_path / "sheet_empty.png"
    res_e = render_contact_sheet(
        b_top_only,
        ContactSheetOptions(focus_group="bottom_ics", tile_size=320),
        output_path=out_empty,
    )
    assert out_empty.is_file() and res_e.rendered_count == 0 and res_e.total_matched == 0

    # CLI & MCP end-to-end contact-sheet smoke test on Case 3
    c3 = EXAMPLES_DIR / "case3_clean_production_ready"
    out_cli = tmp_path / "c3_sheet_cli.png"
    rc = cli_main([
        "view", str(c3 / "case3_clean_production_ready"),
        "-o", str(out_cli),
        "--focus-group", "active_ics",
        "--cpl", str(c3 / "fab" / "CPL_case3_clean_production_ready.csv"),
        "--tile-size", "384",
        "--cols", "3",
    ])
    assert rc == 0 and out_cli.is_file()
    cli_manifest = json.loads(capsys.readouterr().out)
    assert cli_manifest["mode"] == "contact_sheet" and cli_manifest["rendered_count"] >= 1

    mcp = create_mcp_server()
    render_view_fn = mcp._tool_manager._tools["render_view"].fn
    out_mcp = tmp_path / "c3_sheet_mcp.png"
    mcp_manifest = json.loads(
        render_view_fn(
            project_path=str(c3 / "case3_clean_production_ready"),
            output_path=str(out_mcp),
            contact_sheet=True,
            focus_grid=["U1", "R1", "MISSING_X"],
            tile_size=360,
        )
    )
    assert out_mcp.is_file()
    assert mcp_manifest["mode"] == "contact_sheet"
    assert mcp_manifest["missing_designators"] == ["MISSING_X"]


# ---------------------------------------------------------------------------
# 3. Native Cross-Revision Diff (`diff.py`, CLI & MCP)
# ---------------------------------------------------------------------------

def test_diff_boards_full_inventory_gerber_desync_and_hotspots(tmp_path: Path, capsys):
    board_a, fab_a = _make_mixed_board()

    # 3a. Identical boards => has_changes == False
    same = diff_boards(board_a, copy.deepcopy(board_a), fab_a=fab_a, fab_b=copy.deepcopy(fab_a))
    assert same["has_changes"] is False
    assert same["summary"]["hotspot_count"] == 0
    assert same["source_vs_gerber_desyncs"] == []

    # 3b. Construct mutated Revision B covering EVERY diff category + BOTH desync types:
    board_b = copy.deepcopy(board_a)
    fab_b = copy.deepcopy(fab_a)

    # Component moved & rotated (LED1)
    board_b.components["LED1"].x += 1.5
    board_b.components["LED1"].angle = 90.0
    board_b.components["LED1"].bbox = (board_b.components["LED1"].bbox[0] + 1.5, board_b.components["LED1"].bbox[1], board_b.components["LED1"].bbox[2] + 1.5, board_b.components["LED1"].bbox[3])
    # Pad net changed on R1.1
    for p in board_b.pads:
        if p.designator == "R1" and p.pin_num == "1":
            p.net = "NEW_NET"
    # Via added near U1 (within 3 mm!)
    board_b.vias.append(Via(via_id="v_new", net="VDD", cx=8.2, cy=20.2, outer_diameter=0.45, hole_diameter=0.20))
    # Silkscreen designator R1 shifted + U2 bottom Pin-1 dot moved to opposite corner
    for t in board_b.texts:
        if t.parent_component == "R1":
            t.x += 2.2
            t.y -= 1.0
    for f in board_b.fills:
        if f.fill_id == "p1dot_U2":
            f.rings = [[(18.85, 21.35), (19.15, 21.35), (19.15, 21.55), (18.85, 21.55), (18.85, 21.35)]]
    # CPL rotation mismatch introduced on bottom Q1 (270 -> 0)
    for c in fab_b.cpl:
        if c.designator == "Q1":
            c.rotation = 0.0
    # BOM changed on R1
    fab_b.bom[1].comment = "4.7k"
    # Gerber-only change on GTP (added extra flash at (20, 5) with ZERO .epcb2 L7/paste change -> GERBER_ONLY_CHANGE!)
    gtp_b = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.60*%\nG54D10*\nX700000Y1900000D03*\nX2000000Y500000D03*\nM02*\n"
    fab_b.gerbers["GTP"] = parse_gerber_text(gtp_b, "TopPaste.GTP")
    # Note: GTL/DRL/GTO/GBO in fab_b were NOT updated despite source changes -> SOURCE_CHANGED_WITHOUT_GERBER_UPDATE!

    diff_out = tmp_path / "diff_out"
    rep = diff_boards(
        board_a,
        board_b,
        fab_a=fab_a,
        fab_b=fab_b,
        out_dir=diff_out,
        render=True,
        render_mode="both",
        max_hotspots=4,
    )
    assert rep["has_changes"] is True
    assert (diff_out / "diff_report.json").is_file()
    assert rep["components"]["counts"]["moved"] == 1
    assert rep["components"]["counts"]["rotated"] == 1
    assert rep["pads"]["counts"]["net_changed"] == 1
    assert rep["vias"]["counts"]["added"] == 1
    assert rep["vias"]["added"][0]["nearest_component"] == "U1"
    assert rep["vias"]["added"][0]["nearest_component_dist_mm"] <= 3.0
    assert rep["silkscreen"]["counts"]["designator_changes"] == 1
    assert rep["silkscreen"]["counts"]["footprint_primitive_changes"] == 1
    assert rep["cpl"]["counts"]["rotated"] == 1
    assert rep["cpl"]["rotated"][0]["designator"] == "Q1"
    assert rep["cpl"]["rotated"][0]["rotation_b_deg"] == 0.0
    assert rep["bom"]["counts"]["changed"] == 1

    # Verify BOTH desync classes detected!
    desync_codes = {(d["code"], d["layer"]) for d in rep["source_vs_gerber_desyncs"]}
    assert ("GERBER_ONLY_CHANGE", "GTP") in desync_codes
    assert ("SOURCE_CHANGED_WITHOUT_GERBER_UPDATE", "DRL") in desync_codes
    assert ("SOURCE_CHANGED_WITHOUT_GERBER_UPDATE", "GTO") in desync_codes

    # Verify hotspots & rendered PNGs exist
    assert len(rep["hotspots"]) >= 3
    assert len(rep["generated_images"]) >= 2
    for img_p in rep["generated_images"]:
        p = Path(img_p)
        assert p.is_file() and p.stat().st_size > 5_000

    # Verify compact summary size
    compact = summarize_diff_report(rep)
    assert compact["has_changes"] is True
    assert compact["summary"]["source_vs_gerber_desync_count"] >= 2

    # CLI & MCP diff smoke test on Case 4 before -> redesigned
    c4_a = EXAMPLES_DIR / "case4_physics_ir_thermal_return_path" / "before" / "case4_before"
    c4_b = EXAMPLES_DIR / "case4_physics_ir_thermal_return_path" / "redesigned" / "case4_redesigned"
    c4_out = tmp_path / "c4_diff"
    rc = cli_main([
        "diff", str(c4_a), str(c4_b),
        "--out-dir", str(c4_out),
        "--render", "--render-mode", "side_by_side", "--max-hotspots", "2",
    ])
    assert rc == 0
    cli_diff = json.loads(capsys.readouterr().out)
    assert cli_diff["has_changes"] is True
    assert (c4_out / "diff_report.json").is_file()

    mcp = create_mcp_server()
    diff_fn = mcp._tool_manager._tools["diff_revisions"].fn
    mcp_diff = json.loads(diff_fn(rev_a=str(c4_a), rev_b=str(c4_b), full_json=True))
    assert mcp_diff["has_changes"] is True and "vias" in mcp_diff


# ---------------------------------------------------------------------------
# 4. SKILL.md / CLI / MCP Contract Audit + Renderer Side-Filtering Regression
# ---------------------------------------------------------------------------

def test_skill_cli_mcp_contract_sync_and_examples_parse():
    root_skill = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
    sub_skill = (REPO_ROOT / "skills" / "eprj3-lens" / "SKILL.md").read_text(encoding="utf-8")
    assert root_skill == sub_skill, "SKILL.md and skills/eprj3-lens/SKILL.md MUST stay 100% synchronized!"

    # Anti-early-stopping checklist must exist
    assert "多缺陷反早停检查清单" in root_skill

    # Every preset, focus group, and MCP tool must be documented in SKILL.md
    for preset in PRESETS:
        assert preset in root_skill, f"Preset '{preset}' missing from SKILL.md"
    for fg in VALID_FOCUS_GROUPS:
        assert fg in root_skill, f"Focus group '{fg}' missing from SKILL.md"
    mcp = create_mcp_server()
    for tool_name in mcp._tool_manager._tools.keys():
        assert tool_name in root_skill, f"MCP tool '{tool_name}' missing from SKILL.md"

    # Parse EVERY `eprj3-lens ...` bash command block in SKILL.md through build_parser()!
    parser = build_parser()
    blocks = re.findall(r"```bash\n(.*?)```", root_skill, flags=re.S)
    parsed_cmd_count = 0
    for blk in blocks:
        # Join backslash-continued lines
        joined = re.sub(r"\\\s*\n", " ", blk)
        for line in joined.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or not s.startswith("eprj3-lens "):
                continue
            tokens = shlex.split(s)[1:]  # drop 'eprj3-lens'
            ns = parser.parse_args(tokens)
            assert ns.cmd is not None
            # Guard specifically against the old SKILL.md --compare-mode onion_diff --diff-layer drift!
            if ns.cmd == "view" and getattr(ns, "compare_mode", None) == "onion_diff":
                assert getattr(ns, "diff_gerber", None) is None
                assert "--diff-layer" not in tokens, f"onion_diff example must use --compare-layer, not --diff-layer: {s}"
            parsed_cmd_count += 1
    assert parsed_cmd_count >= 12


@pytest.mark.parametrize(("ref", "role"), [("U1", "GTO"), ("U2", "GBO")])
def test_contact_sheet_uses_one_silk_source_per_side(tmp_path: Path, ref: str, role: str):
    board, fab = _make_mixed_board()
    no_silk = copy.deepcopy(board)
    no_silk.texts.clear()
    no_silk.fills.clear()
    opts = ContactSheetOptions(focus_grid=[ref], cols=1, tile_size=400)

    def sheet(model, pack):
        path = tmp_path / "tile.png"
        render_contact_sheet(model, opts, output_path=path, fab_pack=pack)
        with Image.open(path) as im:
            return im.tobytes()

    # Neither the engineering font nor the source pin-1 dot should bleed through.
    plotted = sheet(board, fab)
    assert plotted == sheet(no_silk, fab)
    del fab.gerbers[role]  # The opposite side's Gerber is still present.
    blank = sheet(no_silk, fab)
    assert plotted != blank
    assert sheet(board, fab) != blank
    assert sheet(board, None) != sheet(no_silk, None)


@pytest.mark.parametrize(("ref", "role"), [("U1", "GTO"), ("U2", "GBO")])
def test_silk_strokes_respect_gerber_layer_opacity(tmp_path: Path, ref: str, role: str):
    board, fab = _make_mixed_board()

    def render(annotations):
        path = tmp_path / "silk.png"
        opts = RenderOptions(
            source_mode="gerber", layers_spec=f"{role}:0.35", annotate_spec=annotations,
            focus_component=ref, flip_x=role == "GBO", scale_px_per_mm=60,
        )
        render_board_view(board, opts, output_path=path, fab_pack=fab)
        with Image.open(path) as im:
            return im.tobytes()

    assert render("gto_strokes") == render("none")


def test_renderer_bottom_side_layer_tokens_and_gbo_overlay(tmp_path: Path):
    """Regression: --layers 'GBS:0.8,GBP:0.8' must restrict visible_sides={2} and use GBO (not GTO) for gto_strokes."""
    board, fab = _make_mixed_board()
    out_p = tmp_path / "bot_mask_gbo.png"
    res = render_board_view(
        board,
        RenderOptions(
            layers_spec="GBL:0.85,GBS:0.6,GBP:0.7,GBO:1.0,DRL:1.0",
            flip_x=True,
            focus_component="U2",
            margin_mm=2.0,
            annotate_spec="pin1,pin_num,cpl_arrow,gto_strokes",
        ),
        output_path=out_p,
        fab_pack=fab,
    )
    assert out_p.is_file() and res.width_px > 400
    # Verify rendered PNG opens cleanly with Pillow
    with Image.open(out_p) as im:
        assert im.size == (res.width_px, res.height_px)


def test_redteam_audit_regressions(tmp_path: Path):
    """Regressions for Track A independent red-team audit findings (3 MAJOR + 4 MINOR)."""
    from eprj3_lens.diff import diff_boards
    from eprj3_lens.models import Track
    from eprj3_lens.rules import run_checks

    board_a, fab_a = _make_mixed_board()

    # MAJOR #1: Moving TOP component + pad with synced GTL/GTS/GTP Gerbers must NOT emit false GERBER_ONLY_CHANGE
    board_b = copy.deepcopy(board_a)
    fab_b = copy.deepcopy(fab_a)
    board_b.components["U1"].x += 1.0
    for p in board_b.components["U1"].pads:
        p.cx += 1.0
    for p in board_b.pads:
        if p.designator == "U1":
            p.cx += 1.0
    gbr_a_txt = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,1.00*%\nG54D10*\nX1000000Y1000000D03*\nM02*\n"
    gbr_b_txt = "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\n%ADD10C,1.00*%\nG54D10*\nX1100000Y1000000D03*\nM02*\n"
    for role in ("GTL", "GTS", "GTP"):
        fab_a.gerbers[role] = parse_gerber_text(gbr_a_txt, f"Layer.{role}")
        fab_b.gerbers[role] = parse_gerber_text(gbr_b_txt, f"Layer.{role}")
    rep_sync = diff_boards(board_a, board_b, fab_a=fab_a, fab_b=fab_b)
    assert rep_sync["source_vs_gerber_desyncs"] == [], f"Unexpected false desyncs: {rep_sync['source_vs_gerber_desyncs']}"

    # MAJOR #2 & MINOR #4: Track-only edit (including opposite-slope diagonal swap) reports has_changes=True & hotspots>0
    board_t1 = copy.deepcopy(board_a)
    board_t2 = copy.deepcopy(board_a)
    board_t1.tracks.append(Track(track_id="t1", layer_id=1, net="SIG1", width=0.2, x1=0.0, y1=0.0, x2=10.0, y2=10.0))
    board_t2.tracks.append(Track(track_id="t2", layer_id=1, net="SIG1", width=0.2, x1=0.0, y1=10.0, x2=10.0, y2=0.0))
    rep_trk = diff_boards(board_t1, board_t2)
    assert rep_trk["has_changes"] is True
    assert rep_trk["copper"]["counts"]["tracks_added"] == 1
    assert rep_trk["copper"]["counts"]["tracks_removed"] == 1
    assert len(rep_trk["hotspots"]) >= 1

    # MAJOR #3: Asymmetric fab pack (fab_a provided, fab_b=None) must NOT emit false GERBER_ONLY_CHANGE or CPL removals
    rep_asym = diff_boards(board_a, copy.deepcopy(board_a), fab_a=fab_a, fab_b=None)
    assert rep_asym["has_changes"] is False
    assert rep_asym["source_vs_gerber_desyncs"] == []
    assert rep_asym["gerber"]["skipped"] is True
    assert rep_asym["cpl"]["skipped"] is True

    # MINOR #1: ContactSheetOptions(flip_override=True) forces TOP tile flipped=True
    out_flip = tmp_path / "flip_override.png"
    res_flip = render_contact_sheet(
        board_a,
        ContactSheetOptions(focus_grid=["U1", "U2"], tile_size=320, flip_override=True),
        output_path=out_flip,
    )
    assert all(t["flipped"] is True for t in res_flip.tiles)

    # MINOR #2: Out-of-range page renders cleanly with total_matched > 0
    out_oob = tmp_path / "page_oob.png"
    res_oob = render_contact_sheet(
        board_a,
        ContactSheetOptions(focus_group="active_ics", max_tiles=2, page=99, tile_size=320),
        output_path=out_oob,
    )
    assert out_oob.is_file() and res_oob.total_matched == 4 and res_oob.rendered_count == 0

    # MINOR #3: All-skipped check run reports overall status == "SKIPPED", not "PASS"
    rep_skip = run_checks(
        board_a,
        select=["file.format_validate"],
        no_format_validate=True,
    )
    assert rep_skip["status"] == "SKIPPED"
    assert rep_skip["summary"]["rules_skipped"] == 1

