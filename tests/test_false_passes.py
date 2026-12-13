"""Checks that skipped, invalid and regressed inputs cannot look clean."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from eprj3_lens.cli import main
from eprj3_lens.diff import diff_boards
from eprj3_lens.mcp_server import create_mcp_server
from eprj3_lens.models import BoardModel
from eprj3_lens.renderer.workbench import generate_workbench_html
from eprj3_lens.rules import run_checks


PROJECT = str(next((Path(__file__).parents[1] / "examples").glob("case3*/**/*.epcb2")))


def _report(*severities):
    return {"findings": [{"rule_id": "test.rule", "severity": s} for s in severities]}


def test_diff_rejects_compact_check_output(tmp_path, capsys):
    path = tmp_path / "summary.json"
    main(["check", PROJECT, "--no-format-validate", "--json-out", str(path)])
    assert "findings" not in json.loads(path.read_text(encoding="utf-8"))
    capsys.readouterr()
    assert main(["diff", PROJECT, PROJECT, "--gate", "--check-b", str(path)]) != 0
    err = capsys.readouterr().err
    assert "--check-b" in err and "--full-json" in err and "check_report.json" in err
    diff_tool = create_mcp_server()._tool_manager._tools["diff_revisions"].fn
    with pytest.raises(ValueError, match="--check-a"):
        diff_tool(PROJECT, PROJECT, gate=True, check_a=str(path))


@pytest.mark.parametrize("bad", [None, {}, [None], [{}], [{"rule_id": "a", "severity": "oops"}]])
def test_diff_rejects_invalid_findings(bad):
    board = BoardModel("test", "")
    with pytest.raises(ValueError, match="findings"):
        diff_boards(board, board, gate=True, check_a={"findings": bad}, check_b=_report())


@pytest.mark.parametrize("level", ["WARNING", "INFO"])
def test_gate_matches_error_counts_per_key(level):
    board = BoardModel("test", "")

    def gate(a, b):
        return diff_boards(board, board, gate=True, check_a=_report(*a), check_b=_report(*b))["gate"]

    upgrade = gate([level], ["ERROR"])
    downgrade = gate(["ERROR"], [level])
    assert not upgrade["passed"] and downgrade["passed"]
    for result, errors in [(upgrade, 1), (downgrade, 0)]:
        assert result["counts"] == {"resolved": 1, "persisted": 0, "regressed": 1, "regressed_errors": errors}
    reordered = gate([level, "ERROR"], ["ERROR", level])
    assert reordered["passed"] and reordered["counts"]["persisted"] == 2
    assert gate([level, "ERROR"], ["ERROR", "ERROR"])["counts"]["regressed_errors"] == 1


def test_empty_explicit_selection_is_an_error(capsys):
    typo = "gerber.solder_mask_topp"
    assert main(["check", PROJECT, "--select", typo]) != 0
    assert typo in capsys.readouterr().err
    assert run_checks(BoardModel("test", ""), select=["file."], run_format_validate=False)["rules_executed"]


@pytest.mark.parametrize("result", [
    subprocess.TimeoutExpired("lceda-pro", 30),
    OSError("launch failed"),
    subprocess.CompletedProcess([], 0, "not json"),
    subprocess.CompletedProcess([], 0, '{"ok":false,"value":{"ok":true}}'),
    subprocess.CompletedProcess([], 1, '{"ok":true}'),
])
def test_format_rule_propagates_validation_failures(result):
    with patch("shutil.which", return_value="lceda-pro"), patch("subprocess.run", side_effect=[result]):
        report = run_checks(BoardModel("test", PROJECT), select=["file.format_validate"])
    assert report["status"] == "FAIL"
    assert report["findings"][0]["metrics"]["code"] == "FORMAT_VALIDATE_FAIL"


def test_format_rule_skips_missing_tool_and_accepts_valid_output():
    board = BoardModel("test", PROJECT)
    with patch("shutil.which", return_value=None):
        assert run_checks(board, select=["file.format_validate"])["status"] == "SKIPPED"
    valid = subprocess.CompletedProcess([], 0, 'log line\n{"ok":true,"value":{"ok":true}}\nfinished')
    with patch("shutil.which", return_value="lceda-pro"), patch("subprocess.run", return_value=valid):
        assert run_checks(board, select=["file.format_validate"])["status"] == "PASS"


def test_workbench_distinguishes_skipped_and_clean(tmp_path):
    page = tmp_path / "board.html"
    assert main(["workbench", PROJECT, "--no-verify", "-o", str(page)]) == 0
    skipped = page.read_text(encoding="utf-8")
    assert "Verification not run" in skipped and "0 findings — Clean!" not in skipped
    generate_workbench_html(BoardModel("test", ""), page, verify_report=_report())
    assert "0 findings — Clean!" in page.read_text(encoding="utf-8")


@pytest.mark.parametrize("layer, solder, paste", [(1, .01, .02), (2, .09, -10), (12, .01, .02)])
def test_slice_pad_uses_expansions_on_board_side(layer, solder, paste):
    from eprj3_lens.models import Pad
    from eprj3_lens.spatial import slice_board

    pad = Pad("p", "u", "U1", "1", "N", layer, 0, 0, "RECT", 1, 1, 0,
              top_solder_expansion=.01, top_paste_expansion=.02,
              bot_solder_expansion=.09, bot_paste_expansion=-10)
    board = BoardModel("test", "", pads=[pad])
    row = slice_board(board, bbox=(-1, -1, 1, 1))["pads"][0]
    assert (row["solder_exp_mm"], row["paste_exp_mm"]) == (solder, paste)
    if layer == 2:
        assert row["paste_disabled"]
