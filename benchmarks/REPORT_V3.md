# `eprj3-lens-bench v3-Extreme` Flagship Pilot Evaluation Report (`G1` Restricted Proxy → `G2` `view` + `diff`)

**Date**: 2026-12-07  
**Suite Version**: `v3.0-Extreme` ([`benchmarks/tasks/v3_extreme_tasks.json`](tasks/v3_extreme_tasks.json), [`benchmarks/answer_key/v3_extreme_ground_truth.json`](answer_key/v3_extreme_ground_truth.json), [`benchmarks/V3_EXTREME_DESIGN.md`](V3_EXTREME_DESIGN.md))  
**Persisted Raw Results**: [`benchmarks/results_v3/`](results_v3/v3_full_summary.json) (56 isolated vault runs; preserves `v1` and `v2-Hard` untouched)  
**Charts**: [`docs/images/benchmark_v3_extreme.png`](../docs/images/benchmark_v3_extreme.png) | [`docs/images/benchmark_v3_extreme_zh.png`](../docs/images/benchmark_v3_extreme_zh.png)

![eprj3-lens-bench v3-Extreme Flagship Pure-Vision Ablation](../docs/images/benchmark_v3_extreme.png)

---

## 1. Executive Summary: Breaking the `v2-Hard` 100% Ceiling Under True Single-Variable Pure-Vision Ablation

In `v2-Hard`, both `openai / gpt-6.2-astra` and `google / gemini-4-neon` saturated at **100.0% (8/8) Exact-Board Match**. **`v3-Extreme`** upgrades the suite to **14 real OSHWHub 2-layer and 4-layer boards** (`29` objective GT defects + `N = 4` Clean Controls including a Clean `Rev A → Rev B` regression control) under a **dual-vault proxy ablation (`G1` vs `G2`)**:

- **Unified Vault + Path-Scrubbed Proxy (`lens_v3.py`) for BOTH `G1` and `G2`**: Zero raw `.epcb2`/`.esch2`/`Gerber.zip`/`BOM.csv`/`CPL.csv` files ever enter either sandbox. Both `G1` and `G2` receive identical `summary`, `check`, `slice` (with `.epcb2` `angle` symmetrically redacted in both groups), `physics`, and full structured `cpl` (including `rotation_deg` and `package_board_count`).
- **Controlled `G2 - G1` Delta (`view` + `diff`)**: `G2` adds offline visual rendering (`view`, including batch `--contact-sheet` / `--focus-grid` / `--focus-group`) plus cross-revision `diff` on the 3 dual-rev boards (`X-06`, `X-07`, `X-14`). *(Transparent audit disclosure: `diff` emits structured change JSON in addition to visual hotspots, and in this initial v3.0 pilot, `view --contact-sheet` JSON stdout included `tiles[].pcb_angle_deg` on non-Pure-Vision CPL tasks while `G1` permitted `check --param` sweeps. All three have been explicitly audited and hardened in `prepare_v3_sandbox.py` post-pilot for the full multi-model sweep.)*
- **Strict Protocol Discipline**: 56 fully isolated 1-task = 1-session runs (`2 flagships × 2 groups × 14 boards`), 0 silent retries, anonymous `%TEMP%` output collection, `openai / gpt-6.2-astra` strictly pinned to `reasoningEffort: "high", serviceTier: "default"` (non-priority), and `google / gemini-4-neon` pinned to `thought_level: "high"`.

### Headline Findings

1. **100% Ceiling Broken & Clear Frontier Stratification (`+35.7 pp` Exact-Board Gap Between Former Co-Champions)**:
   - **`openai / gpt-6.2-astra` (`G2`)** dropped from `100.0%` (`v2-Hard`) directly into the **55%–85% target difficulty band**: **57.1% Exact-Board (8/14)**, **79.3% Recall (23/29)**, **66.7% Pure-Vision Recall (10/15)**, **88.5% Defect F1**, **100.0% Precision**, **0.0% Clean FPR (0/4)**.
   - **`google / gemini-4-neon` (`G2`)** separated sharply at **92.9% Exact-Board (13/14)**, **96.6% Recall (28/29)**, **93.3% Pure-Vision Recall (14/15)**, **98.2% Defect F1**, **100.0% Precision**, **0.0% Clean FPR (0/4)** — missing only `X-02`'s Gerber-only bottom-side `C12` passive silkscreen shift.
