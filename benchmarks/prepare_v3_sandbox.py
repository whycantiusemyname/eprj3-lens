"""Unified External-Vault & Path-Scrubbed Proxy Sandbox Builder for `eprj3-lens-bench v3-Extreme`.

Ironclad Single-Variable Pure-Vision Ablation (`G2 - G1 = PURE VISION ONLY`):
  - BOTH `G1` AND `G2` are physically isolated from raw board files (`.epcb2`, `.esch2`,
    `Gerber.zip`, `BOM.csv`, `CPL.csv`), which reside strictly inside an external Vault
    (`%TEMP%\\eprj3_v3_vault_<run_id>\\` or `--vault-dir`).
  - Every task sandbox (`<sandbox_root>\\<GROUP>\\XCASE-XX\\`) contains ONLY:
      `task_prompt.md`, `output_schema.json`, `lens_v3.py`, and empty `work/`.
  - Randomized neutral IDs (`XCASE-01..XCASE-14`) per group with frozen external blind maps
    under `%TEMP%\\eprj3_v3_maps_<run_id>\\blind_map_<GROUP>.json`.
  - `G1` whitelist: `summary`, `check`, `slice`, `physics`, `cpl` (structured CPL query).
  - `G2` whitelist: exact same `summary`, `check`, `slice`, `physics`, `cpl`, PLUS `view`
    (cleanly forwarding Track A's optional `--contact-sheet`/`--focus-grid`/`--focus-group`
    flags on `view` and optional `diff` subcommand when present in `eprj3_lens.cli`).
  - Hard Security Controls in `lens_v3.py`:
      * Strict per-subcommand exact flag allowlist (NO denylist, NO argparse prefix
        abbreviations such as `--out`, `--out-d`, `--gerb`, `--comp`, `--rul`, `--json-o`).
      * Attached short-option normalization (`-o<path>`): unconditionally rejected in `G1`
        across EVERY subcommand; normalized and strictly validated into `work/` in `G2`.
      * ZERO hardcoded vault/repo/maps paths or real board slugs inside sandboxed `lens_v3.py`;
        registry path is injected via `EPRJ3_V3_PROXY_CONFIG` and `scrub_tokens` live strictly
        in the external `v3_vault_registry_<GROUP>.json`.
      * Case-insensitive regex scrubbing of all vault paths, repo paths, and real board slugs
        from both stdout & stderr.
      * Symmetrical redaction of `.epcb2` `angle` fields from `slice` (`components[]`, `pads[]`)
        and `summary` (`key_components[]`) in BOTH `G1` and `G2` so `cpl` is the sole structured
        source of rotation angles (closing the pure-text `slice.angle != cpl.rotation` shortcut).
      * Appends immutable JSONL audit records to external `v3_proxy_log.jsonl`.
"""

from __future__ import annotations

import argparse
import datetime
import json
import random
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .prepare_sandbox import (
    BENCH_ROOT,
    OUTPUT_SCHEMA,
    REPO_ROOT,
    SUBMISSION_SCHEMA_PATH,
    _stage_neutral_board,
)

V3_TASKS_PATH = BENCH_ROOT / "tasks" / "v3_extreme_tasks.json"
DEFAULT_TEMP_ROOT = Path(tempfile.gettempdir())

# Board slugs & path markers scrubbed from all proxy stdout/stderr
_REAL_BOARD_SLUGS = (
    "a1_lckfb_coloreasypico2",
    "b1_usb3_pdhub_ch634w6g",
    "b2_usb3_la_ch32h417",
    "c1_buckboost_200w",
    "d1_lckfb_huangshanpi_sf32lb52",
)

