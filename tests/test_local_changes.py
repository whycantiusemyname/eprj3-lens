import json
from pathlib import Path

from eprj3_lens.diff import diff_boards, summarize_diff_report
from eprj3_lens.models import BoardModel, FabPack, GerberLayer, GerberPrimitive, Track


def board(*xs):
    tracks = [Track(str(x), 1, "VCC", x, 1, x + 3, 1, .1) for x in xs]
    return BoardModel("test", "", tracks=tracks, bbox=(0, 0, 100, 5))


def fab(*xs, role="GTL"):
    parts = [GerberPrimitive("line", points=[(x, 1), (x + 3, 1)], width=.1) for x in xs]
    return FabPack("test", gerbers={role: GerberLayer("test", role, primitives=parts)})


def test_separate_changes_and_render(tmp_path):
    report = diff_boards(board(), board(5), fab_a=fab(1), fab_b=fab(1, 85),
                         out_dir=tmp_path, render_mode="both")
    assert report["source_vs_gerber_desyncs"] == []
    layer, = report["local_changes"]
    assert layer["layer"] == "GTL" and not layer["overlap"]
    assert layer["source"] == [{"bbox_mm": [4.95, .95, 8.05, 1.05], "overlap": False}]
    assert layer["gerber"] == [{"bbox_mm": [84.95, .95, 88.05, 1.05], "overlap": False}]
    assert {h["render_source"] for h in report["hotspots"]} == {"eprj3", "gerber"}
    assert len(report["generated_images"]) == 4
    assert all(Path(path).is_file() for path in report["generated_images"])
    assert json.loads(Path(report["report_path"]).read_text(encoding="utf8"))["local_changes"] == [layer]


def test_overlap_before_clustering_rounding_and_summary_limit():
    report = diff_boards(board(), board(5, 10, 16, 22), fab_a=fab(), fab_b=fab(8.1001, 16))
    layer, = report["local_changes"]
    assert layer["overlap"] and layer["source_count"] == 4
    # The first source and Gerber boxes would touch at 3 decimals.
    assert layer["source"][0]["overlap"] is False
    assert layer["source"][0]["bbox_mm"][0] == 4.95
    assert len(summarize_diff_report(report)["local_changes"][0]["source"]) == 3
    assert len(layer["source"]) == 4
    close = diff_boards(board(), board(5), fab_a=fab(), fab_b=fab(8.1001))
    assert not close["local_changes"][0]["overlap"]


def test_local_changes_need_both_revisions_and_same_layer():
    for a, b in ((None, fab(5)), (fab(), None), (fab(role="GBL"), fab(5)),
                 (fab(role="GBL"), fab(5, role="GBL")), (fab(1), fab(1))):
        assert not diff_boards(board(), board(5), fab_a=a, fab_b=b)["local_changes"]


def test_gate_clip_preserves_full_report_and_counts():
    findings = [dict(rule_id="r", severity="INFO", message=str(i)) for i in range(250)]
    a = {"findings": findings}
    b = {"findings": findings + [dict(rule_id="r", severity="ERROR", message="error")]}
    report = diff_boards(board(), board(), check_a=a, check_b=b)
    gate = summarize_diff_report(report)["gate"]
    assert gate["counts"] == report["gate"]["counts"]
    assert gate["truncated"] == {"persisted": 240}
    assert len(gate["persisted"]) == 10 and len(report["gate"]["persisted"]) == 250
    assert not gate["passed"] and gate["regressed"][0]["severity"] == "ERROR"


def test_missing_gerber_layer_does_not_render_source_as_manufacturing(tmp_path):
    report = diff_boards(board(), board(), fab_a=fab(1, role="GBL"), fab_b=fab(5),
                         out_dir=tmp_path, render_mode="onion_diff")
    assert report["local_changes"] == []
    assert report["generated_images"] == []
    assert all("onion_skipped" in h for h in report["hotspots"])


def test_local_overlap_is_per_primitive_not_nearby_cluster():
    # Two 3 mm tracks 1.5 mm apart cluster into a single hotspot.
    # A Gerber flash in the gap must still be disjoint from both track boxes.
    pack = fab()
    pack.gerbers["GTL"].primitives.append(GerberPrimitive("circle", cx=8.75, cy=1, radius=.05))
    report = diff_boards(board(), board(5, 9.5), fab_a=fab(), fab_b=pack)
    assert len(report["hotspots"]) == 1
    layer, = report["local_changes"]
    assert layer["source_count"] == 2 and not layer["overlap"]
    assert not any(row["overlap"] for row in layer["source"] + layer["gerber"])
