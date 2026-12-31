# CLI、7 工具 MCP、Python SDK 与公开示例参考

> 返回主文档：[README.md](../README.md) · 规则与 Profile：[RULES_AND_PROFILES.md](RULES_AND_PROFILES.md) · 视觉图集：[VISUAL_GALLERY.md](VISUAL_GALLERY.md)

`eprj3-lens` 严格奉行**少原语、强正交组合、100% 纯只读**设计，将客观检查与成像能力暴露为统一的 CLI、原生 stdio MCP（7 个只读工具）与可复用 Python SDK，审板工作流与反早停清单则独立维护在 [`skills/eprj3-lens/SKILL.md`](../skills/eprj3-lens/SKILL.md)。

---

## 1. CLI 子命令完整速查

```text
eprj3-lens {summary, slice, view, check, verify, diff, workbench, physics, mcp}
```

### 1.1 空间语义查询（`summary` / `slice`）

工程含多块 PCB 时，请直接指定目标 `.epcb2`。传入目录或 `.eprj3` 时，解析器会选择排序后的第一块 PCB。用 `summary` 的 `epcb_path` 确认选中了哪块板。摘要包括板框尺寸、对象计数、分层走线和填充统计，以及按焊盘数量排序的前 12 个器件。需要原始层定义和设计规则时，通过 Python 读取 `BoardModel.layers` 和 `BoardModel.design_rules`。

| 想查什么 | 调用 | 输出范围 |
|---|---|---|
| 位号、封装、面别、角度 | `slice board.epcb2 --refs U1,C1 --detail component` | 仅器件记录，含毫米边界框 |
| 焊盘和引脚网络 | `slice board.epcb2 --focus U1 --detail pads` | 器件及其焊盘，可按 `--layer` 过滤 |
| 单个网络 | `slice board.epcb2 --net GND --detail net` | 该网的焊盘、关联器件、走线分组、过孔、填充与铺铜 |
| 周边几何 | `slice board.epcb2 --focus U1 --margin 2` | 默认 `spatial`，视窗内可含其他网络 |
| 坐标附近或矩形内 | `slice board.epcb2 --at 15,12 --radius 1.5` 或 `--bbox 0,0,40,26` | 坐标和尺寸均为 mm |

表中命令前加 `eprj3-lens`。默认 `--net` 取网络的外接视窗，默认 `--refs` 保留位号附近的走线、过孔等几何上下文。精简查询可用 `--focus` 或 `--refs` 指定位号。批量查询部分命中时，`missing_refs` 列出未命中的位号。

```bash
eprj3-lens slice board.epcb2 --refs U1,U3 --detail component --bom BOM.csv --cpl CPL.csv
```

提供任一 CSV 后，`components[]` 各项附带 `bom` 和 `cpl` 两个字段。未提供该表时值为 `null`，有表但无相应位号时为 `[]`，多条匹配全部保留。CPL 的 `mid_x`、`mid_y` 为毫米，`layer` 保留表中面别，`rotation` 保留表中角度（度）。缺失或无法解析的数值显示为 `null`。Python 的 `CplEntry` 对这些字段返回 `None`，坐标不全时跳过该行的位移比较。核对底面器件时同时检查坐标原点、封装零度和观察方向，屏幕镜像不改变原始角度。

### 1.2 离线视觉显微镜与批量接触表（`view`）

