# `eprj3-lens-bench` 真实开源板卡 24 题人工审阅清单（待过目批准后开测）

> **状态**：已完成 5 块真实开源板卡的本地 `lceda-pro` 转换、真光绘/BOM/CPL 导出、原生 DRC 基线审计、24 题构建与全部 `T3-V` / `T3-N` 显微镜审查图渲染。**尚未启动任何跨模型评测，等待人工逐题审阅确认。**

---

## 一、5 块真实开源板卡原生 DRC 与 `eprj3-lens` 基线汇总

| 编号 | 真实板卡（协议） | 目标 PCB | 层数 / 器件（底层） | 原生 `lceda-pro` DRC | 是否允许做 T3-N 局部负样本 |
|---|---|---|---|---|---|
| **A1** | [立创·ColorEasyPico2开发板](https://oshwhub.com/li-chuang-kai-fa-ban/li-chuang-coloreasypico2-kai-fa-ban) (`GPL-3.0`) | `PCB1_V1.0.4` | 2L / 65 (6 底面) | 0 条 | ✅ 仅限三方核实局部 |
| **B1** | [USB3.0 PDHUB，Type-C 100W反向快充](https://oshwhub.com/fikasgroup/usb3-0-pdhub-ch634w6g) (`Public Domain`) | `PCB1` | 4L / 89 (56 底面) | 1 条 (Netlist Error) | ✅ 仅限三方核实局部 |
| **B2** | [USB3.0逻辑分析仪-16通道200MHz-CH32H417版](https://oshwhub.com/q2h2/project_bszkxrnf) (`GPL-3.0`) | `PCB-pre2v0` | 4L / 115 (31 底面) | 1 条 (Netlist Error) | ✅ 仅限三方核实局部 |
| **C1** | [200W数字升降压电源](https://oshwhub.com/eda_ydaolrocl/200w-digital-buck-boost-power-su) (`GPL-3.0`) | `功率板` | 4L / 93 (39 底面) | 3 条 (Netlist Error, Safe Spacing) | ❌ 严禁（含 2 处板边安全间距 DRC） |
| **D1** | [立创·黄山派SF32LB52开发板](https://oshwhub.com/li-chuang-kai-fa-ban/li-chuang-huang-shan-pai-sf32lb52-kai-fa-ban-v1-2) (`GPL-3.0`) | `黄山派核心板_PCB_V1.2` | 4L / 156 (95 底面) | 0 条 | ✅ 仅限三方核实局部 |

---

## 二、本次实板审计暴露并当场修复的 5 处 `eprj3-lens` 真实工程 Bug

1. **PCB `CANVAS.originX / originY` 原点偏移对齐**（`src/eprj3_lens/parsers/eprj3.py`）：D1 黄山派核心板 PCB 原点为 `(5, -5) mil`，EasyEDA Pro 导出的 Gerber 与 CPL 均减去画布原点；修复后 D1 源码-真光绘误差由 **954 条清零为 0 条锡膏/阻焊误报**。
2. **底层器件镜像轴修正（`mirror_y_then_rot`）**（`src/eprj3_lens/parsers/eprj3.py`）：在 B1（56 颗）、C1（39 颗）、D1（94 颗）共 **189 颗真实底层器件**上逐一与实导 CPL `Pad X/Y` 对照，确认 EasyEDA Pro 底层封装按局部 Y 轴镜像后顺时针/逆时针旋转；修复后 189 颗真实底层器件中位误差由 `1.50 mm` 降至 **`0.0002 mm`（0.2 µm）**，B1/C1/D1 底层 `GBS`/`GTS` 误报全部清零。
3. **4 层板内层铜皮 Gerber（`.G1`/`.G2`/`.G3`/`.G4`）解析与渲染**（`parsers/gerber.py`、`renderer/presets.py`、`renderer/raster.py`）：补齐 `Gerber_InnerLayer1.G1` / `Gerber_InnerLayer2.G2` 角色识别与 `L15`/`L16` 自由叠层渲染。
4. **4 层板内层参考地自动选择**（`physics/return_path.py`）：在存在 `L15`/`L16` 内层铜皮时优先选择主参考地内层（如 D1 `GND2/L15`、B1 `GND/L15`），不再被底层零星 GND 铜块误导。
5. **EasyEDA Pro 官方 `_Via.DRL` 伴生钻孔文件兼容**（`parsers/excellon.py`）：识别 EasyEDA Pro 一键导出自带的 `Drill_PTH_Through.DRL` + `Drill_PTH_Through_Via.DRL` 正常组合（0 误报），同时保留对真实冗余旧钻孔（如 `Drill_PTH_Duplicate_Old.DRL`）的 100% 拦截。

---

## 三、24 题真实板卡基准逐题审查表

| 题号 | 分层 | 板卡 | 作用域 | 是否突变 | 期望判定 | 真值要点 | 本地审图路径（`.gitignored`） |
|---|---|---|---|---|---|---|---|
| `R-T1-01` | **T1** | **A1** | Board summary + U1 (RP2350A) | 否（None (original mass-produced board)） | `PASS` | `{"component_count": 65, "bottom_component_count": 6, "u1_pad_count": 61, "u1_angle_deg": 90}` | — |
| `R-T1-02` | **T1** | **B1** | 4L stackup + bottom U2 (CH211D) | 否（None (original 4-layer board)） | `PASS` | `{"component_count": 89, "bottom_component_count": 56, "u2_side": "BOTTOM", "u2_pad_count": 21}` | — |
| `R-T1-03` | **T1** | **C1** | Net OUT at 9.0 A (1oz vs 2oz FR4) | 否（None (original 4-layer 200W power stage)） | `PASS` | `{"ir_drop_1oz_mv": 6.248, "delta_t_1oz_c": 5.97, "ir_drop_2oz_mv": 3.599, "delta_t_2oz_c": 4...` | — |
| `R-T1-04` | **T1** | **C1** | Net VBUS at 5.0 A (1oz vs 2oz FR4) | 否（None (original 4-layer 200W power stage)） | `FAIL` | `{"ir_drop_1oz_mv": 23.881, "delta_t_1oz_c": 117.47, "delta_t_2oz_c": 92.64, "severity_1oz": ...` | — |
| `R-T1-05` | **T1** | **D1** | Net VSYS at 1.0 A (1oz vs 2oz FR4) | 否（None (original mass-produced SF32LB52 board)） | `FAIL` | `{"delta_t_1oz_c": 33.96, "delta_t_2oz_c": 11.07, "severity_1oz": "BLOCKER", "severity_2oz": ...` | — |
| `R-T1-06` | **T1** | **B2** | U1 (QFN-128) + Net 3V3 at 0.8 A | 否（None (original 4-layer 200MHz LA board)） | `PASS` | `{"u1_pad_count": 129, "u1_angle_deg": 90, "ir_drop_1oz_mv": 26.19, "delta_t_1oz_c": 8.03}` | — |
| `R-T2-01` | **T2** | **B1** | Nets VIN (5A) & VDD33 (0.8A) copper upgrade evaluation | 否（None (original 4-layer USB3.0 PDHUB)） | `FAIL` | `{"vdd33_severity_1oz": "WARN", "vdd33_severity_2oz": "OK", "vdd33_drop_1oz_mv": 67.241, "vin...` | — |
| `R-T2-02` | **T2** | **B2** | All IC-capacitor decoupling loops on net 3V3 | 否（None (original 4-layer 200MHz LA board)） | `FAIL` | `{"total_decoupling_loops": 79, "worst_3v3_ic": "U4", "worst_3v3_cap": "C22", "worst_3v3_loop...` | — |
| `R-T2-03` | **T2** | **D1** | Signal PA_39_I2C3_SDA over inner GND (L15) + bottom U5/U6 | 否（None (original mass-produced SF32LB52 board)） | `FAIL` | `{"reference_layer_id": 15, "signal_length_mm": 20.16, "split_count": 2, "u5_device_name": "C...` | — |
| `R-T2-04` | **T2** | **C1** | Bottom-side MOSFET bank Q1..Q8 (L2) + Q8 pin 9 drain pad thermal via array | 否（None (original 200W power stage; drain-pad thermal via array is intentional practice, PASS)） | `PASS` | `{"bottom_mosfet_count": 8, "mosfets_90deg": ["Q2", "Q3", "Q6", "Q7"], "mosfets_270deg": ["Q1...` | — |
| `R-T2-05` | **T2** | **A1** | Component U3 (ME6217C33M5G) + Excellon drill package | 是（Injected native-ID VIA inside U3.1 non-EPAD pad (re-exported Gerber) + added neutral duplicate Drill_PTH_Through_v1.DRL (delta-zero validate PASS)） | `FAIL` | `{"u3_has_via_in_pad": true, "u3_violated_pin": "1", "has_duplicate_drill": true}` | — |
| `R-T2-06` | **T2** | **A1** | RULE.SOLDER top pad expansion + right-edge (x > 50 mm) Gerber GTO protrusion on A1 | 是（Set A1 RULE.SOLDER padTopExpan=0 ONLY (padBotExpan untouched; re-exported Gerber) + injected 1.8mm right-edge GTO stroke (base A1 has 0 right-edge protrusions; delta-zero validate PASS)） | `FAIL` | `{"rule_solder_pad_top_mm": 0.0, "has_right_edge_gto_protrusion": true, "right_edge_gto_protr...` | — |
| `R-T3V-01` | **T3-V** | **D1** | Bottom-side ICs U5 (CH340N) & U6 (NS4150B) | 是（Flipped U5 footprint silkscreen Pin-1 dot & U-notch 180 deg across 黄山派核心板_PCB_V1.2.epcb2, DEBUG.esch2 + re-exported Gerber.zip; CPL untouched, 0 DRC, delta-zero validate PASS） | `FAIL` | `{"mismatched_component": "U5", "defect_type": "SILK_PIN1_MISMATCH", "is_region_clean": false}` | `benchmarks/real_suite_cache/audit_gallery/R-T3V-01.png` |
| `R-T3V-02` | **T3-V** | **C1** | Bottom-side MOSFET bank Q1..Q8 (focus Q4 & Q8 on L2) | 是（Mutated bottom MOSFET Q8 CPL rotation by +90 deg (270.0 -> 0.0); identical-footprint Q4/Q6/Q7 unchanged） | `FAIL` | `{"mismatched_component": "Q8", "cpl_rotation_error_deg": 90, "is_region_clean": false}` | `benchmarks/real_suite_cache/audit_gallery/R-T3V-02.png` |
| `R-T3V-03` | **T3-V** | **B1** | Bottom-side ICs U2 (CH211D) & U3 (ETA2807) | 是（Moved U2 QFN-20 footprint silkscreen Pin-1 circle dot to opposite diagonal corner across PCB1.epcb2, P1.esch2 + re-exported Gerber.zip; CPL untouched, 0 DRC, delta-zero validate PASS） | `FAIL` | `{"mismatched_component": "U2", "defect_type": "SILK_PIN1_MISMATCH", "is_region_clean": false}` | `benchmarks/real_suite_cache/audit_gallery/R-T3V-03.png` |
| `R-T3V-04` | **T3-V** | **B1** | Dense 0402 resistor pair R1 & R2 (x:62.5..68.0, y:13.2..18.8) | 是（Moved R1 visible yellow silkscreen directly left of R2 (63.43, 15.74) and placed R2 label directly above R2 body (65.30, 16.82; 4x closer to R2 than R16) + re-exported Gerber.zip; 0 pad overlap, delta-zero validate PASS） | `FAIL` | `{"ambiguous_designator": "R1", "adjacent_component": "R2", "is_region_clean": false}` | `benchmarks/real_suite_cache/audit_gallery/R-T3V-04.png` |
| `R-T3V-05` | **T3-V** | **B2** | Top SMD components U4 (GS8626-SR) & X1 (25MHz) | 是（Removed 8 Gerber GTP paste flashes on U4 pads inside real Gerber.zip; X1 left untouched (intentional source-vs-Gerber defect)） | `FAIL` | `{"u4_paste_state": "MISSING_ZERO_PASTE", "x1_paste_state": "CLEAN_MATCH", "is_region_clean":...` | `benchmarks/real_suite_cache/audit_gallery/R-T3V-05.png` |
| `R-T3V-06` | **T3-V** | **A1** | 0402 capacitor pair C12 & C13 (rev_a vs rev_b) | 是（rev_a injected native-ID vias on C12.1 & C13.1; rev_b removed via on C12.1, left C13.1 unfixed (both re-exported Gerber.zip + delta-zero validate PASS)） | `FAIL` | `{"fixed_components": ["C12"], "unfixed_component": "C13", "both_fixed": false}` | `benchmarks/real_suite_cache/audit_gallery/R-T3V-06.png` |
| `R-T3V-07` | **T3-V** | **B1** | 0402 resistor pair R3 & R4 (rev_a vs rev_b) | 是（rev_a injected native-ID vias on R3.1 & R4.1; rev_b removed via on R3.1, left R4.1 unfixed (both re-exported Gerber.zip + delta-zero validate PASS)） | `FAIL` | `{"fixed_components": ["R3"], "unfixed_component": "R4", "both_fixed": false}` | `benchmarks/real_suite_cache/audit_gallery/R-T3V-07.png` |
| `R-T3N-01` | **T3-N** | **A1** | Top components U3 & X1 ONLY (tri-verified 0 native DRC + 0 eprj3-lens findings) | 否（None (S-tier mass-produced board, locally verified clean)） | `PASS` | `{"mismatched_component": "NONE", "scoped_error_count": 0, "is_region_clean": true}` | `benchmarks/real_suite_cache/audit_gallery/R-T3N-01.png` |
| `R-T3N-02` | **T3-N** | **B1** | Bottom components U2 & U3 ONLY (tri-verified 0 native DRC + 0 eprj3-lens findings) | 否（None (S-tier 4-layer board, locally verified clean)） | `PASS` | `{"mismatched_component": "NONE", "defect_type": "NONE", "is_region_clean": true}` | `benchmarks/real_suite_cache/audit_gallery/R-T3N-02.png` |
| `R-T3N-03` | **T3-N** | **B2** | Top components U4 & X1 ONLY (tri-verified 0 native DRC + 0 eprj3-lens findings) | 否（None (S-tier 4-layer board, locally verified clean)） | `PASS` | `{"u4_paste_state": "CLEAN_MATCH", "x1_paste_state": "CLEAN_MATCH", "is_region_clean": true}` | `benchmarks/real_suite_cache/audit_gallery/R-T3N-03.png` |
| `R-T3N-04` | **T3-N** | **D1** | Bottom components U5 & U6 ONLY (tri-verified 0 native DRC + 0 eprj3-lens findings) | 否（None (S-tier mass-produced 4-layer board, locally verified clean)） | `PASS` | `{"mismatched_component": "NONE", "defect_type": "NONE", "is_region_clean": true}` | `benchmarks/real_suite_cache/audit_gallery/R-T3N-04.png` |
| `R-T3N-05` | **T3-N** | **A1** | 0402 capacitor pair C12 & C13 (rev_a vs clean rev_b) | 否（Clean control pair: rev_a had injected vias on C12.1 & C13.1 (re-exported Gerber); rev_b is the clean original board where BOTH are fixed） | `PASS` | `{"fixed_components": ["C12", "C13"], "unfixed_component": "NONE", "both_fixed": true}` | `benchmarks/real_suite_cache/audit_gallery/R-T3N-05.png` |

---

## 四、`.epcb2` 突变变体 `lceda-pro format validate` 零回归校验 & 真光绘重导记录

- `rm01_a1_via_in_pad_u3`: **PASS [delta_zero] (2/2, +0 err, +0 warn)** | Gerber 重导: `237,222 B`
- `rm02_a1_rule_top_zero_and_right_gto`: **PASS [delta_zero] (2/2, +0 err, +0 warn)** | Gerber 重导: `237,170 B`
- `rm03_d1_u5_bot_silk_pin1_flipped`: **PASS [delta_zero] (12/12, +0 err, +0 warn)** | Gerber 重导: `354,308 B`
- `rm05_b1_u2_bot_silk_pin1_opposite`: **PASS [delta_zero] (2/2, +0 err, +0 warn)** | Gerber 重导: `238,332 B`
- `rm06_b1_0402_silk_ambiguity`: **PASS [delta_zero] (2/2, +0 err, +0 warn)** | Gerber 重导: `238,332 B`
- `rm08_a1_onion_rev_a`: **PASS [delta_zero] (2/2, +0 err, +0 warn)** | Gerber 重导: `239,959 B`
- `rm08_a1_onion_rev_b`: **PASS [delta_zero] (2/2, +0 err, +0 warn)** | Gerber 重导: `237,229 B`
- `rm09_b1_onion_rev_a`: **PASS [delta_zero] (2/2, +0 err, +0 warn)** | Gerber 重导: `241,236 B`
- `rm09_b1_onion_rev_b`: **PASS [delta_zero] (2/2, +0 err, +0 warn)** | Gerber 重导: `238,337 B`
