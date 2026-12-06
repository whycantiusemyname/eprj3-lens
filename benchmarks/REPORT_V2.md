# `eprj3-lens-bench v2-Hard` Evaluation Report (10-Model Zero-Hint Full-Board Blind Sign-Off)

**Date**: 2026-12-07  
**Suite Version**: `v2.0-Hard` ([`benchmarks/tasks/v2_hard_tasks.json`](tasks/v2_hard_tasks.json), [`benchmarks/answer_key/v2_hard_ground_truth.json`](answer_key/v2_hard_ground_truth.json))  
**Persisted Raw Results**: [`benchmarks/results_v2/`](results_v2/v2_full_summary.json) (preserves `v1` results in [`benchmarks/results/`](results/) untouched)  
**Overview Chart**: [`docs/images/benchmark_v2_hard.png`](../docs/images/benchmark_v2_hard.png)

![eprj3-lens-bench v2-Hard Leaderboard & Vision Net Gain](../docs/images/benchmark_v2_hard.png)

---

## 1. Executive Summary: Why `v2-Hard`?

`v1.0` ([`benchmarks/REPORT.md`](REPORT.md)) validated cross-model compatibility and demonstrated a large `G0 → G2` gain across 11 models, but its prompts named target components or regions, allowing 9/11 models to saturate at 100% F1.

**`eprj3-lens-bench v2-Hard`** eliminates every prompt hint and evaluates **full-board pre-tapeout final sign-off** across 5 real open-source EasyEDA Pro (OSHWHub) 2-layer and 4-layer boards (65–156 components, up to 95 bottom-side parts, 200W power stage with 258 baseline thermal/VIPPO vias):

- **Byte-for-byte identical unified work order** across all 8 tasks (`H-01..H-08`): zero component hints, zero bounding-box hints, zero defect-count hints, zero defect-type hints, and zero clean-vs-faulty hints.
- **Authentic fab-pack integrity**: every `.epcb2` mutation passes delta-zero `lceda-pro format validate` (7/7 PASS) and triggers an authentic headless EasyEDA Pro Gerber re-export (`Gerber.zip`), visually verified across all 8 HD audit plates.
- **Strict isolation & anti-cheat**:
  - **1 task = 1 independent agent session** (`96` total isolated single-task runs: `10 models × 8 G2 tasks + 2 flagships × 8 G1 tasks`), randomized neutral IDs (`HCASE-01..HCASE-08`) with frozen external blind maps (`blind_map_G1.json`, `blind_map_G2.json`), and per-model-per-task unique output files (no shared `submission.json`).
  - In `G1` (structured tools without `view`), raw board files (`.epcb2`, `.esch2`, `Gerber.zip`, `CPL.csv`, `BOM.csv`) are **physically vaulted outside the sandbox** and accessed exclusively through a path-scrubbed read-only proxy (`lens_g1.py`) whitelisting only `summary`, `check`, and `slice`.

### Headline Findings

