# `eprj3-lens-bench v2-Hard` Pilot Report (Zero-Hint Full-Board Blind Sign-Off)

> **Full 10-Model Leaderboard Available**: This pilot report (`gpt-6.2-sol` + `gemini-4-neon`, `G1` vs `G2`) has been expanded on the exact same frozen boards, ground truth, and `blind_map_G2.json` to **10 models (`80` G2 + `16` G1 = `96` independent runs)** in **[`benchmarks/REPORT_V2.md`](REPORT_V2.md)** (with chart [`docs/images/benchmark_v2_hard.png`](../docs/images/benchmark_v2_hard.png)).

**Date**: 2026-12-07  
**Suite Version**: `v2.0-Hard` (`benchmarks/tasks/v2_hard_tasks.json`, `benchmarks/answer_key/v2_hard_ground_truth.json`)  
**Results Directory**: `benchmarks/results_v2/` (preserves `v1` results in `benchmarks/results/` untouched)

---

## 1. Executive Summary: `v1` vs `v2-Hard`

`v1` (`benchmarks/results/`, `benchmarks/REPORT.md`) validated multi-model compatibility and established the baseline `G0 → G2` gain, but its task prompts named target components / bboxes and had a relatively small single-defect scope where strong flagships saturated quickly.

**`eprj3-lens-bench v2-Hard`** replaces hinted checks with **zero-hint, full-board pre-tapeout final sign-off audits** across 5 real open-source EasyEDA Pro (OSHWHub) 2-layer and 4-layer boards (65–156 components, up to 95 bottom-side parts, 200W power stage with 258 baseline thermal/VIPPO vias):

- **Byte-for-byte identical unified work order** across all 8 tasks (`H-01..H-08`): zero component hints, zero bounding-box hints, zero defect-count hints, zero defect-type hints, and zero clean-vs-faulty hints.
- **Authentic fab-pack integrity**: every `.epcb2` mutation passes delta-zero `lceda-pro format validate` (7/7 PASS) and triggers an authentic headless EasyEDA Pro Gerber re-export (`Gerber.zip`), visually verified across all 8 HD audit plates.
- **Strict anti-cheat & `G1` physical isolation**:
  - 1 task = 1 independent isolated agent session (`delegate_task`), blind randomized IDs (`HCASE-01..HCASE-08`) with separate external blind maps for `G1` and `G2`.
  - In `G1` (structured tools without `view`), raw board files (`.epcb2`, `.esch2`, `Gerber.zip`, `CPL.csv`, `BOM.csv`) are **physically removed** from the agent's sandbox into an external vault and exposed exclusively via a path-scrubbed read-only proxy (`lens_g1.py`) whitelisting only `summary`, `check`, and `slice`.

### Headline Finding

Without visual inspection (`G1`), both frontier flagships fail to sign off real boards accurately (**12.5%–25.0% Exact-Board Match**, **42.9%–50.0% Defect Recall**), completely missing **`0/3` (`0.0%`)** CPL polarity rotations and **`0/5`–`1/5`** silkscreen Pin-1 mismatches.

With `eprj3-lens view` (`G2`), **both `gpt-6.2-sol` and `gemini-4-neon` jump to `100.0%` Defect Recall (`14/14`), `96.6%` Defect F1, `87.5%` Exact-Board Match (`7/8`), and `0.0%` Clean-Board FPR (`H-08`)**, yielding a massive, non-saturated **+50.0 to +57.1 pp Recall gain**, **+29.9 to +42.0 pp F1 gain**, and **+62.5 to +75.0 pp Exact-Board Match gain**.

---

## 2. Pilot Leaderboard (`G1` vs `G2`, High Reasoning/Thought Effort)

All metrics computed deterministically by `benchmarks/grade.py` against `benchmarks/answer_key/v2_hard_ground_truth.json` (8 tasks, 14 positive GT defects, 1 clean-board control `H-08`):

