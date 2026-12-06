# `eprj3-lens` — 纯只读、可自由组合的 `.eprj3` 视觉显微镜、规则引擎与 2D 物理场统一底座

> **#嘉立创EDA AI生态热身赛** · 精准覆盖 **工具生态赛道 #7（制造几何反向提取与生产包全等价核验引擎）+ #9（大规模硬件工程语义图底座与按需空间切片）+ B.6（2D 准静态物理场求解与热像仪视觉分析）**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Read-Only](https://img.shields.io/badge/Mode-100%25%20Pure%20Read--Only-0969DA)](#核心设计哲学)
[![Format Validated](https://img.shields.io/badge/lceda--pro%20format%20validate-PASS%20(10%2F10)-2EA043)](#四4-个自包含开源案例一键复现)
[![Pytest](https://img.shields.io/badge/pytest-8%2F8%20PASS-2EA043)](tests/test_eprj3_lens.py)
[![MCP stdio](https://img.shields.io/badge/MCP-6%20Read--Only%20Tools-8A2BE2)](src/eprj3_lens/mcp_server.py)

---

## 核心设计哲学

在多轮真实高密硬件板实战复盘后，`eprj3-lens` 确立并贯彻三条不可动摇的工程底线：

1. **100% 纯只读、零副作用**：彻底杜绝静默改写 `.epcb2`/`.esch2` 的黑盒自动修改；工具只提供确定性的几何、光绘、文件与物理事实。改板决策始终交给工程师或上层编码 Agent 显式完成，再用双源 `onion_diff` / `side_by_side` 与 `check` 闭环核验。
2. **零隐式猜测**：不做不可靠的启发式"猜意图"；所有报错、高亮、标注与指标均来自精确的图元几何、`.epcb2` `RULE` 设计规则块、真实 RS-274X Gerber/Excellon 矢量解析与 2D 稀疏矩阵物理求解。
3. **少原语、强组合、彻底解耦**：
   - **视觉原语自由组合**：像显微镜一样自由叠加任意图层与透明度（`--layers`）、一键底面镜像翻转（`--flip`）、网格/鹰眼/净空光环/纯事实标注（`--grid` / `--minimap` / `--halo` / `--annotate`），并原生统一支持 `.eprj3`、真 Gerber 及双源 `side_by_side` / `onion_diff` 对比；
   - **ESLint + pytest 风格可扩展规则框架**：`universal` 默认 Profile 绝不混入 FPC 补强等板型特例；工艺阈值下沉到可插拔 YAML Profile（`universal` / `jlc-2l-std` / `jlc-4l-std` / `jlc-fpc`）；项目专属规范通过 `--rules ./my_checks.py` 以 15 行 Python 插件外挂；
   - **工程审板策略下沉到 Skill**：完整审板 Playbook 沉淀于 [`skills/eprj3-lens/SKILL.md`](skills/eprj3-lens/SKILL.md)，工具代码只保留客观通用原语。

---

## 立项目标验收表

| 验收维度 | 完成状态 | 一键复现命令 | 实测结果 |
|---|---|---|---|
| **1. 自由组合视觉显微镜与离线交互 Workbench** | ✅ 已完成 | `eprj3-lens view <proj> --layers "GTL:0.9,GTS:0.55,GTP:0.75,GTO:0.95,DRL:1.0" --grid 0.5 --minimap --halo "pad:+0.15:#00d9ff" --annotate "pin1,pin_num,cpl_arrow,gto_strokes" -o out.png`<br>`eprj3-lens view <proj> --preset bottom_check --flip -o bot.png`<br>`eprj3-lens workbench <proj> --gerber fab/Gerber.zip --compare <other> -o workbench.html` | 纯离线 **46–165 ms** 出图；支持任意图层透明度、底面镜像翻转（`BOTTOM VIEW (MIRRORED)`）、三源统一与 `side_by_side` / `onion_diff` 对比；单文件 HTML5 工作台支持 19 层滑块、镜像、标注与可拖拽卷帘（见 `docs/images/view8a–8d` 与 `docs/*.html`） |
| **2. 统一 mm 空间查询与纯只读 2D 物理分析** | ✅ 已完成 | `eprj3-lens summary <proj>`<br>`eprj3-lens slice <proj> --focus U1 --margin 2.0`<br>`eprj3-lens physics ir-drop <proj> --net VBUS --current 2.0 --copper 1oz -o ir.png`<br>`eprj3-lens physics return-path <proj> --signal CLK_100M --ref GND -o rp.png`<br>`eprj3-lens physics decoupling <proj>` | 全栈统一毫米 Y-up `BoardModel`（含 `.epcb2` `RULE` 块解析与 Shapely STRtree 索引）；Case 4 `before` vs `redesigned` 100% 纯只读复算：`75.0 mV / ΔT=82.4°C [BLOCKER]` → **`21.5 mV / ΔT=4.0°C [OK]`**，`1 split / 1.13x` → **`0 splits / 0.93x [OK]`**（12–18 ms 求解） |
| **3. ESLint / pytest 式可扩展规则框架** | ✅ 已完成 | `eprj3-lens check --list-rules`<br>`eprj3-lens check <proj> --profile universal --gerber fab/Gerber.zip`<br>`eprj3-lens check <proj> --profile jlc-fpc --rules examples/custom_rules_demo.py` | 4 大只读 Fixture（`board`/`spatial`/`fab`/`physics`）+ `@rule` 装饰器 + **17 条内置规则** + **4 个 YAML Profile**（默认 `universal` 零 FPC 污染）；补齐过孔咬盘、`GBS` 背面阻焊、`GTO` 矢量丝印与 `RULE.SOLDER` 零扩窗 4 类确定性盲区 |
| **4. CLI / MCP / Python SDK 与独立 `SKILL.md`** | ✅ 已完成 | `eprj3-lens --help`<br>`eprj3-lens --mcp stdio`<br>`python -c "import eprj3_lens; from eprj3_lens.rules import run_checks, rule"` | 完整 CLI（`summary`/`slice`/`view`/`check`/`verify`/`workbench`/`physics`）、**6 工具纯只读原生 stdio MCP**、可导入 Python SDK；解耦审板 Playbook 沉淀于 [`skills/eprj3-lens/SKILL.md`](skills/eprj3-lens/SKILL.md)（同步根目录 [`SKILL.md`](SKILL.md)） |
| **5. ≥4 个 `format validate` 公开案例与百器件真板只读压测** | ✅ 已完成 | `pytest -v`<br>`lceda-pro format validate --file examples/.../*.epcb2` | **4 组开源案例共 10/10 `.epcb2`/`.esch2` 全部通过 `lceda-pro format validate`**；`pytest -v` **8/8 PASS**；真实 **101 器件 / 14,329 行 `.epcb2` 复杂高密板**只读压测 0 崩溃（`234.2 ms` 解析，`universal` 零 FPC 污染、`jlc-fpc` 精准检出 3 器件 + 10 过孔补强净空，零私有数据入库） |
| **6. 后续多模型视觉审查 Benchmark 计划** | 🗓️ 规划中 | 待基于本仓库 Case 1–4 及扩充变体集构建公开评测脚本 | 计划对比多模态模型在「无工具纯文本 vs 桌面整板糊图 vs `eprj3-lens` 自由组合显微镜 + 规则引擎」三组条件下的缺陷召回率、误报率与 Token 消耗 |

---

## 一、实测真图：自由组合显微镜 + 源码/真光绘对比 + 2D 物理热像仪

以下全部高清图片均由本仓库 100% 原创开源案例经 `eprj3-lens` **纯离线渲染（46–165 ms，无需打开桌面 GUI）** 生成：

### 1. 自由组合视觉显微镜与三源对比（全新原语）

| 自由透明度叠层 + `0.5mm` 网格 + Minimap + `+0.15mm` 焊盘光环 + Pin-1 / CPL 朝向 + 真 `GTO` 丝印 | 底面真实视角 `--flip`（`BOTTOM VIEW (MIRRORED)` + 镜像标尺 + `GBL/GBS` + 板框 `-0.5mm` 警戒光环） |
|---|---|
| ![Composable Microscope View](docs/images/view8a_composable_minimap_grid_halo_pin1_cpl.png) | ![Bottom Mirrored Flip View](docs/images/view8b_bottom_view_mirrored_flip.png) |

| 双源同框并排对比 `--compare-mode side_by_side`（左 `.epcb2` 四格锡膏 vs 右真光绘幽灵复活实心锡膏） | 改版前后洋葱皮差分 `--compare-mode onion_diff`（Case 4 `before` vs `redesigned`，`IoU=82.6%`，绿=重合，琥珀=加宽铜皮与并联过孔） |
|---|---|
| ![Source vs Gerber Side by Side](docs/images/view8c_source_vs_gerber_side_by_side.png) | ![Case 4 Before vs Redesigned Onion Diff](docs/images/view8d_case4_before_vs_redesigned_onion_diff.png) |

### 2. 经典制造显微镜视图（Case 1 – Case 3）

| `smt_stencil` 抓出 `layerId=9 (GTA)` 错层变 0% 锡膏 | 源码 vs 真光绘 `GTP` XOR 抓出 `.esch2` 幽灵回灌 (`IoU=77.8%`) |
|---|---|
| ![SMT Stencil Wrong Layer L9 Trap](docs/images/view1_case1_u2_wrong_layer_smt_stencil.png) | ![Case 1 Ghost Writeback XOR](docs/images/view5_case1_u1_ghost_writeback_xor.png) |

| 单网高亮压暗其余铜皮 (`--highlight-nets VBUS,SPI_CLK`) | 地平面连通域荧光分色 (`--color-by-island GND`，3 孤岛 + `0.20mm` 细颈) |
|---|---|
| ![Net Highlight VBUS SPI_CLK](docs/images/view2_case2_net_highlight_vbus_spiclk.png) | ![GND 3 Islands Fluorescent](docs/images/view3_case2_gnd_3islands_fluorescent.png) |

| FPC 补强硬边 `0.8 mm` 警戒带（仅在 `jlc-fpc` Profile 启用） | 丝印压盘高倍显微镜 (`silk_check --focus U1 --scale 150`) |
|---|---|
| ![FPC Stiffener Danger Zone](docs/images/view4a_case2_fpc_stiffener_danger.png) | ![Silkscreen Check U1](docs/images/view4b_case2_u1_silk_check_microscope.png) |

> 洁净量产板对照（Case 3）：源码四格 EPAD 锡膏与真光绘 `GTP` 像素级 100% 等价（`IoU = 100.0%`，`0.00 mm²` 偏差）：
> ![Case 3 Clean XOR Pass](docs/images/view5b_case3_u1_clean_xor_pass.png)

### 3. 2D 准静态物理热像仪 & 测地回流（Case 4 静态改版对照，100% 纯只读）

| `before` 改版前：`0.25mm` 窄颈 + 单 `0.20mm` 过孔 (`75.0 mV`, `ΔT=82.4°C`, `BLOCKER`) | `redesigned` 改版后：`1.4mm` 宽母线 + 3 联 `0.30mm` 过孔 (`21.5 mV`, `ΔT=4.0°C`, `OK`!) |
|---|---|
| ![Case 4 IR-Drop Before](docs/images/view7a_case4_ir_drop_before.png) | ![Case 4 IR-Drop Redesigned](docs/images/view7c_case4_ir_drop_redesigned.png) |

> **`--overlay return_path`**：底层 `GND` 铜皮与 `4.16 mm` 分割槽上，青色 `CLK_100M` 跨槽标红，琥珀色虚线精准绘制 **8 邻域 Dijkstra 测地回流绕行路径**（`before`：`1 split / 1.13x` → `redesigned` 搭接连续地平面后：**`0 splits / 0.93x [OK]`**）：
> ![Case 4 Return Path Split Detour](docs/images/view7b_case4_return_path_split.png)

### 4. 升级版离线单文件交互式 HTML5 工作台
零外部依赖，浏览器离线直接打开，现已支持 **19 层独立透明度滑块、一键水平镜像翻转（快捷键 `M`）、Pin-1/位号/丝印标注开关、双源洋葱差分与可拖拽卷帘（Split Curtain）、以及 2D 物理热像/回流叠加**：
- 制造缺陷复核工作台：[`docs/case2_workbench.html`](docs/case2_workbench.html)
- 2D 物理热像仪 + 改版对比工作台：[`docs/case4_physics_workbench.html`](docs/case4_physics_workbench.html)

---

## 二、ESLint + pytest 风格可扩展规则框架

`eprj3-lens check`（保留 `verify` 作为兼容别名）内置 **17 条纯只读确定性规则** 与 **4 个 YAML Profile**，并补齐了 4 类高发制造盲区：

1. **`geometry.via_pad_clearance`**：同时计算过孔钻孔与**外铜环边界**到全部非 EPAD SMD 焊盘的精确边到边距离（抓盘中孔 `VIA_IN_NON_EPAD_PAD` 与过孔咬盘 `VIA_BITING_PAD`）。
2. **`gerber.solder_mask_bottom`**：直接解析真光绘 `GBS`，校验所有底层 SMD/PTH 焊盘阻焊开窗覆盖率与扩窗（空 `GBS` 文件立即判 0% 覆盖 ERROR）。
3. **`gerber.silk_gto_defects` + `geometry.silk_on_pad`**：同时校验封装内 `FILL`/`CIRCLE` 丝印压盘与真光绘 `GTO` 矢量线段压入 `GTS` 焊盘或越出 `GKO` 板框。
4. **`file.rule_solder_mask_inheritance`**：原生解析 `.epcb2` `RULE` 块（`SOLDER`/`PASTE`/`TRACK`/`RADIUS`/`OTHER`/`SAFE`），精准拦截焊盘 `solderExpansion=null` 且 `RULE.SOLDER == 0` 导致的零扩窗焊盘。

| Profile | 包含规则数 | 适用场景 |
|---|---|---|
| `universal`（默认） | 13 | 任意刚性板 / 通用审板（**绝不混入 FPC 补强规则**） |
| `jlc-2l-std` | 15 | 嘉立创 2 层常规工艺（线宽 `0.127 mm`，过孔 `0.20 / 0.45 mm`） |
| `jlc-4l-std` | 15 | 嘉立创 4 层高密工艺（线宽 `0.09 mm`，过孔 `0.15 / 0.30 mm`） |
| `jlc-fpc` | 17 | 嘉立创柔性板（含 14 层 `GME` 补强硬边器件与过孔净空） |

外挂自定义项目规则只需 ~20 行 Python（详见完整示例 [`examples/custom_rules_demo.py`](examples/custom_rules_demo.py)），直接复用 `CheckContext` 的 4 个只读 Fixture（`board` / `spatial` / `fab` / `physics`）：

```bash
eprj3-lens check <project> \
  --profile universal \
  --rules examples/custom_rules_demo.py \
  --param custom.clock_continuous_ref.signal_net=CLK_100M
```

---

## 三、安装与全能力 CLI

```bash
pip install -e .
```

```bash
# 1. 语义概览（含 .epcb2 RULE 设计规则）与按需空间切片
eprj3-lens summary <project>
eprj3-lens slice <project> --focus U1 --margin 2.0

# 2. 自由组合显微镜（透明叠层 / 底面镜像 / 网格 / 鹰眼 / 光环 / 纯事实标注 / 三源对比）
eprj3-lens view <project> -o u1.png --focus U1 --scale 150 \
  --layers "GTL:0.9,GBL:0.25,GTS:0.55,GTP:0.75,GTO:0.95,DRL:1.0" \
  --grid 0.5 --minimap --halo "pad:+0.15:#00d9ff" \
  --annotate "pin1,pin_num,cpl_arrow,gto_strokes" --gerber fab/Gerber.zip --cpl fab/CPL.csv

eprj3-lens view <project> -o bot.png --preset bottom_check --flip --grid 2.0 --minimap
eprj3-lens view <project> -o fab.png --source gerber --gerber fab/Gerber.zip --grid 1.0
eprj3-lens view <project> -o sbs.png --focus U1 --compare fab/Gerber.zip --compare-mode side_by_side
eprj3-lens view <before>  -o diff.png --compare <after> --compare-mode onion_diff --diff-layer GTL

# 3. ESLint + pytest 风格确定性规则检查（支持 Profile / 启停 / 调参 / 外部插件）
eprj3-lens check --list-rules
eprj3-lens check <project> --profile universal --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv --out-dir out/check
eprj3-lens check <project> --profile jlc-fpc --ignore geometry.silk_on_pad --param fpc.stiffener_via_clearance.min_clearance_mm=1.0
eprj3-lens check <project> --rules examples/custom_rules_demo.py

# 4. 纯只读 2D 物理场求解（ir-drop / sweep-copper / return-path / decoupling）
eprj3-lens physics ir-drop <project> --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir.png
eprj3-lens physics sweep-copper <project> --net VBUS --current 2.0 --coppers 1/3oz,1/2oz,1oz,2oz
eprj3-lens physics return-path <project> --signal CLK_100M --ref GND -o rp.png
eprj3-lens physics decoupling <project>

# 5. 生成交互式单文件 HTML5 工作台（支持双源对比与物理场叠加）
eprj3-lens workbench <project> --gerber fab/Gerber.zip --compare <other> --ir-net VBUS --return-signal CLK_100M -o workbench.html
```

---

## 四、4 个自包含开源案例一键复现

`examples/` 下全部 4 个 100% 原创开源工程（共 **10/10 个 `.epcb2` 与 `.esch2` 文件**，含 Case 4 `before/` 与 `redesigned/` 两块静态对照板）均通过本机 **`lceda-pro format validate`（`ok=True, error=0, warning=0`）**：

| 开源案例 | `format validate` | 埋入场景 / 设计意图 | 实测结果 |
|---|---|---|---|
| **Case 1** `case1_ghost_writeback_and_wrong_layer` | `.epcb2` PASS<br>`.esch2` PASS | `U1` 幽灵回灌复活 EPAD 实心锡膏 + `U2` 错画 `L9 (GTA)` 变 0% 钢网 + 重复 PTH 钻孔 | `check --profile universal`：**FAIL (6 ERROR)**，精准检出幽灵回灌、L9 错层、0% 锡膏、EPAD 100% 过量与重复钻孔 |
| **Case 2** `case2_high_density_visual_inspection` | `.epcb2` PASS<br>`.esch2` PASS | 底层 `GND` 3 孤岛 + `0.20 mm` 细颈 + 底层 `R3`（`GBS` 验证）+ `R1.1` 盘中孔 + 丝印压盘 + FPC 补强硬边骑跨 | `universal`：**FAIL (2 ERROR, 7 WARN)**（零 FPC 污染）<br>`jlc-fpc`：**FAIL (3 ERROR, 8 WARN)**（精准增加补强边告警） |
| **Case 3** `case3_clean_production_ready` | `.epcb2` PASS<br>`.esch2` PASS | 双端同步、EPAD 四格 L7 锡膏（51.8%）、完整 `GTS/GBS/GTO`、统一 GND 平面、补强内退 ≥ 2.0 mm | `universal` & `jlc-fpc`：**PASS (0 ERROR, 0 WARN, 0 误报)**，`GTP XOR IoU = 100.0%` |
| **Case 4** `case4_physics_ir_thermal_return_path` | `before` PASS<br>`redesigned` PASS | 两块独立静态对照板：`VBUS 2.0 A` 窄颈+单孔 vs 宽母线+3 联孔；`CLK_100M` 跨 GND 槽 vs 连续参考地 | `before`：`75.0 mV / ΔT=82.4°C [BLOCKER]`、`1 split / 1.13x`<br>`redesigned`：**`21.5 mV / ΔT=4.0°C [OK]`、`0 splits / 0.93x [OK]`**，`onion_diff IoU = 82.6%` |

一键跑通全部单测（含无写回红线断言、4 类新盲区规则、Profile 隔离、外部 `--rules` 插件与全案例端到端测试）：

```bash
pytest -v
```

---

## 五、真实 101 器件复杂高密柔性板离线只读压测结论（零私有数据入库）

在严格只读模式下，我们对一块真实 **101 器件、294 焊盘、2,166 段走线、134 个过孔、14,329 行 `.epcb2`（含 8,145 条墓碑、14 条 `.epcb2` `RULE` 设计规则块、18 个内嵌封装、`POLYGON` EPAD、不规则 L 区双面 `10 mil POURED` 铺铜、真实嘉立创 10 层 RS-274X Gerber）** 完成了全链路压测（绝不修改、绝不泄露任何私有文件或截图进仓库）：

| 压测维度 | 实测指标 |
|---|---|
| 14,329 行 `.epcb2` + `.esch2` + 14 条 `RULE` 块全量解析 | **234.2 ms**（精确提取 `solder_pad_top=0.0762 mm`, `solder_pad_bot=0.0 mm`, `min_track=0.15 mm`） |
| `check --profile universal`（13 条通用规则） | **2.50 s**，0 崩溃，0 FPC 规则污染（检出真实 GND 孤岛、丝印压盘、真光绘 `GTO` 越界与锡膏/BOM 差异） |
| `check --profile jlc-fpc`（17 条规则） | **2.90 s**，在通用结果上干净叠加检出 **3 处补强器件净空** 与 **10 处补强过孔净空** |
| 真实 10 层 RS-274X Gerber + Excellon + BOM/CPL 解析 | **134.6 ms**，源码 vs 真光绘 `GTP` XOR **IoU = 99.76% – 99.89%** |
| 真实 `+3V3` 电源轨 2D IR-Drop（`429×293` 网格，`0.5 A, 1oz FPC_PI`） | **34.4 ms** 求解（`26.87 mV`, `ΔT=5.2°C [OK]`）；四档铜厚扫描 `21–24 ms/次` |
| 全板 40 组真实 IC–去耦电容 3D 环路自动评估 | **81.7 ms** 完成全部 40 组评估 |

---

## 六、6 工具纯只读 MCP 接入与解耦 Agent Skill

`eprj3-lens --mcp stdio` **严格只暴露 6 个只读高层工具**（无任何文件写入/改板工具）：

1. `inspect_board_summary` — 整板语义概览（含 `.epcb2` `RULE` 规则摘要）
2. `slice_region` — 按器件/网络/坐标框按需空间切片
3. `render_view` — 自由组合显微镜与物理热像/回流叠加 PNG（支持 `layers` / `flip` / `source` / `compare` / `compare_mode` / `grid_mm` / `minimap` / `halos` / `annotate` / `overlay`）
4. `run_checks` — ESLint + pytest 风格确定性规则检查（支持 `profile` / `select` / `ignore` / `params` / `rules_files`）
5. `generate_workbench` — 生成交互式单文件 HTML5 工作台（支持双源对比与物理场叠加）
6. `analyze_physics` — 纯只读 2D DC IR-Drop + IPC-2152 温升 + 铜厚扫描 + 8 邻域测地回流 + 去耦环路评估

```json
{
  "mcpServers": {
    "eprj3-lens": {
      "command": "eprj3-lens",
      "args": ["--mcp", "stdio"]
    }
  }
}
```

配套工程审板技能见 [`skills/eprj3-lens/SKILL.md`](skills/eprj3-lens/SKILL.md)（根目录 [`SKILL.md`](SKILL.md) 同步精简入口）。

---

## 七、统一架构目录

```text
eprj3-lens/
├── skills/eprj3-lens/SKILL.md     # 解耦的多模态 Agent 硬件审板 Playbook
├── examples/
│   ├── case1_ghost_writeback_and_wrong_layer/
│   ├── case2_high_density_visual_inspection/
│   ├── case3_clean_production_ready/
│   ├── case4_physics_ir_thermal_return_path/{before,redesigned}/
│   └── custom_rules_demo.py       # 外部自定义 --rules 插件示例
└── src/eprj3_lens/
    ├── models.py                  # 统一毫米 Y-up BoardModel（含 DesignRules）& FabPack IR
    ├── parsers/                   # .eprj3/.epcb2/.esch2（含 RULE 块）+ 真 RS-274X Gerber/Excellon/BOM/CPL
    ├── spatial.py                 # Shapely STRtree 空间索引与按需语义切片
    ├── analysis.py                # GND 孤岛/细颈 + 盘中孔/孔咬盘 + 丝印压盘 + 补强净空几何分析
    ├── rules/                     # ESLint + pytest 风格可扩展规则引擎
    │   ├── core.py                # @rule / CheckContext (4 Read-Only Fixtures) / Finding / YAML Loader
    │   ├── builtin_universal.py   # 13 条通用零误报核心规则
    │   ├── builtin_profiles.py    # 4 条工艺/FPC 专属规则（仅在对应 Profile 启用）
    │   └── profiles/              # universal.yaml / jlc-2l-std.yaml / jlc-4l-std.yaml / jlc-fpc.yaml
    ├── physics/                   # 100% 纯只读 2D 准静态物理引擎（直连 BoardModel）
    │   ├── models.py              # StackupConfig (1/3oz..2oz, FR4/FPC_PI) & 求解结果模型
    │   ├── formulas.py            # 铜电阻率、孔壁电阻、IPC-2152 走线/过孔温升公式
    │   ├── rasterizer.py          # 抗锯齿 SDF 走线/焊盘/过孔 + Pillow 2x 过采样多边形光栅化
    │   ├── ir_solver.py           # 稀疏基尔霍夫 2D 压降求解 (spsolve)、自动端口推断与铜厚扫描
    │   ├── return_path.py         # 参考地跨分割检测与 8 邻域 Dijkstra 测地回流绕行比
    │   └── decoupling.py          # 多层 3D 去耦电容物理环路长度与电感评估
    ├── renderer/
    │   ├── presets.py             # 预设色板 + --layers / --halo / --annotate 解析器
    │   ├── raster.py              # 自由组合显微镜 + --flip + 三源 side_by_side/onion_diff + 热像叠加
    │   └── workbench.py           # 离线单文件交互式 HTML5 工作台（透明度/镜像/卷帘/差分/物理场）
    ├── verifier.py                # 面向 rules.run_checks 的兼容 Facade
    ├── cli.py                     # summary / slice / view / check (verify) / workbench / physics / --mcp
    └── mcp_server.py              # 6 工具纯只读原生 stdio MCP 服务端
```

---

## License

[MIT License](LICENSE)
