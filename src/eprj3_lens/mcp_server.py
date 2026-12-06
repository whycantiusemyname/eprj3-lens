"""Lightweight native stdio MCP server for eprj3-lens (7 high-level engineer tools).

Exposes only 7 concise, high-level tools covering visual microscopy, spatial slicing,
source-vs-Gerber cross-verification, 2D quasi-static physics (IR-drop / thermal / return-path /
decoupling), and safe surgical physics autofix.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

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
from .renderer import RenderOptions, generate_workbench_html, render_board_view
from .spatial import board_summary, slice_board
from .verifier import verify_board_and_fab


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
    ) -> str:
        """Extract a compact spatial semantic JSON slice around a component, net, or mm bounding box."""
        board = parse_eprj3(project_path)
        bb = tuple(bbox_mm) if (bbox_mm and len(bbox_mm) == 4) else None
        res = slice_board(
            board,
            component=component,
            net=net,
            bbox=bb,  # type: ignore[arg-type]
            margin_mm=margin_mm,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def render_view(
        project_path: str,
        output_path: str,
        preset: str = "all",
        focus_component: Optional[str] = None,
        focus_net: Optional[str] = None,
        focus_bbox_mm: Optional[List[float]] = None,
        margin_mm: float = 2.0,
        scale_px_per_mm: Optional[float] = None,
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
        """Render offline engineer microscope or physics overlay PNG (presets, net highlight, GND islands, Gerber XOR, ir_drop, return_path)."""
        board = parse_eprj3(project_path)
        fab = load_fab_pack(diff_gerber_path) if diff_gerber_path else None
        bb = tuple(focus_bbox_mm) if (focus_bbox_mm and len(focus_bbox_mm) == 4) else None
        opts = RenderOptions(
            preset=preset,
            focus_component=focus_component,
            focus_net=focus_net,
            focus_bbox=bb,  # type: ignore[arg-type]
            margin_mm=margin_mm,
            scale_px_per_mm=scale_px_per_mm,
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
        res = render_board_view(board, opts, output_path=output_path, fab_pack=fab)
        return json.dumps(
            {
                "output_path": res.output_path,
                "size_px": [res.width_px, res.height_px],
                "scale_px_per_mm": res.scale_px_per_mm,
                "render_time_ms": res.render_time_ms,
                "focus": res.focus_label,
                "preset": res.preset,
                "island_report": res.island_report,
                "diff_stats": res.diff_stats,
                "physics_report": res.physics_report,
            },
            ensure_ascii=False,
            indent=2,
        )

    @mcp.tool()
    def verify_production_pack(
        project_path: str,
        gerber_path: Optional[str] = None,
        bom_path: Optional[str] = None,
        cpl_path: Optional[str] = None,
        out_dir: Optional[str] = None,
        run_format_validate: bool = True,
    ) -> str:
        """Run full cross-equivalence audit (.esch2/.epcb2 vs Gerber/DRL/BOM/CPL) and auto-render defect hotspot PNGs."""
        board = parse_eprj3(project_path)
        fab = load_fab_pack(gerber_path, bom_path=bom_path, cpl_path=cpl_path) if gerber_path else None
        report = verify_board_and_fab(
            board,
            fab_pack=fab,
            out_dir=out_dir,
            run_format_validate=run_format_validate,
        )
        return json.dumps(report, ensure_ascii=False, indent=2)

    @mcp.tool()
    def generate_workbench(
        project_path: str,
        output_path: str,
        gerber_path: Optional[str] = None,
        bom_path: Optional[str] = None,
        cpl_path: Optional[str] = None,
        ir_net: Optional[str] = None,
        current_a: float = 1.5,
        voltage_v: float = 5.0,
        copper: str = "1oz",
        substrate: str = "FR4",
        return_signal: Optional[str] = None,
        ref_net: str = "GND",
    ) -> str:
        """Generate an interactive offline single-file HTML5 CAD microscope + physics workbench."""
        board = parse_eprj3(project_path)
        fab = load_fab_pack(gerber_path, bom_path=bom_path, cpl_path=cpl_path) if gerber_path else None
        report = verify_board_and_fab(board, fab_pack=fab, out_dir=None, run_format_validate=False)
        ir_res = None
        if ir_net:
            stackup = StackupConfig.from_copper(copper=copper, substrate=substrate)  # type: ignore[arg-type]
            ports = infer_rail_ports(board, ir_net, nominal_voltage_v=voltage_v, current_a=current_a)
            ir_res = solve_rail_ir_drop(board, RailConfig(net_name=ir_net, nominal_voltage_v=voltage_v, ports=ports), stackup)
        rp_res = None
        if return_signal:
            sl, rl = auto_detect_signal_and_ref_layers(board, return_signal, ref_net)
            rp_res = analyze_return_path(board, ReturnPathSpec(signal_net=return_signal, reference_net=ref_net, signal_layer=sl, reference_layer=rl))
        out = generate_workbench_html(board, output_path, fab_pack=fab, verify_report=report, ir_result=ir_res, return_path_result=rp_res)
        return json.dumps({"workbench_html": out, "findings_embedded": len(report["findings"])}, ensure_ascii=False)

    @mcp.tool()
    def analyze_physics(
        project_path: str,
        power_net: Optional[str] = None,
        current_a: float = 1.5,
        voltage_v: float = 5.0,
        copper: str = "1oz",
        substrate: str = "FR4",
        source_port: Optional[str] = None,
        sink_port: Optional[str] = None,
        signal_net: Optional[str] = None,
        ref_net: str = "GND",
        include_decoupling: bool = True,
        sweep_coppers: bool = False,
        out_dir: Optional[str] = None,
    ) -> str:
        """Run 2D DC IR-Drop + IPC-2152 thermal + copper sweep + 8-neighbor return-path geodesic + decoupling loop analysis."""
        board = parse_eprj3(project_path)
        stackup = StackupConfig.from_copper(copper=copper, substrate=substrate)  # type: ignore[arg-type]
        out: Dict[str, Any] = {"board_title": board.title}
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
                rows = sweep_copper_weights(board, rail, base_stackup=stackup)
                out["copper_sweep"] = [{k: v for k, v in r.items() if k != "result"} for r in rows]

        if signal_net:
            sl, rl = auto_detect_signal_and_ref_layers(board, signal_net, ref_net)
            rp_res = analyze_return_path(board, ReturnPathSpec(signal_net=signal_net, reference_net=ref_net, signal_layer=sl, reference_layer=rl))
            out["return_path"] = rp_res.to_summary_dict()
            if out_p is not None:
                png = out_p / f"return_path_{signal_net}.png"
                render_board_view(board, RenderOptions(overlay="return_path", margin_mm=1.8), output_path=png, return_path_result=rp_res)
                out["return_path"]["overlay_png"] = str(png)

        if include_decoupling:
            dcs = evaluate_all_decoupling_loops(board, stackup)
            out["decoupling_loops"] = [d.to_summary_dict() for d in dcs]

        return json.dumps(out, ensure_ascii=False, indent=2)

    @mcp.tool()
    def autofix_physics(
        project_path: str,
        output_epcb2_path: str,
        power_net: Optional[str] = None,
        current_a: float = 1.5,
        voltage_v: float = 5.0,
        copper: str = "1oz",
        substrate: str = "FR4",
        signal_net: Optional[str] = None,
        ref_net: str = "GND",
        target_delta_t_c: float = 8.0,
        run_format_validate: bool = True,
    ) -> str:
        """Surgically patch .epcb2 (widen hot traces, add parallel vias, bridge GND splits), validate via lceda-pro, and return before/after physics metrics."""
        board_before = parse_eprj3(project_path)
        stackup = StackupConfig.from_copper(copper=copper, substrate=substrate)  # type: ignore[arg-type]
        rail = None
        ir_before = None
        if power_net:
            ports = infer_rail_ports(board_before, power_net, nominal_voltage_v=voltage_v, current_a=current_a)
            rail = RailConfig(net_name=power_net, nominal_voltage_v=voltage_v, ports=ports)
            ir_before = solve_rail_ir_drop(board_before, rail, stackup)
        rp_spec = None
        rp_before = None
        if signal_net:
            sl, rl = auto_detect_signal_and_ref_layers(board_before, signal_net, ref_net)
            rp_spec = ReturnPathSpec(signal_net=signal_net, reference_net=ref_net, signal_layer=sl, reference_layer=rl)
            rp_before = analyze_return_path(board_before, rp_spec)

        fix_res = apply_physics_autofix(
            board_before,
            output_epcb2_path=output_epcb2_path,
            stackup=stackup,
            rail_results=[ir_before] if ir_before else None,
            return_path_results=[rp_before] if rp_before else None,
            target_delta_t_c=target_delta_t_c,
            run_validate=run_format_validate,
        )
        board_after = parse_eprj3(output_epcb2_path)
        ir_after = solve_rail_ir_drop(board_after, rail, stackup) if rail else None
        rp_after = analyze_return_path(board_after, rp_spec) if rp_spec else None

        return json.dumps(
            {
                "fixed_epcb2_path": fix_res["fixed_epcb2_path"],
                "validation": fix_res["validation"],
                "actions": fix_res["actions"],
                "before_ir": ir_before.to_summary_dict() if ir_before else None,
                "after_ir": ir_after.to_summary_dict() if ir_after else None,
                "before_return_path": rp_before.to_summary_dict() if rp_before else None,
                "after_return_path": rp_after.to_summary_dict() if rp_after else None,
            },
            ensure_ascii=False,
            indent=2,
        )

    return mcp


def run_stdio_server() -> None:
    mcp = create_mcp_server()
    mcp.run(transport="stdio")
