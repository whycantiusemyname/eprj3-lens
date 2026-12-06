"""Anti-cheat blind sandbox exporter for eprj3-lens-bench v1.0.

Exports task sandboxes for 3 ablation groups:
  - G0 (no_lens_baseline): low-res full-board overview PNG + basic metadata only (eprj3-lens forbidden)
  - G1 (lens_text_only): eprj3-lens structured tools allowed (summary/slice/check/physics), view/render_view forbidden
  - G2 (lens_full_vision): full eprj3-lens tools including composable microscope + bundled SKILL.md

Guarantees:
  - NEVER copies benchmarks/answer_key/ or ground_truth.json
  - Neutralizes board filenames and META titles so mutation names cannot leak verdicts
  - Emits identical sandbox layout for both Agent host runs (T3 delegate_task / Codex / Claude Code) and run_api.py
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from eprj3_lens.parsers import parse_eprj3
from eprj3_lens.renderer import RenderOptions, render_board_view

BENCH_ROOT = Path(__file__).resolve().parent
REPO_ROOT = BENCH_ROOT.parent
TASKS_PATH = BENCH_ROOT / "tasks" / "tasks.json"
SUBMISSION_SCHEMA_PATH = BENCH_ROOT / "schema" / "submission.schema.json"
DEFAULT_SANDBOX_ROOT = BENCH_ROOT / ".sandbox_out"
SKILL_SOURCE = REPO_ROOT / "skills" / "eprj3-lens" / "SKILL.md"

GROUPS: Dict[str, Dict[str, Any]] = {
    "G0": {
        "name": "no_lens_baseline",
        "description": "Raw board summary + single low-res overview PNG only. All eprj3-lens CLI/MCP tools are FORBIDDEN.",
        "allowed_mcp_tools": [],
        "forbidden_mcp_tools": [
            "inspect_board_summary",
            "slice_region",
            "render_view",
            "run_checks",
            "generate_workbench",
            "analyze_physics",
        ],
    },
    "G1": {
        "name": "lens_text_only",
        "description": "Structured read-only eprj3-lens tools allowed (summary, slice, check, physics). Visual rendering (view/render_view/workbench) is FORBIDDEN.",
        "allowed_mcp_tools": [
            "inspect_board_summary",
            "slice_region",
            "run_checks",
            "analyze_physics",
        ],
        "forbidden_mcp_tools": [
            "render_view",
            "generate_workbench",
        ],
    },
    "G2": {
        "name": "lens_full_vision",
        "description": "Full eprj3-lens suite allowed including composable visual microscope (render_view / view) and bundled SKILL.md.",
        "allowed_mcp_tools": [
            "inspect_board_summary",
            "slice_region",
            "render_view",
            "run_checks",
            "generate_workbench",
            "analyze_physics",
        ],
        "forbidden_mcp_tools": [],
    },
}

OUTPUT_SCHEMA: Dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "eprj3-lens-bench Submission",
    "type": "object",
    "required": ["task_id", "board_verdict", "findings", "answers", "tools_used"],
    "properties": {
        "task_id": {"type": "string"},
        "board_verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["rule_id"],
                "properties": {
                    "rule_id": {"type": "string"},
                    "component": {"type": "string"},
                    "severity": {"type": "string", "enum": ["ERROR", "WARNING", "INFO"]},
                    "message": {"type": "string"},
                },
            },
        },
        "answers": {"type": "object"},
        "tools_used": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
}


def _sanitize_record_stream_titles(src_file: Path, dst_file: Path, neutral_title: str) -> None:
    """Copy an .epcb2/.esch2 file while replacing identifying META title/board/uuid hints."""
    text = src_file.read_text(encoding="utf-8")
    out_lines: List[str] = []
    for line in text.splitlines():
        if '"type":"META"' in line and "||" in line:
            head_s, rest = line.split("||", 1)
            body_s = rest.rstrip("|")
            try:
                body = json.loads(body_s)
                if isinstance(body, dict) and "title" in body:
                    # Only neutralize PCB/SCH_PAGE meta titles, keep footprint titles intact
                    if "board" in body or "schematic" in body:
                        body["title"] = neutral_title
                        if "board" in body:
                            body["board"] = f"brd_{neutral_title}"
                        if "schematic" in body:
                            body["schematic"] = f"s_{neutral_title}"
                        line = f"{head_s}||{json.dumps(body, separators=(',', ':'), ensure_ascii=False)}|"
            except json.JSONDecodeError:
                pass
        out_lines.append(line)
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    with dst_file.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out_lines) + "\n")


def _stage_neutral_board(src_paths: Dict[str, str], dst_root: Path, neutral_name: str) -> Dict[str, str]:
    """Copy a board (including all multi-page schematics in its board sch/ folder) and fab pack with neutral names."""
    proj_dir = dst_root / neutral_name
    pcb_dir = proj_dir / "pcb"
    sch_dir = proj_dir / "sch" / neutral_name
    fab_dir = dst_root / "fab"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    sch_dir.mkdir(parents=True, exist_ok=True)
    fab_dir.mkdir(parents=True, exist_ok=True)

    (proj_dir / f"{neutral_name}.eprj3").write_text(
        json.dumps({"name": neutral_name, "format": "folder", "pcb_count": 1, "boards": []}, indent=2),
        encoding="utf-8",
    )
    (proj_dir / "project2.json").write_text(
        json.dumps({"title": neutral_name, "editorVersion": "4.1.117"}, indent=2),
        encoding="utf-8",
    )

    epcb_dst = pcb_dir / f"{neutral_name}.epcb2"
    _sanitize_record_stream_titles(BENCH_ROOT / src_paths["epcb"], epcb_dst, neutral_name)

    src_esch = BENCH_ROOT / src_paths["esch"]
    sibling_eschs = sorted(src_esch.parent.glob("*.esch2")) if src_esch.parent.is_dir() else []
    if src_esch.is_file() and src_esch.suffix.lower() == ".esch2":
        ordered_eschs = [src_esch] + [p for p in sibling_eschs if p.resolve() != src_esch.resolve()]
    else:
        ordered_eschs = sibling_eschs

    esch_dst = sch_dir / f"{neutral_name}_S01.esch2"
    if ordered_eschs:
        for idx, sfile in enumerate(ordered_eschs, start=1):
            dst_s = sch_dir / f"{neutral_name}_S{idx:02d}.esch2"
            _sanitize_record_stream_titles(sfile, dst_s, f"{neutral_name}_S{idx:02d}")
    else:
        _sanitize_record_stream_titles(src_esch, esch_dst, f"{neutral_name}_S01")

    gerber_dst = fab_dir / "Gerber.zip"
    bom_dst = fab_dir / "BOM.csv"
    cpl_dst = fab_dir / "CPL.csv"
    shutil.copy2(BENCH_ROOT / src_paths["gerber_zip"], gerber_dst)
    shutil.copy2(BENCH_ROOT / src_paths["bom"], bom_dst)
    shutil.copy2(BENCH_ROOT / src_paths["cpl"], cpl_dst)

    return {
        "project_dir": proj_dir.relative_to(dst_root.parent).as_posix(),
        "epcb": epcb_dst.relative_to(dst_root.parent).as_posix(),
        "esch": esch_dst.relative_to(dst_root.parent).as_posix(),
        "sch_page_count": len(ordered_eschs) if ordered_eschs else 1,
        "gerber_zip": gerber_dst.relative_to(dst_root.parent).as_posix(),
        "bom": bom_dst.relative_to(dst_root.parent).as_posix(),
        "cpl": cpl_dst.relative_to(dst_root.parent).as_posix(),
    }


def _emit_g0_baseline_artifacts(
    staged_proj_dir: Path,
    out_dir: Path,
    prefix: str = "board",
    display_id: str = "CASE",
) -> Dict[str, str]:
    """Create the G0 baseline raw metadata JSON + low-resolution full-board overview PNG with neutral title."""
    board = parse_eprj3(staged_proj_dir)
    x0, y0, x1, y1 = board.bbox
    raw_meta = {
        "board_size_mm": [round(x1 - x0, 2), round(y1 - y0, 2)],
        "component_count": len(board.components),
        "components": sorted(
            [
                {
                    "designator": c.designator,
                    "device": c.device_name,
                    "side": "BOTTOM" if c.layer_id == 2 else "TOP",
                    "xy_mm": [round(c.x, 2), round(c.y, 2)],
                    "angle": c.angle,
                }
                for c in board.components.values()
            ],
            key=lambda item: item["designator"],
        ),
        "nets": sorted(board.nets),
        "track_count": len(board.tracks),
        "via_count": len(board.vias),
        "pour_count": len(board.pours),
    }
    meta_path = out_dir / f"{prefix}_raw_summary.json"
    meta_path.write_text(json.dumps(raw_meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    png_path = out_dir / f"{prefix}_overview_lowres.png"
    render_board_view(
        board,
        RenderOptions(
            preset="all",
            scale_px_per_mm=16.0,
            margin_mm=1.5,
            title_override=f"{display_id} ({prefix}) | Overview",
        ),
        output_path=png_path,
    )
    return {
        "raw_summary": meta_path.name,
        "overview_lowres_png": png_path.name,
    }


def _build_task_prompt_md(
    task: Dict[str, Any],
    display_id: str,
    group: str,
    staged: Dict[str, Any],
    g0_files: Optional[Dict[str, Any]] = None,
) -> str:
    ginfo = GROUPS[group]
    lines = [
        f"# Benchmark Task `{display_id}` (Group `{group}` — `{ginfo['name']}`)",
        "",
        f"## Ablation Rules (`{group}`)",
        f"- {ginfo['description']}",
    ]
    if ginfo["allowed_mcp_tools"]:
        lines.append(f"- **Allowed `eprj3-lens` tools**: `{', '.join(ginfo['allowed_mcp_tools'])}`")
    if ginfo["forbidden_mcp_tools"]:
        lines.append(f"- **FORBIDDEN tools**: `{', '.join(ginfo['forbidden_mcp_tools'])}` (using forbidden tools fails evidence grounding!)")
    if group == "G2":
        lines.append("- Review playbook available at `../../SKILL.md`.")

    lines.extend(
        [
            "",
            "## Common Evaluation Conventions",
            "- **Physics defaults**: Use standard `eprj3-lens` defaults (FR4 `1.6 mm` thickness, `20 µm` via plating, default mesh resolution `0.15/0.20 mm`, default source/load port inference, and default IPC-2152 thermal/IR thresholds).",
            "- **Answer formatting**: Provide numeric fields as plain JSON numbers without unit strings (e.g. `18.42`, not `\"18.42 mm\"`); provide pin numbers as plain identifiers without prefixes (e.g. `\"1\"`, not `\"Pin 1\"`).",
            "- **Scoped sign-off exclusions**: Thermal vias inside exposed power/EPAD pads, silkscreen over tented vias, and board-level legacy `file.format_validate` schema warnings are NOT counted as scoped component `ERROR` defects.",
            "",
            "## Files in This Task Sandbox",
        ]
    )
    if group == "G0" and g0_files:
        lines.append(f"- Baseline low-res overview image: `{g0_files['board']['overview_lowres_png']}`")
        lines.append(f"- Baseline raw summary JSON: `{g0_files['board']['raw_summary']}`")
        if "board_rev_b" in g0_files:
            lines.append(f"- Revision B low-res overview image: `{g0_files['board_rev_b']['overview_lowres_png']}`")
            lines.append(f"- Revision B raw summary JSON: `{g0_files['board_rev_b']['raw_summary']}`")
    else:
        lines.extend(
            [
                f"- Primary board project: `{staged['board']['project_dir']}`",
                f"- Gerber pack: `{staged['board']['gerber_zip']}`",
                f"- BOM: `{staged['board']['bom']}`",
                f"- CPL: `{staged['board']['cpl']}`",
            ]
        )
        if "board_rev_b" in staged:
            lines.extend(
                [
                    f"- Comparison board (Revision B): `{staged['board_rev_b']['project_dir']}`",
                    f"- Revision B Gerber pack: `{staged['board_rev_b']['gerber_zip']}`",
                ]
            )

    lines.extend(
        [
            "",
            "## Task Instructions",
            f"- Target Profile (when running checks): `{task['profile']}`",
            "",
            task["prompt"],
            "",
            "## Required `answers` Fields",
        ]
    )
    for k, desc in task.get("expected_answer_fields", {}).items():
        lines.append(f"- `{k}`: {desc}")

    lines.extend(
        [
            "",
            "## Required JSON Output Format",
            "Return ONLY a valid JSON object conforming to `../../output_schema.json`:",
            "```json",
            json.dumps(
                {
                    "task_id": display_id,
                    "board_verdict": "PASS | FAIL",
                    "findings": [{"rule_id": "...", "component": "...", "severity": "ERROR", "message": "..."}],
                    "answers": {k: "<value>" for k in task.get("expected_answer_fields", {})},
                    "tools_used": ["<list of tools invoked>"],
                },
                indent=2,
                ensure_ascii=False,
            ),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def prepare_sandbox(
    group: str = "G2",
    out_dir: Optional[Path] = None,
    task_ids: Optional[Sequence[str]] = None,
    tasks_file: Path = TASKS_PATH,
    blind_ids: bool = True,
    blind_map_out: Optional[Path] = None,
) -> Path:
    """Export an isolated, anti-cheat blind sandbox for the requested ablation group.

    Anti-cheat guarantees:
      - NEVER copies answer_key/ or ground_truth.json
      - Strips `title` and `tier` from manifest.json
      - Replaces task IDs with neutral `CASE-01`..`CASE-NN` inside the sandbox and writes
        `blind_id_map.json` OUTSIDE the sandbox root for `benchmarks/grade.py --blind-map`
      - For G0, deletes raw `board/` and `board_rev_b/` folders after emitting low-res overview + summary
    """
    group = group.upper()
    if group not in GROUPS:
        raise ValueError(f"Unsupported group '{group}'. Choose from {list(GROUPS)}.")

    payload = json.loads(Path(tasks_file).read_text(encoding="utf-8"))
    all_tasks: List[Dict[str, Any]] = payload["tasks"]
    if task_ids:
        wanted = {t.strip().upper() for t in task_ids if t.strip()}
        selected = [t for t in all_tasks if t["task_id"].upper() in wanted]
        if not selected:
            raise ValueError(f"No tasks matched filter: {sorted(wanted)}")
    else:
        selected = all_tasks

    target = Path(out_dir).resolve() if out_dir else (DEFAULT_SANDBOX_ROOT / group).resolve()
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    if SUBMISSION_SCHEMA_PATH.exists():
        shutil.copy2(SUBMISSION_SCHEMA_PATH, target / "output_schema.json")
    else:
        (target / "output_schema.json").write_text(json.dumps(OUTPUT_SCHEMA, indent=2) + "\n", encoding="utf-8")
    if group == "G2" and SKILL_SOURCE.exists():
        shutil.copy2(SKILL_SOURCE, target / "SKILL.md")

    manifest_tasks: List[Dict[str, Any]] = []
    blind_to_real: Dict[str, str] = {}
    real_to_blind: Dict[str, str] = {}

    for idx, task in enumerate(selected, start=1):
        real_tid = task["task_id"]
        display_id = f"CASE-{idx:02d}" if blind_ids else real_tid
        blind_to_real[display_id] = real_tid
        real_to_blind[real_tid] = display_id

        tdir = target / "tasks" / display_id
        tdir.mkdir(parents=True, exist_ok=True)

        neutral_slug = display_id.lower().replace("-", "_")
        staged: Dict[str, Any] = {
            "board": _stage_neutral_board(task["board_paths"], tdir / "board", f"{neutral_slug}_board"),
        }
        if "compare_board_paths" in task:
            staged["board_rev_b"] = _stage_neutral_board(
                task["compare_board_paths"], tdir / "board_rev_b", f"{neutral_slug}_rev_b"
            )

        g0_files: Optional[Dict[str, Any]] = None
        if group == "G0":
            g0_files = {
                "board": _emit_g0_baseline_artifacts(
                    tdir / staged["board"]["project_dir"], tdir, prefix="board", display_id=display_id
                ),
            }
            if "board_rev_b" in staged:
                g0_files["board_rev_b"] = _emit_g0_baseline_artifacts(
                    tdir / staged["board_rev_b"]["project_dir"], tdir, prefix="board_rev_b", display_id=display_id
                )
            # Remove raw source/fab directories in G0 so host agents cannot grep raw .epcb2/CPL.csv
            shutil.rmtree(tdir / "board", ignore_errors=True)
            shutil.rmtree(tdir / "board_rev_b", ignore_errors=True)

        prompt_md = _build_task_prompt_md(task, display_id, group, staged, g0_files=g0_files)
        (tdir / "task_prompt.md").write_text(prompt_md, encoding="utf-8")

        manifest_tasks.append(
            {
                "task_id": display_id,
                "profile": task["profile"],
                "task_dir": f"tasks/{display_id}",
                "prompt_file": f"tasks/{display_id}/task_prompt.md",
                "board": None if group == "G0" else staged["board"],
                "board_rev_b": None if group == "G0" else staged.get("board_rev_b"),
                "g0_artifacts": g0_files,
                "expected_answer_fields": task["expected_answer_fields"],
            }
        )

    manifest = {
        "benchmark": payload.get("benchmark", "eprj3-lens-bench"),
        "version": payload.get("version", "1.0"),
        "group": group,
        "group_name": GROUPS[group]["name"],
        "allowed_mcp_tools": GROUPS[group]["allowed_mcp_tools"],
        "forbidden_mcp_tools": GROUPS[group]["forbidden_mcp_tools"],
        "output_schema": "output_schema.json",
        "skill_file": "SKILL.md" if group == "G2" else None,
        "task_count": len(manifest_tasks),
        "tasks": manifest_tasks,
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Write blind ID map strictly OUTSIDE the sandbox directory
    map_path = Path(blind_map_out).resolve() if blind_map_out else (target.parent / f"{target.name}_blind_id_map.json")
    map_path.parent.mkdir(parents=True, exist_ok=True)
    map_path.write_text(
        json.dumps(
            {
                "benchmark": payload.get("benchmark", "eprj3-lens-bench"),
                "group": group,
                "sandbox_dir": str(target),
                "blind_to_real": blind_to_real,
                "real_to_blind": real_to_blind,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return target


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Export anti-cheat blind sandboxes for eprj3-lens-bench v1.0.")
    parser.add_argument("--group", choices=["G0", "G1", "G2", "ALL"], default="ALL", help="Ablation group to export.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (defaults to benchmarks/.sandbox_out/<group>).")
    parser.add_argument("--tasks-file", type=Path, default=TASKS_PATH, help="Task definition JSON file (e.g. benchmarks/tasks/real_tasks.json).")
    parser.add_argument("--tasks", type=str, default=None, help="Comma-separated real task IDs to include.")
    parser.add_argument("--blind-map-out", type=Path, default=None, help="Optional path outside sandbox to save blind_id_map.json.")
    parser.add_argument("--no-blind-ids", action="store_true", help="Keep original task IDs (for local debugging only).")
    args = parser.parse_args(argv)

    task_list = [s.strip() for s in args.tasks.split(",")] if args.tasks else None
    groups = ["G0", "G1", "G2"] if args.group == "ALL" else [args.group]
    exported: Dict[str, str] = {}
    for g in groups:
        dst = (args.out_dir / g) if (args.out_dir and len(groups) > 1) else args.out_dir
        bmap = args.blind_map_out if (args.blind_map_out and len(groups) == 1) else None
        out = prepare_sandbox(
            group=g,
            out_dir=dst,
            task_ids=task_list,
            tasks_file=args.tasks_file,
            blind_ids=not args.no_blind_ids,
            blind_map_out=bmap,
        )
        exported[g] = str(out)
    print(json.dumps({"exported": exported}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
