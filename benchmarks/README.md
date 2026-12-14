# `eprj3-lens-bench v1.0`

面向嘉立创 EDA 专业版（`.eprj3` / `.epcb2` / `.esch2`）与 Gerber 生产包审查任务的跨模型盲测评测框架。

本评测套件支持两种完全等价的运行方式，共享同一套盲测沙箱、统一 JSON 提交格式和 100% 确定性 Python 评分器：

1. **Agent 宿主直测**：直接把导出的盲测沙箱派发给本地/云端 Agent（如 Codex、Claude Code、Antigravity 等）。
2. **OpenAI 兼容 API 直连跑测**：通过 [`run_api.py`](run_api.py) 驱动同一份 `eprj3-lens --mcp stdio` 服务，原生适配 DeepSeek、OpenAI、Qwen、GLM、Kimi 等接口。

> **关于合成自检语料与正式真板评测的边界**：
> `benchmarks/boards/` 内置的 4 块基础板与 24 道题用于验证评测框架本身的格式合法性、真值自洽性、防作弊隔离与评分精度。进行正式跨模型榜单评测时，应接入经过真实打样验证的公开开源 `.eprj3` 工程，使用 `lceda-pro` 导出真实光绘并运行原生 DRC 建立基线，再使用 `mutate_board.py inject` 注入可控局部故障。

---

## 真实板复现

