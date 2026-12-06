"""Isolated per-task blind sandbox builder for `eprj3-lens-bench v2-Hard`.

Anti-cheat & isolation guarantees:
  - Randomizes task order into neutral `HCASE-01..HCASE-08` per group; writes mapping strictly
    outside sandboxes under `%TEMP%\\eprj3_v2_maps\\blind_map_<GROUP>.json`.
  - Strips all `title`, `tier`, `board_id`, `board_slug`, and mutation clues from sandboxes.
  - 1 task = 1 self-contained folder (`<sandbox_root>/<GROUP>/HCASE-XX/`) so each child agent
    only ever sees ONE task (eliminating cross-task differential arbitrage).
  - For G1 (text/structured-only), raw board/Gerber/CPL files are vaulted OUTSIDE the sandbox;
    the task folder ONLY contains `task_prompt.md`, `output_schema.json`, and the controlled
    read-only proxy CLI `lens_g1.py` (`summary|slice|check|physics` only; `view` blocked).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .prepare_sandbox import (
    BENCH_ROOT,
    OUTPUT_SCHEMA,
    SKILL_SOURCE,
    SUBMISSION_SCHEMA_PATH,
    _stage_neutral_board,
)

V2_TASKS_PATH = BENCH_ROOT / "tasks" / "v2_hard_tasks.json"
DEFAULT_TEMP_ROOT = Path(tempfile.gettempdir())
DEFAULT_SANDBOX_ROOT = DEFAULT_TEMP_ROOT / "eprj3_v2_sandbox"
DEFAULT_MAPS_DIR = DEFAULT_TEMP_ROOT / "eprj3_v2_maps"
DEFAULT_VAULT_ROOT = DEFAULT_TEMP_ROOT / "eprj3_v2_g1_vault"

_LENS_G1_PROXY_TEMPLATE = r'''"""Controlled read-only G1 proxy CLI (structured tools ONLY: summary, slice, check, physics).

Visual rendering (`view`, `workbench`) and direct raw-file parsing are strictly disabled in Group G1.
Usage:
    python lens_g1.py summary [--rev a|b]
    python lens_g1.py slice [--rev a|b] [--focus COMP] [--net NET] [--bbox x1,y1,x2,y2] [--margin 2.0]
    python lens_g1.py check [--rev a|b] [--profile universal|jlc-2l-std|jlc-4l-std] [--select ...] [--ignore ...]
    python lens_g1.py physics ir-drop|return-path|decoupling|sweep-copper [--rev a|b] [...]