1. **Massive, non-saturated `G1 → G2` Vision Net Gain**: Without `view` (`G1`), both frontier flagships fail full-board sign-off (**12.5%–25.0% Exact-Board Match**, **42.9%–50.0% Recall**, **0/3 = 0.0%** CPL polarity rotations). Adding `eprj3-lens view` (`G2`) boosts **`gpt-6.2-sol`** by **+42.0 pp F1 / +75.0 pp Exact-Board Match** and **`gemini-4-neon`** by **+29.9 pp F1 / +62.5 pp Exact-Board Match**.
2. **Clear 10-Model Capability Stratification (`100.0% → 11.1%` F1; `8/8 → 1/8` Exact-Board)**:
   - **Co-Champions (`8/8 = 100.0%` Exact-Board, `100.0%` F1, `0.0%` Clean FPR)**: **`gpt-6.2-astra`** (**163.2s** avg, **9.2** `view` calls — **Pareto-optimal speed/accuracy winner**, 7.4× faster) and **`gemini-4-carbon`** (**1203.5s** avg, **13.6** `view` calls).
   - **Clear Generational Scaling**: OpenAI `Sol` lineage climbs monotonically from **`gpt-6-sol`** (`50.0%` Exact / `80.0%` F1) → **`gpt-6.1-sol`** (`75.0%` Exact / `92.9%` F1) → **`gpt-6.2-sol`** (`87.5%` Exact / `96.6%` F1); OpenAI `Astra` climbs from **`gpt-6-astra`** (`87.5%` Exact / `96.3%` F1) → **`gpt-6.2-astra`** (`100.0%` Exact / `100.0%` F1).
   - **Surgical Speed Outlier**: **`gpt-6.1-terra`** achieves **7/8 (87.5%) Exact-Board** and **100.0% Precision** (`92.3%` F1) in just **98.4s/board** and **2.1 `view` calls** (fastest of all 10 models).
   - **Zero Clean-Board False Positives**: Every single model (**10/10**) passed the unmodified 156-component 4-layer clean control (`H-08`) with **0.0% FPR**.

---

## 2. Full 10-Model `v2-Hard G2` Leaderboard + 2-Flagship `G1` Baselines

All metrics computed deterministically by `python -m benchmarks.grade` against the frozen ground truth (`8` boards, `14` positive GT defects, `1` clean control `H-08`). Ranked by `(Exact-Board Match, Defect F1, Recall, Avg Time)`:

| Rank | Model | Vendor (Provider) | Group | Exact-Board | Defect F1 | Defect Recall | Defect Precision | Clean FPR (`H-08`) | Avg Time (s) | Avg `view` |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **#1** | **`gpt-6.2-astra`** | OpenAI (`codex`, `high`) | `G2` | **100.0% (8/8)** | **100.0%** | **100.0% (14/14)** | **100.0% (14/14)** | **0.0%** | **163.2s** | **9.2** |
| **#2** | **`gemini-4-carbon`** | Google (`antigravity`, `high`) | `G2` | **100.0% (8/8)** | **100.0%** | **100.0% (14/14)** | **100.0% (14/14)** | **0.0%** | 1203.5s | 13.6 |
| **#3** | **`gpt-6.2-sol`** | OpenAI (`codex`, `high`) | `G2` | 87.5% (7/8) | 96.6% | **100.0% (14/14)** | 93.3% (14/15) | **0.0%** | 181.2s | 17.6 |
| **#4** | **`gemini-4-neon`** | Google (`antigravity`, `high`) | `G2` | 87.5% (7/8) | 96.6% | **100.0% (14/14)** | 93.3% (14/15) | **0.0%** | 540.8s | 18.6 |
| **#5** | **`gpt-6-astra`** | OpenAI (`codex`, `high`) | `G2` | 87.5% (7/8) | 96.3% | 92.9% (13/14) | **100.0% (13/13)** | **0.0%** | 191.2s | 10.4 |
| **#6** | **`gemini-4-hydrogen`** | Google (`antigravity`, `high`) | `G2` | 87.5% (7/8) | 96.3% | 92.9% (13/14) | **100.0% (13/13)** | **0.0%** | 848.1s | 18.5 |
| **#7** | **`gpt-6.1-terra`** | OpenAI (`codex`, `high`) | `G2` | 87.5% (7/8) | 92.3% | 85.7% (12/14) | **100.0% (12/12)** | **0.0%** | **98.4s** | **2.1** |
| **#8** | **`gpt-6.1-sol`** | OpenAI (`codex`, `high`) | `G2` | 75.0% (6/8) | 92.9% | 92.9% (13/14) | 92.9% (13/14) | **0.0%** | 237.3s | 11.4 |
| **#9** | **`gpt-6-sol`** | OpenAI (`codex`, `high`) | `G2` | 50.0% (4/8) | 80.0% | 71.4% (10/14) | 90.9% (10/11) | **0.0%** | 241.6s | 10.8 |
| **#10** | **`gpt-6-luna`** | OpenAI (`codex`, `high`) | `G2` | 12.5% (1/8) | 11.1% | 7.1% (1/14) | 25.0% (1/4) | **0.0%** | 169.2s | 4.2 |
| — | `gemini-4-neon` *(baseline)* | Google (`antigravity`, `high`) | `G1` | 25.0% (2/8) | 66.7% | 50.0% (7/14) | 100.0% (7/7) | 0.0% | 461.4s | 0.0 |
| — | `gpt-6.2-sol` *(baseline)* | OpenAI (`codex`, `high`) | `G1` | 12.5% (1/8) | 54.5% | 42.9% (6/14) | 75.0% (6/8) | 0.0% | 135.8s | 0.0 |

