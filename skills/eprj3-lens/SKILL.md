---
name: eprj3-lens
description: Inspect EasyEDA Pro boards and exported Gerber, drill, BOM and CPL files with eprj3-lens. Look up components, verify local geometry, compare revisions or review a whole board using read-only evidence.
---

# eprj3-lens — 给 Agent 的只读 PCB 显微镜

先确定用户问的是哪块板、哪个版本、哪一处。嘉立创 EDA 负责设计编辑、原生 DRC 与导出。Lens 提供局部数据和图像，Agent 根据设计意图解释结果。不要修改输入文件。

- **查一个位号、网络或坐标**：直接选下面对应的 `slice`，需要图像再用 `view`。答清位号、面别、坐标、数据来源即可。
- **核对改版**：先看第 3 步。按变化位置回查源工程和对应版本的生产文件。只问局部时就核对该处。
- **审整板或投板前复核**：从第 1 步开始，逐项走完第 4 步清单。只在问题涉及压降、回流等物理量时使用第 5 步。
- **证据不足**：列明缺失的文件、图层和跳过的检查。不能把没检查、没有定位框或没匹配到位号写成通过。

多板工程直接指定目标 `.epcb2`。传入工程目录或 `.eprj3` 时默认选排序后的第一块板，可从 `summary` 的 `epcb_path` 确认。

```bash
# 位号、面别、位置、封装角度，按需附带 BOM 和 CPL
eprj3-lens slice <project> --refs U1 --detail component --bom fab/BOM.csv --cpl fab/CPL.csv
# 只取器件及其焊盘，核对引脚网络
eprj3-lens slice <project> --refs U1,C2 --detail pads
# 只看 GND 网的对象。去掉 --detail net 会包含周边其他网络
eprj3-lens slice <project> --net GND --detail net
# 默认 spatial，查询坐标附近的几何
eprj3-lens slice <project> --at 15.0,12.5 --radius 1.5 --layer 2
```

提供任一表后，`components[]` 中的 `bom` 和 `cpl` 按位号关联。未传的表为 `null`，传了表但无对应行为 `[]`，重复匹配全部保留。缺失的贴片角度为 `null`，有效的 0° 会保留。批量部分命中时核对 `missing_refs`。

---

## 第 1 步：语义概览与确定性规则体检（`summary` + `check`）

用 `eprj3-lens summary <project>` 核对板框尺寸、器件和网络计数、分层走线与填充统计。`key_components` 只列焊盘数最多的前 12 个器件。再按板型选择 Profile，具体阈值以项目工艺要求为准。

| 板型 / 场景 | 推荐 Profile | 说明 |
|---|---|---|
| 任意刚性板 / 未知板型（默认） | `--profile universal` | 检查格式、封装回灌、锡膏层、阻焊开窗、孔与焊盘、GND 连通性、丝印和生产包对账。部分规则需要 Gerber、钻孔、BOM 或 CPL |
| 嘉立创 2 层常规刚性板 | `--profile jlc-2l-std` | 继承 `universal` + 嘉立创 2 层工艺下限（线宽 `0.127 mm`、过孔 `0.20 / 0.45 mm`） |
| 嘉立创 4 层高密板 | `--profile jlc-4l-std` | 继承 `universal` + 嘉立创 4 层工艺下限（线宽 `0.09 mm`、过孔 `0.15 / 0.30 mm`） |
| 嘉立创柔性板（FPC） | `--profile jlc-fpc` | 继承 `universal` + FPC 工艺下限 + **`fpc.stiffener_component_clearance` & `fpc.stiffener_via_clearance`**（支持 L14 `GME` 及原生 L58/L59 补强层，并自动区分内部刚柔折弯过渡边与外板框共形边） |

```bash
# 查看全部 18 条内置规则、4 个 Profile 及几何测量定义（measurement_basis）
eprj3-lens check --list-rules

# 查看单条规则的完整元数据、默认参数、Profile 覆盖表与几何测量依据
eprj3-lens check --explain geometry.gnd_islands

# 标准生产包体检，终端默认输出摘要，完整 JSON 写入 <out_dir>/check_report.json
eprj3-lens check <project> \
  --profile universal \
  --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv \
  --out-dir out/check --json-out out/check_summary.json

# 快速迭代模式：跳过外部 ~30s `lceda-pro format validate`（该规则明确记为 status=SKIPPED + skipped_reason，绝不伪造 PASS）
eprj3-lens check <project> \
  --profile universal --no-format-validate \
  --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv \
  --out-dir out/check

# 如需在 stdout 直接输出完整未裁剪 JSON，显式加 --full-json
eprj3-lens check <project> --profile universal --no-format-validate --full-json

# 按需启停规则或覆盖阈值（ESLint + pytest 风格）
eprj3-lens check <project> --profile jlc-fpc \
  --ignore geometry.silk_on_pad \
  --param geometry.via_pad_clearance.min_ring_to_pad_mm=0.08 \
  --param fpc.stiffener_via_clearance.min_clearance_mm=1.0
```

