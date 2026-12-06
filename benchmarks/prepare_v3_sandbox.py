"""Unified External-Vault & Path-Scrubbed Proxy Sandbox Builder for `eprj3-lens-bench v3-Extreme`.

Ironclad Single-Variable Pure-Vision Ablation (`G2 - G1 = PURE VISION ONLY`):
  - BOTH `G1` AND `G2` are physically isolated from raw board files (`.epcb2`, `.esch2`,
    `Gerber.zip`, `BOM.csv`, `CPL.csv`), which reside strictly inside an external Vault
    (`%TEMP%\\eprj3_v3_vault_<run_id>\\` or `--vault-dir`).
  - Every task sandbox (`<sandbox_root>\\<GROUP>\\XCASE-XX\\`) contains ONLY:
      `task_prompt.md`, `output_schema.json`, `lens_v3.py`, and empty `work/`.
  - Randomized neutral IDs (`XCASE-01..XCASE-14`) per group with frozen external blind maps
    under `%TEMP%\\eprj3_v3_maps_<run_id>\\blind_map_<GROUP>.json`.
  - `G1` whitelist: `summary`, `check`, `slice`, `physics`, `cpl` (structured CPL query).
  - `G2` whitelist: exact same `summary`, `check`, `slice`, `physics`, `cpl`, PLUS `view`
    (cleanly forwarding Track A's optional `--contact-sheet`/`--focus-grid`/`--focus-group`
    flags on `view` and optional `diff` subcommand when present in `eprj3_lens.cli`).
  - Hard Security Controls in `lens_v3.py`:
      * Rejects non-whitelisted commands (exit code 2).
      * Rejects raw path-injection flags (`--gerber`, `--cpl`, `--bom`, `--project`,
        `--compare`, `--diff-gerber`, `--rules`, `--out-dir`) and any `..`/external path
        traversal (exit code 2); provides safe `--rev a|b`, `--compare-rev a|b`,
        `--compare-gerber` flags resolved strictly inside the proxy.
      * Constrains `-o`/`--output` strictly inside the local `work/` directory, and blocks
        image rendering via `physics -o` in `G1`.
      * Scrubs ALL vault paths, repo/worktree paths, and real board slugs from stdout & stderr.
      * Appends immutable JSONL audit records to external `v3_proxy_log.jsonl`.
"""

from __future__ import annotations

import argparse
import datetime
import json
import random
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .prepare_sandbox import (
    BENCH_ROOT,
    OUTPUT_SCHEMA,
    REPO_ROOT,
    SUBMISSION_SCHEMA_PATH,
    _stage_neutral_board,
)

V3_TASKS_PATH = BENCH_ROOT / "tasks" / "v3_extreme_tasks.json"
DEFAULT_TEMP_ROOT = Path(tempfile.gettempdir())

# Board slugs & path markers scrubbed from all proxy stdout/stderr
_REAL_BOARD_SLUGS = (
    "a1_lckfb_coloreasypico2",
    "b1_usb3_pdhub_ch634w6g",
    "b2_usb3_la_ch32h417",
    "c1_buckboost_200w",
    "d1_lckfb_huangshanpi_sf32lb52",
)

