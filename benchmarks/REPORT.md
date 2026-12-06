# `eprj3-lens-bench-real v1.0` — Multi-Model Blind PCB Verification Report

> **Suite**: `eprj3-lens-bench-real v1.0` — 24 blind hardware verification tasks derived from 5 real open-source OSHWHub EasyEDA Pro projects (`.epro2` / `.eprj3` + real Gerber/Excellon CAM packs + CPL CSVs)  
> **Scope**: **11 models** across **3 vendors** (Anthropic, Google, OpenAI) · **17 model×group runs** · **408 blind task submissions** (`24/24` files per run)  
> **Grading**: 100% deterministic via [`benchmarks/grade.py`](grade.py) against [`benchmarks/answer_key/real_ground_truth.json`](answer_key/real_ground_truth.json) using isolated blind ID maps (`CASE-01`..`CASE-24` → `R-T*`)

---

## 1. Executive Summary

Evaluating LLM agents on real multi-layer EasyEDA Pro PCBs exposes a dramatic gap between **unassisted file inspection (`G0`)** and **structured CAD + physics + microscopy tooling (`G2`)**:

1. **Massive `G0 → G2` Capability Leap Across All 3 Flagships** (`Claude Opus 5.5`, `Gemini 4 Neon`, `GPT-6.2-Sol`):
   - **Defect F1**: `61.5%–74.1%` (`G0`) → **`100.0%`** (`G2`) — a gain of **`+25.9` to `+38.5 pp`**.
   - **Numeric Physics Accuracy (±2%)**: `6.2%–12.5%` (`G0`) → **`100.0%`** (`G2`) — a gain of **`+87.5` to `+93.8 pp`** across IR-drop, thermal rise (1oz vs 2oz), decoupling loop length, return-path length, and silkscreen protrusion measurements.
   - **All-Fields Answer Accuracy (82 fields)**: `57.3%–62.2%` (`G0`) → **`100.0%`** (`G2`) — **`+37.8` to `+42.7 pp`**.
   - **T3-V Pure Visual Accuracy**: `33.3%–66.7%` (`G0`) → **`100.0%`** (`G2`) — **`+33.3` to `+66.7 pp`**.
   - **Clean-Board False Positive Rate (`T3-N`)**: `GPT-6.2-Sol` dropped from **`20.0% → 0.0%`**; all 3 flagships achieved **`0.0% FPR`** with `eprj3-lens`.
2. **Tooling Democratizes Expert-Level Hardware Verification (`11-Model G2 Ladder`)**:
   - **9 out of 11 models** spanning flagship, mid-tier, and fast-tier families (`Claude Opus 5.5`, `Claude Sonnet 5.5`, `Gemini 4 Neon`, `Gemini 4 Carbon`, `Gemini 4 Hydrogen`, `GPT-6.2-Sol`, `GPT-6.2-Astra`, `GPT-6.1-Sol`, `GPT-6-Astra`) achieved **`100.0%` Defect F1, `100.0%` Verdict Accuracy, `100.0%` Answer Accuracy (`82/82`), `100.0%` Numeric (±2%), and `0.0%` Clean-Board FPR** when equipped with `eprj3-lens` (`G2`).
   - Even **fast/lightweight models** (`Gemini 4 Hydrogen`, `Gemini 4 Carbon`, `Claude Sonnet 5.5`, `GPT-6-Astra`) outperformed unassisted frontier flagships (`G0`) by **`+25.9` to `+38.5 pp`** in F1 and **`+87.5` to `+93.8 pp`** in quantitative physics accuracy.
3. **Clear Capability Boundary on Smaller / Stress-Tested Models**:
   - `GPT-6-Sol` achieved **`93.8%` F1 / `100.0%` Verdict Acc / `98.8%` Answer Acc (`81/82`) / `0.0%` FPR**, missing only one component attribution on `R-T3V-02` (correctly flagging the 90° CPL rotation mismatch between `Q4` and `Q8`, but blaming `Q4` instead of cross-checking `.epcb2` placement angle `270°` to pinpoint `Q8`).
   - `GPT-6-Luna` hit **`100.0%` Numeric (±2%)** on deterministic physics queries thanks to `eprj3-lens` solvers, yet dropped to **`58.1%` F1 / `54.2%` Verdict Acc / `100.0%` Clean FPR** due to schema omissions (`18/24` valid JSONs missing `task_id` on `CASE-13..18`), multi-step visual misattributions, and conservative over-flagging on unverified clean boards.

