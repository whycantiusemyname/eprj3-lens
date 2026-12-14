import json

import pytest

from eprj3_lens import cli, mcp_server
from eprj3_lens.models import BoardModel, Component, FillPolygon, Pad, PourRegion, Track, Via
from eprj3_lens.spatial import slice_board


@pytest.fixture
def board():
    board = BoardModel("slice", "")
    for i in (1, 2):
        ref = f"U{i}"
        comp = Component(ref, ref, "fp", "QFN", "IC", 1, i, 1, 90, bbox=(i-1, 0, i+1, 2))
        board.components[ref] = comp
        for j, net in enumerate(("GND" if i == 1 else "VCC", "VCC")):
            pad = Pad(f"{ref}.{j}", ref, ref, str(j), net, 12 if j == 0 else 1, i, j, "RECT", .5, .5, 0)
            comp.pads.append(pad)
            board.pads.append(pad)
    for net in ("VCC", "GND"):
        board.vias.append(Via(net, net, 1, 1, .5, .2))
        board.tracks.append(Track(net, 1, net, 0, 1, 3, 1, .2))
        board.fills.append(FillPolygon(net, 1, net, [[(0, 0), (1, 1), (1, 0)]]))
        board.pours.append(PourRegion(net, net, 1, net, [(0, 0), (8, 0), (8, 8)]))
    return board


def test_detail_and_join(board, tmp_path, monkeypatch, capsys):
    bom = tmp_path / "bom.csv"
    bom.write_text('Designator,Comment\n"U1,U2",first\nu1,second\n')
    cpl = tmp_path / "cpl.csv"
    cpl.write_text("Designator,Mid X,Mid Y,Layer,Rotation\nU1,1,2,Bot,-90\nU1,3,4,Top,180\n")
    old = slice_board(board, component="U1")
    assert old == slice_board(board, component="U1", detail="spatial")
    assert len(old["components"]) == 2 and "bom" not in old["components"][0]
    compact = slice_board(board, detail="component", component="u1", bom_path=bom)
    assert "pads" not in compact and len(json.dumps(compact)) < 1024
    assert compact["components"][0]["cpl"] is None
    assert [r["comment"] for r in compact["components"][0]["bom"]] == ["first", "second"]
    kwargs = dict(detail="pads", refs=["U1", "U2", "missing"], cpl_path=str(cpl))
    result = slice_board(board, **kwargs)
    assert result["counts"] == {"components": 2, "pads": 4}
    assert result["missing_refs"] == ["missing"]
    first, second = result["components"]
    assert first["bom"] is None and second["cpl"] == []
    assert first["cpl"][0] == dict(designator="U1", mid_x=1, mid_y=2, layer="Bot", rotation=-90)
    assert len(first["cpl"]) == 2
    monkeypatch.setattr(cli, "parse_eprj3", lambda _: board)
    cli.main(["slice", "board", "--detail", "pads", "--refs", "U1,U2,missing", "--cpl", str(cpl)])
    assert json.loads(capsys.readouterr().out) == result
    pytest.importorskip("mcp")
    monkeypatch.setattr(mcp_server, "parse_eprj3", lambda _: board)
    tool = mcp_server.create_mcp_server()._tool_manager._tools["slice_region"].fn
    assert json.loads(tool("board", **kwargs)) == result


def test_strict_net_and_layer(board):
    result = slice_board(board, detail="net", net="GND")
    assert result["counts"] == dict(components=1, pads=1, tracks=1, fills=1, pours=1, vias=1, texts=0)
    assert result["components"][0]["designator"] == "U1"
    for key in ("pads", "vias", "tracks_by_net_layer", "pours"):
        assert result[key][0]["net"] == "GND"
    assert slice_board(board, detail="net", net="GND", layer_id=2)["counts"] == dict(
        components=1, pads=1, tracks=0, fills=0, pours=0, vias=1, texts=0)
    board.pours[0].net = "pour_only"
    assert slice_board(board, detail="net", net="pour_only")["pours"][0]["area_in_window_mm2"] == 32
    for kwargs in (dict(detail="pads"), dict(detail="component", refs=[" "]),
                   dict(detail="net", net="GND", refs=["U1"]), dict(detail="bad")):
        with pytest.raises(ValueError):
            slice_board(board, **kwargs)