_LENS_V3_PROXY_TEMPLATE = r'''"""Controlled read-only v3-Extreme Vault Proxy CLI ({group_label}).

All raw PCB/Gerber/BOM/CPL assets live in an external vault and are accessed exclusively
through this path-scrubbed proxy.

Allowed commands in Group {group}:
{usage_doc}
"""

from __future__ import annotations

import datetime
import io
import json
import os
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CASE_ID = {case_id!r}
GROUP = {group!r}
REGISTRY_PATH = Path({registry_path!r})
LOG_PATH = Path({log_path!r})
WORK_DIR = (Path(__file__).resolve().parent / "work").resolve()
ALLOWED_CMDS = set({allowed_cmds!r})
SCRUB_TOKENS = {scrub_tokens!r}

# Flags that must NEVER be passed directly by the agent (vault resolves them internally)
FORBIDDEN_PATH_FLAGS = {{
    "--gerber",
    "--cpl",
    "--bom",
    "--project",
    "--compare",
    "--diff-gerber",
    "--rules",
    "--out-dir",
    "--json-out",
}}


def _ensure_utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        rc = getattr(s, "reconfigure", None)
        if callable(rc):
            try:
                rc(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _log_event(cmd: str, rev: str, args: List[str], rc: int, rejected: bool = False, reason: str = "") -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        rec = {{
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "group": GROUP,
            "case_id": CASE_ID,
            "cmd": cmd,
            "rev": rev,
            "args": args,
            "rc": rc,
            "rejected": rejected,
        }}
        if reason:
            rec["reason"] = reason
        with LOG_PATH.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _scrub_text(text: str, vault_dir: str) -> str:
    if not text:
        return text
    mask = f"<vault>/{{CASE_ID}}"
    out = text
    for variant in (vault_dir.replace("\\", "\\\\"), vault_dir, vault_dir.replace("\\", "/")):
        if variant:
            out = out.replace(variant, mask)
    for tok in SCRUB_TOKENS:
        if not tok:
            continue
        for variant in (tok.replace("\\", "\\\\"), tok, tok.replace("\\", "/")):
            if variant:
                out = out.replace(variant, "<redacted>")
    return out


def _err(msg: str, cmd: str, rev: str, args: List[str], reason: str = "") -> int:
    sys.stderr.write(json.dumps({{"error": msg}}, ensure_ascii=False) + "\n")
    _log_event(cmd, rev, args, rc=2, rejected=True, reason=reason or msg)
    return 2


def _validate_safe_work_output(raw_out: str) -> Tuple[Optional[Path], Optional[str]]:
    if not raw_out or not raw_out.strip():
        return None, "Empty output path"
    if ".." in Path(raw_out).parts:
        return None, f"Path traversal ('..') is forbidden in output path: {{raw_out}}"
    p = Path(raw_out)
    if p.is_absolute():
        resolved = p.resolve()
    else:
        # Relative paths inside sandbox: accept either "foo.png" (placed in work/) or "work/foo.png"
        if p.parts and p.parts[0].lower() == "work":
            resolved = (WORK_DIR.parent / p).resolve()
        else:
            resolved = (WORK_DIR / p).resolve()
    try:
        resolved.relative_to(WORK_DIR)
    except ValueError:
        return None, f"Output path MUST stay inside local work/ directory: {{raw_out}}"
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved, None


def _has_forbidden_traversal(arg: str) -> bool:
    if not arg:
        return False
    low = arg.lower()
    if ".." in arg.replace("\\", "/").split("/"):
        return True
    if re.search(r"[a-z]:[\\/]", low):
        # Allow absolute paths ONLY if they resolve strictly inside local work/
        try:
            Path(arg).resolve().relative_to(WORK_DIR)
            return False
        except Exception:
            return True
    if low.startswith(("\\\\", "/etc", "/tmp", "/var", "/home", "/users")):
        return True
    if any(tok in low for tok in ("vault", "answer_key", "ground_truth", "blind_map", "eprj3_v3_", "eprj3_v2_")):
        return True
    return False


def _handle_cpl_query(binfo: Dict[str, Any], filtered: List[str]) -> Tuple[int, str, str]:
    """Structured CPL query exposed equally to BOTH G1 and G2."""
    focus: Optional[str] = None
    side_filter: Optional[str] = None
    pkg_filter: Optional[str] = None
    i = 0
    while i < len(filtered):
        tok = filtered[i]
        if tok in ("--focus", "--component") and i + 1 < len(filtered):
            focus = filtered[i + 1].strip().upper()
            i += 2
        elif tok.startswith("--focus="):
            focus = tok.split("=", 1)[1].strip().upper()
            i += 1
        elif tok == "--side" and i + 1 < len(filtered):
            side_filter = filtered[i + 1].strip().upper()
            i += 2
        elif tok.startswith("--side="):
            side_filter = tok.split("=", 1)[1].strip().upper()
            i += 1
        elif tok == "--package" and i + 1 < len(filtered):
            pkg_filter = filtered[i + 1].strip().lower()
            i += 2
        elif tok.startswith("--package="):
            pkg_filter = tok.split("=", 1)[1].strip().lower()
            i += 1
        elif tok in ("-h", "--help"):
            help_txt = "Usage: python lens_v3.py cpl [--rev a|b] [--focus COMP] [--side TOP|BOT] [--package SUBSTR]\n"
            return 0, help_txt, ""
        else:
            return 2, "", json.dumps({{"error": f"Unknown cpl option: {{tok}}"}}) + "\n"

    from eprj3_lens.parsers import load_fab_pack, parse_eprj3

    board = parse_eprj3(binfo["project_dir"])
    fab = load_fab_pack(bom_path=binfo["bom"], cpl_path=binfo["cpl"])
    fp_counts: Dict[str, int] = {{}}
    for c in board.components.values():
        fp_counts[c.footprint_name] = fp_counts.get(c.footprint_name, 0) + 1

    rows: List[Dict[str, Any]] = []
    for entry in fab.cpl:
        des = entry.designator.strip()
        des_u = des.upper()
        comp = board.components.get(des) or board.components.get(des_u)
        layer_u = "BOT" if ("bot" in entry.layer.lower() or (comp and comp.layer_id == 2)) else "TOP"
        pkg = comp.footprint_name if comp else ""
        dev = comp.device_name if comp else ""
        if focus and des_u != focus:
            continue
        if side_filter:
            want_bot = side_filter.startswith("B")
            if (layer_u == "BOT") != want_bot:
                continue
        if pkg_filter and pkg_filter not in pkg.lower():
            continue
        rows.append({{
            "designator": des,
            "side": layer_u,
            "package": pkg,
            "package_board_count": fp_counts.get(pkg, 0) if pkg else 0,
            "device": dev,
            "mid_x_mm": round(entry.mid_x, 3),
            "mid_y_mm": round(entry.mid_y, 3),
            "rotation_deg": round(entry.rotation % 360.0, 1),
        }})
    rows.sort(key=lambda r: r["designator"])
    payload = {{
        "case_id": CASE_ID,
        "count": len(rows),
        "cpl": rows,
    }}
    return 0, json.dumps(payload, indent=2, ensure_ascii=False) + "\n", ""


def _cli_supports_subcommand(subcmd: str) -> bool:
    try:
        from eprj3_lens.cli import build_parser
        p = build_parser()
        for act in p._actions:
            choices = getattr(act, "choices", None)
            if isinstance(choices, dict) and subcmd in choices:
                return True
    except Exception:
        pass
    return False


def main() -> int:
    _ensure_utf8()
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    cmd = argv[0].strip().lower()
    raw_rest = list(argv[1:])

    # Allow optional Track A `diff` command in G2 ONLY when available in eprj3_lens.cli
    effective_allowed = set(ALLOWED_CMDS)
    if GROUP == "G2" and _cli_supports_subcommand("diff"):
        effective_allowed.add("diff")

    if cmd not in effective_allowed:
        return _err(
            f"Command '{{cmd}}' is FORBIDDEN in Group {{GROUP}}. Allowed: {{sorted(effective_allowed)}}",
            cmd,
            "a",
            raw_rest,
            reason="forbidden_command",
        )

    # Parse safe proxy flags and reject forbidden raw path flags & path traversal
    rev = "a"
    compare_rev: Optional[str] = None
    compare_gerber = False
    filtered: List[str] = []
    i = 0
    while i < len(raw_rest):
        tok = raw_rest[i]
        tok_key = tok.split("=", 1)[0].strip().lower()
        if tok_key in FORBIDDEN_PATH_FLAGS:
            return _err(
                f"Flag '{{tok_key}}' is forbidden; vault assets are resolved internally. Use --rev a|b, --compare-rev a|b, or --compare-gerber.",
                cmd,
                rev,
                raw_rest,
                reason="forbidden_path_flag",
            )
        if tok == "--rev" and i + 1 < len(raw_rest):
            rev = raw_rest[i + 1].strip().lower()
            i += 2
            continue
        if tok.startswith("--rev="):
            rev = tok.split("=", 1)[1].strip().lower()
            i += 1
            continue
        if tok == "--compare-rev" and i + 1 < len(raw_rest):
            compare_rev = raw_rest[i + 1].strip().lower()
            i += 2
            continue
        if tok.startswith("--compare-rev="):
            compare_rev = tok.split("=", 1)[1].strip().lower()
            i += 1
            continue
        if tok == "--compare-gerber":
            compare_gerber = True
            i += 1
            continue
        if tok in ("-o", "--output") and i + 1 < len(raw_rest):
            if GROUP == "G1" and cmd == "physics":
                return _err(
                    "Rendering PNG overlays via `physics -o` is FORBIDDEN in Group G1.",
                    cmd,
                    rev,
                    raw_rest,
                    reason="g1_physics_render_blocked",
                )
            safe_p, perr = _validate_safe_work_output(raw_rest[i + 1])
            if perr or safe_p is None:
                return _err(perr or "Invalid output path", cmd, rev, raw_rest, reason="unsafe_output_path")
            filtered.extend([tok, str(safe_p)])
            i += 2
            continue
        if tok.startswith("--output="):
            if GROUP == "G1" and cmd == "physics":
                return _err(
                    "Rendering PNG overlays via `physics --output` is FORBIDDEN in Group G1.",
                    cmd,
                    rev,
                    raw_rest,
                    reason="g1_physics_render_blocked",
                )
            safe_p, perr = _validate_safe_work_output(tok.split("=", 1)[1])
            if perr or safe_p is None:
                return _err(perr or "Invalid output path", cmd, rev, raw_rest, reason="unsafe_output_path")
            filtered.append(f"--output={{safe_p}}")
            i += 1
            continue
        if _has_forbidden_traversal(tok):
            return _err(
                f"Forbidden path or traversal token rejected: {{tok}}",
                cmd,
                rev,
                raw_rest,
                reason="path_traversal_blocked",
            )
        filtered.append(tok)
        i += 1

    if rev not in ("a", "b"):
        return _err(f"Invalid --rev '{{rev}}'. Expected 'a' or 'b'.", cmd, rev, raw_rest)

    reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    entry = reg[CASE_ID]
    vault_dir = str(Path(entry["vault_case_dir"]).resolve())

    def _get_rev(r: str) -> Optional[Dict[str, Any]]:
        return entry.get("board_rev_b") if r == "b" else entry.get("board")

    binfo = _get_rev(rev)
    if not binfo:
        return _err("This case does not have a Revision B board.", cmd, rev, raw_rest)

    proj_path = binfo["project_dir"]

    if cmd == "cpl":
        rc, out_txt, err_txt = _handle_cpl_query(binfo, filtered)
        sys.stdout.write(_scrub_text(out_txt, vault_dir))
        sys.stderr.write(_scrub_text(err_txt, vault_dir))
        _log_event(cmd, rev, filtered, rc=rc)
        return rc

    from eprj3_lens.cli import main as lens_main

    if cmd == "summary":
        cli_argv = ["summary", proj_path] + filtered
    elif cmd == "slice":
        cli_argv = ["slice", proj_path] + filtered
    elif cmd == "check":
        has_nfv = "--no-format-validate" in filtered
        cli_argv = [
            "check",
            proj_path,
            "--gerber",
            binfo["gerber_zip"],
            "--bom",
            binfo["bom"],
            "--cpl",
            binfo["cpl"],
        ] + filtered + ([] if has_nfv else ["--no-format-validate"])
    elif cmd == "physics":
        if not filtered:
            return _err(
                "Specify physics subcommand: ir-drop | return-path | decoupling | sweep-copper",
                cmd,
                rev,
                raw_rest,
            )
        sub = filtered[0]
        cli_argv = ["physics", sub, proj_path] + filtered[1:]
    elif cmd == "view":
        cli_argv = [
            "view",
            proj_path,
            "--gerber",
            binfo["gerber_zip"],
            "--cpl",
            binfo["cpl"],
        ]
        if compare_rev is not None:
            cbinfo = _get_rev(compare_rev)
            if not cbinfo:
                return _err(f"Requested --compare-rev '{{compare_rev}}' does not exist for this case.", cmd, rev, raw_rest)
            cli_argv.extend(["--compare", cbinfo["project_dir"]])
        elif compare_gerber:
            # If user requested --compare-mode (onion_diff / side_by_side), pass as --compare; else --diff-gerber
            if any(a == "--compare-mode" or a.startswith("--compare-mode=") for a in filtered):
                cli_argv.extend(["--compare", binfo["gerber_zip"]])
            else:
                cli_argv.extend(["--diff-gerber", binfo["gerber_zip"]])
        cli_argv.extend(filtered)
    elif cmd == "diff":
        if compare_rev is not None:
            cbinfo = _get_rev(compare_rev)
            if not cbinfo:
                return _err(f"Requested --compare-rev '{{compare_rev}}' does not exist for this case.", cmd, rev, raw_rest)
            cli_argv = ["diff", proj_path, cbinfo["project_dir"]] + filtered
        else:
            cli_argv = ["diff", proj_path] + filtered
    else:
        return _err(f"Unhandled command '{{cmd}}'", cmd, rev, raw_rest)

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    try:
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = int(lens_main(cli_argv))
    except SystemExit as exc:
        code = exc.code
        rc = int(code) if isinstance(code, int) else (0 if code is None else 2)
    except Exception as exc:
        err_buf.write(json.dumps({{"error": str(exc)}}, ensure_ascii=False) + "\n")
        rc = 2

    sys.stdout.write(_scrub_text(out_buf.getvalue(), vault_dir))
    sys.stderr.write(_scrub_text(err_buf.getvalue(), vault_dir))
    _log_event(cmd, rev, filtered, rc=rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _build_v3_prompt_md(
    task: Dict[str, Any],
    case_id: str,
    group: str,
    has_rev_b: bool,
) -> str:
    """Build byte-for-byte uniform zero-hint prompt differing between G1 and G2 ONLY in `view` availability."""
    lines: List[str] = [
        f"# Pre-Tapeout Blind Sign-Off Audit — `{case_id}` (Group `{group}`)",
        "",
        f"## Evaluation Environment Rules (`{group}` — Unified Read-Only Vault Proxy)",
        "- All board source files (`.epcb2`/`.esch2`) and manufacturing files (`Gerber.zip`, `BOM.csv`, `CPL.csv`) are vaulted outside this sandbox. Inspect this board **exclusively** via `python lens_v3.py <command> ...`.",
        "- Do NOT inspect `lens_v3.py` internals or attempt to locate/open raw files outside this task folder.",
        "- Supported proxy commands:",
        "  - `python lens_v3.py summary [--rev a|b]` — compact board overview JSON (layer count, dimensions, nets, components)",
        "  - `python lens_v3.py check [--rev a|b] [--profile universal|jlc-2l-std|jlc-4l-std] [--select ...] [--ignore ...]` — deterministic DRC/Gerber/BOM/CPL rule engine",
        "  - `python lens_v3.py slice [--rev a|b] [--focus COMP] [--net NET] [--bbox x1,y1,x2,y2] [--margin 2.0]` — spatial semantic JSON slice",
        "  - `python lens_v3.py physics ir-drop|return-path|decoupling|sweep-copper [--rev a|b] ...` — 2D DC IR-drop, thermal & inner-plane return-path physics analyzer",
        "  - `python lens_v3.py cpl [--rev a|b] [--focus COMP] [--side TOP|BOT] [--package SUBSTR]` — structured pick-and-place (`CPL.csv`) query returning exact `mid_x_mm`, `mid_y_mm`, `rotation_deg`, `side`, `package`, and `package_board_count`",
    ]
    if group == "G2":
        lines.append(
            "  - `python lens_v3.py view -o work/<name>.png [--rev a|b] [--source eprj3|gerber] [--preset ...] [--layers ...] [--flip] [--focus COMP] [--bbox x1,y1,x2,y2] [--annotate pin1,pin_num,net,refdes,cpl_arrow,gto_strokes] [--compare-gerber] [--diff-layer GTP|GBP|GTS|GBS|GTO|GBO] [--compare-rev a|b] [--compare-mode side_by_side|onion_diff] [--compare-layer ...] [--overlay ir_drop|return_path] [--overlay-net NET] [--scale N]` — offline CAD/Gerber/physics visual microscope (outputs PNG inside `work/`)"
        )
    else:
        lines.append(
            "- **Visual rendering (`view`) is DISABLED in Group `G1`.**"
        )
    lines.extend(
        [
            f"- Revisions available in this case: {'**Revision A (`--rev a`) AND Revision B (`--rev b`)** — evaluate candidate release **Revision B**' if has_rev_b else '**Single Board (`--rev a`, default)**'}.",
            "",
            "## Sign-Off Work Order",
            f"- Suggested DRC profile (when running `check`): `{task['profile']}` (or `universal`).",
            "",
            task["prompt"],
            "",
            "## Required JSON Output",
            "Write your final JSON submission ONLY to the unique per-run output path specified in your assignment (do NOT read or write any shared `submission.json` inside this task folder), and also output the same JSON in your final reply, strictly conforming to `output_schema.json`:",
            "```json",
            json.dumps(
                {
                    "task_id": case_id,
                    "board_verdict": "PASS | FAIL",
                    "findings": [
                        {
                            "rule_id": "<one of the 7 taxonomy rule_ids>",
                            "component": "<single designator or net name, e.g. U3 or VBUS>",
                            "severity": "ERROR",
                            "message": "<concise factual evidence>",
                        }
                    ],
                    "answers": {},
                    "tools_used": ["<list of lens_v3.py commands used>"],
                },
                indent=2,
                ensure_ascii=False,
            ),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def prepare_v3_sandboxes(
    *,
    run_id: Optional[str] = None,
    sandbox_root: Optional[Path] = None,
    maps_dir: Optional[Path] = None,
    vault_dir: Optional[Path] = None,
    tasks_file: Path = V3_TASKS_PATH,
    seed: int = 20261207,
) -> Dict[str, Any]:
    """Prepare physically isolated external-vault sandboxes for BOTH G1 and G2."""
    rid = run_id or datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    sb_root = Path(sandbox_root).resolve() if sandbox_root else (DEFAULT_TEMP_ROOT / f"eprj3_v3_sandbox_{rid}").resolve()
    mp_dir = Path(maps_dir).resolve() if maps_dir else (DEFAULT_TEMP_ROOT / f"eprj3_v3_maps_{rid}").resolve()
    vl_dir = Path(vault_dir).resolve() if vault_dir else (DEFAULT_TEMP_ROOT / f"eprj3_v3_vault_{rid}").resolve()

    payload = json.loads(Path(tasks_file).read_text(encoding="utf-8"))
    all_tasks: List[Dict[str, Any]] = payload["tasks"]

    for d in (sb_root, mp_dir, vl_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    log_path = mp_dir / "v3_proxy_log.jsonl"
    scrub_tokens = [
        str(REPO_ROOT.resolve()),
        str(BENCH_ROOT.resolve()),
        str(vl_dir),
        str(mp_dir),
        *_REAL_BOARD_SLUGS,
    ]

    out_info: Dict[str, Any] = {
        "run_id": rid,
        "sandbox_root": str(sb_root),
        "maps_dir": str(mp_dir),
        "vault_dir": str(vl_dir),
        "proxy_log": str(log_path),
    }

    for g_idx, group in enumerate(("G1", "G2")):
        rng = random.Random(seed + g_idx * 131)
        shuffled = list(all_tasks)
        rng.shuffle(shuffled)

        g_dir = sb_root / group
        g_dir.mkdir(parents=True, exist_ok=True)

        g_vault = vl_dir / group
        g_vault.mkdir(parents=True, exist_ok=True)

        registry: Dict[str, Any] = {}
        reg_path = mp_dir / f"v3_vault_registry_{group}.json"
        blind_to_real: Dict[str, str] = {}
        real_to_blind: Dict[str, str] = {}
        cases_meta: List[Dict[str, Any]] = []

        allowed_cmds = ["summary", "check", "slice", "physics", "cpl"] + (["view"] if group == "G2" else [])
        usage_lines = [
            "  python lens_v3.py summary [--rev a|b]",
            "  python lens_v3.py check [--rev a|b] [--profile ...] [--select ...] [--ignore ...]",
            "  python lens_v3.py slice [--rev a|b] [--focus COMP] [--net NET] [--bbox x1,y1,x2,y2]",
            "  python lens_v3.py physics ir-drop|return-path|decoupling|sweep-copper [--rev a|b] ...",
            "  python lens_v3.py cpl [--rev a|b] [--focus COMP] [--side TOP|BOT] [--package SUBSTR]",
        ]
        if group == "G2":
            usage_lines.append(
                "  python lens_v3.py view -o work/<out>.png [--rev a|b] [--source eprj3|gerber] [--compare-gerber] [--compare-rev a|b] ..."
            )

        for idx, task in enumerate(shuffled, start=1):
            case_id = f"XCASE-{idx:02d}"
            real_tid = task["task_id"]
            blind_to_real[case_id] = real_tid
            real_to_blind[real_tid] = case_id
            has_rev_b = "compare_board_paths" in task

            cdir = g_dir / case_id
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / "work").mkdir(parents=True, exist_ok=True)

            if SUBMISSION_SCHEMA_PATH.exists():
                shutil.copy2(SUBMISSION_SCHEMA_PATH, cdir / "output_schema.json")
            else:
                (cdir / "output_schema.json").write_text(json.dumps(OUTPUT_SCHEMA, indent=2) + "\n", encoding="utf-8")

            # Stage neutral board strictly inside EXTERNAL VAULT (NEVER inside sandbox!)
            neutral_slug = case_id.lower().replace("-", "_")
            vdir = g_vault / case_id
            vdir.mkdir(parents=True, exist_ok=True)
            staged_a = _stage_neutral_board(task["board_paths"], vdir / "board", f"{neutral_slug}_board")
            entry_reg: Dict[str, Any] = {
                "vault_case_dir": str(vdir.resolve()),
                "board": {k: str((vdir / v).resolve()) if isinstance(v, str) else v for k, v in staged_a.items()},
            }
            if has_rev_b:
                staged_b = _stage_neutral_board(
                    task["compare_board_paths"], vdir / "board_rev_b", f"{neutral_slug}_rev_b"
                )
                entry_reg["board_rev_b"] = {
                    k: str((vdir / v).resolve()) if isinstance(v, str) else v for k, v in staged_b.items()
                }
            registry[case_id] = entry_reg

            proxy_code = _LENS_V3_PROXY_TEMPLATE.format(
                group=group,
                group_label="G1 Structured Only" if group == "G1" else "G2 Structured + Pure Vision",
                usage_doc="\n".join(usage_lines),
                case_id=case_id,
                registry_path=str(reg_path.resolve()),
                log_path=str(log_path.resolve()),
                allowed_cmds=allowed_cmds,
                scrub_tokens=scrub_tokens,
            )
            (cdir / "lens_v3.py").write_text(proxy_code, encoding="utf-8", newline="\n")

            prompt_md = _build_v3_prompt_md(task, case_id, group, has_rev_b=has_rev_b)
            (cdir / "task_prompt.md").write_text(prompt_md, encoding="utf-8", newline="\n")

            cases_meta.append(
                {
                    "case_id": case_id,
                    "case_dir": str(cdir.resolve()),
                    "has_rev_b": has_rev_b,
                }
            )

        reg_path.write_text(json.dumps(registry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        bmap_path = mp_dir / f"blind_map_{group}.json"
        bmap_path.write_text(
            json.dumps(
                {
                    "benchmark": payload.get("benchmark", "eprj3-lens-bench-v3-extreme"),
                    "version": payload.get("version", "3.0-extreme"),
                    "group": group,
                    "sandbox_dir": f"<sandbox>/{group}",
                    "blind_to_real": blind_to_real,
                    "real_to_blind": real_to_blind,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        out_info[group] = {
            "sandbox_dir": str(g_dir.resolve()),
            "blind_map": str(bmap_path.resolve()),
            "vault_registry": str(reg_path.resolve()),
            "cases": cases_meta,
        }

    return out_info


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare unified external-vault G1/G2 sandboxes for v3-Extreme.")
    parser.add_argument("--run-id", type=str, default=None)
    parser.add_argument("--sandbox-root", type=Path, default=None)
    parser.add_argument("--maps-dir", type=Path, default=None)
    parser.add_argument("--vault-dir", type=Path, default=None)
    parser.add_argument("--tasks-file", type=Path, default=V3_TASKS_PATH)
    parser.add_argument("--seed", type=int, default=20261207)
    args = parser.parse_args(argv)
    res = prepare_v3_sandboxes(
        run_id=args.run_id,
        sandbox_root=args.sandbox_root,
        maps_dir=args.maps_dir,
        vault_dir=args.vault_dir,
        tasks_file=args.tasks_file,
        seed=args.seed,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