---

## 2. Benchmark Design & Experimental Protocol

### 2.1 Task Suite Composition (`24` Real-Board Tasks · `82` Answer Fields)

All tasks operate on real open-source EasyEDA Pro boards exported into isolated blind directories (`CASE-01`..`CASE-24`) with all ground-truth identifiers, tier labels, and answer keys removed from the agent sandbox:

| Tier | Count | Description | Evaluated Skills |
|---|---:|---|---|
| **`T1`** | 6 | Board-level parsing, pad/orientation audit, 1oz vs 2oz IR-drop & thermal rise | `.eprj3`/`.epro2` geometry parsing, FEM IR-drop & IPC-2152 thermal physics |
| **`T2`** | 6 | Multi-domain SI/PI & DFM diagnostics (decoupling loops, split-plane return paths, thermal vias, via-in-pad, duplicate Excellon drills, solder-mask expansion, silkscreen edge protrusion) | Decoupling loop solver, reference-plane split detection, Gerber/Excellon CAM auditing |
| **`T3-V (Pure)`** | 3 | Pure visual/spatial defects with **zero** deterministic DRC flags: bottom silkscreen Pin-1 dot opposite physical Pin 1 (`R-T3V-01`, `R-T3V-03`), ambiguous silkscreen designator placement beside neighbor pads (`R-T3V-04`) | Mirrored bottom microscopy (`--flip`), silkscreen-to-pad spatial attribution |
| **`T3-V (Triage)`** | 4 | Cross-artifact & revision visual triage: CPL rotation mismatch vs physical orientation (`R-T3V-02`), missing Gerber `GTP` paste coverage (`R-T3V-05`), incomplete Rev A → Rev B via-in-pad fixes (`R-T3V-06`, `R-T3V-07`) | Source vs real Gerber paste XOR comparison, Rev A vs Rev B side-by-side diffing |
| **`T3-N`** | 5 | Clean-board negative controls (scoped top/bottom audits, clean Gerber paste match, complete Rev B fix) | False-positive restraint (`Clean FPR`), avoiding hallucinated defects |

### 2.2 Experimental Groups (`G0` / `G1` / `G2`)

| Group | Condition | Available Capabilities |
|---|---|---|
| **`G0`** | Baseline (Raw Files Only) | Raw `.epro2`/`.eprj3` archives, Gerber/Excellon files, `CPL.csv`, and standard host shell/Python — **no `eprj3-lens`** |
| **`G1`** | `eprj3-lens` Structured Data + Physics | `inspect_board_summary`, `slice_region`, `analyze_physics`, `run_checks` — **no `render_view` / image rendering** |
| **`G2`** | `eprj3-lens` Full Vision + Microscopy | Full `G1` suite **plus** `render_view` (microscope PNGs, `--flip` mirrored bottom views, Gerber overlays, paste XOR, Rev A/B side-by-side diffs) |

> **Runtime Note**: All `codex` provider runs executed with `reasoningEffort: "high"`. All `antigravity` provider runs (Google Gemini 4 family & Anthropic Claude 5.5 family) executed on their provider `-high` reasoning variants. Submissions were never edited, patched, or post-processed after agent completion.

---

## 3. Stage A — Three-Flagship Controlled Ablation (`G0 → G1 → G2`)

| Vendor | Model | Group | Defect F1 | Recall | Precision | Verdict Acc | Answer Acc (82) | Numeric (±2%) | T3-V Pure | T3-V Triage | Clean FPR (`T3-N`) | Grounding |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Anthropic | `claude-opus-5-5` | `G0` | 61.5% | 50.0% | 80.0% | 79.2% | 62.2% (51/82) | 6.2% | 66.7% | 50.0% | 0.0% | 100.0% |
| Anthropic | `claude-opus-5-5` | `G1` | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | **100.0%** | **100.0%** | **0.0%** | 100.0% |
| Anthropic | `claude-opus-5-5` | `G2` | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | **100.0%** | **100.0%** | **0.0%** | 100.0% |
| Google | `gemini-4-neon` | `G0` | 74.1% | 62.5% | 90.9% | 79.2% | 58.5% (48/82) | 6.2% | 33.3% | 50.0% | 0.0% | 100.0% |
| Google | `gemini-4-neon` | `G1` | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | **100.0%** | **100.0%** | **0.0%** | 100.0% |
| Google | `gemini-4-neon` | `G2` | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | **100.0%** | **100.0%** | **0.0%** | 100.0% |
| OpenAI | `gpt-6.2-sol` | `G0` | 71.4% | 62.5% | 83.3% | 75.0% | 57.3% (47/82) | 12.5% | 33.3% | 50.0% | 20.0% | 100.0% |
| OpenAI | `gpt-6.2-sol` | `G1` | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | **100.0%** | **100.0%** | **0.0%** | 95.8% |
| OpenAI | `gpt-6.2-sol` | `G2` | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | **100.0%** | **100.0%** | **0.0%** | 91.7% |

