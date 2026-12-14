"""100% Read-Only CLI for eprj3-lens: summary, slice, view, check (verify), diff, workbench, physics, --mcp stdio."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .diff import diff_revisions, summarize_diff_report
from .models import BBox, BoardModel, FabPack
from .parsers import load_fab_pack, parse_eprj3
from .physics import (
    RailConfig,
    ReturnPathSpec,
    StackupConfig,
    analyze_return_path,
    auto_detect_signal_and_ref_layers,
    evaluate_all_decoupling_loops,
    infer_rail_ports,
    solve_rail_ir_drop,
    sweep_copper_weights,
)
from .renderer import (
    PRESETS,
    VALID_FOCUS_GROUPS,
    ContactSheetOptions,
    RenderOptions,
    generate_workbench_html,
    render_board_view,
    render_contact_sheet,
)
from .rules import (
    DEFAULT_REGISTRY,
    list_builtin_profiles,
    load_external_rules,
    load_profile,
    parse_param_overrides,
    run_checks,
    summarize_check_report,
)
from .spatial import board_summary, slice_board


def _parse_bbox(raw: Optional[str]) -> Optional[BBox]:
    if not raw:
        return None
    parts = [float(x.strip()) for x in raw.split(",") if x.strip()]
    if len(parts) != 4:
        raise ValueError(f"--bbox expects 'x1,y1,x2,y2' in mm, got: {raw}")
    return (min(parts[0], parts[2]), min(parts[1], parts[3]), max(parts[0], parts[2]), max(parts[1], parts[3]))


def _parse_xy(raw: Optional[str]) -> Optional[Tuple[float, float]]:
    if not raw:
        return None
    parts = [float(x.strip()) for x in raw.split(",") if x.strip()]
    if len(parts) != 2:
        raise ValueError(f"--at expects 'x,y' in mm, got: {raw}")
    return (parts[0], parts[1])


def _split_csv_args(raw_list: Optional[List[str]]) -> List[str]:
    out: List[str] = []
    for item in raw_list or []:
        for tok in item.split(","):
            t = tok.strip()
            if t:
                out.append(t)
    return out


def _load_compare_target(path_str: str) -> Tuple[Optional[BoardModel], Optional[FabPack]]:
    """Auto-detect whether --compare points to another .eprj3/.epcb2 project OR a Gerber zip/dir."""
    p = Path(path_str)
    if p.is_file() and p.suffix.lower() == ".zip":
        return None, load_fab_pack(p)
    if p.is_dir():
        has_epcb = any(p.rglob("*.epcb2"))
        has_gerber = any(
            f.suffix.lower() in (".gtl", ".gbl", ".gtp", ".gts", ".gbs", ".gto", ".gko", ".drl")
            for f in p.iterdir()
            if f.is_file()
        )
        if has_gerber and not has_epcb:
            return None, load_fab_pack(p)
    return parse_eprj3(p), None


def _write_json_out(path_str: Optional[str], payload: Any) -> None:
    """Write JSON payload as strict UTF-8 (without BOM) when --json-out is provided."""
    if not path_str:
        return
    jp = Path(path_str)
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _cmd_summary(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    res = board_summary(board)
    _write_json_out(getattr(args, "json_out", None), res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_slice(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    refs = _split_csv_args(args.refs) or None
    res = slice_board(
        board,
        component=args.focus,
        net=args.net,
        bbox=_parse_bbox(args.bbox),
        margin_mm=args.margin,
        refs=refs,
        at_xy_mm=_parse_xy(args.at),
        radius_mm=args.radius,
        layer_id=args.layer,
        detail=args.detail, bom_path=args.bom, cpl_path=args.cpl,
    )
    _write_json_out(getattr(args, "json_out", None), res)
    txt = json.dumps(res, ensure_ascii=False, indent=2 if args.detail == "spatial" else None)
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
    fab_src = args.gerber or args.diff_gerber
    fab = load_fab_pack(fab_src, cpl_path=args.cpl) if (fab_src or args.cpl) else None

    # Auto-enable contact-sheet mode whenever --contact-sheet, --focus-grid, or --focus-group is supplied
    if args.contact_sheet or args.focus_grid or args.focus_group:
        grid_list = [x.strip() for x in (args.focus_grid or "").split(",") if x.strip()] or None
        cs_opts = ContactSheetOptions(
            focus_grid=grid_list,
            focus_group=args.focus_group,
            cols=args.cols,
            tile_size=args.tile_size,
            max_tiles=args.max_tiles,
            page=args.page,
            margin_mm=args.margin,
            preset=args.preset,
            layers_spec=args.layers,
            source_mode=args.source_mode,
            annotate_spec=args.annotate,
            halo_spec=args.halo,
            grid_step_mm=args.grid,
            show_grid=not args.no_grid,
            title_override=args.title,
            flip_override=True if args.flip else None,
        )
        cs_res = render_contact_sheet(board, cs_opts, output_path=args.output, fab_pack=fab)
        print(json.dumps(cs_res.to_dict(), ensure_ascii=False, indent=2))
        return 0

    compare_board: Optional[BoardModel] = None
    compare_fab: Optional[FabPack] = None
    if args.compare:
        compare_board, compare_fab = _load_compare_target(args.compare)

    hl = [n.strip() for n in (args.highlight_nets or "").split(",") if n.strip()]
    compare_mode = args.compare_mode if args.compare else None
    if args.compare and not compare_mode:
        compare_mode = "side_by_side"

    opts = RenderOptions(
        preset=args.preset,
        layers_spec=args.layers,
        flip_x=args.flip,
        source_mode=args.source_mode,
        compare_mode=compare_mode,
        compare_layer=args.compare_layer,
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
        overlay_source=args.source_port,
        overlay_sink=args.sink_port,
        overlay_ref_net=args.ref_net,
        overlay_signal_layer=args.signal_layer,
        overlay_ref_layer=args.ref_layer,
        overlay_grid_pitch_mm=args.pitch,
        grid_step_mm=args.grid,
        show_minimap=args.minimap,
        halo_spec=args.halo,
        annotate_spec=args.annotate,
        show_grid=not args.no_grid,
        show_labels=not args.no_labels,
        show_legend=not args.no_legend,
        title_override=args.title,
    )
    res = render_board_view(
        board,
        opts,
        output_path=args.output,
        fab_pack=fab,
        compare_board=compare_board,
        compare_fab=compare_fab,
    )
    payload: Dict[str, Any] = {"ok": True, **res.view_metadata(opts)}
    if res.island_report is not None:
        payload["island_report"] = res.island_report
    if res.diff_stats is not None:
        payload["diff_stats"] = res.diff_stats
    if res.physics_report is not None:
        payload["physics_report"] = res.physics_report
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _explain_rule_payload(rule_id: str, external_rule_files: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Build self-documenting metadata + profile matrix for a single rule ID."""
    reg = DEFAULT_REGISTRY.copy()
    if external_rule_files:
        load_external_rules(external_rule_files, reg)
    spec = reg.get(rule_id)
    if spec is None:
        return None
    profile_matrix: Dict[str, Any] = {}
    for pname in list_builtin_profiles():
        prof = load_profile(pname)
        prof_rules = prof.get("rules", {})
        enable_tags = set(prof.get("enable_tags", []))
        disable_tags = set(prof.get("disable_tags", []))
        rcfg = prof_rules.get(spec.id)
        if rcfg is not None:
            enabled = bool(rcfg["enabled"])
            eff_params = dict(spec.default_params)
            eff_params.update(rcfg.get("params") or {})
            eff_sev = rcfg.get("severity") or spec.default_severity
        else:
            tag_set = set(spec.tags)
            enabled = bool(tag_set & enable_tags) and not bool(tag_set & disable_tags)
            eff_params = dict(spec.default_params)
            eff_sev = spec.default_severity
        profile_matrix[pname] = {
            "enabled": enabled,
            "severity": eff_sev,
            "params": eff_params,
        }
    out = spec.to_dict()
    out["profiles"] = profile_matrix
    return out


