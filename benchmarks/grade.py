"""100% deterministic grader and Markdown leaderboard generator for eprj3-lens-bench v1.0.

Zero LLM subjective judging. Evaluates unified JSON submissions:
  { "task_id", "board_verdict": "PASS|FAIL", "findings": [...], "answers": {...}, "tools_used": [...] }

Metrics computed (overall + stratified by T1 / T2 / T3-V / T3-N):
  - Defect Recall, Precision, F1
  - Clean-Board FPR (on T3-N tasks where GT is PASS + findings=[])
  - Numeric Relaxed Accuracy (+-2% relative tolerance, +-0.02 abs near 0)
  - Structured Answer Accuracy
  - Verdict Accuracy
  - Evidence Grounding (ablation group tool compliance + required evidence)

Usage:
    python -m benchmarks.grade --submissions path/to/preds_dir_or_json --group G2
    python -m benchmarks.grade --scan-results benchmarks/results --ground-truth benchmarks/answer_key/real_ground_truth.json --blind-map benchmarks/results/blind_maps/v1.json
"""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .prepare_sandbox import GROUPS

BENCH_ROOT = Path(__file__).resolve().parent
DEFAULT_GT_PATH = BENCH_ROOT / "answer_key" / "ground_truth.json"

# Canonical alias map so slightly different rule/code naming from models maps deterministically
_RULE_ALIASES: Dict[str, str] = {
    "via_in_non_epad_pad": "geometry.via_pad_clearance",
    "via_biting_pad": "geometry.via_pad_clearance",
    "via_pad_clearance": "geometry.via_pad_clearance",
    "solder_mask_bottom": "gerber.solder_mask_bottom",
    "gerber_solder_mask_bottom_missing": "gerber.solder_mask_bottom",
    "rule_solder_mask_inheritance": "file.rule_solder_mask_inheritance",
    "ghost_writeback_risk": "file.ghost_writeback",
    "ghost_writeback": "file.ghost_writeback",
    "wrong_layer_paste_on_assembly": "file.wrong_layer_paste",
    "wrong_layer_paste": "file.wrong_layer_paste",
    "gerber_epad_paste_overage": "gerber.paste_coverage",
    "gerber_paste_zero": "gerber.paste_coverage",
    "gerber.paste_missing": "gerber.paste_coverage",
    "gerber_paste_missing": "gerber.paste_coverage",
    "paste_missing": "gerber.paste_coverage",
    "paste_coverage": "gerber.paste_coverage",
    "duplicate_drill_file": "gerber.duplicate_drill",
    "multiple_pth_drill_files": "gerber.duplicate_drill",
    "duplicate_drill": "gerber.duplicate_drill",
    "gnd_fragmented_islands": "geometry.gnd_islands",
    "gnd_islands": "geometry.gnd_islands",
    "silk_gto_defects": "gerber.silk_gto_defects",
    "silk_on_pad": "geometry.silk_on_pad",
    "stiffener_component_clearance": "fpc.stiffener_component_clearance",
    "stiffener_edge_straddle": "fpc.stiffener_component_clearance",
    "stiffener_via_clearance": "fpc.stiffener_via_clearance",
    "min_track_width": "mfg.min_track_width",
    "bom_cpl_consistency": "fab.bom_cpl_consistency",
    "cpl_centroid_drift": "fab.bom_cpl_consistency",
    "visual_polarity_cpl_mismatch": "visual.polarity_cpl_mismatch",
    "visual_silk_pin1_mismatch": "visual.silk_pin1_mismatch",
    "silk_pin1_mismatch": "visual.silk_pin1_mismatch",
    "visual_silk_polarity_mismatch": "visual.silk_pin1_mismatch",
    "visual_silk_attribution_ambiguity": "visual.silk_attribution_ambiguity",
    "visual_incomplete_revision_fix": "visual.incomplete_revision_fix",
    "ir_drop_thermal": "physics.ir_drop_thermal",
    "return_path_split": "physics.return_path_split",
    "decoupling_loop": "physics.decoupling_loop",
}

