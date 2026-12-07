"""Native batch microscope contact-sheet renderer for eprj3-lens.

Renders a paginated grid of component-focused CAD microscope tiles into a single
high-resolution composite PNG with:
  - Deterministic, zero-guessing component group selectors (active_ics, all_ics,
    polarized, top_ics, bottom_ics, connectors, passives, top_all, bottom_all)
    or explicit ordered `--focus-grid U1,U2,Q1,...`
  - Automatic per-component board side & horizontal mirroring:
    TOP components render unflipped with top-side layers (`top_check`),
    BOTTOM components automatically render horizontally mirrored (`flip_x=True`)
    with bottom-side layers (`bottom_check`: GBL/GBS/GBP/GBO/DRL) unless
    explicit `--layers` is provided
  - Dark high-contrast per-tile header banner with Designator, side/mirror badge,
    shortened device/package, and CPL rotation angle (when `--cpl` provided)
  - Accurate millimeter scale bar and factual annotations (`pin1,pin_num,cpl_arrow,gto_strokes`)
    on every tile
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

from ..models import BBox, BoardModel, Component, FabPack
from .presets import CANVAS_BG, RGBA
from .raster import RenderOptions, _load_font, _render_single_panel

VALID_FOCUS_GROUPS: Tuple[str, ...] = (
    "active_ics",
    "all_ics",
    "polarized",
    "top_ics",
    "bottom_ics",
    "connectors",
    "passives",
    "top_all",
    "bottom_all",
)

_IC_PREFIXES = frozenset({"U", "IC"})
_ACTIVE_PREFIXES = frozenset({"U", "IC", "Q", "D", "LED"})
_CONNECTOR_PREFIXES = frozenset({"J", "CN", "CON", "P", "USB", "USBC", "TYPEC", "FPC", "HDR", "JACK"})
_PASSIVE_PREFIXES = frozenset({"R", "RN", "RP", "C", "CP", "L", "FB", "F"})
_NON_ACTIVE_MULTI_PAD_PREFIXES = frozenset(
    {
        "J", "CN", "CON", "P", "USB", "USBC", "TYPEC", "FPC", "HDR", "JACK",
        "H", "MH", "TP", "FID", "M", "S", "SW", "K", "KEY", "BTN",
        "R", "RN", "RP", "C", "CP", "L", "FB", "F", "ANT", "BT", "BAT",
    }
)
_POLARIZED_CAP_KEYWORDS = (
    "TANT", "ELEC", "ALUM", "CAP-SMD_BD", "CAP-TH_BD", "CAP-D", "CASE-A",
    "CASE-B", "CASE-C", "CASE-D", "POLAR", "SM_D", "CP_", "ECAP",
)
_POLARIZED_PIN_NAMES = frozenset({"+", "-", "A", "K", "ANODE", "CATHODE", "POS", "NEG"})


def _ref_prefix(designator: str) -> str:
    m = re.match(r"^([A-Za-z]+)", (designator or "").strip())
    return m.group(1).upper() if m else ""


def _natural_ref_key(designator: str) -> Tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]+)(\d+)(.*)$", (designator or "").strip())
    if m:
        return (m.group(1).upper(), int(m.group(2)), m.group(3).upper())
    return ((designator or "").strip().upper(), 0, "")


def _is_polarized_cap(comp: Component) -> bool:
    pref = _ref_prefix(comp.designator)
    if pref == "CP":
        return True
    if pref != "C":
        return False
    meta = f"{comp.footprint_name} {comp.device_name}".upper()
    if any(kw in meta for kw in _POLARIZED_CAP_KEYWORDS):
        return True
    for p in comp.pads:
        if p.pin_num.strip().upper() in _POLARIZED_PIN_NAMES:
            return True
    return False


def _is_connector(comp: Component) -> bool:
    pref = _ref_prefix(comp.designator)
    if pref in _CONNECTOR_PREFIXES:
        return True
    if pref == "H":
        meta = f"{comp.footprint_name} {comp.device_name}".upper()
        if any(kw in meta for kw in ("CONN", "HEADER", "USB", "FPC", "PINHDR", "HDR")):
            return True
    return False


def _matches_focus_group(comp: Component, group: str) -> bool:
    """Pure deterministic component-group membership predicate (zero guessing)."""
    pref = _ref_prefix(comp.designator)
    if group == "all_ics":
        return pref in _IC_PREFIXES
    if group == "top_ics":
        return pref in _IC_PREFIXES and int(comp.layer_id) == 1
    if group == "bottom_ics":
        return pref in _IC_PREFIXES and int(comp.layer_id) == 2
    if group == "active_ics":
        if pref in _ACTIVE_PREFIXES:
            return True
        # Also capture >=3-pad active/polarized devices (e.g. oscillators Y*, TVS*, VR*)
        # while excluding connectors, buttons, mounting holes, and passives.
        return len(comp.pads) >= 3 and pref not in _NON_ACTIVE_MULTI_PAD_PREFIXES
    if group == "polarized":
        if pref in _ACTIVE_PREFIXES or _is_connector(comp) or _is_polarized_cap(comp):
            return True
        return len(comp.pads) >= 3 and pref not in _NON_ACTIVE_MULTI_PAD_PREFIXES
    if group == "connectors":
        return _is_connector(comp)
    if group == "passives":
        return pref in _PASSIVE_PREFIXES
    if group == "top_all":
        return int(comp.layer_id) == 1
    if group == "bottom_all":
        return int(comp.layer_id) == 2
    raise ValueError(f"Unknown focus group '{group}'. Valid groups: {list(VALID_FOCUS_GROUPS)}")


def _group_sort_key(comp: Component) -> Tuple[int, int, Tuple[str, int, str]]:
    pref = _ref_prefix(comp.designator)
    if pref in _IC_PREFIXES:
        cat = 0
    elif pref == "Q":
        cat = 1
    elif pref in ("D", "LED"):
        cat = 2
    elif _is_connector(comp):
        cat = 3
    elif pref == "CP" or _is_polarized_cap(comp):
        cat = 4
    else:
        cat = 5
    return (cat, int(comp.layer_id), _natural_ref_key(comp.designator))


def select_contact_sheet_components(
    board: BoardModel,
    *,
    focus_grid: Optional[Sequence[str]] = None,
    focus_group: Optional[str] = None,
) -> Tuple[List[Component], List[str], str]:
    """Resolve explicit `--focus-grid` or deterministic `--focus-group` into components.

    Returns ``(matched_components, missing_designators, mode_label)``.
    For ``focus_grid``, caller order is strictly preserved and duplicates are deduplicated.
    """
    if focus_grid:
        lookup_upper: Dict[str, Component] = {k.upper(): v for k, v in board.components.items()}
        matched: List[Component] = []
        missing: List[str] = []
        seen: set[str] = set()
        for raw_des in focus_grid:
            des = str(raw_des).strip()
            if not des:
                continue
            key = des.upper()
            if key in seen:
                continue
            seen.add(key)
            comp = board.components.get(des) or lookup_upper.get(key)
            if comp is None:
                missing.append(des)
            else:
                matched.append(comp)
        return matched, missing, "focus_grid"

    grp = (focus_group or "active_ics").strip().lower()
    if grp not in VALID_FOCUS_GROUPS:
        raise ValueError(f"Unknown --focus-group '{focus_group}'. Valid: {list(VALID_FOCUS_GROUPS)}")
    matched = [c for c in board.components.values() if _matches_focus_group(c, grp)]
    matched.sort(key=_group_sort_key)
    return matched, [], f"focus_group:{grp}"


@dataclass
class ContactSheetOptions:
    focus_grid: Optional[List[str]] = None
    focus_group: Optional[str] = None
    cols: Optional[int] = None
    tile_size: int = 640
    max_tiles: int = 24
    page: int = 1
    margin_mm: float = 1.6
    preset: str = "all"
    layers_spec: Optional[str] = None
    source_mode: str = "eprj3"
    annotate_spec: Optional[str] = None
    halo_spec: Optional[str] = None
    grid_step_mm: Optional[float] = None
    show_grid: bool = True
    title_override: Optional[str] = None
    flip_override: Optional[bool] = None


@dataclass
class ContactSheetResult:
    output_path: Optional[str]
    width_px: int
    height_px: int
    cols: int
    rows: int
    tile_size_px: int
    render_time_ms: float
    focus_mode: str
    total_matched: int
    page: int
    total_pages: int
    rendered_count: int
    rendered_designators: List[str] = field(default_factory=list)
    omitted_designators: List[str] = field(default_factory=list)
    missing_designators: List[str] = field(default_factory=list)
    tiles: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "mode": "contact_sheet",
            "output_path": self.output_path,
            "size_px": [self.width_px, self.height_px],
            "grid": {"cols": self.cols, "rows": self.rows, "tile_size_px": self.tile_size_px},
            "focus_mode": self.focus_mode,
            "total_matched": self.total_matched,
            "page": self.page,
            "total_pages": self.total_pages,
            "rendered_count": self.rendered_count,
            "rendered_designators": self.rendered_designators,
            "omitted_designators": self.omitted_designators,
            "missing_designators": self.missing_designators,
            "render_time_ms": self.render_time_ms,
            "tiles": self.tiles,
        }


def _truncate_text_px(draw: ImageDraw.ImageDraw, text: str, font: Any, max_px: int) -> str:
    if max_px <= 16:
        return ""
    s = (text or "").strip()
    if not s:
        return ""
    tb = draw.textbbox((0, 0), s, font=font)
    if (tb[2] - tb[0]) <= max_px:
        return s
    lo, hi = 1, len(s)
    best = "…"
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = s[:mid].rstrip() + "…"
        ctb = draw.textbbox((0, 0), cand, font=font)
        if (ctb[2] - ctb[0]) <= max_px:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _fit_window_to_aspect(bbox: BBox, margin_mm: float, content_w: int, content_h: int) -> Tuple[BBox, float]:
    """Expand bbox by margin_mm and pad symmetrically to match exact (content_w, content_h) aspect ratio."""
    x0, y0, x1, y1 = bbox
    w = max(0.8, (x1 - x0) + 2.0 * margin_mm)
    h = max(0.8, (y1 - y0) + 2.0 * margin_mm)
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    target_ar = content_w / max(1.0, float(content_h))
    cur_ar = w / h
    if cur_ar < target_ar:
        w = h * target_ar
    else:
        h = w / target_ar
    win = (cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)
    scale = content_w / w
    return win, scale


def _build_tile_banner(
    tile_w: int,
    banner_h: int,
    comp: Component,
    is_bottom: bool,
    cpl_angle: Optional[float],
    flipped: Optional[bool] = None,
) -> Image.Image:
    eff_flipped = is_bottom if flipped is None else bool(flipped)
    banner = Image.new("RGBA", (tile_w, banner_h), (18, 24, 34, 255))
    draw = ImageDraw.Draw(banner, "RGBA")

    # Colored left accent stripe (coral for TOP, violet for BOT MIRRORED)
    accent: RGBA = (200, 120, 255, 255) if is_bottom else (255, 102, 74, 255)
    draw.rectangle([0, 0, 5, banner_h], fill=accent)
    draw.line([(0, banner_h - 1), (tile_w, banner_h - 1)], fill=(64, 84, 110, 255), width=1)

    font_des = _load_font(15, bold=True, text=comp.designator)
    font_badge = _load_font(11, bold=True)
    font_rot = _load_font(12, bold=True)
    font_meta = _load_font(11, bold=False, text=f"{comp.device_name}{comp.footprint_name}")

    # Row 1 left: Designator + Side badge
    x_cur = 12
    draw.text((x_cur, 5), comp.designator, fill=(246, 250, 255, 255), font=font_des)
    dt = draw.textbbox((0, 0), comp.designator, font=font_des)
    x_cur += (dt[2] - dt[0]) + 10

    if is_bottom:
        side_txt = "BOT (MIRRORED)" if eff_flipped else "BOT"
    else:
        side_txt = "TOP (MIRRORED)" if eff_flipped else "TOP"
    st = draw.textbbox((0, 0), side_txt, font=font_badge)
    sw, sh = (st[2] - st[0]) + 10, (st[3] - st[1]) + 4
    badge_bg = (72, 28, 104, 245) if is_bottom else (92, 34, 28, 245)
    badge_out = (212, 138, 255, 255) if is_bottom else (255, 126, 98, 255)
    draw.rounded_rectangle([x_cur, 6, x_cur + sw, 6 + sh], radius=4, fill=badge_bg, outline=badge_out, width=1)
    draw.text((x_cur + 5, 7), side_txt, fill=(252, 246, 255, 255), font=font_badge)

    # Row 1 right: CPL angle (when --cpl provided) or PCB angle
    if cpl_angle is not None:
        rot_txt = f"CPL: {cpl_angle % 360.0:.1f}°"
        rot_col: RGBA = (0, 242, 255, 255)
    else:
        rot_txt = f"PCB: {comp.angle % 360.0:.1f}°"
        rot_col = (165, 195, 224, 255)
    rt = draw.textbbox((0, 0), rot_txt, font=font_rot)
    rw = rt[2] - rt[0]
    draw.text((tile_w - rw - 10, 7), rot_txt, fill=rot_col, font=font_rot)

    # Row 2 left: shortened device / package, Row 2 right: position + pad count
    pos_txt = f"({comp.x:.1f},{comp.y:.1f})mm · {len(comp.pads)}p"
    pt = draw.textbbox((0, 0), pos_txt, font=font_meta)
    pw = pt[2] - pt[0]
    draw.text((tile_w - pw - 10, 27), pos_txt, fill=(138, 168, 198, 255), font=font_meta)

    dev = (comp.device_name or "").strip()
    fp = (comp.footprint_name or "").strip()
    if dev and fp and dev.upper() != fp.upper():
        meta_raw = f"{dev} · {fp}"
    else:
        meta_raw = dev or fp or "—"
    avail_meta_w = max(40, tile_w - pw - 28)
    meta_txt = _truncate_text_px(draw, meta_raw, font_meta, avail_meta_w)
    draw.text((12, 27), meta_txt, fill=(180, 202, 226, 255), font=font_meta)

    return banner


def render_contact_sheet(
    board: BoardModel,
    options: ContactSheetOptions,
    output_path: Optional[str | Path] = None,
    fab_pack: Optional[FabPack] = None,
) -> ContactSheetResult:
    """Render a paginated batch microscope contact sheet PNG and return structured manifest."""
    t0 = time.perf_counter()

    matched, missing, focus_mode = select_contact_sheet_components(
        board,
        focus_grid=options.focus_grid,
        focus_group=options.focus_group,
    )
    total_matched = len(matched)
    max_tiles = max(1, int(options.max_tiles))
    tile_size = max(256, int(options.tile_size))
    page = max(1, int(options.page))
    total_pages = max(1, math.ceil(total_matched / max_tiles)) if total_matched > 0 else 1

    start_idx = (page - 1) * max_tiles
    end_idx = start_idx + max_tiles
    page_comps = matched[start_idx:end_idx] if start_idx < total_matched else []
    omitted_comps = [c.designator for i, c in enumerate(matched) if i < start_idx or i >= end_idx]

    # CPL angle lookup
    cpl_rot_map: Dict[str, float] = {}
    if fab_pack is not None and fab_pack.cpl:
        for entry in fab_pack.cpl:
            if entry.rotation is not None:
                cpl_rot_map[entry.designator.strip().upper()] = float(entry.rotation)

    # Determine grid columns & rows
    n_render = len(page_comps)
    if options.cols is not None and int(options.cols) > 0:
        cols = int(options.cols)
    else:
        if n_render <= 1:
            cols = 1
        elif n_render == 2:
            cols = 2
        elif n_render <= 6:
            cols = 3
        else:
            cols = 4
    rows = max(1, math.ceil(n_render / cols)) if n_render > 0 else 1

    sheet_header_h = 58
    outer_pad = 12
    gap = 10
    banner_h = 46
    tile_canvas_h = tile_size - banner_h
    vp_pads = (38, 6, 8, 24)
    content_w = tile_size - vp_pads[0] - vp_pads[2]
    content_h = tile_canvas_h - vp_pads[1] - vp_pads[3]

    total_w = outer_pad * 2 + cols * tile_size + (cols - 1) * gap
    total_h = sheet_header_h + outer_pad * 2 + rows * tile_size + (rows - 1) * gap
    if n_render == 0:
        total_w = max(720, tile_size + outer_pad * 2)
        total_h = sheet_header_h + 220

    sheet = Image.new("RGBA", (total_w, total_h), (10, 13, 19, 255))
    sdraw = ImageDraw.Draw(sheet, "RGBA")

    # Sheet-level top header banner
    sdraw.rectangle([0, 0, total_w, sheet_header_h], fill=(14, 19, 28, 255))
    sdraw.line([(0, sheet_header_h - 1), (total_w, sheet_header_h - 1)], fill=(64, 86, 114, 255), width=2)
    title_str = options.title_override or f"eprj3-lens Contact Sheet — {board.title} [{focus_mode}]"
    sub_str = (
        f"Rendered {n_render}/{total_matched} components (Page {page}/{total_pages}) | "
        f"TOP = normal view, BOT = auto horizontally mirrored (GBL/GBS/GBP/GBO)"
    )
    if missing:
        sub_str += f" | Missing: {','.join(missing[:6])}"
    ft = _load_font(16, bold=True, text=title_str)
    fs = _load_font(12, bold=False, text=sub_str)
    sdraw.text((14, 8), _truncate_text_px(sdraw, title_str, ft, total_w - 310), fill=(242, 248, 255, 255), font=ft)
    sdraw.text((14, 33), _truncate_text_px(sdraw, sub_str, fs, total_w - 28), fill=(154, 182, 212, 255), font=fs)

    # Right compact legend chips in header
    chip_font = _load_font(11, bold=True)
    chips = [
        ("P1", (255, 214, 0, 255)),
        ("CPL", (0, 240, 255, 255)),
        ("TOP", (255, 102, 74, 255)),
        ("BOT-MIR", (200, 120, 255, 255)),
    ]
    cx_r = total_w - 14
    for lbl, col in reversed(chips):
        tb = sdraw.textbbox((0, 0), lbl, font=chip_font)
        cw = (tb[2] - tb[0]) + 18
        cx_r -= cw
        sdraw.rounded_rectangle([cx_r, 10, cx_r + cw, 28], radius=4, fill=(22, 30, 44, 240), outline=col, width=1)
        sdraw.rectangle([cx_r + 4, 15, cx_r + 10, 23], fill=col)
        sdraw.text((cx_r + 14, 12), lbl, fill=(236, 244, 252, 255), font=chip_font)
        cx_r -= 6

    if options.annotate_spec is not None:
        effective_annotate = options.annotate_spec
    elif options.layers_spec:
        # When caller explicitly asks for custom --layers (e.g. pure mask GBS:1 / GTL,GTS),
        # keep the view unobstructed unless --annotate is explicitly requested.
        effective_annotate = "none"
    else:
        effective_annotate = "pin1,pin_num,cpl_arrow,gto_strokes"

    tiles_meta: List[Dict[str, Any]] = []
    if n_render == 0:
        if total_matched > 0:
            msg = f"Page {page} out of range (1..{total_pages}) — {total_matched} components matched {focus_mode}."
        else:
            msg = f"No components matched {focus_mode}."
        if missing:
            msg += f" Missing designators: {', '.join(missing)}"
        mf = _load_font(15, bold=True, text=msg)
        sdraw.text((24, sheet_header_h + 80), msg, fill=(220, 230, 242, 255), font=mf)
    else:
        for idx, comp in enumerate(page_comps):
            r_idx = idx // cols
            c_idx = idx % cols
            tx = outer_pad + c_idx * (tile_size + gap)
            ty = sheet_header_h + outer_pad + r_idx * (tile_size + gap)

            is_bot = int(comp.layer_id) == 2
            cpl_ang = cpl_rot_map.get(comp.designator.strip().upper())

            # Auto per-component side layers when using default/auto preset and no explicit --layers
            if options.layers_spec:
                tile_preset = options.preset
                tile_layers = options.layers_spec
            elif (options.preset or "all").strip().lower() in ("all", "auto", ""):
                tile_preset = "bottom_check" if is_bot else "top_check"
                tile_layers = None
            else:
                tile_preset = options.preset
                tile_layers = None

            # Adaptive margin so small passives/ICs keep readable context without dwarfing large connectors
            bw = max(0.2, comp.bbox[2] - comp.bbox[0])
            bh = max(0.2, comp.bbox[3] - comp.bbox[1])
            eff_margin = max(float(options.margin_mm), min(3.0, 0.22 * max(bw, bh)))
            win, scale = _fit_window_to_aspect(comp.bbox, eff_margin, content_w, content_h)

            eff_flip = is_bot if options.flip_override is None else bool(options.flip_override)
            tile_opts = RenderOptions(
                preset=tile_preset,
                layers_spec=tile_layers,
                flip_x=eff_flip,
                source_mode=options.source_mode,
                focus_component=comp.designator,
                margin_mm=eff_margin,
                grid_step_mm=options.grid_step_mm,
                halo_spec=options.halo_spec,
                annotate_spec=effective_annotate,
                show_grid=options.show_grid,
                show_labels=True,
                show_legend=False,
                show_minimap=False,
            )

            panel_img, vp, _, _, _, _, _ = _render_single_panel(
                board,
                tile_opts,
                fab_pack=fab_pack,
                forced_win=win,
                forced_scale=scale,
                viewport_pads=vp_pads,
                draw_header=False,
                draw_flip_badge=False,
                draw_scale_bar=True,
            )

            # Ensure exact (tile_size, tile_canvas_h) crop/pad (rounding safety by <= 1 px)
            if panel_img.size != (tile_size, tile_canvas_h):
                fixed = Image.new("RGBA", (tile_size, tile_canvas_h), CANVAS_BG)
                fixed.paste(panel_img.crop((0, 0, min(panel_img.width, tile_size), min(panel_img.height, tile_canvas_h))), (0, 0))
                panel_img = fixed

            banner = _build_tile_banner(tile_size, banner_h, comp, is_bot, cpl_ang, flipped=eff_flip)

            tile_img = Image.new("RGBA", (tile_size, tile_size), CANVAS_BG)
            tile_img.paste(banner, (0, 0))
            tile_img.paste(panel_img, (0, banner_h))

            # Crisp tile border
            tdraw = ImageDraw.Draw(tile_img, "RGBA")
            border_col: RGBA = (146, 94, 198, 255) if is_bot else (86, 110, 138, 255)
            tdraw.rectangle([0, 0, tile_size - 1, tile_size - 1], outline=border_col, width=2)

            sheet.paste(tile_img, (tx, ty))

            p1_pad = next((p for p in comp.pads if p.pin_num.upper() in ("1", "A1")), None)
            pin1_name = (
                (p1_pad.pin_name if p1_pad is not None and p1_pad.pin_name else "")
                or comp.pin_names.get("1", "")
                or comp.pin_names.get("A1", "")
            )
            tile_entry: Dict[str, Any] = {
                "designator": comp.designator,
                "side": "BOT" if is_bot else "TOP",
                "flipped": eff_flip,
                "preset_used": tile_layers if tile_layers else tile_preset,
                "device": comp.device_name,
                "footprint": comp.footprint_name,
                "x_mm": round(comp.x, 3),
                "y_mm": round(comp.y, 3),
                "pcb_angle_deg": round(float(comp.angle) % 360.0, 2),
                "cpl_angle_deg": round(float(cpl_ang) % 360.0, 2) if cpl_ang is not None else None,
                "scale_px_per_mm": round(float(vp.scale), 2),
                "window_bbox_mm": [round(v, 3) for v in vp.bbox],
            }
            if comp.value:
                tile_entry["value"] = comp.value
            if comp.mpn:
                tile_entry["mpn"] = comp.mpn
            if pin1_name:
                tile_entry["pin1_name"] = pin1_name
            tiles_meta.append(tile_entry)

    out_str: Optional[str] = None
    if output_path is not None:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        sheet.convert("RGB").save(out_p, format="PNG", optimize=False)
        out_str = str(out_p)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return ContactSheetResult(
        output_path=out_str,
        width_px=total_w,
        height_px=total_h,
        cols=cols,
        rows=rows,
        tile_size_px=tile_size,
        render_time_ms=elapsed_ms,
        focus_mode=focus_mode,
        total_matched=total_matched,
        page=page,
        total_pages=total_pages,
        rendered_count=n_render,
        rendered_designators=[c.designator for c in page_comps],
        omitted_designators=omitted_comps,
        missing_designators=missing,
        tiles=tiles_meta,
    )