| 能力类别 | 关键选项 | 说明 |
|---|---|---|
| **图层与预设** | `--preset {all,top_check,bottom_check,smt_stencil,silk_check,fpc_stiffener,copper_top,copper_bot}`<br>`--layers "GTL:0.9,GBL:0.25,GTS:0.55,GTP:0.75,GTO:0.95,DRL:1.0"` | 自由指定任意层叠与透明度，默认纯离线 50–160 ms 出图 |
| **视野聚焦** | `--focus U1` 或 `--focus U1,R1,C2`（多器件并集）<br>`--net <NET>` / `--bbox x1,y1,x2,y2` / `--margin` / `--scale` | 支持单器件、多器件并集、网络或显式 mm 矩形框聚焦 |
| **批量接触表** | `--contact-sheet`<br>`--focus-group {active_ics,all_ics,polarized,top_ics,bottom_ics,connectors,passives,top_all,bottom_all}`<br>`--focus-grid U1,U2,Q1` / `--cols` / `--tile-size` / `--max-tiles` / `--page` | 自动按器件所在面切换 `TOP` 正视与 `BOT (MIRRORED)` 镜像，统一叠加 `pin1,pin_num,cpl_arrow,gto_strokes` 与毫米比例尺 |
| **底面与双源对比** | `--flip` / `--source {eprj3,gerber}`<br>`--compare <proj_or_gerber>` `--compare-mode {side_by_side,onion_diff}` `--compare-layer GTL`<br>`--diff-gerber <gerber>` `--diff-layer GTP` | 水平镜像底面视角；支持源码 vs 真光绘并排、跨版本单层洋葱皮差分与像素 XOR 差分 |
| **辅助叠加** | `--grid 0.5` / `--minimap`<br>`--halo "pad:+0.15,mask:+0.15:#00e5ff,outline:-0.5:#ff5252,stiffener:0.80"`<br>`--annotate "pin1,pin_num,net,refdes,cpl_arrow,gto_strokes"` | `pad` 根据铜焊盘计算，`mask` 根据源工程的阻焊开窗计算。核实导出文件时加载 Gerber 的 GTS / GBS 层 |
| **单网/孤岛/物理叠加** | `--highlight-nets VBUS,SPI_CLK --dim-others 0.15`<br>`--color-by-island GND --island-layer 2`<br>`--overlay {ir_drop,return_path,decoupling}` | 单网高亮、地平面连通域荧光分色与 2D 物理场热像/路径叠加 |

默认接触表会启用 `gto_strokes`。在工程视图中，它用当前面的 Gerber 丝印（顶面 `GTO`、底面 `GBO`）替代该面的工程丝印。缺少对应光绘层时保留已选的工程丝印。要单独看工程丝印，可用 `--source eprj3 --layers GTO --annotate none`。

CLI 与 MCP 单图结果中的 `window_bbox_mm` 是视野框，`flipped` 是水平镜像状态，`source_mode` 标明主图来源。请求贴片方向箭头时，`cpl_arrow_sources` 区分来自贴片表的角度与回退到 PCB 的角度。对比两个 Gerber 时，`--source gerber --gerber A.zip --compare B.zip` 要同时给出两包。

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

精简报告按规则列出 `sample_messages`。若有定位信息，`sample_location.message_index` 从 0 开始指向其中一条示例，附带可用的 `component`、`bbox_mm` 或 `location_mm`，可直接配合 `view --focus`、`view --bbox` 或 `slice --at` 使用。全量结果见 `--out-dir` 下的 `check_report.json`，也可用 `--full-json --json-out report.json` 生成。自定义规则会执行 Python 代码，只加载可信的规则文件。

### 1.4 跨版本只读对比与 CI 回归门禁（`diff`）

结构化列出器件、焊盘、过孔（附 3 mm 内最近器件）、丝印（位号文本与封装内 1 脚点）、铜皮走线、CPL、BOM 与逐层 Gerber 变更，直接暴露 `GERBER_ONLY_CHANGE` 与 `SOURCE_CHANGED_WITHOUT_GERBER_UPDATE`：

```bash
# 全量跨版本对比 + 自动按面镜像渲染前 8 个热点（side_by_side + onion_diff）
eprj3-lens diff <rev_a> <rev_b> \
  --gerber-a rev_a/fab/Gerber.zip --gerber-b rev_b/fab/Gerber.zip \
  --cpl-a rev_a/fab/CPL.csv --cpl-b rev_b/fab/CPL.csv \
  --bom-a rev_a/fab/BOM.csv --bom-b rev_b/fab/BOM.csv \
  --out-dir out/diff --render --render-mode both --max-hotspots 8

# CI 回归门禁（按 resolved/persisted/regressed 判定新增 ERROR，回归则返回退出码 1）
eprj3-lens diff <rev_a> <rev_b> --gate --json-out out/diff_gate.json
```

**同层有变化时怎么继续查**

