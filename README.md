# `eprj3-lens` — 面向强视觉 AI Agent 的 `.eprj3` 制造显微镜、源码-真光绘等价核验与 2D 物理热像仪统一底座

> **#嘉立创EDA AI生态热身赛** · 精准覆盖 **工具生态赛道 #7（制造几何反向提取与生产包全等价核验引擎）+ #9（大规模硬件工程语义图底座与按需空间切片）+ B.6（2D 准静态物理场求解与热像仪闭环修复）**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Format Validated](https://img.shields.io/badge/lceda--pro%20format%20validate-PASS%20(8%2F8)-2EA043)](#四4-个自包含开源案例一键复现)
[![Pytest](https://img.shields.io/badge/pytest-7%2F7%20PASS-2EA043)](tests/test_eprj3_lens.py)
[![MCP stdio](https://img.shields.io/badge/MCP-7%20High--Level%20Tools-8A2BE2)](src/eprj3_lens/mcp_server.py)

---

## 一、为什么最强多模态 AI Agent 需要「制造显微镜 + 等价核验 + 2D 物理热像仪」统一底座？

我们在真实 **101 器件高密柔性板** 的实战复盘中，总结了阻碍 AI Agent 独立画板与签发打板的三类致命断层：

1. **文件结构与制造生产包暗坑（语法 `validate PASS` 却必翻车）**：
   - **`.esch2` → `.epcb2` 封装「幽灵回灌」**：在 `.epcb2` 里把 QFN `EPAD` 实心锡膏改成四格降锡膏、修掉压盘丝印，结果一开桌面客户端保存，`.esch2` 中同 UUID 的旧封装悄悄把实心锡膏和压盘丝印覆盖复活！
   - **层号盲猜暗坑（`layerId: 7` vs `9`）**：`layerId: 7` 是顶层锡膏 `GTP`，`layerId: 9` 是顶层装配 `GTA`。写错层号 `lceda-pro format validate` 照样 **PASS**，但导出钢网直接变 **0% 锡膏**！
   - **异构格式与单位陷阱**：PCB 常规图元用 `1 mil`（`0.0254 mm`），而 `POURED.pourFill` 用 `10 mil`（`0.254 mm`）；事件流含数千条 `body={}` 墓碑删除记录与废弃 `POURED`；焊盘 `RECT`/`ELLIPSE`/`POLYGON` 异构共存。
2. **缺少「资深 Layout 工程师的眼睛」**：
   - 桌面端截整板糊图慢且常留僵尸进程，看不清 `0.50 mm` 焊盘扩窗、`EPAD` 四格锡膏、底层 GND 割裂与 `0.20 mm` 伪连通细颈、FPC 补强硬边跨器件；把 1.4 万行 `.epcb2` 原文直接塞进 LLM 更会直接撑爆上下文。
3. **缺少「毫秒级 2D 物理场直觉」**：
   - 传统规则检查（DRC）只看间距不看物理场：一条合法的 `0.25 mm` 细颈电源线或单个 `0.20 mm` 过孔在 `2.0 A` 下温升可飙升至 **`82.4°C`**；一条高速时钟线跨越底层 GND 分割槽时 DRC 全绿，但回流被迫绕行形成巨大 EMI 环路；超薄 `1/3 oz FPC_PI` 与 `1 oz / 2 oz FR4` 的压降与温升差距高达 **5–10 倍**！

**`eprj3-lens` 将三大能力融合于同一套 `BoardModel` 统一 IR（零重复解析器）**：
- **制造显微镜**：纯离线 **50–150 ms** 高清出图（6 种工程师视图 + 离线单文件交互式 HTML5 工作台）；
- **源码-真光绘等价核验**：完整解析 `.esch2`/`.epcb2` + 真 RS-274X Gerber/Excellon + BOM/CPL，拦截幽灵回灌、错层 0% 锡膏、重复钻孔、盘中孔、补强硬边等致命缺陷；
- **2D 物理热像仪与闭环自愈**：反走样 SDF 铜皮光栅化 + 显式过孔孔壁电阻耦合的稀疏矩阵求解器（`scipy.sparse.linalg.spsolve`）、IPC-2152 走线/过孔温升、8 邻域 Dijkstra 回流测地绕行、3D 去耦环路评估与安全可控 `.epcb2` 手术级 `autofix`（经 `lceda-pro format validate` 门禁验证）！

---

## 二、工程师级视觉显微镜 + 2D 物理热像仪实测真图

以下全部高清图片均由本仓库 100% 原创自包含开源案例经 `eprj3-lens` **纯离线渲染（46–135 ms，无需打开桌面 GUI）** 生成：

### 1. 制造显微镜 6 大视图（Case 1 – Case 3）

| 视图 ① `smt_stencil` 抓出 `layerId=9 (GTA)` 错层变 0% 锡膏 | 视图 ⑤ 源码 vs 真光绘 `GTP` XOR 抓出 `.esch2` 幽灵回灌复活实心锡膏 (`IoU=77.8%`) |
|---|---|
| ![SMT Stencil Wrong Layer L9 Trap](docs/images/view1_case1_u2_wrong_layer_smt_stencil.png) | ![Case 1 Ghost Writeback XOR](docs/images/view5_case1_u1_ghost_writeback_xor.png) |

| 视图 ② 单网高亮压暗其余铜皮 (`--highlight-nets VBUS,SPI_CLK`) | 视图 ③ 地平面连通域荧光分色 (`--color-by-island GND`，3 孤岛 + `0.20mm` 细颈) |
|---|---|
| ![Net Highlight VBUS SPI_CLK](docs/images/view2_case2_net_highlight_vbus_spiclk.png) | ![GND 3 Islands Fluorescent](docs/images/view3_case2_gnd_3islands_fluorescent.png) |

| 视图 ④A FPC 补强硬边 `0.8 mm` 警戒带 (`fpc_stiffener`) | 视图 ④B 丝印压盘高倍显微镜 (`silk_check --focus U1 --scale 150`) |
|---|---|
| ![FPC Stiffener Danger Zone](docs/images/view4a_case2_fpc_stiffener_danger.png) | ![Silkscreen Check U1](docs/images/view4b_case2_u1_silk_check_microscope.png) |

> 视图 ⑤ 洁净量产板对照（Case 3）：源码四格 EPAD 锡膏与真光绘 `GTP` 像素级 100% 等价（`IoU = 100.0%`，`0.00 mm²` 偏差）：
> ![Case 3 Clean XOR Pass](docs/images/view5b_case3_u1_clean_xor_pass.png)

### 2. 新增 2D 物理热像仪 & 测地回流叠加视图（Case 4，合并自 `eprj3-fast-pi-thermal`）

| `--overlay ir_drop` 修复前：窄颈与单过孔过载 (`75.0 mV`, `ΔT=82.4°C`, `BLOCKER`) | `physics autofix` 闭环修复后：自动加宽+并联过孔 (`26.5 mV`, `ΔT=5.0°C`, `OK`!) |
|---|---|
| ![Case 4 IR-Drop Before](docs/images/view7a_case4_ir_drop_before.png) | ![Case 4 IR-Drop After Autofix](docs/images/view7c_case4_ir_drop_after_autofix.png) |

> **`--overlay return_path`**：真实 PCB 底图叠加底层 `GND` 铜皮与 `4.16 mm` 分割槽，青色 `CLK_100M` 跨槽处标红，琥珀色虚线精准绘制 **8 邻域 Dijkstra 测地回流绕行路径**（`autofix` 自动跨槽搭接 GND 铜桥后归零至 `0 splits / 0.99x`）：
> ![Case 4 Return Path Split Detour](docs/images/view7b_case4_return_path_split.png)

### 3. 视图 ⑥ 交互式单文件 HTML5 CAD + 物理场工作台
零外部依赖，离线直接用浏览器打开：
- 制造缺陷复核工作台：[`docs/case2_workbench.html`](docs/case2_workbench.html)
- 2D 物理热像仪 + 测地回流交互工作台：[`docs/case4_physics_workbench.html`](docs/case4_physics_workbench.html)（支持实时开关 `2D IR-Drop Thermal Map`、`Geodesic Return Path` 与全部 15 个 CAD 图层！）

---

## 三、安装与全能力 CLI

```bash
pip install -e .
```

```bash
# 1. 紧凑语义摘要与按需空间切片（绝不塞爆大模型上下文）
eprj3-lens summary <project>
eprj3-lens slice <project> --focus U1 --margin 2.0

# 2. 离线渲染 6 种制造显微镜 + 2 种物理场叠加 PNG（50–150 ms，无 GUI）
eprj3-lens view <project> -o out.png --preset smt_stencil --focus U1 --scale 150
eprj3-lens view <project> -o out.png --highlight-nets VBUS,SPI_CLK --dim-others 0.15
eprj3-lens view <project> -o out.png --color-by-island GND --island-layer 2
eprj3-lens view <project> -o out.png --focus U1 --scale 150 --diff-gerber fab/Gerber.zip --diff-layer GTP
eprj3-lens view <project> -o ir.png --overlay ir_drop --overlay-net VBUS --current 2.0 --copper 1oz
eprj3-lens view <project> -o rp.png --overlay return_path --overlay-net CLK_100M --ref-net GND

# 3. 源码-真光绘交叉等价核验（含 lceda-pro format validate + 自动切出缺陷热点 PNG）
eprj3-lens verify <project> --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv --out-dir out/verify

# 4. 2D 物理场求解与安全闭环自愈（ir-drop / return-path / decoupling / sweep-copper / autofix）
eprj3-lens physics ir-drop <project> --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir.png
eprj3-lens physics sweep-copper <project> --net VBUS --current 2.0 --coppers 1/3oz,1/2oz,1oz,2oz
eprj3-lens physics return-path <project> --signal CLK_100M --ref GND -o rp.png
eprj3-lens physics decoupling <project>
eprj3-lens physics autofix <project> --net VBUS --current 2.0 --signal CLK_100M --out-dir out/autofix

# 5. 生成交互式单文件 HTML5 工作台（可同时嵌入制造体检 + 2D 热像图 + 测地回流）
eprj3-lens workbench <project> --gerber fab/Gerber.zip --ir-net VBUS --return-signal CLK_100M -o workbench.html
```

---

## 四、4 个自包含开源案例一键复现

`examples/` 下全部 4 个 100% 原创开源工程（共 **8/8 个 `.epcb2` 与 `.esch2` 文件**）均通过本机 **`lceda-pro format validate`（`ok=True, error=0, warning=0`）**：

| 开源案例 | `format validate` | 埋入场景 / 设计意图 | 实测结果 |
|---|---|---|---|
| **Case 1** `case1_ghost_writeback_and_wrong_layer` | `.epcb2` PASS<br>`.esch2` PASS | `U1` 幽灵回灌复活 EPAD 实心锡膏 + `U2` 错画 `L9 (GTA)` 变 0% 钢网 + 重复 PTH 钻孔 | `verify`: **FAIL (6 ERROR)**，精准检出幽灵回灌、L9 错层、0% 锡膏、EPAD 100% 过量与重复钻孔 |
| **Case 2** `case2_high_density_visual_inspection` | `.epcb2` PASS<br>`.esch2` PASS | 底层 `GND` 3 孤岛 + `0.20 mm` 细颈 + `R1.1` 同网盘中孔 + 丝印压盘 + FPC 补强硬边骑跨 | `verify`: **FAIL (3 ERROR, 4 WARN)**，产出全套 6 视图 PNG 与 `case2_workbench.html` |
| **Case 3** `case3_clean_production_ready` | `.epcb2` PASS<br>`.esch2` PASS | 双端同步、EPAD 四格 L7 锡膏（51.8%）、统一 GND 平面、补强内退 ≥ 2.0 mm | `verify`: **PASS (0 ERROR, 0 WARN, 0 误报)**，`GTP XOR IoU = 100.0%` |
| **Case 4** `case4_physics_ir_thermal_return_path` | `.epcb2` PASS<br>`.esch2` PASS | `VBUS 2.0 A` 窄颈（`0.25 mm`）+ 单过孔过载（`0.20 mm` 孔）+ `CLK_100M` 跨 GND 槽回流 + 远近去耦电容对照 | 修复前：`75.0 mV / ΔT=82.4°C [BLOCKER]`、`1 split / 1.13x`、`C2=60.0 mm`<br>`autofix` 后（`format validate PASS`）：**`26.5 mV / ΔT=5.0°C [OK]`、`0 splits / 0.99x [OK]`**！ |

一键跑通全部单测：

```bash
pytest -v
```

---

## 五、真实 101 器件复杂高密柔性板离线只读压测结论（零私有数据入库）

在严格只读模式下，我们对一块真实 **101 器件、294 焊盘、2,166 段走线、134 个过孔、14,329 行 `.epcb2`（含 8,145 条墓碑、18 个内嵌封装、`POLYGON` EPAD、不规则 L 区双面 `10 mil POURED` 铺铜、真实嘉立创 10 层 RS-274X Gerber）** 完成了制造核验 + 2D 物理场全链路压测（绝不修改、绝不泄露任何私有文件进仓库）：

| 压测维度 | 实测指标 |
|---|---|
| 14,329 行 `.epcb2` + `.esch2` 全量解析 | **166.8 ms**（0 崩溃） |
| 真实 10 层 RS-274X Gerber + Excellon + BOM/CPL 解析 | **134.6 ms**（完整解析 `Rect`/`RoundRect`/`PolygonMacro1–7`） |
| `U1` / `U3` 源码 vs 真光绘 `GTP` XOR 精度 | **IoU = 99.76% / 99.89%**（`96–116 ms`） |
| 真实 `+3V3` 电源轨 2D IR-Drop（`429×293` 网格，`0.5 A, 1oz FPC_PI`） | **34.4 ms** 求解（`26.87 mV`, `R_eff=53.7 mΩ`, `ΔT=5.2°C [OK]`），叠加热像渲染 `135.5 ms` |
| 真实 `+3V3` 四档铜厚扫描（`1/3oz`→`1/2oz`→`1oz`→`2oz`） | **`77.28 mV (30.3°C) → 51.74 mV (15.6°C) → 26.87 mV (5.2°C) → 13.66 mV (3.4°C)`**（`21–24 ms/次`） |
| 真实不规则 L 区双面 `GND` 铺铜 2D IR-Drop（`0.8 A`） | **103.1 ms** 求解（`15.13 mV`, `R_eff=18.9 mΩ`, `ΔT=14.9°C [WARN]`） |
| 真实信号网 `VDD_EPD` 跨不规则地平面 8 邻域测地回流 | **20.5 ms** 求解，`76.0 ms` 叠加渲染 |
| 全板 40 组真实 IC-去耦电容 3D 环路自动发现与评估 | **81.7 ms** 完成全部 40 组评估 |

---

## 六、轻量原生 7 工具 MCP 接入与 Agent Skill

`eprj3-lens --mcp stdio` 保持极度精简，**仅暴露 7 个高层工程师工具**（涵盖视觉观测、按需切片、生产包等价核验、2D 物理求解与闭环自愈）：

1. `inspect_board_summary` — 整板语义概览
2. `slice_region` — 按器件/网络/坐标框按需空间切片
3. `render_view` — 离线显微镜与物理热像/回流叠加 PNG（支持 `preset` / `highlight_nets` / `color_by_island` / `diff_gerber` / `overlay="ir_drop"|"return_path"`）
4. `verify_production_pack` — 源码-真光绘全等价核验 + 自动热点切片
5. `generate_workbench` — 生成交互式单文件 HTML5 工作台
6. `analyze_physics` — 一键运行 2D DC IR-Drop + IPC-2152 温升 + 铜厚扫描 + 8 邻域测地回流 + 去耦环路评估
7. `autofix_physics` — 手术级 `.epcb2` 物理修复 + `lceda-pro format validate` 门禁 + 前后量化对比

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

配套 [`SKILL.md`](SKILL.md) 让任意多模态大模型开箱即用完整的「切片 → 等价核验 → 显微镜看图 → 2D 热像仪求解 → 闭环自愈」硬件审查工作流。

---

## 七、统一架构目录

```text
src/eprj3_lens/
├── models.py              # 统一毫米 Y-up BoardModel & FabPack IR（全栈唯一解析模型）
├── parsers/               # .eprj3/.epcb2/.esch2 + 真 RS-274X Gerber + Excellon + BOM/CPL
├── spatial.py             # Shapely STRtree 空间索引与按需语义切片
├── analysis.py            # GND 孤岛分割/颈宽估算 + 盘中孔 + 丝印压盘 + 补强硬边
├── physics/               # 融合自 eprj3-fast-pi-thermal 的 2D 准静态物理引擎（直连 BoardModel）
│   ├── models.py          # StackupConfig (1/3oz..2oz, FR4/FPC_PI) & 求解结果模型
│   ├── formulas.py        # 铜电阻率、孔壁电阻、IPC-2152 走线/过孔温升与反演公式
│   ├── rasterizer.py      # 抗锯齿 SDF 走线/焊盘/过孔 + Pillow 2x 过采样多边形光栅化
│   ├── ir_solver.py       # 稀疏基尔霍夫 2D 压降求解 (spsolve)、自动端口推断与铜厚扫描
│   ├── return_path.py     # 参考地跨分割检测与 8 邻域 Dijkstra 测地回流绕行比
│   ├── decoupling.py      # 多层 3D 去耦电容物理环路长度与电感评估
│   └── autofix.py         # 手术级 .epcb2 物理写回 + lceda-pro format validate 校验
├── renderer/
│   ├── presets.py         # 6 种工程师暗色 CAD 视图预设与高对比色板
│   ├── raster.py          # 离线显微镜渲染 + Gerber XOR + Inferno 2D 热像仪/回流叠加
│   └── workbench.py       # 离线单文件交互式 HTML5 CAD + 物理场工作台
├── verifier.py            # 源码-真光绘交叉等价核验引擎
├── cli.py                 # summary / slice / view / verify / workbench / physics / --mcp stdio
└── mcp_server.py          # 7 工具原生 stdio MCP 服务端
```

---

## License

MIT License
