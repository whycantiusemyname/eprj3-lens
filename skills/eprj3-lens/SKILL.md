---
name: eprj3-lens
description: Read-only, zero-guessing engineering review playbook for multimodal AI agents inspecting JLCPCB EasyEDA Pro (.eprj3/.epcb2/.esch2) boards, real RS-274X Gerber/Excellon packs, cross-revision diffs, batch contact-sheet microscopy, and 2D quasi-static physics via composable visual views, YAML rule profiles, and custom Python rule plugins.
---

# eprj3-lens — 纯只读、零猜测的硬件工程审板 Playbook

`eprj3-lens` 坚持 **100% 纯只读、零隐式猜测、少原语强组合、彻底解耦**：
- **绝不静默篡改 `.epcb2`/`.esch2`**：工具只输出确定性的几何、光绘、文件、改版差分与物理事实；设计修改由工程师或上层编码 Agent 显式完成，再通过 `eprj3-lens diff` / `view --compare` 与 `eprj3-lens check` 复核。
- **不要把上万行 `.epcb2` 原文或数百 KB 原始规则列表塞进上下文，也不要只看桌面端全层糊图**：严格按「语义概览 → 确定性规则体检 → 批量显微接触表与自由组合看图 → 跨版本结构/光绘差分 → 只读物理场评估 → 定制项目断言」闭环工作。

---

## 第 1 步：语义概览与确定性规则体检（`summary` + `check`）

先用 `eprj3-lens summary <project>` 获取整板摘要（器件数、网络数、层定义、从 `.epcb2` 解析出的 `RULE` 设计规则），再按板型选择 Profile 运行 `eprj3-lens check`：

| 板型 / 场景 | 推荐 Profile | 说明 |
|---|---|---|
| 任意刚性板 / 未知板型（默认） | `--profile universal` | **14 条通用零误报规则**：涵盖格式、幽灵回灌、`RULE.SOLDER` 零扩窗继承、L9/L10 错层锡膏、盘中孔/孔咬盘、GND 孤岛细颈（含 3D 缝合孔识别与 `island_blockers` 切割定位）、丝印压盘与位号归属歧义（`geometry.silk_designator_ownership`）、真光绘 `GTP/GBP/GTS/GBS/GTO/GBO/DRL`（含过孔盖油统计与异常开窗告警）与 BOM/CPL 对账（自动识别 `Add into BOM=no` / `DNP`），**绝不混入 FPC 补强规则** |
| 嘉立创 2 层常规刚性板 | `--profile jlc-2l-std` | 继承 `universal` + 嘉立创 2 层工艺下限（线宽 `0.127 mm`、过孔 `0.20 / 0.45 mm`） |
| 嘉立创 4 层高密板 | `--profile jlc-4l-std` | 继承 `universal` + 嘉立创 4 层工艺下限（线宽 `0.09 mm`、过孔 `0.15 / 0.30 mm`） |
| 嘉立创柔性板（FPC） | `--profile jlc-fpc` | 继承 `universal` + FPC 工艺下限 + **`fpc.stiffener_component_clearance` & `fpc.stiffener_via_clearance`**（支持 L14 `GME` 及原生 L58/L59 补强层，并自动区分内部刚柔折弯过渡边与外板框共形边） |