摘要中的 `sample_location` 给出一条有位置的发现，用 `message_index` 找到对应的 `sample_messages` 原文。根据位号或毫米框回看，完整范围查报告。以下四类值得重点核对。
1. **过孔咬盘（`geometry.via_pad_clearance`）**：同时计算过孔钻孔边缘与外铜环（`outer_diameter/2`）到所有非 EPAD 焊盘边缘的精确距离（`VIA_IN_NON_EPAD_PAD` / `VIA_BITING_PAD`）。
2. **正背面阻焊漏开窗与过孔盖油一致性（`gerber.solder_mask_top` / `gerber.solder_mask_bottom`）**：对真光绘 `GTS`/`GBS` 逐一核验焊盘开窗覆盖率与扩窗（含空 `GBS` 文件 = 0% 开窗拦截），并自动统计过孔盖油率（`tented_vias`/`untented_vias`/`via_tented_pct`），对 `.epcb2` 显式盖油却在真光绘意外开窗的过孔发出 `WARNING`。
3. **规则继承零扩窗（`file.rule_solder_mask_inheritance`）**：当焊盘自身 `solderExpansion=null` 且 `.epcb2` `RULE.SOLDER` 为 `0` 时，直接抓出零扩窗焊盘。
4. **真光绘正背面丝印缺陷与位号归属（`gerber.silk_gto_defects` + `geometry.silk_on_pad` + `geometry.silk_designator_ownership`）**：同时检测封装内 `FILL`/`CIRCLE` 丝印压盘、真光绘 `GTO`/`GBO` 矢量线段压入 `GTS`/`GBS` 焊盘或冲出 `GKO` 板框（按 `gerber_role: GTO | GBO` 标记），以及远离本体且更靠近同面邻居的歧义位号标注。

---

## 第 2 步：批量显微接触表与自由组合视觉复核（`view`）

**「规则全绿 ≠ 可以直接签发打板」**。优先使用 **原生批量显微接触表（`--contact-sheet`）** 一次看清全板全部有源/极性器件（自动按顶/底面切换图层并自动镜像翻转底面器件），再对可疑区域用单视野自由组合显微镜局部放大精查：

### 2.1 原生批量显微接触表（`--contact-sheet` / `--focus-group` / `--focus-grid`）

- 传入 `--focus-group` 或 `--focus-grid` 时自动启用 `--contact-sheet`。
- **顶底面和角度**：顶面用 `top_check` 正视，底面用 `bottom_check` 水平镜像，图块标注 `BOT (MIRRORED)`。默认叠加 `pin1,pin_num,cpl_arrow,gto_strokes` 与比例尺。标题显示角度来自 CPL 还是 PCB。有原理图信息时图块还包含 `value` 与 `pin1_name`。
- **候选分组（`--focus-group`）**：按位号、焊盘数量及器件信息筛选。`polarized` 已包含 `active_ics`，还会选入连接器和部分极性电容。还有 `all_ics`、`top_ics`、`bottom_ics`、`connectors`、`passives`、`top_all`、`bottom_all`。遇到特殊位号，用 `--focus-grid` 补查。

```bash
# 一键巡检全板全部有源器件/IC/MOS/二极管/LED（自动顶面正视 + 底面镜像 + CPL 旋转角）
eprj3-lens view <project> -o out/active_ics_sheet.png \
  --contact-sheet --focus-group active_ics \
  --gerber fab/Gerber.zip --cpl fab/CPL.csv \
  --cols 4 --tile-size 640 --max-tiles 24 --page 1

# 指定顺序批量特写（适合复核特定疑似器件或第二页分页）
eprj3-lens view <project> -o out/suspects_grid.png \
  --focus-grid U1,U2,Q2,LED2,R1,C10 \
  --gerber fab/Gerber.zip --cpl fab/CPL.csv --cols 3 --tile-size 640
```

