"""Geometry, Gerber and solver regressions for incomplete inputs."""

import json
from pathlib import Path

import pytest

from eprj3_lens.cli import main
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.models import BoardModel, FabPack, Pad, Track
from eprj3_lens.parsers import parse_eprj3
from eprj3_lens.physics import RailConfig, StackupConfig, evaluate_all_decoupling_loops, infer_rail_ports, solve_rail_ir_drop
from eprj3_lens.physics.models import DecouplingSpec
from eprj3_lens.renderer import RenderOptions, render_board_view
from eprj3_lens.spatial import resolve_focus_bbox


EXAMPLES = Path(__file__).parents[1] / "examples"
PROJECT = str(next(EXAMPLES.glob("case3*/**/*.epcb2")))
GERBER = str(next(EXAMPLES.glob("case3*/fab/*.zip")))
CASE4 = EXAMPLES / "case4_physics_ir_thermal_return_path" / "before" / "case4_before"


def test_net_bounds_cover_rotated_pad_and_track_width():
    pad = Pad("p", "u", "U1", "1", "N", 1, 0, 0, "RECT", 6, .5, 90)
    track = Track("t", 1, "N", 0, 0, 5, 0, .4)
    board = BoardModel("test", "", pads=[pad], tracks=[track])
    bounds, _ = resolve_focus_bbox(board, net="N", margin_mm=0)
    assert bounds == pytest.approx((-.25, -3, 5.2, 3))


def test_gerber_onion_requires_source_pack(tmp_path, capsys):
    image = str(tmp_path / "compare.png")
    args = ["view", PROJECT, "-o", image, "--compare", GERBER, "--compare-mode", "onion_diff"]
    assert main(args + ["--source", "gerber"]) != 0
    assert "--gerber" in capsys.readouterr().err
    tool = create_mcp_server()._tool_manager._tools["render_view"].fn
    with pytest.raises(ValueError, match="--gerber"):
        tool(PROJECT, image, source_mode="gerber", compare_path=GERBER, compare_mode="onion_diff")
    assert main(args) == 0
    assert main(args + ["--source", "gerber", "--gerber", GERBER]) == 0


def test_gerber_onion_rejects_missing_source_layer():
    board = parse_eprj3(PROJECT)
    opts = RenderOptions(source_mode="gerber", compare_mode="onion_diff", compare_layer="GTL")
    with pytest.raises(ValueError, match="Gerber A.*GTL"):
        render_board_view(board, opts, fab_pack=FabPack("A"), compare_board=board)


@pytest.mark.parametrize("source,sink", [("J1", "J1"), ("J1", "999,999"), ("999,999", "U1")])
def test_ir_rejects_unapplied_port(source, sink):
    board = parse_eprj3(CASE4)
    ports = infer_rail_ports(board, "VBUS", nominal_voltage_v=5, current_a=2, source_spec=source, sink_spec=sink)
    with pytest.raises(ValueError, match="port"):
        solve_rail_ir_drop(board, RailConfig("VBUS", 5, ports), StackupConfig.from_copper("1oz", "FR4"))


def test_ir_cli_rejects_overlapping_ports(capsys):
    args = ["physics", "ir-drop", str(CASE4), "--net", "VBUS", "--source", "J1", "--sink", "J1"]
    assert main(args) != 0
    assert "sink port" in capsys.readouterr().err


def test_decoupling_disconnected_pair_is_not_a_measured_loop(tmp_path):
    pads = [
        Pad(ref + net, ref, ref, str(y), net, 1, x, y, "RECT", .6, .6, 0)
        for ref, x in [("U1", 4), ("C1", 6), ("C2", 2)]
        for net, y in [("VDD", 3), ("GND", 5)]
    ]
    tracks = [Track(net, 1, net, 2, y, 4, y, .5) for net, y in [("VDD", 3), ("GND", 5)]]
    board = BoardModel("test", "", pads=pads, tracks=tracks, bbox=(0, 0, 10, 10))
    specs = [DecouplingSpec("U1", cap, "VDD") for cap in ("C1", "C2")]
    loops = evaluate_all_decoupling_loops(board, StackupConfig.from_copper("1oz", "FR4"), specs=specs)
    missing, good = loops
    assert missing.severity != "OK" and "well-placed" not in missing.recommendation
    assert not missing.power_path_pts_mm and not missing.gnd_path_pts_mm
    summary = missing.to_summary_dict()
    assert summary["connected"] is False
    for key in ("pwr_path_mm", "gnd_path_mm", "total_loop_mm", "estimated_inductance_nh"):
        assert summary[key] is None
    json.dumps(summary, allow_nan=False)
    assert good.to_summary_dict()["connected"] and good.severity == "OK"
    render_board_view(board, RenderOptions(overlay="decoupling"), output_path=tmp_path / "loops.png", decoupling_results=loops)


def test_pour_diff_tracks_holes_but_ignores_ring_order():
    from eprj3_lens.diff import diff_boards
    from eprj3_lens.models import PourRegion

    outer = [(0, 0), (10, 0), (10, 10), (0, 10)]
    h1 = [(1, 1), (2, 1), (2, 2), (1, 2)]
    h2 = [(x + 3, y) for x, y in h1]

    def board(*holes):
        pour = PourRegion("p", "plane", 15, "GND", outer, [[outer, *holes]])
        return BoardModel("test", "", pours=[pour])

    assert diff_boards(board(h1), board(h1, h2))["copper"]["changed_layers"] == ["G1"]
    assert diff_boards(board(h1), board(h2))["copper"]["changed_layers"] == ["G1"]
    reordered = board(h2[::-1], h1[1:] + h1[:1])
    assert not diff_boards(board(h1, h2), reordered)["copper"]["changed_layers"]
