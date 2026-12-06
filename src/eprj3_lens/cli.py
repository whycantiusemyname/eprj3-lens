"""CLI entrypoint for eprj3-lens: summary, slice, view, verify, workbench, and --mcp stdio."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from .models import BBox
from .parsers import load_fab_pack, parse_eprj3
from .renderer import PRESETS, RenderOptions, generate_workbench_html, render_board_view
from .spatial import board_summary, slice_board
from .verifier import verify_board_and_fab


def _parse_bbox(raw: Optional[str]) -> Optional[BBox]:
    if not raw:
        return None
    parts = [float(x.strip()) for x in raw.split(",") if x.strip()]
    if len(parts) != 4:
        raise ValueError(f"--bbox expects 'x1,y1,x2,y2' in mm, got: {raw}")
    return (min(parts[0], parts[2]), min(parts[1], parts[3]), max(parts[0], parts[2]), max(parts[1], parts[3]))


def _cmd_summary(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    res = board_summary(board)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_slice(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    res = slice_board(
        board,
        component=args.focus,
        net=args.net,
        bbox=_parse_bbox(args.bbox),
        margin_mm=args.margin,
    )
    txt = json.dumps(res, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(txt, encoding="utf-8")
        print(json.dumps({"ok": True, "output": str(out), "counts": res["counts"]}, ensure_ascii=False))
    else:
        print(txt)
    return 0


def _cmd_view(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    fab = load_fab_pack(args.diff_gerber) if args.diff_gerber else None
    hl = [n.strip() for n in (args.highlight_nets or "").split(",") if n.strip()]
    opts = RenderOptions(
        preset=args.preset,
        focus_component=args.focus,
        focus_net=args.net,
        focus_bbox=_parse_bbox(args.bbox),
        margin_mm=args.margin,
        scale_px_per_mm=args.scale,
        highlight_nets=hl,
        dim_others=args.dim_others,
        color_by_island=args.color_by_island,
        island_layer=args.island_layer,
        diff_gerber_layer=(args.diff_layer if args.diff_gerber else None),
        show_grid=not args.no_grid,
        show_labels=not args.no_labels,
        show_legend=not args.no_legend,
        title_override=args.title,
    )
    res = render_board_view(board, opts, output_path=args.output, fab_pack=fab)
    payload = {
        "ok": True,
        "output_path": res.output_path,
        "size_px": [res.width_px, res.height_px],
        "window_bbox_mm": [round(x, 3) for x in res.window_bbox_mm],
        "scale_px_per_mm": res.scale_px_per_mm,
        "render_time_ms": res.render_time_ms,
        "focus": res.focus_label,
        "preset": res.preset,
    }
    if res.island_report is not None:
        payload["island_report"] = res.island_report
    if res.diff_stats is not None:
        payload["diff_stats"] = res.diff_stats
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    fab = (
        load_fab_pack(args.gerber, bom_path=args.bom, cpl_path=args.cpl)
        if args.gerber
        else None
    )
    report = verify_board_and_fab(
        board,
        fab_pack=fab,
        out_dir=args.out_dir,
        run_format_validate=not args.no_format_validate,
        max_hotspot_pngs=args.max_snapshots,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] != "FAIL" else 2


def _cmd_workbench(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    fab = (
        load_fab_pack(args.gerber, bom_path=args.bom, cpl_path=args.cpl)
        if args.gerber
        else None
    )
    report = None
    if not args.no_verify:
        report = verify_board_and_fab(
            board,
            fab_pack=fab,
            out_dir=None,
            run_format_validate=False,
        )
    out = generate_workbench_html(board, args.output, fab_pack=fab, verify_report=report)
    print(json.dumps({"ok": True, "workbench_html": out, "findings_embedded": len(report["findings"]) if report else 0}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="eprj3-lens",
        description="Engineer-grade visual microscope, spatial slicer & source-vs-Gerber verifier for EasyEDA Pro (.eprj3)",
    )
    p.add_argument(
        "--mcp",
        choices=["stdio"],
        default=None,
        help="Run as a lightweight Model Context Protocol (MCP) server over stdio",
    )
    sub = p.add_subparsers(dest="cmd")

    # summary
    p_sum = sub.add_parser("summary", help="Print compact board overview JSON")
    p_sum.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_sum.set_defaults(func=_cmd_summary)

    # slice
    p_sl = sub.add_parser("slice", help="Spatial on-demand semantic slice (component / net / bbox)")
    p_sl.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_sl.add_argument("--focus", help="Component designator to focus on (e.g. U1)")
    p_sl.add_argument("--net", help="Net name to slice (e.g. GND, SPI_CLK)")
    p_sl.add_argument("--bbox", help="Explicit mm bbox: x1,y1,x2,y2")
    p_sl.add_argument("--margin", type=float, default=2.0, help="Margin around focus region in mm")
    p_sl.add_argument("-o", "--output", help="Optional output JSON path")
    p_sl.set_defaults(func=_cmd_slice)

    # view
    p_v = sub.add_parser("view", help="Render offline engineer microscope PNG (100-300ms, no GUI)")
    p_v.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_v.add_argument("-o", "--output", required=True, help="Output PNG file path")
    p_v.add_argument("--preset", choices=sorted(PRESETS.keys()), default="all", help="Engineer layer preset")
    p_v.add_argument("--focus", help="Component designator to microscope-focus (e.g. U1)")
    p_v.add_argument("--net", help="Net name to focus on")
    p_v.add_argument("--bbox", help="Explicit mm bbox: x1,y1,x2,y2")
    p_v.add_argument("--margin", type=float, default=2.0, help="Focus margin in mm (default: 2.0)")
    p_v.add_argument("--scale", type=float, default=None, help="Magnification in px/mm (e.g. 140)")
    p_v.add_argument("--highlight-nets", help="Comma-separated nets to highlight (e.g. GND,VBUS,SPI_CLK)")
    p_v.add_argument("--dim-others", type=float, default=0.15, help="Opacity factor for dimmed copper (default: 0.15)")
    p_v.add_argument("--color-by-island", help="Net name for fluorescent copper island analysis (e.g. GND)")
    p_v.add_argument("--island-layer", type=int, default=2, help="Copper layer for island analysis (1=TOP, 2=BOT)")
    p_v.add_argument("--diff-gerber", help="Path to Gerber .zip or directory for Source-vs-Gerber XOR diff")
    p_v.add_argument("--diff-layer", default="GTP", help="Gerber layer role to XOR diff (GTP, GTS, GTL, GBL, GTO)")
    p_v.add_argument("--no-grid", action="store_true", help="Disable mm coordinate grid")
    p_v.add_argument("--no-labels", action="store_true", help="Disable component & pin/net labels")
    p_v.add_argument("--no-legend", action="store_true", help="Disable legend box")
    p_v.add_argument("--title", help="Custom header title")
    p_v.set_defaults(func=_cmd_view)

    # verify
    p_ver = sub.add_parser("verify", help="Cross-verify .esch2 + .epcb2 vs Gerber.zip + BOM/CPL")
    p_ver.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_ver.add_argument("--gerber", help="Path to exported Gerber .zip or directory")
    p_ver.add_argument("--bom", help="Path to BOM CSV")
    p_ver.add_argument("--cpl", help="Path to CPL (pick-and-place) CSV")
    p_ver.add_argument("--out-dir", help="Directory to write verify_report.json and hotspot PNG slices")
    p_ver.add_argument("--no-format-validate", action="store_true", help="Skip lceda-pro format validate gate")
    p_ver.add_argument("--max-snapshots", type=int, default=8, help="Max hotspot microscope PNGs to render")
    p_ver.set_defaults(func=_cmd_verify)

    # workbench
    p_wb = sub.add_parser("workbench", help="Generate interactive single-file HTML5 CAD microscope workbench")
    p_wb.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_wb.add_argument("-o", "--output", required=True, help="Output HTML path (e.g. workbench.html)")
    p_wb.add_argument("--gerber", help="Optional Gerber .zip or directory for interactive overlay")
    p_wb.add_argument("--bom", help="Optional BOM CSV")
    p_wb.add_argument("--cpl", help="Optional CPL CSV")
    p_wb.add_argument("--no-verify", action="store_true", help="Skip embedding quick verification findings")
    p_wb.set_defaults(func=_cmd_workbench)

    # mcp subcommand alias
    p_mcp = sub.add_parser("mcp", help="Run stdio MCP server")
    p_mcp.set_defaults(func=None)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.mcp == "stdio" or args.cmd == "mcp":
        from .mcp_server import run_stdio_server

        run_stdio_server()
        return 0
    if not args.cmd:
        parser.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