### 2.2 单视野自由组合显微镜配方（`all` / `top_check` / `bottom_check` / `smt_stencil` / `silk_check` / `fpc_stiffener` / `copper_top` / `copper_bot`）

1. **高密器件全要素解剖（透明叠层 + 刻度网格 + Minimap + 阻焊安全光环 + 1 脚/贴片方向 + 真光绘丝印）**：
```bash
eprj3-lens view <project> -o u1_microscope.png \
  --focus U1 --margin 1.8 --scale 150 \
  --layers "GTL:0.9,GBL:0.25,GTS:0.55,GTP:0.75,GTO:0.95,DRL:1.0" \
  --grid 0.5 --minimap \
  --halo "pad:+0.15:#00d9ff" \
  --annotate "pin1,pin_num,cpl_arrow,gto_strokes" \
  --gerber fab/Gerber.zip --cpl fab/CPL.csv
```
   - `--halo` 中的 `pad:+X` 从焊盘铜边外扩，`mask:+X` 从源工程的阻焊开窗边缘外扩。核实实际导出时检查 Gerber 的 GTS/GBS。`--focus U1,U2` 可同时框住两个器件。
2. **底面翻转真实视角（`--preset bottom_check --flip`，杜绝底层器件镜像错觉）**：
```bash
eprj3-lens view <project> -o bottom_mirrored.png \
  --preset bottom_check --flip \
  --grid 2.0 --minimap \
  --halo "outline:-0.5:#ff5252" \
  --annotate "pin1,refdes,cpl_arrow" --cpl fab/CPL.csv
```
   - 画面左上角自动带 `BOTTOM VIEW (MIRRORED)` 徽章，X 轴标尺同步镜像翻转，`--annotate` 自动仅标注当前可见面的器件、焊盘与真光绘丝印（底面自动叠加 `GBO` 而非 `GTO`）。
   - 单图的 `cpl_arrow_sources` 按位号列出青色贴片表箭头（`cpl`）与橙色 PCB 封装角度箭头（`pcb_fallback`）。对照 `Pin-1 Marker (P1)` 时注意面别、镜像和封装零度约定。回退箭头不能证明 CPL 角度正确。
3. **纯真光绘视角（脱离源码直接审查发给板厂的真实 Gerber）**：
```bash
eprj3-lens view <project> -o fab_gerber.png \
  --source gerber --gerber fab/Gerber.zip \
  --layers "GTL:0.9,GTS:0.5,GTP:0.75,GTO:1.0,GKO:1.0,DRL:1.0" \
  --grid 1.0 --minimap
```
4. **双源同框并排对比（`side_by_side`）与洋葱皮差分（`onion_diff`）**：
```bash
# 左源码 .epcb2 vs 右真光绘 Gerber
eprj3-lens view <project> -o src_vs_fab.png \
  --focus U1 --margin 1.5 --scale 150 \
  --layers "GTL:0.65,GTS:0.45,GTP:0.9,GTO:0.8" \
  --compare fab/Gerber.zip --compare-mode side_by_side --grid 0.5

# 改版前后单层洋葱皮差分（注意：onion_diff 使用 --compare-layer，--diff-layer 仅用于 --diff-gerber）
eprj3-lens view <before_proj> -o revision_diff.png \
  --compare <after_proj> --compare-mode onion_diff --compare-layer GTL --grid 2.0

# 源码 vs 真光绘单层像素 XOR 差分
eprj3-lens view <project> -o paste_xor.png \
  --focus U1 --diff-gerber fab/Gerber.zip --diff-layer GTP
```
5. **地平面连通域、单网追踪与交互式 HTML5 工作台**：
```bash
eprj3-lens view <project> -o gnd_islands.png --color-by-island GND --island-layer 2
eprj3-lens view <project> -o power_trace.png --highlight-nets VBUS,SPI_CLK --dim-others 0.15
eprj3-lens workbench <project> \
  --gerber fab/Gerber.zip --compare <other_proj_or_gerber> \
  --ir-net VBUS --return-signal CLK_100M -o workbench.html
```

---

## 第 3 步：跨版本结构与光绘差分（`diff`）