```bash
# 语义真值切片（支持批量位号 --refs、坐标邻域 --at X,Y --radius R、分层过滤 --layer；自动输出旋转后焊盘 bbox_mm 以及从 .esch2 提取的 value/mpn/pin_name）
eprj3-lens slice <project> --refs U1,U3,C27 --layer 2
eprj3-lens slice <project> --at 15.0,12.5 --radius 1.5 --layer 2

# 查看全部 18 条内置规则、4 个 Profile 及几何测量定义（measurement_basis）
eprj3-lens check --list-rules

# 查看单条规则的完整元数据、默认参数、Profile 覆盖表与几何测量依据
eprj3-lens check --explain geometry.gnd_islands

# 标准生产包体检（stdout 默认输出 < 8 KB 精简规则摘要，完整 JSON 自动写入 <out_dir>/check_report.json；支持 --json-out 严格 UTF-8 无 BOM 落盘）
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

重点盯防四类曾导致「常规 DRC 全绿但实板必翻车」的确定性盲区：
1. **过孔咬盘（`geometry.via_pad_clearance`）**：同时计算过孔钻孔边缘与外铜环（`outer_diameter/2`）到所有非 EPAD 焊盘边缘的精确距离（`VIA_IN_NON_EPAD_PAD` / `VIA_BITING_PAD`）。
2. **正背面阻焊漏开窗与过孔盖油一致性（`gerber.solder_mask_top` / `gerber.solder_mask_bottom`）**：对真光绘 `GTS`/`GBS` 逐一核验焊盘开窗覆盖率与扩窗（含空 `GBS` 文件 = 0% 开窗拦截），并自动统计过孔盖油率（`tented_vias`/`untented_vias`/`via_tented_pct`），对 `.epcb2` 显式盖油却在真光绘意外开窗的过孔发出 `WARNING`。
3. **规则继承零扩窗（`file.rule_solder_mask_inheritance`）**：当焊盘自身 `solderExpansion=null` 且 `.epcb2` `RULE.SOLDER` 为 `0` 时，直接抓出零扩窗焊盘。
4. **真光绘正背面丝印缺陷与位号归属（`gerber.silk_gto_defects` + `geometry.silk_on_pad` + `geometry.silk_designator_ownership`）**：同时检测封装内 `FILL`/`CIRCLE` 丝印压盘、真光绘 `GTO`/`GBO` 矢量线段压入 `GTS`/`GBS` 焊盘或冲出 `GKO` 板框（按 `gerber_role: GTO | GBO` 标记），以及远离本体且更靠近同面邻居的歧义位号标注。

---

## 第 2 步：批量显微接触表与自由组合视觉复核（`view`）

**「规则全绿 ≠ 可以直接签发打板」**。优先使用 **原生批量显微接触表（`--contact-sheet`）** 一次看清全板全部有源/极性器件（自动按顶/底面切换图层并自动镜像翻转底面器件），再对可疑区域用单视野自由组合显微镜局部放大精查：

### 2.1 原生批量显微接触表（`--contact-sheet` / `--focus-group` / `--focus-grid`）

- 传入 `--focus-group` 或 `--focus-grid` 时自动启用 `--contact-sheet`。
- **自动双面镜像与配色**：TOP 器件自动用 `top_check` 正视图（`flip_x=False`）；BOT 器件自动用 `bottom_check`（`GBL/GBS/GBP/GBO/DRL`）并自动水平镜像（`flip_x=True`，顶部标题条显式标注 `BOT (MIRRORED)`）；默认自动叠加 `pin1,pin_num,cpl_arrow,gto_strokes` 与毫米比例尺，传入 `--cpl` 时标题条右上角直显 `CPL: XXX.X°`；JSON 切片元数据自动附带 `.esch2` 提取的 `value` 与 `pin1_name`（如 `K`/`G`/`VIN`）。
- **零猜测分组（`--focus-group`）**：`active_ics`（`U*/IC*/Q*/D*/LED*` 及 ≥3 焊盘有源/极性器件）、`all_ics`（`U*/IC*`）、`polarized`（全部有源器件 + 连接器 + 极性电容 `CP*`/钽/电解）、`top_ics`、`bottom_ics`、`connectors`、`passives`、`top_all`、`bottom_all`。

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
   - `--halo` 中 `pad:+X` 从焊盘铜边外扩、`mask:+X`（如 `mask:+0.15:#00e5ff`）从焊盘有效阻焊开窗边缘外扩，可直接核验阻焊桥间距；`--focus` 支持逗号分隔多器件并集视野（如 `--focus U1,U2`）。
2. **底面翻转真实视角（`--preset bottom_check --flip`，杜绝底层器件镜像错觉）**：
```bash
eprj3-lens view <project> -o bottom_mirrored.png \
  --preset bottom_check --flip \
  --grid 2.0 --minimap \
  --halo "outline:-0.5:#ff5252" \
  --annotate "pin1,refdes,cpl_arrow" --cpl fab/CPL.csv
```
   - 画面左上角自动带 `BOTTOM VIEW (MIRRORED)` 徽章，X 轴标尺同步镜像翻转，`--annotate` 自动仅标注当前可见面的器件、焊盘与真光绘丝印（底面自动叠加 `GBO` 而非 `GTO`）。
   - **图例说明**：`CPL Orientation Arrow (CPL rot)` 箭头代表 `CPL.csv` 贴片坐标表记录的元件贴片旋转角向量（未传入 `--cpl` 时回退显示 `.epcb2` 封装角度）；`Pin-1 Marker (P1)` 标注物理 1 脚焊盘位置。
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
- **自动暴露源码-光绘不同步（`source_vs_gerber_desyncs`）**：明确标出 `GERBER_ONLY_CHANGE`（光绘变了但 `.epcb2` 没变）与 `SOURCE_CHANGED_WITHOUT_GERBER_UPDATE`（源码改了但光绘未重导）。
- 自动将变动聚类为排序空间热点（`HS-01..HS-NN`），底面热点自动 `--flip`，纯光绘热点自动切到 `--source gerber` 渲染 `side_by_side` + `onion_diff` PNG。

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