def _cmd_check(args: argparse.Namespace) -> int:
    if getattr(args, "explain", None):
        info = _explain_rule_payload(args.explain, external_rule_files=args.rules or None)
        if info is None:
            avail = ", ".join(sorted(DEFAULT_REGISTRY.all_ids()))
            print(f"Error: unknown rule_id '{args.explain}'. Available rules: {avail}", file=sys.stderr)
            return 1
        _write_json_out(getattr(args, "json_out", None), info)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    if getattr(args, "list_rules", False):
        rules_info = [
            spec.to_dict()
            for spec in sorted(DEFAULT_REGISTRY.list_rules(), key=lambda s: s.id)
        ]
        list_payload = {
            "builtin_profiles": list_builtin_profiles(),
            "rule_count": len(rules_info),
            "rules": rules_info,
        }
        _write_json_out(getattr(args, "json_out", None), list_payload)
        print(json.dumps(list_payload, ensure_ascii=False, indent=2))
        return 0

    if not args.project:
        print("Error: project path is required unless --list-rules or --explain is given.", file=sys.stderr)
        return 1

    board = parse_eprj3(args.project)
    fab = (
        load_fab_pack(args.gerber, bom_path=args.bom, cpl_path=args.cpl)
        if (args.gerber or args.bom or args.cpl)
        else None
    )
    select = _split_csv_args(args.select) or None
    ignore = _split_csv_args(args.ignore) or None
    params = parse_param_overrides(args.param or [])

    report = run_checks(
        board=board,
        fab=fab,
        profile=args.profile,
        select=select,
        ignore=ignore,
        param_overrides=params,
        external_rule_files=args.rules or None,
        run_format_validate=not args.no_format_validate,
        no_format_validate=args.no_format_validate,
        out_dir=args.out_dir,
        max_hotspot_pngs=args.max_snapshots,
    )
    payload = report if getattr(args, "full_json", False) else summarize_check_report(report)
    _write_json_out(getattr(args, "json_out", None), payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.full_json else None))
    return 0 if report["status"] != "FAIL" else 2