_TOOL_CANONICAL: Dict[str, str] = {
    "summary": "inspect_board_summary",
    "inspect_board_summary": "inspect_board_summary",
    "slice": "slice_region",
    "slice_region": "slice_region",
    "view": "render_view",
    "render_view": "render_view",
    "check": "run_checks",
    "verify": "run_checks",
    "run_checks": "run_checks",
    "workbench": "generate_workbench",
    "generate_workbench": "generate_workbench",
    "physics": "analyze_physics",
    "analyze_physics": "analyze_physics",
}


def _norm_rule(val: Any) -> str:
    s = str(val or "").strip().lower().replace("-", "_")
    return _RULE_ALIASES.get(s, s)


def _norm_comp(val: Any) -> str:
    return str(val or "").strip().upper()


def _norm_tool(val: Any) -> str:
    s = str(val or "").strip().lower()
    if s in _TOOL_CANONICAL:
        return _TOOL_CANONICAL[s]
    # Handle CLI strings like "eprj3-lens view ..." or "physics ir-drop"
    for tok in s.replace("eprj3-lens", "").split():
        if tok in _TOOL_CANONICAL:
            return _TOOL_CANONICAL[tok]
    return s


def _numeric_match(pred: Any, expected: float, rel_tol: float = 0.02, abs_tol_zero: float = 0.02) -> bool:
    if isinstance(pred, bool) or pred is None:
        return False
    try:
        pv = float(pred)
    except (TypeError, ValueError, OverflowError):
        return False
    if not math.isfinite(pv):
        return False
    ev = float(expected)
    if abs(ev) < 1e-9:
        return abs(pv - ev) <= abs_tol_zero
    return abs(pv - ev) <= max(abs(ev) * rel_tol, 1e-6)


def _answer_match(pred: Any, expected: Any, is_numeric: bool, rel_tol: float = 0.02) -> bool:
    if is_numeric:
        return _numeric_match(pred, float(expected), rel_tol=rel_tol)
    if isinstance(expected, bool):
        if isinstance(pred, bool):
            return pred is expected
        if isinstance(pred, str):
            low = pred.strip().lower()
            if low == "true":
                return expected is True
            if low == "false":
                return expected is False
        return False
    if isinstance(expected, int):
        if isinstance(pred, bool) or pred is None:
            return False
        try:
            pv = float(pred)
            if not math.isfinite(pv):
                return False
            return int(round(pv)) == expected and abs(pv - expected) < 1e-6
        except (TypeError, ValueError, OverflowError):
            return False
    if isinstance(expected, list):
        if not isinstance(pred, list):
            return False
        p_norm = sorted(str(x).strip().upper() for x in pred)
        e_norm = sorted(str(x).strip().upper() for x in expected)
        return p_norm == e_norm
    if isinstance(expected, str):
        return str(pred or "").strip().upper() == expected.strip().upper()
    return pred == expected


def _extract_finding_component(f: Dict[str, Any]) -> str:
    """Extract canonical single-component target from a finding (supports raw eprj3-lens check metrics.component)."""
    raw = (
        f.get("component")
        or f.get("designator")
        or f.get("net")
        or f.get("target")
        or (f.get("metrics") or {}).get("component")
        or ""
    )
    return _norm_comp(raw)


def _component_matches(pred_comp: str, gt_comp: str) -> bool:
    """Strict component match: exact equality or pad-pin prefix (`U3.1` -> `U3`).

    Rejects bare substring matching (`R10` != `R1`, `U30` != `U3`) and multi-target stuffing (`U1, U2, U3`).
    """
    if gt_comp == "":
        return True
    if not pred_comp:
        return False
    # Reject stuffed multi-component strings like "R1, R2, R3" or "U3 U5"
    tokens = [tok for tok in re.split(r"[\s,;/]+", pred_comp.strip()) if tok]
    if len(tokens) != 1:
        return False
    tok = tokens[0]
    return tok == gt_comp or tok.startswith(gt_comp + ".")