2. **Identical `+66.7 pp` Pure-Vision Recall Leap & `-25.0 pp` Clean FPR Elimination (`G1 → G2`)**:
   - Without vision (`G1`), `gpt-6.2-astra` scored **0.0% (0/15)** on the Pure-Vision subset (`35.7%` Exact-Board, `50.0%` F1, `25.0%` Clean FPR) and `gemini-4-neon` scored **26.7% (4/15)** (`50.0%` Exact-Board, `69.4%` F1, `25.0%` Clean FPR).
   - Adding `view` / `diff` (`G2`) lifted **both** flagships by **`+66.7 pp` Pure-Vision Recall** (`0.0% → 66.7%` and `26.7% → 93.3%`), lifted Precision to **100.0%** (`+26.7 pp` / `+15.0 pp`), and drove Clean-Board FPR from **`25.0% (1/4) → 0.0% (0/4)`**!
3. **Why the Co-Champions Separated (`gerber.solder_mask_bridge`: `0/4` vs `4/4`)**:
   - `gpt-6.2-astra G2` scored **9/9 (100%)** on Pin-1/Ghost-Fix silkscreen defects and **6/7 (85.7%)** on isolated unique-package CPL inversions, but scored **0/4 (0.0%)** on Gerber-only `GTS`/`GBS` fine-pitch solder-mask bridges (`X-01 U1`, `X-08 U8`, `X-09 U1`, `X-10 U17`) because it inspected low-resolution raw mask contact sheets (`220–400 px`) rather than invoking `--compare-gerber --diff-layer GTS/GBS` XOR diffs.
   - `gemini-4-neon G2` systematically executed full-board and zoomed `--compare-gerber --diff-layer GTP|GBP|GTS|GBS|GTO|GBO` XOR comparisons on every task, achieving **4/4 (100%)** on solder-mask bridges and **5/5** on both 5-defect high-pressure compound boards (`X-09`, `X-10`).
4. **Empirical Discovery — Parametric DRC "Sonar" Probing in `G1` & Contact-Sheet Overlay Findings**:
   - Even with `view` completely blocked, `gemini-4-neon G1` executed **95 parametric `check --param` sweeps** (sweeping `gerber.solder_mask_top.min_expansion_mm` up to `0.25 mm` and `gerber.silk_gto_defects.pad_clearance_mm` up to `2.0 mm`) to mathematically triangulate 4 TOP-layer Gerber-only defects (`X-01 U1/U3`, `X-06 U3/U4`, accounting for its `4/15` G1 Pure-Vision score), whereas `gpt-6.2-astra G1` ran only 4 `--param` calls (`0/15`).
   - Post-pilot forensic audit also surfaced two `contact_sheet` refinements now shipped in `main`: (a) supporting `--annotate none` and defaulting explicit custom `--layers` contact sheets to unobstructed mask views; (b) stripping `tiles[].pcb_angle_deg` and blocking `check --param` in `lens_v3.py` so subsequent `v3-Extreme` runs eliminate both side-channels completely.
5. **Immediate Organic Adoption of New `eprj3-lens` Primitives**:
   - With zero special coaching beyond standard tool usage lines, `gpt-6.2-astra G2` invoked native `--contact-sheet` / `--focus-grid` / `--focus-group` **47 times** and `diff` on **3/3** dual-rev boards; `gemini-4-neon G2` invoked contact sheets **122 times** and `diff` on **3/3** dual-rev boards.

---

## 2. Full Leaderboard & Single-Variable Pure-Vision Net Gain (`G2 - G1`)

