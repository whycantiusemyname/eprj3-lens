# 视觉显微镜与物理场图集（Visual Gallery）

> 返回主文档：[README.md](../README.md) · 完整命令参数：[CLI_AND_MCP.md](CLI_AND_MCP.md) · 规则与 Profile：[RULES_AND_PROFILES.md](RULES_AND_PROFILES.md)

`eprj3-lens` 的全部视图均由本地 Python 纯离线渲染（单张局部显微镜通常 **50–160 ms**，11 器件批量接触表约 **680 ms**），无需启动桌面 GUI，也不修改任何源文件。以下全部样张均基于仓库公开示例工程或开源 OSHWHub 参考板直接生成。

---

## 1. 批量显微接触表与自由组合显微镜

### 1.1 原生批量显微接触表（`view --contact-sheet`）

按器件分组（`--focus-group active_ics|all_ics|polarized|top_ics|bottom_ics|connectors|passives|top_all|bottom_all`）或指定位号列表（`--focus-grid U1,U2,...`）一键拼接多器件高清网格图：顶面器件自动正视（`TOP`），底面器件自动水平镜像（`BOT (MIRRORED)`）并叠加右向 `GBO` 丝印、`Pin-1` 标记、`CPL` 旋转箭头与统一毫米比例尺，将 15–20 次串行看图压缩为 1–2 次调用。

![B1 active_ics 批量显微接触表](images/contact_sheet_b1_active_ics.png)

*4 层 USB3.0 PDHUB 开源板 `active_ics` 11 颗正反混合器件 683 ms 一键渲染，自动区分 `TOP` 正视与 `BOT (MIRRORED)` 镜像。*

```bash
eprj3-lens view <project> -o active_ics_sheet.png \
  --contact-sheet --focus-group active_ics \
  --gerber fab/Gerber.zip --cpl fab/CPL.csv \
  --cols 4 --tile-size 640 --max-tiles 24 --page 1
```

### 1.2 局部自由叠层、多器件并集视野与阻焊开窗光环（`v1.6+`）

| 高密器件局部显微镜（透明叠层 + 0.5 mm 网格 + 小地图 + 焊盘光环 + P1/CPL/GTO） | 多器件并集视野（`--focus U1,R1,C2`）+ 阻焊开窗外扩光环（`--halo mask:+0.15:#00e5ff`） |
|---|---|
| ![高密器件局部显微镜](images/view8a_composable_minimap_grid_halo_pin1_cpl.png) | ![多器件并集视野与阻焊开窗光环](images/view10_mask_halo_multifocus.png) |

| 底面水平镜像真实视角（`--preset bottom_check --flip` + 板框内退警戒环） | 丝印压盘高倍放大核查（`--preset silk_check` 核查丝印笔画压入焊盘开窗） |
|---|---|
| ![底面水平镜像视角](images/view8b_bottom_view_mirrored_flip.png) | ![丝印压盘放大检查](images/view4b_case2_u1_silk_check_microscope.png) |

复现配方：

```bash
# 单器件全要素显微镜（view8a）
eprj3-lens view examples/case2_high_density_visual_inspection \
  -o u1_microscope.png \
  --focus U1 --margin 1.8 --scale 150 \
  --layers "GTL:0.85,GBL:0.30,GTS:0.55,GTO:0.85,DRL:1.0,GME:0.45" \
  --grid 0.5 --minimap \
  --halo "pad:+0.15:#00d9ff" \
  --annotate "pin1,pin_num,cpl_arrow,gto_strokes" \
  --gerber examples/case2_high_density_visual_inspection/fab/Gerber_case2_high_density_visual_inspection.zip \
  --cpl examples/case2_high_density_visual_inspection/fab/CPL_case2_high_density_visual_inspection.csv

# 多器件并集视野 + 阻焊开窗外扩安全环（view10，直接核查阻焊桥间隙）
eprj3-lens view examples/case3_clean_production_ready \
  -o mask_halo_multifocus.png \
  --focus U1,R1,C2 --margin 2.0 --scale 120 \
  --layers "GTL:0.88,GBL:0.22,GTS:0.55,GTP:0.72,GTO:0.95,DRL:1.0" \
  --grid 1.0 --minimap \
  --halo "mask:+0.15:#00e5ff" \
  --annotate "pin1,pin_num,cpl_arrow,gto_strokes" \
  --gerber examples/case3_clean_production_ready/fab/Gerber_case3_clean_production_ready.zip \
  --cpl examples/case3_clean_production_ready/fab/CPL_case3_clean_production_ready.csv

# 底面真实镜像视角（view8b）
eprj3-lens view examples/case2_high_density_visual_inspection \
  -o bottom_mirrored.png \
  --preset bottom_check --flip --grid 2.0 --minimap \
  --halo "outline:-0.5:#ff5252" \
  --annotate "pin1,refdes,cpl_arrow" \
  --cpl examples/case2_high_density_visual_inspection/fab/CPL_case2_high_density_visual_inspection.csv
```

---

## 2. 源码与真光绘差异、钢网检查与跨版本洋葱皮对比

| 源码 vs 真光绘并排对比（左：源码四格降锡膏；右：光绘实心满铺锡膏） | 改版前后洋葱皮差异（绿：未变；琥珀：新增宽母线与 3 联并联过孔） |
|---|---|
| ![源码与真光绘并排对比](images/view8c_source_vs_gerber_side_by_side.png) | ![改版前后洋葱皮差异](images/view8d_case4_before_vs_redesigned_onion_diff.png) |