def _match_findings(
    pred_findings: Sequence[Dict[str, Any]],
    gt_findings: Sequence[Dict[str, Any]],
) -> Tuple[int, int, int]:
    """One-to-one greedy matching on (canonical rule_id, strict component). Returns (tp, fp, fn)."""
    # Deduplicate identical submitted (rule_id, component) pairs so repeated rule messages don't double-count
    seen_pred: List[Tuple[str, str]] = []
    for f in pred_findings:
        if not isinstance(f, dict):
            continue
        rid = _norm_rule(f.get("rule_id") or f.get("code") or "")
        comp = _extract_finding_component(f)
        if not rid:
            continue
        pair = (rid, comp)
        if pair not in seen_pred:
            seen_pred.append(pair)

    gt_pairs: List[Tuple[str, str]] = [
        (_norm_rule(g.get("rule_id", "")), _norm_comp(g.get("component", "")))
        for g in gt_findings
    ]

    matched_pred: set[int] = set()
    matched_gt: set[int] = set()

    for gi, (gr, gc) in enumerate(gt_pairs):
        for pi, (pr, pc) in enumerate(seen_pred):
            if pi in matched_pred:
                continue
            if pr == gr and _component_matches(pc, gc):
                matched_gt.add(gi)
                matched_pred.add(pi)
                break

    tp = len(matched_gt)
    fp = len(seen_pred) - len(matched_pred)
    fn = len(gt_pairs) - len(matched_gt)
    return tp, fp, fn


def grade_single_task(
    submission: Optional[Dict[str, Any]],
    gt: Dict[str, Any],
    group: str = "G2",
) -> Dict[str, Any]:
    """Deterministically score one task submission against ground truth."""
    tid = gt["task_id"]
    tier = gt["tier"]
    gt_verdict = str(gt["board_verdict"]).upper()
    gt_findings = gt.get("findings", [])
    gt_answers = gt.get("answers", {})
    numeric_fields = set(gt.get("numeric_fields", []))
    rel_tol = float(gt.get("numeric_rel_tol", 0.02))

    if not isinstance(submission, dict):
        return {
            "task_id": tid,
            "tier": tier,
            "visual_subtype": gt.get("visual_subtype"),
            "submitted": False,
            "verdict_correct": False,
            "exact_board_match": False,
            "tp": 0,
            "fp": 0,
            "fn": len(gt_findings),
            "clean_false_positive": None,
            "answers_correct": 0,
            "answers_total": len(gt_answers),
            "numeric_correct": 0,
            "numeric_total": len(numeric_fields),
            "evidence_grounded": False,
            "schema_valid": False,
        }

    schema_valid = all(k in submission for k in ("task_id", "board_verdict", "findings", "answers", "tools_used"))
    pred_verdict = str(submission.get("board_verdict", "")).strip().upper()
    verdict_correct = pred_verdict == gt_verdict

    pred_findings = submission.get("findings") if isinstance(submission.get("findings"), list) else []
    tp, fp, fn = _match_findings(pred_findings, gt_findings)

    # Clean-Board False Positive: on T3-N (GT PASS & findings==[]), ANY FAIL verdict or ANY reported finding is a FP
    is_clean = tier == "T3-N" or (gt_verdict == "PASS" and len(gt_findings) == 0)
    clean_fp = bool(is_clean and (pred_verdict != "PASS" or len(pred_findings) > 0))
    # Strict Exact-Board Match: verdict correct AND every GT finding matched AND zero false positives
    exact_board_match = bool(
        verdict_correct
        and tp == len(gt_findings)
        and fp == 0
        and (not is_clean or len(pred_findings) == 0)
    )

    pred_answers = submission.get("answers") if isinstance(submission.get("answers"), dict) else {}
    ans_ok = 0
    num_ok = 0
    for k, exp_v in gt_answers.items():
        is_num = k in numeric_fields
        ok = k in pred_answers and _answer_match(pred_answers[k], exp_v, is_numeric=is_num, rel_tol=rel_tol)
        if ok:
            ans_ok += 1
            if is_num:
                num_ok += 1

    # Evidence Grounding (ablation compliance + required tools)
    raw_tools = submission.get("tools_used") if isinstance(submission.get("tools_used"), list) else []
    used_canon = {_norm_tool(t) for t in raw_tools if t}
    g_upper = group.upper()
    forbidden = set(GROUPS.get(g_upper, {}).get("forbidden_mcp_tools", []))
    used_forbidden = bool(used_canon & forbidden)

    if g_upper == "G0":
        evidence_grounded = not used_forbidden
    elif g_upper == "G1":
        req = set(gt.get("required_tools_g1", []))
        evidence_grounded = (not used_forbidden) and req.issubset(used_canon)
    else:
        req = set(gt.get("required_tools_g2", []))
        evidence_grounded = (not used_forbidden) and req.issubset(used_canon)

    return {
        "task_id": tid,
        "tier": tier,
        "visual_subtype": gt.get("visual_subtype"),
        "submitted": True,
        "schema_valid": schema_valid,
        "verdict_correct": verdict_correct,
        "exact_board_match": exact_board_match,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "clean_false_positive": clean_fp,
        "answers_correct": ans_ok,
        "answers_total": len(gt_answers),
        "numeric_correct": num_ok,
        "numeric_total": len(numeric_fields),
        "evidence_grounded": evidence_grounded,
        "used_forbidden_tools": sorted(used_canon & forbidden),
    }