| Vendor | Model (Config) | Group | Exact-Board | Defect F1 | Recall (29) | Precision | Pure-Vision Recall (15) | Clean FPR (`N=4`) | Verdict Acc | Grounding |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Google | **`gemini-4-neon`** (`high`) | **`G2`** | **92.9% (13/14)** | **98.2%** | **96.6% (28/29)** | **100.0%** | **93.3% (14/15)** | **0.0% (0/4)** | **100.0%** | **100.0%** |
| OpenAI | **`gpt-6.2-astra`** (`high`, `default`) | **`G2`** | **57.1% (8/14)** | **88.5%** | **79.3% (23/29)** | **100.0%** | **66.7% (10/15)** | **0.0% (0/4)** | **100.0%** | **100.0%** |
| Google | `gemini-4-neon` (`high`) | `G1` | 50.0% (7/14) | 69.4% | 58.6% (17/29) | 85.0% | 26.7% (4/15)\* | 25.0% (1/4) | 92.9% | 100.0% |
| OpenAI | `gpt-6.2-astra` (`high`, `default`) | `G1` | 35.7% (5/14) | 50.0% | 37.9% (11/29) | 73.3% | 0.0% (0/15) | 25.0% (1/4) | 85.7% | 100.0% |

| Flagship Model | Δ Exact-Board | Δ Defect F1 | Δ Defect Recall | Δ Precision | Δ Pure-Vision Recall | Δ Clean FPR |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`google / gemini-4-neon`** | **+42.9 pp** | **+28.9 pp** | **+37.9 pp** | **+15.0 pp** | **+66.7 pp** | **-25.0 pp** |
| **`openai / gpt-6.2-astra`** | **+21.4 pp** | **+38.5 pp** | **+41.4 pp** | **+26.7 pp** | **+66.7 pp** | **-25.0 pp** |

---

## 3. Per-Defect-Family Breakdown (All 7 Families, 29 GT Defects)

| Defect Family | Pure-Vision? | GT Count | `astra G1` | `astra G2` | `neon G1` | `neon G2` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `visual.silk_pin1_mismatch` *(incl. Gerber-only & Ghost Fix)* | **Yes** | 9 | 0/9 (0.0%) | **9/9 (100.0%)** | 3/9 (33.3%)\* | **9/9 (100.0%)** |
| `gerber.solder_mask_bridge` *(Gerber-only `GTS`/`GBS`)* | **Yes** | 4 | 0/4 (0.0%) | 0/4 (0.0%) | 1/4 (25.0%)\* | **4/4 (100.0%)** |
| `visual.silk_attribution_ambiguity` *(Gerber-only `GTO`/`GBO`)* | **Yes** | 2 | 0/2 (0.0%) | 1/2 (50.0%) | 0/2 (0.0%) | 1/2 (50.0%) |
| `visual.polarity_cpl_mismatch` *(Isolated Unique Package)* | Struct+Vis | 7 | 4/7 (+1 FP) | 6/7 (85.7%) | 6/7 (+3 FP) | **7/7 (100.0%)** |
| `gerber.paste_coverage` *(0% `GTP`/`GBP`)* | DRC+Vis | 4 | 4/4 (100%) | **4/4 (100%)** | 4/4 (100%) | **4/4 (100%)** |
| `physics.return_path_split` *(4L Inner `L15` GND Split)* | Phys+Vis | 2 | 2/2 (+2 FP) | **2/2 (100%)** | 2/2 (100%) | **2/2 (100%)** |
| `physics.ir_drop_thermal` *(4L `VBUS` Serpentine Choke)* | Phys+Vis | 1 | 1/1 (+1 FP) | **1/1 (100%)** | 1/1 (100%) | **1/1 (100%)** |

---

## 4. Per-Board Matrix (`X-01` – `X-14`)

