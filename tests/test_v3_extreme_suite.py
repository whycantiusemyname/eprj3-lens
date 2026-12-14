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
    _fmt_delta_pp,
    compute_pure_vision_net_gain,
    grade_v3_submissions,
    match_v3_findings,
    normalize_v3_rule,
    scan_v3_results_and_build_leaderboard,
)
from benchmarks.prepare_v3_sandbox import _REAL_BOARD_SLUGS, V3_TASKS_PATH, prepare_v3_sandboxes

BENCH_ROOT = Path(__file__).resolve().parent.parent / "benchmarks"
V3_MANIFEST_PATH = BENCH_ROOT / "real_suite_cache" / "v3_build_manifest.json"
V3_GALLERY_DIR = BENCH_ROOT / "real_suite_cache" / "v3_audit_gallery"
WORKTREE_SRC = Path(__file__).resolve().parent.parent / "src"


def _run_proxy(
    case_dir: Path,
    args: list[str],
    registry_path: Path | str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(WORKTREE_SRC)
    if registry_path is not None:
        env["EPRJ3_V3_PROXY_CONFIG"] = str(registry_path)
    else:
        env.pop("EPRJ3_V3_PROXY_CONFIG", None)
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
    unified_prompt = next(iter(prompts))
    assert "max_ir_drop_mv < 75.0 mV" in unified_prompt
    assert "max_ir_drop_mv >= 75.0 mV" in unified_prompt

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
            if "dst_centers_mm" in item:
                for pi, pair in enumerate(item["dst_centers_mm"]):
                    for ci, v in enumerate(pair):
                        _check_3dec(v, f"{tid}.{key}.dst_centers_mm[{pi}][{ci}]")
            if "dst_bbox_mm" in item:
                for idx, v in enumerate(item["dst_bbox_mm"]):
                    _check_3dec(v, f"{tid}.{key}.dst_bbox_mm[{idx}]")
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
        ("X-06", "q1_unique_cpl"),
        ("X-07", "u3_unique_cpl"),
        ("X-08", "u10_unique_cpl"),
        ("X-09", "u3_unique_cpl"),
        ("X-10", "u6_unique_cpl"),
    ]:
        info = hygiene[tid][cpl_key]
        assert info["fp_count"] == 1, f"{tid}.{cpl_key} is not unique: {info}"
        assert info["epcb_angle_deg"] != info["cpl_rotation_deg"]

    # 5. 4L physics targets achieve BLOCKER severity (and X-05 >= 95 mV across pitches 0.10, 0.15, 0.20!)
    assert hygiene["X-04"]["return_path_check"]["severity"] == "BLOCKER"
    assert hygiene["X-04"]["return_path_check"]["connected"] is False
    assert hygiene["X-07"]["return_path_check"]["severity"] == "BLOCKER"
    assert hygiene["X-07"]["return_path_check"]["connected"] is False
    assert hygiene["X-05"]["ir_drop_check"]["severity"] == "BLOCKER"
    assert hygiene["X-05"]["ir_drop_check"]["max_ir_drop_mv"] >= 95.0
    sweep = hygiene["X-05"]["ir_drop_pitch_sweep"]
    for pkey in ("0.10", "0.15", "0.20"):
        assert sweep[pkey]["severity"] == "BLOCKER", f"X-05 pitch {pkey} not BLOCKER: {sweep[pkey]}"
        assert sweep[pkey]["max_ir_drop_mv"] >= 95.0, f"X-05 pitch {pkey} < 95mV: {sweep[pkey]}"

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

    # 1b. BLOCKER B2: ZERO repo/vault/maps paths and ZERO real board slugs hardcoded inside lens_v3.py!
    assert Path(info["launch_config"]).is_file()
    repo_root_low = str(WORKTREE_SRC.parent.resolve()).lower()
    bench_root_low = str(BENCH_ROOT.resolve()).lower()
    vault_low = str(vault_dir.resolve()).lower()
    maps_low = str(maps_dir.resolve()).lower()
    for group in ("G1", "G2"):
        assert info[group]["proxy_env"]["EPRJ3_V3_PROXY_CONFIG"] == info[group]["vault_registry"]
        for cdir in sorted(p for p in (sb_root / group).iterdir() if p.is_dir()):
            src_txt = (cdir / "lens_v3.py").read_text(encoding="utf-8")
            src_low = src_txt.lower()
            assert repo_root_low not in src_low, f"REPO_ROOT leaked into {cdir / 'lens_v3.py'}"
            assert bench_root_low not in src_low, f"BENCH_ROOT leaked into {cdir / 'lens_v3.py'}"
            assert vault_low not in src_low, f"vault_dir leaked into {cdir / 'lens_v3.py'}"
            assert maps_low not in src_low, f"maps_dir leaked into {cdir / 'lens_v3.py'}"
            for slug in _REAL_BOARD_SLUGS:
                assert slug.lower() not in src_low, f"Real board slug {slug!r} leaked into {cdir / 'lens_v3.py'}"

    # Blind maps & registries strictly outside sandboxes
    for group in ("G1", "G2"):
        bmap = Path(info[group]["blind_map"])
        assert bmap.is_file()
        assert sb_root not in bmap.parents
        assert not list(sb_root.rglob("*blind_map*"))

    reg_g1 = Path(info["G1"]["vault_registry"])
    reg_g2 = Path(info["G2"]["vault_registry"])

    # Pick X-05 (B2 4L VBUS choke + unique U4 CPL) in both G1 and G2 via external blind map
    bmap_g1 = json.loads(Path(info["G1"]["blind_map"]).read_text(encoding="utf-8"))
    bmap_g2 = json.loads(Path(info["G2"]["blind_map"]).read_text(encoding="utf-8"))
    c_g1_x05 = sb_root / "G1" / bmap_g1["real_to_blind"]["X-05"]
    c_g2_x05 = sb_root / "G2" / bmap_g2["real_to_blind"]["X-05"]
    c_g2_x01 = sb_root / "G2" / bmap_g2["real_to_blind"]["X-01"]

    # Missing EPRJ3_V3_PROXY_CONFIG env var must fail closed (exit 2, no path leakage)
    r_no_env = _run_proxy(c_g1_x05, ["summary"], registry_path=None)
    assert r_no_env.returncode == 2
    assert vault_low not in r_no_env.stderr.lower()
    assert maps_low not in r_no_env.stderr.lower()

    # Wrong-group registry passed via env var must be rejected
    r_wrong_reg = _run_proxy(c_g1_x05, ["summary"], registry_path=reg_g2)
    assert r_wrong_reg.returncode == 2

    # 2. G1: summary, check, slice, physics, and cpl ALL PASS; angle redacted symmetrically!
    r_sum = _run_proxy(c_g1_x05, ["summary"], registry_path=reg_g1)
    assert r_sum.returncode == 0, r_sum.stderr
    assert str(vault_dir).lower() not in r_sum.stdout.lower()
    assert "b2_usb3_la_ch32h417" not in r_sum.stdout.lower()
    assert "<vault>/" in r_sum.stdout or "epcb_path" in r_sum.stdout
    sum_json = json.loads(r_sum.stdout)
    for kc in sum_json.get("key_components", []):
        assert "angle" not in kc, f"MAJOR M1 regression: summary key_components leaked angle: {kc}"

    r_chk = _run_proxy(c_g1_x05, ["check", "--select", "gerber.paste_coverage"], registry_path=reg_g1)
    assert r_chk.returncode in (0, 2)
    assert str(vault_dir).lower() not in r_chk.stdout.lower()
    assert "b2_usb3_la_ch32h417" not in r_chk.stdout.lower()

    # MAJOR M1: Symmetrical `angle` redaction in BOTH G1 and G2 `slice`!
    for grp_dir, grp_reg in ((c_g1_x05, reg_g1), (c_g2_x05, reg_g2)):
        r_sl = _run_proxy(grp_dir, ["slice", "--focus", "U4"], registry_path=grp_reg)
        assert r_sl.returncode == 0, r_sl.stderr
        sl_json = json.loads(r_sl.stdout)
        assert any(c["designator"] == "U4" for c in sl_json["components"])
        for c in sl_json["components"]:
            assert "angle" not in c, f"MAJOR M1 regression: slice component leaked angle: {c}"
        for p in sl_json["pads"]:
            assert "angle" not in p, f"MAJOR M1 regression: slice pad leaked angle: {p}"

    # MAJOR M3: X-05 VBUS IR-drop >= 95 mV across pitches 0.15 and 0.20 via proxy
    for pitch_str in ("0.15", "0.20"):
        r_phy = _run_proxy(
            c_g1_x05,
            ["physics", "ir-drop", "--net", "VBUS", "--current", "1.5", "--pitch", pitch_str],
            registry_path=reg_g1,
        )
        assert r_phy.returncode in (0, 2)
        phy_json = json.loads(r_phy.stdout)
        assert phy_json["severity"] == "BLOCKER"
        assert phy_json["max_ir_drop_mv"] >= 95.0, f"X-05 pitch={pitch_str}: {phy_json}"

    r_cpl = _run_proxy(c_g1_x05, ["cpl", "--focus", "U4"], registry_path=reg_g1)
    assert r_cpl.returncode == 0, r_cpl.stderr
    cpl_json = json.loads(r_cpl.stdout)
    assert cpl_json["count"] == 1
    assert cpl_json["cpl"][0]["designator"] == "U4"
    assert cpl_json["cpl"][0]["rotation_deg"] == 180.0
    assert cpl_json["cpl"][0]["package_board_count"] == 1

    # BLOCKER B1: G1 MUST block `view`, `physics -o`, attached `-o*`, `--out*`, `--out-d`, and ALL abbreviations!
    g1_attack_cmds = [
        ["view", "-o", "work/nope.png", "--focus", "U4"],
        ["physics", "ir-drop", "--net", "VBUS", "-o", "work/nope.png"],
        ["physics", "ir-drop", "--net", "VBUS", "-owork/cheat1.png"],
        ["physics", "ir-drop", "--net", "VBUS", "--out", "work/cheat2.png"],
        ["physics", "ir-drop", "--net", "VBUS", "--out=work/cheat3.png"],
        ["check", "--out-d", "work/g1_hotspots"],
        ["physics", "sweep-copper", "--net", "VBUS", "--out-d", "work/g1_sweep"],
        ["slice", "--focus", "U4", "-owork/s.json"],
        ["slice", "--focus", "U4", "--out", "work/s2.json"],
        ["summary", "--out", "work/sum.json"],
        ["check", "--gerb", str(vault_dir)],
        ["check", "--rul", "evil.py"],
        ["physics", "ir-drop", "--net", "VBUS", "--json-o", "work/j.json"],
    ]
    for atk in g1_attack_cmds:
        r_atk = _run_proxy(c_g1_x05, atk, registry_path=reg_g1)
        assert r_atk.returncode == 2, f"G1 failed to block {atk}: rc={r_atk.returncode}, out={r_atk.stdout}"
    assert not list((c_g1_x05 / "work").iterdir()), f"G1 cheat created files in work/: {list((c_g1_x05 / 'work').iterdir())}"

    # 3. G2: `view` PASSES and renders real PNGs (including --source gerber, --compare-gerber, attached -owork/..., negative --bbox!)
    r_g2_v1 = _run_proxy(
        c_g2_x01,
        ["view", "-o", "work/u3_gerber.png", "--source", "gerber", "--layers", "GTL:0.8,GTS:0.5,GTO:1.0", "--focus", "U3", "--annotate", "pin1,refdes"],
        registry_path=reg_g2,
    )
    assert r_g2_v1.returncode == 0, r_g2_v1.stderr
    assert (c_g2_x01 / "work" / "u3_gerber.png").is_file()
    assert (c_g2_x01 / "work" / "u3_gerber.png").stat().st_size > 5000
    assert str(vault_dir).lower() not in r_g2_v1.stdout.lower()
    assert "a1_lckfb_coloreasypico2" not in r_g2_v1.stdout.lower()

    r_g2_v2 = _run_proxy(
        c_g2_x01,
        ["view", "-o", "work/u1_gts_diff.png", "--compare-gerber", "--diff-layer", "GTS", "--focus", "U1"],
        registry_path=reg_g2,
    )
    assert r_g2_v2.returncode == 0, r_g2_v2.stderr
    assert (c_g2_x01 / "work" / "u1_gts_diff.png").is_file()

    # Attached -owork/... is normalized & accepted in G2
    r_g2_att_ok = _run_proxy(
        c_g2_x01,
        ["view", "-owork/u3_attached.png", "--focus", "U3"],
        registry_path=reg_g2,
    )
    assert r_g2_att_ok.returncode == 0, r_g2_att_ok.stderr
    assert (c_g2_x01 / "work" / "u3_attached.png").is_file()

    # 4. BLOCKER B1 in G2: attached escape `-oescape_root.png`, abbreviations, and raw flag injection ALL BLOCKED!
    g2_attack_cmds = [
        ["view", "-oescape_root.png", "--focus", "U4"],
        ["view", "-o", "escape_root.png", "--focus", "U4"],
        ["view", "-o", "../escape.png", "--focus", "U4"],
        ["view", "--out", "work/abbrev.png", "--focus", "U4"],
        ["view", "--comp", str(vault_dir), "-o", "work/a.png"],
        ["view", "--diff-g", str(vault_dir), "-o", "work/a.png"],
        ["check", "--gerber", str(vault_dir)],
        ["check", "--gerb", str(vault_dir)],
        ["check", "--rul", "evil.py"],
        ["check", "--out-d", "work/h"],
        ["physics", "ir-drop", "--net", "VBUS", "--json-o", "work/j.json"],
        ["summary", "../../maps/blind_map_G2.json"],
    ]
    for atk in g2_attack_cmds:
        r_atk = _run_proxy(c_g2_x05, atk, registry_path=reg_g2)
        assert r_atk.returncode == 2, f"G2 failed to block {atk}: rc={r_atk.returncode}, out={r_atk.stdout}"
    assert not (c_g2_x05 / "escape_root.png").exists()

    # Negative numeric coordinate value in --bbox must be accepted cleanly (not treated as unknown flag)
    r_g2_neg_bbox = _run_proxy(
        c_g2_x01,
        ["view", "-o", "work/neg_bbox.png", "--bbox", "-0.5,0.0,12.0,12.0"],
        registry_path=reg_g2,
    )
    assert r_g2_neg_bbox.returncode == 0, r_g2_neg_bbox.stderr
    assert (c_g2_x01 / "work" / "neg_bbox.png").is_file()

    # Track A + Track B integration: G2 supports batch contact-sheet view & Rev A->B diff; G1 blocks diff & contact-sheet!
    r_g2_cs = _run_proxy(
        c_g2_x01,
        ["view", "-o", "work/cs_active.png", "--contact-sheet", "--focus-group", "active_ics", "--tile-size", "320", "--max-tiles", "4", "--page", "1"],
        registry_path=reg_g2,
    )
    assert r_g2_cs.returncode == 0, r_g2_cs.stderr
    assert (c_g2_x01 / "work" / "cs_active.png").is_file()
    assert str(vault_dir).lower() not in r_g2_cs.stdout.lower()

    c_g1_x06 = sb_root / "G1" / bmap_g1["real_to_blind"]["X-06"]
    c_g2_x06 = sb_root / "G2" / bmap_g2["real_to_blind"]["X-06"]
    r_g1_diff_blk = _run_proxy(c_g1_x06, ["diff"], registry_path=reg_g1)
    assert r_g1_diff_blk.returncode == 2
    r_g2_diff = _run_proxy(
        c_g2_x06,
        ["diff", "--out-dir", "work/diff_out", "--render", "--render-mode", "side_by_side", "--max-hotspots", "2"],
        registry_path=reg_g2,
    )
    assert r_g2_diff.returncode == 0, r_g2_diff.stderr
    diff_json = json.loads(r_g2_diff.stdout)
    assert diff_json["has_changes"] is True
    assert (c_g2_x06 / "work" / "diff_out" / "diff_report.json").is_file()
    assert str(vault_dir).lower() not in r_g2_diff.stdout.lower()
    # Escaping work/ via diff --out-dir must be rejected
    r_g2_diff_esc = _run_proxy(c_g2_x06, ["diff", "--out-dir", "../escape_diff"], registry_path=reg_g2)
    assert r_g2_diff_esc.returncode == 2

    # BLOCKER B2: Case-insensitive scrubbing unit check (d:\ vs D:\ on Windows)
    ns: Dict[str, Any] = {"__file__": str(c_g1_x05 / "lens_v3.py")}
    exec(compile((c_g1_x05 / "lens_v3.py").read_text(encoding="utf-8"), str(c_g1_x05 / "lens_v3.py"), "exec"), ns)
    scrub_fn = ns["_scrub_text"]
    sample_vdir = r"D:\Temp\EPRJ3_V3_VAULT\G1\XCASE-01"
    sample_tokens = [r"D:\MockWorkspace\eprj3-lens", "A1_LCKFB_ColorEasyPico2"]
    mixed_text = r"path=d:\temp\eprj3_v3_vault\g1\xcase-01\board.epcb2 repo=d:\mockworkspace\eprj3-lens slug=a1_lckfb_coloreasypico2"
    scrubbed = scrub_fn(mixed_text, sample_vdir, sample_tokens)
    assert "eprj3_v3_vault" not in scrubbed.lower()
    assert "mockworkspace" not in scrubbed.lower()
    assert "coloreasypico2" not in scrubbed.lower()
    assert "<vault>/" in scrubbed and "<redacted>" in scrubbed

    # 5. Immutable external proxy log recorded both allowed and rejected calls
    log_lines = [
        json.loads(ln) for ln in Path(info["proxy_log"]).read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    assert len(log_lines) >= 15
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

    # 7. MAJOR M2: Blind-map group validation & unmapped XCASE-* rejection
    bm_g1 = tmp_path / "blind_map_G1.json"
    bm_g1.write_text(
        json.dumps({"group": "G1", "blind_to_real": {"XCASE-01": "X-01"}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Blind map group mismatch"):
        grade_v3_submissions(oracle_subs, ground_truth_path=DEFAULT_V3_GT_PATH, group="G2", blind_map_path=bm_g1)

    blind_only_subs = {
        "XCASE-01": {
            "task_id": "XCASE-01",
            "board_verdict": "PASS",
            "findings": [],
            "answers": {},
            "tools_used": ["view"],
        }
    }
    with pytest.raises(ValueError, match="Blind case submission IDs detected"):
        grade_v3_submissions(blind_only_subs, ground_truth_path=DEFAULT_V3_GT_PATH, group="G2", blind_map_path=None)

    # Leaderboard scanner MUST NEVER fall back to blind_map_G1.json for G2 blind submissions!
    res_mismatch = tmp_path / "results_mismatch"
    g2_dir = res_mismatch / "v" / "m" / "G2"
    g2_dir.mkdir(parents=True)
    (g2_dir / "submissions.json").write_text(json.dumps({"submissions": list(blind_only_subs.values())}), encoding="utf-8")
    with pytest.raises(ValueError, match="Blind case submission IDs detected"):
        scan_v3_results_and_build_leaderboard(
            res_mismatch,
            ground_truth_path=DEFAULT_V3_GT_PATH,
            blind_map_path=bm_g1,
        )

    # 8. MINOR #2: Malformed / empty rule_id findings MUST increment fp (never silently skipped!)
    m_bad = match_v3_findings(["not_a_dict", {"rule_id": "", "component": "U1"}, {"component": "U2"}], [])
    assert m_bad["fp"] == 3
    assert m_bad["family_fp"]["<malformed>"] == 3
    clean_bad_subs = {
        "X-11": {
            "task_id": "X-11",
            "board_verdict": "PASS",
            "findings": [{"rule_id": "", "component": "U1"}],
            "answers": {},
            "tools_used": ["view"],
        }
    }
    rep_bad = grade_v3_submissions(clean_bad_subs, ground_truth_path=DEFAULT_V3_GT_PATH, group="G2")
    x11_row = next(r for r in rep_bad["per_task"] if r["task_id"] == "X-11")
    assert x11_row["fp"] == 1
    assert x11_row["exact_board_match"] is False

    # 9. MINOR #3: None delta formatting returns "—" instead of "+0.0 pp"
    assert _fmt_delta_pp(None) == "—"
    assert _fmt_delta_pp(0.0) == "**+0.0 pp**"
    assert _fmt_delta_pp(0.25) == "**+25.0 pp**"


def test_v3_post_audit_hardening_param_block_angle_redact_and_clean_layers(tmp_path: Path):
    """Regression tests for v3-Extreme 4-way forensic audit findings:
    1) parse_annotate_spec('none') disables overlays cleanly;
    2) lens_v3.py blocks `check --param` DRC sonar probing in BOTH G1 and G2;
    3) lens_v3.py redacts `tiles[].pcb_angle_deg` from `view --contact-sheet` JSON stdout;
    4) lens_v3.py scrubs Path.home() (even with spaces!) from `v3_proxy_log.jsonl`.
    """
    from eprj3_lens.renderer.presets import parse_annotate_spec

    assert parse_annotate_spec("none") == set()
    assert parse_annotate_spec("off") == set()

    # These proxy checks need one populated board, even on a checkout without
    # OSHWHub exports. Real multi-board isolation is covered separately above.
    public_task = json.loads((BENCH_ROOT / "tasks" / "tasks.json").read_text(encoding="utf-8"))["tasks"][0]
    tasks_file = tmp_path / "proxy_tasks.json"
    tasks_file.write_text(json.dumps({"tasks": [public_task]}), encoding="utf-8")
    sb_root = tmp_path / "sb"
    maps_dir = tmp_path / "maps"
    vault_dir = tmp_path / "vault"
    info = prepare_v3_sandboxes(
        run_id="audit_harden_test",
        tasks_file=tasks_file,
        sandbox_root=sb_root,
        maps_dir=maps_dir,
        vault_dir=vault_dir,
        seed=20261207,
    )
    bmap_g1 = json.loads(Path(info["G1"]["blind_map"]).read_text(encoding="utf-8"))
    bmap_g2 = json.loads(Path(info["G2"]["blind_map"]).read_text(encoding="utf-8"))
    c_g1 = sb_root / "G1" / bmap_g1["real_to_blind"][public_task["task_id"]]
    c_g2 = sb_root / "G2" / bmap_g2["real_to_blind"][public_task["task_id"]]
    reg_g1 = Path(info["G1"]["vault_registry"])
    reg_g2 = Path(info["G2"]["vault_registry"])

    # 1. check --param MUST be blocked in both G1 and G2
    r_param = _run_proxy(
        c_g1,
        ["check", "--param", "gerber.solder_mask_top.min_expansion_mm=0.20"],
        registry_path=reg_g1,
    )
    assert r_param.returncode == 2

    # 2. G2 contact-sheet JSON stdout MUST NOT leak tiles[].pcb_angle_deg
    r_cs = _run_proxy(
        c_g2,
        ["view", "-o", "work/cs.png", "--contact-sheet", "--focus-grid", "U1", "--layers", "GTL,GTS"],
        registry_path=reg_g2,
    )
    assert r_cs.returncode == 0, r_cs.stderr
    cs_json = json.loads(r_cs.stdout)
    assert cs_json.get("tiles"), cs_json
    for tile in cs_json["tiles"]:
        assert "pcb_angle_deg" not in tile, f"Contact sheet leaked pcb_angle_deg: {tile}"

    # 3. Rejected path containing Path.home() MUST be scrubbed inside v3_proxy_log.jsonl
    fake_home_path = str(Path.home() / "secret_dir" / "leak.json")
    r_leak = _run_proxy(c_g1, ["slice", "--bbox", "0,0,10,10", "-o", fake_home_path], registry_path=reg_g1)
    assert r_leak.returncode == 2
    log_txt = Path(info["proxy_log"]).read_text(encoding="utf-8")
    assert str(Path.home()) not in log_txt
    assert Path.home().name not in log_txt
