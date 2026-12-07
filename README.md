# eprj3-lens

**面向嘉立创 EDA 专业版（`.eprj3` / `.epcb2` / `.esch2`）与 Gerber 生产包的纯只读视觉显微镜、规则检查引擎与 2D 物理分析工具。**

> `#嘉立创EDA AI生态热身赛`

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Read-Only](https://img.shields.io/badge/Design-Pure%20Read--Only-0969DA)](#核心能力)
[![Pytest](https://img.shields.io/badge/pytest-54%2F54%20PASS-2EA043)](tests/test_eprj3_lens.py)
[![MCP stdio](https://img.shields.io/badge/MCP-7%20Tools-8A2BE2)](src/eprj3_lens/mcp_server.py)

`eprj3-lens` 帮助硬件工程师和多模态 AI Agent 在**不打开桌面 GUI、不修改工程源文件**的前提下，快速“看清”并验证一块电路板：

- **毫秒级离线出图**：把 `.epcb2`、真实 RS-274X Gerber/Excellon 与 BOM/CPL 渲染为高清局部显微镜 PNG 或离线单文件 HTML5 交互工作台。
- **确定性规则体检**：对照源码与真光绘检查常见生产隐患，支持按板型切换 YAML 规则集，也支持用十几行 Python 编写项目专属规则。
- **只读 2D 物理分析**：直接基于真实铜皮几何评估电源轨直流压降（IR-Drop）、IPC-2152 温升、高速信号跨分割回流与去耦回路。

---

## 30 秒快速上手

### 1. 安装

```bash
git clone https://github.com/whycantiusemyname/eprj3-lens.git
cd eprj3-lens
pip install -e .
```

### 2. 离线渲染一张局部显微镜图

聚焦 `U1`，自由叠加顶底层铜皮、阻焊、锡膏、丝印与钻孔，并加上 0.5 mm 网格、鹰眼小图、焊盘外扩参考环与引脚/贴片朝向标注：

```bash
eprj3-lens view examples/case2_high_density_visual_inspection \
  -o u1_view.png \
  --focus U1 --margin 1.8 --scale 150 \
  --layers "GTL:0.9,GBL:0.25,GTS:0.55,GTP:0.75,GTO:0.95,DRL:1.0" \
  --grid 0.5 --minimap \
  --halo "pad:+0.15:#00d9ff" \
  --annotate "pin1,pin_num,cpl_arrow,gto_strokes" \
  --gerber examples/case2_high_density_visual_inspection/fab/Gerber_case2_high_density_visual_inspection.zip \
  --cpl examples/case2_high_density_visual_inspection/fab/CPL_case2_high_density_visual_inspection.csv
```

### 3. 运行规则检查

对照工程源码与导出生产包执行通用规则集（`universal`）：

```bash
eprj3-lens check examples/case1_ghost_writeback_and_wrong_layer \
  --gerber examples/case1_ghost_writeback_and_wrong_layer/fab/Gerber_case1_ghost_writeback_and_wrong_layer.zip \
  --bom examples/case1_ghost_writeback_and_wrong_layer/fab/BOM_case1_ghost_writeback_and_wrong_layer.csv \
  --cpl examples/case1_ghost_writeback_and_wrong_layer/fab/CPL_case1_ghost_writeback_and_wrong_layer.csv
```

### 4. 生成离线交互工作台

生成一个零外部依赖的单文件 HTML5 页面，浏览器直接打开即可开关 19 个图层、调节透明度、水平镜像翻转和拖拽卷帘对比：

```bash
eprj3-lens workbench examples/case2_high_density_visual_inspection \
  --gerber examples/case2_high_density_visual_inspection/fab/Gerber_case2_high_density_visual_inspection.zip \
  -o workbench.html
```

### 5. 接入 AI Agent（MCP + Skill）

在支持 MCP 的客户端中配置 stdio 服务：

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

配套的审板流程说明位于 [`skills/eprj3-lens/SKILL.md`](skills/eprj3-lens/SKILL.md)（根目录 [`SKILL.md`](SKILL.md) 为字节级同步副本）。

---

## 核心能力

### 1. 自由组合视觉显微镜与离线工作台

所有视图均在纯离线状态下由本地 Python 渲染（单张通常 50–160 ms），支持自由组合以下能力：

- **任意图层与透明度**：通过 `--layers "GTL:0.9,GBL:0.3,GTS:0.55,GTP:0.75,GTO:1.0,DRL:1.0"` 自由搭配顶/底层铜皮、阻焊、锡膏、丝印、钻孔、机械层与补强层。
- **底面真实视角翻转**：`--flip` 自动水平镜像画面与 X 轴标尺，并在左上角标注 `BOTTOM VIEW (MIRRORED)`，避免审查底层元件时产生左右错觉。
- **三源统一与双源对比**：既可渲染 `.epcb2` 源码，也可直接渲染 `--source gerber` 真实光绘，或通过 `--compare` 生成 `side_by_side`（并排）与 `onion_diff`（洋葱皮差异）对比图。
- **纯事实几何叠加**：按需开启刻度网格（`--grid`）、全板位置小地图（`--minimap`）、焊盘/板框安全参考环（`--halo`）、1 脚标记/位号/CPL 旋转箭头/真光绘 `GTO` 丝印矢量（`--annotate`）。
- **单网高亮与地平面连通域**：高亮指定网络并压暗其余铜皮，或按连通孤岛为 `GND` 铜皮自动分色并标出过窄颈宽。
- **批量显微接触表（`view --contact-sheet`）**：通过 `--focus-group active_ics|all_ics|polarized|top_ics|bottom_ics|connectors|passives` 或 `--focus-grid U1,U2,...` 一键拼接高清多器件网格大图，按所在面自动切换正向/`BOT (MIRRORED)` 镜像、标注 CPL 角度箭头与 1 脚标记并带统一毫米比例尺，将 15–20 次串行看图压缩为 1–2 次调用。
- **跨版本只读对比与回归门禁（`eprj3-lens diff <rev_a> <rev_b> [--gate]`）**：确定性列出器件、焊盘、过孔、丝印、铜皮走线、CPL、BOM 与逐层 Gerber 变更，直接揪出 `GERBER_ONLY_CHANGE` 与 `SOURCE_CHANGED_WITHOUT_GERBER_UPDATE`（幽灵修复/滞后光绘），自动按面镜像渲染热点 `side_by_side` / `onion_diff` 图，并支持 `--gate`（及 `--check-a` / `--check-b`）按 `resolved`/`persisted`/`regressed` 判定新增 `ERROR` 回归（失败返回退出码 `1`）。

> **原生批量显微接触表实板样张**（4 层 USB3.0 PDHUB 板 `active_ics` 11 颗正反混合器件 683 ms 一键渲染，顶面自动正向 `TOP`、底面自动水平镜像 `BOT (MIRRORED)` + 右向 `GBO` 丝印 + `CPL` 箭头与比例尺）：
>
> ![B1 active_ics 批量显微接触表](docs/images/contact_sheet_b1_active_ics.png)

| 高密器件局部显微镜（透明叠层 + 网格 + 小地图 + 参考环 + 1 脚与贴片方向） | 底面水平镜像视角（底层铜皮、阻焊、元件朝向与板框内退参考环） |
|---|---|
| ![高密器件局部显微镜](docs/images/view8a_composable_minimap_grid_halo_pin1_cpl.png) | ![底面水平镜像视角](docs/images/view8b_bottom_view_mirrored_flip.png) |

| 源码与真光绘并排对比（左：源码四格锡膏，右：光绘实心锡膏） | 改版前后洋葱皮差异（绿：未变，琥珀：新增宽母线与并联过孔） |
|---|---|
| ![源码与真光绘并排对比](docs/images/view8c_source_vs_gerber_side_by_side.png) | ![改版前后洋葱皮差异](docs/images/view8d_case4_before_vs_redesigned_onion_diff.png) |

| 钢网与阻焊检查（识别误画到装配层的 0% 锡膏焊盘） | 源码与真光绘 XOR 差异（精确标出多出或缺失的锡膏区域） |
|---|---|
| ![钢网与阻焊检查](docs/images/view1_case1_u2_wrong_layer_smt_stencil.png) | ![源码与真光绘 XOR 差异](docs/images/view5_case1_u1_ghost_writeback_xor.png) |

| 单网链路追踪（高亮目标电源与时钟网络，压暗背景铜皮） | 底层地平面连通域分色（自动标出孤岛与 0.20 mm 细颈） |
|---|---|
| ![单网链路追踪](docs/images/view2_case2_net_highlight_vbus_spiclk.png) | ![底层地平面连通域分色](docs/images/view3_case2_gnd_3islands_fluorescent.png) |

| 柔性板补强边缘警戒带（标出 0.8 mm 内的骑跨器件） | 丝印压盘放大检查（核查丝印笔画是否压入阻焊开窗） |
|---|---|
| ![柔性板补强边缘警戒带](docs/images/view4a_case2_fpc_stiffener_danger.png) | ![丝印压盘放大检查](docs/images/view4b_case2_u1_silk_check_microscope.png) |

可以直接在浏览器中打开仓库自带的离线交互工作台体验图层滑块、镜像翻转、卷帘对比与热像叠加：

- 制造检查工作台：[`docs/case2_workbench.html`](docs/case2_workbench.html)
- 物理分析与改版对比工作台：[`docs/case4_physics_workbench.html`](docs/case4_physics_workbench.html)

---

### 2. 统一毫米空间查询与 2D 物理分析

解析器将 `.epcb2`、`.esch2`（含 `.epcb2` 内的 `RULE` 设计规则块）、Gerber 与 Excellon 统一换算到右手毫米（mm）坐标系，构建 Shapely 空间索引：

- **按需空间查询与原理图语义融合**：`summary` 输出全板概览；`slice` 支持单器件（`--focus`）、批量位号（`--refs`）、坐标半径邻域（`--at X,Y --radius R`）、按层过滤（`--layer`）及旋转后焊盘精确 `bbox_mm`，并自动从同级 `.esch2` 只读提取器件 `value`、`mpn` 与引脚 `pin_name`（同步馈送至 `slice`、`ir-drop` 高阻感知与接触表元数据）。
- **2D 直流压降与温升（`physics ir-drop` / `sweep-copper`）**：将真实铜皮与过孔孔壁离散为稀疏电阻网络求解，结合 IPC-2152 估算走线与过孔温升，支持一键对比 `1/3oz`、`1/2oz`、`1oz`、`2oz` 与 `FR4` / `FPC_PI` 基材。
- **高速回流路径（`physics return-path`）**：检测信号线是否跨越底层参考地分割槽，并用 8 邻域 Dijkstra 计算实际回流绕行路径与绕行比。
- **去耦回路评估与可视化（`physics decoupling [-o <png>]`）**：计算 IC 电源引脚到去耦电容再到参考地的 3D 物理回路长度与寄生电感估算，并支持 `-o <png>` 直接将供电/回流 3D 铜皮路径叠加渲染到板图上。

| 电源轨 2D 压降与温升（改版前：细颈与单过孔过载，75.0 mV / ΔT 82.4°C） | 电源轨 2D 压降与温升（改版后：宽母线与 3 联过孔，21.5 mV / ΔT 4.0°C） |
|---|---|
| ![电源轨改版前热像图](docs/images/view7a_case4_ir_drop_before.png) | ![电源轨改版后热像图](docs/images/view7c_case4_ir_drop_redesigned.png) |

> **高速信号跨分割回流视图**：青色高速线跨越底层地平面割裂槽，琥珀色虚线展示实际回流绕行路径（改版前跨 1 处 4.16 mm 分割槽、绕行比 `1.13x`，补齐地桥后降至 `0 splits / 0.93x`）：
>
> ![高速信号跨分割回流视图](docs/images/view7b_case4_return_path_split.png)

常用命令：

```bash
eprj3-lens summary <project>
eprj3-lens slice <project> --focus U1 --margin 2.0
eprj3-lens slice <project> --refs U1,U3,C27 --layer 2
eprj3-lens slice <project> --at 15.0,12.5 --radius 1.5 --layer 2

eprj3-lens physics ir-drop <project> --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir.png
eprj3-lens physics sweep-copper <project> --net VBUS --current 2.0 --coppers 1/3oz,1/2oz,1oz,2oz
eprj3-lens physics return-path <project> --signal CLK_100M --ref GND -o rp.png
eprj3-lens physics decoupling <project> -o decoupling.png
```

---

### 3. 可扩展规则检查框架（类 ESLint / pytest）

`eprj3-lens check`（兼容别名 `verify`）内置 **18 条纯只读确定性规则** 与 **4 套 YAML 规则集（Profile）**，默认按板型按需启用，支持命令行筛选规则、覆盖参数或加载自定义 Python 规则文件。默认 stdout 仅输出紧凑规则汇总（`affected_components[:10]` + `report_path`，大板体积压降 **91%–98.5%**，避免灌爆 Agent 上下文），传入 `--full-json` 保留全量输出，`--no-format-validate` 可跳过 ~30s 外部格式校验实现秒级复核。

| Profile | 规则数 | 适用场景 |
|---|---|---|
| `universal`（默认） | 14 | 通用刚性板与日常审查（格式、原理图/PCB 封装一致性、`RULE.SOLDER` 零扩窗继承、L9/L10 错层锡膏、过孔侵入/咬盘、GND 孤岛细颈含 3D 缝合孔识别与 `island_blockers`、丝印压盘与位号归属歧义、真光绘 `GTP/GBP/GTS/GBS/GTO/GBO/DRL` 含过孔盖油统计与 BOM/CPL 对账） |
| `jlc-2l-std` | 16 | 继承 `universal` + 嘉立创 2 层常规工艺下限（线宽 `0.127 mm`、过孔 `0.20 / 0.45 mm`） |
| `jlc-4l-std` | 16 | 继承 `universal` + 嘉立创 4 层高密工艺下限（线宽 `0.09 mm`、过孔 `0.15 / 0.30 mm`） |
| `jlc-fpc` | 18 | 继承 `universal` + 柔性板工艺下限 + 14 层 `GME` 补强硬边器件/过孔净空 |

查看全部规则、切换 Profile 或微调阈值：

```bash
eprj3-lens check --list-rules
eprj3-lens check <project> --profile jlc-fpc --ignore geometry.silk_on_pad \
  --param fpc.stiffener_via_clearance.min_clearance_mm=1.0
```

#### 用 15 行 Python 编写项目专属规则

每条规则通过 `@rule(...)` 注册，接收一个只读 `CheckContext`（直接复用 `board`、`spatial`、`fab`、`physics` 四个内置对象），完整示例见 [`examples/custom_rules_demo.py`](examples/custom_rules_demo.py)：

```python
from eprj3_lens.rules import CheckContext, Finding, rule

@rule(
    id="custom.clock_continuous_ref",
    category="physics",
    default_params={"signal_net": "CLK_100M", "ref_net": "GND", "max_detour": 1.10},
)
def check_clock_reference(ctx: CheckContext) -> list[Finding]:
    sig = str(ctx.params["signal_net"])
    if sig not in ctx.board.nets:
        return []
    rp = ctx.physics.analyze_return_path(sig, reference_net=str(ctx.params["ref_net"]))
    if rp.has_split_crossing or rp.detour_ratio > float(ctx.params["max_detour"]):
        return [Finding(
            rule_id="custom.clock_continuous_ref",
            severity="ERROR",
            message=f"{sig} crosses {len(rp.split_crossings)} split(s), detour={rp.detour_ratio:.2f}x",
            location_mm=rp.split_crossings[0].center_mm if rp.split_crossings else None,
        )]
    return []
```

通过 `--rules` 加载运行：

```bash
eprj3-lens check examples/case4_physics_ir_thermal_return_path/before \
  --rules examples/custom_rules_demo.py
```

---

### 4. CLI、MCP、Python SDK 与 Agent Skill 分工

`eprj3-lens` 将**客观检查能力**与**人工/Agent 审板经验**分开维护：

- **CLI / Python SDK**：面向脚本、CI 与本地命令行，提供 `summary`、`slice`、`view`（含 `--contact-sheet`）、`diff`、`check`（紧凑摘要 + `--no-format-validate`）、`workbench`、`physics` 子命令及对应的 Python API（`eprj3_lens.parsers`、`eprj3_lens.rules`、`eprj3_lens.renderer`、`eprj3_lens.diff`、`eprj3_lens.physics`）。
- **原生 stdio MCP（7 个只读工具）**：`inspect_board_summary`、`slice_region`、`render_view`、`run_checks`、`generate_workbench`、`analyze_physics`、`diff_revisions`。
- **独立 Agent Skill**：[`skills/eprj3-lens/SKILL.md`](skills/eprj3-lens/SKILL.md) 汇总了按板型选 Profile、接触表与高密区域出图配方、跨版本 `diff`、物理场评估、编写外部规则以及「多缺陷反早停检查清单」的完整工作流；工具本身不耦合特定板型的业务经验。

---

## 公开示例与一键复现

`examples/` 目录包含 **4 组开源示例工程**（共 **10/10 个 `.epcb2` 与 `.esch2` 文件**，均通过 `lceda-pro format validate` 校验且自带配套 Gerber/BOM/CPL 生产包）：

| 示例目录 | 演示场景 | 一键命令 | 预期结果 |
|---|---|---|---|
| [`examples/case1_ghost_writeback_and_wrong_layer`](examples/case1_ghost_writeback_and_wrong_layer) | 原理图与 PCB 同 UUID 封装锡膏不一致、自定义锡膏误画在装配层 `L9`、重复 PTH 钻孔文件 | `eprj3-lens check examples/case1_ghost_writeback_and_wrong_layer --gerber examples/case1_ghost_writeback_and_wrong_layer/fab/Gerber_case1_ghost_writeback_and_wrong_layer.zip --bom examples/case1_ghost_writeback_and_wrong_layer/fab/BOM_case1_ghost_writeback_and_wrong_layer.csv --cpl examples/case1_ghost_writeback_and_wrong_layer/fab/CPL_case1_ghost_writeback_and_wrong_layer.csv` | `FAIL (6 ERROR)`：检出封装不一致、错层 0% 锡膏、EPAD 100% 过量与重复钻孔 |
| [`examples/case2_high_density_visual_inspection`](examples/case2_high_density_visual_inspection) | 底层 `GND` 三孤岛与 `0.20 mm` 细颈、非 EPAD 焊盘内过孔、底层 `R3` 阻焊、丝印压盘、补强边骑跨 | `eprj3-lens check examples/case2_high_density_visual_inspection --profile universal --gerber examples/case2_high_density_visual_inspection/fab/Gerber_case2_high_density_visual_inspection.zip --bom examples/case2_high_density_visual_inspection/fab/BOM_case2_high_density_visual_inspection.csv --cpl examples/case2_high_density_visual_inspection/fab/CPL_case2_high_density_visual_inspection.csv` | `universal`：`FAIL (2 ERROR, 7 WARN)`；切换 `--profile jlc-fpc` 后增报补强边骑跨：`FAIL (3 ERROR, 8 WARN)` |
| [`examples/case3_clean_production_ready`](examples/case3_clean_production_ready) | 双端同步、EPAD 四格降锡膏（51.8%）、完整 `GTS/GBS/GTO`、完整地平面、补强内退 ≥ 2.0 mm | `eprj3-lens check examples/case3_clean_production_ready --profile jlc-fpc --gerber examples/case3_clean_production_ready/fab/Gerber_case3_clean_production_ready.zip --bom examples/case3_clean_production_ready/fab/BOM_case3_clean_production_ready.csv --cpl examples/case3_clean_production_ready/fab/CPL_case3_clean_production_ready.csv` | `PASS (0 ERROR, 0 WARN)`，源码与真光绘 `GTP` 像素对比 `IoU = 100.0%` |
| [`examples/case4_physics_ir_thermal_return_path`](examples/case4_physics_ir_thermal_return_path) | 两块独立对照板：`before/`（窄颈+单过孔+时钟跨槽）vs `redesigned/`（宽母线+3 联过孔+连续地平面） | `eprj3-lens physics ir-drop examples/case4_physics_ir_thermal_return_path/before --net VBUS --current 2.0 --copper 1oz`<br>`eprj3-lens physics ir-drop examples/case4_physics_ir_thermal_return_path/redesigned --net VBUS --current 2.0 --copper 1oz` | `before`：`75.0 mV / ΔT 82.4°C [BLOCKER]`、`1 split / 1.13x`<br>`redesigned`：`21.5 mV / ΔT 4.0°C [OK]`、`0 splits / 0.93x [OK]` |

运行完整单元测试（覆盖只读边界、Gerber/Excellon 解析、自由组合渲染、规则集隔离、外部 `--rules` 插件及 4 组示例端到端测试）：

```bash
pytest -v
```

---

## 多模型真实电路板 Benchmark（`eprj3-lens-bench-real v1.0`）

为客观衡量 `eprj3-lens` 对多模态 AI Agent 审板能力的实际增益，我们基于 **5 个开源 OSHWHub 嘉立创 EDA 专业版真实工程**构建了 **24 项盲测硬件核验任务**（覆盖 `T1` 几何与 1oz/2oz 热压降解析、`T2` 跨分割回流/去耦回路/CAM 对账、`T3-V` 纯视觉丝印极性与锡膏/改版差异、`T3-N` 零缺陷干净板防误报对照，共 **82 个结构化评测字段**与 **16 项物理量化指标**），在完全隔离标准答案的盲测沙箱中评测了 **Anthropic / Google / OpenAI 共 11 个模型、17 组实验、408 份盲测提交**。

![多模型盲测评测结果](docs/images/benchmark_results_zh.png)

### 三旗舰对照消融（`G0` 裸读工程文件 → `G2` 接入 `eprj3-lens` 全栈视觉）

| 旗舰模型 | 对照组 | 缺陷 F1 | 判定准确率 | 全字段准确 (82) | 物理量化 (±2%) | `T3-V` 纯视觉 | 干净板误报 (FPR) |
|---|---|---:|---:|---:|---:|---:|---:|
| `claude-opus-5-5` | `G0` 原始文件 | 61.5% | 79.2% | 62.2% | 6.2% | 66.7% | 0.0% |
| `claude-opus-5-5` | **`G2` `eprj3-lens`** | **100.0%** (`+38.5 pp`) | **100.0%** | **100.0%** | **100.0%** (`+93.8 pp`) | **100.0%** | **0.0%** |
| `gemini-4-neon` | `G0` 原始文件 | 74.1% | 79.2% | 58.5% | 6.2% | 33.3% | 0.0% |
| `gemini-4-neon` | **`G2` `eprj3-lens`** | **100.0%** (`+25.9 pp`) | **100.0%** | **100.0%** | **100.0%** (`+93.8 pp`) | **100.0%** | **0.0%** |
| `gpt-6.2-sol` | `G0` 原始文件 | 71.4% | 75.0% | 57.3% | 12.5% | 33.3% | 20.0% |
| `gpt-6.2-sol` | **`G2` `eprj3-lens`** | **100.0%** (`+28.6 pp`) | **100.0%** | **100.0%** | **100.0%** (`+87.5 pp`) | **100.0%** | **0.0%** (`-20.0 pp`) |

### 11 模型 `G2` 完整梯队实测汇总

| 模型 | 厂商 | 缺陷 F1 | 判定准确率 | 全字段准确 (82) | 物理量化 (±2%) | 干净板误报 (FPR) |
|---|---|---:|---:|---:|---:|---:|
| `claude-opus-5-5` / `claude-sonnet-5-5` | Anthropic | **100.0%** | **100.0%** | **100.0%** | **100.0%** | **0.0%** |
| `gemini-4-neon` / `gemini-4-carbon` / `gemini-4-hydrogen` | Google | **100.0%** | **100.0%** | **100.0%** | **100.0%** | **0.0%** |
| `gpt-6.2-sol` / `gpt-6.2-astra` / `gpt-6.1-sol` / `gpt-6-astra` | OpenAI | **100.0%** | **100.0%** | **100.0%** | **100.0%** | **0.0%** |
| `gpt-6-sol` | OpenAI | 93.8% | 100.0% | 98.8% (81/82) | 100.0% | 0.0% |
| `gpt-6-luna` | OpenAI | 58.1% | 54.2% | 61.0% (50/82) | 100.0% | 100.0% |

> **关键发现**：借助 `eprj3-lens` 的确定性物理求解与视觉显微镜，**9/11 个模型**（含轻量/中档模型 `gemini-4-hydrogen`、`gemini-4-carbon`、`claude-sonnet-5-5`、`gpt-6-astra`）均达到 **100.0% 缺陷 F1 与 0.0% 干净板误报**，全面超越未接工具的旗舰基线（`G0`）；即便是轻量级 `gpt-6-luna` 也在物理量化指标（`±2%`）上达到 **100.0%**，但暴露出 Schema 漏写 `task_id`、视觉归属混淆与干净板过报等能力边界。完整分 Tier 数据、Agent-Host `G1` 讨论、错误归因与新模型（如 DeepSeek API Harness）一键接入命令见 [`benchmarks/REPORT.md`](benchmarks/REPORT.md) 与 [`benchmarks/results/leaderboard.md`](benchmarks/results/leaderboard.md)。

---

## 零提示全板盲审高难基准（`eprj3-lens-bench v2-Hard`）

在 `v1.0` 验证跨模型兼容性与 `G0 → G2` 收益后，我们进一步构建了**全板投板前盲审基准 `v2-Hard`**（8 块基于 OSHWHub 真实 2/4 层板的盲测任务，65–156 器件、含多缺陷复合板与 A/B 改版回归，共 14 处客观缺陷 + 1 块 156 器件干净板对照 `H-08`）：全部 **3 大厂商（OpenAI / Google / DeepSeek）11 个 `G2` 模型（88/88 独立盲测会话）**使用**逐字节一致的统一零提示签核工单**（零器件/零坐标/零缺陷数提示），经红队轨迹审计验证 **0 越界偷看真值、0 静默重试、100% 确定性复现**；3 大厂商 `G1` 对照组（24/24 会话）通过外部保险库 + 只读去敏代理 `lens_g1.py` 严格限定为无图结构查询（**0 违规**）。

![v2-Hard 11 模型天梯与三厂商 G1→G2 全栈增益](docs/images/benchmark_v2_hard_zh.png)

### `G1 → G2` 端到端全栈增益（三大厂商对照）

| 厂商 / 模型 | `G1` 受限结构代理（无 `view`/无原始制造包） | `G2` 完整 `eprj3-lens`（含 `view` + 工程区） | 端到端增益（`G2 - G1`） | 典型缺陷子类（`G1 → G2`） |
|---|---|---|---|---|
| OpenAI `gpt-6.2-sol` (`high`) | F1 `54.5%` / 整板全对 `12.5%` (`1/8`) | **F1 `96.6%` / 整板全对 `87.5%` (`7/8`)** | **`+42.0 pp` F1 / `+75.0 pp` 整板全对** | CPL 极性 `0/3 → 3/3`；1 脚丝印 `0/5 → 5/5` |
| Google `gemini-4-neon` (`high`) | F1 `66.7%` / 整板全对 `25.0%` (`2/8`) | **F1 `100.0%` / 整板全对 `100.0%` (`8/8`)** | **`+33.3 pp` F1 / `+75.0 pp` 整板全对** | CPL 极性 `0/3 → 3/3`；1 脚丝印 `1/5 → 5/5` |
| DeepSeek `deepseek-v4.1-flash` (`dsh`) | F1 `50.0%` / 整板全对 `12.5%` (`1/8`) | **F1 `92.3%` / 整板全对 `75.0%` (`6/8`)** | **`+42.3 pp` F1 / `+62.5 pp` 整板全对** | CPL 极性 `0/3 → 3/3`；1 脚丝印 `0/5 → 5/5` |

### 3 大厂商 11 模型统一零提示 `v2-Hard G2` 完整天梯（88 组独立盲审，全员干净板 0.0% FPR）

| 排名 | 模型（厂商） | 整板全对率 | 缺陷 F1 | 召回率 (14) | 精确率 | 干净板误报 (`H-08`) | 单板平均耗时 | 平均 `view` 次数 |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| **#1** | **`gpt-6.2-astra`**（OpenAI） | **100.0% (8/8)** | **100.0%** | **100.0% (14/14)** | **100.0%** | **0.0%** | **163.2s** | **9.2** |
| **#2** | **`gemini-4-neon`**（Google） | **100.0% (8/8)** | **100.0%** | **100.0% (14/14)** | **100.0%** | **0.0%** | 765.3s | 19.0 |
| **#3** | **`gemini-4-carbon`**（Google） | **100.0% (8/8)** | **100.0%** | **100.0% (14/14)** | **100.0%** | **0.0%** | 1203.5s | 13.6 |
| **#4** | `gpt-6.2-sol`（OpenAI） | 87.5% (7/8) | 96.6% | **100.0% (14/14)** | 93.3% | **0.0%** | 252.5s | 10.4 |
| **#5** | `gpt-6-astra`（OpenAI） | 87.5% (7/8) | 96.3% | 92.9% (13/14) | **100.0%** | **0.0%** | 191.2s | 10.4 |
| **#6** | `gemini-4-hydrogen`（Google） | 87.5% (7/8) | 96.3% | 92.9% (13/14) | **100.0%** | **0.0%** | 848.1s | 18.5 |
| **#7** | `gpt-6.1-terra`（OpenAI） | 87.5% (7/8) | 92.3% | 85.7% (12/14) | **100.0%** | **0.0%** | **98.4s** | **2.1** |
| **#8** | `gpt-6.1-sol`（OpenAI） | 75.0% (6/8) | 92.9% | 92.9% (13/14) | 92.9% | **0.0%** | 237.3s | 11.4 |
| **#9** | `deepseek-v4.1-flash`（DeepSeek） | 75.0% (6/8) | 92.3% | 85.7% (12/14) | **100.0%** | **0.0%** | 869.0s | 26.8 |
| **#10** | `gpt-6-sol`（OpenAI） | 50.0% (4/8) | 80.0% | 71.4% (10/14) | 90.9% | **0.0%** | 241.6s | 10.8 |
| **#11** | `gpt-6-luna`（OpenAI） | 12.5% (1/8) | 11.1% | 7.1% (1/14) | 25.0% | **0.0%** | 169.2s | 4.2 |

> **方法学说明与透明披露**：`v2-Hard G2` 评测的是真实工程场景下的**全栈 Agent 审板能力**（模型同时使用 `eprj3-lens view` 显微镜与板卡文件/光绘/CPL 交叉核验），而 `G1` 代理未开放 `CPL.csv` 旋转角查询，因此 `G2 - G1` 度量的是完整工具链相比受限无图代理的端到端增益（非纯视觉单变量消融）。此外，本套件规模为 `N=8` 板（含 `1` 块干净板），且 `H-06` 注入 `C10` 回归时存在 `C11` 伴生上移 `+1.05 mm` 的边界情况（`gpt-6.2-sol` / `gpt-6.1-sol` 唯一的 FP 均落于此）。完整分板明细、缺陷子类分析与 4 路红队法证披露见 [`benchmarks/REPORT_V2.md`](benchmarks/REPORT_V2.md)。

---

## 高难纯视觉消融与 3 大厂商 11 模型盲审基准（`eprj3-lens-bench v3-Extreme`）

为打破 `v2-Hard` 前沿模型 `100%` 饱和天花板，并在严格对称保险库条件下隔离视觉工具的实际增益，我们进一步构建了 **`v3-Extreme`**（**14 块**真实 OSHWHub 2/4 层板、**29 处**客观缺陷覆盖 7 大缺陷族、含 **15 处纯视觉 Gerber-only / 幽灵修复缺陷**与 **`N = 4` 块干净对照板**含 `Rev A→B` 回归对照），在加固后的 `52ff331` / `de5dd4b` 沙箱引擎上完成了 **3 大厂商（Google / OpenAI / DeepSeek）11 模型 `G2` + 三厂商 `G1` 对照共 196 场独立保险库盲审**：

- **对称保险库隔离**：`G1` 与 `G2` 均完全不接触原始 `.epcb2`/`.esch2`/`Gerber.zip`/`BOM`/`CPL` 文件，统一经只读脱敏代理 `lens_v3.py` 调用完全一致的 `summary` / `check`（已封堵 `--param` 参数扫描旁路） / `slice`（对称隐藏 `.epcb2` `angle`） / `physics` / `cpl`；`G2` 仅在此基础上开放离线出图 **`view`**（含接触表且隐藏 `pcb_angle_deg`）与 3 块双版本板上的跨版本 **`diff`**。
- **0 静默重试、0 越界逃逸、全员标准档**：全部 98 场 OpenAI `G2` 会话及 14 场 `gpt-6.2-astra G1` 基线（共 112 场 OpenAI 会话）均固定 `reasoningEffort: "high", serviceTier: "default"`；`deepseek-v4.1-flash`（28 场 = `14 G1 + 14 G2`）通过本地 `dsh` 极简模式无超时自然跑完；自动轨迹审计确认全员 **0 保险库逃逸**、加固版 `G1` **0 PNG / 0 `--param` 绕过**。

![v3-Extreme 3 大厂商 11 模型盲审天梯与三厂商纯视觉消融](docs/images/benchmark_v3_extreme_zh.png)

### 三厂商加固纯视觉消融（`G1` 无图对称代理 → `G2` 开放 `view` + `diff`）

| 厂商 / 模型 | `G1` 整板全对 → `G2` 整板全对 | 整板全对增益 | `G1` 缺陷 F1 → `G2` 缺陷 F1 | `G1` 纯视觉召回 → `G2` 纯视觉召回 (15) | 干净板误报 (`N=4`) |
|---|---:|---:|---:|---:|---:|
| Google **`gemini-4-neon`** (`high`) | `35.7%` → **`85.7%`** | **`+50.0 pp`** | `59.1%` → **`96.4%`** (`+37.3 pp`) | `0.0% (0/15)` → **`86.7% (13/15)`** (**`+86.7 pp`**) | `25.0%` → **`0.0%`** |
| OpenAI **`gpt-6.2-astra`** (`high`, `default`) | `35.7%` → **`71.4%`** | **`+35.7 pp`** | `50.0%` → **`89.3%`** (`+39.3 pp`) | `0.0% (0/15)` → **`86.7% (13/15)`** (**`+86.7 pp`**) | `25.0%` → `25.0%` |
| DeepSeek **`deepseek-v4.1-flash`** (`dsh`, `high`) | `14.3%` → **`21.4%`** | **`+7.1 pp`** | `36.4%` → **`50.8%`** (`+14.5 pp`) | `6.7% (1/15)`\* → **`46.7% (7/15)`** (**`+40.0 pp`**) | `50.0%` → `75.0%` |

### 3 大厂商 11 模型 `v3-Extreme G2` 完整盲审天梯（打破 100% 饱和：`14.3%` – `85.7%`）

| 排名 | 模型（厂商） | 整板全对率 (14) | 缺陷 F1 | 召回率 (29) | 精确率 | 纯视觉召回 (15) | 干净板误报 (`N=4`) | 判定准确率 |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| **#1** | **`gemini-4-neon`**（Google） | **85.7% (12/14)** | **96.4%** | 93.1% (27/29) | **100.0%** | 86.7% (13/15) | **0.0% (0/4)** | **100.0%** |
| **#2** | **`gemini-4-carbon`**（Google） | **85.7% (12/14)** | 94.9% | **96.5% (28/29)** | 93.3% | **93.3% (14/15)** | 25.0% (1/4) | 92.9% |
| **#3** | **`gemini-4-hydrogen`**（Google） | 78.6% (11/14) | 91.2% | 89.7% (26/29) | 92.9% | **93.3% (14/15)** | **0.0% (0/4)** | **100.0%** |
| **#4** | **`gpt-6.2-astra`**（OpenAI） | 71.4% (10/14) | 89.3% | 86.2% (25/29) | 92.6% | 86.7% (13/15) | 25.0% (1/4) | 92.9% |
| **#5** | `gpt-6.2-sol`（OpenAI） | 50.0% (7/14) | 85.2% | 89.7% (26/29) | 81.2% | **93.3% (14/15)** | 50.0% (2/4) | 85.7% |
| **#6** | `gpt-6-astra`（OpenAI） | 42.9% (6/14) | 76.6% | 62.1% (18/29) | **100.0%** | 53.3% (8/15) | **0.0% (0/4)** | **100.0%** |
| **#7** | `gpt-6.1-sol`（OpenAI） | 42.9% (6/14) | 61.9% | 44.8% (13/29) | **100.0%** | 26.7% (4/15) | **0.0% (0/4)** | 92.9% |
| **#8** | `gpt-6.1-terra`（OpenAI） | 35.7% (5/14) | 66.7% | 55.2% (16/29) | 84.2% | 60.0% (9/15) | 25.0% (1/4) | 92.9% |
| **#9** | **`deepseek-v4.1-flash`**（DeepSeek） | 21.4% (3/14) | 50.8% | 51.7% (15/29) | 50.0% | 46.7% (7/15) | 75.0% (3/4) | 78.6% |
| **#10** | `gpt-6-sol`（OpenAI） | 14.3% (2/14) | 53.1% | 44.8% (13/29) | 65.0% | 26.7% (4/15) | 50.0% (2/4) | 85.7% |
| **#11** | `gpt-6-luna`（OpenAI）† | 14.3% (2/14) | 27.0% | 17.2% (5/29) | 62.5% | 0.0% (0/15) | 50.0% (2/4) | 57.1% |

> **关键发现与透明披露**：① 三大厂商在封堵 `--param` 声呐旁路后（`neon G1` 7 次与 `deepseek-v4.1-flash G1` 11 次 `--param` 试探均 100% 拦截），开放 `view` + `diff` 均带来大幅纯视觉增益：`gemini-4-neon` 与 `gpt-6.2-astra` 均从 `0.0%` 跃升至 **`86.7%`（`+86.7 pp`）**，`deepseek-v4.1-flash` 从 `6.7%` 跃升至 **`46.7%`（`+40.0 pp`**，其中 1 脚丝印错位从 `1/9 +3fp` 跃升至 **`7/9 0fp`**；\*其 `G1` 唯一 1 处命中系通过 `slice --rev a/b` 对比双版本丝印包围盒合法推断，单版本板为 `0/13`）；② `deepseek-v4.1-flash` 在视觉 1 脚识别（`7/9 0fp`）与钢网锡膏（`4/4 0fp`）表现稳健并完整拿下 `X-04`/`X-06`/`X-11`，但受限于 4 层板物理过报（`12/15` 处 `G2` 误报来自 `ir_drop`/`return_path`，推高干净板误报至 `75.0%`）以及 `0/4` 阻焊桥与隐藏角度后 `1/7` CPL 极性上限，总榜位列 `#9`（高于 `gpt-6-sol` 与 `gpt-6-luna`）；③ `X-02` 底层 `GBO` 被动件 `C12` 丝印偏移成为全员 **`0/11`** 未通关的「Boss 缺陷」，为后续模型演进保留清晰上限空间；④ †`gpt-6-luna` 在 `X-01` 触发 1 次误拒答按 0 重试原则保留为空提交；`deepseek-v4.1-flash G1` 有 5 场因 OpenCode Go 上游短时 HTTP `TIMEOUT`/`TRANSPORT` 通过 `--session-id` 无损续接原会话完成，全部 14 场 `G2` 均为一次自然通过。完整 7 大缺陷族明细、14 块分板矩阵与全员代理轨迹审计见 [`benchmarks/REPORT_V3.md`](benchmarks/REPORT_V3.md) 与 [`benchmarks/results_v3/leaderboard_v3.md`](benchmarks/results_v3/leaderboard_v3.md)。

---

## 立项目标验收表

| 验收维度 | 状态 | 复现命令 | 实测结果 |
|---|---|---|---|
| **1. 自由组合视觉显微镜与离线交互工作台** | ✅ 已完成 | `eprj3-lens view`（`--layers` / `--flip` / `--source` / `--compare` / `--grid` / `--minimap` / `--halo` / `--annotate`）与 `eprj3-lens workbench` | 纯离线 50–160 ms 生成高清 PNG；支持任意图层透明度、底面镜像、并排/洋葱差异对比；输出单文件 HTML5 交互工作台（见 `docs/images/` 与 `docs/*.html`） |
| **2. 统一毫米空间查询与只读 2D 物理分析** | ✅ 已完成 | `eprj3-lens summary` / `slice` / `physics ir-drop` / `sweep-copper` / `return-path` / `decoupling` | 全链路统一 mm 坐标系与 `.epcb2` `RULE` 解析；Case 4 改版前后 2D 压降求解 12–18 ms（`75.0 mV / 82.4°C` → `21.5 mV / 4.0°C`），回流绕行 `1.13x` → `0.93x` |
| **3. 可扩展规则框架（类 ESLint / pytest）** | ✅ 已完成 | `eprj3-lens check --list-rules`<br>`eprj3-lens check <proj> --profile <name> --rules examples/custom_rules_demo.py` | 18 条内置规则 + 4 套 YAML Profile（`universal` / `jlc-2l-std` / `jlc-4l-std` / `jlc-fpc`）+ `@rule` 外部插件机制，覆盖过孔咬盘、`GBS` 底层阻焊、`GTO` 矢量丝印、丝印位号归属与 `RULE.SOLDER` 零扩窗继承 |
| **4. CLI / MCP / Python SDK 与独立 Skill** | ✅ 已完成 | `eprj3-lens --help`<br>`eprj3-lens --mcp stdio` | 完整 CLI（含接触表与跨版本 `diff`）、7 工具纯只读 stdio MCP、可复用 Python 模块，配套审板指南与反早停清单 [`skills/eprj3-lens/SKILL.md`](skills/eprj3-lens/SKILL.md) |
| **5. 公开可复现案例与自动化测试** | ✅ 已完成 | `pytest -v`<br>`lceda-pro format validate --file examples/.../*.epcb2` | 4 组开源示例共 10/10 个 `.epcb2`/`.esch2` 文件全部通过 `lceda-pro format validate`；`pytest -v` 38/38 PASS |
| **6. 多模型真实电路板 Benchmark** | ✅ 已完成 | `python -m benchmarks.grade_v3 --scan-results benchmarks/results_v3 --blind-map benchmarks/results_v3/blind_maps --leaderboard benchmarks/results_v3/leaderboard_v3.md` | 三套基准累计覆盖 **Anthropic / Google / OpenAI / DeepSeek 四大厂商**：**`v1.0`** 11 模型 3 厂商 408 份提交（[`REPORT.md`](benchmarks/REPORT.md)）；**`v2-Hard`** 11 模型 3 厂商 112 组统一零提示盲审（[`REPORT_V2.md`](benchmarks/REPORT_V2.md)）；**`v3-Extreme`** 3 大厂商 11 模型 `G2` + 三厂商 `G1` 共 196 场加固保险库盲审，打破 100% 饱和（`14.3%–85.7%`），三厂商纯视觉召回均大幅跃升（`neon` / `astra` `+86.7 pp`，`deepseek-v4.1-flash` `+40.0 pp`）（[`REPORT_V3.md`](benchmarks/REPORT_V3.md)） |

---

## 项目结构

```text
eprj3-lens/
├── LICENSE
├── README.md
├── SKILL.md
├── skills/eprj3-lens/SKILL.md     # Agent 审板流程指南
├── examples/                      # 4 组开源可复现示例工程 + 自定义规则示例
├── benchmarks/                    # 真实电路板盲测基准套件（v1 / v2-Hard / v3-Extreme）、确定性评分器与 4 大厂商分析报告
├── docs/                          # 示例渲染图、Benchmark 对比图与离线 HTML5 交互工作台
├── tests/                         # 单元测试、基准防作弊与端到端测试（38/38 PASS）
└── src/eprj3_lens/
    ├── models.py                  # 统一毫米坐标系 BoardModel & FabPack 数据模型
    ├── parsers/                   # .epcb2/.esch2（含 RULE 块）与 RS-274X Gerber/Excellon/BOM/CPL 解析器
    ├── spatial.py                 # Shapely 空间索引与按需切片
    ├── analysis.py                # 地平面连通域、过孔净空、丝印压盘、补强净空几何分析
    ├── diff.py                    # 跨版本只读结构化对比与源码-光绘脱节热点引擎
    ├── rules/                     # @rule 引擎、内置规则与 4 套 YAML Profile
    ├── physics/                   # 只读 2D 压降/温升求解器、跨分割回流与去耦回路分析
    ├── renderer/                  # 离线 PNG 显微镜、批量接触表渲染器与单文件 HTML5 工作台生成器
    ├── verifier.py                # 规则检查兼容入口
    ├── cli.py                     # CLI 入口
    └── mcp_server.py              # 7 工具只读 stdio MCP 服务
```

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
