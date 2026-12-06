# Tool Evolution from Real Benchmark Trajectories (`eprj3-lens-bench v1.0` & `v2-Hard`)

> **Scope**: Empirical trajectory mining across 11 models on `v1.0` (408 blind runs) and 10 models on `v2-Hard` (96 isolated zero-hint full-board sign-off runs) to evolve `eprj3-lens` core primitives.
> **Design Principle**: 100% pure read-only, zero guessing, zero hidden heuristics, few orthogonal composable primitives.

---

## 1. Empirical Bottlenecks & Failure Modes Mined from Real Runs

### 1.1 Context Window Bloat from `eprj3-lens check` Stdout (55 KB – 428 KB / call)
Direct measurement of `eprj3-lens check --profile universal --no-format-validate` on the 5 real OSHWHub boards in `real_suite_cache/base/`:

| Board | Layers | Components | Findings | Full JSON Stdout Size |
| :--- | :---: | :---: | :---: | :---: |
| `a1` (`ColorEasyPico2`) | 2L | 65 | 135 | **116.9 KB** |
| `b1` (`USB3 PDHub CH634W6G`) | 4L | 89 | 170 | **141.7 KB** |
| `b2` (`USB3 LA CH32H417`) | 4L | 115 | 50 | **54.9 KB** |
| `c1` (`200W Buck-Boost`, 258 vias) | 4L | 93 | 393 | **427.8 KB** |
| `d1` (`HuangshanPi SF32LB52`) | 4L | 156 | 96 | **93.5 KB** |

**Impact observed**:
- Every full-board sign-off starts with `eprj3-lens check`, dumping 55–428 KB of repetitive `geometry.silk_on_pad`, `gerber.silk_gto_defects`, and `geometry.via_pad_clearance` findings directly into the agent's context window—even when `--out-dir` already wrote the full report to `<out_dir>/check_report.json`.
- Smaller/context-sensitive models (e.g. `gpt-6-luna`, `gpt-6-sol`) lose focus on secondary visual defects once tens of thousands of tokens are consumed by raw finding arrays.

### 1.2 ~30s External `lceda-pro format validate` Latency Stall
- `file.format_validate` spawns `lceda-pro format validate --file <path>` (up to 30s timeout per `.epcb2`/`.esch2` file). On full-board iterative checks where the agent inspects multiple revisions or re-checks read-only staged boards, this dominates wall-clock latency (`test_all_benchmark_boards_pass_format_validate` alone accounts for >60s of the 81s test suite).
- When skipped via `--no-format-validate`, the rule must explicitly record `status: "SKIPPED"` with a clear `skipped_reason`—never silently omitted and never falsely claiming `PASS`.

### 1.3 Serial Single-IC Rendering vs. Contact-Sheet Batching (`163s` vs. `765s–1204s`)
Comparing the three `8/8 (100% Exact-Board)` co-champions on `v2-Hard G2`:

| Model | Exact-Board | Defect F1 | Avg Time / Board | Avg `view` Calls | Total Work PNGs (`H-04` 156c / 95 BOT) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`gpt-6.2-astra`** | **100% (8/8)** | **100%** | **163.2 s** | **9.25** | 18 PNGs (batched PIL contact sheets) |
| **`gemini-4-neon`** | **100% (8/8)** | **100%** | 765.3 s (4.7×) | 19.0 | 36 PNGs (serial individual crops) |
| **`gemini-4-carbon`** | **100% (8/8)** | **100%** | 1203.5 s (7.4×) | 13.6 | 24 PNGs (serial individual crops) |
| `gemini-4-hydrogen` | 87.5% (7/8) | 96.3% | 848.1 s | 18.5 | 36 PNGs (serial individual crops) |

**Insight**:
- `gpt-6.2-astra` achieved **100% accuracy in 163.2s** (4.7×–7.4× faster than Gemini co-champions) by scripting ad-hoc PIL contact sheets to inspect all active/polarized ICs in 1–2 visual turns instead of 15–28 serial `eprj3-lens view --focus <ref>` round-trips.
- However, writing ad-hoc PIL stitching scripts is fragile and loses automatic per-side bottom mirroring (`--flip` + `GBL/GBS/GBP/GBO`), consistent scale bars, and CPL rotation headers—causing weaker models to forget `--flip` on bottom-side QFN/MOSFETs (e.g. `U2@BOT` on `H-02`, `U5@BOT` on `H-04`, `Q2@BOT` on `H-07`).

### 1.4 Ad-Hoc `.epcb2` `difflib` Scripts on Revision Diff Tasks (`H-06`, `H-07`, `R-T3V-06/07`)
- As documented in `REPORT_V2.md §6.1`, strong agents on Rev A → Rev B tasks (`H-06`, `H-07`) wrote one-off Python scripts to parse raw `.epcb2` record streams, diff `CPL.csv` rows, and unpack `Gerber.zip` layers before knowing where to point `view --compare`.
- Meanwhile, `gpt-6-sol` missed `C10` on `H-06` and `gpt-6-luna` scored `0/2` on `H-06` and `0/1` on `H-07` because there was no first-class read-only `eprj3-lens diff <rev_a> <rev_b>` primitive producing a deterministic structural + silkscreen + CPL + Gerber change inventory with auto-rendered hotspots.
- Crucially, real tapeout regressions also include **source-vs-Gerber desyncs** (e.g. Gerber modified without `.epcb2` change, or `.epcb2` edited without re-exporting Gerber), which raw `.epcb2` text diffs completely miss.

