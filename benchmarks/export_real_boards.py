"""Convert the 5 real OSHWHub .epro2 archives into .eprj3 projects, export authentic
Gerber/Excellon/BOM/CPL manufacturing packs, and capture native EasyEDA Pro DRC
baselines using the local `lceda-pro` CLI (headless sessions only).

Safety rules:
  - NEVER calls `lceda-pro stop`.
  - NEVER touches any existing user GUI sessions.
  - Always closes ONLY the headless session IDs created by this script (`session close --destroy`).
  - Writes all third-party artifacts exclusively into `.gitignore`-ignored `benchmarks/real_suite_cache/base/<slug>/`.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

BENCH_ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = BENCH_ROOT / "boards_manifest.json"
CACHE_DIR = BENCH_ROOT / "boards_cache"
SUITE_BASE_DIR = BENCH_ROOT / "real_suite_cache" / "base"


def _run_lceda(args: List[str], timeout: int = 180) -> Dict[str, Any]:
    """Run an `lceda-pro` CLI command and parse its JSON envelope from stdout."""
    lceda_bin = shutil.which("lceda-pro")
    if not lceda_bin:
        raise RuntimeError("`lceda-pro` CLI not found on PATH")
    proc = subprocess.run(
        [lceda_bin, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    # Find last valid JSON line / object in output (skip Chromium disk_cache warnings)
    for line in reversed(combined.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if "ok" in obj:
                    return obj
            except json.JSONDecodeError:
                pass
    raise RuntimeError(f"Failed to parse JSON from `lceda-pro {' '.join(args)}` (rc={proc.returncode}):\n{combined[:1500]}")


def _invoke_js(session_id: str, js_code: str, args_obj: Optional[Dict[str, Any]] = None, timeout_ms: int = 120000) -> Any:
    """Invoke a JS snippet inside a specific headless lceda-pro session using a temp --code-file."""
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(js_code)
        code_file = Path(tf.name)
    try:
        cli_args = [
            "invoke",
            "--session",
            session_id,
            "--ext-uuid",
            "eda",
            "--code-file",
            str(code_file),
            "--timeout",
            str(timeout_ms),
        ]
        if args_obj is not None:
            cli_args.extend(["--args", json.dumps(args_obj, ensure_ascii=False)])
        res = _run_lceda(cli_args, timeout=max(60, int(timeout_ms / 1000) + 30))
        if not res.get("ok"):
            raise RuntimeError(f"lceda-pro invoke failed: {json.dumps(res, ensure_ascii=False)[:1500]}")
        return res.get("value")
    finally:
        try:
            code_file.unlink(missing_ok=True)
        except OSError:
            pass


def _open_headless(path: Optional[Path] = None) -> str:
    cli_args = ["open", "--headless"]
    if path is not None:
        cli_args.extend(["--path", str(path.resolve())])
    res = _run_lceda(cli_args, timeout=120)
    if not res.get("ok"):
        raise RuntimeError(f"lceda-pro open failed: {res}")
    val = res.get("value") or {}
    sid = val.get("sessionId") or val.get("id")
    if not sid:
        raise RuntimeError(f"No sessionId returned by open: {res}")
    return str(sid)


def _close_session(session_id: str) -> None:
    try:
        _run_lceda(["session", "close", "--session", session_id, "--destroy"], timeout=30)
    except Exception:
        try:
            _run_lceda(["session", "abort", "--session", session_id], timeout=30)
        except Exception:
            pass


def export_single_board(entry: Dict[str, Any], force: bool = False) -> Dict[str, Any]:
    slug = entry["slug"]
    epro_path = (CACHE_DIR / slug / entry["local_epro2_filename"]).resolve()
    if not epro_path.exists():
        raise FileNotFoundError(f"Local .epro2 not found: {epro_path}")

    out_dir = (SUITE_BASE_DIR / slug).resolve()
    if force and out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    eprj_parent = out_dir / "eprj3"
    fab_dir = out_dir / "fab"
    eprj_parent.mkdir(parents=True, exist_ok=True)
    fab_dir.mkdir(parents=True, exist_ok=True)

    # Step 1: Import .epro2 -> local .eprj3 folder project if not already converted
    existing_eprj3 = sorted(eprj_parent.rglob("*.eprj3"))
    if not existing_eprj3:
        sid_imp = _open_headless()
        try:
            js_import = r"""