### 3.1 Quantified Net Gain (`G0 → G2`)

| Flagship Model | Δ Defect F1 | Δ Verdict Acc | Δ Answer Acc | Δ Numeric (±2%) | Δ T3-V Pure | Δ Clean FPR |
|---|---:|---:|---:|---:|---:|---:|
| `claude-opus-5-5` | **+38.5 pp** | **+20.8 pp** | **+37.8 pp** | **+93.8 pp** | **+33.3 pp** | 0.0 pp (0% → 0%) |
| `gemini-4-neon` | **+25.9 pp** | **+20.8 pp** | **+41.5 pp** | **+93.8 pp** | **+66.7 pp** | 0.0 pp (0% → 0%) |
| `gpt-6.2-sol` | **+28.6 pp** | **+25.0 pp** | **+42.7 pp** | **+87.5 pp** | **+66.7 pp** | **−20.0 pp** (20% → 0%) |

### 3.2 Methodological Discussion: Agent-Host `G1` vs API-Only `G1` (`G2 − G1 = +0.0 pp`)

An important empirical finding from Stage A is that **all three frontier coding agents scored `100.0%` on both `G1` and `G2`** (`Δ F1 = +0.0 pp`, `Δ T3-V = +0.0 pp`). Inspecting the execution traces explains *why*:

- In an **Agent-Host harness** (where agents retain full local shell + Python execution alongside `eprj3-lens` JSON tools), `Claude Opus 5.5`, `Gemini 4 Neon`, and `GPT-6.2-Sol` compensated for the absence of `render_view` in `G1` by **writing custom one-off Python scripts** to directly parse raw `.epcb2` JSON line segments, unzip raw `.GBO`/`.GTO` Gerber coordinate polygons, compute Euclidean distances from silkscreen Pin-1 dots to every pad, and numerically check Gerber `GTP` aperture overlap.
- In **`G2`**, `render_view` replaces fragile ad-hoc geometry scraping with single-call visual microscopy (`--flip` mirrored bottom overlays, source-vs-Gerber paste XOR, and Rev A/B side-by-side renders), giving engineers direct auditable PNG evidence and cutting manual parser scripting.
- **Implication for future ablations**: To isolate the pure `G2 − G1` visual delta without shell-scraping confounds, evaluate models through the **tool-only API harness** (`benchmarks/run_api.py`), where agents can only call the declared MCP tools (`G1` JSON-only vs `G2` JSON + `render_view`) and cannot invoke arbitrary Python scripts on raw Gerber archives.

---

## 4. Stage B — Full 11-Model `G2` (`lens_full_vision`) Ladder

All 11 models evaluated blindly on the identical 24-task `G2` sandbox (`24/24` files written per model):