### 1.5 Multi-Defect Early-Stopping Bias (`H-02` B1 4L: 3 Orthogonal Defects)
- `H-02` (`b1`, 89 components, 4-layer) contains 3 independent defects across different domains and sides:
  1. `gerber.paste_coverage` on `U1` (TOP, caught by `check`)
  2. `visual.silk_pin1_mismatch` on `U2` (BOT QFN-20, zero DRC flags)
  3. `visual.silk_attribution_ambiguity` on `R1` (TOP 0402 resistor, zero DRC flags)
- Only **5/10 models** caught all 3. Both `gpt-6.1-terra` (1/3) and `gpt-6-luna` (1/3) stopped after reporting the deterministic `U1` paste error; `gpt-6-astra` and `gemini-4-hydrogen` caught `U1` + `U2` (2/3) but stopped before zooming into passive silkscreen clusters (`R1/R2`).

### 1.6 CLI / MCP / `SKILL.md` Contract Drift & Renderer Edge Bugs
Auditing `SKILL.md`, `skills/eprj3-lens/SKILL.md`, `cli.py`, `mcp_server.py`, `renderer/presets.py`, and `renderer/raster.py` exposed concrete contract mismatches:
1. **`SKILL.md` `--diff-layer` vs `--compare-layer` drift**: `skills/eprj3-lens/SKILL.md` line 93 documented `--compare <after_proj> --compare-mode onion_diff --diff-layer GTL`, whereas `cli.py` ignores `--diff-layer` unless `--diff-gerber` is passed (`onion_diff` uses `--compare-layer`)!
2. **`renderer/raster.py` visible-side layer token mismatch**: Lines 2239–2244 checked `"TOP_MASK"`, `"TOP_PASTE"`, `"BOT_MASK"`, `"BOT_PASTE"` instead of the canonical `presets.py` tokens `"TOP_SOLDER_MASK"`, `"TOP_PASTE_MASK"`, `"BOT_SOLDER_MASK"`, `"BOT_PASTE_MASK"`, `"PADS_TOP"`, `"PADS_BOT"`. Passing `--layers "GBS:0.8,GBP:0.8"` therefore failed to restrict annotations to bottom-side components.
3. **`--halo` signed/color syntax (already fixed in `9bd4ee2`)**: `gpt-6-luna` failed on `HCASE-05` after copying `--halo "outline:-0.5:#ff5252"` from `SKILL.md`. Automated SKILL-vs-CLI contract smoke tests are needed to prevent future doc drift.
4. **Root `SKILL.md` vs `skills/eprj3-lens/SKILL.md` divergence**: Root `SKILL.md` (37 lines) lagged behind `skills/eprj3-lens/SKILL.md` (175 lines) and lacked the anti-early-stopping workflow and new primitives.

---

## 2. Four High-ROI Orthogonal Tool Upgrades

| # | Upgrade | Primary Files | Problem Solved |
| :-: | :--- | :--- | :--- |
| **1** | **`check` Context Slimming + Fast Mode** | `rules/core.py`, `cli.py`, `mcp_server.py` | Shrinks default `check` stdout from 55–428 KB to **< 8 KB** deterministic rule summary JSON (`--full-json` preserves full stdout; `<out_dir>/check_report.json` stays unabridged). Clean `--no-format-validate` / `no_format_validate` records `status: "SKIPPED"` + `skipped_reason`. |
| **2** | **Native Batch Microscope Contact Sheet** | `renderer/contact_sheet.py`, `renderer/__init__.py`, `cli.py`, `mcp_server.py` | Replaces 15–28 serial `view` calls and ad-hoc PIL scripts with a single `view --contact-sheet --focus-group active_ics` or `--focus-grid U1,U2,Q1` call featuring auto per-component side & bottom `--flip`, dark high-contrast tile banners (`Designator \| TOP/BOT (MIRRORED)` + device/pkg + `CPL: XXX.X°`), mm scale bars, factual annotations, and deterministic pagination (`--page`, `--max-tiles`). |
| **3** | **Native Cross-Revision Read-Only Diff** | `diff.py`, `cli.py`, `mcp_server.py` | First-class `eprj3-lens diff <rev_a> <rev_b>` + MCP `diff_revisions` inventorying components, pads, vias (with nearest component ≤3 mm), silkscreen (designator + footprint strokes/fills + standalone), CPL, and per-layer Gerber changes (including explicit source-vs-Gerber desync detection), clustered into ranked spatial hotspots with auto-flipped `side_by_side` / `onion_diff` PNGs. |
| **4** | **Contract Audit + Anti-Early-Stopping Checklist** | `SKILL.md`, `skills/eprj3-lens/SKILL.md`, `renderer/raster.py`, `tests/test_tool_evolution.py` | Fixes `raster.py` visible-side token bug & `SKILL.md` flag drift, synchronizes both `SKILL.md` copies, adds the **Multi-Defect Anti-Early-Stopping Checklist**, and locks every CLI/MCP/SKILL contract with automated pytest tests + real-board visual QA. |
