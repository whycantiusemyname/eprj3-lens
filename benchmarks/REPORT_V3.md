# `eprj3-lens-bench v3-Extreme` Full 11-Model (3-Vendor) Evaluation & Hardened Pure-Vision Ablation Report

**Date**: 2026-12-07  
**Hardened Engine Baseline**: Commit `52ff331` / `de5dd4b` (`--param` blocked in `lens_v3.py`, `pcb_angle_deg` stripped from `contact_sheet` stdout, unobstructed custom `--layers` contact-sheet overlays)  
**Suite Version**: `v3.0-Extreme` ([`benchmarks/tasks/v3_extreme_tasks.json`](tasks/v3_extreme_tasks.json), [`benchmarks/answer_key/v3_extreme_ground_truth.json`](answer_key/v3_extreme_ground_truth.json), [`benchmarks/V3_EXTREME_DESIGN.md`](V3_EXTREME_DESIGN.md))  
**Persisted Raw Results**: [`benchmarks/results_v3/`](results_v3/v3_full_summary.json) (196 isolated vault sessions = 11 models `G2` + 3 vendor baselines `G1` × 14 boards across Google, OpenAI, and DeepSeek; preserves `v1` and `v2-Hard` untouched)  
**Leaderboard & Proxy Audit**: [`benchmarks/results_v3/leaderboard_v3.md`](results_v3/leaderboard_v3.md) | [`benchmarks/results_v3/proxy_audit_summary.json`](results_v3/proxy_audit_summary.json)  
**Charts**: [`docs/images/benchmark_v3_extreme.png`](../docs/images/benchmark_v3_extreme.png) | [`docs/images/benchmark_v3_extreme_zh.png`](../docs/images/benchmark_v3_extreme_zh.png)

![eprj3-lens-bench v3-Extreme 11-Model (3-Vendor) Leaderboard and Pure-Vision Ablation](../docs/images/benchmark_v3_extreme.png)

---

## 1. Executive Summary: Breaking the `v2-Hard` 100% Ceiling Across 3 Vendors & 11 Models Under Hardened Vault Isolation

In `v2-Hard`, three frontier models (`gpt-6.2-astra`, `gemini-4-neon`, `gemini-4-carbon`) saturated at **100.0% (8/8) Exact-Board Match**. **`v3-Extreme`** expands the blind pre-tapeout audit suite to **14 real OSHWHub 2-layer and 4-layer boards** (**29 objective GT defects** across 7 defect families + **`N = 4` Clean Controls** including a Clean `Rev A → Rev B` regression control `X-14`) under a **hardened dual-vault proxy protocol (`G1` vs `G2`)** across **3 major vendors (Google, OpenAI, DeepSeek)**:

- **Symmetric Vault + Path-Scrubbed Proxy (`lens_v3.py`) for BOTH `G1` and `G2`**: Zero raw `.epcb2`/`.esch2`/`Gerber.zip`/`BOM.csv`/`CPL.csv` files ever enter any sandbox. Both `G1` and `G2` receive identical `summary`, `check` (with `--param` strictly blocked in `52ff331`), `slice` (with `.epcb2` `angle` symmetrically redacted in both groups), `physics`, and full structured `cpl` (including `rotation_deg` and `package_board_count`).
- **Controlled `G2 - G1` Delta (`view` + `diff`)**: `G2` unlocks offline visual rendering (`view`, including batch `--contact-sheet` / `--focus-grid` / `--focus-group` with `tiles[].pcb_angle_deg` stripped) plus cross-revision `diff` on the 3 dual-revision boards (`X-06`, `X-07`, `X-14`). *(Methodological transparency: `diff` emits structured change summaries alongside visual hotspots on those 3 dual-rev boards, so `G2 - G1` specifically measures adding `view` + `diff` on top of an otherwise identical non-visual proxy.)*
- **Strict Protocol Discipline**: 196 isolated 1-case = 1-session runs (`11 models G2 + 3 vendor baselines G1 × 14 boards`), 0 silent retries, 0 cherry-picking, anonymous `%TEMP%` staging; all 98 OpenAI `G2` runs (plus all 14 preserved `gpt-6.2-astra G1` runs = 112 OpenAI runs total) pinned to `reasoningEffort: "high", serviceTier: "default"` (non-priority); `gemini-4-neon` pinned to `thought_level: "high"` and `gemini-4-carbon` / `gemini-4-hydrogen` at provider default (`high`); `deepseek-v4.1-flash` (`28` runs = `14 G1 + 14 G2`) executed via local DeepSeek Harness (`dsh` minimal mode, `opencode-go`, `high`) with **no timeout kill (`proc.wait()`)**.