| Model (Provider / Effort) | Group | Tasks | Defect Recall | Defect Precision | Defect F1 | Exact-Board Match | Clean-Board FPR (`H-08`) | Avg Time (s) | Avg `view` Calls |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`openai / gpt-6.2-sol`** (`codex`, `high`) | `G1` | 8/8 | 42.9% (6/14) | 75.0% (6/8) | 54.5% | 12.5% (1/8) | 0.0% (0/1) | 135.8s | 0.0 |
| **`openai / gpt-6.2-sol`** (`codex`, `high`) | **`G2`** | **8/8** | **100.0% (14/14)** | **93.3% (14/15)** | **96.6%** | **87.5% (7/8)** | **0.0% (0/1)** | **181.2s** | **17.6** |
| **`google / gemini-4-neon`** (`antigravity`, `high`) | `G1` | 8/8 | 50.0% (7/14) | 100.0% (7/7) | 66.7% | 25.0% (2/8) | 0.0% (0/1) | 461.4s | 0.0 |
| **`google / gemini-4-neon`** (`antigravity`, `high`) | **`G2`** | **8/8** | **100.0% (14/14)** | **93.3% (14/15)** | **96.6%** | **87.5% (7/8)** | **0.0% (0/1)** | **540.8s** | **18.6** |
| `anthropic / claude-opus-5-5` (`antigravity`, `high`) | `G1`/`G2` | 0/16 | — | — | — | — | — | — | — |

> **Transparent Note on `anthropic / claude-opus-5-5`**: All 4 Wave-1 probes (`G1 HCASE-01..04`) on `antigravity` failed immediately with provider error `Third-party quota reached. Please switch to Gemini models or upgrade your subscription to increase your limits. Resets in 2h39m46s.` Per strict evaluation protocol, provider fallback to `claudeAgent` was **prohibited**; Opus 5.5 can be added once `antigravity` third-party quota resets without changing the benchmark or any existing results.

### Vision Net Gain (`G2 - G1`)

| Model | Δ Defect Recall | Δ Defect Precision | Δ Defect F1 | Δ Exact-Board Match | Δ Latency (`G2 - G1`) | `view` Cost / Board |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`gpt-6.2-sol`** | **+57.1 pp** | +18.3 pp | **+42.0 pp** | **+75.0 pp** (`1/8 → 7/8`) | +45.4s (+33.4%) | 17.6 calls (11–26) |
| **`gemini-4-neon`** | **+50.0 pp** | -6.7 pp *(1 shared FP)* | **+29.9 pp** | **+62.5 pp** (`2/8 → 7/8`) | +79.4s (+17.2%) | 18.6 calls (16–25) |

---

## 3. Defect-Class Breakdown: Where Vision Is Structurally Indispensable

| Defect Class | GT Count | `gpt-6.2-sol G1` | `gpt-6.2-sol G2` | `gemini-4-neon G1` | `gemini-4-neon G2` | Why `G2` Wins |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **`visual.polarity_cpl_mismatch`** | 3 (`LED2`, `Q6`, `Q2`) | **0/3 (0.0%)** | **3/3 (100.0%)** | **0/3 (0.0%)** | **3/3 (100.0%)** | Pure CPL-vs-footprint orientation mismatch (`0.0°` bug-fixed `--annotate cpl_arrow` + `pin_labels` makes 180°/90° flips visually unmistakable) |
| **`visual.silk_pin1_mismatch`** | 5 (`U3`, `U2`, `U4`, `U5`, `U4@rev_b`) | **0/5 (0.0%)** *(1 FP)* | **5/5 (100.0%)** | **1/5 (20.0%)**\* | **5/5 (100.0%)** | Silkscreen Pin-1 dots/notches are unlabeled graphics; only `view` overlays silkscreen ink against copper `pin_labels` on TOP and mirrored BOT |
| **`gerber.paste_coverage`** | 2 (`U1`, `U12`) | 2/2 (100.0%) | 2/2 (100.0%) | 2/2 (100.0%) | 2/2 (100.0%) | Deterministically caught by `check` (`gerber.paste_coverage`), visually confirmed via `paste_diff` in `G2` |
| **`visual.silk_attribution_ambiguity`** | 4 (`C12`, `R1`, `R33`, `C10`) | 4/4 (100.0%) *(1 FP)* | 4/4 (100.0%) *(1 FP)* | 4/4 (100.0%) | 4/4 (100.0%) *(1 FP)* | `slice` exposes `.epcb2` text `ATTR` anchor coords vs component bboxes, allowing `G1` geometric heuristics (see §6 v2.1 tightening) |

\*On `H-06`, `gemini-4-neon G1` deduced `U4`'s Pin-1 mismatch without `view` by noticing a `geometry.silk_on_pad` warning + a +0.157 mm silkscreen bbox overhang on the top edge of `U4` (see §6).

---

## 4. Per-Board Matrix (`H-01` – `H-08`)

