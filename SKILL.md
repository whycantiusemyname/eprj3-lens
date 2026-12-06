---
name: eprj3-lens
description: Engineer-grade visual microscope, spatial slicer, and source-vs-Gerber cross-verification workflow for multimodal AI agents reviewing JLCPCB EasyEDA Pro (.eprj3/.epcb2/.esch2) boards.
---

# eprj3-lens — 多模态 AI Agent 资深工程师审板闭环技能

当你审查、调试或签发嘉立创 EDA 专业版（`.eprj3` / `.epcb2` / `.esch2`）与生产包（`Gerber.zip` / `BOM` / `CPL`）时，**绝对不要**把上万行 `.epcb2` 整文件塞进上下文，也不要只看桌面端导出的全层糊图。请严格按以下 4 步「资深 Layout 工程师视觉闭环」工作：

## 第 1 步：秒级全板概览 + 空间按需切片（不爆上下文）
1. 先获取全板语义摘要（板框尺寸、器件数、核心多脚 IC 列表、嵌入式封装数量）：
   - CLI: `eprj3-lens summary <project_dir_or_epcb2>`
   - MCP: `inspect_board_summary(project_path=...)`
2. 针对关键 IC（如 QFN/ESP32/PMIC）或高危网络做按需空间切片，获取紧凑 JSON（含焊盘层号、阻焊/锡膏扩窗、Layer 7 vs Layer 9 自定义 FILL、到补强边距离）：
   - CLI: `eprj3-lens slice <project> --focus U1 --margin 2.0`
   - MCP: `slice_region(project_path=..., component="U1", margin_mm=2.0)`

## 第 2 步：一键源码-真光绘交叉等价体检（自动切出缺陷显微镜图）
在放行打板前，**必须**用真实导出生产包执行交叉等价核验：
- CLI: `eprj3-lens verify <project> --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv --out-dir out/verify`
- MCP: `verify_production_pack(project_path=..., gerber_path=..., bom_path=..., cpl_path=..., out_dir=...)`

重点关注 6 类「CLI 语法检查抓不到、但打板必翻车」的致命缺陷：
1. **`GHOST_WRITEBACK_RISK`**：`.esch2` 与 `.epcb2` 中同 UUID 嵌入封装的 `GTP (L7)` / `GTO (L3)` / `topPasteExpansion` 不一致——一开客户端保存，旧实心锡膏/压盘丝印会幽灵复活！
2. **`WRONG_LAYER_PASTE_ON_ASSEMBLY` / `GERBER_PASTE_ZERO`**：把自定义锡膏画到 `layerId=9 (TOP_ASSEMBLY/GTA)` 而非 `layerId=7 (GTP)`，`lceda-pro format validate` 会 PASS，但钢网导出直接变 **0% 锡膏**！
3. **`GERBER_EPAD_PASTE_OVERAGE` / `GERBER_SOURCE_PASTE_MISMATCH`**：QFN/DFN 的 `EPAD` 实心锡膏 > 78% 未降锡膏，或真光绘 `GTP` 与源码 `.epcb2` 不一致。
4. **`DUPLICATE_DRILL_FILE`**：生产包中存在多份重叠 PTH 钻孔文件。
5. **`VIA_IN_NON_EPAD_PAD`**：非 EPAD 的普通贴片焊盘内打孔（哪怕是同网络也会虹吸虚焊）。
6. **`GND_FRAGMENTED_ISLANDS` / `STIFFENER_EDGE_STRADDLE` / `SILK_ON_PAD`**：底层地平面割裂成多个孤岛或出现 `<0.30 mm` 伪连通细颈、FPC 补强硬边压在器件/焊盘下、丝印压住阻焊开窗。

## 第 3 步：用 6 种工程师视觉显微镜「亲眼看图」复核
对 `verify` 报告的每个热点和每颗高密 IC，按需调用 `eprj3-lens view`（纯离线 100–300 ms 高清 PNG，然后用看图工具亲自检查！）：

