"""Lightweight 100% read-only native stdio MCP server for eprj3-lens (7 high-level tools).

Zero destructive/write-back operations — exposes only 7 clean, composable primitives:
  1. inspect_board_summary  — compact high-level board IR + RULE overview
  2. slice_region           — on-demand spatial semantic slice (component / net / bbox)
  3. render_view            — composable visual microscope (free layers, batch contact sheets, flip, Gerber source, compare diff, minimap, halo, annotations, physics overlays)
  4. run_checks             — ESLint/pytest-style deterministic rule engine (compact summary by default, profiles, select/ignore, params, external rule plugins)
  5. generate_workbench     — offline single-file HTML5 CAD + physics + diff workbench
  6. analyze_physics        — pure read-only 2D IR-drop, IPC-2152 thermal, copper sweep, return-path geodesic & decoupling loops
  7. diff_revisions         — deterministic read-only Rev A -> Rev B diff (components, pads, vias, silkscreen, CPL, BOM, Gerber desyncs & rendered hotspots)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .diff import diff_revisions as execute_diff_revisions, summarize_diff_report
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
    ContactSheetOptions,
    RenderOptions,
    generate_workbench_html,
    render_board_view,
    render_contact_sheet,
)
from .rules import parse_param_overrides, run_checks as execute_rule_checks, summarize_check_report
from .spatial import board_summary, slice_board


def create_mcp_server():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("eprj3-lens")

    @mcp.tool()
    def inspect_board_summary(project_path: str) -> str:
        """Return a compact high-level JSON overview of an EasyEDA Pro (.eprj3/.epcb2) board."""
        board = parse_eprj3(project_path)
        return json.dumps(board_summary(board), ensure_ascii=False, indent=2)

    @mcp.tool()
    def slice_region(
        project_path: str,
        component: Optional[str] = None,
        net: Optional[str] = None,
        bbox_mm: Optional[List[float]] = None,
        margin_mm: float = 2.0,
        refs: Optional[List[str]] = None,
        at_xy_mm: Optional[List[float]] = None,
        radius_mm: float = 1.5,
        layer_id: Optional[int] = None,
        detail: str = "spatial",
        bom_path: Optional[str] = None,
        cpl_path: Optional[str] = None,
    ) -> str:
        """Slice a spatial neighborhood, use detail=component or pads for refs, or detail=net for only the named net. Optional BOM/CPL CSV joins preserve duplicate rows."""
        board = parse_eprj3(project_path)
        bb = tuple(bbox_mm) if (bbox_mm and len(bbox_mm) == 4) else None
        at_xy = (float(at_xy_mm[0]), float(at_xy_mm[1])) if (at_xy_mm and len(at_xy_mm) == 2) else None
        res = slice_board(
            board,
            component=component,
            net=net,
            bbox=bb,  # type: ignore[arg-type]
            margin_mm=margin_mm,
            refs=refs,
            at_xy_mm=at_xy,
            radius_mm=radius_mm,
            layer_id=layer_id,
            detail=detail, bom_path=bom_path, cpl_path=cpl_path,
        )
        return json.dumps(res, ensure_ascii=False, indent=2 if detail == "spatial" else None)

    @mcp.tool()
    def render_view(
        project_path: str,
        output_path: str,
        preset: str = "all",
        layers: Optional[str] = None,
        flip: bool = False,
        source_mode: str = "eprj3",
        gerber_path: Optional[str] = None,
        cpl_path: Optional[str] = None,
        compare_path: Optional[str] = None,
        compare_mode: Optional[str] = None,
        compare_layer: str = "GTL",
        focus_component: Optional[str] = None,
        contact_sheet: bool = False,
        focus_grid: Optional[List[str]] = None,
        focus_group: Optional[str] = None,
        cols: Optional[int] = None,
        tile_size: int = 640,
        max_tiles: int = 24,
        page: int = 1,
        focus_net: Optional[str] = None,
        focus_bbox_mm: Optional[List[float]] = None,
        margin_mm: float = 2.0,
        scale_px_per_mm: Optional[float] = None,
        grid_step_mm: Optional[float] = None,
        minimap: bool = False,
        halo: Optional[str] = None,
        annotate: Optional[str] = None,
        highlight_nets: Optional[List[str]] = None,
        dim_others: float = 0.15,
        color_by_island: Optional[str] = None,
        island_layer: int = 2,
        diff_gerber_path: Optional[str] = None,
        diff_layer: str = "GTP",
        overlay: Optional[str] = None,
        overlay_net: Optional[str] = None,
        current_a: float = 1.5,
        voltage_v: float = 5.0,
        copper: str = "1oz",
        substrate: str = "FR4",
        ref_net: str = "GND",
    ) -> str:
        """Render offline composable engineer microscope, batch contact sheet, Gerber view, dual-source diff, or 2D physics overlay PNG."""
        board = parse_eprj3(project_path)
        fab_src = gerber_path or diff_gerber_path
        fab = load_fab_pack(fab_src, cpl_path=cpl_path) if (fab_src or cpl_path) else None

        if contact_sheet or focus_grid or focus_group:
            fg_list: Optional[List[str]] = None
            if isinstance(focus_grid, str):
                fg_list = [x.strip() for x in focus_grid.split(",") if x.strip()] or None
            elif focus_grid:
                fg_list = [str(x).strip() for x in focus_grid if str(x).strip()] or None
            cs_opts = ContactSheetOptions(
                focus_grid=fg_list,
                focus_group=focus_group,
                cols=cols,
                tile_size=tile_size,
                max_tiles=max_tiles,
                page=page,
                margin_mm=margin_mm,
                preset=preset,
                layers_spec=layers,
                source_mode=source_mode,
                annotate_spec=annotate,
                halo_spec=halo,
                grid_step_mm=grid_step_mm,
                flip_override=True if flip else None,
            )
            cs_res = render_contact_sheet(board, cs_opts, output_path=output_path, fab_pack=fab)
            return json.dumps(cs_res.to_dict(), ensure_ascii=False, indent=2)

        compare_board = None
        compare_fab = None
        if compare_path:
            cp = Path(compare_path)
            is_gerber_dir = cp.is_dir() and not any(cp.rglob("*.epcb2")) and any(
                f.suffix.lower() in (".gtl", ".gbl", ".gtp", ".gbp", ".gts", ".gbs", ".gto", ".gbo", ".gko", ".drl")
                for f in cp.iterdir()
                if f.is_file()
            )
            if (cp.is_file() and cp.suffix.lower() == ".zip") or is_gerber_dir:
                compare_fab = load_fab_pack(cp)
            else:
                compare_board = parse_eprj3(cp)
        bb = tuple(focus_bbox_mm) if (focus_bbox_mm and len(focus_bbox_mm) == 4) else None
        opts = RenderOptions(
            preset=preset,
            layers_spec=layers,
            flip_x=flip,
            source_mode=source_mode,
            compare_mode=(compare_mode or "side_by_side") if compare_path else None,
            compare_layer=compare_layer,
            focus_component=focus_component,
            focus_net=focus_net,
            focus_bbox=bb,  # type: ignore[arg-type]
            margin_mm=margin_mm,
            scale_px_per_mm=scale_px_per_mm,
            grid_step_mm=grid_step_mm,
            show_minimap=minimap,
            halo_spec=halo,
            annotate_spec=annotate,
            highlight_nets=list(highlight_nets or []),
            dim_others=dim_others,
            color_by_island=color_by_island,
            island_layer=island_layer,
            diff_gerber_layer=(diff_layer if diff_gerber_path else None),
            overlay=overlay,
            overlay_net=overlay_net or focus_net,
            overlay_current_a=current_a,
            overlay_voltage_v=voltage_v,
            overlay_copper=copper,
            overlay_substrate=substrate,
            overlay_ref_net=ref_net,
        )
        res = render_board_view(
            board,
            opts,
            output_path=output_path,
            fab_pack=fab,
            compare_board=compare_board,
            compare_fab=compare_fab,
        )
        return json.dumps(
            {
                **res.view_metadata(opts),
                "island_report": res.island_report,
                "diff_stats": res.diff_stats,
                "physics_report": res.physics_report,
            },
            ensure_ascii=False,
            indent=2,
        )

    @mcp.tool()
    def run_checks(
        project_path: str,
        gerber_path: Optional[str] = None,
        bom_path: Optional[str] = None,
        cpl_path: Optional[str] = None,
        profile: str = "universal",
        select: Optional[List[str]] = None,
        ignore: Optional[List[str]] = None,
        params: Optional[List[str]] = None,
        external_rules: Optional[List[str]] = None,
        out_dir: Optional[str] = None,
        run_format_validate: bool = True,
        no_format_validate: bool = False,
        full_json: bool = False,
    ) -> str:
        """Run 100% deterministic read-only checks (profiles: universal, jlc-2l-std, jlc-4l-std, jlc-fpc, or external Python rule plugins).

        By default returns a compact rule summary JSON (< 8 KB); pass full_json=True for unabridged findings,
        and pass out_dir to always write the full report to <out_dir>/check_report.json.
        """
        board = parse_eprj3(project_path)
        fab = load_fab_pack(gerber_path, bom_path=bom_path, cpl_path=cpl_path) if (gerber_path or bom_path or cpl_path) else None
        param_map = parse_param_overrides(params or [])
        report = execute_rule_checks(
            board=board,
            fab=fab,
            profile=profile,
            select=select,
            ignore=ignore,
            param_overrides=param_map,
            external_rule_files=external_rules,
            run_format_validate=run_format_validate and (not no_format_validate),
            no_format_validate=no_format_validate,
            out_dir=out_dir,
        )
        payload = report if full_json else summarize_check_report(report)
        return json.dumps(payload, ensure_ascii=False, indent=2 if full_json else None)

    @mcp.tool()
    def generate_workbench(
        project_path: str,
        output_path: str,
        gerber_path: Optional[str] = None,
        bom_path: Optional[str] = None,
        cpl_path: Optional[str] = None,
        compare_path: Optional[str] = None,
        profile: str = "universal",
        ir_net: Optional[str] = None,
        current_a: float = 1.5,
        voltage_v: float = 5.0,
        copper: str = "1oz",
        substrate: str = "FR4",
        return_signal: Optional[str] = None,
        ref_net: str = "GND",
    ) -> str:
        """Generate an interactive offline single-file HTML5 CAD microscope + physics + diff workbench."""
        board = parse_eprj3(project_path)
        fab = load_fab_pack(gerber_path, bom_path=bom_path, cpl_path=cpl_path) if (gerber_path or bom_path or cpl_path) else None
        compare_board = parse_eprj3(compare_path) if compare_path else None
        report = execute_rule_checks(board=board, fab=fab, profile=profile, out_dir=None, run_format_validate=False)
        ir_res = None
        if ir_net:
            stackup = StackupConfig.from_copper(copper=copper, substrate=substrate)  # type: ignore[arg-type]
            ports = infer_rail_ports(board, ir_net, nominal_voltage_v=voltage_v, current_a=current_a)
            ir_res = solve_rail_ir_drop(board, RailConfig(net_name=ir_net, nominal_voltage_v=voltage_v, ports=ports), stackup)
        rp_res = None
        if return_signal:
            sl, rl = auto_detect_signal_and_ref_layers(board, return_signal, ref_net)
            rp_res = analyze_return_path(board, ReturnPathSpec(signal_net=return_signal, reference_net=ref_net, signal_layer=sl, reference_layer=rl))
        out = generate_workbench_html(
            board,
            output_path,
            fab_pack=fab,
            verify_report=report,
            ir_result=ir_res,
            return_path_result=rp_res,
            compare_board=compare_board,
        )
        return json.dumps({"workbench_html": out, "findings_embedded": len(report["findings"])}, ensure_ascii=False)

    @mcp.tool()
    def analyze_physics(
        project_path: str,
        power_net: Optional[str] = None,
        current_a: float = 1.5,
        voltage_v: float = 5.0,
        copper: str = "1oz",
        substrate: Optional[str] = None,
        board_thickness_mm: Optional[float] = None,
        profile: Optional[str] = None,
        source_port: Optional[str] = None,
        sink_port: Optional[str] = None,
        signal_net: Optional[str] = None,
        ref_net: str = "GND",
        include_decoupling: Optional[bool] = None,
        decoupling_all_pairs: bool = False,
        decoupling_nets: Optional[List[str]] = None,
        include_signal_nets: bool = False,
        sweep_coppers: bool = False,
        sweep_auto_substrate: bool = False,
        output_path: Optional[str] = None,
        out_dir: Optional[str] = None,
    ) -> str:
        """Run 100% read-only 2D DC IR-Drop + IPC-2152 thermal + copper sweep + 8-neighbor return-path geodesic + decoupling loop analysis. Power/signal queries omit decoupling unless explicitly requested (include_decoupling, decoupling options or output_path)."""
        board = parse_eprj3(project_path)
        profile_is_fpc = bool(profile and "fpc" in profile.lower())
        eff_substrate = substrate if substrate is not None else ("FPC_PI" if profile_is_fpc else "FR4")
        stackup = StackupConfig.from_copper(
            copper=copper,
            substrate=eff_substrate,  # type: ignore[arg-type]
            board_thickness_mm=board_thickness_mm,
        )
        out: Dict[str, Any] = {
            "board_title": board.title,
            "substrate": stackup.substrate,
            "board_thickness_mm": round(stackup.board_thickness_mm, 3),
        }
        if profile:
            out["profile"] = profile
        out_p = Path(out_dir) if out_dir else None

        if power_net:
            ports = infer_rail_ports(board, power_net, nominal_voltage_v=voltage_v, current_a=current_a, source_spec=source_port, sink_spec=sink_port)
            rail = RailConfig(net_name=power_net, nominal_voltage_v=voltage_v, ports=ports)
            ir_res = solve_rail_ir_drop(board, rail, stackup)
            out["ir_drop"] = ir_res.to_summary_dict()
            if out_p is not None:
                png = out_p / f"ir_drop_{power_net}.png"
                render_board_view(board, RenderOptions(overlay="ir_drop", margin_mm=1.8), output_path=png, ir_result=ir_res)
                out["ir_drop"]["overlay_png"] = str(png)
            if sweep_coppers:
                rows = sweep_copper_weights(
                    board,
                    rail,
                    base_stackup=stackup,
                    auto_substrate=sweep_auto_substrate,
                )
                out["copper_sweep"] = [{k: v for k, v in r.items() if k != "result"} for r in rows]

        if signal_net:
            sl, rl = auto_detect_signal_and_ref_layers(board, signal_net, ref_net)
            rp_res = analyze_return_path(board, ReturnPathSpec(signal_net=signal_net, reference_net=ref_net, signal_layer=sl, reference_layer=rl))
            out["return_path"] = rp_res.to_summary_dict()
            if out_p is not None:
                png = out_p / f"return_path_{signal_net}.png"
                render_board_view(board, RenderOptions(overlay="return_path", margin_mm=1.8), output_path=png, return_path_result=rp_res)
                out["return_path"]["overlay_png"] = str(png)

        if include_decoupling is None:
            include_decoupling = bool(
                not (power_net or signal_net) or decoupling_all_pairs or decoupling_nets
                or include_signal_nets or output_path
            )
        if include_decoupling:
            out["ownership_mode"] = "all_pairs" if decoupling_all_pairs else "nearest_ic"
            dcs = evaluate_all_decoupling_loops(
                board,
                stackup,
                all_pairs=decoupling_all_pairs,
                nets=decoupling_nets,
                include_signal_nets=include_signal_nets,
            )
            out["decoupling_loops"] = [d.to_summary_dict() for d in dcs]
            dc_png: Optional[Path] = Path(output_path) if output_path else ((out_p / "decoupling_loops.png") if out_p is not None else None)
            if dc_png is not None:
                r_dc = render_board_view(
                    board,
                    RenderOptions(overlay="decoupling", margin_mm=1.8),
                    output_path=dc_png,
                    decoupling_results=dcs,
                )
                out["decoupling_overlay_png"] = r_dc.output_path

        return json.dumps(out, ensure_ascii=False, indent=2)

    @mcp.tool()
    def diff_revisions(
        rev_a: str,
        rev_b: str,
        gerber_a: Optional[str] = None,
        gerber_b: Optional[str] = None,
        cpl_a: Optional[str] = None,
        cpl_b: Optional[str] = None,
        bom_a: Optional[str] = None,
        bom_b: Optional[str] = None,
        out_dir: Optional[str] = None,
        render: bool = False,
        render_mode: Optional[str] = None,
        max_hotspots: int = 8,
        gate: bool = False,
        check_a: Optional[str] = None,
        check_b: Optional[str] = None,
        full_json: bool = False,
    ) -> str:
        """Run a 100% read-only deterministic cross-revision diff (Rev A -> Rev B) across .epcb2, silkscreen, vias, CPL/BOM, and Gerber layers with ranked spatial hotspots and optional CI regression gate."""
        report = execute_diff_revisions(
            rev_a,
            rev_b,
            gerber_a=gerber_a,
            gerber_b=gerber_b,
            cpl_a=cpl_a,
            cpl_b=cpl_b,
            bom_a=bom_a,
            bom_b=bom_b,
            out_dir=out_dir,
            render=render,
            render_mode=render_mode,
            max_hotspots=max_hotspots,
            gate=gate,
            check_a=check_a,
            check_b=check_b,
        )
        payload = report if full_json else summarize_diff_report(report)
        return json.dumps(payload, ensure_ascii=False, indent=2 if full_json else None)

    return mcp


def run_stdio_server() -> None:
    mcp = create_mcp_server()
    mcp.run(transport="stdio")
