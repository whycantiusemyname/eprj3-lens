---
name: eprj3-lens
description: Read-only, zero-guessing engineering review playbook for multimodal AI agents inspecting JLCPCB EasyEDA Pro (.eprj3/.epcb2/.esch2) boards, real RS-274X Gerber/Excellon packs, and 2D quasi-static physics via composable visual views, YAML rule profiles, and custom Python rule plugins.
---

# eprj3-lens — 纯只读、零猜测的硬件工程审板 Playbook

`eprj3-lens` 坚持 **100% 纯只读、零隐式猜测、少原语强组合、彻底解耦**：
- **绝不静默篡改 `.epcb2`/`.esch2`**：工具只输出确定性的几何、光绘、文件与物理事实；设计修改由工程师或上层编码 Agent 显式完成，再通过 `eprj3-lens view --compare` 和 `eprj3-lens check` 复核。
- **不要把上万行 `.epcb2` 原文塞进上下文，也不要只看桌面端全层糊图**：严格按「语义概览 → 确定性规则体检 → 自由组合显微镜看图 → 只读物理场评估 → 定制项目断言」五步闭环工作。

---

## 第 1 步：选择正确的规则 Profile，运行确定性体检（`check`）

先用 `eprj3-lens summary <project>` 获取整板摘要（器件数、网络数、层定义、从 `.epcb2` 解析出的 `RULE` 设计规则），再按板型选择 Profile 运行 `eprj3-lens check`：

| 板型 / 场景 | 推荐 Profile | 说明 |
|---|---|---|
| 任意刚性板 / 未知板型（默认） | `--profile universal` | **13 条通用零误报规则**：涵盖格式、幽灵回灌、`RULE.SOLDER` 零扩窗继承、L9/L10 错层锡膏、盘中孔/孔咬盘、GND 孤岛细颈、丝印压盘、真光绘 `GTP/GBP/GTS/GBS/GTO/DRL` 与 BOM/CPL 对账，**绝不混入 FPC 补强规则** |
| 嘉立创 2 层常规刚性板 | `--profile jlc-2l-std` | 继承 `universal` + 嘉立创 2 层工艺下限（线宽 `0.127 mm`、过孔 `0.20 / 0.45 mm`） |
| 嘉立创 4 层高密板 | `--profile jlc-4l-std` | 继承 `universal` + 嘉立创 4 层工艺下限（线宽 `0.09 mm`、过孔 `0.15 / 0.30 mm`） |
| 嘉立创柔性板（FPC） | `--profile jlc-fpc` | 继承 `universal` + FPC 工艺下限 + **`fpc.stiffener_component_clearance` & `fpc.stiffener_via_clearance`**（14 层 `GME` 补强硬边器件/过孔内退） |

```bash
# 查看全部 17 条内置规则与 4 个 Profile
eprj3-lens check --list-rules

# 标准生产包体检（自动切出热点 PNG）
eprj3-lens check <project> \
  --profile universal \
  --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv \
  --out-dir out/check

# 按需启停规则或覆盖阈值（ESLint + pytest 风格）
eprj3-lens check <project> --profile jlc-fpc \
  --ignore geometry.silk_on_pad \
  --param geometry.via_pad_clearance.min_ring_to_pad_mm=0.08 \
  --param fpc.stiffener_via_clearance.min_clearance_mm=1.0
```

重点盯防四类曾导致「常规 DRC 全绿但实板必翻车」的确定性盲区：
1. **过孔咬盘（`geometry.via_pad_clearance`）**：不仅抓焊盘内打孔（`VIA_IN_NON_EPAD_PAD`），更计算过孔外铜环（`outer_diameter/2`）到所有非 EPAD 焊盘边缘的精确距离（`VIA_BITING_PAD`）。
2. **背面阻焊漏开窗（`gerber.solder_mask_bottom`）**：对真光绘 `GBS` 逐一核验底层 SMD 与 PTH 焊盘开窗覆盖率与扩窗（含空 `GBS` 文件 = 0% 开窗拦截）。
3. **规则继承零扩窗（`file.rule_solder_mask_inheritance`）**：当焊盘自身 `solderExpansion=null` 且 `.epcb2` `RULE.SOLDER` 为 `0` 时，直接抓出零扩窗焊盘。
4. **真光绘丝印缺陷（`gerber.silk_gto_defects` + `geometry.silk_on_pad`）**：同时检测封装内 `FILL`/`CIRCLE` 丝印压盘与真光绘 `GTO` 矢量线段压入 `GTS` 焊盘或冲出 `GKO` 板框。

---

## 第 2 步：规则全绿之后的高密视觉复核（自由组合显微镜 `view`）

**「规则全绿 ≠ 可以直接签发打板」**。对每颗高密 IC（QFN/BGA/FPC 连接器）、双面贴片区域和板边接口，必须用自由组合显微镜出图并**亲眼看图**复核：