> **Notes on Model Coverage & Integrity**:
> - `anthropic / claude-opus-5-5` & `claude-sonnet-5-5` remain pending due to `antigravity` third-party provider quota cooldown (`Resets in ~2h40m` on Wave-1 probes; per protocol, switching to `claudeAgent` was strictly prohibited). They and future external models (e.g., DeepSeek API Harness) can be appended directly to `benchmarks/results_v2/` against the exact same frozen `blind_map_G2.json`.
> - For `gpt-6-luna`, `HCASE-02` and `HCASE-08` returned valid schema-conforming JSON verbatim in their final replies without writing the file to disk; their verbatim reply JSONs were persisted unmodified into `benchmarks/results_v2/openai/gpt-6-luna/G2/`.

### Controlled Vision Net Gain (`G2 - G1`)

| Flagship Model | Δ Defect Recall | Δ Defect Precision | Δ Defect F1 | Δ Exact-Board Match | Δ Latency (`G2 - G1`) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`gpt-6.2-sol`** | **+57.1 pp** | +18.3 pp | **+42.0 pp** | **+75.0 pp** (`1/8 → 7/8`) | +45.4s (+33.4%) |
| **`gemini-4-neon`** | **+50.0 pp** | -6.7 pp *(1 FP on `H-06`)* | **+29.9 pp** | **+62.5 pp** (`2/8 → 7/8`) | +79.4s (+17.2%) |

---

## 3. Per-Defect-Class Breakdown (All 10 `G2` Models + 2 `G1` Baselines)

| Model (`Group`) | `visual.silk_pin1_mismatch` (5 GT) | `visual.polarity_cpl_mismatch` (3 GT) | `visual.silk_attribution_ambiguity` (4 GT) | `gerber.paste_coverage` (2 GT) | Total TP / FP / FN |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`gpt-6.2-astra` (`G2`)** | **5/5** | **3/3** | **4/4** | **2/2** | **14 / 0 / 0** |
| **`gemini-4-carbon` (`G2`)** | **5/5** | **3/3** | **4/4** | **2/2** | **14 / 0 / 0** |
| **`gpt-6.2-sol` (`G2`)** | **5/5** | **3/3** | **4/4** *(+1 FP)* | **2/2** | 14 / 1 / 0 |
| **`gemini-4-neon` (`G2`)** | **5/5** | **3/3** | **4/4** *(+1 FP)* | **2/2** | 14 / 1 / 0 |
| **`gpt-6-astra` (`G2`)** | **5/5** | **3/3** | 3/4 | **2/2** | 13 / 0 / 1 |
| **`gemini-4-hydrogen` (`G2`)** | **5/5** | **3/3** | 3/4 | **2/2** | 13 / 0 / 1 |
| **`gpt-6.1-terra` (`G2`)** | 4/5 | **3/3** | 3/4 | **2/2** | 12 / 0 / 2 |
| **`gpt-6.1-sol` (`G2`)** | 4/5 | **3/3** | **4/4** *(+1 FP)* | **2/2** | 13 / 1 / 1 |
| **`gpt-6-sol` (`G2`)** | 3/5 | **3/3** | 2/4 *(+1 FP)* | **2/2** | 10 / 1 / 4 |
| **`gpt-6-luna` (`G2`)** | 0/5 | 0/3 | 0/4 | 1/2 *(+3 FP)* | 1 / 3 / 13 |
| `gemini-4-neon` (`G1`) | 1/5\* | 0/3 | 4/4 | 2/2 | 7 / 0 / 7 |
| `gpt-6.2-sol` (`G1`) | 0/5 *(+1 FP)* | 0/3 | 4/4 *(+1 FP)* | 2/2 | 6 / 2 / 8 |

