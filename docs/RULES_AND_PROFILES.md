# 规则引擎、18 条内置规则与 YAML Profile 参考

> 返回主文档：[README.md](../README.md) · CLI 与 MCP 参考：[CLI_AND_MCP.md](CLI_AND_MCP.md) · 视觉图集：[VISUAL_GALLERY.md](VISUAL_GALLERY.md)

`eprj3-lens check`（兼容别名 `verify`）采用类 **ESLint / pytest** 的声明式规则引擎，全部规则 **100% 纯只读确定性计算**，零 AI 臆测，且每一条规则均自带可查询的几何测量定义（`measurement_basis`）。

---

## 1. 模块化引擎架构（`src/eprj3_lens/rules/`）

规则引擎将框架内核、通用事实规则与工艺能力 Profile 解耦为清晰的模块结构：

```text
src/eprj3_lens/rules/
├── core.py                 # @rule 注册表、CheckContext（board/spatial/fab/physics + fab_geom 缓存）、Profile 解析与紧凑摘要
├── _helpers.py             # 跨规则共享几何辅助（旋转焊盘多边形、有效阻焊开窗、异网判断等）
├── builtin_file.py         # 4 条文件与源码结构规则（格式校验、幽灵回灌、错层锡膏、RULE.SOLDER 零扩窗继承）
├── builtin_geometry.py     # 4 条纯几何拓扑规则（过孔咬盘/阻焊净空、3D 缝合 GND 孤岛与细颈、丝印压盘、位号归属）
├── builtin_gerber.py       # 6 条真光绘与生产包规则（GTP/GBP 锡膏、GTS/GBS 阻焊+跨层阻焊桥/露铜/过孔盖油、GTO/GBO 丝印、重复钻孔、BOM/CPL 对账）
├── builtin_profiles.py     # 4 条按板型/工艺按需启用的 Profile 规则（FPC 补强器件/过孔净空、最小线宽、最小过孔规格）
├── builtin_universal.py    # 向后兼容导入入口（聚合加载全部通用内置规则）
└── profiles/
    ├── universal.yaml      # 默认：14 条通用零误报事实规则（绝不混入 FPC 或特定板厂下限）
    ├── jlc-2l-std.yaml     # 继承 universal + 嘉立创 2 层常规刚性板工艺能力与阻焊桥下限
    ├── jlc-4l-std.yaml     # 继承 universal + 嘉立创 4 层高密刚性板工艺能力与阻焊桥下限
    └── jlc-fpc.yaml        # 继承 universal + 嘉立创 FPC 柔性板工艺能力与 L14/L58/L59 补强净空
```

---

## 2. 全部 18 条内置规则清单

> 通过 `eprj3-lens check --list-rules` 可随时以 JSON 导出完整元数据；通过 `eprj3-lens check --explain <rule_id>` 可查看单条规则的完整默认参数、各 Profile 覆盖值与精确几何测量定义。

### 2.1 文件与源码结构规则（`builtin_file.py`，4 条，默认纳入 `universal`）

| Rule ID | 默认级别 | 默认参数 | 检查内容与几何依据 |
|---|---|---|---|
| `file.format_validate` | `ERROR` | 无 | 调用外部 `lceda-pro format validate` 对 `.epcb2` 与同级 `.esch2` 做官方语法/Schema 校验；加 `--no-format-validate` 跳过并显式记为 `SKIPPED` |
| `file.ghost_writeback` | `ERROR` | 无 | 精确比对 `.epcb2` 与 `.esch2` 中同 UUID 嵌入式 `FOOTPRINT` 的 `L3/L4` 丝印、`L7/L8` 锡膏与焊盘扩窗，防止桌面端重新保存时触发“幽灵回灌” |
| `file.wrong_layer_paste` | `ERROR` | 无 | 检出画在装配层 `L9/L10`（`GTA/GBA`）且覆盖到已禁用自动锡膏（`L7/L8` 为 0%）SMD 焊盘上的自定义 `FILL`，防止钢网彻底漏窗 |
| `file.rule_solder_mask_inheritance` | `ERROR` | `min_expansion_mm=0.0` | 解析 `.epcb2` 内 `RULE.SOLDER`（`padTopExpan`/`padBotExpan`），检出未单独覆写扩窗而继承 `<= 0 mm` 零扩窗的焊盘 |

### 2.2 纯几何与拓扑规则（`builtin_geometry.py`，4 条，默认纳入 `universal`）

