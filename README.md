<div align="center">

# eprj3-lens

**给 AI Agent 的只读 PCB 显微镜，把嘉立创 EDA 专业版工程、Gerber、钻孔和贴片资料放在同一个毫米坐标系里核对。**

> `#嘉立创EDA AI生态热身赛` · [项目介绍](https://lens.madoka.site/) · [▶ 在线演示 · 2 分 30 秒](https://lens.madoka.site/#video) · [原片与复现包](https://github.com/whycantiusemyname/eprj3-lens/releases/tag/demo-iris)

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Read-Only](https://img.shields.io/badge/Design-Pure%20Read--Only-0969DA)](#系统架构)
[![Pytest](https://img.shields.io/badge/pytest-acceptance-2EA043)](tests/test_readme_examples.py)
[![Rules](https://img.shields.io/badge/Rules-18%20Built--in%20%7C%204%20Profiles-D97706)](docs/RULES_AND_PROFILES.md)
[![MCP stdio](https://img.shields.io/badge/MCP-7%20Read--Only%20Tools-8A2BE2)](docs/CLI_AND_MCP.md)

[为什么需要 eprj3-lens](#为什么需要-eprj3-lens) · [视觉精选](#视觉精选) · [快速上手](#快速上手) · [目标验收表](#目标验收表) · [716 场盲测实证](#多模型盲测实证一览) · [文档导航](#文档导航)

</div>

![4 层 USB3.0 PDHUB 的 11 颗器件特写，顶面正视，底面镜像](docs/images/contact_sheet_b1_active_ics.png)

*`view --contact-sheet --focus-group active_ics` 一次查看 11 颗器件。顶面正视，底面自动镜像。图里的丝印来自 Gerber，1 脚标记和贴片方向箭头帮助核对极性。*

---

## 为什么需要 `eprj3-lens`？

例如，设计里 U1 的散热焊盘画了四格锡膏，发给钢网厂的 Gerber 却是一整块。Lens 可以按位号查到设计定义，量出生产文件的覆盖率，再给出同一位置的局部对比图。嘉立创 EDA 负责编辑、原生 DRC 与导出，Agent 结合设计意图判断差异是否需要处理。

| 要核实的问题 | `eprj3-lens` 的确定性与视觉闭环 |
|---|---|
| **源码与真光绘脱节**：`.esch2`/`.epcb2` 封装幽灵回灌、锡膏误画在装配层 `L9/L10`、改完源码忘重导 Gerber | `file.ghost_writeback` / `file.wrong_layer_paste` + `gerber.paste_coverage` 像素求交 + `side_by_side` / `XOR` 双源对比 |
| **跨层阻焊与过孔工艺隐患**：`RULE.SOLDER` 零扩窗继承、异网阻焊桥合并、走线露铜、非 EPAD 过孔咬盘/开窗异常 | `v1.6.1` 跨层 `gerber.solder_mask_top/bottom` + `geometry.via_pad_clearance` + `--halo "mask:+0.15:#00e5ff"` 阻焊安全环 |
| **视觉极性与底面镜像错觉**：1 脚丝印错位、CPL 贴片旋转角跳变、密排阻容位号归属漂移、背面元件左右看反 | `view --contact-sheet` 自动按面镜像 + `pin1/cpl_arrow/gto_strokes` 标注 + `geometry.silk_designator_ownership` |
| **地平面与电源/回流物理隐患**：底层 `GND` 断裂孤岛与细颈、电源窄颈/单过孔过热、高速时钟跨槽绕行、去耦环路过长 | 3D 过孔缝合 `geometry.gnd_islands` + 毫秒级 2D `ir-drop` / `sweep-copper` / `return-path` / `decoupling -o` 可视化 |
| **改版回归与静默漏改**：Rev A→B 人工肉眼比对漏看丝印/CPL/过孔回归或只改源码未重出光绘 | `diff --render --gate` 结构化清点全要素 + 逐层标出单侧变化，按局部变化框复核 + CI 新增 `ERROR` 门禁 |

---

## 系统架构

```mermaid
flowchart LR
    IN1["EasyEDA Pro 工程<br/>.eprj3 / .epcb2 / .esch2"] --> CORE
    IN2["生产包 FabPack<br/>RS-274X Gerber / DRL / BOM / CPL"] --> CORE

    subgraph CORE["eprj3-lens 纯只读内核 (100% Read-Only)"]
        direction TB
        IR["统一毫米空间 IR + .esch2 语义<br/>BoardModel / Shapely / RULE 块"]
        RULES["规则引擎 (18 规则 + 4 YAML Profiles)<br/>file / geometry / gerber / profiles + @rule"]
        PHYS["只读 2D 物理求解器<br/>IR-Drop / IPC-2152 / Return-Path / Decoupling"]
        REND["离线渲染与差分引擎<br/>显微镜 / Contact Sheet / HTML5 / diff"]
        IR --> RULES
        IR --> PHYS
        IR --> REND
    end

    CORE --> OUT1["离线视觉产物<br/>显微镜 PNG / 批量接触表 / 单文件 HTML5"]
    CORE --> OUT2["确定性门禁与接口<br/>CLI / 7 工具 stdio MCP / Python SDK / CI --gate"]
```

---

## 视觉精选

> 单张局部显微镜纯离线 **50–160 ms** 出图；完整 15+ 样张与复现命令见 [**`docs/VISUAL_GALLERY.md`**](docs/VISUAL_GALLERY.md)，或直接在浏览器打开仓库内置的单文件交互工作台：[**制造检查工作台**](docs/case2_workbench.html) · [**物理与改版对比工作台**](docs/case4_physics_workbench.html)。

| 自由组合显微镜（透明叠层 + 0.5 mm 网格 + 小地图 + 焊盘环 + P1/CPL/GTO） | 多器件并集视野（`--focus U1,R1,C2`）+ 阻焊开窗光环（`--halo mask:+0.15`） |
|---|---|
| ![高密器件局部显微镜](docs/images/view8a_composable_minimap_grid_halo_pin1_cpl.png) | ![多器件并集视野与阻焊光环](docs/images/view10_mask_halo_multifocus.png) |

| 源码 vs 真光绘并排对比（左：源码四格降锡膏；右：光绘实心满铺锡膏） | 改版前后洋葱皮差异（绿：未变；琥珀：新增宽母线与 3 联并联过孔） |
|---|---|
| ![源码与真光绘并排对比](docs/images/view8c_source_vs_gerber_side_by_side.png) | ![改版前后洋葱皮差异](docs/images/view8d_case4_before_vs_redesigned_onion_diff.png) |

| 2D 电源轨压降与温升热像（改版前 `75.0 mV / ΔT 82.4°C` → 改版后 `21.5 mV / 4.0°C`） | 去耦路径对照。U1 到 C2 可追踪供电与回流，U1 到 C1 缺少回流路径 |
|---|---|
| ![电源轨改版前热像图](docs/images/view7a_case4_ir_drop_before.png) | ![3D 去耦回路路径叠加图](docs/images/view9_decoupling_loop_overlay.png) |

---

## 快速上手

使用 Python 3.10 及以上版本，在仓库根目录运行。下面四组示例是仓库自带的合成工程和生产文件，无需登录、模型密钥或真实板缓存。

```bash
git clone https://github.com/whycantiusemyname/eprj3-lens.git
cd eprj3-lens
python -m pip install -e ".[dev]"
```

## 目标验收表

| 示例 | 要验证的能力 | 预期结果 |
|---|---|---|
| 1 · 错层锡膏 | 用源工程与实际钢网、钻孔文件交叉检查 | `FAIL`，7 个错误。包括 U1 散热焊盘锡膏过量、U2 错层和重复钻孔 |
| 2 · 局部观察 | 按位号聚焦并叠加光绘丝印 | 生成 `u1.png`，JSON 给出窗口的毫米范围和视图方向 |
| 3 · 对照板 | 按位号关联 PCB、BOM 和贴片坐标表（CPL），再按 `jlc-fpc` 检查 | 查询只返回 U1 的器件信息和两表记录。检查为 `PASS`，0 错误、0 警告 |
| 4 · 改版量化 | 固定 VBUS 负载 2 A 和铜厚 1 oz，比较两个版本的估算压降 | 改版前约 75.0 mV，改版后约 21.5 mV |

逐条运行以下命令，或用 `python -m pytest -q tests/test_readme_examples.py` 自动核对。示例 1 和示例 4 的改版前命令会按预期返回退出码 2。没有安装 `lceda-pro` 时，外部格式校验标为 `SKIPPED`。规则通过只代表已执行的检查未发现问题。

```bash
# 1
eprj3-lens check examples/case1_ghost_writeback_and_wrong_layer --gerber examples/case1_ghost_writeback_and_wrong_layer/fab/Gerber_case1_ghost_writeback_and_wrong_layer.zip --bom examples/case1_ghost_writeback_and_wrong_layer/fab/BOM_case1_ghost_writeback_and_wrong_layer.csv --cpl examples/case1_ghost_writeback_and_wrong_layer/fab/CPL_case1_ghost_writeback_and_wrong_layer.csv

# 2
eprj3-lens view examples/case2_high_density_visual_inspection --focus U1 --preset top_check --gerber examples/case2_high_density_visual_inspection/fab/Gerber_case2_high_density_visual_inspection.zip --annotate pin1,gto_strokes -o u1.png

# 3
eprj3-lens slice examples/case3_clean_production_ready --refs U1 --detail component --bom examples/case3_clean_production_ready/fab/BOM_case3_clean_production_ready.csv --cpl examples/case3_clean_production_ready/fab/CPL_case3_clean_production_ready.csv
eprj3-lens check examples/case3_clean_production_ready --profile jlc-fpc --gerber examples/case3_clean_production_ready/fab/Gerber_case3_clean_production_ready.zip --bom examples/case3_clean_production_ready/fab/BOM_case3_clean_production_ready.csv --cpl examples/case3_clean_production_ready/fab/CPL_case3_clean_production_ready.csv

# 4
eprj3-lens physics ir-drop examples/case4_physics_ir_thermal_return_path/before --net VBUS --current 2.0 --copper 1oz
eprj3-lens physics ir-drop examples/case4_physics_ir_thermal_return_path/redesigned --net VBUS --current 2.0 --copper 1oz
```

[更多查询和改版对比示例](docs/CLI_AND_MCP.md) · [真实板数据来源与重建方法](benchmarks/README.md#真实板复现)

**接入 AI Agent（7 工具纯只读 stdio MCP + 审板 Skill）**：在 MCP 客户端加入以下配置，配套审板指南与反早停清单见 [`skills/eprj3-lens/SKILL.md`](skills/eprj3-lens/SKILL.md)（与根目录 [`SKILL.md`](SKILL.md) 字节级同步）。

```json
{
  "mcpServers": {
    "eprj3-lens": { "command": "eprj3-lens", "args": ["--mcp", "stdio"] }
  }
}
```

---

## 多模型盲测实证一览

基于 **OSHWHub 嘉立创 EDA 专业版开源真实工程**，我们在隔离真值与红队轨迹审计沙箱中完成了三代基准、覆盖 **Anthropic / Google / OpenAI / DeepSeek 四大厂商共 716 场独立盲审**：

![v3-Extreme 3 大厂商 11 模型盲审天梯与三厂商纯视觉消融](docs/images/benchmark_v3_extreme_zh.png)

| 基准代际 | 评测规模与隔离边界 | 覆盖厂商 | 关键实证结果 | 详细报告 |
|---|---:|---|---|---|
| **`v1.0`** | **408 场**（24 任务 / 82 字段 / 16 物理指标） | Anthropic / Google / OpenAI（11 模型） | 三旗舰 `G0→G2` 物理量化 **`+87.5 ~ +93.8 pp`**；**9/11 模型**达 **100% F1 / 0% FPR** | [`REPORT.md`](benchmarks/REPORT.md) |
| **`v2-Hard`** | **112 场**（8 块 65–156 器件板统一零提示盲审） | OpenAI / Google / DeepSeek（11 模型） | 三厂商 `G1→G2` F1 **`+33.3 ~ +42.3 pp`**、整板全对 **`+62.5 ~ +75.0 pp`**；全员 **0% FPR** | [`REPORT_V2.md`](benchmarks/REPORT_V2.md) |
| **`v3-Extreme`** | **196 场**（14 板 / 29 缺陷 / 15 纯视觉 / `N=4` 干净板，对称保险库） | Google / OpenAI / DeepSeek（11 模型） | 打破 100% 饱和（`14.3%–85.7%`）；开放 `view+diff` 纯视觉召回 **`+86.7 pp`**（`0%→86.7%`），`gemini-4-neon` 达 **96.4% F1 / 0% FPR** | [`REPORT_V3.md`](benchmarks/REPORT_V3.md) |

> [四家厂商的样例、预期结果与离线复核命令](benchmarks/README.md#模型验收与离线复核) · 完整三代天梯、三厂商消融明细与红队方法学披露见 [**`docs/BENCHMARKS.md`**](docs/BENCHMARKS.md)。

---

## 文档导航

| 文档 | 内容概览 |
|---|---|
| [**视觉显微镜与物理场图集**](docs/VISUAL_GALLERY.md) | 全部 15+ 显微镜、接触表、双源/洋葱皮差分、地平面孤岛、2D 热像与 3D 去耦图及复现配方 |
| [**CLI、7 工具 MCP 与示例参考**](docs/CLI_AND_MCP.md) | 全部子命令参数速查、7 个只读 MCP 工具表、Python SDK 接口、4 组 `examples/` 一键复现与 `pytest` |
| [**18 条规则、4 套 Profile 与插件指南**](docs/RULES_AND_PROFILES.md) | 模块化规则架构、18 条规则与 4 套 YAML Profile 精确参数对照表、`--explain` 调参与 15 行 `@rule` 插件教程 |
| [**三代 Benchmark 全景报告**](docs/BENCHMARKS.md) | `v1.0` / `v2-Hard` / `v3-Extreme` 716 场盲审完整天梯、三厂商消融与复核命令 |
| [**基准反哺工具演进实录**](docs/TOOL_EVOLUTION_FROM_BENCH.md) | 从真实多模型审板轨迹中提炼 `check` 上下文瘦身、批量接触表与原生 `diff` 的工程演进记录 |
| [**Agent 审板 Playbook (`SKILL.md`)**](skills/eprj3-lens/SKILL.md) | 局部查询配方、全板检查清单与多缺陷防漏检提示 |

---

## 项目结构

```text
eprj3-lens/
├── README.md / SKILL.md / LICENSE
├── skills/eprj3-lens/SKILL.md       # Agent 审板流程指南（与根目录 SKILL.md 字节同步）
├── docs/                            # 专题文档、示例渲染图集与离线 HTML5 交互工作台
├── examples/                        # 4 组开源可复现工程（10/10 通过 format validate）+ custom_rules_demo.py
├── benchmarks/                      # 三代真实板盲测基准（v1 / v2-Hard / v3-Extreme）与 4 厂商报告
├── tests/                           # 单元测试、防作弊审计与端到端回归套件
└── src/eprj3_lens/
    ├── models.py / spatial.py / analysis.py / diff.py / cli.py / mcp_server.py
    ├── parsers/                     # .epcb2/.esch2（含 RULE 块）与 RS-274X Gerber/Excellon/BOM/CPL
    ├── rules/                       # core.py, _helpers.py, builtin_{file,geometry,gerber,profiles}.py + 4 YAML Profiles
    ├── physics/                     # 2D 稀疏网压降/IPC-2152 温升、8 邻域测地回流与 3D 去耦环路
    └── renderer/                    # 离线 PNG 显微镜、批量接触表与单文件 HTML5 工作台
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
