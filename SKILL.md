---
name: eprj3-lens
description: Read-only, zero-guessing engineering review playbook for multimodal AI agents inspecting JLCPCB EasyEDA Pro (.eprj3/.epcb2/.esch2) boards, real RS-274X Gerber/Excellon packs, and 2D quasi-static physics via composable visual views, YAML rule profiles, and custom Python rule plugins.
---

# eprj3-lens — 纯只读、零猜测的硬件工程审板技能

> 完整规范化技能副本位于 [`skills/eprj3-lens/SKILL.md`](skills/eprj3-lens/SKILL.md)（两者保持同步）。

`eprj3-lens` 坚持 **100% 纯只读、零隐式猜测、少原语强组合、彻底解耦**：绝不静默篡改 `.epcb2`/`.esch2`，只提供确定性的几何/光绘/文件/物理事实与自由组合的视觉显微镜。

## 5 步标准审板工作流

1. **秒级语义概览与按需空间切片**（不塞爆上下文）：
   - `eprj3-lens summary <project>`（含解析出的 `.epcb2` `RULE` 设计规则）
   - `eprj3-lens slice <project> --focus U1 --margin 2.0`
   - MCP: `inspect_board_summary` / `slice_region`
2. **按板型选择 Profile 运行确定性规则检查**（ESLint + pytest 风格）：
   - 通用板默认 `--profile universal`（13 条通用规则，绝不混入 FPC 补强规则）；按需选用 `jlc-2l-std` / `jlc-4l-std` / `jlc-fpc`（17 条内置规则）。
   - `eprj3-lens check <project> --profile universal --gerber fab/Gerber.zip --bom fab/BOM.csv --cpl fab/CPL.csv --out-dir out/check`
   - 支持 `--select` / `--ignore` / `--param rule.key=val` / `--rules ./my_checks.py`（见 [`examples/custom_rules_demo.py`](examples/custom_rules_demo.py)）。
   - MCP: `run_checks`
3. **规则全绿后自由组合显微镜亲眼看图复核**：
   - 自由叠层透明度：`--layers "GTL:0.9,GBL:0.25,GTS:0.55,GTP:0.75,GTO:0.95,DRL:1.0"`
   - 底面水平镜像翻转：`--preset bottom_check --flip`（左上角自动标示 `BOTTOM VIEW (MIRRORED)`）
   - 标尺网格 / 鹰眼小图 / 净空光环 / 纯事实标注：`--grid 0.5 --minimap --halo "pad:+0.15:#00d9ff" --annotate "pin1,pin_num,cpl_arrow,gto_strokes"`
   - 三源统一审查与双源对比：`--source gerber`、`--compare <other_or_gerber> --compare-mode side_by_side|onion_diff`
   - 交互式单文件 HTML5 工作台：`eprj3-lens workbench <project> --gerber ... --compare ... -o workbench.html`
   - MCP: `render_view` / `generate_workbench`
4. **只读 2D 物理场 What-If 量化评估**：
   - `eprj3-lens physics ir-drop <project> --net VBUS --current 2.0 --copper 1oz --substrate FR4 -o ir.png`
   - `eprj3-lens physics sweep-copper <project> --net VBUS --current 2.0 --coppers 1/3oz,1/2oz,1oz,2oz`
   - `eprj3-lens physics return-path <project> --signal CLK_100M --ref GND -o ret.png`
   - `eprj3-lens physics decoupling <project>`
   - MCP: `analyze_physics`
5. **显式修改后双端同步与门禁复核**：
   - 修改封装需同步 `.epcb2` 与 `.esch2` 同 UUID `FOOTPRINT`，再运行 `lceda-pro format validate --file <path>` 与 `eprj3-lens check` + `view --compare` 确认全部缺陷清零。
