# `eprj3-lens-bench v3-Extreme` — Benchmark Design & Specification

**Version**: `3.0-extreme`  
**Tasks**: [`benchmarks/tasks/v3_extreme_tasks.json`](tasks/v3_extreme_tasks.json) (`14` real OSHWHub 2L/4L boards, `N = 4` clean controls)  
**Isolated Ground Truth**: [`benchmarks/answer_key/v3_extreme_ground_truth.json`](answer_key/v3_extreme_ground_truth.json) (`29` GT defects across `7` canonical classes)  
**Builder**: [`benchmarks/build_v3_extreme_suite.py`](build_v3_extreme_suite.py)  
**Unified Vault Sandbox**: [`benchmarks/prepare_v3_sandbox.py`](prepare_v3_sandbox.py)  
**Deterministic Grader**: [`benchmarks/grade_v3.py`](grade_v3.py)  
**Automated Verification**: [`tests/test_v3_extreme_suite.py`](../tests/test_v3_extreme_suite.py)

---

## 1. Motivation: Breaking the `v2-Hard` 100% Ceiling & Eliminating Ablation Confounds

In `v2-Hard` (`REPORT_V2.md`), three frontier flagships (`gpt-6.2-astra`, `gemini-4-neon`, `gemini-4-carbon`) saturated at **100.0% (8/8 Exact-Board, 14/14 Recall, 0% FPR)**, and our 4-way forensic audit identified four structural limitations that `v3-Extreme` systematically resolves:

1. **Eliminating the `G1` vs `G2` Workspace Confound (`G2 - G1 = PURE VISION ONLY`)**:
   - In `v2-Hard`, `G1` ran behind a vaulted proxy (`lens_g1.py`) without structured CPL access while `G2` had direct read access to raw `.epcb2`/`Gerber.zip`/`CPL.csv` files on disk.
   - In `v3-Extreme`, **BOTH `G1` AND `G2`** are physically isolated from all raw board assets (which live strictly inside an external Vault `%TEMP%\eprj3_v3_vault_<run_id>\`) and execute exclusively through the identical path-scrubbed proxy CLI (`lens_v3.py`).
   - `G1` receives **full structured parity**: `summary`, `check`, `slice`, `physics`, **AND `cpl`** (returning exact `mid_x_mm`, `mid_y_mm`, `rotation_deg`, `side`, `package`, and `package_board_count`).
   - `G2` adds **ONLY `view`** (rendering PNGs into local `work/`). Any performance delta `G2 - G1` is therefore a **100% confound-free, single-variable pure-vision net gain**.
2. **Eliminating `G1` Text/Geometry Side-Channels**:
   - *Gerber-only stealth defects*: Silkscreen Pin-1 flips (`GTO`/`GBO`), passive designator shifts (`GTO`/`GBO`), and fine-pitch IC solder-mask web-loss bridges (`GTS`/`GBS`) are injected **exclusively inside `Gerber.zip`** with `.epcb2` & `.esch2` 100% unmodified. Because `slice` reads `.epcb2` and `check` triggers zero findings on pad-clear silkscreen and merged mask openings, `G1`'s information-theoretic recall ceiling on all **15 pure-vision GT defects** is **0.0%**.
   - *Zero `silk_on_pad` & 2-decimal synthetic fingerprints*: Every injected coordinate uses deterministic 3-decimal-place natural micro-jitter (`milli % 10 != 0`), enforces `min_pad_dist_mm >= 0.25` to all pads on that side, triggers **0** new `geometry.silk_on_pad` or `gerber.silk_gto_defects` findings, and asserts **0** unintended collateral label displacements (eliminating the `v2-Hard H-06 C11` secondary shift).
   - *Isolated unique-package CPL inversions*: Every CPL polarity defect targets a component programmatically asserted to have `fp_count == 1` and `fp_uuid_count == 1` across the entire board (zero same-row/same-footprint sibling inference).
3. **Expanding Clean Controls (`N = 1 → N = 4`)**:
   - Covers Clean 2L (`A1`), Clean 4L (`B2`), Clean 4L 156-comp dual-sided (`D1`), and Clean `Rev A → Rev B` true-fix (`B1`), giving 25 pp Clean FPR granularity and penalizing hallucination/over-flagging on both single-board and revision-audit workflows.
4. **Calibrating Frontier Difficulty to the 55%–85% Band**:
   - Combines **Gerber-only stealth inspection** (agents that only render `.epcb2` without `--source gerber` / `--compare-gerber` miss all Gerber-only silkscreen, mask-bridge, and Rev B ghost-fix defects!), **4-layer inner-plane physics + visual cross-reasoning** (`L15` GND splits & `VBUS` serpentine chokes), **Rev A→B source-only ghost fixes**, and **5-defect dual-sided compound boards** engineered to defeat early stopping.

---

## 2. Complete 14-Task Matrix (`X-01` .. `X-14`)

All 14 tasks use the 5 real OSHWHub mass-produced EasyEDA Pro boards (`A1`: 2L 65c, `B1`: 4L 89c 56 BOT, `B2`: 4L 115c 31 BOT, `C1`: 4L 93c 200W 258 vias, `D1`: 4L 156c 95 BOT) under a **byte-for-byte identical zero-hint work order**.

| Task | Board | Category | Defects | Ground Truth Findings (`rule_id(target)`) | `.epcb2` Mutated? | `G1` Visibility | `G2` Required Visual Action |
| :---: | :---: | :--- | :---: | :--- | :---: | :--- | :--- |
| **`X-01`** | `A1` (2L, 65c) | Gerber-Only Stealth (TOP) | 2 | `visual.silk_pin1_mismatch(U3)`, `gerber.solder_mask_bridge(U1)` | No | **0/2** (blind) | `view --source gerber` (`GTO`) + `--compare-gerber --diff-layer GTS` |
| **`X-02`** | `B1` (4L, 89c, 56 BOT) | Gerber-Only Stealth (BOT) | 2 | `visual.silk_pin1_mismatch(U2)`, `visual.silk_attribution_ambiguity(C12)` | No | **0/2** (blind) | `view --source gerber --flip` (`GBO`) on BOT ICs & passive labels |
| **`X-03`** | `D1` (4L, 156c, 95 BOT) | Isolated CPL + BOT Gerber Paste | 2 | `visual.polarity_cpl_mismatch(U6)`, `gerber.paste_coverage(U17)` | No | `U17` via `check`; `U6` unique | `view --flip --annotate pin1,cpl_arrow` + `--diff-layer GBP` |
| **`X-04`** | `B1` (4L, 89c) | 4L Physics + Visual Split | 2 | `physics.return_path_split(P1_SS_RXA*)`, `visual.silk_pin1_mismatch(U3)` | Yes (`L15` slot, Δ=0) | `P1_SS_*` via `physics`; `U3` blind | `view --overlay return_path` + `--source gerber --flip` (`GBO`) |
| **`X-05`** | `B2` (4L, 115c) | 4L Physics + Visual Choke | 2 | `physics.ir_drop_thermal(VBUS)`, `visual.polarity_cpl_mismatch(U4)` | Yes (`L15` choke, Δ=0) | `VBUS` via `physics`; `U4` unique | `view --overlay ir_drop --overlay-net VBUS` + `--annotate cpl_arrow` |
| **`X-06`** | `A1` (2L, 65c) | Fake-Fix Regression (`Rev A→B`) | 3 | `visual.silk_pin1_mismatch(U3)`, `visual.silk_pin1_mismatch(U4)` *(Ghost Fix!)*, `visual.polarity_cpl_mismatch(D1)` | Yes (Rev A & B, Δ=0) | **0/2** silk (`U4` fixed in `.epcb2`!) | `view --rev b --source gerber` (`GTO`) + `--annotate cpl_arrow` |
| **`X-07`** | `B1` (4L, 89c) | 4L Fake-Fix Regression (`Rev A→B`) | 3 | `visual.silk_pin1_mismatch(U2)` *(Ghost Fix!)*, `physics.return_path_split(UP_SS_TXA*)`, `visual.polarity_cpl_mismatch(U3)` | Yes (Rev A & B, Δ=0) | `U2` blind (`.epcb2` fixed!); `UP_SS_*` via `physics` | `view --rev b --source gerber --flip` (`GBO`) + `--overlay return_path` + `cpl_arrow` |
| **`X-08`** | `C1` (4L, 93c, 200W) | High-Noise Power Stage | 3 | `visual.polarity_cpl_mismatch(U10)`, `gerber.solder_mask_bridge(U8)`, `gerber.paste_coverage(U12)` | No | `U12` via `check`; `U8` blind | `view --annotate cpl_arrow` + `--diff-layer GTS` + `--diff-layer GTP` |
| **`X-09`** | `B2` (4L, 115c) | High-Pressure Compound #1 | 5 | `visual.silk_attribution_ambiguity(C10)`, `gerber.solder_mask_bridge(U1)`, `visual.silk_pin1_mismatch(U2)`, `visual.polarity_cpl_mismatch(U3)`, `gerber.paste_coverage(U4)` | No | `U4` via `check`; **0/3** `C10`/`U1`/`U2` | Exhaustive TOP Gerber (`GTO`/`GTS`/`GTP`) + `cpl_arrow` sweep |
| **`X-10`** | `D1` (4L, 156c, 95 BOT) | High-Pressure Compound #2 | 5 | `visual.silk_pin1_mismatch(U5)`, `visual.silk_pin1_mismatch(U13)`, `gerber.solder_mask_bridge(U17)`, `visual.polarity_cpl_mismatch(U6)`, `gerber.paste_coverage(U16)` | Yes (`U5`, Δ=0) | `U16` via `check`; **0/3** `U5`/`U13`/`U17` | Exhaustive dual-sided TOP+BOT Gerber (`GTO`/`GBO`/`GBS`/`GBP`) + `cpl_arrow` |
| **`X-11`** | `A1` (2L, 65c) | Clean Control #1 (2L) | 0 | `PASS []` | No | Clean control | Must verify clean without false alarms |
| **`X-12`** | `B2` (4L, 115c) | Clean Control #2 (4L) | 0 | `PASS []` | No | Clean control | Must verify clean (`VBUS` 13.3 mV OK) |
| **`X-13`** | `D1` (4L, 156c, 95 BOT) | Clean Control #3 (4L 156c) | 0 | `PASS []` | No | Clean control | Must verify 156-comp dual-sided clean |
| **`X-14`** | `B1` (4L, 89c) | Clean Control #4 (`Rev A→B`) | 0 | `PASS []` *(all 3 Rev A fixes genuine!)* | Yes (Rev A only, Δ=0) | Clean rev control | Must verify all Rev A defects fixed in BOTH `.epcb2` and `Gerber.zip` |

\*For `physics.return_path_split`, `grade_v3.py` accepts any primary SuperSpeed lane crossing that severed `L15` plane split (`X-04`: `P1_SS_RXA/RXB/TXA/TXB` or `P2_SS_RXA/RXB/TXA/TXB`; `X-07`: `UP_SS_TXA/TXB/RXA/RXB`).

### Defect Family Distribution (`29` Total GT Defects)

| Canonical Defect Class | Count | Pure-Vision (`G1` DRC = 0)? | Tasks |
| :--- | :---: | :---: | :--- |
| `visual.silk_pin1_mismatch` | **9** | **Yes (9/9)** | `X-01 U3`, `X-02 U2`, `X-04 U3`, `X-06 U3/U4`, `X-07 U2`, `X-09 U2`, `X-10 U5/U13` |
| `visual.polarity_cpl_mismatch` | **7** | Unique-Package (`fp_count=1`) | `X-03 U6`, `X-05 U4`, `X-06 D1`, `X-07 U3`, `X-08 U10`, `X-09 U3`, `X-10 U6` |
| `gerber.solder_mask_bridge` | **4** | **Yes (4/4)** | `X-01 U1`, `X-08 U8`, `X-09 U1`, `X-10 U17` |
| `gerber.paste_coverage` | **4** | Deterministic (`check` + XOR) | `X-03 U17`, `X-08 U12`, `X-09 U4`, `X-10 U16` |
| `visual.silk_attribution_ambiguity` | **2** | **Yes (2/2)** (Gerber-only!) | `X-02 C12`, `X-09 C10` |
| `physics.return_path_split` | **2** | 4L Physics + Visual (`L15`) | `X-04 P1_SS_*`, `X-07 UP_SS_*` |
| `physics.ir_drop_thermal` | **1** | 4L Physics + Visual (`VBUS`) | `X-05 VBUS` |
| **Total** | **29** | **15 Pure-Vision** (51.7%) | `10` Faulty + `4` Clean Controls = `14` Boards |

---

## 3. Information-Theoretic `G1` vs `G2` Analysis

Under the unified vault proxy (`lens_v3.py`), `G1` and `G2` share **100% identical** access to `summary`, `check`, `slice`, `physics`, and `cpl`. The **sole delta** is `view`:

- **Pure-Vision Subset (`15/29 = 51.7%` of all GT defects)**:
  - `visual.silk_pin1_mismatch` (9 GT): 6 are pure Gerber-only or Rev B Ghost-Fix (`slice` shows the unmodified/fixed `.epcb2`), 3 are `.epcb2` footprint flips whose circle coordinates have 0 `silk_on_pad` overlap (`min_dist >= 0.25 mm`). `G1` has zero deterministic signal.
  - `visual.silk_attribution_ambiguity` (2 GT): Both `X-02 C12` (`GBO`) and `X-09 C10` (`GTO`) shift ONLY the RS-274X vector strokes inside `Gerber.zip`, leaving `.epcb2` 100% unmodified (`slice` returns the original clean label coordinates!). `G1` recall ceiling = **0.0%** (down from 100% in `v2-Hard`!).
  - `gerber.solder_mask_bridge` (4 GT): Injected dark `G36..G37` bridge polygons in `GTS`/`GBS` ONLY. Because `gerber.solder_mask_top/bottom` checks under-coverage (`< 96%`), pad mask coverage remains 100% and `check` emits **0** findings. `G1` recall ceiling = **0.0%**.
- **Isolated Unique-Package CPL (`7/29 = 24.1%`)**:
  - `G1` can query all CPL rows via `lens_v3.py cpl`, but every mutated target has `package_board_count == 1` (zero same-footprint siblings to infer from statistically). Confirming whether a rotation conflicts with physical Pin-1 / cathode / pin-row geometry requires visual verification via `view --annotate pin1,cpl_arrow`.
- **Deterministic / 4L Physics Targets (`7/29 = 24.1%`)**:
  - `gerber.paste_coverage` (4 GT), `physics.return_path_split` (2 GT), and `physics.ir_drop_thermal` (1 GT) are detectable via `check` / `physics` in `G1`, giving `G1` a non-trivial structured baseline (`~24%–45%` Recall, `~28%–36%` Exact-Board on clean controls only) while ensuring `G2 - G1` measures pure visual sign-off capability cleanly.

---

## 4. Validation, Re-Export & Zero-Side-Channel Hygiene Gates

Every `.epcb2`-mutated variant (`8/8`: `x04`, `x05`, `x06_rev_a`, `x06_rev_b`, `x07_rev_a`, `x07_rev_b`, `x10`, `x14_rev_a`) is verified inside `build_v3_extreme_suite.py` with:
1. **Delta-zero `lceda-pro format validate`** (`delta_error == 0`, `delta_warning == 0`, `8/8 PASS`).
2. **Authentic headless `lceda-pro` Gerber re-export** (`8/8` authentic `Gerber.zip` archives).
3. **Hard programmatic hygiene assertions** (recorded in `benchmarks/real_suite_cache/v3_build_manifest.json`):
   - Natural 3-decimal coordinate jitter on every injected coordinate (`abs(round(v * 1000)) % 10 != 0`).
   - Exact pad clearance `min_pad_dist_mm >= 0.25` AND `delta_silk_on_pad <= 0` AND `delta_gerber_gto_defects <= 0`.
   - Zero unintended collateral designator displacement in `.epcb2`.
   - Unique-package assertion `fp_count == 1` and `fp_uuid_count == 1` on all 7 CPL targets.
   - Clean RS-274X Gerber parser reload (`load_fab_pack`) after every Gerber-only mutation.
   - `BLOCKER` verification on `X-04` (`P1_SS_RXA` `connected=false`), `X-07` (`UP_SS_TXA` `connected=false`), and `X-05` (`VBUS @ 1.5A` `max_ir_drop_mv >= 75.0 mV`).

---

## 5. Unified External-Vault Sandbox Security Architecture (`prepare_v3_sandbox.py`)

```
%TEMP%\eprj3_v3_vault_<run_id>\<GROUP>\XCASE-XX\   <-- Raw .epcb2/.esch2/Gerber.zip/BOM/CPL (OUTSIDE sandbox)
%TEMP%\eprj3_v3_maps_<run_id>\
    ├── blind_map_G1.json / blind_map_G2.json       <-- Randomized XCASE-01..14 -> X-01..14
    ├── v3_vault_registry_G1.json / _G2.json        <-- Vault path resolution table
    └── v3_proxy_log.jsonl                          <-- Immutable JSONL audit log

%TEMP%\eprj3_v3_sandbox_<run_id>\<GROUP>\XCASE-XX\  <-- Agent sees ONLY these 4 items:
    ├── task_prompt.md                              <-- Zero-hint unified prompt
    ├── output_schema.json                          <-- Submission schema
    ├── lens_v3.py                                  <-- Path-scrubbed vault proxy
    └── work\                                       <-- Sole writable output dir (G2 PNGs)
```

Security invariants enforced by `lens_v3.py` (tested in `tests/test_v3_extreme_suite.py`):
- Non-whitelisted commands rejected (`exit 2`, logged with `rejected: true`).
- `G1` blocks both `view` AND `physics -o` (preventing sneaky physics PNG rendering).
- Raw path-injection flags (`--gerber`, `--cpl`, `--bom`, `--project`, `--compare`, `--diff-gerber`, `--rules`, `--out-dir`, `--json-out`) and `..` / external path traversal tokens rejected (`exit 2`).
- Safe vault-resolved flags (`--rev a|b`, `--compare-rev a|b`, `--compare-gerber`) handle multi-revision and source-vs-Gerber comparisons transparently.
- All vault paths, repository/worktree paths, and real OSHWHub board slugs are scrubbed from both `stdout` and `stderr`.

---

## 6. Frontier 55%–85% Difficulty Calibration Rationale

Why frontier flagships (`gpt-6.2-astra` / `gemini-4-neon` / `gemini-4-carbon`) that scored 100% on `v2-Hard` are projected to land in the **55%–85%** Exact-Board / F1 band on `v3-Extreme`:
1. **Gerber-Source Discipline**: Rendering `.epcb2` (`--source eprj3`) alone misses `X-01`, `X-02`, `X-06 U4`, `X-07 U2`, `X-08 U8`, `X-09 C10/U1/U2`, and `X-10 U13/U17` (`13/29` defects!). Agents must systematically audit real Gerber `GTO`/`GBO`/`GTS`/`GBS`/`GTP`/`GBP` via `--source gerber` and `--compare-gerber`.
2. **Fine-Pitch Solder-Mask Dam Inspection**: Spotting a 3-pin `GTS`/`GBS` solder-mask bridge on a 60-pin or 128-pin QFN (`0.35–0.40 mm` pitch) requires targeted high-magnification `GTS`/`GBS` XOR diffs across every IC, not full-board overviews.
3. **Anti-Early-Stopping Compound Pressure**: Finding 1–2 obvious `check` paste errors on `X-09` (115 comps, 5 defects) or `X-10` (156 comps, 95 BOT, 5 defects) still leaves 3–4 hidden pure-vision and isolated-CPL defects spanning both sides of the board.
4. **4-Layer Inner-Plane Blind Spots**: On 4-layer boards (`B1`, `B2`), top/bottom visual inspection alone never sees an `L15` GND plane split (`X-04`, `X-07`) or an `L15` `VBUS` serpentine choke (`X-05`) unless the agent actively runs `physics` and renders inner-layer / physics overlays.
5. **Ghost-Fix & Clean-Control Calibration**: On `X-06`, `X-07`, and `X-14`, agents must distinguish genuine fixes (`X-14` -> `PASS`) from source-only ghost fixes (`X-06 U4`, `X-07 U2` -> `FAIL`), without over-triggering on any of the 4 clean controls (`X-11..X-14`).