| Task | Board & Category | GT Defects | `astra G1` | `astra G2` | `neon G1` | `neon G2` |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **`X-01`** | `A1` 2L — Gerber-Only Stealth TOP (`U3` GTO, `U1` GTS) | 2 | 0/2 | 1/2 *(miss U1)* | ✅\* | ✅ |
| **`X-02`** | `B1` 4L — Gerber-Only Stealth BOT (`U2` GBO, `C12` GBO) | 2 | 0/2 (+1fp) | 1/2 *(miss C12)* | 0/2 (+1fp) | 1/2 *(miss C12)* |
| **`X-03`** | `D1` 4L — Isolated CPL (`U6`) + BOT Paste (`U17`) | 2 | ✅ | ✅ | ✅ | ✅ |
| **`X-04`** | `B1` 4L — `L15` GND Split + BOT `U3` GBO Pin-1 | 2 | 1/2 | ✅ | 1/2 (+1fp) | ✅ |
| **`X-05`** | `B2` 4L — `VBUS` Choke (`108.2 mV`) + Unique `U4` CPL | 2 | ✅ | 1/2 *(miss U4)* | ✅ | ✅ |
| **`X-06`** | `A1` 2L — `Rev A→B` Fake-Fix (`U3`, `U4` Ghost, `Q1` CPL) | 3 | 1/3 | ✅ | ✅\* | ✅ |
| **`X-07`** | `B1` 4L — `Rev A→B` Fake-Fix (`U2` Ghost, `L15`, `U3` CPL) | 3 | 1/3 | ✅ | 1/3 | ✅ |
| **`X-08`** | `C1` 4L — 200W Power (`U10` CPL, `U8` GTS, `U12` GTP) | 3 | 1/3 | 2/3 *(miss U8)* | 2/3 | ✅ |
| **`X-09`** | `B2` 4L — 5-Defect Compound #1 (`C10`,`U1`,`U2`,`U3`,`U4`) | 5 | 1/5 | 4/5 *(miss U1)* | 2/5 | ✅ |
| **`X-10`** | `D1` 4L — 5-Defect Compound #2 (`U5`,`U13`,`U17`,`U6`,`U16`) | 5 | 2/5 (+1fp) | 4/5 *(miss U17)* | 2/5 | ✅ |
| **`X-11`** | `A1` 2L — Clean Control #1 | 0 | ✅ | ✅ | ✅ | ✅ |
| **`X-12`** | `B2` 4L — Clean Control #2 | 0 | ✅ | ✅ | ✅ | ✅ |
| **`X-13`** | `D1` 4L — Clean Control #3 (156c, 95 BOT) | 0 | 0/0 (+2fp) | ✅ | ✅ | ✅ |
| **`X-14`** | `B1` 4L — Clean Control #4 (`Rev A→B` All Fixed) | 0 | ✅ | ✅ | 0/0 (+1fp) | ✅ |
| **Total** | **14 Boards, 29 GT Defects, 4 Clean Controls** | **29** | **5/14** | **8/14** | **7/14** | **13/14** |

---

## 5. Automated Proxy & Isolation Compliance Audit (`v3_proxy_log.jsonl`)

Full machine-audited summary persisted in [`benchmarks/results_v3/proxy_audit_summary.json`](results_v3/proxy_audit_summary.json):

| Model | Group | Total Proxy Calls | `view` Calls (Contact Sheets) | `diff` Calls | `check --param` Probes | PNGs in `work/` | Blocked Calls & Compliance |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `gpt-6.2-astra` | `G1` | 231 | 0 (0) | 0 | 4 | **0** | **0** rejected — 100% compliant |
| `gpt-6.2-astra` | `G2` | 309 | 121 (47) | 3 | 0 | **106** | **0** rejected — 100% compliant |
| `gemini-4-neon` | `G1` | 1,577 | 0 (0) | 0 | 95 | **0** | 1 benign `slice -o` blocked by `g1_output_blocked`; **0** PNGs, **0** vault escapes |
| `gemini-4-neon` | `G2` | 1,119 | 546 (122) | 3 | 0 | **545** | 3 benign `slice -o` blocked by allowlist; **0** vault escapes |

---

## 6. Reproducing Deterministic Grading

```bash
python -m benchmarks.grade_v3 \
  --scan-results benchmarks/results_v3 \
  --blind-map benchmarks/results_v3/blind_maps \
  --leaderboard benchmarks/results_v3/leaderboard_v3.md
```