| 审查目标 | 推荐命令 / 视图模式 | 你要肉眼确认什么 |
|---|---|---|
| **钢网/阻焊/错层核查** | `view ... --preset smt_stencil --focus U1 --scale 140` | 紫色 `GTS` 完整包住红色铜盘；青色 `GTP` 在 EPAD 上为四格/网格降锡膏；无橙色 `L9 GTA` 误画块 |
| **源码 vs 真光绘 XOR 差分** | `view ... --diff-gerber fab/Gerber.zip --diff-layer GTP --focus U1 --scale 140` | 绿色=一致；**洋红色=源码有但 Gerber 丢失（0% 锡膏！）**；**琥珀橙=Gerber 多出（幽灵回灌复活！）** |
| **底层 GND 割裂与伪连通** | `view ... --color-by-island GND --island-layer 2` | 整板地平面是否单一荧光色；若多色孤岛或出现红色 `THIN NECK` 标尺，立即补过孔或改走线 |
| **单网链路追踪** | `view ... --highlight-nets GND,VBUS,SPI_CLK --dim-others 0.15` | 其余铜皮压暗至 15%，清晰核查关键电源/高速回流路径与过孔换层 |
| **丝印压盘核查** | `view ... --preset silk_check --focus U1 --scale 120` | 黄色 `GTO` 丝印线/位号不压入紫色 `GTS` 焊盘开窗 |
| **FPC 补强边内退** | `view ... --preset fpc_stiffener` | 红色 `0.8 mm` 补强硬边警戒带内无跨边器件或焊盘 |
| **2D 直流压降 & 物理热像仪** | `view ... --overlay ir_drop --overlay-net VBUS --current 2.0 --copper 1oz` | 真实 PCB 底图叠加热力图，锁定压降峰值、窄颈电流密度热点与过载单过孔（`ΔT > 25°C`） |
| **参考地跨分割 & 测地回流** | `view ... --overlay return_path --overlay-net CLK_100M --ref-net GND` | 青色信号线跨越底层地平面割裂槽，琥珀色虚线展示真实 8 邻域 Dijkstra 回流绕行路径与绕行比 |
| **交互式人工复核工作台** | `workbench <project> --gerber fab/Gerber.zip --ir-net VBUS --return-signal CLK_100M -o workbench.html` | 输出离线单文件 HTML5 CAD + 物理场工作台交付给硬件工程师复核 |

## 第 4 步：2D 物理场量化分析与闭环自愈（`eprj3-lens physics`）
对大电流电源轨、超薄 FPC（`1/3oz` / `1/2oz` `FPC_PI`）及高速时钟线，直接调用内置准静态物理求解器：
- **2D 压降与温升求解**：`eprj3-lens physics ir-drop <project> --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir.png`（MCP: `analyze_physics`）
- **铜厚敏感度扫描**：`eprj3-lens physics sweep-copper <project> --net VBUS --current 2.0 --coppers 1/3oz,1/2oz,1oz,2oz`
- **跨槽回流测地绕行**：`eprj3-lens physics return-path <project> --signal CLK_100M --ref GND -o ret.png`
- **去耦电容 3D 环路评估**：`eprj3-lens physics decoupling <project>`
- **安全可控闭环修复**：`eprj3-lens physics autofix <project> --net VBUS --current 2.0 --signal CLK_100M --out-epcb2 fixed.epcb2`（自动加宽瓶颈走线、插入并联电源过孔、跨槽搭接 GND 铜桥，并经 `lceda-pro format validate` 门禁验证后复算前后对比！）

## 第 5 步：修复与双端同步红线
- 修复封装内锡膏/丝印时，**必须同时同步 `.epcb2` 与 `.esch2` 中的同 UUID `FOOTPRINT` 记录**，再跑 `eprj3-lens verify` 直到 `GHOST_WRITEBACK_RISK == 0` 且 `GERBER XOR IoU >= 99%`！
- 每次修改 `.epcb2` / `.esch2` 后，用 `lceda-pro format validate --file <path>`（PowerShell 加 `| Out-String`）确认 0 ERROR。
