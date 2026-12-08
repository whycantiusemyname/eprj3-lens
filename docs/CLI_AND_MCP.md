# CLI、7 工具 MCP、Python SDK 与公开示例参考

> 返回主文档：[README.md](../README.md) · 规则与 Profile：[RULES_AND_PROFILES.md](RULES_AND_PROFILES.md) · 视觉图集：[VISUAL_GALLERY.md](VISUAL_GALLERY.md)

`eprj3-lens` 严格奉行**少原语、强正交组合、100% 纯只读**设计，将客观检查与成像能力暴露为统一的 CLI、原生 stdio MCP（7 个只读工具）与可复用 Python SDK，审板工作流与反早停清单则独立维护在 [`skills/eprj3-lens/SKILL.md`](../skills/eprj3-lens/SKILL.md)。

---

## 1. CLI 子命令完整速查

```text
eprj3-lens {summary, slice, view, check, verify, diff, workbench, physics, mcp}
```

### 1.1 空间语义查询（`summary` / `slice`）

将 `.epcb2`、同级 `.esch2`（含 `value`/`mpn`/`pin_name` 与 `.epcb2` `RULE` 设计规则）、Gerber 与 Excellon 统一换算到右手毫米（mm）坐标系：

```bash
# 全板紧凑概览（尺寸、层定义、器件/过孔/铜皮统计、RULE 规则块）
eprj3-lens summary <project> [--json-out summary.json]

# 按单器件 / 批量位号 / 坐标半径邻域 / 网络 / 坐标框切片，可选按层过滤（1=TOP, 2=BOT, 3=TOP_SILK）
eprj3-lens slice <project> --focus U1 --margin 2.0
eprj3-lens slice <project> --refs U1,U3,C27 --layer 2
eprj3-lens slice <project> --at 15.0,12.5 --radius 1.5 --layer 2
eprj3-lens slice <project> --net SPI_CLK --bbox 0,0,40,26 --json-out slice.json
```

### 1.2 离线视觉显微镜与批量接触表（`view`）

| 能力类别 | 关键选项 | 说明 |
|---|---|---|
| **图层与预设** | `--preset {all,top_check,bottom_check,smt_stencil,silk_check,fpc_stiffener,copper_top,copper_bot}`<br>`--layers "GTL:0.9,GBL:0.25,GTS:0.55,GTP:0.75,GTO:0.95,DRL:1.0"` | 自由指定任意层叠与透明度，默认纯离线 50–160 ms 出图 |
| **视野聚焦** | `--focus U1` 或 `--focus U1,R1,C2`（多器件并集）<br>`--net <NET>` / `--bbox x1,y1,x2,y2` / `--margin` / `--scale` | 支持单器件、多器件并集、网络或显式 mm 矩形框聚焦 |
| **批量接触表** | `--contact-sheet`<br>`--focus-group {active_ics,all_ics,polarized,top_ics,bottom_ics,connectors,passives,top_all,bottom_all}`<br>`--focus-grid U1,U2,Q1` / `--cols` / `--tile-size` / `--max-tiles` / `--page` | 自动按器件所在面切换 `TOP` 正视与 `BOT (MIRRORED)` 镜像，统一叠加 `pin1,pin_num,cpl_arrow,gto_strokes` 与毫米比例尺 |
| **底面与双源对比** | `--flip` / `--source {eprj3,gerber}`<br>`--compare <proj_or_gerber>` `--compare-mode {side_by_side,onion_diff}` `--compare-layer GTL`<br>`--diff-gerber <gerber>` `--diff-layer GTP` | 水平镜像底面视角；支持源码 vs 真光绘并排、跨版本单层洋葱皮差分与像素 XOR 差分 |
| **纯事实辅助叠加** | `--grid 0.5` / `--minimap`<br>`--halo "pad:+0.15,mask:+0.15:#00e5ff,outline:-0.5:#ff5252,stiffener:0.80"`<br>`--annotate "pin1,pin_num,net,refdes,cpl_arrow,gto_strokes"` | `pad:+X` 从铜焊盘外扩、`mask:+X` 从有效阻焊开窗外扩，零猜测几何事实叠加 |
| **单网/孤岛/物理叠加** | `--highlight-nets VBUS,SPI_CLK --dim-others 0.15`<br>`--color-by-island GND --island-layer 2`<br>`--overlay {ir_drop,return_path,decoupling}` | 单网高亮、地平面连通域荧光分色与 2D 物理场热像/路径叠加 |

