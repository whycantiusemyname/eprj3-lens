# `eprj3-lens-bench v1.0` Leaderboard

| Vendor | Model | Group | Runner | Defect F1 | Recall | Precision | Clean FPR (T3-N) | T3-V Pure | T3-V All | Numeric (±2%) | Verdict Acc | Grounding |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| anthropic | `claude-opus-5-5` | `G1` | agent_host | 100.0% | 100.0% | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| anthropic | `claude-opus-5-5` | `G2` | agent_host | 100.0% | 100.0% | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| google | `gemini-4-neon` | `G1` | agent_host | 100.0% | 100.0% | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| google | `gemini-4-neon` | `G2` | agent_host | 100.0% | 100.0% | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| openai | `gpt-6.2-sol` | `G1` | agent_host | 100.0% | 100.0% | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 95.8% |
| openai | `gpt-6.2-sol` | `G2` | agent_host | 100.0% | 100.0% | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 91.7% |
| google | `gemini-4-neon` | `G0` | agent_host | 74.1% | 62.5% | 90.9% | 0.0% | 33.3% | 42.9% | 6.2% | 79.2% | 100.0% |
| openai | `gpt-6.2-sol` | `G0` | agent_host | 71.4% | 62.5% | 83.3% | 20.0% | 33.3% | 42.9% | 12.5% | 75.0% | 100.0% |
| anthropic | `claude-opus-5-5` | `G0` | agent_host | 61.5% | 50.0% | 80.0% | 0.0% | 66.7% | 57.1% | 6.2% | 79.2% | 100.0% |

## Vision Net Gain (`G2 - G1`)

| Vendor | Model | G1 F1 | G2 F1 | Δ F1 | G1 T3-V | G2 T3-V | Δ T3-V |
|---|---|---:|---:|---:|---:|---:|---:|
| anthropic | `claude-opus-5-5` | 100.0% | 100.0% | **+0.0 pp** | 100.0% | 100.0% | **+0.0 pp** |
| google | `gemini-4-neon` | 100.0% | 100.0% | **+0.0 pp** | 100.0% | 100.0% | **+0.0 pp** |
| openai | `gpt-6.2-sol` | 100.0% | 100.0% | **+0.0 pp** | 100.0% | 100.0% | **+0.0 pp** |