### 常用组合配方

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
2. **底面翻转真实视角（`--flip` + `GBL/GBS/GBP/GBO`，杜绝底层器件镜像错觉）**：
```bash
eprj3-lens view <project> -o bottom_mirrored.png \
  --preset bottom_check --flip \
  --grid 2.0 --minimap \
  --halo "outline:-0.5:#ff5252" \
  --annotate "pin1,refdes,cpl_arrow" --cpl fab/CPL.csv
```
   - 画面左上角自动带 `BOTTOM VIEW (MIRRORED)` 徽章，X 轴标尺同步镜像翻转，且 `--annotate` 自动仅标注当前可见面的器件与焊盘（不会混入对侧焊盘号）。
   - **图例说明**：`CPL Orientation Arrow (CPL rot)` 箭头代表 `CPL.csv` 贴片坐标表记录的元件贴片旋转角向量（未传入 `--cpl` 时回退显示 `.epcb2` 封装角度）；`Pin-1 Marker (P1)` 标注物理 1 脚焊盘位置。
3. **纯真光绘视角（脱离源码直接审查发给板厂的真实 Gerber）**：
```bash
eprj3-lens view <project> -o fab_gerber.png \
  --source gerber --gerber fab/Gerber.zip \
  --layers "GTL:0.9,GTS:0.5,GTP:0.75,GTO:1.0,GKO:1.0,DRL:1.0" \
  --grid 1.0 --minimap
```
4. **双源同框并排对比（`side_by_side`：左源码 `.epcb2` vs 右真光绘 Gerber，或改版前后对照）**：
```bash
eprj3-lens view <project> -o src_vs_fab.png \
  --focus U1 --margin 1.5 --scale 150 \
  --layers "GTL:0.65,GTS:0.45,GTP:0.9,GTO:0.8" \
  --compare fab/Gerber.zip --compare-mode side_by_side --grid 0.5
```
5. **改版前后洋葱皮差分（`onion_diff`：绿=重合，红/洋红=仅旧版，琥珀=仅新版）**：
```bash
eprj3-lens view <before_proj> -o revision_diff.png \
  --compare <after_proj> --compare-mode onion_diff --diff-layer GTL --grid 2.0
```
6. **地平面连通域与单网追踪**：
```bash
eprj3-lens view <project> -o gnd_islands.png --color-by-island GND --island-layer 2
eprj3-lens view <project> -o power_trace.png --highlight-nets VBUS,SPI_CLK --dim-others 0.15
```
7. **交互式单文件 HTML5 工作台（交付人工复核）**：
```bash
eprj3-lens workbench <project> \
  --gerber fab/Gerber.zip --compare <other_proj_or_gerber> \
  --ir-net VBUS --return-signal CLK_100M \
  -o workbench.html
```
   - 浏览器离线打开即可使用：19 层独立透明度滑块、一键水平镜像翻转（快捷键 `M`）、Pin-1/位号/丝印标注开关、双源洋葱差分与可拖拽卷帘（Split Curtain）。

---

## 第 3 步：只读 2D 物理场 What-If 评估（`physics`）

对大电流电源轨、超薄 FPC 铜厚（`1/3oz` / `1/2oz` `FPC_PI`）以及高速时钟跨槽回流，使用纯只读 2D 物理引擎做量化评估：

```bash
# 2D 直流压降 & IPC-2152 走线/过孔温升（可叠加渲染高清热像图）
eprj3-lens physics ir-drop <project> --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir.png

# 四档铜厚敏感度扫描（快速评估 FPC 1/3oz vs 1/2oz vs 1oz 风险）
eprj3-lens physics sweep-copper <project> --net VBUS --current 2.0 --coppers 1/3oz,1/2oz,1oz,2oz

# 高速信号参考地跨分割 & 8 邻域 Dijkstra 测地回流绕行比
eprj3-lens physics return-path <project> --signal CLK_100M --ref GND -o ret.png

# 全板 IC–去耦电容 3D 物理环路长度与寄生电感评估
eprj3-lens physics decoupling <project>
```

发现瓶颈（如窄颈线温升 `> 25°C`、单过孔过载、时钟跨槽）后，由工程师或上层 Agent **显式修改设计**，再用 `view --compare <redesigned> --compare-mode onion_diff` 与 `physics ir-drop` 复算验证改进幅度。

---

## 第 4 步：15 行写出项目专属确定性断言（`--rules` 插件）

当某块板有专属规范（例如高压网爬电距离、晶振屏蔽区净空、特定时钟零跨槽、连接器位置约束）时，**不要把特例塞进通用工具源码**，直接写一个外部 Python 规则文件，复用 `CheckContext` 的 4 个只读 Fixture（`board` / `spatial` / `fab` / `physics`）：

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
eprj3-lens check <project> --profile universal --rules ./my_checks.py \
  --param custom.clock_continuous_ref.signal_net=SPI_CLK
```

---

## 第 5 步：修改后的双端同步与格式门禁红线

- 修改封装内锡膏/丝印/焊盘扩窗时，**必须同步 `.epcb2` 与 `.esch2` 中的同 UUID `FOOTPRINT`**，否则桌面端重新保存会触发幽灵回灌；改完后重跑 `eprj3-lens check` 确认 `file.ghost_writeback` 与 `gerber.paste_coverage` 归零。
- 每次修改 `.epcb2` / `.esch2` 后，务必运行 `lceda-pro format validate --file <path>`（Windows PowerShell 管道加 `| Out-String`）确认 `ok=True, err=0`。
- 若接入 MCP（`eprj3-lens --mcp stdio`），共有 6 个严格只读工具：`inspect_board_summary`、`slice_region`、`render_view`、`run_checks`、`generate_workbench`、`analyze_physics`。
