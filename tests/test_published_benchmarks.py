"""Replay published answers without network calls, model keys or board exports."""

import json
import shlex
from pathlib import Path

import pytest

from benchmarks.grade import grade_submissions, load_submissions, main

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "benchmarks"
V1_TRUTH = BENCH / "answer_key/real_ground_truth.json"
V1_MAP = BENCH / "results/blind_maps/v1.json"


def test_published_v1_metrics():
    published = json.loads((BENCH / "results/full_metrics.json").read_text(encoding="utf-8"))
    assert len(published) == 17
    mapping = json.loads(V1_MAP.read_text(encoding="utf-8"))["blind_to_real"]
    tasks = json.loads((BENCH / "tasks/real_tasks.json").read_text(encoding="utf-8"))["tasks"]
    assert mapping == {f"CASE-{i:02d}": t["task_id"] for i, t in enumerate(tasks, 1)}
    for record in published:
        folder = BENCH / "results" / record["vendor"] / record["model"] / record["group"]
        answers, _ = load_submissions(folder)
        # Six archived Luna files omit task_id. Keep their original missing scores.
        assert {f.stem for f in folder.glob("CASE-*.json")} == mapping.keys()
        assert len(answers) == record["overall"]["submitted_count"]
        report = grade_submissions(answers, V1_TRUTH, record["group"], blind_map_path=V1_MAP)
        assert record["overall"].items() <= report["overall"].items(), folder
        for tier, scores in record["by_tier"].items():
            assert scores.items() <= report["by_tier"][tier].items(), (folder, tier)
        if record["model"] == "claude-opus-5-5" and record["group"] == "G0":
            pure = report["by_tier"]["T3-V (Pure)"]
            assert pure["verdict_accuracy"] == 0.6667
            assert pure["exact_board_match_rate"] == 0.3333


def test_blind_scoring_cannot_silently_report_all_zeroes():
    with pytest.raises(ValueError, match="--blind-map"):
        grade_submissions({"CASE-01": {}}, V1_TRUTH)


def test_model_examples_in_guide(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    guide = (BENCH / "README.md").read_text(encoding="utf-8")
    commands = [line for line in guide.splitlines() if line.startswith("python -m benchmarks.grade --submissions benchmarks/results")]
    assert len(commands) == 4
    for cmd in commands:
        assert main(shlex.split(cmd)[3:]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["overall"]["completion_rate"] == 1.0
        if report["version"] == "1.0":
            assert report["overall"]["submitted_count"] == 24
            assert report["overall"]["defect_f1"] == 1.0
        else:
            assert report["overall"]["submitted_count"] == 8
            assert report["overall"]["defect_f1"] == 0.9231
