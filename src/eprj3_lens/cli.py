"""CLI entrypoint for eprj3-lens: summary, slice, view, verify, workbench, physics, and --mcp stdio."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import BBox
from .parsers import load_fab_pack, parse_eprj3
from .physics import (
    RailConfig,
    ReturnPathSpec,
    StackupConfig,
    analyze_return_path,
    apply_physics_autofix,
    auto_detect_signal_and_ref_layers,
    evaluate_all_decoupling_loops,
    infer_rail_ports,
    solve_rail_ir_drop,
    sweep_copper_weights,
)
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
        overlay=args.overlay,
        overlay_net=args.overlay_net or args.net,
        overlay_current_a=args.current,
        overlay_voltage_v=args.voltage,
        overlay_copper=args.copper,
        overlay_substrate=args.substrate,
        overlay_source=args.source,
        overlay_sink=args.sink,
        overlay_ref_net=args.ref_net,
        overlay_signal_layer=args.signal_layer,
        overlay_ref_layer=args.ref_layer,
        overlay_grid_pitch_mm=args.pitch,
        show_grid=not args.no_grid,
        show_labels=not args.no_labels,
        show_legend=not args.no_legend,
        title_override=args.title,
    )
    res = render_board_view(board, opts, output_path=args.output, fab_pack=fab)
    payload: Dict[str, Any] = {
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
    if res.physics_report is not None:
        payload["physics_report"] = res.physics_report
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
    ir_res = None
    if args.ir_net:
        stackup = StackupConfig.from_copper(copper=args.copper, substrate=args.substrate)
        ports = infer_rail_ports(board, args.ir_net, nominal_voltage_v=args.voltage, current_a=args.current)
        ir_res = solve_rail_ir_drop(board, RailConfig(net_name=args.ir_net, nominal_voltage_v=args.voltage, ports=ports), stackup)

    rp_res = None
    if args.return_signal:
        sl, rl = auto_detect_signal_and_ref_layers(board, args.return_signal, args.ref_net)
        rp_res = analyze_return_path(board, ReturnPathSpec(signal_net=args.return_signal, reference_net=args.ref_net, signal_layer=sl, reference_layer=rl))

    out = generate_workbench_html(
        board,
        args.output,
        fab_pack=fab,
        verify_report=report,
        ir_result=ir_res,
        return_path_result=rp_res,
    )
    print(
        json.dumps(
            {
                "ok": True,
                "workbench_html": out,
                "findings_embedded": len(report["findings"]) if report else 0,
                "ir_embedded": ir_res.net_name if ir_res else None,
                "return_path_embedded": rp_res.signal_net if rp_res else None,
            },
            ensure_ascii=False,
        )
    )
    return 0


# ---------------------------------------------------------------------------
# Physics subcommands: ir-drop / return-path / decoupling / sweep-copper / autofix
# ---------------------------------------------------------------------------

def _cmd_physics_ir_drop(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    stackup = StackupConfig.from_copper(
        copper=args.copper,
        substrate=args.substrate,
        board_thickness_mm=args.board_thickness,
        grid_pitch_mm=args.pitch,
    )
    ports = infer_rail_ports(
        board,
        net_name=args.net,
        nominal_voltage_v=args.voltage,
        current_a=args.current,
        source_spec=args.source,
        sink_spec=args.sink,
    )
    rail = RailConfig(
        net_name=args.net,
        nominal_voltage_v=args.voltage,
        ports=ports,
        max_ir_drop_mv=args.max_drop_mv,
    )
    res = solve_rail_ir_drop(board, rail, stackup)
    payload = res.to_summary_dict()
    if args.output:
        r = render_board_view(
            board,
            RenderOptions(overlay="ir_drop", margin_mm=1.8),
            output_path=args.output,
            ir_result=res,
        )
        payload["overlay_png"] = r.output_path
        payload["render_time_ms"] = r.render_time_ms
    if args.json_out:
        jp = Path(args.json_out)
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if res.severity != "BLOCKER" else 2


def _cmd_physics_return_path(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    auto_sl, auto_rl = auto_detect_signal_and_ref_layers(board, args.signal, args.ref)
    sl = args.signal_layer if args.signal_layer is not None else auto_sl
    rl = args.ref_layer if args.ref_layer is not None else auto_rl
    spec = ReturnPathSpec(
        signal_net=args.signal,
        reference_net=args.ref,
        signal_layer=sl,
        reference_layer=rl,
    )
    res = analyze_return_path(board, spec, pitch_mm=args.pitch)
    payload = res.to_summary_dict()
    if args.output:
        r = render_board_view(
            board,
            RenderOptions(overlay="return_path", margin_mm=1.8),
            output_path=args.output,
            return_path_result=res,
        )
        payload["overlay_png"] = r.output_path
        payload["render_time_ms"] = r.render_time_ms
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if res.severity != "BLOCKER" else 2


def _cmd_physics_decoupling(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    stackup = StackupConfig.from_copper(
        copper=args.copper,
        substrate=args.substrate,
        board_thickness_mm=args.board_thickness,
    )
    results = evaluate_all_decoupling_loops(board, stackup)
    payload = {
        "board_title": board.title,
        "count": len(results),
        "decoupling_loops": [r.to_summary_dict() for r in results],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_physics_sweep_copper(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    ports = infer_rail_ports(
        board,
        net_name=args.net,
        nominal_voltage_v=args.voltage,
        current_a=args.current,
        source_spec=args.source,
        sink_spec=args.sink,
    )
    rail = RailConfig(
        net_name=args.net,
        nominal_voltage_v=args.voltage,
        ports=ports,
        max_ir_drop_mv=args.max_drop_mv,
    )
    base_stackup = StackupConfig.from_copper(copper="1oz", grid_pitch_mm=args.pitch)
    specs = tuple(s.strip() for s in args.coppers.split(",") if s.strip())
    rows = sweep_copper_weights(board, rail, copper_specs=specs, base_stackup=base_stackup)
    out_summary = []
    out_dir = Path(args.out_dir) if args.out_dir else None
    for row in rows:
        item = {k: v for k, v in row.items() if k != "result"}
        if out_dir is not None:
            safe_spec = row["spec"].replace("/", "_")
            png_p = out_dir / f"ir_drop_{args.net}_{safe_spec}.png"
            render_board_view(
                board,
                RenderOptions(overlay="ir_drop", margin_mm=1.8),
                output_path=png_p,
                ir_result=row["result"],
            )
            item["overlay_png"] = str(png_p)
        out_summary.append(item)
    payload = {"board_title": board.title, "net": args.net, "current_a": args.current, "sweep": out_summary}
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "copper_sweep.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_physics_autofix(args: argparse.Namespace) -> int:
    board_before = parse_eprj3(args.project)
    stackup = StackupConfig.from_copper(
        copper=args.copper,
        substrate=args.substrate,
        board_thickness_mm=args.board_thickness,
        grid_pitch_mm=args.pitch,
    )
    ir_before = None
    rail = None
    if args.net:
        ports = infer_rail_ports(
            board_before,
            net_name=args.net,
            nominal_voltage_v=args.voltage,
            current_a=args.current,
            source_spec=args.source,
            sink_spec=args.sink,
        )
        rail = RailConfig(net_name=args.net, nominal_voltage_v=args.voltage, ports=ports)
        ir_before = solve_rail_ir_drop(board_before, rail, stackup)

    rp_before = None
    rp_spec = None
    if args.signal:
        auto_sl, auto_rl = auto_detect_signal_and_ref_layers(board_before, args.signal, args.ref)
        sl = args.signal_layer if args.signal_layer is not None else auto_sl
        rl = args.ref_layer if args.ref_layer is not None else auto_rl
        rp_spec = ReturnPathSpec(signal_net=args.signal, reference_net=args.ref, signal_layer=sl, reference_layer=rl)
        rp_before = analyze_return_path(board_before, rp_spec, pitch_mm=max(args.pitch, 0.20))

    out_dir = Path(args.out_dir) if args.out_dir else Path(board_before.epcb_path).parent / "_autofix_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    fixed_epcb = Path(args.out_epcb2) if args.out_epcb2 else (out_dir / f"{Path(board_before.epcb_path).stem}_fixed.epcb2")

    fix_res = apply_physics_autofix(
        board_before,
        output_epcb2_path=fixed_epcb,
        stackup=stackup,
        rail_results=[ir_before] if ir_before else None,
        return_path_results=[rp_before] if rp_before else None,
        target_delta_t_c=args.target_dt,
        run_validate=not args.no_format_validate,
    )

    # Re-solve on fixed .epcb2 to quantify before/after improvement!
    board_after = parse_eprj3(fixed_epcb)
    ir_after = solve_rail_ir_drop(board_after, rail, stackup) if rail is not None else None
    rp_after = analyze_return_path(board_after, rp_spec, pitch_mm=max(args.pitch, 0.20)) if rp_spec is not None else None

    artifacts: List[str] = [str(fixed_epcb)]
    if ir_before and ir_after:
        p1 = out_dir / f"before_ir_{args.net}.png"
        p2 = out_dir / f"after_ir_{args.net}.png"
        render_board_view(board_before, RenderOptions(overlay="ir_drop", margin_mm=1.8, title_override=f"BEFORE Autofix — {args.net}"), output_path=p1, ir_result=ir_before)
        render_board_view(board_after, RenderOptions(overlay="ir_drop", margin_mm=1.8, title_override=f"AFTER Autofix — {args.net}"), output_path=p2, ir_result=ir_after)
        artifacts.extend([str(p1), str(p2)])
    if rp_before and rp_after:
        p1 = out_dir / f"before_return_{args.signal}.png"
        p2 = out_dir / f"after_return_{args.signal}.png"
        render_board_view(board_before, RenderOptions(overlay="return_path", margin_mm=1.8, title_override=f"BEFORE Autofix Return — {args.signal}"), output_path=p1, return_path_result=rp_before)
        render_board_view(board_after, RenderOptions(overlay="return_path", margin_mm=1.8, title_override=f"AFTER Autofix Return — {args.signal}"), output_path=p2, return_path_result=rp_after)
        artifacts.extend([str(p1), str(p2)])

    payload = {
        "fixed_epcb2_path": fix_res["fixed_epcb2_path"],
        "validation": fix_res["validation"],
        "action_count": fix_res["action_count"],
        "actions": fix_res["actions"],
        "before_ir": ir_before.to_summary_dict() if ir_before else None,
        "after_ir": ir_after.to_summary_dict() if ir_after else None,
        "before_return_path": rp_before.to_summary_dict() if rp_before else None,
        "after_return_path": rp_after.to_summary_dict() if rp_after else None,
        "artifacts": artifacts,
    }
    (out_dir / "autofix_summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="eprj3-lens",
        description="Engineer-grade visual microscope, spatial slicer, source-vs-Gerber verifier & 2D physics thermal camera for EasyEDA Pro (.eprj3)",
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
    p_v = sub.add_parser("view", help="Render offline engineer microscope & physics overlay PNG (no GUI)")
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
    # Physics overlays directly on `view`
    p_v.add_argument("--overlay", choices=["ir_drop", "return_path"], default=None, help="Overlay 2D physics heatmap (ir_drop) or geodesic return path (return_path)")
    p_v.add_argument("--overlay-net", help="Target net for --overlay (power rail for ir_drop, signal net for return_path)")
    p_v.add_argument("--current", type=float, default=1.5, help="Load current in Amps for --overlay ir_drop (default: 1.5)")
    p_v.add_argument("--voltage", type=float, default=5.0, help="Nominal rail voltage in Volts for --overlay ir_drop (default: 5.0)")
    p_v.add_argument("--copper", default="1oz", help="Copper thickness (1/3oz, 1/2oz, 1oz, 2oz, or um)")
    p_v.add_argument("--substrate", choices=["FR4", "FPC_PI"], default="FR4", help="Board substrate for IPC-2152 thermal model")
    p_v.add_argument("--source", help="Source port (designator e.g. J1 or x,y mm)")
    p_v.add_argument("--sink", help="Sink port (designator e.g. U1 or x,y mm)")
    p_v.add_argument("--ref-net", default="GND", help="Reference ground net for --overlay return_path (default: GND)")
    p_v.add_argument("--signal-layer", type=int, default=None, help="Signal layer override for --overlay return_path")
    p_v.add_argument("--ref-layer", type=int, default=None, help="Reference plane layer override for --overlay return_path")
    p_v.add_argument("--pitch", type=float, default=0.15, help="2D physics solver grid pitch in mm (default: 0.15)")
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
    p_wb = sub.add_parser("workbench", help="Generate interactive single-file HTML5 CAD microscope + physics workbench")
    p_wb.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_wb.add_argument("-o", "--output", required=True, help="Output HTML path (e.g. workbench.html)")
    p_wb.add_argument("--gerber", help="Optional Gerber .zip or directory for interactive overlay")
    p_wb.add_argument("--bom", help="Optional BOM CSV")
    p_wb.add_argument("--cpl", help="Optional CPL CSV")
    p_wb.add_argument("--ir-net", help="Optional power rail net to solve & embed 2D IR-drop thermal layer")
    p_wb.add_argument("--current", type=float, default=1.5, help="Current (A) for embedded IR-drop layer")
    p_wb.add_argument("--voltage", type=float, default=5.0, help="Voltage (V) for embedded IR-drop layer")
    p_wb.add_argument("--copper", default="1oz", help="Copper thickness for embedded IR-drop layer")
    p_wb.add_argument("--substrate", choices=["FR4", "FPC_PI"], default="FR4")
    p_wb.add_argument("--return-signal", help="Optional signal net to solve & embed geodesic return-path layer")
    p_wb.add_argument("--ref-net", default="GND", help="Reference net for embedded return-path layer")
    p_wb.add_argument("--no-verify", action="store_true", help="Skip embedding quick verification findings")
    p_wb.set_defaults(func=_cmd_workbench)

    # physics command group
    p_phy = sub.add_parser("physics", help="2D quasi-static DC IR-Drop, IPC-2152 thermal, return-path, decoupling & autofix")
    phy_sub = p_phy.add_subparsers(dest="physics_cmd", required=True)

    # physics ir-drop
    p_ir = phy_sub.add_parser("ir-drop", help="Solve 2D copper DC IR-drop, current density & IPC-2152 thermal rise")
    p_ir.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_ir.add_argument("--net", required=True, help="Power rail net name (e.g. VBUS, +3V3, GND)")
    p_ir.add_argument("--current", type=float, default=1.5, help="Load sink current in Amps (default: 1.5)")
    p_ir.add_argument("--voltage", type=float, default=5.0, help="Nominal rail voltage in Volts (default: 5.0)")
    p_ir.add_argument("--copper", default="1oz", help="Copper thickness: 1/3oz, 1/2oz, 1oz, 2oz, or um")
    p_ir.add_argument("--substrate", choices=["FR4", "FPC_PI"], default="FR4")
    p_ir.add_argument("--board-thickness", type=float, default=None, help="Board thickness mm (default 1.6 FR4 / 0.15 FPC)")
    p_ir.add_argument("--source", help="Voltage source port (designator e.g. J1 or x,y mm)")
    p_ir.add_argument("--sink", help="Current sink port (designator e.g. U1 or x,y mm)")
    p_ir.add_argument("--max-drop-mv", type=float, default=50.0, help="IR-drop budget threshold in mV")
    p_ir.add_argument("--pitch", type=float, default=0.15, help="Grid pitch in mm (default: 0.15)")
    p_ir.add_argument("-o", "--output", help="Optional output PNG path for thermal overlay")
    p_ir.add_argument("--json-out", help="Optional JSON metrics output path")
    p_ir.set_defaults(func=_cmd_physics_ir_drop)

    # physics return-path
    p_rp = phy_sub.add_parser("return-path", help="Detect reference plane splits & compute 8-neighbor Dijkstra geodesic detour")
    p_rp.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_rp.add_argument("--signal", required=True, help="Signal net name (e.g. SPI_CLK, CLK_100M)")
    p_rp.add_argument("--ref", default="GND", help="Reference ground net (default: GND)")
    p_rp.add_argument("--signal-layer", type=int, default=None, help="Signal layer ID (auto-detected if omitted)")
    p_rp.add_argument("--ref-layer", type=int, default=None, help="Reference layer ID (auto-detected if omitted)")
    p_rp.add_argument("--pitch", type=float, default=0.20, help="Grid pitch in mm (default: 0.20)")
    p_rp.add_argument("-o", "--output", help="Optional output PNG path for return-path overlay")
    p_rp.set_defaults(func=_cmd_physics_return_path)

    # physics decoupling
    p_dc = phy_sub.add_parser("decoupling", help="Evaluate IC-to-decoupling-cap 3D copper loop length & inductance")
    p_dc.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_dc.add_argument("--copper", default="1oz")
    p_dc.add_argument("--substrate", choices=["FR4", "FPC_PI"], default="FR4")
    p_dc.add_argument("--board-thickness", type=float, default=None)
    p_dc.set_defaults(func=_cmd_physics_decoupling)

    # physics sweep-copper
    p_sw = phy_sub.add_parser("sweep-copper", help="Sweep 1/3oz, 1/2oz, 1oz, 2oz copper thickness sensitivity on a power rail")
    p_sw.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_sw.add_argument("--net", required=True, help="Power rail net name")
    p_sw.add_argument("--current", type=float, default=1.5)
    p_sw.add_argument("--voltage", type=float, default=5.0)
    p_sw.add_argument("--coppers", default="1/3oz,1/2oz,1oz,2oz", help="Comma-separated copper specs")
    p_sw.add_argument("--source", help="Optional source port")
    p_sw.add_argument("--sink", help="Optional sink port")
    p_sw.add_argument("--max-drop-mv", type=float, default=50.0)
    p_sw.add_argument("--pitch", type=float, default=0.15)
    p_sw.add_argument("--out-dir", help="Optional output directory for sweep JSON & PNG overlays")
    p_sw.set_defaults(func=_cmd_physics_sweep_copper)

    # physics autofix
    p_af = phy_sub.add_parser("autofix", help="Surgical .epcb2 autofix (widen hot traces, add parallel vias, bridge GND splits) + format validate")
    p_af.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_af.add_argument("--net", help="Power rail net to solve and fix")
    p_af.add_argument("--current", type=float, default=1.5)
    p_af.add_argument("--voltage", type=float, default=5.0)
    p_af.add_argument("--copper", default="1oz")
    p_af.add_argument("--substrate", choices=["FR4", "FPC_PI"], default="FR4")
    p_af.add_argument("--board-thickness", type=float, default=None)
    p_af.add_argument("--source", help="Optional source port")
    p_af.add_argument("--sink", help="Optional sink port")
    p_af.add_argument("--signal", help="Optional high-speed signal net to check/bridge reference split")
    p_af.add_argument("--ref", default="GND")
    p_af.add_argument("--signal-layer", type=int, default=None)
    p_af.add_argument("--ref-layer", type=int, default=None)
    p_af.add_argument("--target-dt", type=float, default=8.0, help="Target max IPC-2152 ΔT in °C (default: 8.0)")
    p_af.add_argument("--pitch", type=float, default=0.15)
    p_af.add_argument("--out-epcb2", help="Output path for fixed .epcb2 (never overwrites source unless explicitly given)")
    p_af.add_argument("--out-dir", help="Directory for before/after PNGs & autofix_summary.json")
    p_af.add_argument("--no-format-validate", action="store_true")
    p_af.set_defaults(func=_cmd_physics_autofix)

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