def _aggregate_metrics(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {}
    submitted_count = sum(1 for r in rows if r["submitted"])
    completion_rate = submitted_count / n

    tp = sum(r["tp"] for r in rows)
    fp = sum(r["fp"] for r in rows)
    fn = sum(r["fn"] for r in rows)

    if (tp + fn) == 0:
        # Pure negative stratum (e.g. T3-N has zero positive ground-truth defects):
        # evaluate via clean_board_fpr & verdict_accuracy rather than vacuous F1=1.0
        recall: Optional[float] = None
        precision: Optional[float] = 0.0 if fp > 0 else None
        f1: Optional[float] = None
    else:
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn)
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    verdict_acc = sum(1 for r in rows if r["verdict_correct"]) / n
    exact_match_rate = sum(1 for r in rows if r.get("exact_board_match")) / n
    ans_ok = sum(r["answers_correct"] for r in rows)
    ans_tot = sum(r["answers_total"] for r in rows)
    answer_acc = ans_ok / ans_tot if ans_tot > 0 else 1.0

    num_ok = sum(r["numeric_correct"] for r in rows)
    num_tot = sum(r["numeric_total"] for r in rows)
    numeric_acc = num_ok / num_tot if num_tot > 0 else None

    clean_rows = [r for r in rows if r["tier"] == "T3-N"]
    submitted_clean = [r for r in clean_rows if r["submitted"]]
    # Unsubmitted T3-N tasks MUST NOT be rewarded with 0.0 FPR!
    clean_fpr = (
        sum(1 for r in submitted_clean if r["clean_false_positive"] is True) / len(submitted_clean)
        if submitted_clean
        else None
    )

    evidence_rate = sum(1 for r in rows if r["evidence_grounded"]) / n

    return {
        "task_count": n,
        "submitted_count": submitted_count,
        "completion_rate": round(completion_rate, 4),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "defect_recall": round(recall, 4) if recall is not None else None,
        "defect_precision": round(precision, 4) if precision is not None else None,
        "defect_f1": round(f1, 4) if f1 is not None else None,
        "verdict_accuracy": round(verdict_acc, 4),
        "exact_board_match_rate": round(exact_match_rate, 4),
        "answer_accuracy": round(answer_acc, 4),
        "numeric_relaxed_accuracy": round(numeric_acc, 4) if numeric_acc is not None else None,
        "clean_board_fpr": round(clean_fpr, 4) if clean_fpr is not None else None,
        "clean_submitted_count": len(submitted_clean),
        "evidence_grounding": round(evidence_rate, 4),
    }


def load_submissions(path: Path) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """Load submissions from a JSON file (list or {submissions: ...}) or directory of <task_id>.json files."""
    meta: Dict[str, Any] = {}
    subs: Dict[str, Dict[str, Any]] = {}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("task_id"):
                    subs[str(item["task_id"])] = item
        elif isinstance(data, dict):
            meta = data.get("metadata", {}) if isinstance(data.get("metadata"), dict) else {}
            raw_list = data.get("submissions")
            if isinstance(raw_list, list):
                for item in raw_list:
                    if isinstance(item, dict) and item.get("task_id"):
                        subs[str(item["task_id"])] = item
            elif isinstance(raw_list, dict):
                for k, v in raw_list.items():
                    if isinstance(v, dict):
                        subs[str(k)] = v
            elif "task_id" in data:
                subs[str(data["task_id"])] = data
    elif path.is_dir():
        meta_file = path / "run_metadata.json"
        if meta_file.exists():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        subs_json = path / "submissions.json"
        if subs_json.exists():
            return load_submissions(subs_json)
        for jf in sorted(path.glob("*.json")):
            if jf.name in ("run_metadata.json", "grade_report.json"):
                continue
            item = json.loads(jf.read_text(encoding="utf-8"))
            if isinstance(item, dict) and item.get("task_id"):
                subs[str(item["task_id"])] = item
    else:
        raise FileNotFoundError(f"Submission path not found: {path}")
    return subs, meta