const { eproPath, folderPath } = __CLI__.args;
const file = await eda.sys_FileSystem.readFileFromFileSystem(eproPath);
if (!file) throw new Error('readFileFromFileSystem returned undefined for ' + eproPath);
const res = await eda.sys_FileManager.importProjectByProjectFile(
  file,
  'JLCEDA Pro',
  undefined,
  {
    operation: 'Offline Client Local Path',
    folderPath: folderPath,
    fileFormat: 'eprj3'
  }
);
return res;
"""
            imp_res = _invoke_js(
                sid_imp,
                js_import,
                {"eproPath": str(epro_path), "folderPath": str(eprj_parent)},
                timeout_ms=180000,
            )
            print(f"[{slug}] Imported .epro2 -> .eprj3: {imp_res}", flush=True)
        finally:
            _close_session(sid_imp)
        # Wait briefly for filesystem flush
        for _ in range(20):
            existing_eprj3 = sorted(eprj_parent.rglob("*.eprj3"))
            if existing_eprj3:
                break
            time.sleep(0.5)

    if not existing_eprj3:
        raise RuntimeError(f"No .eprj3 produced under {eprj_parent}")
    eprj3_file = existing_eprj3[0]

    # Step 2: Open .eprj3 headless (if .eprj3 has DUPLICATE_DOCUMENT_FILE in upstream project,
    # import a companion .eprj2 copy purely for opening & exporting authentic Gerber/BOM/CPL/DRC).
    try:
        sid = _open_headless(eprj3_file)
    except RuntimeError as exc:
        if "DUPLICATE_DOCUMENT_FILE" in str(exc):
            print(f"[{slug}] .eprj3 open hit DUPLICATE_DOCUMENT_FILE; importing .eprj2 companion for fab/DRC export...", flush=True)
            eprj2_parent = out_dir / "eprj2_export_helper"
            eprj2_parent.mkdir(parents=True, exist_ok=True)
            existing_eprj2 = sorted(eprj2_parent.rglob("*.eprj2"))
            if not existing_eprj2:
                sid_imp2 = _open_headless()
                try:
                    js_imp2 = r"""
const { eproPath, folderPath } = __CLI__.args;
const file = await eda.sys_FileSystem.readFileFromFileSystem(eproPath);
if (!file) throw new Error('readFileFromFileSystem returned undefined for ' + eproPath);
return await eda.sys_FileManager.importProjectByProjectFile(
  file,
  'JLCEDA Pro',
  undefined,
  { operation: 'Offline Client Local Path', folderPath: folderPath, fileFormat: 'eprj2' }
);
"""
                    _invoke_js(sid_imp2, js_imp2, {"eproPath": str(epro_path), "folderPath": str(eprj2_parent)}, timeout_ms=180000)
                finally:
                    _close_session(sid_imp2)
                for _ in range(20):
                    existing_eprj2 = sorted(eprj2_parent.rglob("*.eprj2"))
                    if existing_eprj2:
                        break
                    time.sleep(0.5)
            if not existing_eprj2:
                raise RuntimeError(f"Failed to create .eprj2 fallback under {eprj2_parent}")
            sid = _open_headless(existing_eprj2[0])
        else:
            raise
    try:
        js_export = r"""
const { targetBoardName, targetPcbName, fabDir } = __CLI__.args;
let boards = [];
let pcbs = [];
for (let attempt = 0; attempt < 50; attempt++) {
  try {
    boards = (await eda.dmt_Board.getAllBoardsInfo()) || [];
    pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
    if (pcbs.length > 0) break;
  } catch (e) {}
  await new Promise(r => setTimeout(r, 500));
}

function norm(s) { return String(s || '').trim().toLowerCase(); }

let chosenPcb = null;
// 1) Try matching board name -> pcb uuid
const matchedBoard = boards.find(b => norm(b.name) === norm(targetBoardName))
  || boards.find(b => norm(b.name).includes(norm(targetBoardName)));
if (matchedBoard && matchedBoard.pcb) {
  chosenPcb = pcbs.find(p => p.uuid === matchedBoard.pcb) || null;
}
// 2) Fallback: match PCB name directly
if (!chosenPcb) {
  chosenPcb = pcbs.find(p => norm(p.name) === norm(targetPcbName))
    || pcbs.find(p => norm(p.name).includes(norm(targetPcbName)))
    || pcbs[0];
}
if (!chosenPcb) {
  throw new Error('No PCB found. boards=' + JSON.stringify(boards) + ' pcbs=' + JSON.stringify(pcbs));
}

const tabId = await eda.dmt_EditorControl.openDocument(chosenPcb.uuid);
if (!tabId) throw new Error('openDocument failed for PCB ' + chosenPcb.name + ' (' + chosenPcb.uuid + ')');
if (eda.dmt_EditorControl.waitForDocumentReady) {
  await eda.dmt_EditorControl.waitForDocumentReady(tabId);
}
await new Promise(r => setTimeout(r, 1500));