### 1.3 规则体检（`check` / `verify`）

```bash
eprj3-lens check --list-rules
eprj3-lens check --explain gerber.solder_mask_top

eprj3-lens check <project> \
  --profile universal \
  --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv \
  --out-dir out/check --json-out out/check_summary.json

# 快速跳过外部 ~30s lceda-pro 格式校验（显式记为 SKIPPED）；加 --full-json 在 stdout 输出未裁剪报告
eprj3-lens check <project> --profile jlc-4l-std --no-format-validate --full-json

# 启停规则、覆盖参数与加载自定义 @rule 插件
eprj3-lens check <project> --profile jlc-fpc \
  --select geometry --ignore geometry.silk_on_pad \
  --param fpc.stiffener_via_clearance.min_clearance_mm=1.0 \
  --rules examples/custom_rules_demo.py
```

### 1.4 跨版本只读对比与 CI 回归门禁（`diff`）

结构化列出器件、焊盘、过孔（附 3 mm 内最近器件）、丝印（位号文本与封装内 1 脚点）、铜皮走线、CPL、BOM 与逐层 Gerber 变更，直接暴露 `GERBER_ONLY_CHANGE` 与 `SOURCE_CHANGED_WITHOUT_GERBER_UPDATE`：

```bash
# 全量跨版本对比 + 自动按面镜像渲染 Top 8 热点（side_by_side + onion_diff）
eprj3-lens diff <rev_a> <rev_b> \
  --gerber-a rev_a/fab/Gerber.zip --gerber-b rev_b/fab/Gerber.zip \
  --cpl-a rev_a/fab/CPL.csv --cpl-b rev_b/fab/CPL.csv \
  --bom-a rev_a/fab/BOM.csv --bom-b rev_b/fab/BOM.csv \
  --out-dir out/diff --render --render-mode both --max-hotspots 8

# CI 回归门禁（按 resolved/persisted/regressed 判定新增 ERROR，回归则返回退出码 1）
eprj3-lens diff <rev_a> <rev_b> --gate [--check-a a.json --check-b b.json] --json-out out/diff_gate.json
```

### 1.5 离线交互工作台（`workbench`）

```bash
eprj3-lens workbench <project> -o workbench.html \
  --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv \
  --compare <rev_b_project> \
  --ir-net VBUS --current 2.0 --copper 1oz --substrate FR4 \
  --return-signal CLK_100M --ref-net GND
```

### 1.6 只读 2D 物理分析（`physics`）

```bash
# 2D 直流压降、电流密度与 IPC-2152 走线/过孔温升
eprj3-lens physics ir-drop <project> --net VBUS --current 2.0 --voltage 5.0 \
  --copper 1oz --substrate FR4 -o ir_drop.png --json-out ir_drop.json

# 多档铜厚敏感度扫描（支持 --substrate / --board-thickness 锁定基材保证压降单调性）
eprj3-lens physics sweep-copper <project> --net VBUS --current 2.0 \
  --coppers 1/3oz,1/2oz,1oz,2oz --substrate FR4 --out-dir out/sweep

# 高速信号跨参考地分割检测与 8 邻域 Dijkstra 测地回流绕行比
eprj3-lens physics return-path <project> --signal CLK_100M --ref GND \
  -o return_path.png --json-out return_path.json

# IC–去耦电容 3D 铜皮回路长度与寄生电感估算（支持 -o 渲染路径叠加图、--profile / --nets / --all-pairs）
eprj3-lens physics decoupling <project> --profile jlc-4l-std \
  --nets +3V3,VBUS -o decoupling.png --json-out decoupling.json
```

---

## 2. 原生 stdio MCP 服务（7 个纯只读工具）

