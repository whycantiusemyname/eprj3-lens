"""Parsers for EasyEDA Pro (.eprj3/.epcb2/.esch2), RS-274X Gerber, Excellon, and BOM/CPL."""

from .eprj3 import discover_project_files, parse_doc_sections, parse_eprj3
from .excellon import detect_duplicate_drill_files, parse_excellon_file, parse_excellon_text
from .fab_pack import load_fab_pack, load_gerber_pack, parse_bom_csv, parse_cpl_csv
from .gerber import infer_layer_role, parse_gerber_file, parse_gerber_text

__all__ = [
    "discover_project_files",
    "parse_doc_sections",
    "parse_eprj3",
    "infer_layer_role",
    "parse_gerber_file",
    "parse_gerber_text",
    "parse_excellon_file",
    "parse_excellon_text",
    "detect_duplicate_drill_files",
    "load_gerber_pack",
    "load_fab_pack",
    "parse_bom_csv",
    "parse_cpl_csv",
]