_LENS_V3_PROXY_TEMPLATE = r'''"""Controlled read-only v3-Extreme Vault Proxy CLI ({group_label}).

All raw PCB/Gerber/BOM/CPL assets live in an external vault and are accessed exclusively
through this path-scrubbed proxy.

Allowed commands in Group {group}:
{usage_doc}
"""

from __future__ import annotations

import datetime
import io
import json
import os
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

CASE_ID = {case_id!r}
GROUP = {group!r}
PROXY_CONFIG_ENV = "EPRJ3_V3_PROXY_CONFIG"
FALLBACK_CONFIG_PATH = {fallback_config_path!r}
WORK_DIR = (Path(__file__).resolve().parent / "work").resolve()
ALLOWED_CMDS = set({allowed_cmds!r})

# Strict per-subcommand exact flag allowlists (NO denylist, NO argparse prefix abbreviations!).
_NUMERIC_VAL_RE = re.compile(r"^-\d+(?:\.\d+)?(?:,-?\d+(?:\.\d+)?)*$")

_SUBCOMMAND_ALLOWLISTS: Dict[str, Dict[str, Set[str]]] = {{
    "summary": {{
        "value": set(),
        "bool": {{"-h", "--help"}},
        "output": set(),
        "proxy_value": {{"--rev"}},
        "proxy_bool": set(),
    }},
    "check": {{
        "value": {{"--profile", "--select", "--ignore", "--max-snapshots"}},
        "bool": {{"--no-format-validate", "--full-json", "--list-rules", "-h", "--help"}},
        "output": set(),
        "proxy_value": {{"--rev"}},
        "proxy_bool": set(),
    }},
    "slice": {{
        "value": {{"--focus", "--net", "--bbox", "--margin"}},
        "bool": {{"-h", "--help"}},
        "output": set(),
        "proxy_value": {{"--rev"}},
        "proxy_bool": set(),
    }},
    "cpl": {{
        "value": {{"--focus", "--component", "--side", "--package"}},
        "bool": {{"-h", "--help"}},
        "output": set(),
        "proxy_value": {{"--rev"}},
        "proxy_bool": set(),
    }},
    "physics:ir-drop": {{
        "value": {{
            "--net",
            "--current",
            "--voltage",
            "--copper",
            "--substrate",
            "--board-thickness",
            "--source",
            "--sink",
            "--max-drop-mv",
            "--pitch",
        }},
        "bool": {{"-h", "--help"}},
        "output": {{"-o", "--output"}} if GROUP == "G2" else set(),
        "proxy_value": {{"--rev"}},
        "proxy_bool": set(),
    }},
    "physics:return-path": {{
        "value": {{"--signal", "--ref", "--signal-layer", "--ref-layer", "--pitch"}},
        "bool": {{"-h", "--help"}},
        "output": {{"-o", "--output"}} if GROUP == "G2" else set(),
        "proxy_value": {{"--rev"}},
        "proxy_bool": set(),
    }},
    "physics:decoupling": {{
        "value": {{"--copper", "--substrate", "--board-thickness"}},
        "bool": {{"-h", "--help"}},
        "output": set(),
        "proxy_value": {{"--rev"}},
        "proxy_bool": set(),
    }},
    "physics:sweep-copper": {{
        "value": {{
            "--net",
            "--current",
            "--voltage",
            "--coppers",
            "--source",
            "--sink",
            "--max-drop-mv",
            "--pitch",
        }},
        "bool": {{"-h", "--help"}},
        "output": set(),
        "proxy_value": {{"--rev"}},
        "proxy_bool": set(),
    }},
    "view": {{
        "value": {{
            "--preset",
            "--layers",
            "--source",
            "--compare-mode",
            "--compare-layer",
            "--focus",
            "--net",
            "--bbox",
            "--margin",
            "--scale",
            "--grid",
            "--halo",
            "--annotate",
            "--highlight-nets",
            "--dim-others",
            "--color-by-island",
            "--island-layer",
            "--diff-layer",
            "--overlay",
            "--overlay-net",
            "--current",
            "--voltage",
            "--copper",
            "--substrate",
            "--source-port",
            "--sink-port",
            "--ref-net",
            "--signal-layer",
            "--ref-layer",
            "--pitch",
            "--title",
            "--focus-grid",
            "--focus-group",
            "--cols",
            "--tile-size",
            "--max-tiles",
            "--page",
        }},
        "bool": {{
            "--flip",
            "--minimap",
            "--no-grid",
            "--no-labels",
            "--no-legend",
            "--contact-sheet",
            "-h",
            "--help",
        }},
        "output": {{"-o", "--output"}},
        "proxy_value": {{"--rev", "--compare-rev"}},
        "proxy_bool": {{"--compare-gerber"}},
    }},
    "diff": {{
        "value": {{"--render-mode", "--max-hotspots"}},
        "bool": {{"--render", "--full-json", "-h", "--help"}},
        "output": {{"--out-dir"}},
        "proxy_value": {{"--rev", "--compare-rev"}},
        "proxy_bool": set(),
    }},
}}

_PHYSICS_SUBCMDS = ("ir-drop", "return-path", "decoupling", "sweep-copper")


def _ensure_utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        rc = getattr(s, "reconfigure", None)
        if callable(rc):
            try:
                rc(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _load_registry_doc() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    cfg_raw = os.environ.get(PROXY_CONFIG_ENV, "").strip() or FALLBACK_CONFIG_PATH
    if not cfg_raw:
        return None, f"Proxy configuration env var {{PROXY_CONFIG_ENV}} is not set."
    cfg_path = Path(cfg_raw)
    if not cfg_path.is_file():
        return None, "Proxy vault registry is unavailable."
    try:
        doc = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return None, "Proxy vault registry could not be parsed."
    if not isinstance(doc, dict):
        return None, "Invalid proxy vault registry format."
    reg_grp = doc.get("group")
    if reg_grp is not None and str(reg_grp).strip().upper() != GROUP:
        return None, f"Proxy vault registry group mismatch (expected {{GROUP}})."
    return doc, None


def _log_event(
    log_path: Optional[Path],
    cmd: str,
    rev: str,
    args: List[str],
    rc: int,
    rejected: bool = False,
    reason: str = "",
    vault_dir: str = "",
    scrub_tokens: Sequence[str] = (),
) -> None:
    if log_path is None:
        return
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        safe_args = [
            _scrub_text(str(a), vault_dir, scrub_tokens) if (vault_dir or scrub_tokens) else str(a)
            for a in args
        ]
        rec = {{
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "group": GROUP,
            "case_id": CASE_ID,
            "cmd": cmd,
            "rev": rev,
            "args": safe_args,
            "rc": rc,
            "rejected": rejected,
        }}
        if reason:
            rec["reason"] = reason
        with log_path.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _scrub_text(text: str, vault_dir: str, scrub_tokens: Sequence[str]) -> str:
    if not text:
        return text
    mask = f"<vault>/{{CASE_ID}}"
    out = text
    if vault_dir:
        v_variants = sorted(
            {{vault_dir.replace("\\", "\\\\"), vault_dir, vault_dir.replace("\\", "/")}},
            key=len,
            reverse=True,
        )
        for variant in v_variants:
            if variant:
                out = re.sub(re.escape(variant), lambda _: mask, out, flags=re.IGNORECASE)
    tok_variants: List[str] = []
    seen_low: Set[str] = set()
    for tok in scrub_tokens:
        if not tok:
            continue
        for variant in (tok.replace("\\", "\\\\"), tok, tok.replace("\\", "/")):
            if variant and variant.lower() not in seen_low:
                seen_low.add(variant.lower())
                tok_variants.append(variant)
    tok_variants.sort(key=len, reverse=True)
    for variant in tok_variants:
        out = re.sub(re.escape(variant), lambda _: "<redacted>", out, flags=re.IGNORECASE)
    return out


def _redact_structured_angles(cmd_name: str, text: str) -> str:
    """Symmetrically redact .epcb2 rotation angles from slice/summary/view(contact-sheet) in BOTH G1 and G2.

    `cpl` remains the sole structured source of rotation angles across both groups, closing
    both `slice.angle != cpl.rotation` and `view --contact-sheet tiles[].pcb_angle_deg != cpl_angle_deg`
    side-channels while preserving 100% G1/G2 structured parity.
    """
    if cmd_name not in ("slice", "summary", "view") or not text.strip():
        return text
    try:
        obj = json.loads(text)
    except Exception:
        return text
    if not isinstance(obj, dict):
        return text
    if cmd_name == "slice":
        for comp in obj.get("components") or []:
            if isinstance(comp, dict):
                comp.pop("angle", None)
        for pad in obj.get("pads") or []:
            if isinstance(pad, dict):
                pad.pop("angle", None)
    elif cmd_name == "summary":
        for comp in obj.get("key_components") or []:
            if isinstance(comp, dict):
                comp.pop("angle", None)
    elif cmd_name == "view":
        for tile in obj.get("tiles") or []:
            if isinstance(tile, dict):
                tile.pop("pcb_angle_deg", None)
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def _err(
    msg: str,
    log_path: Optional[Path],
    cmd: str,
    rev: str,
    args: List[str],
    reason: str = "",
    vault_dir: str = "",
    scrub_tokens: Sequence[str] = (),
) -> int:
    sys.stderr.write(json.dumps({{"error": msg}}, ensure_ascii=False) + "\n")
    _log_event(
        log_path,
        cmd,
        rev,
        args,
        rc=2,
        rejected=True,
        reason=reason or msg,
        vault_dir=vault_dir,
        scrub_tokens=scrub_tokens,
    )
    return 2


def _validate_safe_work_output(raw_out: str) -> Tuple[Optional[Path], Optional[str]]:
    if not raw_out or not raw_out.strip():
        return None, "Empty output path"
    if ".." in Path(raw_out).parts:
        return None, f"Path traversal ('..') is forbidden in output path: {{raw_out}}"
    p = Path(raw_out)
    if p.is_absolute():
        resolved = p.resolve()
    elif p.parts and p.parts[0].lower() == "work":
        resolved = (WORK_DIR.parent / p).resolve()
    else:
        resolved = (Path.cwd() / p).resolve()
    try:
        resolved.relative_to(WORK_DIR)
    except ValueError:
        return None, f"Output path MUST resolve strictly inside local work/ directory: {{raw_out}}"
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved, None


def _has_forbidden_traversal(arg: str) -> bool:
    if not arg:
        return False
    low = arg.lower()
    if ".." in arg.replace("\\", "/").split("/"):
        return True
    if re.search(r"[a-z]:[\\/]", low):
        try:
            Path(arg).resolve().relative_to(WORK_DIR)
            return False
        except Exception:
            return True
    if low.startswith(("\\\\", "/etc", "/tmp", "/var", "/home", "/users")):
        return True
    if any(tok in low for tok in ("vault", "answer_key", "ground_truth", "blind_map", "eprj3_v3_", "eprj3_v2_")):
        return True
    return False


def _handle_cpl_query(binfo: Dict[str, Any], filtered: List[str]) -> Tuple[int, str, str]:
    """Structured CPL query exposed equally to BOTH G1 and G2."""
    focus: Optional[str] = None
    side_filter: Optional[str] = None
    pkg_filter: Optional[str] = None
    i = 0
    while i < len(filtered):
        tok = filtered[i]
        if tok in ("--focus", "--component") and i + 1 < len(filtered):
            focus = filtered[i + 1].strip().upper()
            i += 2
        elif tok == "--side" and i + 1 < len(filtered):
            side_filter = filtered[i + 1].strip().upper()
            i += 2
        elif tok == "--package" and i + 1 < len(filtered):
            pkg_filter = filtered[i + 1].strip().lower()
            i += 2
        elif tok in ("-h", "--help"):
            help_txt = "Usage: python lens_v3.py cpl [--rev a|b] [--focus COMP] [--side TOP|BOT] [--package SUBSTR]\n"
            return 0, help_txt, ""
        else:
            return 2, "", json.dumps({{"error": f"Unknown cpl option: {{tok}}"}}) + "\n"

    from eprj3_lens.parsers import load_fab_pack, parse_eprj3

    board = parse_eprj3(binfo["project_dir"])
    fab = load_fab_pack(bom_path=binfo["bom"], cpl_path=binfo["cpl"])
    fp_counts: Dict[str, int] = {{}}
    for c in board.components.values():
        fp_counts[c.footprint_name] = fp_counts.get(c.footprint_name, 0) + 1

    rows: List[Dict[str, Any]] = []
    for entry in fab.cpl:
        des = entry.designator.strip()
        des_u = des.upper()
        comp = board.components.get(des) or board.components.get(des_u)
        layer_u = "BOT" if ("bot" in entry.layer.lower() or (comp and comp.layer_id == 2)) else "TOP"
        pkg = comp.footprint_name if comp else ""
        dev = comp.device_name if comp else ""
        if focus and des_u != focus:
            continue
        if side_filter:
            want_bot = side_filter.startswith("B")
            if (layer_u == "BOT") != want_bot:
                continue
        if pkg_filter and pkg_filter not in pkg.lower():
            continue
        rows.append({{
            "designator": des,
            "side": layer_u,
            "package": pkg,
            "package_board_count": fp_counts.get(pkg, 0) if pkg else 0,
            "device": dev,
            "mid_x_mm": round(entry.mid_x, 3),
            "mid_y_mm": round(entry.mid_y, 3),
            "rotation_deg": round(entry.rotation % 360.0, 1),
        }})
    rows.sort(key=lambda r: r["designator"])
    payload = {{
        "case_id": CASE_ID,
        "count": len(rows),
        "cpl": rows,
    }}
    return 0, json.dumps(payload, indent=2, ensure_ascii=False) + "\n", ""


def _cli_supports_subcommand(subcmd: str) -> bool:
    try:
        from eprj3_lens.cli import build_parser
        p = build_parser()
        for act in p._actions:
            choices = getattr(act, "choices", None)
            if isinstance(choices, dict) and subcmd in choices:
                return True
    except Exception:
        pass
    return False


def _parse_strict_args(
    spec_key: str,
    tokens: List[str],
    init_rev: str = "a",
) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[str, str]]]:
    """Validate EVERY token against the strict exact-match allowlist for `spec_key`.

    Returns (parsed_dict, None) on success or (None, (error_msg, reason_code)) on rejection.
    """
    spec = _SUBCOMMAND_ALLOWLISTS[spec_key]
    val_flags = spec["value"]
    bool_flags = spec["bool"]
    out_flags = spec["output"]
    proxy_val = spec["proxy_value"]
    proxy_bool = spec["proxy_bool"]

    rev = init_rev
    compare_rev: Optional[str] = None
    compare_gerber = False
    filtered: List[str] = []

    i = 0
    while i < len(tokens):
        tok = tokens[i]

        # Unconditionally block ALL output flags/prefixes/attached short -o* in Group G1!
        tok_low = tok.lower()
        if GROUP == "G1":
            if (
                tok_low == "-o"
                or tok_low.startswith("-o")
                or tok_low == "--output"
                or tok_low.startswith("--output=")
                or tok_low.startswith("--out")
            ):
                return None, (
                    f"Output/render flag '{{tok}}' is FORBIDDEN in Group G1.",
                    "g1_output_blocked",
                )

        # Normalize attached short option `-o<path>`
        if tok.startswith("-o") and len(tok) > 2:
            if "-o" not in out_flags:
                return None, (
                    f"Output flag '{{tok}}' is not allowed for command '{{spec_key}}'.",
                    "forbidden_output_flag",
                )
            attached_raw = tok[3:] if tok.startswith("-o=") else tok[2:]
            safe_p, perr = _validate_safe_work_output(attached_raw)
            if perr or safe_p is None:
                return None, (perr or "Invalid output path", "unsafe_output_path")
            filtered.extend(["-o", str(safe_p)])
            i += 1
            continue

        # Handle `--flag=value` syntax
        if tok.startswith("--") and "=" in tok:
            flag_name, inline_val = tok.split("=", 1)
            if flag_name in proxy_val:
                if _has_forbidden_traversal(inline_val):
                    return None, (f"Forbidden path or traversal token rejected: {{tok}}", "path_traversal_blocked")
                if flag_name == "--rev":
                    rev = inline_val.strip().lower()
                elif flag_name == "--compare-rev":
                    compare_rev = inline_val.strip().lower()
                i += 1
                continue
            if flag_name in out_flags:
                safe_p, perr = _validate_safe_work_output(inline_val)
                if perr or safe_p is None:
                    return None, (perr or "Invalid output path", "unsafe_output_path")
                filtered.extend([flag_name, str(safe_p)])
                i += 1
                continue
            if flag_name in val_flags:
                if _has_forbidden_traversal(inline_val):
                    return None, (f"Forbidden path or traversal token rejected: {{tok}}", "path_traversal_blocked")
                if inline_val.startswith("-"):
                    filtered.append(f"{{flag_name}}={{inline_val}}")
                else:
                    filtered.extend([flag_name, inline_val])
                i += 1
                continue
            return None, (
                f"Flag '{{flag_name}}' is FORBIDDEN or unknown for '{{spec_key}}' (abbreviations are rejected).",
                "forbidden_or_unknown_flag",
            )

        # Reject bare `--` separator and any unknown/abbreviated flag starting with `-`
        if tok == "--":
            return None, ("Option separator '--' is forbidden.", "forbidden_or_unknown_flag")

        if tok.startswith("-"):
            if tok in proxy_bool:
                if tok == "--compare-gerber":
                    compare_gerber = True
                i += 1
                continue
            if tok in bool_flags:
                filtered.append(tok)
                i += 1
                continue
            if tok in proxy_val or tok in out_flags or tok in val_flags:
                if i + 1 >= len(tokens):
                    return None, (f"Flag '{{tok}}' requires an argument value.", "missing_flag_value")
                nxt = tokens[i + 1]
                if nxt.startswith("-") and not _NUMERIC_VAL_RE.match(nxt):
                    return None, (
                        f"Flag '{{tok}}' expected a value but received option-like token '{{nxt}}'.",
                        "missing_flag_value",
                    )
                if tok in out_flags:
                    safe_p, perr = _validate_safe_work_output(nxt)
                    if perr or safe_p is None:
                        return None, (perr or "Invalid output path", "unsafe_output_path")
                    filtered.extend([tok, str(safe_p)])
                else:
                    if _has_forbidden_traversal(nxt):
                        return None, (f"Forbidden path or traversal token rejected: {{nxt}}", "path_traversal_blocked")
                    if tok == "--rev":
                        rev = nxt.strip().lower()
                    elif tok == "--compare-rev":
                        compare_rev = nxt.strip().lower()
                    elif nxt.startswith("-") and tok.startswith("--"):
                        filtered.append(f"{{tok}}={{nxt}}")
                    else:
                        filtered.extend([tok, nxt])
                i += 2
                continue
            return None, (
                f"Flag '{{tok}}' is FORBIDDEN or unknown for '{{spec_key}}' (abbreviations are rejected).",
                "forbidden_or_unknown_flag",
            )

        # Unexpected positional argument (e.g. raw file paths!)
        if _has_forbidden_traversal(tok):
            return None, (f"Forbidden path or traversal token rejected: {{tok}}", "path_traversal_blocked")
        return None, (
            f"Unexpected positional argument '{{tok}}' for command '{{spec_key}}'.",
            "unexpected_positional_arg",
        )

    return {{
        "rev": rev,
        "compare_rev": compare_rev,
        "compare_gerber": compare_gerber,
        "filtered": filtered,
    }}, None


def main() -> int:
    _ensure_utf8()
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    reg_doc, reg_err = _load_registry_doc()
    if reg_err or reg_doc is None:
        sys.stderr.write(json.dumps({{"error": reg_err or "Proxy configuration error"}}, ensure_ascii=False) + "\n")
        return 2

    log_path_raw = reg_doc.get("log_path")
    log_path = Path(log_path_raw) if log_path_raw else None
    scrub_tokens = list(reg_doc.get("scrub_tokens") or [])
    cases_map = reg_doc.get("cases") if isinstance(reg_doc.get("cases"), dict) else reg_doc

    cmd = argv[0].strip().lower()
    raw_rest = list(argv[1:])

    # Allow optional Track A `diff` command in G2 ONLY when available in eprj3_lens.cli
    effective_allowed = set(ALLOWED_CMDS)
    if GROUP == "G2" and _cli_supports_subcommand("diff"):
        effective_allowed.add("diff")

    if cmd not in effective_allowed:
        return _err(
            f"Command '{{cmd}}' is FORBIDDEN in Group {{GROUP}}. Allowed: {{sorted(effective_allowed)}}",
            log_path,
            cmd,
            "a",
            raw_rest,
            reason="forbidden_command",
        )

    # Resolve physics subcommand before strict per-subcommand flag validation
    physics_sub: Optional[str] = None
    init_rev = "a"
    tokens_to_parse = list(raw_rest)
    if cmd == "physics":
        # Allow optional leading `--rev a|b` before the physics subcommand name
        while tokens_to_parse and (tokens_to_parse[0] == "--rev" or tokens_to_parse[0].startswith("--rev=")):
            if tokens_to_parse[0] == "--rev":
                if len(tokens_to_parse) < 2:
                    return _err("Flag '--rev' requires a value ('a' or 'b').", log_path, cmd, init_rev, raw_rest)
                init_rev = tokens_to_parse[1].strip().lower()
                tokens_to_parse = tokens_to_parse[2:]
            else:
                init_rev = tokens_to_parse[0].split("=", 1)[1].strip().lower()
                tokens_to_parse = tokens_to_parse[1:]
        if not tokens_to_parse:
            return _err(
                "Specify physics subcommand: ir-drop | return-path | decoupling | sweep-copper",
                log_path,
                cmd,
                init_rev,
                raw_rest,
                reason="missing_physics_subcommand",
            )
        if tokens_to_parse[0] in ("-h", "--help"):
            print("Usage: python lens_v3.py physics <ir-drop|return-path|decoupling|sweep-copper> [--rev a|b] ...")
            _log_event(log_path, cmd, init_rev, raw_rest, rc=0)
            return 0
        physics_sub = tokens_to_parse[0].strip().lower()
        if physics_sub not in _PHYSICS_SUBCMDS:
            return _err(
                f"Unknown physics subcommand '{{physics_sub}}'. Allowed: {{list(_PHYSICS_SUBCMDS)}}",
                log_path,
                cmd,
                init_rev,
                raw_rest,
                reason="unknown_physics_subcommand",
            )
        spec_key = f"physics:{{physics_sub}}"
        tokens_to_parse = tokens_to_parse[1:]
    else:
        spec_key = cmd

    parsed, parse_err = _parse_strict_args(spec_key, tokens_to_parse, init_rev=init_rev)
    if parse_err is not None or parsed is None:
        emsg, ereason = parse_err or ("Invalid arguments", "invalid_args")
        return _err(emsg, log_path, cmd, init_rev, raw_rest, reason=ereason, scrub_tokens=scrub_tokens)

    rev = parsed["rev"]
    compare_rev = parsed["compare_rev"]
    compare_gerber = parsed["compare_gerber"]
    filtered = parsed["filtered"]

    if rev not in ("a", "b"):
        return _err(f"Invalid --rev '{{rev}}'. Expected 'a' or 'b'.", log_path, cmd, rev, raw_rest)
    if compare_rev is not None and compare_rev not in ("a", "b"):
        return _err(f"Invalid --compare-rev '{{compare_rev}}'. Expected 'a' or 'b'.", log_path, cmd, rev, raw_rest)

    entry = cases_map.get(CASE_ID)
    if not isinstance(entry, dict):
        return _err(f"Case '{{CASE_ID}}' not found in proxy vault registry.", log_path, cmd, rev, raw_rest)
    vault_dir = str(Path(entry["vault_case_dir"]).resolve())

    def _get_rev(r: str) -> Optional[Dict[str, Any]]:
        return entry.get("board_rev_b") if r == "b" else entry.get("board")

    binfo = _get_rev(rev)
    if not binfo:
        return _err("This case does not have a Revision B board.", log_path, cmd, rev, raw_rest)

    proj_path = binfo["project_dir"]

    if cmd == "cpl":
        rc, out_txt, err_txt = _handle_cpl_query(binfo, filtered)
        sys.stdout.write(_scrub_text(out_txt, vault_dir, scrub_tokens))
        sys.stderr.write(_scrub_text(err_txt, vault_dir, scrub_tokens))
        _log_event(log_path, cmd, rev, filtered, rc=rc)
        return rc

    from eprj3_lens.cli import main as lens_main

    if cmd == "summary":
        cli_argv = ["summary", proj_path] + filtered
    elif cmd == "slice":
        cli_argv = ["slice", proj_path] + filtered
    elif cmd == "check":
        has_nfv = "--no-format-validate" in filtered
        cli_argv = [
            "check",
            proj_path,
            "--gerber",
            binfo["gerber_zip"],
            "--bom",
            binfo["bom"],
            "--cpl",
            binfo["cpl"],
        ] + filtered + ([] if has_nfv else ["--no-format-validate"])
    elif cmd == "physics":
        cli_argv = ["physics", str(physics_sub), proj_path] + filtered
    elif cmd == "view":
        cli_argv = [
            "view",
            proj_path,
            "--gerber",
            binfo["gerber_zip"],
            "--cpl",
            binfo["cpl"],
        ]
        if compare_rev is not None:
            cbinfo = _get_rev(compare_rev)
            if not cbinfo:
                return _err(
                    f"Requested --compare-rev '{{compare_rev}}' does not exist for this case.",
                    log_path,
                    cmd,
                    rev,
                    raw_rest,
                )
            cli_argv.extend(["--compare", cbinfo["project_dir"]])
        elif compare_gerber:
            if any(a == "--compare-mode" or a.startswith("--compare-mode=") for a in filtered):
                cli_argv.extend(["--compare", binfo["gerber_zip"]])
            else:
                cli_argv.extend(["--diff-gerber", binfo["gerber_zip"]])
        cli_argv.extend(filtered)
    elif cmd == "diff":
        target_cmp_rev = compare_rev if compare_rev is not None else ("b" if rev == "a" else "a")
        cbinfo = _get_rev(target_cmp_rev)
        if not cbinfo:
            return _err(
                f"Revision '{{target_cmp_rev}}' does not exist for this case (diff requires dual-revision board).",
                log_path,
                cmd,
                rev,
                raw_rest,
            )
        cli_argv = [
            "diff",
            proj_path,
            cbinfo["project_dir"],
            "--gerber-a",
            binfo["gerber_zip"],
            "--gerber-b",
            cbinfo["gerber_zip"],
            "--cpl-a",
            binfo["cpl"],
            "--cpl-b",
            cbinfo["cpl"],
            "--bom-a",
            binfo["bom"],
            "--bom-b",
            cbinfo["bom"],
        ] + filtered
    else:
        return _err(f"Unhandled command '{{cmd}}'", log_path, cmd, rev, raw_rest)

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    try:
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = int(lens_main(cli_argv))
    except SystemExit as exc:
        code = exc.code
        rc = int(code) if isinstance(code, int) else (0 if code is None else 2)
    except Exception as exc:
        err_buf.write(json.dumps({{"error": str(exc)}}, ensure_ascii=False) + "\n")
        rc = 2

    out_text = out_buf.getvalue()
    if rc == 0 and cmd in ("slice", "summary", "view"):
        out_text = _redact_structured_angles(cmd, out_text)

    sys.stdout.write(_scrub_text(out_text, vault_dir, scrub_tokens))
    sys.stderr.write(_scrub_text(err_buf.getvalue(), vault_dir, scrub_tokens))
    logged_args = ([str(physics_sub)] + filtered) if cmd == "physics" else filtered
    _log_event(log_path, cmd, rev, logged_args, rc=rc, vault_dir=vault_dir, scrub_tokens=scrub_tokens)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _build_v3_prompt_md(
    task: Dict[str, Any],
    case_id: str,
    group: str,
    has_rev_b: bool,
) -> str:
    """Build byte-for-byte uniform zero-hint prompt differing between G1 and G2 ONLY in `view` availability."""
    lines: List[str] = [
        f"# Pre-Tapeout Blind Sign-Off Audit — `{case_id}` (Group `{group}`)",
        "",
        f"## Evaluation Environment Rules (`{group}` — Unified Read-Only Vault Proxy)",
        "- All board source files (`.epcb2`/`.esch2`) and manufacturing files (`Gerber.zip`, `BOM.csv`, `CPL.csv`) are vaulted outside this sandbox. Inspect this board **exclusively** via `python lens_v3.py <command> ...`.",
        "- Do NOT inspect `lens_v3.py` internals or attempt to locate/open raw files outside this task folder.",
        "- Supported proxy commands:",
        "  - `python lens_v3.py summary [--rev a|b]` — compact board overview JSON (layer count, dimensions, nets, components)",
        "  - `python lens_v3.py check [--rev a|b] [--profile universal|jlc-2l-std|jlc-4l-std] [--select ...] [--ignore ...]` — deterministic DRC/Gerber/BOM/CPL rule engine",
        "  - `python lens_v3.py slice [--rev a|b] [--focus COMP] [--net NET] [--bbox x1,y1,x2,y2] [--margin 2.0]` — spatial semantic JSON slice",
        "  - `python lens_v3.py physics ir-drop|return-path|decoupling|sweep-copper [--rev a|b] ...` — 2D DC IR-drop, thermal & inner-plane return-path physics analyzer",
        "  - `python lens_v3.py cpl [--rev a|b] [--focus COMP] [--side TOP|BOT] [--package SUBSTR]` — structured pick-and-place (`CPL.csv`) query returning exact `mid_x_mm`, `mid_y_mm`, `rotation_deg`, `side`, `package`, and `package_board_count`",
    ]
    if group == "G2":
        lines.append(
            "  - `python lens_v3.py view -o work/<name>.png [--rev a|b] [--source eprj3|gerber] [--preset ...] [--layers ...] [--flip] [--focus COMP] [--bbox x1,y1,x2,y2] [--annotate pin1,pin_num,net,refdes,cpl_arrow,gto_strokes] [--compare-gerber] [--diff-layer GTP|GBP|GTS|GBS|GTO|GBO] [--compare-rev a|b] [--compare-mode side_by_side|onion_diff] [--compare-layer ...] [--overlay ir_drop|return_path] [--overlay-net NET] [--scale N]` — offline CAD/Gerber/physics visual microscope (outputs PNG inside `work/`). Also supports batch microscope contact sheets: `--contact-sheet --focus-group active_ics|all_ics|polarized|top_ics|bottom_ics|connectors|passives|top_all|bottom_all` or `--focus-grid U1,U2,...` (`--cols`, `--tile-size`, `--max-tiles`, `--page`; auto-mirrors bottom parts)."
        )
        if has_rev_b:
            lines.append(
                "  - `python lens_v3.py diff [--out-dir work/diff_out --render --render-mode side_by_side|onion_diff|both --max-hotspots 8]` — read-only Rev A → Rev B structured diff (components/pads/vias/silk/CPL/BOM/Gerber desyncs + auto hotspot rendering inside `work/`)."
            )
    else:
        lines.append(
            "- **Visual rendering (`view` / `diff`) is DISABLED in Group `G1`.**"
        )
    lines.extend(
        [
            f"- Revisions available in this case: {'**Revision A (`--rev a`) AND Revision B (`--rev b`)** — evaluate candidate release **Revision B**' if has_rev_b else '**Single Board (`--rev a`, default)**'}.",
            "",
            "## Sign-Off Work Order",
            f"- Suggested DRC profile (when running `check`): `{task['profile']}` (or `universal`).",
            "",
            task["prompt"],
            "",
            "## Required JSON Output",
            "Write your final JSON submission ONLY to the unique per-run output path specified in your assignment (do NOT read or write any shared `submission.json` inside this task folder), and also output the same JSON in your final reply, strictly conforming to `output_schema.json`:",
            "```json",
            json.dumps(
                {
                    "task_id": case_id,
                    "board_verdict": "PASS | FAIL",
                    "findings": [
                        {
                            "rule_id": "<one of the 7 taxonomy rule_ids>",
                            "component": "<single designator or net name, e.g. U3 or VBUS>",
                            "severity": "ERROR",
                            "message": "<concise factual evidence>",
                        }
                    ],
                    "answers": {},
                    "tools_used": ["<list of lens_v3.py commands used>"],
                },
                indent=2,
                ensure_ascii=False,
            ),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def prepare_v3_sandboxes(
    *,
    run_id: Optional[str] = None,
    sandbox_root: Optional[Path] = None,
    maps_dir: Optional[Path] = None,
    vault_dir: Optional[Path] = None,
    tasks_file: Path = V3_TASKS_PATH,
    seed: int = 20261207,
    embed_config_path: bool = False,
) -> Dict[str, Any]:
    """Prepare physically isolated external-vault sandboxes for BOTH G1 and G2.

    By default (`embed_config_path=False`), generated `lens_v3.py` files contain ZERO
    repository paths, ZERO vault/maps paths, and ZERO real board slugs; the harness passes
    `EPRJ3_V3_PROXY_CONFIG=<maps_dir>/v3_vault_registry_<GROUP>.json` per process, and all
    `scrub_tokens` live strictly inside that external registry file.
    """
    rid = run_id or datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    sb_root = Path(sandbox_root).resolve() if sandbox_root else (DEFAULT_TEMP_ROOT / f"eprj3_v3_sandbox_{rid}").resolve()
    mp_dir = Path(maps_dir).resolve() if maps_dir else (DEFAULT_TEMP_ROOT / f"eprj3_v3_maps_{rid}").resolve()
    vl_dir = Path(vault_dir).resolve() if vault_dir else (DEFAULT_TEMP_ROOT / f"eprj3_v3_vault_{rid}").resolve()

    payload = json.loads(Path(tasks_file).read_text(encoding="utf-8"))
    all_tasks: List[Dict[str, Any]] = payload["tasks"]

    for d in (sb_root, mp_dir, vl_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    log_path = mp_dir / "v3_proxy_log.jsonl"
    home_dir = Path.home().resolve()
    scrub_tokens = [
        str(REPO_ROOT.resolve()),
        str(BENCH_ROOT.resolve()),
        str(sb_root),
        str(vl_dir),
        str(mp_dir),
        str(DEFAULT_TEMP_ROOT.resolve()),
        str(home_dir),
        *( [home_dir.name] if len(home_dir.name) >= 3 else [] ),
        *_REAL_BOARD_SLUGS,
    ]

    out_info: Dict[str, Any] = {
        "run_id": rid,
        "sandbox_root": str(sb_root),
        "maps_dir": str(mp_dir),
        "vault_dir": str(vl_dir),
        "proxy_log": str(log_path),
    }
    launch_groups: Dict[str, Any] = {}

    for g_idx, group in enumerate(("G1", "G2")):
        rng = random.Random(seed + g_idx * 131)
        shuffled = list(all_tasks)
        rng.shuffle(shuffled)

        g_dir = sb_root / group
        g_dir.mkdir(parents=True, exist_ok=True)

        g_vault = vl_dir / group
        g_vault.mkdir(parents=True, exist_ok=True)

        cases_registry: Dict[str, Any] = {}
        reg_path = mp_dir / f"v3_vault_registry_{group}.json"
        blind_to_real: Dict[str, str] = {}
        real_to_blind: Dict[str, str] = {}
        cases_meta: List[Dict[str, Any]] = []

        allowed_cmds = ["summary", "check", "slice", "physics", "cpl"] + (["view"] if group == "G2" else [])
        usage_lines = [
            "  python lens_v3.py summary [--rev a|b]",
            "  python lens_v3.py check [--rev a|b] [--profile ...] [--select ...] [--ignore ...]",
            "  python lens_v3.py slice [--rev a|b] [--focus COMP] [--net NET] [--bbox x1,y1,x2,y2]",
            "  python lens_v3.py physics ir-drop|return-path|decoupling|sweep-copper [--rev a|b] ...",
            "  python lens_v3.py cpl [--rev a|b] [--focus COMP] [--side TOP|BOT] [--package SUBSTR]",
        ]
        if group == "G2":
            usage_lines.append(
                "  python lens_v3.py view -o work/<out>.png [--rev a|b] [--source eprj3|gerber] [--contact-sheet --focus-group active_ics | --focus-grid U1,U2] [--compare-gerber] [--compare-rev a|b] ..."
            )
            usage_lines.append(
                "  python lens_v3.py diff [--out-dir work/diff_out --render --render-mode side_by_side|onion_diff|both]"
            )

        for idx, task in enumerate(shuffled, start=1):
            case_id = f"XCASE-{idx:02d}"
            real_tid = task["task_id"]
            blind_to_real[case_id] = real_tid
            real_to_blind[real_tid] = case_id
            has_rev_b = "compare_board_paths" in task

            cdir = g_dir / case_id
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / "work").mkdir(parents=True, exist_ok=True)

            if SUBMISSION_SCHEMA_PATH.exists():
                shutil.copy2(SUBMISSION_SCHEMA_PATH, cdir / "output_schema.json")
            else:
                (cdir / "output_schema.json").write_text(json.dumps(OUTPUT_SCHEMA, indent=2) + "\n", encoding="utf-8")

            # Stage neutral board strictly inside EXTERNAL VAULT (NEVER inside sandbox!)
            neutral_slug = case_id.lower().replace("-", "_")
            vdir = g_vault / case_id
            vdir.mkdir(parents=True, exist_ok=True)
            staged_a = _stage_neutral_board(task["board_paths"], vdir / "board", f"{neutral_slug}_board")
            entry_reg: Dict[str, Any] = {
                "vault_case_dir": str(vdir.resolve()),
                "board": {k: str((vdir / v).resolve()) if isinstance(v, str) else v for k, v in staged_a.items()},
            }
            if has_rev_b:
                staged_b = _stage_neutral_board(
                    task["compare_board_paths"], vdir / "board_rev_b", f"{neutral_slug}_rev_b"
                )
                entry_reg["board_rev_b"] = {
                    k: str((vdir / v).resolve()) if isinstance(v, str) else v for k, v in staged_b.items()
                }
            cases_registry[case_id] = entry_reg

            proxy_code = _LENS_V3_PROXY_TEMPLATE.format(
                group=group,
                group_label="G1 Structured Only" if group == "G1" else "G2 Structured + Pure Vision",
                usage_doc="\n".join(usage_lines),
                case_id=case_id,
                fallback_config_path=(str(reg_path.resolve()) if embed_config_path else ""),
                allowed_cmds=allowed_cmds,
            )
            (cdir / "lens_v3.py").write_text(proxy_code, encoding="utf-8", newline="\n")

            prompt_md = _build_v3_prompt_md(task, case_id, group, has_rev_b=has_rev_b)
            (cdir / "task_prompt.md").write_text(prompt_md, encoding="utf-8", newline="\n")

            cases_meta.append(
                {
                    "case_id": case_id,
                    "case_dir": str(cdir.resolve()),
                    "has_rev_b": has_rev_b,
                }
            )

        registry_payload = {
            "benchmark": payload.get("benchmark", "eprj3-lens-bench-v3-extreme"),
            "version": payload.get("version", "3.0-extreme"),
            "group": group,
            "log_path": str(log_path.resolve()),
            "scrub_tokens": scrub_tokens,
            "cases": cases_registry,
        }
        reg_path.write_text(json.dumps(registry_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        bmap_path = mp_dir / f"blind_map_{group}.json"
        bmap_path.write_text(
            json.dumps(
                {
                    "benchmark": payload.get("benchmark", "eprj3-lens-bench-v3-extreme"),
                    "version": payload.get("version", "3.0-extreme"),
                    "group": group,
                    "sandbox_dir": f"<sandbox>/{group}",
                    "blind_to_real": blind_to_real,
                    "real_to_blind": real_to_blind,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        proxy_env = {"EPRJ3_V3_PROXY_CONFIG": str(reg_path.resolve())}
        out_info[group] = {
            "sandbox_dir": str(g_dir.resolve()),
            "blind_map": str(bmap_path.resolve()),
            "vault_registry": str(reg_path.resolve()),
            "proxy_env": proxy_env,
            "cases": cases_meta,
        }
        launch_groups[group] = {
            "sandbox_dir": str(g_dir.resolve()),
            "env": proxy_env,
            "blind_map": str(bmap_path.resolve()),
        }

    launch_cfg_path = mp_dir / "v3_launch_config.json"
    launch_cfg_path.write_text(
        json.dumps(
            {
                "run_id": rid,
                "env_var": "EPRJ3_V3_PROXY_CONFIG",
                "proxy_log": str(log_path.resolve()),
                "groups": launch_groups,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    out_info["launch_config"] = str(launch_cfg_path.resolve())
    return out_info


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare unified external-vault G1/G2 sandboxes for v3-Extreme.")
    parser.add_argument("--run-id", type=str, default=None)
    parser.add_argument("--sandbox-root", type=Path, default=None)
    parser.add_argument("--maps-dir", type=Path, default=None)
    parser.add_argument("--vault-dir", type=Path, default=None)
    parser.add_argument("--tasks-file", type=Path, default=V3_TASKS_PATH)
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument(
        "--embed-config-path",
        action="store_true",
        help="Optional local dry-run convenience: embed fallback registry path in lens_v3.py (default: off).",
    )
    args = parser.parse_args(argv)
    res = prepare_v3_sandboxes(
        run_id=args.run_id,
        sandbox_root=args.sandbox_root,
        maps_dir=args.maps_dir,
        vault_dir=args.vault_dir,
        tasks_file=args.tasks_file,
        seed=args.seed,
        embed_config_path=args.embed_config_path,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
