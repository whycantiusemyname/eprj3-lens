"""Example external custom rule plugin for `eprj3-lens check --rules examples/custom_rules_demo.py`.

Demonstrates how a hardware engineer or AI agent writes project-specific deterministic
assertions in ~20 lines of Python reusing CheckContext's 4 read-only fixtures
(`board`, `spatial`, `fab`, `physics`).
"""

from __future__ import annotations

from eprj3_lens.rules import CheckContext, Finding, rule
from eprj3_lens.spatial import track_to_polygon


@rule(
    id="custom.power_trace_min_clearance",
    category="geometry",
    tags=["custom", "power"],
    default_params={"power_net": "VBUS", "min_clearance_mm": 0.50},
    description="Deterministic edge-to-edge clearance check from a power rail to all other copper tracks.",
)
def check_power_clearance(ctx: CheckContext) -> list[Finding]:
    pwr_net = str(ctx.params["power_net"])
    min_clr = float(ctx.params["min_clearance_mm"])
    pwr_tracks = [(t, track_to_polygon(t)) for t in ctx.board.tracks if t.net == pwr_net]
    other_tracks = [(t, track_to_polygon(t)) for t in ctx.board.tracks if t.net and t.net != pwr_net]

    findings: list[Finding] = []
    for pt, pg in pwr_tracks:
        for ot, og in other_tracks:
            if pt.layer_id != ot.layer_id:
                continue
            dist = pg.distance(og)
            if dist < min_clr:
                mid = pg.union(og).centroid
                findings.append(
                    Finding(
                        rule_id="custom.power_trace_min_clearance",
                        severity="ERROR",
                        message=f"{pwr_net} track {pt.track_id} is {dist:.3f} mm from {ot.net} track {ot.track_id} (< {min_clr:.2f} mm)",
                        location_mm=(round(mid.x, 3), round(mid.y, 3)),
                        bbox_mm=tuple(round(v, 3) for v in pg.union(og).bounds),
                        metrics={"distance_mm": round(dist, 4), "min_required_mm": min_clr, "other_net": ot.net},
                    )
                )
                break
    return findings


@rule(
    id="custom.clock_continuous_ref",
    category="physics",
    tags=["custom", "si"],
    default_params={"signal_net": "CLK_100M", "ref_net": "GND", "max_detour": 1.10},
    description="Assert a named high-speed clock has zero reference-plane splits and detour <= max_detour.",
)
def check_clock_reference(ctx: CheckContext) -> list[Finding]:
    sig = str(ctx.params["signal_net"])
    if sig not in ctx.board.nets:
        return []
    rp = ctx.physics.analyze_return_path(sig, reference_net=str(ctx.params["ref_net"]))
    max_det = float(ctx.params["max_detour"])
    if rp.has_split_crossing or not rp.connected or rp.detour_ratio > max_det:
        center = rp.split_crossings[0].center_mm if rp.split_crossings else None
        return [
            Finding(
                rule_id="custom.clock_continuous_ref",
                severity="ERROR",
                message=f"Clock '{sig}' crosses {len(rp.split_crossings)} split(s) in '{rp.reference_net}' (detour={rp.detour_ratio:.2f}x > {max_det:.2f}x)",
                location_mm=center,
                metrics={"splits": len(rp.split_crossings), "detour_ratio": round(rp.detour_ratio, 3)},
                suggested_view={"overlay": "return_path", "overlay_net": sig, "ref_net": rp.reference_net},
            )
        ]
    return []
