# `eprj3-lens` — 面向强视觉 AI Agent 的 `.eprj3` 工程师级视觉显微镜、空间切片与源码-真光绘交叉核验底座

> **#嘉立创EDA AI生态热身赛** · 精准对标 **赛道 #7（制造几何反向提取与生产包全等价核验引擎）+ 赛道 #9（大规模硬件工程语义图底座与按需空间切片）**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Format Validated](https://img.shields.io/badge/lceda--pro%20format%20validate-PASS%20(6%2F6)-2EA043)](#3-个自包含开源案例一键复现)
[![Pytest](https://img.shields.io/badge/pytest-6%2F6%20PASS-2EA043)](tests/test_eprj3_lens.py)
[![MCP stdio](https://img.shields.io/badge/MCP-5%20High--Level%20Tools-8A2BE2)](src/eprj3_lens/mcp_server.py)

---

## 一、为什么最强多模态视觉大模型在 `.eprj3` 里依然画得很痛苦？

我们在真实 **101 器件高密柔性板** 的实战复盘中，定位到阻碍 AI Agent 独立审板与签发打板的两层根本痛点：

1. **文件格式与客户端暗坑（语法 `validate PASS` 却必翻车）**：
   - **`.esch2` → `.epcb2` 封装「幽灵回灌」**：在 `.epcb2` 中辛辛苦苦把 QFN `EPAD` 的实心锡膏改成四格降锡膏、修掉压盘丝印，结果一开桌面客户端保存，`.esch2` 里同 UUID 的旧嵌入封装悄悄把实心锡膏和旧丝印覆盖复活！
   - **层号盲猜暗坑（`layerId: 7` vs `9`）**：`layerId: 7` 是顶层锡膏 `GTP`，`layerId: 9` 是顶层装配 `GTA`。把自定义锡膏画到 `9` 层，`lceda-pro format validate` 照样 **PASS**，但导出钢网直接变 **0% 锡膏**！
   - **异构单位与事件流细节**：PCB 常规图元用 `1 mil`（`0.0254 mm`），而 `POURED.pourFill` 却用 `10 mil`（`0.254 mm`）；记录流里大量 `body={}` 墓碑删除记录与废弃 `POURED` 残影；焊盘 `RECT`/`ELLIPSE`/`POLYGON` 异构共存。
2. **缺少「资深 Layout 工程师的眼睛」**：
   - 桌面端截整板糊图慢且常留僵尸进程，根本看不清 `0.50 mm` QFN 焊盘扩窗、`EPAD` 避孔四格锡膏、底层 GND 割裂与 `0.20 mm` 伪连通细颈、FPC 补强硬边跨器件；
   - 把 14,000+ 行 `.epcb2` 原文塞进 LLM 直接爆掉上下文。
   - 资深工程师审板根本不看全层糊图，而是高频使用：**单层/组合图层透视（Shift+S）**、**单网高亮压暗其余铜皮（Ctrl+Click）**、**地平面连通域荧光分色**、**器件高倍显微镜对焦 + 毫米标尺**、**源码 vs 真光绘 XOR 差分透视**！

**`eprj3-lens` 正是为此而生**：纯离线 **50–150 ms** 高清出图（不拉起桌面 GUI）、毫秒级 STRtree 空间按需切片、真 RS-274X Gerber & Excellon 反向几何解析与源码交叉核验，为任意多模态 AI Agent（GPT / Claude / Gemini / Qwen）配上一双资深 Layout 工程师的眼睛！

---

## 二、6 种资深工程师级专业视觉视图（开源案例实测真图）

以下全部高清图片由本仓库 100% 原创开源案例经 `eprj3-lens` **离线 46–120 ms** 直接渲染生成：

### 视图 ① 图层预设透视（`--preset smt_stencil`）——一秒抓出 `layerId=9 (GTA)` 错层变 0% 锡膏
> `case1` 中 `U2.EP` 的自定义四格锡膏被误画到 `layerId=9 (TOP_ASSEMBLY/GTA)`，`lceda-pro format validate` 报 **PASS (0 error)**，但 `smt_stencil` 视图用醒目琥珀橙直接暴露 `L9 GTA` 误画块且无青色 `GTP`！

![SMT Stencil Wrong Layer L9 Trap](docs/images/view1_case1_u2_wrong_layer_smt_stencil.png)

### 视图 ② 按网络高亮 + 压暗其余铜皮（`--highlight-nets VBUS,SPI_CLK --dim-others 0.15`）
> 将其余无关铜皮压暗至 15%，用高对比荧光色隔离追踪 `VBUS` 与 `SPI_CLK` 链路，同时红十字锁定 `R1.1` 的**非 EPAD 同网盘中孔（`VIA_IN_NON_EPAD_PAD`）**！

![Net Highlight VBUS SPI_CLK](docs/images/view2_case2_net_highlight_vbus_spiclk.png)

### 视图 ③ 地平面连通域荧光分色（`--color-by-island GND --island-layer 2`）
> 自动对底层 `GND` 铺铜做拓扑连通域分割与形态学腐蚀颈宽估算：一眼看清底层地平面被割裂为 **3 块孤岛（54% / 25% / 21%）**，并用红色靶心精准锁定 Island #1 内部 `0.20 mm` **伪连通细颈（`THIN NECK`）**！

![GND 3 Islands Fluorescent](docs/images/view3_case2_gnd_3islands_fluorescent.png)

### 视图 ④ 显微镜对焦 + FPC 补强 `0.8 mm` 警戒带 & 丝印压盘核查（`--preset fpc_stiffener` / `silk_check`）
> 左侧：FPC 补强层（`GME`）自动叠加半透明红色 `0.8 mm` 警戒带，直击 `C3` 骑跨硬边（`0.00 mm STRADDLE`）与 `R2` 距边过近（`0.37 mm < 0.80 mm`）。
> 右侧：`silk_check` 高倍显微镜对焦 `U1`（`150 px/mm` + 真实 `1 mm` 比例尺 + 防重叠脚号/网名），直击黄色 `GTO` 丝印线压过 `U1.1–U1.4` 阻焊开窗！

| FPC 补强硬边与 `0.8 mm` 警戒带 (`fpc_stiffener`) | 丝印压盘高倍显微镜 (`silk_check --focus U1 --scale 150`) |
|---|---|
| ![FPC Stiffener Danger Zone](docs/images/view4a_case2_fpc_stiffener_danger.png) | ![Silkscreen Check U1](docs/images/view4b_case2_u1_silk_check_microscope.png) |

### 视图 ⑤ 源码（`.epcb2`）vs 真光绘（`Gerber.zip`）XOR 差分透视（`--diff-gerber`）
> 将 `.epcb2` 预期锡膏与真实 RS-274X `Gerber_TopPasteMaskLayer.GTP` 映射到同一毫米像素网格做 NumPy 逐像素 XOR：
> - **左图（Case 1 幽灵回灌翻车）**：`.epcb2` 里是 51.8% 四格降锡膏，但 `.esch2` 旧封装在导出时复活了 100% 实心锡膏——多出的琥珀橙十字框架触目惊心（`IoU = 77.8%`）！
> - **右图（Case 3 量产就绪）**：源码与真光绘 100% 像素级等价（**`IoU = 100.0%`，`0.00 mm²` 偏差**）！

| Case 1 `U1` 幽灵回灌 XOR (`IoU = 77.8%`, FAIL) | Case 3 `U1` 源码-真光绘等价 XOR (`IoU = 100.0%`, PASS) |
|---|---|
| ![Case 1 Ghost Writeback XOR](docs/images/view5_case1_u1_ghost_writeback_xor.png) | ![Case 3 Clean XOR Pass](docs/images/view5b_case3_u1_clean_xor_pass.png) |

### 视图 ⑥ 交互式单文件 HTML5 显微镜工作台（`workbench.html`）
> 零外部依赖，浏览器直接打开 [`docs/case2_workbench.html`](docs/case2_workbench.html) 即可像桌面 CAD 一样滚轮缩放、拖拽、实时毫米坐标读数、一键切换 8 种视图预设、自由开关 15 个图层、搜索器件、高亮任意网络，点击侧边栏体检缺陷直接对焦跳转！

---

## 三、安装与快速上手

```bash
# 克隆后安装（依赖 Pillow, numpy, shapely, scipy, mcp）
pip install -e .
```

### 核心 CLI 命令

```bash
# 1. 全板紧凑概览（不塞爆 LLM 上下文）
eprj3-lens summary examples/case2_high_density_visual_inspection/case2_high_density_visual_inspection

# 2. 按器件/网络/坐标框按需空间切片（输出紧凑语义 JSON）
eprj3-lens slice examples/case2_high_density_visual_inspection/case2_high_density_visual_inspection --focus U1 --margin 2.0

# 3. 离线渲染 6 种工程师显微镜 PNG（50–150 ms，不启动 GUI）
eprj3-lens view <project> -o out.png --preset smt_stencil --focus U1 --margin 1.6 --scale 150
eprj3-lens view <project> -o out.png --highlight-nets VBUS,SPI_CLK --dim-others 0.15
eprj3-lens view <project> -o out.png --color-by-island GND --island-layer 2
eprj3-lens view <project> -o out.png --focus U1 --scale 150 --diff-gerber fab/Gerber.zip --diff-layer GTP

# 4. 源码-真光绘交叉等价核验（自动执行 lceda-pro format validate + 输出 JSON + 切出每个违规热点 PNG）
eprj3-lens verify <project> --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv --out-dir out/verify

# 5. 生成离线单文件交互式 CAD 工作台
eprj3-lens workbench <project> --gerber fab/Gerber.zip -o workbench.html
```

---

## 四、3 个自包含开源案例一键复现

本仓库 `examples/` 下包含 3 个 **100% 原创自包含、且全部通过本机 `lceda-pro format validate`（0 ERROR / 0 WARNING）** 的开源工程（含 `.eprj3` / `.esch2` / `.epcb2` + 真实 RS-274X `Gerber.zip` + Excellon `.DRL` + `BOM` / `CPL`）：

| 开源案例 | `format validate` | 埋入场景 / 设计意图 | `eprj3-lens verify` 实测结果 |
|---|---|---|---|
| **Case 1**: `case1_ghost_writeback_and_wrong_layer` | `.epcb2` PASS<br>`.esch2` PASS | `U1` `.esch2`→`.epcb2` 幽灵回灌复活 EPAD 实心锡膏 + `U2` 错画 `layerId=9 (GTA)` 变 0% 钢网 + 重复 PTH 钻孔文件 | **FAIL (6 ERROR)**：精准抓出 `GHOST_WRITEBACK_RISK`、`WRONG_LAYER_PASTE_ON_ASSEMBLY`、`GERBER_EPAD_PASTE_OVERAGE (100% vs 51.8%)`、`GERBER_PASTE_ZERO`、`DUPLICATE_DRILL_FILE` |
| **Case 2**: `case2_high_density_visual_inspection` | `.epcb2` PASS<br>`.esch2` PASS | 底层 `GND` 割裂为 3 孤岛 + `0.20 mm` 伪连通细颈 + `R1.1` 同网盘中孔 + `U1`/`C1` 丝印压盘 + `C3` 跨 FPC 补强硬边 & `R2` 距边 `0.37 mm` | **FAIL (3 ERROR, 4 WARN)**：全量检出 `GND_FRAGMENTED_ISLANDS (3)`、`GND_PSEUDO_CONNECTION (0.20mm)`、`VIA_IN_NON_EPAD_PAD`、`SILK_ON_PAD`、`SILK_TEXT_ON_PAD`、`STIFFENER_EDGE_STRADDLE`、`STIFFENER_EDGE_TOO_CLOSE` |
| **Case 3**: `case3_clean_production_ready` | `.epcb2` PASS<br>`.esch2` PASS | `.esch2`/`.epcb2` 双端同步、EPAD 四格 L7 锡膏（51.8%）、单一大块 GND 地平面、补强内退 ≥ 2.0 mm、源码与真光绘 100% 等价 | **PASS (0 ERROR, 0 WARN, 0 误报)**，`GTP XOR IoU = 100.0%` |

一键复现全部 3 个案例与自动化单测：

```bash
# 案例 1：抓幽灵回灌 + L9 错层 0% 锡膏 + 重复钻孔
eprj3-lens verify examples/case1_ghost_writeback_and_wrong_layer/case1_ghost_writeback_and_wrong_layer \
  --gerber examples/case1_ghost_writeback_and_wrong_layer/fab/Gerber_case1_ghost_writeback_and_wrong_layer.zip \
  --bom examples/case1_ghost_writeback_and_wrong_layer/fab/BOM_case1_ghost_writeback_and_wrong_layer.csv \
  --cpl examples/case1_ghost_writeback_and_wrong_layer/fab/CPL_case1_ghost_writeback_and_wrong_layer.csv \
  --out-dir out/case1

# 案例 2：6 视图高密审查 + 交互式工作台
eprj3-lens verify examples/case2_high_density_visual_inspection/case2_high_density_visual_inspection \
  --gerber examples/case2_high_density_visual_inspection/fab/Gerber_case2_high_density_visual_inspection.zip \
  --bom examples/case2_high_density_visual_inspection/fab/BOM_case2_high_density_visual_inspection.csv \
  --cpl examples/case2_high_density_visual_inspection/fab/CPL_case2_high_density_visual_inspection.csv \
  --out-dir out/case2

# 案例 3：量产洁净板（0 误报 PASS）
eprj3-lens verify examples/case3_clean_production_ready/case3_clean_production_ready \
  --gerber examples/case3_clean_production_ready/fab/Gerber_case3_clean_production_ready.zip \
  --bom examples/case3_clean_production_ready/fab/BOM_case3_clean_production_ready.csv \
  --cpl examples/case3_clean_production_ready/fab/CPL_case3_clean_production_ready.csv \
  --out-dir out/case3

# 运行自动化测试套件
pytest -v
```

---

## 五、真实 101 器件复杂高密柔性板离线兼容性压测（只读脱敏结论）

为确保 `eprj3-lens` 不只是玩具 Demo，我们在本地对一块真实 **101 颗器件、294 个焊盘、2,166 段走线、134 个过孔、14,329 行 `.epcb2`（含 8,145 条事件流墓碑记录、18 个内嵌 `FOOTPRINT`、异构 `RECT`/`ELLIPSE`/`POLYGON` 焊盘、`10 mil` `POURED` 铺铜、真实嘉立创导出 10 层 RS-274X Gerber 含 `Rect`/`RoundRect`/`PolygonMacro1–7` 宏定义）** 进行了离线只读压测（绝不包含任何私有设计文件进仓库）：

| 压测维度 | 实测结果 |
|---|---|
| 14,329 行 `.epcb2` + `.esch2` 全量解析（含墓碑回放与内嵌封装展开） | **177.0 ms**（0 崩溃） |
| 真实嘉立创 10 层 RS-274X Gerber + Excellon DRL + BOM/CPL 解析 | **134.6 ms**（完整吃透 `AM` 宏表达式与 `RoundRect`） |
| `U1`（180° 旋转 `POLYGON` EPAD + 4 格自定义 L7 锡膏）GTP XOR 精度 | **IoU = 99.76%**，耗时 **115.8 ms** |
| `U3`（270° 旋转 33 脚 QFN + 32 个自定义 L7 锡膏）GTP XOR 精度 | **IoU = 99.89%**，耗时 **96.8 ms** |
| 整板 `fpc_stiffener` / `color-by-island GND` 高清渲染（`982×1404`） | **102–107 ms** |
| 全板 294 个 SMD 焊盘源码-真光绘交叉体检 | **1.76 s** 完成全项核验（`gts_under_expansion=0`、`gtp_zero_paste=0`） |

---

## 六、轻量原生 MCP 接入与 Agent Skill

`eprj3-lens` 提供极简原生 `stdio` MCP 服务——**只暴露 5 个高层工程师观测/切片/核验工具**（绝不暴露几百个细碎画线工具污染模型上下文）：

1. `inspect_board_summary` — 整板语义概览
2. `slice_region` — 按器件/网络/矩形框按需空间切片
3. `render_view` — 100 ms 级离线 6 视图显微镜 PNG 渲染（支持预设、高亮、孤岛、XOR）
4. `verify_production_pack` — 源码-真光绘全等价核验 + 自动热点切片
5. `generate_workbench` — 生成交互式单文件 `workbench.html`

在 Claude Desktop / Cursor / T3 Code / 任意 MCP 客户端中配置：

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

配合仓库根目录的 [`SKILL.md`](SKILL.md)，任意多模态 AI Agent 均可立刻掌握「先摘要切片 → 交叉等价体检 → 6 视图亲眼看图复核 → 双端同步修复」的资深工程师闭环工作流！

---

## 七、项目架构与验收对照表

```text
src/eprj3_lens/
├── models.py              # 统一毫米(mm) Y-up 几何与语义 IR
├── parsers/
│   ├── eprj3.py           # 多 DOCHEAD 流 + 墓碑回放 + 内嵌 FOOTPRINT + 1mil/10mil 统一解析
│   ├── gerber.py          # 真 RS-274X 解析器 (AM 宏表达式安全求值 + G36/G37 + G02/G03 + LPD/LPC)
│   ├── excellon.py        # 真 Excellon .DRL 解析器 (METRIC/INCH + G85 槽孔 + 重复钻孔检测)
│   └── fab_pack.py        # Gerber.zip 自动分层 + BOM/CPL CSV 解析
├── spatial.py             # Shapely STRtree 空间索引 + 按需语义切片器 (summary / slice)
├── analysis.py            # GND 连通域孤岛分割/颈宽估算 + 盘中孔 + 丝印压盘 + 补强硬边检测
├── renderer/
│   ├── presets.py         # 6 种工程师暗色 CAD 视图预设与高对比荧光色板
│   ├── raster.py          # 离线高清显微镜渲染引擎 (含比例尺/坐标网格/防遮挡标注/NumPy XOR)
│   └── workbench.py       # 零依赖单文件交互式 HTML5 CAD 工作台
├── verifier.py            # 源码-真光绘交叉等价核验引擎 (含 lceda-pro format validate 门禁)
├── cli.py                 # CLI: summary / slice / view / verify / workbench / --mcp stdio
└── mcp_server.py          # 5 工具原生 stdio MCP 服务端
```

| 验收项 | 状态 | 说明 |
|---|---|---|
| 真实 `.eprj3`/`.epcb2`/`.esch2` + 真 RS-274X Gerber/Excellon 解析 | PASS | 完整支持墓碑、内嵌封装、`POLYGON`/`RECT`/`ELLIPSE`、`AM` 宏、`10 mil POURED` |
| 6 种资深工程师视觉视图（离线 50–150 ms 高清 PNG + HTML 工作台） | PASS | 已通过多模态看图核验，无标签遮挡 |
| 源码-真光绘交叉等价核验 + 幽灵回灌 + L9 错层检测 | PASS | 含自动热点切片 PNG 与 `lceda-pro format validate` 门禁 |
| 3 个原创自包含、过 `lceda-pro format validate` 开源案例 | PASS | 6/6 文件 `ok=True, error=0`；Case 3 达 0 误报 PASS |
| 真实 101 器件复杂大板离线只读兼容压测 | PASS | 177 ms 解析，`U1`/`U3` GTP XOR IoU 达 99.76% / 99.89%，零私有数据入库 |
| CLI + 5 工具原生 `--mcp stdio` + `SKILL.md` + `pytest` | PASS | `pytest -v` 6/6 全绿 |

---

## License

MIT License
