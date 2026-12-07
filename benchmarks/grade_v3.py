"""100% Deterministic Grader & Pure-Vision Net Gain Reporter for `eprj3-lens-bench v3-Extreme`.

Keeps `benchmarks/grade.py` untouched for frozen v1 & v2-Hard results while providing:
  - Canonical defect-class normalization across all 7 v3-Extreme taxonomy classes
  - Strict single-component / net matching with optional `accepted_targets` bus-group support
    (rejects substring collisions like R10 vs R1 and stuffed multi-target strings like "U1, U2")
  - Exact-Board Match Rate, Defect F1 / Recall / Precision, Verdict Accuracy, Clean FPR (N=4)
  - Per-Defect-Family breakdown across all 7 classes + Pure-Vision vs 4L Physics vs Gerber-Paste strata
  - Pure-Vision Net Gain (`G2 - G1`) comparison & Markdown leaderboard generator

Usage:
    python -m benchmarks.grade_v3 --submissions path/to/subs --group G2 --blind-map path/to/blind_map_G2.json
    python -m benchmarks.grade_v3 --scan-results benchmarks/results_v3 --leaderboard benchmarks/results_v3/leaderboard.md
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .grade import _fmt_pct, load_submissions, remap_blind_submissions

_BLIND_XCASE_RE = re.compile(r"^XCASE-\d+$", re.IGNORECASE)

BENCH_ROOT = Path(__file__).resolve().parent
DEFAULT_V3_GT_PATH = BENCH_ROOT / "answer_key" / "v3_extreme_ground_truth.json"

V3_CANONICAL_CLASSES: Tuple[str, ...] = (
    "visual.silk_pin1_mismatch",
    "visual.silk_attribution_ambiguity",
    "visual.polarity_cpl_mismatch",
    "gerber.solder_mask_bridge",
    "gerber.paste_coverage",
    "physics.return_path_split",
    "physics.ir_drop_thermal",
)

# Classes where G1 has ZERO deterministic DRC signal (pure visual / Gerber-only inspection)
V3_PURE_VISION_CLASSES: Set[str] = {
    "visual.silk_pin1_mismatch",
    "visual.silk_attribution_ambiguity",
    "gerber.solder_mask_bridge",
}

_V3_RULE_ALIASES: Dict[str, str] = {
    # Pin-1 silkscreen mismatch
    "visual.silk_pin1_mismatch": "visual.silk_pin1_mismatch",
    "visual_silk_pin1_mismatch": "visual.silk_pin1_mismatch",
    "silk_pin1_mismatch": "visual.silk_pin1_mismatch",
    "gerber.silk_pin1_mismatch": "visual.silk_pin1_mismatch",
    "visual.silk_polarity_mismatch": "visual.silk_pin1_mismatch",
    "visual_silk_polarity_mismatch": "visual.silk_pin1_mismatch",
    # Silkscreen attribution ambiguity
    "visual.silk_attribution_ambiguity": "visual.silk_attribution_ambiguity",
    "visual_silk_attribution_ambiguity": "visual.silk_attribution_ambiguity",
    "silk_attribution_ambiguity": "visual.silk_attribution_ambiguity",
    "gerber.silk_attribution_ambiguity": "visual.silk_attribution_ambiguity",
    # Polarity CPL mismatch
    "visual.polarity_cpl_mismatch": "visual.polarity_cpl_mismatch",
    "visual_polarity_cpl_mismatch": "visual.polarity_cpl_mismatch",
    "polarity_cpl_mismatch": "visual.polarity_cpl_mismatch",
    "cpl_rotation_mismatch": "visual.polarity_cpl_mismatch",
    "cpl_polarity_mismatch": "visual.polarity_cpl_mismatch",
    # Gerber solder mask bridge / web loss
    "gerber.solder_mask_bridge": "gerber.solder_mask_bridge",
    "gerber_solder_mask_bridge": "gerber.solder_mask_bridge",
    "solder_mask_bridge": "gerber.solder_mask_bridge",
    "solder_mask_web_loss": "gerber.solder_mask_bridge",
    "gerber.solder_mask_web_loss": "gerber.solder_mask_bridge",
    "visual.solder_mask_bridge": "gerber.solder_mask_bridge",
    "gerber.solder_mask_merge": "gerber.solder_mask_bridge",
    # Gerber paste coverage
    "gerber.paste_coverage": "gerber.paste_coverage",
    "gerber_paste_coverage": "gerber.paste_coverage",
    "gerber.paste_missing": "gerber.paste_coverage",
    "gerber_paste_missing": "gerber.paste_coverage",
    "gerber_paste_zero": "gerber.paste_coverage",
    "paste_coverage": "gerber.paste_coverage",
    "paste_missing": "gerber.paste_coverage",
    # 4L return-path split
    "physics.return_path_split": "physics.return_path_split",
    "physics_return_path_split": "physics.return_path_split",
    "return_path_split": "physics.return_path_split",
    "return_path_discontinuity": "physics.return_path_split",
    "physics.return_path": "physics.return_path_split",
    # 4L IR-drop / thermal bottleneck
    "physics.ir_drop_thermal": "physics.ir_drop_thermal",
    "physics_ir_drop_thermal": "physics.ir_drop_thermal",
    "ir_drop_thermal": "physics.ir_drop_thermal",
    "physics.ir_drop": "physics.ir_drop_thermal",
    "ir_drop_bottleneck": "physics.ir_drop_thermal",
}


def normalize_v3_rule(raw: Any) -> str:
    s = str(raw or "").strip().lower().replace("-", "_")
    return _V3_RULE_ALIASES.get(s, s)


def _norm_target(raw: Any) -> str:
    return str(raw or "").strip().upper()


def _extract_target(finding: Dict[str, Any]) -> str:
    raw = (
        finding.get("component")
        or finding.get("net")
        or finding.get("designator")
        or finding.get("target")
        or (finding.get("metrics") or {}).get("component")
        or (finding.get("metrics") or {}).get("net")
        or ""
    )
    return _norm_target(raw)


def _target_matches(pred_target: str, gt_item: Dict[str, Any]) -> bool:
    """Strict single-target match supporting exact equality, pad-pin prefix (`U3.1`->`U3`),
    and optional GT `accepted_targets` list (e.g. USB3 diff-pair bus crossing a single L15 split).
    Rejects substring collisions (`R10` != `R1`) and multi-target stuffing (`U1, U2`).
    """
    gt_main = _norm_target(gt_item.get("component", ""))
    accepted = [_norm_target(t) for t in (gt_item.get("accepted_targets") or []) if str(t).strip()]
    if gt_main and gt_main not in accepted:
        accepted.insert(0, gt_main)
    if not accepted:
        return True
    if not pred_target:
        return False
    tokens = [tok for tok in re.split(r"[\s,;/]+", pred_target.strip()) if tok]
    if len(tokens) != 1:
        return False
    tok = tokens[0]
    for acc in accepted:
        if tok == acc or tok.startswith(acc + "."):
            return True
    return False


def match_v3_findings(
    pred_findings: Sequence[Any],
    gt_findings: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """One-to-one greedy matching returning overall TP/FP/FN AND per-family TP/FP/FN.

    Malformed (non-dict) or empty-`rule_id` prediction entries are penalized as false positives
    (`fp += 1`) rather than silently skipped.
    """
    seen_pred: List[Tuple[str, str]] = []
    malformed_fp = 0
    for f in pred_findings:
        if not isinstance(f, dict):
            malformed_fp += 1
            continue
        rid = normalize_v3_rule(f.get("rule_id") or f.get("code") or "")
        tgt = _extract_target(f)
        if not rid:
            malformed_fp += 1
            continue
        pair = (rid, tgt)
        if pair not in seen_pred:
            seen_pred.append(pair)

    gt_norm = [
        (normalize_v3_rule(g.get("rule_id", "")), g)
        for g in gt_findings
    ]

    matched_pred: Set[int] = set()
    matched_gt: Set[int] = set()
    fam_tp: Dict[str, int] = defaultdict(int)
    fam_fp: Dict[str, int] = defaultdict(int)
    fam_fn: Dict[str, int] = defaultdict(int)

    for gi, (gr, g_obj) in enumerate(gt_norm):
        for pi, (pr, pt) in enumerate(seen_pred):
            if pi in matched_pred:
                continue
            if pr == gr and _target_matches(pt, g_obj):
                matched_gt.add(gi)
                matched_pred.add(pi)
                fam_tp[gr] += 1
                break
        if gi not in matched_gt:
            fam_fn[gr] += 1

    for pi, (pr, _) in enumerate(seen_pred):
        if pi not in matched_pred:
            fam_fp[pr] += 1

    if malformed_fp:
        fam_fp["<malformed>"] += malformed_fp

    tp = len(matched_gt)
    fp = (len(seen_pred) - len(matched_pred)) + malformed_fp
    fn = len(gt_norm) - len(matched_gt)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "family_tp": dict(fam_tp),
        "family_fp": dict(fam_fp),
        "family_fn": dict(fam_fn),
    }


def _norm_v3_tool(val: Any) -> str:
    s = str(val or "").strip().lower()
    if "render_view" in s or re.search(r"\bview\b", s):
        return "view"
    if "run_checks" in s or re.search(r"\b(check|verify)\b", s):
        return "check"
    if "slice_region" in s or re.search(r"\bslice\b", s):
        return "slice"
    if "analyze_physics" in s or re.search(r"\bphysics\b", s):
        return "physics"
    if re.search(r"\bcpl\b", s):
        return "cpl"
    if "inspect_board_summary" in s or re.search(r"\bsummary\b", s):
        return "summary"
    return s


def grade_v3_single_task(
    submission: Optional[Dict[str, Any]],
    gt: Dict[str, Any],
    group: str = "G2",
) -> Dict[str, Any]:
    tid = gt["task_id"]
    tier = gt["tier"]
    cat = gt.get("category", "")
    gt_verdict = str(gt["board_verdict"]).upper()
    gt_findings = gt.get("findings", [])
    is_clean = tier == "T3-N" or (gt_verdict == "PASS" and len(gt_findings) == 0)

    if not isinstance(submission, dict):
        fam_fn: Dict[str, int] = defaultdict(int)
        for g in gt_findings:
            fam_fn[normalize_v3_rule(g.get("rule_id", ""))] += 1
        return {
            "task_id": tid,
            "tier": tier,
            "category": cat,
            "submitted": False,
            "schema_valid": False,
            "verdict_correct": False,
            "exact_board_match": False,
            "tp": 0,
            "fp": 0,
            "fn": len(gt_findings),
            "family_tp": {},
            "family_fp": {},
            "family_fn": dict(fam_fn),
            "clean_false_positive": None,
            "used_forbidden_tools": [],
            "evidence_grounded": False,
        }

    schema_valid = all(k in submission for k in ("task_id", "board_verdict", "findings", "answers", "tools_used"))
    pred_verdict = str(submission.get("board_verdict", "")).strip().upper()
    verdict_correct = pred_verdict == gt_verdict
    pred_findings = submission.get("findings") if isinstance(submission.get("findings"), list) else []

    m = match_v3_findings(pred_findings, gt_findings)
    tp, fp, fn = m["tp"], m["fp"], m["fn"]
    clean_fp = bool(is_clean and (pred_verdict != "PASS" or len(pred_findings) > 0))
    exact_board_match = bool(
        verdict_correct and tp == len(gt_findings) and fp == 0 and (not is_clean or len(pred_findings) == 0)
    )

    raw_tools = submission.get("tools_used") if isinstance(submission.get("tools_used"), list) else []
    used = {_norm_v3_tool(t) for t in raw_tools if t}
    g_u = group.upper()
    forbidden = {"view"} if g_u == "G1" else set()
    used_forbidden = sorted(used & forbidden)
    req = set(gt.get("required_tools_g1" if g_u == "G1" else "required_tools_g2", []))
    evidence_grounded = (not used_forbidden) and req.issubset(used)

    return {
        "task_id": tid,
        "tier": tier,
        "category": cat,
        "submitted": True,
        "schema_valid": schema_valid,
        "verdict_correct": verdict_correct,
        "exact_board_match": exact_board_match,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "family_tp": m["family_tp"],
        "family_fp": m["family_fp"],
        "family_fn": m["family_fn"],
        "clean_false_positive": clean_fp,
        "used_forbidden_tools": used_forbidden,
        "evidence_grounded": evidence_grounded,
    }


def _calc_prf(tp: int, fp: int, fn: int) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    if (tp + fn) == 0:
        return None, (0.0 if fp > 0 else None), None
    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn)
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return round(rec, 4), round(prec, 4), round(f1, 4)


def _aggregate_v3_rows(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {}
    submitted = sum(1 for r in rows if r["submitted"])
    tp = sum(r["tp"] for r in rows)
    fp = sum(r["fp"] for r in rows)
    fn = sum(r["fn"] for r in rows)
    rec, prec, f1 = _calc_prf(tp, fp, fn)
    verdict_acc = sum(1 for r in rows if r["verdict_correct"]) / n
    exact_rate = sum(1 for r in rows if r["exact_board_match"]) / n
    clean_rows = [r for r in rows if r["tier"] == "T3-N"]
    sub_clean = [r for r in clean_rows if r["submitted"]]
    clean_fpr = (
        round(sum(1 for r in sub_clean if r["clean_false_positive"] is True) / len(sub_clean), 4)
        if sub_clean
        else None
    )
    grounding = sum(1 for r in rows if r["evidence_grounded"]) / n
    return {
        "task_count": n,
        "submitted_count": submitted,
        "completion_rate": round(submitted / n, 4),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "defect_recall": rec,
        "defect_precision": prec,
        "defect_f1": f1,
        "verdict_accuracy": round(verdict_acc, 4),
        "exact_board_match_rate": round(exact_rate, 4),
        "clean_board_fpr": clean_fpr,
        "clean_submitted_count": len(sub_clean),
        "clean_total_count": len(clean_rows),
        "evidence_grounding": round(grounding, 4),
    }


def _aggregate_by_family(rows: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    fams: Set[str] = set(V3_CANONICAL_CLASSES)
    for r in rows:
        fams.update(r.get("family_tp", {}).keys())
        fams.update(r.get("family_fp", {}).keys())
        fams.update(r.get("family_fn", {}).keys())
    out: Dict[str, Dict[str, Any]] = {}
    for fam in sorted(fams):
        tp = sum(r.get("family_tp", {}).get(fam, 0) for r in rows)
        fp = sum(r.get("family_fp", {}).get(fam, 0) for r in rows)
        fn = sum(r.get("family_fn", {}).get(fam, 0) for r in rows)
        if tp == 0 and fp == 0 and fn == 0:
            continue
        rec, prec, f1 = _calc_prf(tp, fp, fn)
        out[fam] = {
            "gt_count": tp + fn,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "recall": rec,
            "precision": prec,
            "f1": f1,
        }
    return out


def _fmt_delta_pp(v: Optional[float]) -> str:
    return "—" if v is None else f"**{v * 100:+.1f} pp**"


def _validate_and_remap_v3_submissions(
    submissions: Dict[str, Dict[str, Any]],
    group: str,
    blind_map_path: Optional[Path],
) -> Dict[str, Dict[str, Any]]:
    """Strictly validate blind-map group match & prevent silent dropping of unmapped XCASE-* keys."""
    grp = group.upper()
    blind_keys = [str(k) for k in submissions.keys() if _BLIND_XCASE_RE.match(str(k).strip())]

    if blind_map_path is not None:
        mp = json.loads(Path(blind_map_path).read_text(encoding="utf-8"))
        if isinstance(mp, dict) and mp.get("group") is not None:
            mp_group = str(mp["group"]).strip().upper()
            if mp_group != grp:
                raise ValueError(f"Blind map group mismatch: map is for {mp_group!r}, expected {grp!r}")
        return remap_blind_submissions(submissions, blind_map_path)

    if blind_keys:
        sample = ", ".join(sorted(blind_keys)[:5])
        raise ValueError(
            f"Blind case submission IDs detected ({sample}) for group {grp!r}, "
            f"but no matching blind_map_path was provided."
        )
    return submissions


def _resolve_v3_group_blind_map(
    blind_map_path: Optional[Path],
    results_root: Path,
    group: str,
    meta: Dict[str, Any],
) -> Optional[Path]:
    """Resolve an exact group-matching blind map; NEVER fall back to another group's blind map."""
    grp = group.upper()
    meta_file = str(meta.get("blind_map_file") or "").strip()
    candidates: List[Path] = []
    if blind_map_path is not None:
        if blind_map_path.is_dir():
            if meta_file:
                candidates.append(blind_map_path / meta_file)
            candidates.append(blind_map_path / f"blind_map_{grp}.json")
        else:
            if re.match(r"^blind_map_G[012]\.json$", blind_map_path.name, re.IGNORECASE):
                if meta_file:
                    candidates.append(blind_map_path.parent / meta_file)
                candidates.append(blind_map_path.parent / f"blind_map_{grp}.json")
            else:
                candidates.append(blind_map_path)
    else:
        default_dir = results_root / "blind_maps"
        if default_dir.is_dir():
            if meta_file:
                candidates.append(default_dir / meta_file)
            candidates.append(default_dir / f"blind_map_{grp}.json")

    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            mp = json.loads(cand.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(mp, dict) and mp.get("group") is not None:
            mp_group = str(mp["group"]).strip().upper()
            if mp_group != grp:
                continue
        return cand
    return None


def grade_v3_submissions(
    submissions: Dict[str, Dict[str, Any]],
    ground_truth_path: Path = DEFAULT_V3_GT_PATH,
    group: str = "G2",
    metadata: Optional[Dict[str, Any]] = None,
    blind_map_path: Optional[Path] = None,
) -> Dict[str, Any]:
    submissions = _validate_and_remap_v3_submissions(submissions, group, blind_map_path)
    gt_payload = json.loads(Path(ground_truth_path).read_text(encoding="utf-8"))
    gt_map: Dict[str, Dict[str, Any]] = gt_payload["ground_truth"]

    per_task = [grade_v3_single_task(submissions.get(tid), gt, group=group) for tid, gt in gt_map.items()]
    by_category: Dict[str, Any] = {}
    for cat in sorted({r["category"] for r in per_task if r["category"]}):
        by_category[cat] = _aggregate_v3_rows([r for r in per_task if r["category"] == cat])

    by_family = _aggregate_by_family(per_task)
    pv_tp = sum(by_family.get(c, {}).get("tp", 0) for c in V3_PURE_VISION_CLASSES)
    pv_fp = sum(by_family.get(c, {}).get("fp", 0) for c in V3_PURE_VISION_CLASSES)
    pv_fn = sum(by_family.get(c, {}).get("fn", 0) for c in V3_PURE_VISION_CLASSES)
    pv_rec, pv_prec, pv_f1 = _calc_prf(pv_tp, pv_fp, pv_fn)

    return {
        "benchmark": gt_payload.get("benchmark", "eprj3-lens-bench-v3-extreme"),
        "version": gt_payload.get("version", "3.0-extreme"),
        "group": group.upper(),
        "metadata": metadata or {},
        "overall": _aggregate_v3_rows(per_task),
        "pure_vision_subset": {
            "classes": sorted(V3_PURE_VISION_CLASSES),
            "gt_count": pv_tp + pv_fn,
            "tp": pv_tp,
            "fp": pv_fp,
            "fn": pv_fn,
            "recall": pv_rec,
            "precision": pv_prec,
            "f1": pv_f1,
        },
        "by_family": by_family,
        "by_category": by_category,
        "per_task": per_task,
    }


def compute_pure_vision_net_gain(g1_report: Dict[str, Any], g2_report: Dict[str, Any]) -> Dict[str, Any]:
    """Compute single-variable pure-vision net gain (G2 - G1) across overall and every defect family."""
    o1, o2 = g1_report["overall"], g2_report["overall"]
    pv1, pv2 = g1_report["pure_vision_subset"], g2_report["pure_vision_subset"]

    def _delta(a: Optional[float], b: Optional[float]) -> Optional[float]:
        if a is None or b is None:
            return None
        return round(b - a, 4)

    fam_gains: Dict[str, Any] = {}
    for fam in V3_CANONICAL_CLASSES:
        f1_d = g1_report.get("by_family", {}).get(fam, {})
        f2_d = g2_report.get("by_family", {}).get(fam, {})
        if not f1_d and not f2_d:
            continue
        fam_gains[fam] = {
            "g1_recall": f1_d.get("recall"),
            "g2_recall": f2_d.get("recall"),
            "delta_recall": _delta(f1_d.get("recall"), f2_d.get("recall")),
            "g1_f1": f1_d.get("f1"),
            "g2_f1": f2_d.get("f1"),
            "delta_f1": _delta(f1_d.get("f1"), f2_d.get("f1")),
        }

    return {
        "delta_exact_board": _delta(o1.get("exact_board_match_rate"), o2.get("exact_board_match_rate")),
        "delta_defect_f1": _delta(o1.get("defect_f1"), o2.get("defect_f1")),
        "delta_defect_recall": _delta(o1.get("defect_recall"), o2.get("defect_recall")),
        "delta_defect_precision": _delta(o1.get("defect_precision"), o2.get("defect_precision")),
        "delta_pure_vision_recall": _delta(pv1.get("recall"), pv2.get("recall")),
        "delta_pure_vision_f1": _delta(pv1.get("f1"), pv2.get("f1")),
        "g1_clean_fpr": o1.get("clean_board_fpr"),
        "g2_clean_fpr": o2.get("clean_board_fpr"),
        "by_family_gain": fam_gains,
    }


def scan_v3_results_and_build_leaderboard(
    results_root: Path,
    ground_truth_path: Path = DEFAULT_V3_GT_PATH,
    leaderboard_md_path: Optional[Path] = None,
    blind_map_path: Optional[Path] = None,
) -> Dict[str, Any]:
    gt_payload = json.loads(Path(ground_truth_path).read_text(encoding="utf-8"))
    bench_name = gt_payload.get("benchmark", "eprj3-lens-bench-v3-extreme")
    bench_ver = gt_payload.get("version", "3.0-extreme")

    entries: List[Dict[str, Any]] = []
    if results_root.exists():
        for vendor_dir in sorted(p for p in results_root.iterdir() if p.is_dir()):
            if vendor_dir.name == "blind_maps":
                continue
            for model_dir in sorted(p for p in vendor_dir.iterdir() if p.is_dir()):
                for group_dir in sorted(p for p in model_dir.iterdir() if p.is_dir()):
                    group = group_dir.name.upper()
                    if group not in ("G1", "G2"):
                        continue
                    subs, meta = load_submissions(group_dir)
                    if not subs:
                        continue
                    resolved_bm = _resolve_v3_group_blind_map(blind_map_path, results_root, group, meta)
                    rep = grade_v3_submissions(
                        subs,
                        ground_truth_path=ground_truth_path,
                        group=group,
                        metadata=meta,
                        blind_map_path=resolved_bm,
                    )
                    (group_dir / "grade_v3_report.json").write_text(
                        json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                    )
                    entries.append(
                        {
                            "vendor": vendor_dir.name,
                            "model": model_dir.name,
                            "group": group,
                            "report": rep,
                        }
                    )

    entries.sort(
        key=lambda e: (
            e["report"]["overall"].get("exact_board_match_rate") or 0.0,
            e["report"]["overall"].get("defect_f1") or 0.0,
            e["report"]["overall"].get("defect_recall") or 0.0,
        ),
        reverse=True,
    )

    md_lines = [
        f"# `{bench_name} v{bench_ver}` Leaderboard",
        "",
        "| Vendor | Model | Group | Exact-Board | Defect F1 | Recall | Precision | Pure-Vision Recall | Clean FPR (N=4) | Verdict Acc | Grounding |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    by_model: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}
    for e in entries:
        rep = e["report"]
        ov = rep["overall"]
        pv = rep["pure_vision_subset"]
        by_model.setdefault((e["vendor"], e["model"]), {})[e["group"]] = rep
        md_lines.append(
            f"| {e['vendor']} | `{e['model']}` | `{e['group']}` "
            f"| {_fmt_pct(ov.get('exact_board_match_rate'))} | {_fmt_pct(ov.get('defect_f1'))} "
            f"| {_fmt_pct(ov.get('defect_recall'))} | {_fmt_pct(ov.get('defect_precision'))} "
            f"| {_fmt_pct(pv.get('recall'))} | {_fmt_pct(ov.get('clean_board_fpr'))} "
            f"| {_fmt_pct(ov.get('verdict_accuracy'))} | {_fmt_pct(ov.get('evidence_grounding'))} |"
        )

    gain_rows: List[str] = []
    for (vendor, model), gmap in sorted(by_model.items()):
        if "G1" in gmap and "G2" in gmap:
            g = compute_pure_vision_net_gain(gmap["G1"], gmap["G2"])
            gain_rows.append(
                f"| {vendor} | `{model}` | {_fmt_pct(gmap['G1']['overall'].get('exact_board_match_rate'))} "
                f"| {_fmt_pct(gmap['G2']['overall'].get('exact_board_match_rate'))} "
                f"| {_fmt_delta_pp(g['delta_exact_board'])} "
                f"| {_fmt_pct(gmap['G1']['overall'].get('defect_f1'))} "
                f"| {_fmt_pct(gmap['G2']['overall'].get('defect_f1'))} "
                f"| {_fmt_delta_pp(g['delta_defect_f1'])} "
                f"| {_fmt_delta_pp(g['delta_pure_vision_recall'])} |"
            )

    if gain_rows:
        md_lines.extend(
            [
                "",
                "## Single-Variable Pure-Vision Net Gain (`G2 - G1`)",
                "",
                "| Vendor | Model | G1 Exact | G2 Exact | Δ Exact | G1 F1 | G2 F1 | Δ F1 | Δ Pure-Vision Recall |",
                "|---|---|---:|---:|---:|---:|---:|---:|---:|",
                *gain_rows,
            ]
        )

    md_text = "\n".join(md_lines) + "\n"
    if leaderboard_md_path is not None:
        leaderboard_md_path.parent.mkdir(parents=True, exist_ok=True)
        leaderboard_md_path.write_text(md_text, encoding="utf-8")
    return {"entry_count": len(entries), "entries": entries, "markdown": md_text}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic grader for eprj3-lens-bench v3-Extreme.")
    parser.add_argument("--submissions", type=Path, default=None)
    parser.add_argument("--group", choices=["G1", "G2"], default="G2")
    parser.add_argument("--ground-truth", type=Path, default=DEFAULT_V3_GT_PATH)
    parser.add_argument("--blind-map", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--scan-results", type=Path, default=None)
    parser.add_argument("--leaderboard", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.scan_results:
        lb = scan_v3_results_and_build_leaderboard(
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
    rep = grade_v3_submissions(
        subs,
        ground_truth_path=args.ground_truth,
        group=args.group,
        metadata=meta,
        blind_map_path=args.blind_map,
    )
    txt = json.dumps(rep, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(txt + "\n", encoding="utf-8")
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
