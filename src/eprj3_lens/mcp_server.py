"""Lightweight native stdio MCP server for eprj3-lens.

Exposes only 5 high-level engineer-grade observation, slicing, and verification tools
(avoiding fine-grained drawing-tool bloat so multimodal agents stay focused and fast).
"""

from __future__ import annotations

import json
from typing import List, Optional

from .parsers import load_fab_pack, parse_eprj3
from .renderer import RenderOptions, generate_workbench_html, render_board_view
from .spatial import board_summary, slice_board
from .verifier import verify_board_and_fab


def create_mcp_server():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("eprj3-lens")

    @mcp.tool()
    def inspect_board_summary(project_path: str) -> str:
        """Return a compact high-level JSON overview of an EasyEDA Pro (.eprj3/.epcb2) board.

        Use this first instead of reading thousands of raw .epcb2 lines.
        """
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
    ) -> str:
        """Render a 100-300ms offline engineer microscope PNG (6 views: presets, net highlight, GND islands, zoom+ruler, Gerber XOR)."""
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
    ) -> str:
        """Generate an interactive offline single-file HTML5 CAD microscope workbench."""
        board = parse_eprj3(project_path)
        fab = load_fab_pack(gerber_path, bom_path=bom_path, cpl_path=cpl_path) if gerber_path else None
        report = verify_board_and_fab(board, fab_pack=fab, out_dir=None, run_format_validate=False)
        out = generate_workbench_html(board, output_path, fab_pack=fab, verify_report=report)
        return json.dumps({"workbench_html": out, "findings_embedded": len(report["findings"])}, ensure_ascii=False)

    return mcp


def run_stdio_server() -> None:
    mcp = create_mcp_server()
    mcp.run(transport="stdio")