\*`gemini-4-neon G1` caught `U4` on `H-06` via a `geometry.silk_on_pad` + silkscreen bbox overhang side-channel; see §6.

**Key Observations**:
- **9/10 `G2` models achieved 3/3 (100%) on `visual.polarity_cpl_mismatch`** (including the `0.0°` bottom-side `Q2` regression enabled by commit `17d48b7`'s `--annotate cpl_arrow` fix), compared to **0/3 (0%)** for both `G1` flagships.
- **`visual.silk_pin1_mismatch` and `visual.silk_attribution_ambiguity` separate tiers cleanly**: `gpt-6.2-astra` and `gemini-4-carbon` score 100% with 0 FP; `gpt-6-astra` and `gemini-4-hydrogen` miss only `R1` on `H-02`; `gpt-6.1-sol` misses `U3` on `H-01`; `gpt-6-sol` misses 2 Pin-1 and 2 silk-attribution defects; `gpt-6-luna` scores 0/12 across all three visual classes and falls for exempted 2-pad passives (`C1`, `C3`, `H1`) on `H-01`.

---

## 4. Per-Board Matrix Across All 10 `G2` Models (`H-01` – `H-08`)

| Task | Board & GT Defects | `6.2-astra` | `carbon` | `6.2-sol` | `neon` | `6-astra` | `hydrogen` | `6.1-terra` | `6.1-sol` | `6-sol` | `6-luna` |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`H-01`** | `A1` 2L (65c): `pin1(U3)`, `silk(C12)` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 1/2 | 1/2 | 0/2 (+3fp) |
| **`H-02`** | `B1` 4L (89c): `pin1(U2)`, `silk(R1)`, `paste(U1)` | ✅ | ✅ | ✅ | ✅ | 2/3 | 2/3 | 1/3 | ✅ | 2/3 (+1fp) | 1/3 |
| **`H-03`** | `B2` 4L (115c): `pin1(U4)`, `cpl(LED2)` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 0/2 |
| **`H-04`** | `D1` 4L (156c, 95 BOT): `pin1(U5@BOT)`, `silk(R33)` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 1/2 | 0/2 |
| **`H-05`** | `C1` 4L (93c, 200W, 258 vias): `cpl(Q6)`, `paste(U12)` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 0/2 |
| **`H-06`** | `A1` rev A→B: `pin1(U4)`, `silk(C10)` *(U3 fixed)* | ✅ | ✅ | 2/2 (+1fp) | 2/2 (+1fp) | ✅ | ✅ | ✅ | 2/2 (+1fp) | 1/2 | 0/2 |
| **`H-07`** | `B1` rev A→B: `cpl(Q2@BOT 270→0°)` *(U1,R3 fixed)* | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 0/1 |
| **`H-08`** | `D1` 4L (156c, clean control): `PASS []` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| **Total** | **8 Boards, 14 GT Defects** | **8/8** | **8/8** | **7/8** | **7/8** | **7/8** | **7/8** | **7/8** | **6/8** | **4/8** | **1/8** |

- **Hardest multi-defect board**: `H-02` (`B1` 4-layer, 3 distinct defects across TOP paste + BOT QFN-20 Pin-1 + TOP R0402 silk attribution) — only **5/10 models** achieved 3/3 exact. Notably, `gpt-6.1-terra` and `gpt-6-luna` both exhibited *early-stopping bias* after spotting the deterministic `U1` paste error.
- **Speed–Accuracy Pareto Frontier**:
  1. **`gpt-6.1-terra`**: **98.4s/board**, **2.1 `view` calls**, **87.5% Exact / 92.3% F1** (ultra-fast triage tier)
  2. **`gpt-6.2-astra`**: **163.2s/board**, **9.2 `view` calls**, **100.0% Exact / 100.0% F1** (dominates all other 8 models on both accuracy and latency!)

---

## 5. Automated `G1` Trajectory Compliance Audit

Every `G1` run (`16/16` independent threads: 8 `gpt-6.2-sol` + 8 `gemini-4-neon`) was programmatically audited across its full tool-call log and external `g1_proxy_log.jsonl`:

| Audit Check | Scope | Result |
| :--- | :--- | :---: |
| `G1` threads audited | 16/16 (`v2-g1-sol-01..08`, `v2-g1-neon-01..08`) | **PASS (16/16)** |
| Shell commands scanned for raw file / vault / `view` / `import eprj3_lens` access | 214 commands + 2 agent scratch scripts | **0 violations** |
| Read-only proxy `lens_g1.py` log (`g1_proxy_log.jsonl`) | 163 calls (`summary`: 21, `check`: 66, `slice`: 76) | **0 non-whitelisted calls** |
| Path-scrubbing verification (`epcb_path`) | All `G1` tasks | Vault paths masked as `<vault>/HCASE-XX` |

---

## 6. Diagnostic Insights for Future `v2.1`

Ground truth remained 100% frozen across all 96 runs. Three refinements are logged for a future `v2.1` suite:

1. **`H-06` (`A1 rev_b`) `C11` label placement**: Three `Sol`/`Neon` models (`gpt-6.2-sol`, `gemini-4-neon`, `gpt-6.1-sol`) flagged `C11` alongside `[U4, C10]` because moving `C11`'s label upward to `y=10.35 mm` brought it closer to `D2`/`D3` (`1.12 mm`) than `C11` (`1.73 mm`), whereas `gpt-6.2-astra`, `gemini-4-carbon`, `gpt-6-astra`, `gemini-4-hydrogen`, and `gpt-6.1-terra` judged `C10` as the sole unambiguous attribution error. In `v2.1`, relocate `C11`'s label cleanly beside `C11`.
2. **Eliminate `geometry.silk_on_pad` side-channel on `H-06` `U4`**: Ensure `>= 0.25 mm` pad clearance and zero bbox overhang on injected Pin-1 dots so `G1` has zero geometric leakage.
3. **Purely visual silkscreen attribution in `v2.1`**: Inject Gerber-only `GTO`/`GBO` text shifts (without `.epcb2` `ATTR` xy drift) so `G1` cannot use coordinate-distance scripts on `slice` JSON.

---

## 7. Reproducing Deterministic Grading

```bash
# Example: grade #1 gpt-6.2-astra (G2) or #2 gemini-4-carbon (G2)
python -m benchmarks.grade --ground-truth benchmarks/answer_key/v2_hard_ground_truth.json \
  --submissions benchmarks/results_v2/openai/gpt-6.2-astra/G2 --group G2 \
  --blind-map benchmarks/results_v2/blind_maps/blind_map_G2.json

python -m benchmarks.grade --ground-truth benchmarks/answer_key/v2_hard_ground_truth.json \
  --submissions benchmarks/results_v2/google/gemini-4-carbon/G2 --group G2 \
  --blind-map benchmarks/results_v2/blind_maps/blind_map_G2.json

# Grade G1 baselines (using blind_map_G1.json)
python -m benchmarks.grade --ground-truth benchmarks/answer_key/v2_hard_ground_truth.json \
  --submissions benchmarks/results_v2/openai/gpt-6.2-sol/G1 --group G1 \
  --blind-map benchmarks/results_v2/blind_maps/blind_map_G1.json
```