在任意支持 MCP 的客户端（Claude Desktop、Cursor、T3 Code、Codex 等）配置：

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

也可以直接运行 `eprj3-lens mcp` 或 `python -m eprj3_lens --mcp stdio`。服务仅暴露以下 **7 个 100% 纯只读工具**（定义见 [`src/eprj3_lens/mcp_server.py`](../src/eprj3_lens/mcp_server.py)）：

| # | MCP 工具名 | 对应 CLI | 核心参数与返回能力 |
|---|---|---|---|
| 1 | `inspect_board_summary` | `summary` | 输入 `project_path`，返回整板 mm 尺寸、层栈、对象计数、关键器件与 `.epcb2` `RULE` 摘要 JSON |
| 2 | `slice_region` | `slice` | 支持 `component` / `refs` / `net` / `bbox_mm` / `at_xy_mm` + `radius_mm` / `layer_id`，返回含旋转焊盘 `bbox_mm` 与 `.esch2` `value`/`mpn`/`pin_name` 的紧凑切片 |
| 3 | `render_view` | `view` | 单视野显微镜、批量接触表（`contact_sheet`/`focus_grid`/`focus_group`）、真光绘渲染、双源 `side_by_side`/`onion_diff`、光绘 XOR 与 2D 物理叠加出图 |
| 4 | `run_checks` | `check` | 执行 18 条内置规则 / 4 套 Profile / `external_rules` 插件；默认返回 `< 8 KB` 紧凑汇总，`full_json=True` 返回全量，支持 `no_format_validate=True` |
| 5 | `generate_workbench` | `workbench` | 输出单文件离线 HTML5 交互工作台，可选嵌入 Gerber、改版对比、规则发现与 IR-Drop / 回流图层 |
| 6 | `analyze_physics` | `physics` | 一站式执行 2D `ir_drop`、`sweep_coppers`、`return_path` 与 `decoupling_loops`，支持 `output_path` / `out_dir` 直接渲染叠加 PNG |
| 7 | `diff_revisions` | `diff` | Rev A → Rev B 跨版本结构/光绘不同步差分、排名热点出图（`render=True`）及 CI 回归门禁（`gate=True`） |

---

## 3. Python SDK 模块概览

`pip install -e .` 后可直接导入以下只读模块进行脚本化集成：

| 模块 | 主要公开接口 | 用途 |
|---|---|---|
| `eprj3_lens.parsers` | `parse_eprj3`, `load_fab_pack`, `parse_gerber_text`, `parse_excellon_text` | 解析 `.eprj3`/`.epcb2`/`.esch2` 与真实 RS-274X Gerber / Excellon / BOM / CPL |
| `eprj3_lens.spatial` | `board_summary`, `slice_board`, `pad_to_polygon`, `track_to_polygon`, `via_to_polygon` | 统一 mm 坐标 Shapely 几何构造与空间查询 |
| `eprj3_lens.rules` | `rule`, `CheckContext`, `Finding`, `run_checks`, `summarize_check_report` | 规则注册、Profile 执行、摘要压缩与自定义插件扩展 |
| `eprj3_lens.renderer` | `RenderOptions`, `ContactSheetOptions`, `render_board_view`, `render_contact_sheet`, `generate_workbench_html` | 离线 PNG 显微镜、批量接触表与单文件 HTML5 工作台渲染 |
| `eprj3_lens.diff` | `diff_boards`, `diff_revisions`, `summarize_diff_report` | 跨版本结构与光绘不同步差分及 CI 回归门禁 |
| `eprj3_lens.physics` | `StackupConfig`, `RailConfig`, `ReturnPathSpec`, `solve_rail_ir_drop`, `sweep_copper_weights`, `analyze_return_path`, `evaluate_all_decoupling_loops` | 2D 稀疏电阻网压降/温升、跨分割测地回流与 3D 去耦环路分析 |

---

## 4. 公开示例工程与一键复现（`examples/`）

`examples/` 目录包含 **4 组开源可复现工程**（共 **10/10 个 `.epcb2` 与 `.esch2` 文件**，均通过 `lceda-pro format validate` 校验并自带完整 Gerber/BOM/CPL 生产包）：

