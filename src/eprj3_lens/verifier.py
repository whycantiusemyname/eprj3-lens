"""Backward-compatible verification facade backed by the extensible eprj3_lens.rules engine."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .models import BoardModel, FabPack


def run_lceda_format_validate(file_path: str | Path) -> Dict[str, Any]:
    """Run `lceda-pro format validate --file <path>` as a deterministic syntax/schema gate."""
    exe = shutil.which("lceda-pro")
    p = Path(file_path)
    if not exe:
        return {"file": str(p), "status": "SKIPPED", "reason": "lceda-pro CLI not found on PATH"}
    if not p.is_file():
        return {"file": str(p), "status": "ERROR", "reason": "File not found"}
    try:
        proc = subprocess.run(
            [exe, "format", "validate", "--file", str(p)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        raw = (proc.stdout or "").strip()
        parsed = None
        if raw:
            start = raw.find("{")
            if start >= 0:
                try:
                    parsed = json.loads(raw[start:])
                except Exception:
                    parsed = None
        if isinstance(parsed, dict):
            val = parsed.get("value") if isinstance(parsed.get("value"), dict) else parsed
            ok = bool(val.get("ok", False))
            summary = val.get("summary", {}) if isinstance(val.get("summary"), dict) else {}
            problems = val.get("problems", [])
            err_cnt = int(
                summary.get(
                    "error",
                    sum(1 for pr in problems if isinstance(pr, dict) and str(pr.get("severity", "")).upper() == "ERROR"),
                )
            )
            return {
                "file": str(p),
                "status": "PASS" if (ok and err_cnt == 0) else "FAIL",
                "ok": ok,
                "error_count": err_cnt,
                "warning_count": int(summary.get("warning", 0)),
                "problem_count": len(problems),
                "problems_sample": problems[:10],
            }
        return {
            "file": str(p),
            "status": "PASS" if proc.returncode == 0 else "FAIL",
            "returncode": proc.returncode,
            "raw_excerpt": raw[:300],
        }
    except Exception as exc:
        return {"file": str(p), "status": "ERROR", "reason": str(exc)}


def verify_board_and_fab(
    board: BoardModel,
    fab_pack: Optional[FabPack] = None,
    out_dir: Optional[str | Path] = None,
    run_format_validate: bool = True,
    max_hotspot_pngs: int = 8,
    profile: str = "universal",
    select: Optional[Sequence[str]] = None,
    ignore: Optional[Sequence[str]] = None,
    param_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    external_rule_files: Optional[Sequence[str | Path]] = None,
) -> Dict[str, Any]:
    """Run deterministic checks via the extensible eprj3_lens.rules engine."""
    from .rules import run_checks

    report = run_checks(
        board=board,
        fab=fab_pack,
        profile=profile,
        select=select,
        ignore=ignore,
        param_overrides=param_overrides,
        external_rule_files=external_rule_files,
        run_format_validate=run_format_validate,
        out_dir=out_dir,
        max_hotspot_pngs=max_hotspot_pngs,
    )
    # Provide backward-compatible `code` field on each finding dict alongside `rule_id`
    for f in report.get("findings", []):
        if "code" not in f:
            metrics = f.get("metrics") or {}
            f["code"] = metrics.get("code") or f.get("rule_id", "")
    return report