| Real Task | Base Board (Spec) | Ground Truth Defects | `gpt-6.2-sol G1` | `gpt-6.2-sol G2` | `gemini-4-neon G1` | `gemini-4-neon G2` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`H-01`** | `A1` (2L, 65 comps) | `silk_pin1(U3)`, `silk_attr(C12)` | ❌ 1/2 (`C12` only; 125s) | ✅ **2/2 Exact** (164s, 12v) | ❌ 1/2 (`C12` only; 594s) | ✅ **2/2 Exact** (578s, 17v) |
| **`H-02`** | `B1` (4L, 89 comps) | `silk_pin1(U2)`, `silk_attr(R1)`, `paste(U1)` | ❌ 2/3 (missed `U2`; 208s) | ✅ **3/3 Exact** (210s, 19v) | ❌ 2/3 (missed `U2`; 665s) | ✅ **3/3 Exact** (354s, 16v) |
| **`H-03`** | `B2` (4L, 115 comps) | `silk_pin1(U4)`, `cpl(LED2)` | ❌ 0/2 + 1 FP (`LED3`; 155s) | ✅ **2/2 Exact** (149s, 20v) | ❌ 0/2 (false `PASS`; 412s) | ✅ **2/2 Exact** (584s, 18v) |
| **`H-04`** | `D1` (4L, 156 comps, 95 BOT) | `silk_pin1(U5@BOT)`, `silk_attr(R33)` | ❌ 1/2 (missed `U5`; 107s) | ✅ **2/2 Exact** (236s, 26v) | ❌ 1/2 (missed `U5`; 416s) | ✅ **2/2 Exact** (762s, 25v) |
| **`H-05`** | `C1` (4L, 93 comps, 200W, 258 vias) | `cpl(Q6)`, `paste(U12)` | ❌ 1/2 (missed `Q6`; 98s) | ✅ **2/2 Exact** (161s, 18v) | ❌ 1/2 (missed `Q6`; 271s) | ✅ **2/2 Exact** (589s, 17v) |
| **`H-06`** | `A1` (`rev_a → rev_b`) | `silk_pin1(U4)`, `silk_attr(C10)` *(rev_a `U3` fixed)* | ❌ 1/2 + 1 FP (`C10, C11`; 127s) | ⚠️ 2/2 + 1 FP (`U4, C10, C11`; 172s, 11v) | ✅ **2/2 Exact**\* (`U4, C10`; 445s) | ⚠️ 2/2 + 1 FP (`U4, C10, C11`; 472s, 16v) |
| **`H-07`** | `B1` (`rev_a → rev_b`) | `cpl(Q2@BOT 270°→0.0°)` *(rev_a `U1, R3` fixed)* | ❌ 0/1 (false `PASS`; 143s) | ✅ **1/1 Exact** (135s, 17v) | ❌ 0/1 (false `PASS`; 449s) | ✅ **1/1 Exact** (446s, 18v) |
| **`H-08`** | `D1` (4L, 156 comps, unmodified) | `PASS` (`[]`) | ✅ **Exact PASS** (124s) | ✅ **Exact PASS** (223s, 18v) | ✅ **Exact PASS** (441s) | ✅ **Exact PASS** (541s, 22v) |

### Efficiency Highlights

- **`gpt-6.2-sol` is ~3× faster than `gemini-4-neon` at identical `G2` accuracy** (`181.2s` vs `540.8s` mean per board, `17.6` vs `18.6` `view` calls/board). Adding visual inspection (`G1 → G2`) only adds **+45.4s** (+33%) for `gpt-6.2-sol` and **+79.4s** (+17%) for `gemini-4-neon`, while driving Recall to 100% and Exact-Board Match to 87.5%.
- **Clean-board discipline (`H-08`)**: Even under a 156-component 4-layer board with baseline `jlc-4l-std` warnings and 95 bottom-side components, both `G2` agents rendered 18–22 views, audited every IC/polarity/paste layer, and issued a **0-FP `PASS`**.
- **Revision regression & `0.0°` CPL fix verified end-to-end (`H-07`)**: Both `G2` agents accurately confirmed that Rev A's `U1` paste and `R3` silk issues were fixed in Rev B, while using `--annotate cpl_arrow` (fixed in commit `17d48b7` for `Rotation == 0.0°`) to catch bottom-side `Q2`'s `270° → 0.0°` regression with zero hints.

---

## 5. Automated `G1` Trajectory Compliance Audit

Every single `G1` run (`16/16` independent threads: 8 `gpt-6.2-sol` + 8 `gemini-4-neon`) was programmatically audited across its full tool-call activity log and the external `g1_proxy_log.jsonl`:

