import json
from pathlib import Path

import pytest

from eprj3_lens import cli, mcp_server
from eprj3_lens.diff import _diff_cpl
from eprj3_lens.models import BoardModel, Component, CplEntry, FabPack
from eprj3_lens.parsers import load_fab_pack, parse_eprj3
from eprj3_lens.physics import infer_rail_ports
from eprj3_lens.renderer import RenderOptions, render_board_view
from eprj3_lens.rules import CheckContext, summarize_check_report
from eprj3_lens.rules.builtin_gerber import rule_fab_bom_cpl_consistency
from eprj3_lens.spatial import slice_board


def test_check_location_indexes_matching_message():
    findings = [
        dict(rule_id="r", severity="INFO", message="note", location_mm=[0, 0]),
        dict(rule_id="r", severity="ERROR", message="error", metrics={"component": "U2"},
             location_mm=[3, 4], bbox_mm=[2, 3, 4, 5]),
    ]
    result = summarize_check_report({"checks": {"r": {}}, "findings": findings})
    rule, = result["rules"]
    loc = rule["sample_location"]
    assert loc == dict(severity="ERROR", component="U2", message_index=0,
                       location_mm=[3, 4], bbox_mm=[2, 3, 4, 5])
    assert rule["sample_messages"][loc["message_index"]] == "error"


def test_view_and_cpl_evidence(monkeypatch, tmp_path, capsys):
    board = BoardModel("test", "", bbox=(0, 0, 10, 10))
    for i, x in enumerate((2, 5, 8), 1):
        ref = f"U{i}"
        board.components[ref] = Component(ref, ref, "fp", "fp", "ic", 2, x, 5, 90,
                                          bbox=(x-1, 4, x+1, 6))
    monkeypatch.setattr(cli, "parse_eprj3", lambda _: board)
    monkeypatch.setattr(mcp_server, "parse_eprj3", lambda _: board)
    cpl = tmp_path / "cpl.csv"
    cpl.write_text("Designator,Rotation\nU1,0\nU2,\n")
    data = slice_board(board, refs=["U2"], detail="component", cpl_path=cpl)
    row, = data["components"][0]["cpl"]
    assert row == dict(designator="U2", layer=None, rotation=None, mid_x=None, mid_y=None)
    path = str(tmp_path / "out.png")
    args = ["view", "test", "-o", path, "--flip", "--annotate", "cpl_arrow", "--cpl", str(cpl)]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["cpl_arrow_sources"] == {"cpl": ["U1"], "pcb_fallback": ["U2", "U3"]}
    assert result["flipped"] and result["source_mode"] == "eprj3"
    tool = mcp_server.create_mcp_server()._tool_manager._tools["render_view"].fn
    mcp = json.loads(tool("test", path, flip=True, annotate="cpl_arrow", cpl_path=str(cpl)))
    for key in ("window_bbox_mm", "focus", "flipped", "source_mode", "cpl_arrow_sources"):
        assert mcp[key] == result[key]
    assert not json.loads(tool("test", path, annotate="cpl_arrow"))["cpl_arrow_sources"]["cpl"]
    assert cli.main(["view", "test", "-o", path, "--focus-grid", "U1,U2,U3", "--cpl", str(cpl)]) == 0
    sheet = json.loads(capsys.readouterr().out)
    assert [t["cpl_angle_deg"] for t in sheet["tiles"]] == [0.0, None, None]
    with pytest.raises(ValueError, match="--gerber"):
        render_board_view(board, RenderOptions(source_mode="gerber"), fab_pack=FabPack("csv"))


def test_missing_cpl_data_never_implies_move_to_origin_or_rotation(tmp_path):
    board = BoardModel("test", "", bbox=(0, 0, 10, 10))
    board.components["U1"] = Component("U1", "U1", "fp", "fp", "ic", 2, 5, 5, 90, bbox=(4, 4, 6, 6))
    before = FabPack("before", cpl=[CplEntry("U1", 5, 5, "Bottom", 90)])
    path = tmp_path / "partial.csv"
    path.write_text("Designator,Rotation\nU1,\nU2,0\n")
    after = load_fab_pack(cpl_path=path)
    assert not rule_fab_bom_cpl_consistency(CheckContext(board, after))
    report, events = _diff_cpl(before, after, board)
    assert report["added"] == [{"designator": "U2", "side": None, "xy_mm": None, "rotation_deg": 0.0}]
    assert not events and not any(report[k] for k in ("rotated", "moved", "side_changed"))
    report, events = _diff_cpl(after, before, board)
    assert not events and report["removed"][0]["xy_mm"] is None


def test_mcp_physics_defaults_and_basis():
    path = str(Path(__file__).parents[1] / "examples/case4_physics_ir_thermal_return_path/before/case4_before")
    tool = mcp_server.create_mcp_server()._tool_manager._tools["analyze_physics"].fn
    ir = json.loads(tool(path, power_net="VBUS"))
    assert "decoupling_loops" not in ir
    assert all(p["selection_basis"].startswith("auto_") for p in ir["ir_drop"]["ports"])
    ports = infer_rail_ports(parse_eprj3(path), "VBUS", nominal_voltage_v=5, current_a=2,
                             source_spec="J1", sink_spec="U1")
    assert [p.selection_basis for p in ports] == ["explicit", "explicit"]
    assert "decoupling_loops" not in json.loads(tool(path, signal_net="CLK_100M"))
    for opts in ({}, {"power_net": "VBUS", "include_decoupling": True},
                 {"signal_net": "CLK_100M", "decoupling_all_pairs": True}):
        result = json.loads(tool(path, **opts))
        assert result["decoupling_loops"]
        assert result["decoupling_loops"][0]["assignment_basis"] == "nearest_power_pad"
    assert "decoupling_loops" not in json.loads(tool(path, include_decoupling=False))