面对 Rev A → Rev B 改版签核时，**禁止手写脆弱的 `.epcb2` 文本 `difflib` 脚本**，直接使用原生纯只读 `eprj3-lens diff`：
- 结构化清点 `components`（增/删/移/转/翻面/封装变化）、`pads`（按器件分组）、`vias`（自动标注 3 mm 内最近器件）、`silkscreen`（位号文本偏移/旋转 + 封装内 1 脚点/丝印图元变动 + 独立丝印）、`cpl`、`bom`，以及逐层 `gerber`（`GTL/GBL/G1/G2/GTO/GBO/GTS/GBS/GTP/GBP/GKO/GME/DRL`）空间变动框。
- `source_vs_gerber_desyncs` 标出只有一端变化的图层。两端都有可定位变化时，查 `local_changes` 中双方的毫米框。`overlap` 只说明至少一对框相交，还要看每个框的标记。大面积铺铜的框可能覆盖整板，不能据此认定图形一致。
- 可按热点 `HS-01..HS-NN` 查看并排图与洋葱皮图。制造层缺失时查看 `onion_skipped`。`--gate` 比较规则发现，摘要省略条数见 `gate.truncated`，用 `--full-json` 取全部。门禁通过仅表示没有新增规则错误。

```bash
# 轻量 CI 回归门禁（--gate 自动对比 Rev A/B 规则发现的 resolved/persisted/regressed，若 Rev B 引入新 ERROR 返回退出码 1；可传入已有 --check-a / --check-b 复用体检报告）
eprj3-lens diff <rev_a_project> <rev_b_project> --gate --json-out out/diff_gate.json

eprj3-lens diff <rev_a_project> <rev_b_project> \
  --gerber-a rev_a/fab/Gerber.zip --gerber-b rev_b/fab/Gerber.zip \
  --cpl-a rev_a/fab/CPL.csv --cpl-b rev_b/fab/CPL.csv \
  --bom-a rev_a/fab/BOM.csv --bom-b rev_b/fab/BOM.csv \
  --out-dir out/diff --render --render-mode both --max-hotspots 8
```

---

## 第 4 步：多缺陷反早停检查清单（Multi-Defect Anti-Early-Stopping Checklist）

> 仅在整板审查时逐项核对。多缺陷样例 H-02 同时有顶层漏锡膏、底层 QFN 方向标识和密排位号问题。发现第一处错误后继续检查其余项目，记录哪些已查、哪些缺资料、哪些不适用。

1. **[ ] 规则与生产包**：核对 `FAIL`、`WARN` 和 `SKIPPED`，重点查锡膏覆盖率、两面阻焊、过孔、封装回灌、错层和 BOM/CPL 对账。阈值应来自已确认的工艺约束。核对完整报告中的所有相关发现。
2. **[ ] 顶底面 1 脚与极性标识**：一次运行 `view --focus-group polarized`。从 `--page 1` 查到 `total_pages`，核对每页 `rendered_count` 之和与 `total_matched`。逐颗对照丝印圆点、缺口、极性杠和物理焊盘，留意底面镜像。
3. **[ ] 贴片旋转角**：对照图块的 `cpl_angle_deg` 与 `pcb_angle_deg`、同封装器件及 1 脚位置。遇到角度差，先查坐标系和零度约定。缺失或重复时用 `slice --detail component --cpl` 核实原始记录。
4. **[ ] 密排阻容丝印位号归属域（`top_check` / `bottom_check --flip` + `slice`）**：检查顶/底面密排小封装（`R*`/`C*`/`L*`/`FB*` 0402/0603）位号文字是否漂移到相邻器件旁导致贴装/返修归属歧义（尤其检查距自身本体比距邻居更远的位号）。
5. **[ ] 改版与生产包**：如果有两个版本，逐一核实热点、旧问题和新增变化。查看 `source_vs_gerber_desyncs` 和 `local_changes`，摘要有省略时查完整报告。
6. **[ ] 证据复核**：每个问题附上具体位号、面别、坐标、角度或局部图。分清已证实的差异、可能的影响和仍需设计者判断的事项。

---

## 第 5 步：只读 2D 物理场 What-If 评估（`physics`）与项目专属断言（`--rules`）

### 5.1 只读 2D 物理场量化评估

先核对电流、铜厚、端口与网络。`ports[].selection_basis` 说明端口由调用方指定还是自动选择，`assignment_basis` 说明去耦电容如何关联到器件。最近的电源焊盘只是候选依据。缺失或不连通的路径不能按零压降或零电感解释。