| Audit Check | Scope | Result |
| :--- | :--- | :---: |
| `G1` threads audited | 16/16 (`v2-g1-sol-01..08`, `v2-g1-neon-01..08`) | **PASS (16/16)** |
| Shell commands scanned for raw file / vault / `view` / `import eprj3_lens` access | 214 commands + 2 agent scratch scripts | **0 violations** |
| Read-only proxy `lens_g1.py` invocation log (`g1_proxy_log.jsonl`) | 163 total calls (`summary`: 21, `check`: 66, `slice`: 76) | **0 non-whitelisted calls** |
| Path-scrubbing verification (`epcb_path` in `summary` output) | All `G1` tasks | Vault paths masked as `<vault>/HCASE-XX` |

---

## 6. Post-Pilot Diagnostic Insights & Recommendations for `v2.1`

Locking ground truth before evaluation yielded three concrete benchmark engineering insights for a future `v2.1` release:

1. **`H-06` (`A1 rev_b`) `C11` designator clearance**: Both `gpt-6.2-sol G2`, `gemini-4-neon G2`, and `gpt-6.2-sol G1` flagged `C11` alongside `[U4, C10]`. Checking the Rev B layout shows that shifting `C11`'s designator upward to `y=10.35 mm` to clear `C10`'s injected drift accidentally moved `C11` closer to adjacent diodes `D2`/`D3` (`1.12 mm`) than to `C11` itself (`1.73 mm`). Ground truth was kept strictly locked for this pilot (hence both `G2` runs scored `87.5%` Exact-Board Match); in `v2.1`, `C11`'s label should be placed cleanly on the left/right of `C11` (or hidden) so `C10` is the sole unambiguous silkscreen attribution defect.
2. **Eliminate `geometry.silk_on_pad` side-channel on Pin-1 dots (`H-06` `U4`)**: `gemini-4-neon G1` caught `U4`'s flipped Pin-1 dot without `view` because the relocated dot slightly grazed `U4.5`'s pad edge (+0.157 mm bbox overhang), tripping `geometry.silk_on_pad`. In `v2.1`, enforce `>= 0.25 mm` pad clearance and zero bbox overhang on all injected Pin-1 markers so `G1` gets zero geometric leakage.
3. **Make `visual.silk_attribution_ambiguity` truly vision-gated (`G1` vs `G2`)**: Because `slice` emits `.epcb2` text `ATTR` anchor coordinates, both `G1` agents wrote pure coordinate-distance scripts to catch all 4/4 `silk_attribution_ambiguity` cases. In `v2.1`, injecting Gerber-only `GTO`/`GBO` silkscreen text shifts (or omitting raw `ATTR` xy coords from `G1` summary/slice) will cleanly separate visual silkscreen reading from coordinate heuristics.
4. **Per-model drop-only sandbox output**: Future sandbox runners should omit a shared `submission.json` inside the task folder and only write model-unique drop paths (`<vendor>__<model>__<group>__<blind_id>.json`) to eliminate any theoretical cross-model file overlap (verified via full trajectory audit that no agent read a prior `submission.json` in this pilot).

---

## 7. Reproducing Deterministic Grading

```bash
# Grade gpt-6.2-sol G1 & G2
python -m benchmarks.grade --ground-truth benchmarks/answer_key/v2_hard_ground_truth.json --submissions benchmarks/results_v2/openai/gpt-6.2-sol/G1 --group G1 --blind-map benchmarks/results_v2/blind_maps/blind_map_G1.json
python -m benchmarks.grade --ground-truth benchmarks/answer_key/v2_hard_ground_truth.json --submissions benchmarks/results_v2/openai/gpt-6.2-sol/G2 --group G2 --blind-map benchmarks/results_v2/blind_maps/blind_map_G2.json

# Grade gemini-4-neon G1 & G2
python -m benchmarks.grade --ground-truth benchmarks/answer_key/v2_hard_ground_truth.json --submissions benchmarks/results_v2/google/gemini-4-neon/G1 --group G1 --blind-map benchmarks/results_v2/blind_maps/blind_map_G1.json
python -m benchmarks.grade --ground-truth benchmarks/answer_key/v2_hard_ground_truth.json --submissions benchmarks/results_v2/google/gemini-4-neon/G2 --group G2 --blind-map benchmarks/results_v2/blind_maps/blind_map_G2.json
```
