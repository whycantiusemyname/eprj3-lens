"""Fab production pack loader: Gerber zip/dir + BOM CSV + CPL CSV."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..models import BomEntry, CplEntry, DrillFile, FabPack, GerberLayer
from .excellon import parse_excellon_text
from .gerber import infer_layer_role, parse_gerber_text

GERBER_EXTENSIONS = {
    ".gtl", ".gbl", ".gto", ".gbo", ".gts", ".gbs", ".gtp", ".gbp",
    ".gko", ".gm1", ".gme", ".gdl", ".gta", ".gba", ".g1", ".g2", ".g3", ".g4",
    ".gbr", ".ger",
}
DRILL_EXTENSIONS = {".drl", ".xln", ".exc"}


def _is_drill_filename(name: str) -> bool:
    low = name.lower()
    if any(low.endswith(ext) for ext in DRILL_EXTENSIONS):
        return True
    if low.endswith(".txt") and ("drill" in low or "pth" in low or "npth" in low):
        return True
    return False


def _is_gerber_filename(name: str) -> bool:
    low = name.lower()
    # Skip drill drawing (GDD) from manufacturing copper/mask roles unless needed
    if low.endswith(".gdd"):
        return False
    return any(low.endswith(ext) for ext in GERBER_EXTENSIONS)


def load_gerber_pack(path: str | Path) -> FabPack:
    """Load Gerber layers & Excellon drills from a .zip file or directory."""
    if path is None or not str(path).strip():
        raise FileNotFoundError("Gerber pack path must not be empty")
    p = Path(path)
    pack = FabPack(source_path=str(p))

    entries: List[Tuple[str, str]] = []
    if p.is_file() and p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                fname = Path(info.filename).name
                if _is_drill_filename(fname) or _is_gerber_filename(fname):
                    text = zf.read(info.filename).decode("utf-8", errors="replace")
                    entries.append((info.filename, text))
    elif p.is_dir():
        for fp in sorted(p.rglob("*")):
            try:
                if not fp.is_file():
                    continue
            except OSError:
                continue
            fname = fp.name
            if _is_drill_filename(fname) or _is_gerber_filename(fname):
                text = fp.read_text(encoding="utf-8", errors="replace")
                entries.append((str(fp.relative_to(p)), text))
    else:
        raise FileNotFoundError(f"Gerber pack not found: {p}")

    for rel_name, text in entries:
        fname = Path(rel_name).name
        if _is_drill_filename(fname):
            df: DrillFile = parse_excellon_text(text, filename=rel_name)
            pack.drill_files.append(df)
        elif _is_gerber_filename(fname):
            gl: GerberLayer = parse_gerber_text(text, filename=rel_name)
            pack.all_gerbers.append(gl)
            if gl.layer_role != "OTHER":
                # Keep the first (or richer) layer for each canonical role
                prev = pack.gerbers.get(gl.layer_role)
                if prev is None or len(gl.primitives) > len(prev.primitives):
                    pack.gerbers[gl.layer_role] = gl

    return pack


def _parse_mm_value(raw: str) -> float:
    s = (raw or "").strip().lower()
    if not s:
        return 0.0
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*(mm|mil|in|inch)?$", s)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2) or "mm"
    if unit == "mil":
        return val * 0.0254
    if unit in ("in", "inch"):
        return val * 25.4
    return val


def _detect_delimiter(sample: str) -> str:
    if "\t" in sample and sample.count("\t") > sample.count(","):
        return "\t"
    return ","


def _read_csv_rows(path: Path) -> List[Dict[str, str]]:
    raw_bytes = path.read_bytes()
    # Handle UTF-16 (LCEDA raw BOM/CPL sometimes uses UTF-16LE) or UTF-8-SIG
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw_bytes.decode("utf-16", errors="replace")
    else:
        text = raw_bytes.decode("utf-8-sig", errors="replace")
    first_line = text.splitlines()[0] if text.splitlines() else ""
    delim = _detect_delimiter(first_line)
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    rows = []
    for row in reader:
        cleaned = {
            (k.strip().lstrip("\ufeff") if k else ""): (v.strip() if v else "")
            for k, v in row.items()
        }
        if any(cleaned.values()):
            rows.append(cleaned)
    return rows


def parse_bom_csv(path: str | Path) -> List[BomEntry]:
    """Parse JLCPCB or EasyEDA Pro BOM CSV into BomEntry records."""
    rows = _read_csv_rows(Path(path))
    out: List[BomEntry] = []
    for r in rows:
        des_str = (
            r.get("Designator")
            or r.get("designator")
            or r.get("Ref")
            or r.get("位号")
            or ""
        )
        if not des_str:
            continue
        des_list = [d.strip() for d in re.split(r"[,;\s]+", des_str) if d.strip()]
        comment = r.get("Comment") or r.get("Value") or r.get("Name") or ""
        fp = r.get("Footprint") or r.get("封装") or ""
        lcsc = (
            r.get("LCSC Part #")
            or r.get("Supplier Part")
            or r.get("LCSC")
            or r.get("立创商城编号")
            or ""
        )
        qty_raw = r.get("Quantity") or r.get("Qty") or r.get("数量") or ""
        try:
            qty = int(qty_raw) if qty_raw else len(des_list)
        except ValueError:
            qty = len(des_list)
        out.append(
            BomEntry(
                designators=des_list,
                comment=comment,
                footprint=fp,
                lcsc_part=lcsc,
                quantity=qty,
            )
        )
    return out


def parse_cpl_csv(path: str | Path) -> List[CplEntry]:
    """Parse JLCPCB or EasyEDA Pro CPL (pick-and-place) CSV."""
    rows = _read_csv_rows(Path(path))
    out: List[CplEntry] = []
    for r in rows:
        des = r.get("Designator") or r.get("Ref") or r.get("位号") or ""
        if not des:
            continue
        mx = _parse_mm_value(r.get("Mid X") or r.get("PosX") or r.get("Center-X(mm)") or "0")
        my = _parse_mm_value(r.get("Mid Y") or r.get("PosY") or r.get("Center-Y(mm)") or "0")
        layer = r.get("Layer") or r.get("Side") or "Top"
        rot_str = r.get("Rotation") or r.get("Rot") or "0"
        try:
            rot = float(re.sub(r"[^0-9.\-+]", "", rot_str) or "0")
        except ValueError:
            rot = 0.0
        out.append(
            CplEntry(
                designator=des,
                mid_x=mx,
                mid_y=my,
                layer=layer,
                rotation=rot,
            )
        )
    return out


def load_fab_pack(
    gerber_path: Optional[str | Path] = None,
    bom_path: Optional[str | Path] = None,
    cpl_path: Optional[str | Path] = None,
) -> FabPack:
    """Load Gerber + Excellon + optional BOM/CPL CSVs (CPL/BOM also work standalone without Gerber)."""
    if gerber_path:
        pack = load_gerber_pack(gerber_path)
    else:
        pack = FabPack(source_path=str(cpl_path or bom_path or ""))
    if bom_path and Path(bom_path).is_file():
        pack.bom = parse_bom_csv(bom_path)
    if cpl_path and Path(cpl_path).is_file():
        pack.cpl = parse_cpl_csv(cpl_path)
    return pack