| Rule ID | 默认级别 | 默认参数 | 检查内容与几何依据 |
|---|---|---|---|
| `geometry.via_pad_clearance` | `ERROR` | `min_ring_to_pad_mm=0.05`, `min_ring_to_mask_mm=0.0` | 计算每个过孔钻孔与外铜环到所有非 EPAD SMD 焊盘边缘及**有效阻焊开窗边缘**的精确 2D 欧氏净距，检出盘中孔（`VIA_IN_NON_EPAD_PAD`）、孔咬盘（`VIA_BITING_PAD`）与过孔侵入焊盘阻焊开窗（`v1.6.1`） |
| `geometry.gnd_islands` | `ERROR` | `net="GND"`, `neck_threshold_mm=0.3`, `min_island_area_mm2=0.3` | 按层聚合参考地铜皮并做 `0.005 mm` 形态学并集；**`v1.6` 新增 3D 过孔/PTH 跨层缝合连通识别**（区分合法缝合辅助覆铜 `INFO` 与死铜/割裂主地平面 `ERROR/WARNING`）、`island_blockers` 切割阻断源定位，以及向内腐蚀迭代区分载流细颈与末端铜刺 |
| `geometry.silk_on_pad` | `WARNING` | `min_clearance_mm=0.05` | 检测源码 `L3/L4` 丝印线段（`POLY`）、可见文字（`STRING/ATTR` CCW 包围盒）与封装内 `FILL/CIRCLE` 是否压入有效焊盘阻焊开窗（外扩 `min_clearance_mm`） |
| `geometry.silk_designator_ownership` | `WARNING` | `min_self_distance_mm=1.8`, `neighbor_margin_mm=0.35` | 检测远离自身元件且明显更靠近同面相邻器件的可见位号（`Designator`），防止贴装与返修时发生位号归属歧义 |

### 2.3 真光绘与生产包对账规则（`builtin_gerber.py`，6 条，默认纳入 `universal`）

| Rule ID | 默认级别 | 默认参数 | 检查内容与几何依据 |
|---|---|---|---|
| `gerber.paste_coverage` | `ERROR` | `epad_max_paste_pct=78.0`, `mismatch_tol_pct=18.0`, `small_pad_area_mm2=0.15` | 对真光绘 `GTP/GBP`（处理暗/亮极性）与 `.epcb2` SMD 焊盘逐一求交，核验钢网覆盖率、EPAD 锡膏过量及源码与真光绘偏差 |
| `gerber.solder_mask_top` | `ERROR` | `min_expansion_mm=0.015`, `min_mask_dam_mm=0.0`, `min_trace_to_mask_mm=0.0` | 核验顶面 `GTS` 开窗覆盖率（`>= 96%`）与扩窗外环（`>= 80%`）；**`v1.6.1` 新增跨层检查**：跨器件及 EPAD-to-pin 异网阻焊桥宽度/合并检查、同层异网走线露铜或净距不足、以及确定性过孔盖油率统计与非 EPAD 盖油孔意外开窗告警 |
| `gerber.solder_mask_bottom` | `ERROR` | `min_expansion_mm=0.015`, `min_mask_dam_mm=0.0`, `min_trace_to_mask_mm=0.0` | 与 `gerber.solder_mask_top` 完全对称的底面 `GBS` 核验（含空 `GBS` 0% 开窗拦截、跨层阻焊桥/异网走线露铜检查与底面过孔盖油统计） |
| `gerber.silk_gto_defects` | `WARNING` | `pad_clearance_mm=0.02`, `outline_margin_mm=0.05` | 对真光绘顶面 `GTO` 与底面 `GBO`（`v1.6` 双面对称，按 `gerber_role: GTO \| GBO` 标记）矢量丝印求交 `GTS/GBS` 焊盘开窗并核查是否冲出 `GKO` 板框 |
| `gerber.duplicate_drill` | `ERROR` | `overlap_threshold=0.5`, `tol_mm=0.05` | 对生产包内全部 PTH Excellon 钻孔文件做两两坐标匹配，检出重复导出的叠孔文件 |
| `fab.bom_cpl_consistency` | `ERROR` | `max_cpl_drift_mm=0.35` | 跨 PCB（自动排除 `DNP` / `Add into BOM=no`）、BOM 与 CPL 对账位号集合，并检出 CPL 坐标相对 PCB 原点漂移 |

### 2.4 工艺能力与板型 Profile 规则（`builtin_profiles.py`，4 条，按 Profile 启用）