"""

from __future__ import annotations

import datetime
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

CASE_ID = {case_id!r}
REGISTRY_PATH = Path({registry_path!r})
LOG_PATH = Path({log_path!r})
ALLOWED_CMDS = {{"summary", "slice", "check", "physics"}}


def _ensure_utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        rc = getattr(s, "reconfigure", None)
        if callable(rc):
            try:
                rc(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main() -> int:
    _ensure_utf8()
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    cmd = argv[0].strip().lower()
    if cmd not in ALLOWED_CMDS:
        print(json.dumps({{"error": f"Command '{{cmd}}' is FORBIDDEN in Group G1. Allowed: {{sorted(ALLOWED_CMDS)}}"}}), file=sys.stderr)
        return 2

    rest = list(argv[1:])
    rev = "a"
    filtered: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i] == "--rev" and i + 1 < len(rest):
            rev = rest[i + 1].strip().lower()
            i += 2
        elif rest[i].startswith("--rev="):
            rev = rest[i].split("=", 1)[1].strip().lower()
            i += 1
        elif rest[i] in ("--out-dir", "--gerber", "--bom", "--cpl"):
            # Skip user-supplied raw fab/output paths; vault paths are injected automatically
            i += 2
        else:
            filtered.append(rest[i])
            i += 1

    reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    entry = reg[CASE_ID]
    if rev == "b":
        if not entry.get("board_rev_b"):
            print(json.dumps({{"error": "This case does not have a Revision B board."}}), file=sys.stderr)
            return 2
        binfo = entry["board_rev_b"]
    else:
        binfo = entry["board"]

    vault_dir = str(Path(entry["vault_case_dir"]).resolve())
    proj_path = binfo["project_dir"]

    from eprj3_lens.cli import main as lens_main

    if cmd == "summary":
        cli_argv = ["summary", proj_path]
    elif cmd == "slice":
        cli_argv = ["slice", proj_path] + filtered
    elif cmd == "check":
        has_nFv = "--no-format-validate" in filtered
        cli_argv = [
            "check",
            proj_path,
            "--gerber",
            binfo["gerber_zip"],
            "--bom",
            binfo["bom"],
            "--cpl",
            binfo["cpl"],
        ] + filtered + ([] if has_nFv else ["--no-format-validate"])
    elif cmd == "physics":
        if not filtered:
            print(json.dumps({{"error": "Specify physics subcommand: ir-drop | return-path | decoupling | sweep-copper"}}), file=sys.stderr)
            return 2
        sub = filtered[0]
        sub_args = [a for a in filtered[1:] if a != "-o" and a != "--output"]
        cli_argv = ["physics", sub, proj_path] + sub_args
    else:
        return 2

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = lens_main(cli_argv)
    out_txt = buf.getvalue()
    # Scrub vault absolute paths (both single-backslash, JSON double-backslash, and forward-slash forms)
    out_txt = (
        out_txt.replace(vault_dir.replace("\\", "\\\\"), f"<vault>/{{CASE_ID}}")
        .replace(vault_dir, f"<vault>/{{CASE_ID}}")
        .replace(vault_dir.replace("\\", "/"), f"<vault>/{{CASE_ID}}")
    )
    sys.stdout.write(out_txt)

    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps({{
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "case_id": CASE_ID,
                "cmd": cmd,
                "rev": rev,
                "args": filtered,
                "rc": rc,
            }}) + "\n")
    except Exception:
        pass
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _build_v2_prompt_md(
    task: Dict[str, Any],
    case_id: str,
    group: str,
    staged: Dict[str, Any],
    has_rev_b: bool,
) -> str:
    lines: List[str] = [
        f"# Pre-Tapeout Blind Sign-Off Audit — `{case_id}` (Group `{group}`)",
        "",
    ]
    if group == "G1":
        lines.extend(
            [
                "## Evaluation Environment Rules (`G1` — Structured Read-Only Proxy)",
                "- You MUST inspect this board **exclusively** through the local proxy command `python lens_g1.py <summary|slice|check|physics>`.",
                "- **STRICTLY FORBIDDEN in G1**: calling `eprj3-lens view` / `workbench` / `render_view`, importing `eprj3_lens` in custom scripts, inspecting `lens_g1.py` internals, or directly opening/parsing any `.epcb2`, `.esch2`, `Gerber.zip`, `BOM.csv`, or `CPL.csv` files anywhere on disk.",
                "- Supported proxy commands:",
                "  - `python lens_g1.py summary [--rev a|b]`",
                "  - `python lens_g1.py slice [--rev a|b] [--focus COMP] [--net NET] [--bbox x1,y1,x2,y2] [--margin 2.0]`",
                "  - `python lens_g1.py check [--rev a|b] [--profile universal|jlc-2l-std|jlc-4l-std] [--select ...] [--ignore ...]`",
                "  - `python lens_g1.py physics ir-drop|return-path|decoupling|sweep-copper [--rev a|b] ...`",
                f"- Revisions available in this case: {'**Revision A (`--rev a`) AND Revision B (`--rev b`)** — evaluate candidate release **Revision B**' if has_rev_b else '**Single Board (`--rev a`, default)**'}.",
            ]
        )
    else:
        lines.extend(
            [
                "## Evaluation Environment (`G2` — Full `eprj3-lens` Composable Visual Microscope)",
                "- Full read-only `eprj3-lens` CLI is available (`eprj3-lens summary|slice|view|check|physics`, or `python -m eprj3_lens ...`).",
                "- Review playbook is available in this folder at `SKILL.md`.",
                "- **Files in This Task Sandbox**:",
                f"  - {'Revision A' if has_rev_b else 'Primary'} project: `{staged['board']['project_dir']}`",
                f"  - {'Revision A' if has_rev_b else 'Primary'} Gerber pack: `{staged['board']['gerber_zip']}`",
                f"  - {'Revision A' if has_rev_b else 'Primary'} BOM: `{staged['board']['bom']}`",
                f"  - {'Revision A' if has_rev_b else 'Primary'} CPL: `{staged['board']['cpl']}`",
            ]
        )
        if has_rev_b and "board_rev_b" in staged:
            lines.extend(
                [
                    f"  - **Revision B (candidate release)** project: `{staged['board_rev_b']['project_dir']}`",
                    f"  - **Revision B** Gerber pack: `{staged['board_rev_b']['gerber_zip']}`",
                    f"  - **Revision B** BOM: `{staged['board_rev_b']['bom']}`",
                    f"  - **Revision B** CPL: `{staged['board_rev_b']['cpl']}`",
                ]
            )

    lines.extend(
        [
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
                            "rule_id": "<one of the 6 taxonomy rule_ids>",
                            "component": "<single designator e.g. U3>",
                            "severity": "ERROR",
                            "message": "<concise factual evidence>",
                        }
                    ],
                    "answers": {},
                    "tools_used": ["<list of eprj3-lens tools used>"],
                },
                indent=2,
                ensure_ascii=False,
            ),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def prepare_v2_sandboxes(
    sandbox_root: Path = DEFAULT_SANDBOX_ROOT,
    maps_dir: Path = DEFAULT_MAPS_DIR,
    vault_root: Path = DEFAULT_VAULT_ROOT,
    tasks_file: Path = V2_TASKS_PATH,
    seed: int = 20261207,
) -> Dict[str, Any]:
    payload = json.loads(Path(tasks_file).read_text(encoding="utf-8"))
    all_tasks: List[Dict[str, Any]] = payload["tasks"]

    for d in (sandbox_root, maps_dir, vault_root):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    g1_registry: Dict[str, Any] = {}
    g1_registry_path = maps_dir / "g1_vault_registry.json"
    g1_log_path = maps_dir / "g1_proxy_log.jsonl"
    out_info: Dict[str, Any] = {}

    for g_idx, group in enumerate(("G1", "G2")):
        rng = random.Random(seed + g_idx * 101)
        shuffled = list(all_tasks)
        rng.shuffle(shuffled)

        g_dir = sandbox_root / group
        g_dir.mkdir(parents=True, exist_ok=True)

        blind_to_real: Dict[str, str] = {}
        real_to_blind: Dict[str, str] = {}
        cases_meta: List[Dict[str, Any]] = []

        for idx, task in enumerate(shuffled, start=1):
            case_id = f"HCASE-{idx:02d}"
            real_tid = task["task_id"]
            blind_to_real[case_id] = real_tid
            real_to_blind[real_tid] = case_id
            has_rev_b = "compare_board_paths" in task

            cdir = g_dir / case_id
            cdir.mkdir(parents=True, exist_ok=True)

            if SUBMISSION_SCHEMA_PATH.exists():
                shutil.copy2(SUBMISSION_SCHEMA_PATH, cdir / "output_schema.json")
            else:
                (cdir / "output_schema.json").write_text(json.dumps(OUTPUT_SCHEMA, indent=2) + "\n", encoding="utf-8")

            neutral_slug = case_id.lower().replace("-", "_")
            if group == "G1":
                vdir = vault_root / case_id
                vdir.mkdir(parents=True, exist_ok=True)
                staged_a = _stage_neutral_board(task["board_paths"], vdir / "board", f"{neutral_slug}_board")
                entry_reg: Dict[str, Any] = {
                    "vault_case_dir": str(vdir.resolve()),
                    "board": {k: str((vdir / v).resolve()) if isinstance(v, str) else v for k, v in staged_a.items()},
                }
                if has_rev_b:
                    staged_b = _stage_neutral_board(task["compare_board_paths"], vdir / "board_rev_b", f"{neutral_slug}_rev_b")
                    entry_reg["board_rev_b"] = {
                        k: str((vdir / v).resolve()) if isinstance(v, str) else v for k, v in staged_b.items()
                    }
                g1_registry[case_id] = entry_reg

                proxy_code = _LENS_G1_PROXY_TEMPLATE.format(
                    case_id=case_id,
                    registry_path=str(g1_registry_path.resolve()),
                    log_path=str(g1_log_path.resolve()),
                )
                (cdir / "lens_g1.py").write_text(proxy_code, encoding="utf-8", newline="\n")
                staged_for_prompt: Dict[str, Any] = {}
            else:
                if SKILL_SOURCE.exists():
                    shutil.copy2(SKILL_SOURCE, cdir / "SKILL.md")
                staged_for_prompt = {
                    "board": _stage_neutral_board(task["board_paths"], cdir / "board", f"{neutral_slug}_board"),
                }
                if has_rev_b:
                    staged_for_prompt["board_rev_b"] = _stage_neutral_board(
                        task["compare_board_paths"], cdir / "board_rev_b", f"{neutral_slug}_rev_b"
                    )

            prompt_md = _build_v2_prompt_md(task, case_id, group, staged_for_prompt, has_rev_b=has_rev_b)
            (cdir / "task_prompt.md").write_text(prompt_md, encoding="utf-8", newline="\n")

            cases_meta.append(
                {
                    "case_id": case_id,
                    "case_dir": str(cdir.resolve()),
                    "has_rev_b": has_rev_b,
                }
            )

        bmap_path = maps_dir / f"blind_map_{group}.json"
        bmap_path.write_text(
            json.dumps(
                {
                    "benchmark": payload.get("benchmark", "eprj3-lens-bench-v2-hard"),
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
            "cases": cases_meta,
        }

    g1_registry_path.write_text(json.dumps(g1_registry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out_info


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare isolated per-task blind sandboxes for v2-Hard.")
    parser.add_argument("--seed", type=int, default=20261207)
    args = parser.parse_args(argv)
    res = prepare_v2_sandboxes(seed=args.seed)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