- `source_vs_gerber_desyncs` 指出图层级的单侧变化。某层在两端都有可定位的变化时，`local_changes` 分别列出 `source` 和 `gerber` 的变化框。每个 `bbox_mm` 的 `overlap` 表示它与对侧至少一个框相交或接触。图层级 `overlap` 只说明存在相交的框，不能据此确认所有变化一致。
- 摘要每层每侧最多列 3 个框，优先显示未相交的框。用 `source_count`、`gerber_count` 看总数，用 `--full-json` 看全部。没有可对照资料时，空列表无法证明同步。复核局部形状时，先确认两版原点、单位和方向一致，再用 `view --bbox` 放大。大块铺铜的边界框可能包含空白区域。
- `hotspots[].render_source` 标明热点图使用源工程还是 Gerber。对比所需的制造层缺失时，`hotspots[].onion_skipped` 记录跳过洋葱皮图的原因。`--gate` 只检查新增的规则 ERROR。传给 `--check-a` 和 `--check-b` 的文件必须是包含 `findings` 的完整检查报告。旧项跨越 ERROR 等级时分别计入已消失和新出现的问题。摘要中每组至多 10 项，`gate.counts` 为完整计数，`gate.truncated` 记录各组省略数。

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
| 1 | `inspect_board_summary` | `summary` | 输入 `project_path`，返回目标 PCB 路径、尺寸、对象计数、分层统计与主要器件 |
| 2 | `slice_region` | `slice` | 支持 `detail`、`bom_path`、`cpl_path`，可按 `component` / `refs` / `net` / `bbox_mm` / `at_xy_mm` + `radius_mm` / `layer_id`，返回含旋转焊盘 `bbox_mm` 与 `.esch2` `value`/`mpn`/`pin_name` 的紧凑切片 |
| 3 | `render_view` | `view` | 单视野显微镜、批量接触表（`contact_sheet`/`focus_grid`/`focus_group`）、真光绘渲染、双源 `side_by_side`/`onion_diff`、光绘 XOR 与 2D 物理叠加出图 |
| 4 | `run_checks` | `check` | 执行 18 条内置规则 / 4 套 Profile / `external_rules` 插件；默认返回紧凑汇总，`full_json=True` 返回全量，支持 `no_format_validate=True` |
| 5 | `generate_workbench` | `workbench` | 输出单文件离线 HTML5 交互工作台，可选嵌入 Gerber、改版对比、规则发现与 IR-Drop / 回流图层 |
| 6 | `analyze_physics` | `physics` | 一站式执行 2D `ir_drop`、`sweep_coppers`、`return_path` 与 `decoupling_loops`，支持 `output_path` / `out_dir` 直接渲染叠加 PNG |
| 7 | `diff_revisions` | `diff` | Rev A → Rev B 跨版本结构/光绘不同步差分、排名热点出图（`render=True`）及 CI 回归门禁（`gate=True`） |

---

单独给 `analyze_physics` 传 `power_net` 或 `signal_net` 时，默认只运行所请求的分析。需要一起求去耦回路时传 `include_decoupling=true`。省略两种网络、给出去耦专用参数或指定去耦图 `output_path` 时，保留自动启用去耦的用法。显式 `false` 优先。电源和信号叠加图用 `out_dir`。

检查电源端口的 `selection_basis` 与去耦回路的 `assignment_basis`，区分用户指定、自动选择或按距离推断。若铜图中找不到回路，`connected=false`，缺失路径、总长度与电感估算为 `null`，仍会给出已找到的单侧路径。此时应复核网名、层和网格分辨率。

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

## 4. 公开示例与自动化验收

[README 目标验收表](../README.md#目标验收表) 中有四组可直接运行的案例、预期数值和退出码。`tests/test_readme_examples.py` 读取其中的命令并调用 CLI，在临时目录验证图片与 JSON。样例文件由 [generate_examples.py](../examples/generate_examples.py) 生成，适合验证特定功能，不能作为已投产验证的依据。

```bash
python -m pytest -q tests/test_readme_examples.py
python -m pytest -q -rs
```

清单中的 `SKIPPED` 需要结合具体原因解读。官方格式校验依赖 PATH 中的 `lceda-pro`，真实板集成测试另需[本地评测缓存](../benchmarks/README.md#真实板复现)。二者都不影响四个案例的离线使用。
