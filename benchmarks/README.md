# `eprj3-lens-bench v1.0`

面向嘉立创 EDA 专业版（`.eprj3` / `.epcb2` / `.esch2`）与 Gerber 生产包审查任务的跨模型盲测评测框架。

## 模型验收与离线复核

在仓库根目录按 [安装步骤](../README.md#快速上手) 安装，运行下面的测试即可核对历史记录。无需模型密钥、嘉立创 CLI 或本地真实板缓存。测试会按原评分字段复核第一代 17 组、408 份答卷，并执行表下的四条复核命令。

```bash
python -m pytest -q tests/test_published_benchmarks.py
```

第一代保留全部 408 份原始文件，其中 6 份 Luna 答卷缺少题号，按原规则计为未提交。下表各取一份答卷，模型标识沿用实测时的 Agent 宿主记录。G2 允许使用显微图。第一代与第二代的题目、工具版本和评分协议不同，四行不能合并为同一版本、同一组样例的四厂商对比。完整的同组对照见 [第一代](REPORT.md)、[第二代](REPORT_V2.md) 和 [第三代](REPORT_V3.md)。

| 厂商和模型 | 题目与原始答卷 | 预期结果 | 整组复核结果 |
|---|---|---|---|
| Anthropic · `claude-opus-5-5` | v1 [CASE-01](results/anthropic/claude-opus-5-5/G2/CASE-01.json) | 65 个器件，其中底面 6 个。U1 有 61 个焊盘，旋转 90° | 24 份，缺陷 F1 为 1.0 |
| Google · `gemini-4-neon` | v1 [CASE-01](results/google/gemini-4-neon/G2/CASE-01.json) | 同上 | 24 份，缺陷 F1 为 1.0 |
| OpenAI · `gpt-6.2-sol` | v1 [CASE-01](results/openai/gpt-6.2-sol/G2/CASE-01.json) | 同上 | 24 份，缺陷 F1 为 1.0 |
| DeepSeek · `deepseek-v4.1-flash` | v2 [HCASE-02](results_v2/deepseek/deepseek-v4.1-flash/G2/HCASE-02.json) | U3 的 1 脚丝印反向，C12 的位号归属有歧义 | 8 份，缺陷 F1 为 0.9231 |

以下命令逐组读取已提交的答案和对应版本的标准答案。检查输出中的 `overall.submitted_count` 和 `overall.defect_f1`，单题详情在 `per_task`。离线复核不调用模型。

```bash
python -m benchmarks.grade --submissions benchmarks/results/anthropic/claude-opus-5-5/G2 --group G2 --ground-truth benchmarks/answer_key/real_ground_truth.json --blind-map benchmarks/results/blind_maps/v1.json
python -m benchmarks.grade --submissions benchmarks/results/google/gemini-4-neon/G2 --group G2 --ground-truth benchmarks/answer_key/real_ground_truth.json --blind-map benchmarks/results/blind_maps/v1.json
python -m benchmarks.grade --submissions benchmarks/results/openai/gpt-6.2-sol/G2 --group G2 --ground-truth benchmarks/answer_key/real_ground_truth.json --blind-map benchmarks/results/blind_maps/v1.json
python -m benchmarks.grade --submissions benchmarks/results_v2/deepseek/deepseek-v4.1-flash/G2 --group G2 --ground-truth benchmarks/answer_key/v2_hard_ground_truth.json --blind-map benchmarks/results_v2/blind_maps/blind_map_G2.json
```

第一代三组共用[冻结题号表](results/blind_maps/v1.json)，按当时 [24 题的顺序](tasks/real_tasks.json) 还原。历史榜单（`da89074`）的纯视觉列统计整板通过或失败的判断准确率。从 `17d48b7` 起，该列要求所有缺陷都定位正确且没有误报。以 Claude Opus 5.5 的 G0 为例，原始判断正确 2/3，严格全对 1/3。当前 JSON 同时给出 `by_tier["T3-V (Pure)"]` 中的 `verdict_accuracy` 和 `exact_board_match_rate`，可核对两种口径。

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

### 2. 重新运行真实板任务

完成上面的真实板复现后，按需运行下列命令。第一行导出第一代真实板 G2 的 24 道题并在沙箱外保存编号表，第二行准备第二代的独立盲测目录。每次导出会重建对应目录，请把答卷单独保存。

```bash
python -m benchmarks.prepare_sandbox --group G2 --tasks-file benchmarks/tasks/real_tasks.json --out-dir benchmarks/.sandbox_out/real_G2 --blind-map-out benchmarks/.sandbox_out/real_G2_map.json
python -m benchmarks.prepare_v2_sandbox --seed 20261207
```

在对应 Agent 宿主中选择表中模型，每题使用独立会话，只提供该题的目录、`task_prompt.md` 和输出格式，按提示使用该组允许的工具。第一代首题在 `benchmarks/.sandbox_out/real_G2/tasks/CASE-01`。第二代使用命令返回的 G2 目录与题号表。不要给模型提供标准答案或盲测映射。把答卷按盲测题号保存为 JSON，复用上面的评分命令时，将 `--submissions` 和 `--blind-map` 换成本次答卷目录和本次题号表。重跑模型可能得到不同答案。

### 3. 检查 MCP 与 API 运行器

以下命令使用仓库自带的合成题，无需真实板。自检只检查沙箱、MCP 握手与工具过滤，预期 `dry_run=true`、`task_count=24`。输出单独存放，不计入模型成绩。

```bash
python -m benchmarks.run_api --vendor deepseek --model deepseek-reasoner --group G1 --dry-run --out-dir benchmarks/.sandbox_out/dry_run
```

如需调用 OpenAI 兼容接口，先在环境中设置对应的密钥。下例会向服务商发送公开合成题和工具输出，可能产生费用。请以账号实际可用的模型 ID 为准。

```bash
python -m benchmarks.run_api --vendor deepseek --model deepseek-reasoner --group G1 --base-url https://api.deepseek.com/v1 --api-key-env DEEPSEEK_API_KEY --no-vision --out-dir benchmarks/.sandbox_out/new_run
```

### 4. 给新答卷评分

以下命令与上面的合成题 G1 调用配套。请在下一次准备沙箱之前保存相应编号表，尤其是筛选部分题目时。

```bash
python -m benchmarks.grade --submissions benchmarks/.sandbox_out/new_run --group G1 --ground-truth benchmarks/answer_key/ground_truth.json --blind-map benchmarks/.sandbox_out/G1_blind_id_map.json
```

### 5. 运行完整自动化测试

```bash
pytest -v tests/test_benchmark_suite.py
```
