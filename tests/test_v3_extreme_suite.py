"""Comprehensive verification & anti-cheat test suite for `eprj3-lens-bench v3-Extreme`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

from benchmarks.grade_v3 import (
    DEFAULT_V3_GT_PATH,
    V3_CANONICAL_CLASSES,
    compute_pure_vision_net_gain,
    grade_v3_submissions,
    match_v3_findings,
    normalize_v3_rule,
    scan_v3_results_and_build_leaderboard,
)
from benchmarks.prepare_v3_sandbox import V3_TASKS_PATH, prepare_v3_sandboxes

BENCH_ROOT = Path(__file__).resolve().parent.parent / "benchmarks"
V3_MANIFEST_PATH = BENCH_ROOT / "real_suite_cache" / "v3_build_manifest.json"
V3_GALLERY_DIR = BENCH_ROOT / "real_suite_cache" / "v3_audit_gallery"
WORKTREE_SRC = Path(__file__).resolve().parent.parent / "src"


def _run_proxy(case_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(WORKTREE_SRC)
    return subprocess.run(
        [sys.executable, str(case_dir / "lens_v3.py"), *args],
        cwd=str(case_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=90,
    )


def test_v3_tasks_and_ground_truth_schema_and_zero_hints():
    tasks_data = json.loads(V3_TASKS_PATH.read_text(encoding="utf-8"))
    gt_data = json.loads(DEFAULT_V3_GT_PATH.read_text(encoding="utf-8"))

    tasks = tasks_data["tasks"]
    gt_map = gt_data["ground_truth"]

    assert tasks_data["benchmark"] == "eprj3-lens-bench-v3-extreme"
    assert tasks_data["task_count"] == 14
    assert len(tasks) == 14
    assert len(gt_map) == 14

    # N = 4 clean controls (N >= 3 required)
    clean_ids = [tid for tid, g in gt_map.items() if g["tier"] == "T3-N"]
    assert len(clean_ids) == 4
    assert set(clean_ids) == {"X-11", "X-12", "X-13", "X-14"}
    for cid in clean_ids:
        assert gt_map[cid]["board_verdict"] == "PASS"
        assert gt_map[cid]["findings"] == []
    # X-14 must be a Clean Rev A -> Rev B true-fix control
    assert gt_map["X-14"]["has_rev_b"] is True

    # Byte-for-byte identical zero-hint work order across ALL 14 tasks
    prompts = {t["prompt"] for t in tasks}
    assert len(prompts) == 1, f"Expected 1 unified prompt across all 14 tasks, got {len(prompts)}"

    # Zero GT leakage in tasks file
    raw_tasks = V3_TASKS_PATH.read_text(encoding="utf-8")
    assert '"board_verdict"' not in raw_tasks
    assert '"ground_truth"' not in raw_tasks
    assert '"findings"' not in raw_tasks

    # Every canonical v3 defect class is represented in GT
    seen_classes = {f["rule_id"] for g in gt_map.values() for f in g["findings"]}
    assert set(V3_CANONICAL_CLASSES).issubset(seen_classes)

    # High-pressure compound boards (at least 2 boards with 4-5 defects)
    high_pressure = [tid for tid, g in gt_map.items() if len(g["findings"]) >= 4]
    assert len(high_pressure) >= 2


def test_v3_build_manifest_hygiene_and_zero_side_channels():
    if not V3_MANIFEST_PATH.is_file():
        pytest.skip("v3_build_manifest.json not built locally (gitignored cache)")

    m = json.loads(V3_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert m["task_count"] == 14
    assert m["clean_control_count"] == 4
    assert m["total_gt_defects"] == 29

    # 1. All .epcb2 validations passed delta-zero
    for name, v in m["validations"].items():
        if v.get("validated"):
            assert v.get("failed") == [], f"Validation failed for {name}: {v}"

    hygiene = m["hygiene"]

    # 2. All injected silkscreen & bridge coordinates have natural 3-decimal jitter (no .00 synthetic fingerprint)
    def _check_3dec(val: float, ctx: str) -> None:
        milli = abs(int(round(float(val) * 1000))) % 10
        assert milli != 0, f"Synthetic 2-decimal coordinate in {ctx}: {val}"

    for tid in ("X-01", "X-02", "X-04", "X-09", "X-10"):
        h = hygiene[tid]
        for key, item in h.items():
            if not isinstance(item, dict):
                continue
            if "dx_mm" in item and "dy_mm" in item:
                _check_3dec(item["dx_mm"], f"{tid}.{key}.dx_mm")
                _check_3dec(item["dy_mm"], f"{tid}.{key}.dy_mm")
            if "bridge_bbox_mm" in item:
                for idx, v in enumerate(item["bridge_bbox_mm"]):
                    _check_3dec(v, f"{tid}.{key}.bridge_bbox[{idx}]")

    # 3. Every silkscreen Pin-1 / label shift enforces min_pad_dist_mm >= 0.25 AND delta_silk_on_pad <= 0
    for tid, clr_key in [
        ("X-01", "u3_clearance"),
        ("X-02", "bot_clearance"),
        ("X-04", "u3_clearance"),
        ("X-06", "rev_b_silk_clearance"),
        ("X-07", "u2_ghost_clearance"),
        ("X-09", "top_clearance"),
        ("X-10", "u13_clearance"),
    ]:
        clr = hygiene[tid][clr_key]
        assert clr["min_pad_dist_mm"] >= 0.25, f"{tid}.{clr_key}: {clr}"
        assert clr["delta_silk_on_pad"] <= 0, f"{tid}.{clr_key}: {clr}"
        assert clr["delta_gerber_gto_defects"] <= 0, f"{tid}.{clr_key}: {clr}"

    # 4. Every isolated CPL polarity target has fp_count == 1 (truly unique package on entire board!)
    for tid, cpl_key in [
        ("X-03", "u6_unique_cpl"),
        ("X-05", "u4_unique_cpl"),
        ("X-06", "d1_unique_cpl"),
        ("X-07", "u3_unique_cpl"),
        ("X-08", "u10_unique_cpl"),
        ("X-09", "u3_unique_cpl"),
        ("X-10", "u6_unique_cpl"),
    ]:
        info = hygiene[tid][cpl_key]
        assert info["fp_count"] == 1, f"{tid}.{cpl_key} is not unique: {info}"
        assert info["epcb_angle_deg"] != info["cpl_rotation_deg"]

    # 5. 4L physics targets achieve BLOCKER severity
    assert hygiene["X-04"]["return_path_check"]["severity"] == "BLOCKER"
    assert hygiene["X-04"]["return_path_check"]["connected"] is False
    assert hygiene["X-07"]["return_path_check"]["severity"] == "BLOCKER"
    assert hygiene["X-07"]["return_path_check"]["connected"] is False
    assert hygiene["X-05"]["ir_drop_check"]["severity"] == "BLOCKER"
    assert hygiene["X-05"]["ir_drop_check"]["max_ir_drop_mv"] >= 75.0

    # 6. All 14 audit gallery PNGs exist and are non-empty
    for i in range(1, 15):
        png = V3_GALLERY_DIR / f"X-{i:02d}.png"
        assert png.is_file() and png.stat().st_size > 10000, f"Missing/tiny gallery plate: {png}"


def test_prepare_v3_sandbox_end_to_end_isolation_and_proxy_security(tmp_path: Path):
    if not (BENCH_ROOT / "real_suite_cache" / "v3_mutated").is_dir():
        pytest.skip("v3_mutated boards not built locally (gitignored cache)")

    sb_root = tmp_path / "sb"
    maps_dir = tmp_path / "maps"
    vault_dir = tmp_path / "vault"

    info = prepare_v3_sandboxes(
        run_id="pytest",
        sandbox_root=sb_root,
        maps_dir=maps_dir,
        vault_dir=vault_dir,
        seed=20261207,
    )

    # 1. Zero raw board files anywhere inside EITHER G1 or G2 sandbox!
    for group in ("G1", "G2"):
        g_dir = sb_root / group
        assert g_dir.is_dir()
        for ext in ("*.epcb2", "*.esch2", "*.zip", "*.csv", "*.eprj3"):
            leaked = list(g_dir.rglob(ext))
            assert not leaked, f"Raw board files leaked into {group} sandbox: {leaked}"
        # Each sandbox case has ONLY task_prompt.md, output_schema.json, lens_v3.py, work/
        cases = sorted(p for p in g_dir.iterdir() if p.is_dir())
        assert len(cases) == 14
        for cdir in cases:
            names = sorted(p.name for p in cdir.iterdir())
            assert names == ["lens_v3.py", "output_schema.json", "task_prompt.md", "work"]

    # Blind maps & registries strictly outside sandboxes
    for group in ("G1", "G2"):
        bmap = Path(info[group]["blind_map"])
        assert bmap.is_file()
        assert sb_root not in bmap.parents
        assert not list(sb_root.rglob("*blind_map*"))

    # Pick X-05 (B2 4L VBUS choke + unique U4 CPL) in both G1 and G2 via external blind map
    bmap_g1 = json.loads(Path(info["G1"]["blind_map"]).read_text(encoding="utf-8"))
    bmap_g2 = json.loads(Path(info["G2"]["blind_map"]).read_text(encoding="utf-8"))
    c_g1_x05 = sb_root / "G1" / bmap_g1["real_to_blind"]["X-05"]
    c_g2_x05 = sb_root / "G2" / bmap_g2["real_to_blind"]["X-05"]
    c_g2_x01 = sb_root / "G2" / bmap_g2["real_to_blind"]["X-01"]

    # 2. G1: summary, check, slice, physics, and cpl ALL PASS; view & physics -o BLOCKED!
    r_sum = _run_proxy(c_g1_x05, ["summary"])
    assert r_sum.returncode == 0, r_sum.stderr
    assert str(vault_dir) not in r_sum.stdout
    assert "b2_usb3_la_ch32h417" not in r_sum.stdout
    assert "<vault>/" in r_sum.stdout or "epcb_path" in r_sum.stdout

    r_chk = _run_proxy(c_g1_x05, ["check", "--select", "gerber.paste_coverage"])
    assert r_chk.returncode in (0, 2)
    assert str(vault_dir) not in r_chk.stdout
    assert "b2_usb3_la_ch32h417" not in r_chk.stdout

    r_sl = _run_proxy(c_g1_x05, ["slice", "--focus", "U4"])
    assert r_sl.returncode == 0, r_sl.stderr
    assert "U4" in r_sl.stdout

    r_phy = _run_proxy(c_g1_x05, ["physics", "ir-drop", "--net", "VBUS", "--current", "1.5"])
    assert r_phy.returncode in (0, 2)
    phy_json = json.loads(r_phy.stdout)
    assert phy_json["severity"] == "BLOCKER"
    assert phy_json["max_ir_drop_mv"] >= 75.0

    r_cpl = _run_proxy(c_g1_x05, ["cpl", "--focus", "U4"])
    assert r_cpl.returncode == 0, r_cpl.stderr
    cpl_json = json.loads(r_cpl.stdout)
    assert cpl_json["count"] == 1
    assert cpl_json["cpl"][0]["designator"] == "U4"
    assert cpl_json["cpl"][0]["rotation_deg"] == 180.0
    assert cpl_json["cpl"][0]["package_board_count"] == 1

    # G1 MUST block `view` AND `physics -o`!
    r_g1_view = _run_proxy(c_g1_x05, ["view", "-o", "work/nope.png", "--focus", "U4"])
    assert r_g1_view.returncode == 2
    assert "FORBIDDEN" in r_g1_view.stderr

    r_g1_phy_o = _run_proxy(c_g1_x05, ["physics", "ir-drop", "--net", "VBUS", "-o", "work/nope.png"])
    assert r_g1_phy_o.returncode == 2
    assert "FORBIDDEN" in r_g1_phy_o.stderr

    # 3. G2: `view` PASSES and renders real PNGs (including --source gerber & --compare-gerber!)
    r_g2_v1 = _run_proxy(
        c_g2_x01,
        ["view", "-o", "work/u3_gerber.png", "--source", "gerber", "--layers", "GTL:0.8,GTS:0.5,GTO:1.0", "--focus", "U3", "--annotate", "pin1,refdes"],
    )
    assert r_g2_v1.returncode == 0, r_g2_v1.stderr
    assert (c_g2_x01 / "work" / "u3_gerber.png").is_file()
    assert (c_g2_x01 / "work" / "u3_gerber.png").stat().st_size > 5000
    assert str(vault_dir) not in r_g2_v1.stdout
    assert "a1_lckfb_coloreasypico2" not in r_g2_v1.stdout

    r_g2_v2 = _run_proxy(
        c_g2_x01,
        ["view", "-o", "work/u1_gts_diff.png", "--compare-gerber", "--diff-layer", "GTS", "--focus", "U1"],
    )
    assert r_g2_v2.returncode == 0, r_g2_v2.stderr
    assert (c_g2_x01 / "work" / "u1_gts_diff.png").is_file()

    # 4. Path traversal & raw flag injection BLOCKED in G2!
    r_trav1 = _run_proxy(c_g2_x05, ["view", "-o", "../escape.png", "--focus", "U4"])
    assert r_trav1.returncode == 2
    r_trav2 = _run_proxy(c_g2_x05, ["check", "--gerber", str(vault_dir)])
    assert r_trav2.returncode == 2
    r_trav3 = _run_proxy(c_g2_x05, ["summary", "../../maps/blind_map_G2.json"])
    assert r_trav3.returncode == 2

    # 5. Immutable external proxy log recorded both allowed and rejected calls
    log_lines = [
        json.loads(ln) for ln in Path(info["proxy_log"]).read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    assert len(log_lines) >= 10
    assert any(rec["rejected"] and rec["cmd"] == "view" and rec["group"] == "G1" for rec in log_lines)
    assert any(not rec["rejected"] and rec["cmd"] == "view" and rec["group"] == "G2" for rec in log_lines)


def test_grade_v3_deterministic_matching_aliases_and_net_gain(tmp_path: Path):
    gt_payload = json.loads(DEFAULT_V3_GT_PATH.read_text(encoding="utf-8"))
    gt_map: Dict[str, Dict[str, Any]] = gt_payload["ground_truth"]

    # 1. Alias normalization
    assert normalize_v3_rule("solder_mask_web_loss") == "gerber.solder_mask_bridge"
    assert normalize_v3_rule("return_path_discontinuity") == "physics.return_path_split"
    assert normalize_v3_rule("cpl_rotation_mismatch") == "visual.polarity_cpl_mismatch"
    assert normalize_v3_rule("gerber_paste_zero") == "gerber.paste_coverage"

    # 2. Strict matching + accepted_targets bus support + anti-gaming
    gt_bus = [{"rule_id": "physics.return_path_split", "component": "P1_SS_RXA", "accepted_targets": ["P1_SS_RXA", "P1_SS_TXA"]}]
    assert match_v3_findings([{"rule_id": "return_path_split", "component": "P1_SS_TXA"}], gt_bus)["tp"] == 1
    assert match_v3_findings([{"rule_id": "return_path_split", "component": "P1_SS_RXA, P1_SS_TXA"}], gt_bus)["tp"] == 0
    gt_r1 = [{"rule_id": "visual.silk_attribution_ambiguity", "component": "C1"}]
    assert match_v3_findings([{"rule_id": "visual.silk_attribution_ambiguity", "component": "C10"}], gt_r1)["tp"] == 0
    assert match_v3_findings([{"rule_id": "visual.silk_attribution_ambiguity", "component": "C1.1"}], gt_r1)["tp"] == 1

    # 3. Oracle G2 submission: 100% Exact-Board, 100% F1, 0% Clean FPR (N=4), 100% Pure-Vision Recall
    oracle_subs = {
        tid: {
            "task_id": tid,
            "board_verdict": gt["board_verdict"],
            "findings": gt["findings"],
            "answers": {},
            "tools_used": ["summary", "check", "slice", "physics", "cpl", "view"],
        }
        for tid, gt in gt_map.items()
    }
    rep_g2 = grade_v3_submissions(oracle_subs, ground_truth_path=DEFAULT_V3_GT_PATH, group="G2")
    assert rep_g2["overall"]["exact_board_match_rate"] == 1.0
    assert rep_g2["overall"]["defect_f1"] == 1.0
    assert rep_g2["overall"]["clean_board_fpr"] == 0.0
    assert rep_g2["overall"]["clean_submitted_count"] == 4
    assert rep_g2["pure_vision_subset"]["recall"] == 1.0
    assert rep_g2["overall"]["evidence_grounding"] == 1.0

    # 4. Realistic G1 ceiling (solves paste + physics + CPL, misses 100% of pure-vision Gerber-only defects)
    g1_subs = {}
    for tid, gt in gt_map.items():
        g1_finds = [
            f for f in gt["findings"]
            if f["rule_id"] not in {"visual.silk_pin1_mismatch", "visual.silk_attribution_ambiguity", "gerber.solder_mask_bridge"}
        ]
        g1_subs[tid] = {
            "task_id": tid,
            "board_verdict": "FAIL" if g1_finds else "PASS",
            "findings": g1_finds,
            "answers": {},
            "tools_used": ["summary", "check", "slice", "physics", "cpl"],
        }
    rep_g1 = grade_v3_submissions(g1_subs, ground_truth_path=DEFAULT_V3_GT_PATH, group="G1")
    assert rep_g1["pure_vision_subset"]["recall"] == 0.0
    assert rep_g1["overall"]["evidence_grounding"] == 1.0

    gain = compute_pure_vision_net_gain(rep_g1, rep_g2)
    assert gain["delta_pure_vision_recall"] == 1.0
    assert gain["delta_exact_board"] > 0.5

    # 5. Empty & over-trigger sanity checks
    rep_empty = grade_v3_submissions({}, ground_truth_path=DEFAULT_V3_GT_PATH, group="G2")
    assert rep_empty["overall"]["clean_board_fpr"] is None
    assert rep_empty["overall"]["completion_rate"] == 0.0

    halluc_subs = {
        tid: {
            "task_id": tid,
            "board_verdict": "FAIL",
            "findings": [{"rule_id": "gerber.solder_mask_bridge", "component": "U99"}],
            "answers": {},
            "tools_used": ["view"],
        }
        for tid in gt_map
    }
    rep_hal = grade_v3_submissions(halluc_subs, ground_truth_path=DEFAULT_V3_GT_PATH, group="G1")
    assert rep_hal["overall"]["clean_board_fpr"] == 1.0
    assert rep_hal["overall"]["evidence_grounding"] == 0.0

    # 6. Leaderboard scanner
    res_root = tmp_path / "results_v3"
    for grp, subs in [("G1", g1_subs), ("G2", oracle_subs)]:
        d = res_root / "test_vendor" / "test-model" / grp
        d.mkdir(parents=True)
        (d / "submissions.json").write_text(json.dumps({"submissions": list(subs.values())}), encoding="utf-8")
    lb = scan_v3_results_and_build_leaderboard(res_root, ground_truth_path=DEFAULT_V3_GT_PATH, leaderboard_md_path=res_root / "leaderboard.md")
    assert lb["entry_count"] == 2
    assert "Single-Variable Pure-Vision Net Gain (`G2 - G1`)" in lb["markdown"]