| Rule ID | 默认级别 | 默认参数 | 启用 Profile | 检查内容与几何依据 |
|---|---|---|---|---|
| `mfg.min_track_width` | `ERROR` | `min_width_mm=0.127` | `jlc-2l-std` / `jlc-4l-std` / `jlc-fpc` | 检查全部铜皮层走线宽度是否低于目标板厂工艺下限 |
| `mfg.min_via_spec` | `ERROR` | `min_hole_mm=0.20`, `min_od_mm=0.45` | `jlc-2l-std` / `jlc-4l-std` / `jlc-fpc` | 检查每个过孔钻孔直径与外铜环直径是否低于目标工艺下限 |
| `fpc.stiffener_component_clearance` | `ERROR` | `min_clearance_mm=0.8`, `outer_conformal_tol_mm=0.35`, `include_outer_conformal=false` | `jlc-fpc` | 计算元件焊盘并集到 `L14 GME / L58 / L59` 补强边的精确净距，自动区分内部刚柔折弯过渡边与外板框共形边 |
| `fpc.stiffener_via_clearance` | `ERROR` | `min_clearance_mm=0.8`, `outer_conformal_tol_mm=0.35`, `include_outer_conformal=false` | `jlc-fpc` | 检查过孔外铜环是否压在或侵入 FPC 补强硬边过渡区 `min_clearance_mm` 内 |

---

## 3. 四套内置 YAML Profile 参数对照表

> 数值严格取自 `src/eprj3_lens/rules/profiles/*.yaml` 当前源码定义。

| Profile | 启用规则数 | 最小线宽 (`mfg.min_track_width`) | 最小过孔 孔径 / 外径 (`mfg.min_via_spec`) | 过孔铜环到阻焊开窗 (`geometry.via_pad_clearance`) | 异网阻焊桥下限 (`min_mask_dam_mm`) | 异网走线到开窗净距 (`min_trace_to_mask_mm`) | FPC 补强边净空 (`fpc.stiffener_*`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`universal`**（默认） | 14 | — | — | `0.00 mm`（仅阻焊侵入） | `0.00 mm`（仅阻焊桥合并） | `0.00 mm`（仅露铜侵入） | 未启用 |
| **`jlc-2l-std`** | 16 | `0.127 mm` | `0.30 / 0.55 mm` | `0.08 mm` | `0.10 mm` | `0.08 mm` | 未启用 |
| **`jlc-4l-std`** | 16 | `0.09 mm` | `0.20 / 0.40 mm` | `0.08 mm` | `0.10 mm` | `0.08 mm` | 未启用 |
| **`jlc-fpc`** | 18 | `0.10 mm` | `0.15 / 0.35 mm` | `0.15 mm` | `0.30 mm` | `0.18 mm` | `0.80 mm` |

---

## 4. 常用调参、解释与上下文瘦身配方

```bash
# 1. 查看单条规则的完整默认参数、各 Profile 覆盖值与几何测量依据
eprj3-lens check --explain gerber.solder_mask_top
eprj3-lens check --explain geometry.gnd_islands

# 2. 按工艺微调阈值（例如黑白油墨阻焊桥、或收紧 FPC 补强过孔退让）
eprj3-lens check <project> --profile jlc-4l-std \
  --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv \
  --param gerber.solder_mask_top.min_mask_dam_mm=0.12 \
  --ignore geometry.silk_on_pad \
  --out-dir out/check

# 3. 快速秒级复核（跳过 ~30s 外部 lceda-pro format validate，显式记录 status=SKIPPED）
eprj3-lens check <project> --profile universal --no-format-validate \
  --gerber fab/Gerber.zip --out-dir out/check --json-out out/check_summary.json

# 4. 需要全量未裁剪 JSON 时显式指定 --full-json（默认 stdout 输出 < 8 KB 紧凑汇总，完整报告写入 <out_dir>/check_report.json）
eprj3-lens check <project> --profile universal --no-format-validate --full-json
```

---

## 5. 用 15 行 Python 编写项目专属 `@rule` 插件

任意 `.py` 文件只要使用 `@rule(...)` 装饰器即可通过 `--rules <file.py>` 加载运行。每条规则接收只读的 `CheckContext`，内置 4 个可复用对象及缓存辅助：
- `ctx.board`：统一毫米坐标系的 `BoardModel`（含 `.esch2` 语义字段与 `RULE` 设计规则）
- `ctx.spatial`：Shapely 空间索引与按需切片接口
- `ctx.fab` 与 `ctx.fab_geom("GTS")`：真实 RS-274X Gerber/Excellon/BOM/CPL 及带缓存的暗/亮极性 Shapely 多边形
- `ctx.physics`：只读 2D 压降/温升、跨分割回流与去耦回路求解入口

完整可运行示例见 [`examples/custom_rules_demo.py`](../examples/custom_rules_demo.py)：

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
            suggested_view={"overlay": "return_path", "overlay_net": sig, "ref_net": rp.reference_net},
        )]
    return []
```

加载并覆写参数运行：

```bash
eprj3-lens check examples/case4_physics_ir_thermal_return_path/before \
  --rules examples/custom_rules_demo.py \
  --param custom.clock_continuous_ref.max_detour=1.05
```