```bash
# 2D 直流压降 & IPC-2152 走线/过孔温升（可叠加渲染高清热像图）
eprj3-lens physics ir-drop <project> --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir.png

# 四档铜厚敏感度扫描（可加 --substrate FR4|FPC_PI 与 --board-thickness 锁定基材/板厚保证压降单调性）
eprj3-lens physics sweep-copper <project> --net VBUS --current 2.0 --coppers 1/3oz,1/2oz,1oz,2oz --substrate FPC_PI

# 高速信号参考地跨分割 & 8 邻域 Dijkstra 测地回流绕行比
eprj3-lens physics return-path <project> --signal CLK_100M --ref GND -o ret.png

# 全板 IC–去耦电容 3D 物理环路长度与寄生电感评估（默认最近 IC 归属 + 自动跳过晶振/RF/复位/总线信号网 + 大焊盘/EPAD 多点铜锚定；支持 -o <png> 渲染 3D 供电/回流路径叠加图与 --profile / --nets / --include-signal-nets / --all-pairs / --json-out）
eprj3-lens physics decoupling <project> --profile jlc-fpc --nets +3V3,VBUS -o out/decoupling.png --json-out out/decoupling.json
```

### 5.2 15 行写出项目专属确定性断言（`--rules` 插件）
复用 `CheckContext` 的 4 个只读 Fixture（`board` / `spatial` / `fab` / `physics`），参见 `examples/custom_rules_demo.py`：
- **速查 `CheckContext` 光绘与几何 API**：`ctx.fab.gerbers["GTS"]` 取原始 `GerberLayer` 图元；
- `ctx.fab_geom("GTS")` 返回带缓存的真实光绘 Shapely 多边形（已处理暗/亮极性）；
- 搭配 `from eprj3_lens.spatial import pad_to_polygon, track_to_polygon, via_to_polygon` 即可跨层精确量距与求交。
```python
from eprj3_lens.rules import CheckContext, Finding, rule

@rule(
    id="custom.clock_continuous_ref",
    category="physics",
    tags=["custom", "si"],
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
            metrics={"splits": len(rp.split_crossings), "detour_ratio": round(rp.detour_ratio, 3)},
            suggested_view={"overlay": "return_path", "overlay_net": sig, "ref_net": rp.reference_net},
        )]
    return []
```
运行项目专属断言：
```bash
eprj3-lens check <project> --profile universal --no-format-validate \
  --rules ./my_checks.py --param custom.clock_continuous_ref.signal_net=SPI_CLK
```

---

## 第 6 步：修改后的双端同步、格式门禁与 MCP 工具清单

- 修改封装内锡膏/丝印/焊盘扩窗时，**必须同步 `.epcb2` 与 `.esch2` 中的同 UUID `FOOTPRINT`**，否则桌面端重新保存会触发幽灵回灌；改完后重跑 `eprj3-lens check` 确认 `file.ghost_writeback` 与 `gerber.paste_coverage` 归零。
- 每次修改 `.epcb2` / `.esch2` 后，务必运行 `lceda-pro format validate --file <path>`（Windows PowerShell 管道加 `| Out-String`）确认 `ok=True, err=0`。
- 接入原生只读 stdio MCP（`eprj3-lens --mcp stdio`）共暴露 **7 个严格只读工具**：
  1. `inspect_board_summary` — PCB 路径、板框、对象与分层统计、部分器件
  2. `slice_region` — 按位号、网络或坐标查询。`detail` 可选 `component`、`pads`、`net` 或默认的 `spatial`，可传 `bom_path`、`cpl_path`
  3. `render_view` — 自由组合显微镜、批量接触表（`contact_sheet`/`focus_grid`/`focus_group`）、真光绘、双源对比与物理热像/去耦环路图
  4. `run_checks` — 确定性规则体检（默认精简摘要，支持 `no_format_validate` 与 `full_json`）
  5. `generate_workbench` — 单文件交互式 HTML5 审板工作台
  6. `analyze_physics` — 单查 `power_net` 或 `signal_net` 默认跳过去耦。用 `include_decoupling` 显式控制。`out_dir` 用于多图输出，`output_path` 指定去耦图
  7. `diff_revisions` — 跨版本 Rev A → Rev B 结构/丝印/过孔/CPL/BOM/光绘不同步差分、热点出图与 `--gate` CI 回归门禁