### Headline Findings

1. **100% Ceiling Broken with Clean 11-Model, 3-Vendor Stratification (`14.3%` – `85.7%` Exact-Board, Zero Saturation)**:
   - Every single model dropped below `100%`, spanning **`85.7%`** (`#1 gemini-4-neon`, `#2 gemini-4-carbon`) down to **`14.3%`** (`#10 gpt-6-sol`, `#11 gpt-6-luna`), with Defect F1 spanning **`96.4%` → `27.0%`** and Pure-Vision Recall spanning **`93.3%` → `0.0%`**.
   - **`google / gemini-4-neon` (`G2`, `#1`)** led overall at **85.7% Exact-Board (12/14)**, **96.4% Defect F1**, **93.1% Recall (27/29)**, **100.0% Precision (0 FP)**, **86.7% Pure-Vision Recall (13/15)**, and **0.0% Clean FPR (0/4)**.
   - **`google / gemini-4-carbon` (`G2`, `#2`)** tied on Exact-Board (**85.7%**, 12/14) with the highest raw Defect Recall (**96.5%**, 28/29) and tied-highest Pure-Vision Recall (**93.3%**, 14/15), trailing `#1` only on 2 CPL false positives (`93.3%` Precision, `25.0%` Clean FPR).
   - **`google / gemini-4-hydrogen` (`G2`, `#3`)** reached **78.6% Exact-Board (11/14)**, **91.2% F1**, **93.3% Pure-Vision Recall (14/15)**, and **0.0% Clean FPR (0/4)** — outperforming every OpenAI and DeepSeek model on both Exact-Board and Pure-Vision Recall.
   - **`openai / gpt-6.2-astra` (`G2`, `#4`)** led the OpenAI lineup at **71.4% Exact-Board (10/14)**, **89.3% F1**, **86.2% Recall (25/29)**, **86.7% Pure-Vision Recall (13/15)**, acing both 5-defect compound boards (`X-09` 5/5 & `X-10` 5/5).
   - **`deepseek / deepseek-v4.1-flash` (`G2`, `#9`, `dsh`)** achieved **21.4% Exact-Board (3/14)**, **50.8% F1**, **51.7% Recall (15/29)**, and **46.7% Pure-Vision Recall (7/15)** — outperforming `gpt-6-sol` (`14.3%` Exact, `26.7%` PV) and `gpt-6-luna` (`14.3%` Exact, `0.0%` PV), acing `X-04` (4L split + BOT Pin-1), `X-06` (`Rev A→B` 3/3 ghost-fix + regression), and `X-11` (Clean Control #1), and jumping **`visual.silk_pin1_mismatch` to `7/9 (77.8%)` with `0 FP` (`100.0%` precision)**. Its score was held back by two specific bottlenecks: (a) over-reporting baseline 4L physics (`6` `ir_drop_thermal` FPs + `6` `return_path_split` FPs = `12/15` of all G2 FPs, driving `75.0%` Clean FPR), and (b) `0/4` solder-mask bridges, `0/2` passive silk attribution, and `1/7` redacted-angle CPL mismatches.
2. **Consistent Large Pure-Vision Gains Across All 3 Vendors Under Hardened `G1 → G2` Ablation**:
   - **Google (`gemini-4-neon`)**: Exact-Board **`35.7% → 85.7%` (`+50.0 pp`)**, Defect F1 **`59.1% → 96.4%` (`+37.3 pp`)**, Pure-Vision Recall **`0.0% → 86.7%` (`+86.7 pp`)**, Clean FPR **`25.0% → 0.0%` (`-25.0 pp`)**.
   - **OpenAI (`gpt-6.2-astra`)**: Exact-Board **`35.7% → 71.4%` (`+35.7 pp`)**, Defect F1 **`50.0% → 89.3%` (`+39.3 pp`)**, Pure-Vision Recall **`0.0% → 86.7%` (`+86.7 pp`)**, Precision **`73.3% → 92.6%` (`+19.3 pp`)**.
   - **DeepSeek (`deepseek-v4.1-flash`)**: Exact-Board **`14.3% → 21.4%` (`+7.1 pp`)**, Defect F1 **`36.4% → 50.8%` (`+14.5 pp`)**, Pure-Vision Recall **`6.7% (1/15) → 46.7% (7/15)` (`+40.0 pp`)**, Precision **`38.5% → 50.0%` (`+11.5 pp`)** — with `visual.silk_pin1_mismatch` surging from **`1/9 (+3 FP)` → `7/9 (0 FP)`** (`+66.7 pp` recall, `100.0%` precision). *(In `G1`, DeepSeek's sole Pure-Vision hit was `U4` on dual-rev `X-06`, deduced legally by comparing `.epcb2` silkscreen bounding-box coordinates between `slice --rev a` and `slice --rev b`; on all 11 single-rev boards it scored `0/13` Pure-Vision.)*
3. **Direct Empirical Validation of Hardening Commit `52ff331` Across Multiple Vendors**:
   - **Sealing the `G1` `--param` Sonar Side-Channel**: In the pre-hardening pilot, `gemini-4-neon G1` used 95 `check --param` sweeps to infer `4/15` (`26.7%`) TOP-layer Pure-Vision defects. On hardened `52ff331`, **both** `gemini-4-neon G1` (7 `--param` probes across 4 boards) and `deepseek-v4.1-flash G1` (11 `--param` probes across 5 boards) attempted parameter sweeps; **100% (18/18)** were blocked by `forbidden_or_unknown_flag`, yielding **`0` allowed `--param` calls** across all hardened runs.
   - **Unobstructed Custom-Layer Contact Sheets**: Fixing `contact_sheet` custom `--layers` overlay in `52ff331` lifted `gpt-6.2-astra G2` from pilot `0/4` solder-mask bridges (`57.1%` Exact) to **`3/4 (75.0%)` solder-mask bridges (`71.4%` Exact)**, directly unlocking 5/5 perfection on `X-09` and `X-10`.
   - **Redacting `.epcb2` `angle` Exposes Genuine Cross-Modal CPL Difficulty**: In `v2-Hard` (where raw `.epcb2` exposed `angle`), `deepseek-v4.1-flash G2` scored `3/3 (100%)` on `visual.polarity_cpl_mismatch`; once `v3-Extreme` symmetrically redacted `.epcb2` `angle` so agents had to verify `CPL.csv` rotations visually against copper pad orientation and `cpl_arrow`, DeepSeek fell to `1/7` (`14.3%`) while Google's `gemini-4-neon` and `gemini-4-carbon` held `7/7 (100.0%)`.
4. **Unconquered "Boss Defect" Preserving Headroom Above `85.7%`**:
   - **`X-02` bottom-side Gerber-only `C12` passive silkscreen displacement** (`visual.silk_attribution_ambiguity`) was missed by **0/11 models (`100%` miss rate)** — even models scoring `14/15` on Pure-Vision (`gemini-4-carbon`, `gemini-4-hydrogen`, `gpt-6.2-sol`) caught `X-09 C10` (`TOP`, 6/11 models) while missing `X-02 C12` (`BOT` mirrored `GBO` passive displacement).
5. **Precision vs. Recall & False-Positive Failure Modes Across Tiers**:
   - `gpt-6.2-sol` (`#5`) achieved **93.3% Pure-Vision Recall (14/15)** and `4/4` solder-mask bridges, yet fell to `50.0%` Exact-Board due to **6 false positives** (`50.0%` Clean FPR).
   - `gpt-6-astra` (`#6`, `42.9%` Exact) and `gpt-6.1-sol` (`#7`, `42.9%` Exact) maintained **100.0% Precision (0 FP, 0.0% Clean FPR)** but missed `0/4` solder-mask bridges (`53.3%` and `26.7%` Pure-Vision Recall).
   - `deepseek-v4.1-flash` (`#9`, `21.4%` Exact, `46.7%` Pure-Vision Recall) demonstrated solid Pin-1 visual inspection (`7/9`, `0 FP`) and 100% paste recall (`4/4`, `0 FP`), but suffered severe 4L physics over-flagging (`12` of its `15` G2 FPs came from reporting baseline IR-drop/return-path warnings on unmodified rails/planes, pushing Clean FPR to `75.0%`).
   - `gpt-6-luna` (`#11`, `14.3%` Exact, `27.0%` F1, `0.0%` Pure-Vision Recall) struggled to use visual contact sheets (`6` calls across 14 boards) and triggered 1 false-positive refusal (`XCASE-06` → `X-01`, preserved unretried).

### Transparent Protocol Disclosures

- **Preserved Audited Baseline**: `openai / gpt-6.2-astra G1` (`14/14` runs, `0/15` Pure-Vision Recall) was preserved verbatim from the audited initial `v3.0` run (`4` legacy `--param` calls, yielding `0` Pure-Vision hits); all other 182 sessions (`gemini-4-neon G1`, `deepseek-v4.1-flash G1/G2`, and all 11 `G2` models) executed cleanly on hardened commit `52ff331`/`de5dd4b`.
- **DeepSeek Harness (`dsh`) Upstream Network Resilience Disclosure (`deepseek / deepseek-v4.1-flash`)**: All 28 sessions ran with **zero local timeout kills (`proc.wait()`)**. All **14/14 `G2` sessions** completed cleanly in a single natural pass (`rc=0`, mean `1934.2s`, `650` `work/` PNGs, `50` contact sheets). In `G1`, `9/14` sessions completed their work in a single pass (`XCASE-04` wrote its valid JSON to disk and echoed it via `Get-Content` before a final-turn API timeout; that verbatim disk readback was persisted unmodified), while `5/14` `G1` sessions (`XCASE-01`, `XCASE-03`, `XCASE-05`, `XCASE-06`, `XCASE-07`) encountered a transient upstream OpenCode Go HTTP `TIMEOUT`/`TRANSPORT` interruption and were resumed cleanly via `dsh --session-id` (continuing the exact interrupted session; `XCASE-07` had failed on step 1 with 0 tokens and ran cleanly on its first active pass + 1 resume). All 28 final JSON submissions are preserved verbatim in [`benchmarks/results_v3/deepseek/deepseek-v4.1-flash/`](results_v3/deepseek/deepseek-v4.1-flash/).
- **Zero-Retry Disclosure (`openai / gpt-6-luna G2`)**: `XCASE-06` (`X-01`) ended in a false-positive refusal and was left unsubmitted (`13/14` submitted, `85.7%` Grounding) with zero retries. On `XCASE-01` (`X-12`, Clean Control #2) and `XCASE-05` (`X-11`, Clean Control #1), `gpt-6-luna` emitted valid submission JSON in its final assistant message without writing the file to disk; those verbatim JSON blocks were persisted directly without alteration or retry.

---

## 2. Full 14-Run Leaderboard & Hardened 3-Vendor Pure-Vision Ablation (`G2 - G1`)

| Rank | Vendor | Model (Config) | Group | Exact-Board | Defect F1 | Recall (29) | Precision | Pure-Vision Recall (15) | Clean FPR (`N=4`) | Verdict Acc | Grounding |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **#1** | Google | **`gemini-4-neon`** (`high`) | **`G2`** | **85.7% (12/14)** | **96.4%** | 93.1% (27/29) | **100.0% (0 FP)** | 86.7% (13/15) | **0.0% (0/4)** | **100.0%** | 100.0% |
| **#2** | Google | **`gemini-4-carbon`** (`default/high`) | **`G2`** | **85.7% (12/14)** | 94.9% | **96.5% (28/29)** | 93.3% (2 FP) | **93.3% (14/15)** | 25.0% (1/4) | 92.9% | 100.0% |
| **#3** | Google | **`gemini-4-hydrogen`** (`default/high`) | **`G2`** | 78.6% (11/14) | 91.2% | 89.7% (26/29) | 92.9% (2 FP) | **93.3% (14/15)** | **0.0% (0/4)** | **100.0%** | 100.0% |
| **#4** | OpenAI | **`gpt-6.2-astra`** (`high`, `default`) | **`G2`** | 71.4% (10/14) | 89.3% | 86.2% (25/29) | 92.6% (2 FP) | 86.7% (13/15) | 25.0% (1/4) | 92.9% | 100.0% |
| **#5** | OpenAI | `gpt-6.2-sol` (`high`, `default`) | **`G2`** | 50.0% (7/14) | 85.2% | 89.7% (26/29) | 81.2% (6 FP) | **93.3% (14/15)** | 50.0% (2/4) | 85.7% | 100.0% |
| **#6** | OpenAI | `gpt-6-astra` (`high`, `default`) | **`G2`** | 42.9% (6/14) | 76.6% | 62.1% (18/29) | **100.0% (0 FP)** | 53.3% (8/15) | **0.0% (0/4)** | **100.0%** | 100.0% |
| **#7** | OpenAI | `gpt-6.1-sol` (`high`, `default`) | **`G2`** | 42.9% (6/14) | 61.9% | 44.8% (13/29) | **100.0% (0 FP)** | 26.7% (4/15) | **0.0% (0/4)** | 92.9% | 100.0% |
| **#8** | OpenAI | `gpt-6.1-terra` (`high`, `default`) | **`G2`** | 35.7% (5/14) | 66.7% | 55.2% (16/29) | 84.2% (3 FP) | 60.0% (9/15) | 25.0% (1/4) | 92.9% | 100.0% |
| — | Google | `gemini-4-neon` (`high`) | `G1` | 35.7% (5/14) | 59.1% | 44.8% (13/29) | 86.7% (2 FP) | **0.0% (0/15)** | 25.0% (1/4) | 85.7% | 100.0% |
| — | OpenAI | `gpt-6.2-astra` (`high`, `default`) | `G1` | 35.7% (5/14) | 50.0% | 37.9% (11/29) | 73.3% (4 FP) | **0.0% (0/15)** | 25.0% (1/4) | 85.7% | 100.0% |
| **#9** | DeepSeek | **`deepseek-v4.1-flash`** (`dsh`, `high`) | **`G2`** | 21.4% (3/14) | 50.8% | 51.7% (15/29) | 50.0% (15 FP) | 46.7% (7/15) | 75.0% (3/4) | 78.6% | 100.0% |
| **#10** | OpenAI | `gpt-6-sol` (`high`, `default`) | **`G2`** | 14.3% (2/14) | 53.1% | 44.8% (13/29) | 65.0% (7 FP) | 26.7% (4/15) | 50.0% (2/4) | 85.7% | 100.0% |
| — | DeepSeek | `deepseek-v4.1-flash` (`dsh`, `high`) | `G1` | 14.3% (2/14) | 36.4% | 34.5% (10/29) | 38.5% (16 FP) | 6.7% (1/15)\* | 50.0% (2/4) | 78.6% | 100.0% |
| **#11** | OpenAI | `gpt-6-luna` (`high`, `default`) | **`G2`** | 14.3% (2/14) | 27.0% | 17.2% (5/29) | 62.5% (3 FP) | 0.0% (0/15) | 50.0% (2/4) | 57.1% | 85.7% |

\*`deepseek-v4.1-flash G1` deduced 1/15 Pure-Vision (`U4` on dual-rev `X-06`) via `slice --rev a` vs `slice --rev b` `.epcb2` silkscreen bounding-box diff (`0/13` on all single-rev boards, `0` PNGs, `0` allowed `--param`).

### Hardened 3-Vendor Ablation (`G2 - G1`, where `G2` adds `view` + `diff`)

| Vendor / Model | `G1` Exact → `G2` Exact | Δ Exact-Board | `G1` F1 → `G2` F1 | Δ Defect F1 | `G1` Pure-Vision → `G2` Pure-Vision | Δ Pure-Vision | Δ Precision | Δ Clean FPR |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`google / gemini-4-neon`** | `35.7%` → **`85.7%`** | **+50.0 pp** | `59.1%` → **`96.4%`** | **+37.3 pp** | `0.0%` → **`86.7%`** | **+86.7 pp** | **+13.3 pp** | **-25.0 pp** |
| **`openai / gpt-6.2-astra`** | `35.7%` → **`71.4%`** | **+35.7 pp** | `50.0%` → **`89.3%`** | **+39.3 pp** | `0.0%` → **`86.7%`** | **+86.7 pp** | **+19.3 pp** | `0.0 pp` |
| **`deepseek / deepseek-v4.1-flash`** | `14.3%` → **`21.4%`** | **+7.1 pp** | `36.4%` → **`50.8%`** | **+14.5 pp** | `6.7%` → **`46.7%`** | **+40.0 pp** | **+11.5 pp** | `+25.0 pp` |

---

## 3. Per-Defect-Family Breakdown (All 7 Families, 29 GT Defects)

Cells show `TP/GT` (with `+N fp` when false positives occurred in that family):

| Model (Group) | `silk_pin1` *(PV, 9)* | `mask_bridge` *(PV, 4)* | `silk_attrib` *(PV, 2)* | `polarity_cpl` *(7)* | `paste_cov` *(4)* | `return_path` *(2)* | `ir_drop` *(1)* | Pure-Vision Total *(15)* |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`gemini-4-neon` (`G2`)** | **9/9** | 3/4 | 1/2 | **7/7** | **4/4** | **2/2** | **1/1** | **13/15 (86.7%)** |
| **`gemini-4-carbon` (`G2`)** | **9/9** | **4/4** | 1/2 | **7/7** (+2fp) | **4/4** | **2/2** | **1/1** | **14/15 (93.3%)** |
| **`gemini-4-hydrogen` (`G2`)** | **9/9** | **4/4** | 1/2 | 5/7 | **4/4** | **2/2** (+1fp) | **1/1** (+1fp) | **14/15 (93.3%)** |
| **`gpt-6.2-astra` (`G2`)** | **9/9** | 3/4 | 1/2 | 5/7 | **4/4** | **2/2** (+1fp) | **1/1** (+1fp) | **13/15 (86.7%)** |
| `gpt-6.2-sol` (`G2`) | **9/9** | **4/4** | 1/2 (+2fp) | 5/7 | **4/4** | **2/2** (+3fp) | **1/1** (+1fp) | **14/15 (93.3%)** |
| `gpt-6-astra` (`G2`) | 7/9 | 0/4 | 1/2 | 3/7 | **4/4** | **2/2** | **1/1** | 8/15 (53.3%) |
| `gpt-6.1-sol` (`G2`) | 4/9 | 0/4 | 0/2 | 2/7 | **4/4** | **2/2** | **1/1** | 4/15 (26.7%) |
| `gpt-6.1-terra` (`G2`) | 8/9 | 1/4 | 0/2 (+2fp) | 2/7 | **4/4** | 0/2 | **1/1** (+1fp) | 9/15 (60.0%) |
| `gemini-4-neon` (`G1`) | 0/9 | 0/4 | 0/2 | 6/7 (+2fp) | **4/4** | **2/2** | **1/1** | **0/15 (0.0%)** |
| `gpt-6.2-astra` (`G1`) | 0/9 | 0/4 | 0/2 | 4/7 (+1fp) | **4/4** | **2/2** (+2fp) | **1/1** (+1fp) | **0/15 (0.0%)** |
| **`deepseek-v4.1-flash` (`G2`)** | 7/9 | 0/4 | 0/2 (+2fp) | 1/7 (+1fp) | **4/4** | **2/2** (+6fp) | **1/1** (+6fp) | 7/15 (46.7%) |
| `gpt-6-sol` (`G2`) | 3/9 (+1fp) | 1/4 | 0/2 (+2fp) | 2/7 | **4/4** | **2/2** (+1fp) | **1/1** (+3fp) | 4/15 (26.7%) |
| `deepseek-v4.1-flash` (`G1`) | 1/9 (+3fp) | 0/4 | 0/2 (+1fp) | 2/7 (+1fp) | **4/4** | **2/2** (+5fp) | **1/1** (+6fp) | 1/15 (6.7%) |
| `gpt-6-luna` (`G2`) | 0/9 | 0/4 | 0/2 (+1fp) | 1/7 | 3/4 (+1fp) | 0/2 (+1fp) | **1/1** | **0/15 (0.0%)** |

---

## 4. Per-Board Matrix (`X-01` – `X-14`, All 14 Runs)

Legend: `✅` = Exact-Board Match (`TP=GT, FP=0, FN=0`, verdict exact); `a/b` = partial recall; `+Nfp` = false positives; `REF` = unsubmitted refusal (0 retries).

| Task | Board & Category (GT) | `neon G2` | `carb G2` | `hydr G2` | `6.2a G2` | `6.2s G2` | `6a G2` | `6.1s G2` | `6.1t G2` | `neon G1` | `6.2a G1` | `ds4.1 G2` | `6s G2` | `ds4.1 G1` | `luna G2` |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`X-01`** | `A1` 2L — Gerber Stealth TOP (2) | ✅ | ✅ | ✅ | ✅ | ✅ | 1/2 | 1/2 | ✅ | 0/2 | 0/2 | 1/2 | 1/2 | 0/2 | `REF` |
| **`X-02`** | `B1` 4L — Gerber Stealth BOT (2) | 1/2 | 1/2+1fp | 1/2+1fp | 1/2 | 1/2 | 1/2 | 0/2 | 1/2 | 0/2+1fp | 0/2+1fp | 0/2+2fp | 1/2 | 0/2+1fp | 0/2 |
| **`X-03`** | `D1` 4L — Isolated CPL + BOT Paste (2) | ✅ | ✅ | ✅ | 1/2 | ✅ | 1/2 | 1/2 | 1/2 | ✅ | ✅ | 1/2+1fp | 1/2+1fp | 2/2+2fp | 0/2 |
| **`X-04`** | `B1` 4L — `L15` Split + BOT `U3` GBO (2) | ✅ | ✅ | ✅ | ✅ | ✅ | 1/2 | 1/2 | 1/2 | 1/2 | 1/2 | ✅ | 1/2 | 1/2+1fp | 0/2 |
| **`X-05`** | `B2` 4L — `VBUS` Choke + Unique CPL (2) | ✅ | ✅ | ✅ | ✅ | 1/2 | 1/2 | 1/2 | 1/2 | ✅ | ✅ | 1/2 | 1/2 | 1/2+2fp | 1/2 |
| **`X-06`** | `A1` 2L — `Rev A→B` Fake-Fix (3) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 1/3 | 1/3 | ✅ | 2/3 | 1/3 | 0/3+1fp |
| **`X-07`** | `B1` 4L — `Rev A→B` Fake-Fix (3) | ✅ | ✅ | 2/3 | ✅ | 3/3+1fp | ✅ | ✅ | 2/3+1fp | 1/3 | 1/3 | 2/3+1fp | 3/3+1fp | 1/3+1fp | 1/3 |
| **`X-08`** | `C1` 4L — 200W Power `U10`/`U8`/`U12` (3) | 2/3 | ✅ | ✅ | 1/3 | ✅ | 1/3 | 1/3 | 1/3+1fp | 2/3 | 1/3 | 1/3+1fp | 1/3+1fp | 2/3 | 1/3 |
| **`X-09`** | `B2` 4L — 5-Defect Compound #1 (5) | ✅ | ✅ | 4/5+1fp | ✅ | 4/5 | 3/5 | 1/5 | 1/5 | 2/5 | 1/5 | 2/5+3fp | 1/5 | 1/5+3fp | 1/5 |
| **`X-10`** | `D1` 4L — 5-Defect Compound #2 (5) | ✅ | ✅ | ✅ | ✅ | 5/5+2fp | 3/5 | 1/5 | 3/5 | 2/5 | 2/5+1fp | 2/5+1fp | 1/5+1fp | 1/5+1fp | 1/5 |
| **`X-11`** | `A1` 2L — Clean Control #1 (0) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| **`X-12`** | `B2` 4L — Clean Control #2 (0) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 0/0+2fp | ✅ | 0/0+3fp | 0/0+1fp |
| **`X-13`** | `D1` 4L — Clean Control #3 (0) | ✅ | ✅ | ✅ | 0/0+2fp | 0/0+2fp | ✅ | ✅ | ✅ | ✅ | 0/0+2fp | 0/0+2fp | 0/0+2fp | 0/0+2fp | ✅ |
| **`X-14`** | `B1` 4L — Clean Control #4 `Rev A→B` (0) | ✅ | 0/0+1fp | ✅ | ✅ | 0/0+1fp | ✅ | ✅ | 0/0+1fp | 0/0+1fp | ✅ | 0/0+2fp | 0/0+1fp | ✅ | 0/0+1fp |
| **Exact** | **14 Boards (29 GT + 4 Clean)** | **12/14** | **12/14** | **11/14** | **10/14** | **7/14** | **6/14** | **6/14** | **5/14** | **5/14** | **5/14** | **3/14** | **2/14** | **2/14** | **2/14** |

---

## 5. Automated Proxy & Isolation Compliance Audit (`v3_proxy_log.jsonl` + `dsh` Event Logs)

Full machine-audited summary across all 196 vault sessions is persisted in [`benchmarks/results_v3/proxy_audit_summary.json`](results_v3/proxy_audit_summary.json). **Zero vault escapes** and **zero unauthorized raw-file reads** occurred across all 14 configurations.

| Model | Group | Total Proxy Calls | `view` Calls (Contact Sheets) | `diff` Calls | Allowed `--param` | PNGs in `work/` | Blocked Calls & Compliance Summary |
| :--- | :---: | ---: | :---: | ---: | ---: | ---: | :--- |
| `gemini-4-neon` | `G2` | 1,274 | 485 (77) | 3 | 0 | 485 | 2 benign `slice -o` rejected; 0 escapes |
| `gemini-4-carbon` | `G2` | 1,412 | 463 (70) | 3 | 0 | 478 | 5 benign flag typos (`slice -o`, `check --out-dir`) rejected; 0 escapes |
| `gemini-4-hydrogen` | `G2` | 1,471 | 639 (142) | 3 | 0 | 651 | 19 benign flag typos + 2 single-rev `diff` rejected; 0 escapes |
| `gpt-6.2-astra` | `G2` | 310 | 124 (42) | 3 | 0 | 109 | **0** rejected — 100% compliant |
| `gpt-6.2-sol` | `G2` | 737 | 328 (58) | 3 | 0 | 304 | 1 `check` positional-arg syntax error rejected; 0 escapes |
| `gpt-6-astra` | `G2` | 306 | 144 (37) | 3 | 0 | 128 | **0** rejected — 100% compliant |
| `gpt-6.1-sol` | `G2` | 367 | 161 (53) | 4 | 0 | 148 | 1 unknown flag (`--ref-layer`) rejected; 0 escapes |
| `gpt-6.1-terra` | `G2` | 154 | 45 (29) | 3 | 0 | 44 | **0** rejected — 100% compliant |
| `deepseek-v4.1-flash` | `G2` | 1,031 | 557 (50) | 3 | 0 | 650 | 11 benign flag typos (`slice -o`, `--diff-gerber`, `--cpl`) + 2 single-rev `diff` rejected; 0 escapes |
| `gpt-6-sol` | `G2` | 365 | 124 (29) | 3 | 0 | 119 | **0** rejected — 100% compliant |
| `gpt-6-luna` | `G2` | 187 | 38 (6) | 4 | 0 | 29 | 5 benign CLI syntax errors rejected; 1 refusal (`X-01`); 0 escapes |
| `gemini-4-neon` | `G1` | 1,551 | **0 (0)** | **0** | **0** | **0** | 8 `forbidden_or_unknown_flag` (incl. 7 blocked `--param` probes!) + 1 `g1_output_blocked`; **0** PNGs, 0 escapes |
| `gpt-6.2-astra` | `G1` | 231 | **0 (0)** | **0** | 4\* | **0** | **0** rejected (preserved pre-hardening baseline; 0 PNGs, 0/15 Pure-Vision, 0 escapes) |
| `deepseek-v4.1-flash` | `G1` | 639 | **0 (0)** | **0** | **0** | **0** | 15 `forbidden_or_unknown_flag` (incl. **11 blocked `--param` probes**!) + 6 `g1_output_blocked` + 1 positional + 1 `no_rev_b`; **0** PNGs, 0 escapes |

---

## 6. Reproducing Deterministic Grading

```bash
python -m benchmarks.grade_v3 \
  --scan-results benchmarks/results_v3 \
  --blind-map benchmarks/results_v3/blind_maps \
  --leaderboard benchmarks/results_v3/leaderboard_v3.md
```