// 1) Native DRC (detailed)
let drcResult = null;
let drcError = null;
try {
  drcResult = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
} catch (e) {
  drcError = String(e && e.message ? e.message : e);
  try {
    drcResult = await eda.pcb_Drc.getDrcResult();
  } catch (e2) {
    drcError += ' | getDrcResult: ' + String(e2);
  }
}

// 2) Export Gerber ZIP
const gerberFile = await eda.pcb_ManufactureData.getGerberFile('Gerber');
if (!gerberFile) throw new Error('getGerberFile returned undefined');
const gerberPath = fabDir + '\\Gerber.zip';
const okG = await eda.sys_FileSystem.saveFileToFileSystem(gerberPath, gerberFile);

// 3) Export BOM CSV
const bomFile = await eda.pcb_ManufactureData.getBomFile('BOM', 'csv');
let okB = false;
if (bomFile) {
  okB = await eda.sys_FileSystem.saveFileToFileSystem(fabDir + '\\BOM_raw.csv', bomFile);
}

// 4) Export CPL (PickAndPlace) CSV in mm
const cplFile = await eda.pcb_ManufactureData.getPickAndPlaceFile('CPL', 'csv', 'mm');
let okC = false;
if (cplFile) {
  okC = await eda.sys_FileSystem.saveFileToFileSystem(fabDir + '\\CPL_raw.csv', cplFile);
}

return {
  boards: boards.map(b => ({ name: b.name, pcb: b.pcb, schematic: b.schematic })),
  pcbs: pcbs.map(p => ({ uuid: p.uuid, name: p.name })),
  chosenPcb: { uuid: chosenPcb.uuid, name: chosenPcb.name },
  saved: { gerber: okG, bom: okB, cpl: okC },
  drcError,
  drcResult
};
"""
        exp = _invoke_js(
            sid,
            js_export,
            {
                "targetBoardName": entry["target_board_name"],
                "targetPcbName": entry["target_pcb_name"],
                "fabDir": str(fab_dir),
            },
            timeout_ms=240000,
        )
    finally:
        _close_session(sid)

    # Normalize raw UTF-16 BOM / CPL exports into clean UTF-8 CSV alongside originals
    for kind in ("BOM", "CPL"):
        raw_p = fab_dir / f"{kind}_raw.csv"
        utf8_p = fab_dir / f"{kind}.csv"
        if raw_p.exists():
            raw_bytes = raw_p.read_bytes()
            if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
                text = raw_bytes.decode("utf-16")
            else:
                text = raw_bytes.decode("utf-8-sig", errors="replace")
            utf8_p.write_text(text, encoding="utf-8", newline="\n")

    # Save native DRC + export summary JSON
    summary = {
        "id": entry["id"],
        "slug": slug,
        "eprj3_file": str(eprj3_file),
        "chosen_pcb": exp.get("chosenPcb"),
        "all_boards": exp.get("boards"),
        "all_pcbs": exp.get("pcbs"),
        "saved": exp.get("saved"),
        "drc_error": exp.get("drcError"),
        "native_drc": exp.get("drcResult"),
    }
    (out_dir / "export_baseline.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Convert real .epro2 boards via lceda-pro and export Gerber/BOM/CPL/DRC.")
    parser.add_argument("--slug", type=str, default=None, help="Process only one board slug.")
    parser.add_argument("--force", action="store_true", help="Re-import and re-export even if cache exists.")
    args = parser.parse_args(argv)

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    boards = manifest["boards"]
    if args.slug:
        boards = [b for b in boards if b["slug"] == args.slug or b["id"].lower() == args.slug.lower()]
        if not boards:
            raise SystemExit(f"No board matched --slug {args.slug}")

    results = []
    for entry in boards:
        print(f"=== Exporting {entry['id']} ({entry['slug']}) ===", flush=True)
        res = export_single_board(entry, force=args.force)
        drc = res.get("native_drc") or {}
        v_count = len(drc.get("violations") or []) if isinstance(drc, dict) else None
        print(
            f"  DONE: pcb={res.get('chosen_pcb')} saved={res.get('saved')} "
            f"drc_violations={v_count} drc_err={res.get('drc_error')}",
            flush=True,
        )
        results.append(
            {
                "id": entry["id"],
                "slug": entry["slug"],
                "chosen_pcb": res.get("chosen_pcb"),
                "saved": res.get("saved"),
                "drc_violations": v_count,
                "drc_error": res.get("drc_error"),
            }
        )
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