def _cmd_diff(args: argparse.Namespace) -> int:
    report = diff_revisions(
        args.rev_a,
        args.rev_b,
        gerber_a=args.gerber_a,
        gerber_b=args.gerber_b,
        cpl_a=args.cpl_a,
        cpl_b=args.cpl_b,
        bom_a=args.bom_a,
        bom_b=args.bom_b,
        out_dir=args.out_dir,
        render=args.render,
        render_mode=args.render_mode,
        max_hotspots=args.max_hotspots,
        gate=args.gate,
        check_a=args.check_a,
        check_b=args.check_b,
    )
    payload = report if args.full_json else summarize_diff_report(report)
    _write_json_out(getattr(args, "json_out", None), payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.full_json else None))
    if args.gate and not report.get("gate", {}).get("passed", True):
        return 1
    return 0


def _cmd_workbench(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    fab = (
        load_fab_pack(args.gerber, bom_path=args.bom, cpl_path=args.cpl)
        if (args.gerber or args.bom or args.cpl)
        else None
    )
    compare_board = parse_eprj3(args.compare) if args.compare else None

    report = None
    if not args.no_verify:
        report = run_checks(
            board=board,
            fab=fab,
            profile=args.profile,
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
        compare_board=compare_board,
    )
    print(
        json.dumps(
            {
                "ok": True,
                "workbench_html": out,
                "findings_embedded": len(report["findings"]) if report else 0,
                "ir_embedded": ir_res.net_name if ir_res else None,
                "return_path_embedded": rp_res.signal_net if rp_res else None,
                "compare_embedded": compare_board.title if compare_board else None,
            },
            ensure_ascii=False,
        )
    )
    return 0


# ---------------------------------------------------------------------------
# Pure Read-Only Physics subcommands: ir-drop / return-path / decoupling / sweep-copper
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
    _write_json_out(getattr(args, "json_out", None), payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if res.severity != "BLOCKER" else 2


def _cmd_physics_decoupling(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    profile_is_fpc = bool(args.profile and "fpc" in args.profile.lower())
    eff_substrate = args.substrate if args.substrate is not None else ("FPC_PI" if profile_is_fpc else "FR4")
    stackup = StackupConfig.from_copper(
        copper=args.copper,
        substrate=eff_substrate,
        board_thickness_mm=args.board_thickness,
    )
    nets = _split_csv_args(args.nets) or None
    results = evaluate_all_decoupling_loops(
        board,
        stackup,
        all_pairs=args.all_pairs,
        nets=nets,
        include_signal_nets=args.include_signal_nets,
    )
    payload: Dict[str, Any] = {
        "board_title": board.title,
        "substrate": stackup.substrate,
        "board_thickness_mm": round(stackup.board_thickness_mm, 3),
        "ownership_mode": "all_pairs" if args.all_pairs else "nearest_ic",
        "include_signal_nets": bool(args.include_signal_nets),
        "count": len(results),
        "decoupling_loops": [r.to_summary_dict() for r in results],
    }
    if args.profile:
        payload["profile"] = args.profile
    if nets:
        payload["nets_filter"] = nets
    if args.output:
        r = render_board_view(
            board,
            RenderOptions(overlay="decoupling", margin_mm=1.8),
            output_path=args.output,
            decoupling_results=results,
        )
        payload["overlay_png"] = r.output_path
        payload["render_time_ms"] = r.render_time_ms
    _write_json_out(getattr(args, "json_out", None), payload)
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
    lock_stackup = (args.substrate is not None) or (args.board_thickness is not None)
    eff_substrate = args.substrate or "FR4"
    base_stackup = StackupConfig.from_copper(
        copper="1oz",
        substrate=eff_substrate,
        board_thickness_mm=args.board_thickness,
        grid_pitch_mm=args.pitch,
    )
    specs = tuple(s.strip() for s in args.coppers.split(",") if s.strip())
    rows = sweep_copper_weights(
        board,
        rail,
        copper_specs=specs,
        base_stackup=base_stackup,
        auto_substrate=not lock_stackup,
    )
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
    _write_json_out(getattr(args, "json_out", None), payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _add_check_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("project", nargs="?", help="Path to .epcb2, .eprj3, or project directory")
    p.add_argument("--gerber", help="Path to exported Gerber .zip or directory")
    p.add_argument("--bom", help="Path to BOM CSV")
    p.add_argument("--cpl", help="Path to CPL (pick-and-place) CSV")
    p.add_argument("--profile", default="universal", help="Rule profile: universal, jlc-2l-std, jlc-4l-std, jlc-fpc, or path to .yaml")
    p.add_argument("--select", action="append", help="Select specific rule IDs, prefixes, or tags (comma-separated or repeatable)")
    p.add_argument("--ignore", action="append", help="Ignore specific rule IDs, prefixes, or tags (comma-separated or repeatable)")
    p.add_argument("--param", action="append", help="Override rule parameter: rule_id.key=val (repeatable)")
    p.add_argument("--rules", action="append", help="Path to external Python rule plugin file (e.g. ./my_checks.py)")
    p.add_argument("--out-dir", help="Directory to write check_report.json and hotspot PNG slices")
    p.add_argument("--json-out", help="Optional UTF-8 JSON output path (no BOM)")
    p.add_argument("--no-format-validate", action="store_true", help="Skip external lceda-pro format validate gate (records status=SKIPPED)")
    p.add_argument("--full-json", action="store_true", help="Emit full unabridged check report JSON on stdout instead of compact rule summary")
    p.add_argument("--max-snapshots", type=int, default=8, help="Max hotspot microscope PNGs to render")
    p.add_argument("--list-rules", action="store_true", help="List all built-in rules, profiles, and measurement bases as JSON")
    p.add_argument("--explain", metavar="RULE_ID", help="Print full metadata, default params, and geometric measurement basis for a single rule")
    p.set_defaults(func=_cmd_check)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="eprj3-lens",
        description="100% read-only composable visual microscope, ESLint/pytest-style deterministic rule engine & 2D physics camera for EasyEDA Pro (.eprj3)",
    )
    p.add_argument(
        "--mcp",
        choices=["stdio"],
        default=None,
        help="Run as a lightweight read-only Model Context Protocol (MCP) server over stdio",
    )
    sub = p.add_subparsers(dest="cmd")

    # summary
    p_sum = sub.add_parser("summary", help="Print compact board overview JSON")
    p_sum.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_sum.add_argument("--json-out", help="Optional UTF-8 JSON output path (no BOM)")
    p_sum.set_defaults(func=_cmd_summary)

    # slice
    p_sl = sub.add_parser("slice", help="Spatial on-demand semantic slice (component / refs / net / bbox / at+radius / layer)")
    p_sl.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_sl.add_argument("--focus", help="Component designator to focus on (e.g. U1)")
    p_sl.add_argument("--refs", action="append", help="Batch component designators (comma-separated or repeatable, e.g. U1,U3,C27)")
    p_sl.add_argument("--at", help="Neighborhood center coordinate in mm: X,Y")
    p_sl.add_argument("--radius", type=float, default=1.5, help="Neighborhood search radius in mm for --at (default: 1.5)")
    p_sl.add_argument("--layer", type=int, default=None, help="Optional layer ID filter (e.g. 1=TOP, 2=BOT, 3=TOP_SILK)")
    p_sl.add_argument("--net", help="Net name to slice (e.g. GND, SPI_CLK)")
    p_sl.add_argument("--bbox", help="Explicit mm bbox: x1,y1,x2,y2")
    p_sl.add_argument("--margin", type=float, default=2.0, help="Margin around focus region in mm")
    p_sl.add_argument("-o", "--output", help="Optional output JSON path")
    p_sl.add_argument("--json-out", help="Optional UTF-8 JSON output path (no BOM)")
    p_sl.add_argument("--detail", choices=("spatial", "component", "pads", "net"), default="spatial",
                      help="Spatial context (default), component records or pads by ref, or exact net only")
    p_sl.add_argument("--bom", help="Optional BOM CSV to join by designator")
    p_sl.add_argument("--cpl", help="Optional pick-and-place CSV to join by designator")
    p_sl.set_defaults(func=_cmd_slice)

    # view (unified composable visual microscope)
    p_v = sub.add_parser("view", help="Render offline composable engineer microscope, Gerber, diff, or physics PNG (no GUI)")
    p_v.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_v.add_argument("-o", "--output", required=True, help="Output PNG file path")
    p_v.add_argument("--preset", choices=sorted(PRESETS.keys()), default="all", help="Shortcut layer preset")
    p_v.add_argument("--layers", help="Free layer composition with opacities, e.g. 'GTL:0.85,GBL:0.35,GTS:0.55,GBS:0.55,GTO:1.0,DRL:1.0,GME:0.4'")
    p_v.add_argument("--flip", action="store_true", help="Horizontal mirror flip for bottom-side inspection (adds BOTTOM VIEW MIRRORED badge)")
    p_v.add_argument("--source", dest="source_mode", choices=["eprj3", "gerber"], default="eprj3", help="Render source: eprj3 (default) or real gerber")
    p_v.add_argument("--gerber", help="Path to Gerber .zip or directory (required for --source gerber or --annotate gto_strokes)")
    p_v.add_argument("--cpl", help="Optional CPL CSV for exact pick-and-place rotation arrows (--annotate cpl_arrow)")
    p_v.add_argument("--compare", help="Second .eprj3 project or Gerber zip/dir for side_by_side or onion_diff comparison")
    p_v.add_argument("--compare-mode", choices=["side_by_side", "onion_diff"], default=None, help="Dual-source compare mode")
    p_v.add_argument("--compare-layer", default="GTL", help="Layer role for onion_diff (GTL, GBL, G1, G2, GTP, GBP, GTS, GBS, GTO, GBO, DRL)")
    p_v.add_argument("--focus", help="Component designator(s) to microscope-focus (e.g. U1 or U3,Y1,C25)")
    p_v.add_argument("--contact-sheet", action="store_true", help="Render paginated batch microscope contact sheet PNG (auto-enabled by --focus-grid/--focus-group)")
    p_v.add_argument("--focus-grid", help="Explicit comma-separated component designators for contact sheet (e.g. U1,U2,Q1)")
    p_v.add_argument("--focus-group", choices=list(VALID_FOCUS_GROUPS), default=None, help="Deterministic component group for contact sheet")
    p_v.add_argument("--cols", type=int, default=None, help="Contact sheet columns (default: auto 3-4)")
    p_v.add_argument("--tile-size", type=int, default=640, help="Contact sheet tile size in px (default: 640)")
    p_v.add_argument("--max-tiles", type=int, default=24, help="Max tiles per contact sheet page (default: 24)")
    p_v.add_argument("--page", type=int, default=1, help="1-based page number for paginated contact sheet (default: 1)")
    p_v.add_argument("--net", help="Net name to focus on")
    p_v.add_argument("--bbox", help="Explicit mm bbox: x1,y1,x2,y2")
    p_v.add_argument("--margin", type=float, default=2.0, help="Focus margin in mm (default: 2.0)")
    p_v.add_argument("--scale", type=float, default=None, help="Magnification in px/mm (e.g. 140)")
    p_v.add_argument("--grid", type=float, default=None, help="Explicit fine physical grid spacing in mm (e.g. 0.5 or 1.0)")
    p_v.add_argument("--minimap", action="store_true", help="Show full-board outline minimap with red viewport indicator")
    p_v.add_argument("--halo", help="Pure-fact geometric offset reference halos, e.g. 'pad:0.15,mask:+0.15:#00e5ff,outline:0.35,stiffener:0.80'")
    p_v.add_argument("--annotate", help="Pure-fact annotations: pin1,pin_num,net,refdes,cpl_arrow,gto_strokes")
    p_v.add_argument("--highlight-nets", help="Comma-separated nets to highlight (e.g. GND,VBUS,SPI_CLK)")
    p_v.add_argument("--dim-others", type=float, default=0.15, help="Opacity factor for dimmed copper (default: 0.15)")
    p_v.add_argument("--color-by-island", help="Net name for fluorescent copper island analysis (e.g. GND)")
    p_v.add_argument("--island-layer", type=int, default=2, help="Copper layer for island analysis (1=TOP, 2=BOT)")
    p_v.add_argument("--diff-gerber", help="Path to Gerber .zip or directory for Source-vs-Gerber XOR diff")
    p_v.add_argument("--diff-layer", default="GTP", help="Gerber layer role to XOR diff (GTP, GTS, GBS, GTL, GBL, GTO)")
    p_v.add_argument("--overlay", choices=["ir_drop", "return_path", "decoupling"], default=None, help="Overlay 2D physics heatmap (ir_drop), geodesic return path (return_path), or decoupling loops (decoupling)")
    p_v.add_argument("--overlay-net", help="Target net for --overlay (power rail for ir_drop, signal net for return_path)")
    p_v.add_argument("--current", type=float, default=1.5, help="Load current in Amps for --overlay ir_drop")
    p_v.add_argument("--voltage", type=float, default=5.0, help="Nominal rail voltage in Volts for --overlay ir_drop")
    p_v.add_argument("--copper", default="1oz", help="Copper thickness (1/3oz, 1/2oz, 1oz, 2oz, or um)")
    p_v.add_argument("--substrate", choices=["FR4", "FPC_PI"], default="FR4")
    p_v.add_argument("--source-port", help="Voltage source port for --overlay ir_drop (designator e.g. J1 or x,y mm)")
    p_v.add_argument("--sink-port", help="Current sink port for --overlay ir_drop (designator e.g. U1 or x,y mm)")
    p_v.add_argument("--ref-net", default="GND", help="Reference ground net for --overlay return_path")
    p_v.add_argument("--signal-layer", type=int, default=None)
    p_v.add_argument("--ref-layer", type=int, default=None)
    p_v.add_argument("--pitch", type=float, default=0.15, help="2D physics solver grid pitch in mm")
    p_v.add_argument("--no-grid", action="store_true", help="Disable mm coordinate grid")
    p_v.add_argument("--no-labels", action="store_true", help="Disable default labels")
    p_v.add_argument("--no-legend", action="store_true", help="Disable legend box")
    p_v.add_argument("--title", help="Custom header title")
    p_v.set_defaults(func=_cmd_view)

    # check (primary ESLint/pytest-style deterministic rule runner) + verify (backward-compatible alias)
    p_chk = sub.add_parser("check", help="Run extensible deterministic checks (--profile, --select, --ignore, --param, --rules)")
    _add_check_args(p_chk)

    p_ver = sub.add_parser("verify", help="Alias for `check`: cross-verify .esch2 + .epcb2 vs Gerber.zip + BOM/CPL")
    _add_check_args(p_ver)

    # diff (100% read-only cross-revision structured + visual hotspot diff)
    p_diff = sub.add_parser("diff", help="Deterministic read-only Rev A -> Rev B diff (.epcb2/.eprj3 + optional Gerber/CPL/BOM) with ranked hotspots")
    p_diff.add_argument("rev_a", help="Revision A .epcb2, .eprj3, or project directory")
    p_diff.add_argument("rev_b", help="Revision B .epcb2, .eprj3, or project directory")
    p_diff.add_argument("--gerber-a", help="Optional Revision A Gerber .zip or directory")
    p_diff.add_argument("--gerber-b", help="Optional Revision B Gerber .zip or directory")
    p_diff.add_argument("--cpl-a", help="Optional Revision A CPL CSV")
    p_diff.add_argument("--cpl-b", help="Optional Revision B CPL CSV")
    p_diff.add_argument("--bom-a", help="Optional Revision A BOM CSV")
    p_diff.add_argument("--bom-b", help="Optional Revision B BOM CSV")
    p_diff.add_argument("--out-dir", help="Directory to write full diff_report.json and rendered hotspot PNGs")
    p_diff.add_argument("--json-out", help="Optional UTF-8 JSON output path (no BOM)")
    p_diff.add_argument("--render", action="store_true", help="Render top ranked diff hotspot PNGs into --out-dir/hotspots")
    p_diff.add_argument("--render-mode", choices=["side_by_side", "onion_diff", "both", "none"], default=None, help="Hotspot visual diff mode (default: both when --render is set)")
    p_diff.add_argument("--max-hotspots", type=int, default=8, help="Max ranked hotspots to render (default: 8)")
    p_diff.add_argument("--gate", action="store_true", help="Run CI regression gate (returns exit code 1 if Rev B introduces new ERROR findings vs Rev A)")
    p_diff.add_argument("--check-a", help="Optional existing Rev A check_report.json for --gate (auto-runs source checks if omitted)")
    p_diff.add_argument("--check-b", help="Optional existing Rev B check_report.json for --gate (auto-runs source checks if omitted)")
    p_diff.add_argument("--full-json", action="store_true", help="Emit full unabridged diff report JSON on stdout")
    p_diff.set_defaults(func=_cmd_diff)

    # workbench
    p_wb = sub.add_parser("workbench", help="Generate interactive single-file HTML5 CAD microscope + physics workbench")
    p_wb.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_wb.add_argument("-o", "--output", required=True, help="Output HTML path (e.g. workbench.html)")
    p_wb.add_argument("--gerber", help="Optional Gerber .zip or directory for interactive overlay")
    p_wb.add_argument("--bom", help="Optional BOM CSV")
    p_wb.add_argument("--cpl", help="Optional CPL CSV")
    p_wb.add_argument("--compare", help="Optional second .eprj3 project for interactive curtain/onion diff")
    p_wb.add_argument("--profile", default="universal", help="Rule profile for embedded findings")
    p_wb.add_argument("--ir-net", help="Optional power rail net to solve & embed 2D IR-drop thermal layer")
    p_wb.add_argument("--current", type=float, default=1.5)
    p_wb.add_argument("--voltage", type=float, default=5.0)
    p_wb.add_argument("--copper", default="1oz")
    p_wb.add_argument("--substrate", choices=["FR4", "FPC_PI"], default="FR4")
    p_wb.add_argument("--return-signal", help="Optional signal net to solve & embed geodesic return-path layer")
    p_wb.add_argument("--ref-net", default="GND")
    p_wb.add_argument("--no-verify", action="store_true", help="Skip embedding quick verification findings")
    p_wb.set_defaults(func=_cmd_workbench)

    # physics (100% read-only: NO autofix!)
    p_phy = sub.add_parser("physics", help="100%% read-only 2D quasi-static DC IR-Drop, IPC-2152 thermal, return-path & decoupling")
    phy_sub = p_phy.add_subparsers(dest="physics_cmd", required=True)

    p_ir = phy_sub.add_parser("ir-drop", help="Solve 2D copper DC IR-drop, current density & IPC-2152 thermal rise")
    p_ir.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_ir.add_argument("--net", required=True, help="Power rail net name (e.g. VBUS, +3V3, GND)")
    p_ir.add_argument("--current", type=float, default=1.5)
    p_ir.add_argument("--voltage", type=float, default=5.0)
    p_ir.add_argument("--copper", default="1oz")
    p_ir.add_argument("--substrate", choices=["FR4", "FPC_PI"], default="FR4")
    p_ir.add_argument("--board-thickness", type=float, default=None)
    p_ir.add_argument("--source", help="Voltage source port (designator e.g. J1 or x,y mm)")
    p_ir.add_argument("--sink", help="Current sink port (designator e.g. U1 or x,y mm)")
    p_ir.add_argument("--max-drop-mv", type=float, default=50.0)
    p_ir.add_argument("--pitch", type=float, default=0.15)
    p_ir.add_argument("-o", "--output", help="Optional output PNG path for thermal overlay")
    p_ir.add_argument("--json-out", help="Optional JSON metrics output path")
    p_ir.set_defaults(func=_cmd_physics_ir_drop)

    p_rp = phy_sub.add_parser("return-path", help="Detect reference plane splits & compute 8-neighbor Dijkstra geodesic detour")
    p_rp.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_rp.add_argument("--signal", required=True, help="Signal net name (e.g. SPI_CLK, CLK_100M)")
    p_rp.add_argument("--ref", default="GND")
    p_rp.add_argument("--signal-layer", type=int, default=None)
    p_rp.add_argument("--ref-layer", type=int, default=None)
    p_rp.add_argument("--pitch", type=float, default=0.20)
    p_rp.add_argument("-o", "--output", help="Optional output PNG path for return-path overlay")
    p_rp.add_argument("--json-out", help="Optional UTF-8 JSON output path (no BOM)")
    p_rp.set_defaults(func=_cmd_physics_return_path)

    p_dc = phy_sub.add_parser("decoupling", help="Evaluate IC-to-decoupling-cap 3D copper loop length & inductance")
    p_dc.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_dc.add_argument("--copper", default="1oz")
    p_dc.add_argument("--profile", default=None, help="Stackup profile shortcut (e.g. jlc-fpc defaults to FPC_PI + 0.15 mm unless overridden)")
    p_dc.add_argument("--substrate", choices=["FR4", "FPC_PI"], default=None, help="Substrate type (FR4 or FPC_PI; overrides --profile default)")
    p_dc.add_argument("--board-thickness", type=float, default=None, help="Board thickness in mm (overrides --profile / substrate default)")
    p_dc.add_argument("--nets", action="append", help="Restrict decoupling analysis to specific power net(s) (comma-separated or repeatable)")
    p_dc.add_argument("--include-signal-nets", action="store_true", help="Include non-power signal nets (XTAL/RF/RST/bus) normally skipped by default")
    p_dc.add_argument("--all-pairs", action="store_true", help="Evaluate all IC-cap Cartesian pairs instead of nearest-IC ownership")
    p_dc.add_argument("-o", "--output", help="Optional output PNG path for decoupling loop visual overlay")
    p_dc.add_argument("--json-out", help="Optional UTF-8 JSON output path (no BOM)")
    p_dc.set_defaults(func=_cmd_physics_decoupling)

    p_sw = phy_sub.add_parser("sweep-copper", help="Read-only copper thickness sensitivity sweep (1/3oz, 1/2oz, 1oz, 2oz)")
    p_sw.add_argument("project", help="Path to .epcb2, .eprj3, or project directory")
    p_sw.add_argument("--net", required=True)
    p_sw.add_argument("--current", type=float, default=1.5)
    p_sw.add_argument("--voltage", type=float, default=5.0)
    p_sw.add_argument("--coppers", default="1/3oz,1/2oz,1oz,2oz")
    p_sw.add_argument("--substrate", choices=["FR4", "FPC_PI"], default=None, help="Lock substrate across all swept copper weights (FR4 or FPC_PI); omit for legacy auto-substrate")
    p_sw.add_argument("--board-thickness", type=float, default=None, help="Lock board thickness in mm across all swept copper weights (default: 0.15 for FPC_PI, 1.6 for FR4)")
    p_sw.add_argument("--source", help="Optional source port")
    p_sw.add_argument("--sink", help="Optional sink port")
    p_sw.add_argument("--max-drop-mv", type=float, default=50.0)
    p_sw.add_argument("--pitch", type=float, default=0.15)
    p_sw.add_argument("--out-dir", help="Optional output directory for sweep JSON & PNG overlays")
    p_sw.add_argument("--json-out", help="Optional UTF-8 JSON output path (no BOM)")
    p_sw.set_defaults(func=_cmd_physics_sweep_copper)

    # mcp subcommand alias
    p_mcp = sub.add_parser("mcp", help="Run read-only stdio MCP server")
    p_mcp.set_defaults(func=None)

    return p


def _ensure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr encoding to prevent Windows GBK UnicodeEncodeError."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.mcp == "stdio" or args.cmd == "mcp":
        from .mcp_server import run_stdio_server

        run_stdio_server()
        return 0
    if not args.cmd:
        parser.print_help()
        return 1
    try:
        return args.func(args)
    except ValueError as exc:
        if args.func not in (_cmd_check, _cmd_diff, _cmd_view, _cmd_physics_ir_drop, _cmd_physics_sweep_copper):
            raise
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