| 源码 vs 真光绘 XOR 像素差分（精确高亮幽灵回灌导致的多余锡膏区域） | 干净板 XOR 校验通过（双端同步、EPAD 四格锡膏 `IoU = 100.0%`） |
|---|---|
| ![源码与真光绘 XOR 差异](images/view5_case1_u1_ghost_writeback_xor.png) | ![干净板 XOR 通过](images/view5b_case3_u1_clean_xor_pass.png) |

| 钢网与阻焊检查（识别自定义锡膏误画到装配层 `L9` 导致的 0% 锡膏焊盘） | 单网链路追踪（高亮 `VBUS` 与 `SPI_CLK`，压暗其余背景铜皮） |
|---|---|
| ![钢网与阻焊检查](images/view1_case1_u2_wrong_layer_smt_stencil.png) | ![单网链路追踪](images/view2_case2_net_highlight_vbus_spiclk.png) |

复现配方：

```bash
# 源码 vs 真光绘并排对比（view8c）
eprj3-lens view examples/case1_ghost_writeback_and_wrong_layer \
  -o src_vs_gerber.png --focus U1 --margin 1.5 --scale 150 \
  --layers "GTL:0.65,GTS:0.45,GTP:0.9,GTO:0.8" \
  --compare examples/case1_ghost_writeback_and_wrong_layer/fab/Gerber_case1_ghost_writeback_and_wrong_layer.zip \
  --compare-mode side_by_side --grid 0.5

# 改版前后单层洋葱皮差分（view8d；注意使用 --compare-layer）
eprj3-lens view examples/case4_physics_ir_thermal_return_path/before \
  -o revision_onion_diff.png \
  --compare examples/case4_physics_ir_thermal_return_path/redesigned \
  --compare-mode onion_diff --compare-layer GTL --grid 2.0

# 源码 vs 真光绘单层像素 XOR 差异（view5 / view5b）
eprj3-lens view examples/case1_ghost_writeback_and_wrong_layer \
  -o paste_xor.png --focus U1 \
  --diff-gerber examples/case1_ghost_writeback_and_wrong_layer/fab/Gerber_case1_ghost_writeback_and_wrong_layer.zip \
  --diff-layer GTP
```

---

## 3. 地平面连通域与 FPC 补强警戒带

| 底层 `GND` 连通域荧光分色（自动揪出 3 个断裂孤岛与 `0.20 mm` 假连通细颈） | FPC 补强边缘 `0.8 mm` 警戒带（直观标出骑跨硬边弯折区的器件与焊盘） |
|---|---|
| ![底层地平面连通域分色](images/view3_case2_gnd_3islands_fluorescent.png) | ![柔性板补强边缘警戒带](images/view4a_case2_fpc_stiffener_danger.png) |

复现配方：

```bash
# 底层 GND 连通域分色（view3）
eprj3-lens view examples/case2_high_density_visual_inspection \
  -o gnd_islands.png --color-by-island GND --island-layer 2

# FPC 补强边缘警戒带（view4a）
eprj3-lens view examples/case2_high_density_visual_inspection \
  -o fpc_stiffener.png --preset fpc_stiffener --halo "stiffener:0.80:#ffab00"
```

---

## 4. 只读 2D 物理场热像、跨分割回流与 3D 去耦回路（`v1.6+`）

| 电源轨 2D 压降与温升：改版前（窄颈 + 单过孔，`75.0 mV / ΔT 82.4°C [BLOCKER]`） | 电源轨 2D 压降与温升：改版后（宽母线 + 3 联过孔，`21.5 mV / ΔT 4.0°C [OK]`） |
|---|---|
| ![电源轨改版前热像图](images/view7a_case4_ir_drop_before.png) | ![电源轨改版后热像图](images/view7c_case4_ir_drop_redesigned.png) |

| 高速信号跨分割回流（青色信号线跨 `4.16 mm` 地槽，琥珀色虚线为实际绕行路径 `1.13x`） | 3D 去耦回路可视化叠加（`v1.6` 新增 `-o`：红/橙供电路径 + 黄色虚线地回流，`U1↔C2 65.0 mm / 48.8 nH`） |
|---|---|
| ![高速信号跨分割回流视图](images/view7b_case4_return_path_split.png) | ![3D 去耦回路路径叠加图](images/view9_decoupling_loop_overlay.png) |

复现配方：

```bash
# 2D 直流压降与 IPC-2152 温升热像图（view7a / view7c）
eprj3-lens physics ir-drop examples/case4_physics_ir_thermal_return_path/before \
  --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir_before.png
eprj3-lens physics ir-drop examples/case4_physics_ir_thermal_return_path/redesigned \
  --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir_redesigned.png

# 高速信号跨分割 8 邻域 Dijkstra 测地回流路径（view7b）
eprj3-lens physics return-path examples/case4_physics_ir_thermal_return_path/before \
  --signal CLK_100M --ref GND -o return_path.png

# 3D IC–去耦电容供电与地回流路径叠加图（view9）
eprj3-lens physics decoupling examples/case4_physics_ir_thermal_return_path/before \
  -o decoupling_loops.png
```

---

## 5. 零外部依赖离线 HTML5 交互工作台

仓库自带两个预生成的单文件 HTML5 工作台，直接在浏览器打开即可自由开关 19 个图层、调节透明度、水平镜像翻转、拖拽卷帘对比与叠加 2D 热像/回流路径：

- 制造与视觉检查工作台：[`docs/case2_workbench.html`](case2_workbench.html)
- 2D 物理分析与改版对比工作台：[`docs/case4_physics_workbench.html`](case4_physics_workbench.html)

```bash
eprj3-lens workbench examples/case4_physics_ir_thermal_return_path/before \
  --compare examples/case4_physics_ir_thermal_return_path/redesigned \
  --ir-net VBUS --current 2.0 --copper 1oz \
  --return-signal CLK_100M --ref-net GND \
  -o case4_physics_workbench.html
```
