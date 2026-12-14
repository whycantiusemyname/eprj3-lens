"""Execute the published acceptance commands against the tracked fixtures."""

import json
import shlex
from pathlib import Path

import pytest

from eprj3_lens.cli import main


ROOT = Path(__file__).resolve().parents[1]


def test_readme_examples(tmp_path, monkeypatch, capsys):
    # Dispatch only Lens arguments. No shell, network, installation or writes in the source tree.
    section = (ROOT / "README.md").read_text(encoding="utf-8").split("## 目标验收表\n", 1)[1]
    block = section.split("```bash\n", 1)[1].split("```", 1)[0]
    commands = [shlex.split(line) for line in block.splitlines() if line.startswith("eprj3-lens ")]
    assert [cmd[1] for cmd in commands] == ["check", "view", "slice", "check", "physics", "physics"]
    monkeypatch.chdir(tmp_path)

    def run(index, expected_code):
        args = [str(ROOT / arg) if arg.startswith("examples/") else arg for arg in commands[index][1:]]
        code = main(args)
        output = capsys.readouterr()
        assert code == expected_code, (args, output.err, output.out)
        return json.loads(output.out)

    faulty = run(0, 2)
    assert faulty["status"] == "FAIL" and faulty["summary"]["errors"] == 7
    failed = {r["rule_id"] for r in faulty["rules"] if r["status"] == "FAIL"}
    assert {"file.wrong_layer_paste", "gerber.paste_coverage", "gerber.duplicate_drill"} <= failed

    view = run(1, 0)
    assert len(view["window_bbox_mm"]) == 4 and not view["flipped"]
    assert (tmp_path / "u1.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    result = run(2, 0)
    assert "pads" not in result
    (u1,) = result["components"]
    assert u1["designator"] == u1["cpl"][0]["designator"] == "U1"
    assert u1["bom"][0]["designators"] == ["U1"]
    clean = run(3, 0)
    assert clean["profile"] == "jlc-fpc" and clean["status"] == "PASS"
    assert clean["summary"]["errors"] == clean["summary"]["warnings"] == 0

    before, after = run(4, 2), run(5, 0)
    assert before["max_ir_drop_mv"] == pytest.approx(75.0, abs=0.1)
    assert after["max_ir_drop_mv"] == pytest.approx(21.5, abs=0.1)
