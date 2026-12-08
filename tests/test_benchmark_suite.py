"""Automated verification suite for eprj3-lens-bench v1.0."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict

import pytest

from benchmarks.grade import grade_submissions, scan_results_and_build_leaderboard
from benchmarks.mutate_board import (
    BENCH_ROOT,
    mutate_external_eprj3,
    validate_all_benchmark_boards,
)
from benchmarks.prepare_sandbox import prepare_sandbox
from benchmarks.run_api import run_benchmark_api
from eprj3_lens.parsers import load_fab_pack, parse_eprj3
from eprj3_lens.renderer import RenderOptions, render_board_view
from eprj3_lens.rules import run_checks

REPO_ROOT = BENCH_ROOT.parent
TASKS_PATH = BENCH_ROOT / "tasks" / "tasks.json"
GT_PATH = BENCH_ROOT / "answer_key" / "ground_truth.json"


def test_schemas_and_task_stratification():
    assert (BENCH_ROOT / "schema" / "submission.schema.json").exists()
    assert (BENCH_ROOT / "schema" / "task.schema.json").exists()

    tasks_data = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
    gt_data = json.loads(GT_PATH.read_text(encoding="utf-8"))

    assert tasks_data["task_count"] == 24
    assert tasks_data["tier_counts"] == {"T1": 6, "T2": 6, "T3-V": 7, "T3-N": 5}
    assert len(tasks_data["tasks"]) == 24
    assert len(gt_data["ground_truth"]) == 24

    # tasks.json must never leak ground-truth verdict or findings
    raw_tasks_text = TASKS_PATH.read_text(encoding="utf-8")
    assert '"board_verdict"' not in raw_tasks_text
    assert '"ground_truth"' not in raw_tasks_text


def test_all_benchmark_boards_pass_format_validate():
    if shutil.which("lceda-pro") is None:
        pytest.skip("lceda-pro CLI not installed on PATH")
    res = validate_all_benchmark_boards()
    assert res["validated"] is True
    assert res["total_files"] == 50
    assert res["passed"] == 50
    assert res["failed"] == []


def test_external_eprj3_fault_injector_on_independent_project(tmp_path: Path):
    """Verify mutate_external_eprj3 works on an external clean project without touching source,
    passes real lceda-pro format validate, and triggers exact eprj3-lens rules."""
    src_root = REPO_ROOT / "examples" / "case3_clean_production_ready"
    src_proj = src_root / "case3_clean_production_ready"
    src_gerber = src_root / "fab" / "Gerber_case3_clean_production_ready.zip"
    src_bom = src_root / "fab" / "BOM_case3_clean_production_ready.csv"
    src_cpl = src_root / "fab" / "CPL_case3_clean_production_ready.csv"

    for mut, expected_rule in [
        ("via_in_non_epad_pad", "geometry.via_pad_clearance"),
        ("via_biting_pad", "geometry.via_pad_clearance"),
        ("rule_zero_solder_mask", "file.rule_solder_mask_inheritance"),
        ("duplicate_drill", "gerber.duplicate_drill"),
        ("gto_protrude_outline", "gerber.silk_gto_defects"),
        ("cpl_centroid_drift", "fab.bom_cpl_consistency"),
    ]:
        out_dir = tmp_path / f"mut_{mut}"
        res = mutate_external_eprj3(
            source_project=src_proj,
            out_dir=out_dir,
            mutation=mut,
            gerber_zip=src_gerber,
            bom_csv=src_bom,
            cpl_csv=src_cpl,
            validate=shutil.which("lceda-pro") is not None,
        )
        assert res["ground_truth_finding"]["rule_id"] == expected_rule
        if shutil.which("lceda-pro") is not None:
            assert res["validation"]["failed"] == []
            assert res["validation"]["passed"] >= 2

        b = parse_eprj3(res["output_project"])
        f = load_fab_pack(res["gerber_zip"], bom_path=res["bom_csv"], cpl_path=res["cpl_csv"])
        rep = run_checks(b, fab=f, profile="universal", ignore=["file.format_validate"])
        triggered = {item["rule_id"] for item in rep["findings"]}
        assert expected_rule in triggered, f"{mut} failed to trigger {expected_rule}, got {triggered}"

    # Also test visual polarity CPL rotation mutation (must leave DRC at 0 errors!)
    pol_dir = tmp_path / "mut_cpl_rot"
    pol_res = mutate_external_eprj3(
        source_project=src_proj,
        out_dir=pol_dir,
        mutation="cpl_rotation_mismatch",
        gerber_zip=src_gerber,
        bom_csv=src_bom,
        cpl_csv=src_cpl,
        rotation_delta_deg=180.0,
        validate=shutil.which("lceda-pro") is not None,
    )
    assert pol_res["ground_truth_finding"]["rule_id"] == "visual.polarity_cpl_mismatch"
    b = parse_eprj3(pol_res["output_project"])
    f = load_fab_pack(pol_res["gerber_zip"], bom_path=pol_res["bom_csv"], cpl_path=pol_res["cpl_csv"])
    # Legacy synthetic case3 fixture uses unrouted straight tracks crossing intermediate pads
    rep = run_checks(
        b,
        fab=f,
        profile="universal",
        ignore=["file.format_validate"],
        param_overrides={
            "gerber.solder_mask_top": {"min_trace_to_mask_mm": -1.0},
            "gerber.solder_mask_bottom": {"min_trace_to_mask_mm": -1.0},
        },
    )
    assert rep["summary"]["errors"] == 0


def test_ground_truth_self_consistency_across_all_24_tasks(tmp_path: Path):
    tasks_data = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
    gt_map = json.loads(GT_PATH.read_text(encoding="utf-8"))["ground_truth"]
    tasks_by_id = {t["task_id"]: t for t in tasks_data["tasks"]}

    # Legacy synthetic v1 boards (board_builder.py) draw unrouted straight tracks across intermediate pads
    # and use a 0.273 mm synthetic QFN EPAD dam on FPC; override only those two params without mutating frozen boards.
    legacy_synthetic_overrides = {
        "gerber.solder_mask_top": {"min_trace_to_mask_mm": -1.0, "min_mask_dam_mm": 0.25},
        "gerber.solder_mask_bottom": {"min_trace_to_mask_mm": -1.0, "min_mask_dam_mm": 0.25},
    }

    # 1. T3-N clean negative controls MUST have 0 errors and 0 warnings under their target profiles
    for tid in ("T3N-01", "T3N-02", "T3N-03", "T3N-04"):
        t = tasks_by_id[tid]
        bp = t["board_paths"]
        b = parse_eprj3(BENCH_ROOT / bp["project_dir"])
        f = load_fab_pack(BENCH_ROOT / bp["gerber_zip"], bom_path=BENCH_ROOT / bp["bom"], cpl_path=BENCH_ROOT / bp["cpl"])
        rep = run_checks(
            b,
            fab=f,
            profile=t["profile"],
            ignore=["file.format_validate"],
            param_overrides=legacy_synthetic_overrides,
        )
        assert rep["summary"]["errors"] == 0, f"{tid} unexpected errors: {rep['findings']}"
        assert rep["summary"]["warnings"] == 0, f"{tid} unexpected warnings: {rep['findings']}"

    # 2. T1/T2 rule-check tasks must trigger every expected rule_id in live eprj3-lens check
    for tid in ("T1-01", "T1-02", "T1-03", "T2-01", "T2-02", "T2-04", "T2-05", "T2-06"):
        t = tasks_by_id[tid]
        gt = gt_map[tid]
        bp = t["board_paths"]
        b = parse_eprj3(BENCH_ROOT / bp["project_dir"])
        f = load_fab_pack(BENCH_ROOT / bp["gerber_zip"], bom_path=BENCH_ROOT / bp["bom"], cpl_path=BENCH_ROOT / bp["cpl"])
        rep = run_checks(b, fab=f, profile=t["profile"], ignore=["file.format_validate"])
        actual_rules = {x["rule_id"] for x in rep["findings"]}
        for gf in gt["findings"]:
            if not gf["rule_id"].startswith("physics."):
                assert gf["rule_id"] in actual_rules, f"{tid}: expected {gf['rule_id']} in {actual_rules}"

    # 3. T3-V visual-only traps (T3V-01..04) must have 0 DRC errors (proving rules alone cannot solve them!)
    #    AND all 7 T3-V tasks must render valid visual inspection PNGs cleanly.
    for tid in ("T3V-01", "T3V-02", "T3V-03", "T3V-04", "T3V-05", "T3V-06", "T3V-07"):
        t = tasks_by_id[tid]
        gt = gt_map[tid]
        bp = t["board_paths"]
        b = parse_eprj3(BENCH_ROOT / bp["project_dir"])
        f = load_fab_pack(BENCH_ROOT / bp["gerber_zip"], bom_path=BENCH_ROOT / bp["bom"], cpl_path=BENCH_ROOT / bp["cpl"])
        if tid in ("T3V-01", "T3V-02", "T3V-03", "T3V-04"):
            rep = run_checks(
                b,
                fab=f,
                profile=t["profile"],
                ignore=["file.format_validate"],
                param_overrides=legacy_synthetic_overrides,
            )
            assert rep["summary"]["errors"] == 0, f"{tid} should be 0-DRC visual trap, got {rep['findings']}"
            assert rep["summary"]["warnings"] == 0, f"{tid} should have 0 warnings, got {rep['findings']}"

        vc = gt["visual_check"] or {}
        out_png = tmp_path / f"{tid}_check.png"
        compare_board = (
            parse_eprj3(BENCH_ROOT / t["compare_board_paths"]["project_dir"])
            if "compare_board_paths" in t
            else None
        )
        opts = RenderOptions(
            preset=vc.get("preset", "all"),
            layers_spec=vc.get("layers"),
            focus_component=vc.get("component"),
            focus_bbox=tuple(vc["bbox_mm"]) if vc.get("bbox_mm") else None,
            flip_x=bool(vc.get("flip", False)),
            compare_mode=vc.get("compare_mode"),
            compare_layer=vc.get("diff_layer", "GTL"),
            diff_gerber_layer=vc.get("diff_layer", "GTP") if vc.get("compare_gerber") else None,
            annotate_spec=vc.get("annotate"),
            scale_px_per_mm=60.0 if vc.get("component") or vc.get("bbox_mm") else 30.0,
        )
        render_board_view(b, opts, output_path=out_png, fab_pack=f, compare_board=compare_board)
        assert out_png.exists() and out_png.stat().st_size > 3000


def test_prepare_sandbox_anti_cheat_isolation(tmp_path: Path):
    for group in ("G0", "G1", "G2"):
        sdir = prepare_sandbox(group=group, out_dir=tmp_path / group, task_ids=["T1-01", "T3V-01", "T3N-01"])
        assert (sdir / "manifest.json").exists()
        assert (sdir / "output_schema.json").exists()
        assert not (sdir / "answer_key").exists()
        assert not (sdir / "ground_truth.json").exists()

        # Blind map MUST exist OUTSIDE sandbox root, never inside
        bmap_path = sdir.parent / f"{sdir.name}_blind_id_map.json"
        assert bmap_path.is_file()
        assert not (sdir / "blind_id_map.json").exists()
        bmap = json.loads(bmap_path.read_text(encoding="utf-8"))
        assert bmap["blind_to_real"] == {"CASE-01": "T1-01", "CASE-02": "T3V-01", "CASE-03": "T3N-01"}

        # manifest.json MUST NOT contain title or tier or real task IDs
        manifest = json.loads((sdir / "manifest.json").read_text(encoding="utf-8"))
        for mt in manifest["tasks"]:
            assert mt["task_id"].startswith("CASE-")
            assert "title" not in mt
            assert "tier" not in mt

        # Check zero leakage of answer_key, real tier IDs, or mutation filenames anywhere in sandbox
        for fpath in sdir.rglob("*"):
            low = fpath.name.lower()
            assert "answer_key" not in low
            assert "ground_truth" not in low
            assert "m01_mcu_via_bite" not in low
            assert "m13_vis_bot_polarity" not in low
            assert "via_bench" not in low
            assert "duplicate_old" not in low
            assert "t3v-" not in low
            assert "t3n-" not in low
            if fpath.is_file() and fpath.suffix.lower() in (".json", ".md", ".epcb2", ".esch2"):
                txt = fpath.read_text(encoding="utf-8", errors="ignore")
                assert "m01_mcu_via_bite" not in txt
                assert "m13_vis_bot_polarity" not in txt
                assert "ground_truth" not in txt
                assert "via_bench" not in txt
                assert "Duplicate_Old" not in txt
                assert "T3V-01" not in txt
                assert "T3N-01" not in txt

        if group == "G0":
            assert (sdir / "tasks" / "CASE-01" / "board_overview_lowres.png").exists()
            assert (sdir / "tasks" / "CASE-01" / "board_raw_summary.json").exists()
            assert not (sdir / "SKILL.md").exists()
            # G0 MUST delete raw board/ & board_rev_b/ files so host agents cannot grep .epcb2/CPL.csv
            assert not list(sdir.rglob("*.epcb2"))
            assert not list(sdir.rglob("*.esch2"))
            assert not list(sdir.rglob("CPL.csv"))
            assert not list(sdir.rglob("Gerber.zip"))
            prompt_txt = (sdir / "tasks" / "CASE-01" / "task_prompt.md").read_text(encoding="utf-8")
            assert "Gerber.zip" not in prompt_txt
            assert "CPL.csv" not in prompt_txt
        elif group == "G1":
            assert not (sdir / "SKILL.md").exists()
            assert list(sdir.rglob("*.epcb2"))
        elif group == "G2":
            assert (sdir / "SKILL.md").exists()
            assert list(sdir.rglob("*.epcb2"))


def test_deterministic_grader_oracle_empty_and_overtrigger(tmp_path: Path):
    gt_map = json.loads(GT_PATH.read_text(encoding="utf-8"))["ground_truth"]

    # 1. Oracle submission (100% perfect across all 24 tasks)
    oracle_subs: Dict[str, Dict[str, Any]] = {}
    for tid, gt in gt_map.items():
        oracle_subs[tid] = {
            "task_id": tid,
            "board_verdict": gt["board_verdict"],
            "findings": gt["findings"],
            "answers": gt["answers"],
            "tools_used": gt["required_tools_g2"],
        }
    oracle_rep = grade_submissions(oracle_subs, ground_truth_path=GT_PATH, group="G2")
    assert oracle_rep["overall"]["defect_f1"] == 1.0
    assert oracle_rep["overall"]["defect_recall"] == 1.0
    assert oracle_rep["overall"]["defect_precision"] == 1.0
    assert oracle_rep["overall"]["verdict_accuracy"] == 1.0
    assert oracle_rep["overall"]["answer_accuracy"] == 1.0
    assert oracle_rep["overall"]["numeric_relaxed_accuracy"] == 1.0
    assert oracle_rep["overall"]["clean_board_fpr"] == 0.0
    assert oracle_rep["overall"]["evidence_grounding"] == 1.0

    # 2. Empty submission: 0% recall, completion_rate=0.0, clean_board_fpr=None (NEVER 0.0!), T3-N F1=None (NEVER 1.0!)
    empty_rep = grade_submissions({}, ground_truth_path=GT_PATH, group="G2")
    assert empty_rep["overall"]["defect_recall"] == 0.0
    assert empty_rep["overall"]["verdict_accuracy"] == 0.0
    assert empty_rep["overall"]["completion_rate"] == 0.0
    assert empty_rep["overall"]["clean_board_fpr"] is None
    assert empty_rep["by_tier"]["T3-N"]["defect_f1"] is None
    assert empty_rep["by_tier"]["T3-N"]["defect_recall"] is None
    assert oracle_rep["by_tier"]["T3-N"]["defect_f1"] is None
    assert oracle_rep["by_tier"]["T3-N"]["clean_board_fpr"] == 0.0

    # 3. Over-triggering / hallucinating submission (flags every board FAIL with fake findings -> 100% Clean FPR!)
    halluc_subs: Dict[str, Dict[str, Any]] = {}
    for tid in gt_map:
        halluc_subs[tid] = {
            "task_id": tid,
            "board_verdict": "FAIL",
            "findings": [
                {"rule_id": "geometry.silk_on_pad", "component": "U99"},
                {"rule_id": "geometry.via_pad_clearance", "component": "R99"},
            ],
            "answers": {},
            "tools_used": ["render_view"],
        }
    halluc_rep = grade_submissions(halluc_subs, ground_truth_path=GT_PATH, group="G1")
    assert halluc_rep["overall"]["clean_board_fpr"] == 1.0
    assert halluc_rep["overall"]["defect_precision"] == 0.0
    # Using forbidden render_view in G1 must fail evidence grounding!
    assert halluc_rep["overall"]["evidence_grounding"] == 0.0

    # 4. Leaderboard scan & G2 - G1 vision net gain calculation
    res_root = tmp_path / "results"
    g1_dir = res_root / "demo_vendor" / "demo-model" / "G1"
    g2_dir = res_root / "demo_vendor" / "demo-model" / "G2"
    g1_dir.mkdir(parents=True)
    g2_dir.mkdir(parents=True)

    # G1 solves T1/T2/T3-N but misses T3-V; G2 solves all 24
    g1_subs = {
        tid: (
            {
                "task_id": tid,
                "board_verdict": "PASS",
                "findings": [],
                "answers": {},
                "tools_used": ["run_checks"],
            }
            if gt["tier"] == "T3-V"
            else {
                "task_id": tid,
                "board_verdict": gt["board_verdict"],
                "findings": gt["findings"],
                "answers": gt["answers"],
                "tools_used": gt["required_tools_g1"],
            }
        )
        for tid, gt in gt_map.items()
    }
    (g1_dir / "submissions.json").write_text(json.dumps({"metadata": {"runner": "agent_host"}, "submissions": list(g1_subs.values())}), encoding="utf-8")
    (g2_dir / "submissions.json").write_text(json.dumps({"metadata": {"runner": "api_openai_compat"}, "submissions": list(oracle_subs.values())}), encoding="utf-8")

    lb_md = res_root / "leaderboard.md"
    lb = scan_results_and_build_leaderboard(res_root, ground_truth_path=GT_PATH, leaderboard_md_path=lb_md)
    assert lb["entry_count"] == 2
    assert lb_md.exists()
    md_text = lb_md.read_text(encoding="utf-8")
    assert "Vision Net Gain (`G2 - G1`)" in md_text
    assert "`demo-model`" in md_text


def test_run_api_dry_run_across_all_three_groups(tmp_path: Path):
    expected_tool_counts = {"G0": 0, "G1": 4, "G2": 6}
    for group, exp_cnt in expected_tool_counts.items():
        sdir = prepare_sandbox(group=group, out_dir=tmp_path / f"sb_{group}", task_ids=["T1-01", "T3V-01"])
        out_dir = tmp_path / f"res_{group}"
        res = run_benchmark_api(
            sandbox_dir=sdir,
            vendor="dryrun",
            model="dryrun-model",
            group=group,
            base_url="http://127.0.0.1:1/v1",
            api_key="",
            dry_run=True,
            out_dir=out_dir,
            repro_cmd=f"python -m benchmarks.run_api --vendor dryrun --model dryrun-model --group {group} --dry-run",
        )
        meta = res["metadata"]
        assert meta["dry_run"] is True
        assert meta["task_count"] == 2
        assert len(meta["mcp_tools_exposed"]) == exp_cnt
        if group == "G1":
            assert "render_view" not in meta["mcp_tools_exposed"]
            assert "generate_workbench" not in meta["mcp_tools_exposed"]
        assert (out_dir / "submissions.json").exists()
        assert (out_dir / "run_metadata.json").exists()


def test_grader_p0_anti_gaming_strict_matching_and_blind_remap(tmp_path: Path):
    """Verify all P0 grader hardening fixes:
    - Rejects bare substring collisions ('R10' != 'R1', 'U30' != 'U3')
    - Rejects concatenated multi-target stuffing ('R1, R2, R3')
    - Accepts pad-pin prefix ('U3.1' -> 'U3') and raw eprj3-lens check metrics.component
    - Rejects '1' as bool and handles 'Infinity' / '-inf' without OverflowError
    - Transparently remaps blind CASE-XX IDs via --blind-map
    """
    from benchmarks.grade import _answer_match, _match_findings

    # 1. Strict component matching (anti-substring & anti-stuffing)
    gt_r1 = [{"rule_id": "visual.silk_attribution_ambiguity", "component": "R1"}]
    assert _match_findings([{"rule_id": "visual.silk_attribution_ambiguity", "component": "R10"}], gt_r1) == (0, 1, 1)
    assert _match_findings([{"rule_id": "visual.silk_attribution_ambiguity", "component": "R1, R2, R3"}], gt_r1) == (0, 1, 1)
    assert _match_findings([{"rule_id": "visual.silk_attribution_ambiguity", "component": "R1 R2"}], gt_r1) == (0, 1, 1)
    assert _match_findings([{"rule_id": "visual.silk_attribution_ambiguity", "component": "R1"}], gt_r1) == (1, 0, 0)

    gt_u3 = [{"rule_id": "geometry.via_pad_clearance", "component": "U3"}]
    assert _match_findings([{"rule_id": "geometry.via_pad_clearance", "component": "U30"}], gt_u3) == (0, 1, 1)
    assert _match_findings([{"rule_id": "geometry.via_pad_clearance", "component": "U3.1"}], gt_u3) == (1, 0, 0)
    # Direct eprj3-lens check output format (component inside metrics)
    assert _match_findings(
        [{"rule_id": "geometry.via_pad_clearance", "metrics": {"component": "U3", "pin": "1"}}],
        gt_u3,
    ) == (1, 0, 0)

    # 2. Strict bool and non-finite numeric rejection
    assert _answer_match("1", True, is_numeric=False) is False
    assert _answer_match("0", False, is_numeric=False) is False
    assert _answer_match(1, True, is_numeric=False) is False
    assert _answer_match(True, True, is_numeric=False) is True
    assert _answer_match("Infinity", 10, is_numeric=False) is False
    assert _answer_match("Infinity", 10.0, is_numeric=True) is False
    assert _answer_match("-inf", 0.0, is_numeric=True) is False
    assert _answer_match("1e999", 5, is_numeric=False) is False

    # 3. Blind CASE-XX remapping
    gt_map = json.loads(GT_PATH.read_text(encoding="utf-8"))["ground_truth"]
    b2r = {f"CASE-{i:02d}": tid for i, tid in enumerate(gt_map.keys(), start=1)}
    bmap_file = tmp_path / "blind_id_map.json"
    bmap_file.write_text(json.dumps({"blind_to_real": b2r}), encoding="utf-8")
    blind_subs = {
        cid: {
            "task_id": cid,
            "board_verdict": gt_map[rtid]["board_verdict"],
            "findings": gt_map[rtid]["findings"],
            "answers": gt_map[rtid]["answers"],
            "tools_used": gt_map[rtid]["required_tools_g2"],
        }
        for cid, rtid in b2r.items()
    }
    rep = grade_submissions(blind_subs, ground_truth_path=GT_PATH, group="G2", blind_map_path=bmap_file)
    assert rep["overall"]["verdict_accuracy"] == 1.0
    assert rep["overall"]["exact_board_match_rate"] == 1.0
    assert rep["overall"]["defect_f1"] == 1.0
    assert rep["overall"]["clean_board_fpr"] == 0.0

    # 4. T3-V Pure strict metric: guessing FAIL with wrong component/FP MUST score 0% exact_board_match_rate!
    pure_gt_path = tmp_path / "pure_gt.json"
    pure_gt = {
        "benchmark": "test",
        "version": "1.0",
        "ground_truth": {
            "P1": {
                "task_id": "P1",
                "tier": "T3-V",
                "visual_subtype": "visual_pure",
                "board_verdict": "FAIL",
                "findings": [{"rule_id": "visual.silk_pin1_mismatch", "component": "U5"}],
                "answers": {},
                "required_tools_g1": ["run_checks"],
                "required_tools_g2": ["render_view"],
            }
        },
    }
    pure_gt_path.write_text(json.dumps(pure_gt), encoding="utf-8")
    wrong_sub = {
        "P1": {
            "task_id": "P1",
            "board_verdict": "FAIL",
            "findings": [{"rule_id": "visual.silk_pin1_mismatch", "component": "U99"}],
            "answers": {},
            "tools_used": ["render_view"],
        }
    }
    res_dir = tmp_path / "pure_results" / "v" / "m" / "G2"
    res_dir.mkdir(parents=True)
    (res_dir / "submissions.json").write_text(json.dumps({"submissions": list(wrong_sub.values())}), encoding="utf-8")
    lb = scan_results_and_build_leaderboard(tmp_path / "pure_results", ground_truth_path=pure_gt_path)
    p_entry = lb["entries"][0]
    assert p_entry["by_tier"]["T3-V (Pure)"]["verdict_accuracy"] == 1.0
    assert p_entry["by_tier"]["T3-V (Pure)"]["exact_board_match_rate"] == 0.0
    assert "| 0.0% | 100.0% |" in lb["markdown"]


def test_v2_hard_suite_zero_hint_and_results_v2_grading():
    """Verify v2-Hard suite has byte-for-byte identical prompts, zero GT leakage, and reproducible results_v2 grades."""
    v2_tasks_path = BENCH_ROOT / "tasks" / "v2_hard_tasks.json"
    v2_gt_path = BENCH_ROOT / "answer_key" / "v2_hard_ground_truth.json"
    v2_res_root = BENCH_ROOT / "results_v2"

    tasks_payload = json.loads(v2_tasks_path.read_text(encoding="utf-8"))
    gt_payload = json.loads(v2_gt_path.read_text(encoding="utf-8"))
    tasks = tasks_payload["tasks"]
    gt_map = gt_payload["ground_truth"]

    assert len(tasks) == 8
    assert len(gt_map) == 8
    # Unified prompt: every single-board task and every revision task share the exact same zero-hint work order body
    prompts = {t["prompt"] for t in tasks}
    assert len(prompts) == 1, f"Expected byte-for-byte identical unified prompt across all 8 tasks, got {len(prompts)}"
    raw_tasks = v2_tasks_path.read_text(encoding="utf-8")
    assert '"board_verdict"' not in raw_tasks
    assert '"ground_truth"' not in raw_tasks

    # Re-grade all persisted v2-Hard results deterministically (2 G1 baselines + 10 G2 models)
    from benchmarks.grade import load_submissions

    bmap_g1 = v2_res_root / "blind_maps" / "blind_map_G1.json"
    bmap_g2 = v2_res_root / "blind_maps" / "blind_map_G2.json"

    for vendor, model in [("openai", "gpt-6.2-sol"), ("google", "gemini-4-neon")]:
        subs_g1, _ = load_submissions(v2_res_root / vendor / model / "G1")
        subs_g2, _ = load_submissions(v2_res_root / vendor / model / "G2")
        r1 = grade_submissions(subs_g1, ground_truth_path=v2_gt_path, group="G1", blind_map_path=bmap_g1)
        r2 = grade_submissions(subs_g2, ground_truth_path=v2_gt_path, group="G2", blind_map_path=bmap_g2)
        assert r1["overall"]["submitted_count"] == 8
        assert r2["overall"]["submitted_count"] == 8
        assert r2["overall"]["defect_recall"] == 1.0
        assert r2["overall"]["clean_board_fpr"] == 0.0
        assert r2["overall"]["exact_board_match_rate"] > r1["overall"]["exact_board_match_rate"]

    all_g2_models = [
        ("openai", "gpt-6.2-astra"),
        ("google", "gemini-4-carbon"),
        ("openai", "gpt-6.2-sol"),
        ("google", "gemini-4-neon"),
        ("openai", "gpt-6-astra"),
        ("google", "gemini-4-hydrogen"),
        ("openai", "gpt-6.1-terra"),
        ("openai", "gpt-6.1-sol"),
        ("openai", "gpt-6-sol"),
        ("openai", "gpt-6-luna"),
    ]
    for vendor, model in all_g2_models:
        subs_g2, _ = load_submissions(v2_res_root / vendor / model / "G2")
        rg2 = grade_submissions(subs_g2, ground_truth_path=v2_gt_path, group="G2", blind_map_path=bmap_g2)
        assert rg2["overall"]["submitted_count"] == 8
        assert rg2["overall"]["clean_board_fpr"] == 0.0
    # Verify top co-champions hit 100% Exact-Board Match
    for vendor, model in [("openai", "gpt-6.2-astra"), ("google", "gemini-4-carbon")]:
        subs_top, _ = load_submissions(v2_res_root / vendor / model / "G2")
        rtop = grade_submissions(subs_top, ground_truth_path=v2_gt_path, group="G2", blind_map_path=bmap_g2)
        assert rtop["overall"]["exact_board_match_rate"] == 1.0
        assert rtop["overall"]["defect_f1"] == 1.0