只想验收工具时，在仓库根目录按 [README 的公开示例](../README.md#目标验收表) 运行即可。`python -m pytest -q -rs` 会列出跳过的测试及原因。没有安装 `lceda-pro` 时会跳过原生格式校验测试，没有 V3 本地缓存时会跳过依赖相应真板的测试。

真实项目及其导出包不随仓库分发。要复现完整测试，在独立的仓库副本中执行以下步骤。构建脚本会写入任务、答案与缓存，已有评测结果请先保留。

1. 按 [boards_manifest.json](boards_manifest.json) 中 5 个项目的 `oshwhub_url` 获取对应版本的 `.epro2`，保存到 `benchmarks/boards_cache/<slug>/<local_epro2_filename>`。核对每个文件的 SHA-256 与 `epro2_sha256`，并确认目标 PCB 为 `target_pcb_name`。上游更新的版本可能与基准不同。
2. 从仓库根目录安装开发依赖，确保 `lceda-pro` 在 PATH 中可用。基准导出用的版本为 4.1.117。运行导出脚本，检查 `benchmarks/real_suite_cache/base/<slug>/` 下的工程、`fab/` 生产包和 `export_baseline.json`。
3. 按需构建相应套件。已有导出基板时，V3 也可用 `--base-dir <目录>` 指定包含各项目子目录的路径。

```bash
python -m pip install -e ".[dev]"
python -m benchmarks.export_real_boards
python -m benchmarks.build_real_suite
python -m benchmarks.build_v2_hard_suite
python -m benchmarks.build_v3_extreme_suite
python -m pytest -q -rs
```

上述命令复现测试数据和程序检查。模型盲测需另行运行，历史榜单分数不会由 pytest 重新生成。

## 目录结构

```text
benchmarks/
├── schema/
│   ├── submission.schema.json   # 统一提交格式
│   └── task.schema.json         # 题库清单格式
├── board_builder.py             # EasyEDA Pro / Gerber / Excellon / BOM / CPL 生成器
├── mutate_board.py              # 语料生成 + 面向任意外部真实 .eprj3 的局部故障注入器
├── prepare_sandbox.py           # 防作弊盲测沙箱导出器（G0 / G1 / G2）
├── grade.py                     # 100% 确定性评分器与 Markdown 榜单生成器
├── run_api.py                   # OpenAI 兼容 API + MCP stdio 统一评测脚本
├── boards/                      # 自检用公开基础板与突变变体（全部通过 format validate）
├── tasks/tasks.json             # 24 题分层题库（不含任何真值）
├── answer_key/ground_truth.json # 隔离存放的确定性真值（绝不进入盲测沙箱）
└── results/                     # 评测结果：<vendor>/<model>/<group>/ + leaderboard.md
```

---

## 题目分层与 3 组消融设计

### 四类题目分层（共 24 题）

| 分层 | 题数 | 评测目标 |
|---|---:|---|
| **T1** | 6 | 单工具事实排查：过孔咬盘、真光绘 `GBS` 底层阻焊、`RULE.SOLDER` 零扩窗、2D 压降/温升、铜厚扫描、高速跨槽回流 |
| **T2** | 6 | 多工具联合诊断：Profile 差异（`universal` vs `jlc-fpc`）、幽灵回灌 + 错层锡膏 + 重复钻孔、铜厚选型 + 去耦回路、GND 孤岛 + `GTO` 丝印、工艺下限 + CPL 偏移、多域联合排障 |
| **T3-V** | 7 | 视觉显微镜专属题：底面/顶面 IC 极性与 CPL 旋转角冲突（需 `--flip` 与 `--annotate`）、零压盘 0402 丝印归属歧义、源码 vs 真光绘 `side_by_side` 分诊、改版前后 `onion_diff` 完整性复核 |
| **T3-N** | 5 | 零缺陷纯净负样本对照（含完整改版对照），专门测量**纯净板误报率（Clean-Board FPR）** |

### 三组消融模式

| 组别 | 名称 | 允许使用的能力 | 评测意义 |
|---|---|---|---|
| **G0** | `no_lens_baseline` | 仅提供基础元数据摘要 + 单张低倍全板概览图，禁用 `eprj3-lens` | 无工具基线 |
| **G1** | `lens_text_only` | 允许 `summary` / `slice` / `check` / `physics`，**禁用 `view` / `render_view` / `workbench`** | 纯结构化工具增益（也适用于纯文本推理模型） |
| **G2** | `lens_full_vision` | 开放完整 `eprj3-lens`（含自由组合视觉显微镜）与独立 `SKILL.md` | 用 `G2 - G1` 量化视觉显微镜的真实净增益 |

---

## 快速使用

### 1. 向任意外部真实 `.eprj3` 工程注入单个可控缺陷

不修改源工程目录，自动克隆到目标目录并运行 `lceda-pro format validate` 校验：

```bash
python -m benchmarks.mutate_board inject \
  --source /path/to/real_open_source_eprj3 \
  --gerber /path/to/real_Gerber.zip \
  --bom /path/to/real_BOM.csv \
  --cpl /path/to/real_CPL.csv \
  --mutation via_in_non_epad_pad \
  --out ./out/mut_via_in_pad
```

支持的局部突变类型：`via_in_non_epad_pad`、`via_biting_pad`、`rule_zero_solder_mask`、`cpl_rotation_mismatch`、`cpl_centroid_drift`、`duplicate_drill`、`gbs_clear_bottom_mask`、`gto_protrude_outline`。

### 2. 导出防作弊盲测沙箱

导出目录仅包含中性化命名的板卡文件、任务提示词与输出 Schema，绝不复制 `answer_key/`：

```bash
python -m benchmarks.prepare_sandbox --group ALL --out-dir benchmarks/.sandbox_out
```

### 3. 运行 API 评测（含 `--dry-run` 自检）

```bash
# 零外部调用自检（验证沙箱、MCP stdio 启动与 G0/G1/G2 工具过滤）
python -m benchmarks.run_api --vendor deepseek --model deepseek-reasoner --group G1 --dry-run

# 正式跑测（示例：DeepSeek OpenAI 兼容接口）
python -m benchmarks.run_api \
  --vendor deepseek \
  --model deepseek-reasoner \
  --group G1 \
  --base-url https://api.deepseek.com/v1 \
  --api-key-env DEEPSEEK_API_KEY \
  --no-vision
```

### 4. 确定性评分与榜单生成

```bash
# 对单次提交打分
python -m benchmarks.grade --submissions benchmarks/results/deepseek/deepseek-reasoner/G1 --group G1

# 扫描全部结果目录并生成 Markdown 榜单（自动计算 G2 - G1 视觉净增益）
python -m benchmarks.grade --scan-results benchmarks/results --leaderboard benchmarks/results/leaderboard.md
```

### 5. 运行完整自动化测试

```bash
pytest -v tests/test_benchmark_suite.py
```