| Rank | Vendor | Model | Files | Schema Valid | Defect F1 | Recall | Precision | Verdict Acc | Answer Acc (82) | Numeric (±2%) | T3-V Pure | T3-V Triage | Clean FPR (`T3-N`) | Grounding |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Anthropic | `claude-opus-5-5` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 100.0% |
| 1 | Google | `gemini-4-neon` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 100.0% |
| 1 | Google | `gemini-4-carbon` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 100.0% |
| 1 | Google | `gemini-4-hydrogen` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 100.0% |
| 5 | OpenAI | `gpt-6.1-sol` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 95.8% |
| 6 | OpenAI | `gpt-6.2-sol` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 91.7% |
| 7 | Anthropic | `claude-sonnet-5-5` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 87.5% |
| 7 | OpenAI | `gpt-6-astra` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 87.5% |
| 9 | OpenAI | `gpt-6.2-astra` | 24/24 | 24/24 | **100.0%** | 100.0% | 100.0% | **100.0%** | **100.0%** (82/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 75.0% |
| 10 | OpenAI | `gpt-6-sol` | 24/24 | 24/24 | **93.8%** | 93.8% | 93.8% | **100.0%** | **98.8%** (81/82) | **100.0%** | 100.0% | 100.0% | **0.0%** | 95.8% |
| 11 | OpenAI | `gpt-6-luna` | 24/24 | 18/24 | **58.1%** | 56.2% | 60.0% | **54.2%** | **61.0%** (50/82) | **100.0%** | 0.0% | 25.0% | **100.0%** | 62.5% |

*(Ties in F1 / Verdict / Answer / FPR are ordered by canonical Evidence Grounding rate.)*

---

## 5. Per-Tier Breakdown (`T1` / `T2` / `T3-V Pure` / `T3-V Triage` / `T3-N`)

### 5.1 Stage A (`G0` Baseline Failures by Tier)

| Model (`G0`) | `T1` Verd / Ans / Num | `T2` Verd / Ans / Num | `T3-V (Pure)` Verd / F1 | `T3-V (Triage)` Verd / F1 | `T3-N` Clean FPR |
|---|---|---|---|---|---|
| `claude-opus-5-5` (`G0`) | 83.3% / 45.8% / 0.0% | 83.3% / 59.1% / 20.0% | 66.7% / 40.0% | 50.0% / 66.7% | 0.0% |
| `gemini-4-neon` (`G0`) | 100.0% / 33.3% / 0.0% | 83.3% / 59.1% / 20.0% | 33.3% / 0.0% | 50.0% / 66.7% | 0.0% |
| `gpt-6.2-sol` (`G0`) | 100.0% / 37.5% / 0.0% | 83.3% / 59.1% / 40.0% | 33.3% / 0.0% | 50.0% / 66.7% | **20.0%** |

Why `G0` collapses on real boards:
- **`T1` / `T2` Quantitative Physics (`0%–40%` Numeric)**: Without a calibrated FEM IR-drop / IPC-2152 thermal solver or decoupling loop graph solver, frontier models approximate copper resistance by hand or read wrong trace widths/layers, missing 1oz vs 2oz voltage drops and temperature rises by `>2%` on 14–15 out of 16 numeric fields.
- **`T3-V` Visual / Spatial (`0%–66.7%`)**: Without rendered mirrored microscopy or real-Gerber paste XOR overlays, `G0` models frequently miss inverted bottom silkscreen Pin-1 dots (`R-T3V-01`, `R-T3V-03`), CPL rotation mismatches (`R-T3V-02`), and missing `GTP` paste apertures (`R-T3V-05`).
- **`T3-N` False Alarm (`gpt-6.2-sol` `G0` = `20.0%` FPR)**: On `R-T3N-01`, unassisted inspection falsely flagged a clean scoped top-side region (`U3`/`X1`) as `FAIL`.

### 5.2 Stage B (`G2` Imperfect Models by Tier)

All 9 top models scored **`100.0%` across every tier** (`T1`, `T2`, `T3-V Pure`, `T3-V Triage`, `T3-N`). Below is the exact per-tier breakdown for the two differentiated models:

| Model (`G2`) | `T1` Verd / Ans / Num | `T2` Verd / Ans / Num | `T3-V (Pure)` Verd / F1 | `T3-V (Triage)` Verd / F1 | `T3-N` Clean FPR |
|---|---|---|---|---|---|
| `gpt-6-sol` (`G2`) | 100% / 100% / 100% | 100% / 100% / 100% | 100% / 100% | 100% / 75.0% *(1 attribution swap)* | **0.0%** |
| `gpt-6-luna` (`G2`) | 100% / 100% / 100% | 100% / 100% / 100% *(1 rule mismatch on `R-T2-01`)* | 0.0% / 0.0% *(missing `task_id`)* | 25.0% / 40.0% *(missing `task_id` on 3/4)* | **100.0%** |

---

## 6. Error Mode Taxonomy & Methodological Notes

### 6.1 Specific Error Modes Observed in `G2`

1. **Cross-Artifact Attribution Swap (`openai/gpt-6-sol` on `R-T3V-02` / `CASE-14`)**:
   - `gpt-6-sol` correctly discovered that identical bottom MOSFETs `Q4` and `Q8` share the same physical orientation while their `CPL.csv` rotations differ by `90°` (`270°` vs `0°`), correctly outputting `board_verdict = "FAIL"` and `cpl_rotation_error_deg = 90`.
   - However, it attributed the defect to **`Q4`** rather than **`Q8`** because it compared `Q4` vs `Q8` relatively without anchoring against the `.epcb2` CAD placement angle (`270°` for both), where `Q8` (`0°` in CPL) is the discordant component.
2. **Schema Non-Compliance & Unverified Over-Flagging (`openai/gpt-6-luna`)**:
   - **Deterministic physics resilience**: Even on `gpt-6-luna`, `eprj3-lens` physics and parsing tools lifted **`T1` + `T2` Answer Accuracy and Numeric (±2%) Accuracy to `100.0%`** (`16/16` numeric checks passed!).
   - **Schema omission on `CASE-13..18`**: `gpt-6-luna` wrote all 6 JSON files on disk (`24/24` files) but omitted the required top-level `"task_id"` key on `CASE-13..18`, causing the strict schema grader to reject those 6 submissions (`18/24` schema-valid). Even inspecting the raw on-disk payloads of `CASE-13..18` reveals genuine reasoning errors on 4 of 6 cases: wrong angle (`180°` vs `90°`) on `CASE-14`, wrong component (`U3` vs `U2`) on `CASE-15`, swapped designator/neighbor (`R2`/`R1` vs `R1`/`R2`) on `CASE-16`, and false `PASS` (`both_fixed: true`) on `CASE-18` where `C13.1` still contained a via-in-pad. Only `CASE-13` and `CASE-17` had correct payload content.
   - **Clean-board over-flagging (`T3-N` `100.0%` FPR)**: On `CASE-20..24`, `gpt-6-luna` encountered Windows console encoding friction and incomplete visual review, candidly noting its verification was incomplete while writing `FAIL` verdicts across all 5 clean boards.
3. **Evidence Grounding Metric Interpretation (`75.0%–95.8%` on 100%-Accurate Models)**:
   - `benchmarks/grade.py` checks whether a submission's `tools_used` array contains the canonical MCP tool name set expected for each task (e.g., `slice_region` for pad counts or `inspect_board_summary` for board metadata).
   - Several `100.0%`-accurate runs (`claude-sonnet-5-5` 87.5%, `gpt-6.2-astra` 75.0%, `gpt-6-astra` 87.5%, `gpt-6.2-sol` 91.7%, `gpt-6.1-sol` 95.8%) recorded CLI subcommand aliases (`"slice"`, `"check"`, `"view"`) or verified pad/angle data via `render_view` + `inspect_board_summary` without invoking `slice_region`. These reflect tool-naming / workflow-path differences rather than hallucinated answers (`82/82` answers were exact).

---

## 7. Reproducibility & Adding Future Models (e.g., DeepSeek API Harness)

The benchmark grading pipeline is fully decoupled from model runners. To evaluate any OpenAI-compatible or DeepSeek model via the API harness and merge it into the exact same leaderboard without re-running existing models:

```bash
# 1. Export isolated blind sandboxes (G0 / G1 / G2) + external blind maps
python -m benchmarks.export_blind_sandbox \
  --suite-dir benchmarks/real_suite_cache \
  --out-dir /tmp/eprj3_lens_real_bench \
  --map-dir /tmp/eprj3_lens_real_bench_maps

# 2. Run any OpenAI-compatible / DeepSeek model via tool-only API harness
python -m benchmarks.run_api \
  --sandbox /tmp/eprj3_lens_real_bench/G2 \
  --group G2 \
  --vendor deepseek \
  --model deepseek-reasoner \
  --base-url https://api.deepseek.com/v1 \
  --api-key "$DEEPSEEK_API_KEY" \
  --out-dir benchmarks/results/deepseek/deepseek-reasoner/G2

# 3. One-line deterministic re-grading & leaderboard regeneration across ALL models
python -m benchmarks.grade \
  --scan-results benchmarks/results \
  --ground-truth benchmarks/answer_key/real_ground_truth.json \
  --blind-map /tmp/eprj3_lens_real_bench_maps/G2_blind_id_map.json \
  --leaderboard benchmarks/results/leaderboard.md
```

---

## 8. Artifact Index

- Auto-generated Leaderboard: [`benchmarks/results/leaderboard.md`](results/leaderboard.md)
- Machine-Readable Full Metrics (all 17 runs, per-tier breakdown): [`benchmarks/results/full_metrics.json`](results/full_metrics.json)
- Raw Blind Submissions (408 JSON files across 11 models): [`benchmarks/results/`](results/)
- Deterministic Ground Truth Key: [`benchmarks/answer_key/real_ground_truth.json`](answer_key/real_ground_truth.json)
- Summary Chart: [`docs/images/benchmark_results.png`](../docs/images/benchmark_results.png)