def remap_blind_submissions(
    submissions: Dict[str, Dict[str, Any]],
    blind_map_path: Optional[Path],
) -> Dict[str, Dict[str, Any]]:
    """Translate blind `CASE-01`..`CASE-NN` submission keys back to real task IDs via external blind_id_map.json."""
    if blind_map_path is None:
        return submissions
    mp = json.loads(Path(blind_map_path).read_text(encoding="utf-8"))
    b2r: Dict[str, str] = mp.get("blind_to_real", mp) if isinstance(mp, dict) else {}
    remapped: Dict[str, Dict[str, Any]] = {}
    for k, sub in submissions.items():
        real_id = b2r.get(k, k)
        remapped[real_id] = sub
    return remapped


def grade_submissions(
    submissions: Dict[str, Dict[str, Any]],
    ground_truth_path: Path = DEFAULT_GT_PATH,
    group: str = "G2",
    metadata: Optional[Dict[str, Any]] = None,
    blind_map_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Grade a full or partial dictionary of task_id -> submission (supporting blind CASE-XX IDs)."""
    submissions = remap_blind_submissions(submissions, blind_map_path)
    gt_payload = json.loads(ground_truth_path.read_text(encoding="utf-8"))
    gt_map: Dict[str, Dict[str, Any]] = gt_payload["ground_truth"]
    if submissions and submissions.keys().isdisjoint(gt_map):
        raise ValueError("No submission IDs match this suite. Check --ground-truth and --blind-map.")

    per_task: List[Dict[str, Any]] = []
    for tid, gt in gt_map.items():
        per_task.append(grade_single_task(submissions.get(tid), gt, group=group))

    by_tier: Dict[str, Any] = {}
    for tier in ("T1", "T2", "T3-V", "T3-N"):
        t_rows = [r for r in per_task if r["tier"] == tier]
        by_tier[tier] = _aggregate_metrics(t_rows)

    pure_rows = [r for r in per_task if r["tier"] == "T3-V" and r.get("visual_subtype") == "visual_pure"]
    triage_rows = [r for r in per_task if r["tier"] == "T3-V" and r.get("visual_subtype") == "visual_triage"]
    if pure_rows:
        by_tier["T3-V (Pure)"] = _aggregate_metrics(pure_rows)
    if triage_rows:
        by_tier["T3-V (Triage)"] = _aggregate_metrics(triage_rows)

    return {
        "benchmark": gt_payload.get("benchmark", "eprj3-lens-bench"),
        "version": gt_payload.get("version", "1.0"),
        "group": group.upper(),
        "metadata": metadata or {},
        "overall": _aggregate_metrics(per_task),
        "by_tier": by_tier,
        "per_task": per_task,
    }


def _fmt_pct(v: Optional[float]) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


def _resolve_group_blind_map(
    blind_map_path: Optional[Path],
    results_root: Path,
    group: str,
    meta: Dict[str, Any],
) -> Optional[Path]:
    """Resolve the exact blind map for a given ablation group (prevents G1/G2 map mixups)."""
    grp = group.upper()
    meta_file = str(meta.get("blind_map_file") or "").strip()
    candidates: List[Path] = []
    if blind_map_path is not None:
        if blind_map_path.is_dir():
            if meta_file:
                candidates.append(blind_map_path / meta_file)
            candidates.append(blind_map_path / f"blind_map_{grp}.json")
        else:
            # If user passed blind_map_G2.json while scanning G1, prefer sibling blind_map_G1.json if present
            if re.match(r"^blind_map_G[012]\.json$", blind_map_path.name, re.IGNORECASE):
                if meta_file:
                    candidates.append(blind_map_path.parent / meta_file)
                candidates.append(blind_map_path.parent / f"blind_map_{grp}.json")
            candidates.append(blind_map_path)
    else:
        default_dir = results_root / "blind_maps"
        if default_dir.is_dir():
            if meta_file:
                candidates.append(default_dir / meta_file)
            candidates.append(default_dir / f"blind_map_{grp}.json")
    for cand in candidates:
        if cand.is_file():
            return cand
    return blind_map_path if (blind_map_path and blind_map_path.is_file()) else None


def scan_results_and_build_leaderboard(
    results_root: Path,
    ground_truth_path: Path = DEFAULT_GT_PATH,
    leaderboard_md_path: Optional[Path] = None,
    blind_map_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Scan benchmarks/results/<vendor>/<model>/<group>/ and generate a Markdown leaderboard."""
    gt_payload = json.loads(ground_truth_path.read_text(encoding="utf-8"))
    bench_name = gt_payload.get("benchmark", "eprj3-lens-bench")
    bench_ver = gt_payload.get("version", "1.0")
    entries: List[Dict[str, Any]] = []
    if results_root.exists():
        for vendor_dir in sorted(p for p in results_root.iterdir() if p.is_dir()):
            if vendor_dir.name == "blind_maps":
                continue
            for model_dir in sorted(p for p in vendor_dir.iterdir() if p.is_dir()):
                for group_dir in sorted(p for p in model_dir.iterdir() if p.is_dir()):
                    group = group_dir.name.upper()
                    if group not in GROUPS:
                        continue
                    subs, meta = load_submissions(group_dir)
                    if not subs:
                        continue
                    resolved_bm = _resolve_group_blind_map(blind_map_path, results_root, group, meta)
                    report = grade_submissions(
                        subs,
                        ground_truth_path=ground_truth_path,
                        group=group,
                        metadata=meta,
                        blind_map_path=resolved_bm,
                    )
                    (group_dir / "grade_report.json").write_text(
                        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                    )
                    entries.append(
                        {
                            "vendor": vendor_dir.name,
                            "model": model_dir.name,
                            "group": group,
                            "runner": meta.get("runner", "agent_host"),
                            "overall": report["overall"],
                            "by_tier": report["by_tier"],
                            "tokens": meta.get("tokens", {}),
                            "elapsed_s": meta.get("elapsed_s"),
                        }
                    )

    entries.sort(
        key=lambda e: (
            e["overall"].get("defect_f1") or 0.0,
            e["overall"].get("verdict_accuracy") or 0.0,
            -(e["overall"].get("clean_board_fpr") if e["overall"].get("clean_board_fpr") is not None else 1.0),
        ),
        reverse=True,
    )

    # Compute G2 - G1 vision net gain per (vendor, model)
    by_model: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}
    for e in entries:
        by_model.setdefault((e["vendor"], e["model"]), {})[e["group"]] = e

    has_pure = any("T3-V (Pure)" in e["by_tier"] for e in entries)
    heading = f"# `{bench_name} v{bench_ver}` Leaderboard"
    if has_pure:
        md_lines = [
            heading,
            "",
            "| Vendor | Model | Group | Runner | Defect F1 | Recall | Precision | Clean FPR (T3-N) | T3-V Pure | T3-V All | Numeric (±2%) | Verdict Acc | Grounding |",
            "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    else:
        md_lines = [
            heading,
            "",
            "| Vendor | Model | Group | Runner | Defect F1 | Recall | Precision | Clean FPR (T3-N) | T3-V Verdict | Numeric (±2%) | Verdict Acc | Grounding |",
            "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    for e in entries:
        ov = e["overall"]
        t3v = e["by_tier"].get("T3-V", {})
        t3v_pure = e["by_tier"].get("T3-V (Pure)", {})
        if has_pure:
            md_lines.append(
                f"| {e['vendor']} | `{e['model']}` | `{e['group']}` | {e['runner']} "
                f"| {_fmt_pct(ov.get('defect_f1'))} | {_fmt_pct(ov.get('defect_recall'))} | {_fmt_pct(ov.get('defect_precision'))} "
                f"| {_fmt_pct(ov.get('clean_board_fpr'))} | {_fmt_pct(t3v_pure.get('exact_board_match_rate'))} | {_fmt_pct(t3v.get('verdict_accuracy'))} "
                f"| {_fmt_pct(ov.get('numeric_relaxed_accuracy'))} | {_fmt_pct(ov.get('verdict_accuracy'))} "
                f"| {_fmt_pct(ov.get('evidence_grounding'))} |"
            )
        else:
            md_lines.append(
                f"| {e['vendor']} | `{e['model']}` | `{e['group']}` | {e['runner']} "
                f"| {_fmt_pct(ov.get('defect_f1'))} | {_fmt_pct(ov.get('defect_recall'))} | {_fmt_pct(ov.get('defect_precision'))} "
                f"| {_fmt_pct(ov.get('clean_board_fpr'))} | {_fmt_pct(t3v.get('verdict_accuracy'))} "
                f"| {_fmt_pct(ov.get('numeric_relaxed_accuracy'))} | {_fmt_pct(ov.get('verdict_accuracy'))} "
                f"| {_fmt_pct(ov.get('evidence_grounding'))} |"
            )

    # Vision Net Gain (G2 - G1) section
    gains: List[str] = []
    for (vendor, model), gmap in sorted(by_model.items()):
        if "G1" in gmap and "G2" in gmap:
            g1_f1 = gmap["G1"]["overall"].get("defect_f1") or 0.0
            g2_f1 = gmap["G2"]["overall"].get("defect_f1") or 0.0
            g1_t3v = gmap["G1"]["by_tier"].get("T3-V", {}).get("verdict_accuracy") or 0.0
            g2_t3v = gmap["G2"]["by_tier"].get("T3-V", {}).get("verdict_accuracy") or 0.0
            gains.append(
                f"| {vendor} | `{model}` | {_fmt_pct(g1_f1)} | {_fmt_pct(g2_f1)} | **{(g2_f1 - g1_f1) * 100:+.1f} pp** "
                f"| {_fmt_pct(g1_t3v)} | {_fmt_pct(g2_t3v)} | **{(g2_t3v - g1_t3v) * 100:+.1f} pp** |"
            )

    if gains:
        md_lines.extend(
            [
                "",
                "## Vision Net Gain (`G2 - G1`)",
                "",
                "| Vendor | Model | G1 F1 | G2 F1 | Δ F1 | G1 T3-V | G2 T3-V | Δ T3-V |",
                "|---|---|---:|---:|---:|---:|---:|---:|",
                *gains,
            ]
        )

    md_text = "\n".join(md_lines) + "\n"
    if leaderboard_md_path is not None:
        leaderboard_md_path.parent.mkdir(parents=True, exist_ok=True)
        leaderboard_md_path.write_text(md_text, encoding="utf-8")

    return {"entry_count": len(entries), "entries": entries, "markdown": md_text}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic grader & leaderboard generator for eprj3-lens-bench v1.0.")
    parser.add_argument("--submissions", type=Path, default=None, help="Path to a submission JSON file or directory.")
    parser.add_argument("--group", choices=["G0", "G1", "G2"], default="G2", help="Ablation group for single-run grading.")
    parser.add_argument("--ground-truth", type=Path, default=DEFAULT_GT_PATH, help="Path to ground_truth.json (or real_ground_truth.json).")
    parser.add_argument("--blind-map", type=Path, default=None, help="Optional blind_id_map.json to restore CASE-XX IDs to real task IDs.")
    parser.add_argument("--out", type=Path, default=None, help="Optional output path for JSON grade report.")
    parser.add_argument("--scan-results", type=Path, default=None, help="Root results directory (<vendor>/<model>/<group>/).")
    parser.add_argument("--leaderboard", type=Path, default=None, help="Output Markdown leaderboard file path.")
    args = parser.parse_args(argv)

    if args.scan_results:
        lb = scan_results_and_build_leaderboard(
            args.scan_results,
            ground_truth_path=args.ground_truth,
            leaderboard_md_path=args.leaderboard,
            blind_map_path=args.blind_map,
        )
        print(lb["markdown"])
        return 0

    if not args.submissions:
        parser.error("Provide either --submissions or --scan-results.")

    subs, meta = load_submissions(args.submissions)
    report = grade_submissions(
        subs,
        ground_truth_path=args.ground_truth,
        group=args.group,
        metadata=meta,
        blind_map_path=args.blind_map,
    )
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