> **真实基准教训**：多缺陷板（如 `H-02`：TOP 锡膏漏窗 + BOT QFN 丝印 1 脚点反向 + TOP 0402 丝印归属歧义）中，大量模型在 `check` 抓出第 1 个确定性错误后便提前停手，导致 Recall 骤降。**发现任意 1 个缺陷后绝不可提前终止！** 签发 `PASS`/`FAIL` 前必须逐项打钩走完以下 6 个正交域：

1. **[ ] 确定性规则与生产包域（`check`）**：核对全部 `FAIL` / `WARN` 规则（尤其 `gerber.paste_coverage`、`gerber.solder_mask_top/bottom`、`geometry.via_pad_clearance`、`file.ghost_writeback`、`file.wrong_layer_paste`、`fab.bom_cpl_consistency`），必要时查阅 `<out_dir>/check_report.json`。黑/白阻焊油墨或 FPC 覆盖膜阻焊桥宽可通过 `--param gerber.solder_mask_top.min_mask_dam_mm=...` 按工艺调参，柔性板/QFN 的 EPAD 阻焊桥收窄时需同步缩铜与缩开窗。
2. **[ ] 全板有源/极性器件 1 脚与丝印标识域（`view --contact-sheet --focus-group active_ics` + `polarized`）**：亲眼核对**顶面 + 底面（自动镜像）**每一颗 `U*/IC*/Q*/D*/LED*` 及极性电容的丝印 Pin-1 圆点/缺口/极性杠是否与物理 `P1` 焊盘一致（不放过背面 QFN/DFN/SOT/MOSFET）。
3. **[ ] CPL 贴片旋转角与同型器件一致性域（`--cpl` + `cpl_arrow`）**：结合 `CPL.csv` 与 `.epcb2` 封装角度，核对每颗有源/极性器件的 `CPL: XXX.X°` 箭头方向与同封装同向器件/物理 Pin-1 朝向（重点排查 `0°` vs `90°`/`180°`/`270°` 跳变，切勿把相对差异归错器件——必须锚定 `.epcb2` 实体角度！）。
4. **[ ] 密排阻容丝印位号归属域（`top_check` / `bottom_check --flip` + `slice`）**：检查顶/底面密排小封装（`R*`/`C*`/`L*`/`FB*` 0402/0603）位号文字是否漂移到相邻器件旁导致贴装/返修归属歧义（尤其检查距自身本体比距邻居更远的位号）。
5. **[ ] 改版全量变更与光绘同步域（若提供 Rev A/B：`eprj3-lens diff --render`）**：逐一核查每个 `HS-XX` 热点图与 `source_vs_gerber_desyncs`，确认旧版缺陷是否全部真正修净、是否引入新丝印/CPL/过孔回归、以及 `.epcb2` 与 `Gerber.zip` 是否完全同步。
6. **[ ] 零误报克制复核（Clean-Board Discipline）**：每个上报缺陷必须有直接几何/光绘/视觉实证（坐标、角度或显微镜截图确认）；遇到无实证的疑似项必须局部放大看图证伪，绝不臆造缺陷。

---

## 第 5 步：只读 2D 物理场 What-If 评估（`physics`）与项目专属断言（`--rules`）

### 5.1 只读 2D 物理场量化评估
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
  1. `inspect_board_summary` — 整板摘要与 `RULE` 规则
  2. `slice_region` — 按器件/批量位号（`refs`）/网络/坐标框/半径邻域（`at_xy_mm`+`radius_mm`）及分层过滤（`layer_id`）提取语义切片（含旋转后焊盘 `bbox_mm` 与 `.esch2` `value`/`mpn`/`pin_name`）
  3. `render_view` — 自由组合显微镜、批量接触表（`contact_sheet`/`focus_grid`/`focus_group`）、真光绘、双源对比与物理热像/去耦环路图
  4. `run_checks` — 确定性规则体检（默认精简摘要，支持 `no_format_validate` 与 `full_json`）
  5. `generate_workbench` — 单文件交互式 HTML5 审板工作台
  6. `analyze_physics` — 只读 2D IR-Drop / 热像 / 铜厚扫描 / 回流路径 / 去耦环路（支持 `output_path` 出图）
  7. `diff_revisions` — 跨版本 Rev A → Rev B 结构/丝印/过孔/CPL/BOM/光绘不同步差分、热点出图与 `--gate` CI 回归门禁