| 示例目录 | 演示场景 | 一键复现命令 | 预期结果 |
|---|---|---|---|
| [`examples/case1_ghost_writeback_and_wrong_layer`](../examples/case1_ghost_writeback_and_wrong_layer) | 原理图与 PCB 同 UUID 封装锡膏不一致、自定义锡膏误画在装配层 `L9`、重复 PTH 钻孔文件 | `eprj3-lens check examples/case1_ghost_writeback_and_wrong_layer --gerber examples/case1_ghost_writeback_and_wrong_layer/fab/Gerber_case1_ghost_writeback_and_wrong_layer.zip --bom examples/case1_ghost_writeback_and_wrong_layer/fab/BOM_case1_ghost_writeback_and_wrong_layer.csv --cpl examples/case1_ghost_writeback_and_wrong_layer/fab/CPL_case1_ghost_writeback_and_wrong_layer.csv` | `FAIL (6 ERROR)`：检出幽灵回灌、错层 0% 锡膏、EPAD 100% 过量与重复钻孔 |
| [`examples/case2_high_density_visual_inspection`](../examples/case2_high_density_visual_inspection) | 底层 `GND` 三孤岛与 `0.20 mm` 细颈、非 EPAD 焊盘内过孔、底层 `R3` 阻焊、丝印压盘、补强边骑跨 | `eprj3-lens check examples/case2_high_density_visual_inspection --profile universal --gerber examples/case2_high_density_visual_inspection/fab/Gerber_case2_high_density_visual_inspection.zip --bom examples/case2_high_density_visual_inspection/fab/BOM_case2_high_density_visual_inspection.csv --cpl examples/case2_high_density_visual_inspection/fab/CPL_case2_high_density_visual_inspection.csv` | `universal`：`FAIL`；切换 `--profile jlc-fpc` 后同步增报 FPC 补强边骑跨 |
| [`examples/case3_clean_production_ready`](../examples/case3_clean_production_ready) | 双端同步、EPAD 四格降锡膏（51.8%）、完整 `GTS/GBS/GTO`、完整地平面、补强内退 ≥ 2.0 mm | `eprj3-lens check examples/case3_clean_production_ready --profile jlc-fpc --gerber examples/case3_clean_production_ready/fab/Gerber_case3_clean_production_ready.zip --bom examples/case3_clean_production_ready/fab/BOM_case3_clean_production_ready.csv --cpl examples/case3_clean_production_ready/fab/CPL_case3_clean_production_ready.csv` | `PASS (0 ERROR, 0 WARN)`，源码与真光绘 `GTP` 像素对比 `IoU = 100.0%` |
| [`examples/case4_physics_ir_thermal_return_path`](../examples/case4_physics_ir_thermal_return_path) | 两块独立对照板：`before/`（窄颈+单过孔+时钟跨槽）vs `redesigned/`（宽母线+3 联过孔+连续地平面） | `eprj3-lens physics ir-drop examples/case4_physics_ir_thermal_return_path/before --net VBUS --current 2.0 --copper 1oz`<br>`eprj3-lens physics ir-drop examples/case4_physics_ir_thermal_return_path/redesigned --net VBUS --current 2.0 --copper 1oz` | `before`：`75.0 mV / ΔT 82.4°C [BLOCKER]`、`1 split / 1.13x`<br>`redesigned`：`21.5 mV / ΔT 4.0°C [OK]`、`0 splits / 0.93x [OK]` |

### 运行自动化测试套件

当前仓库共 **61 项自动化测试（`61/61 PASS`）**，覆盖纯只读边界、`.epcb2`/`.esch2`/Gerber/Excellon 解析、自由组合渲染与批量接触表、跨版本 `diff --gate`、18 条规则与 4 套 Profile（含 v1.6.1 跨层阻焊桥/露铜/过孔盖油）、外部 `@rule` 插件、MCP 合约同步、基准防作弊沙箱及 4 组示例端到端校验：

```bash
pytest -v
```
