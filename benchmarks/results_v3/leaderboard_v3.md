# `eprj3-lens-bench-v3-extreme v3.0-extreme` Leaderboard

| Vendor | Model | Group | Exact-Board | Defect F1 | Recall | Precision | Pure-Vision Recall | Clean FPR (N=4) | Verdict Acc | Grounding |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| google | `gemini-4-neon` | `G2` | 92.9% | 98.2% | 96.5% | 100.0% | 93.3% | 0.0% | 100.0% | 100.0% |
| openai | `gpt-6.2-astra` | `G2` | 57.1% | 88.5% | 79.3% | 100.0% | 66.7% | 0.0% | 100.0% | 100.0% |
| google | `gemini-4-neon` | `G1` | 50.0% | 69.4% | 58.6% | 85.0% | 26.7% | 25.0% | 92.9% | 100.0% |
| openai | `gpt-6.2-astra` | `G1` | 35.7% | 50.0% | 37.9% | 73.3% | 0.0% | 25.0% | 85.7% | 100.0% |

## Single-Variable Pure-Vision Net Gain (`G2 - G1`)

| Vendor | Model | G1 Exact | G2 Exact | Δ Exact | G1 F1 | G2 F1 | Δ F1 | Δ Pure-Vision Recall |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| google | `gemini-4-neon` | 50.0% | 92.9% | **+42.9 pp** | 69.4% | 98.2% | **+28.9 pp** | **+66.7 pp** |
| openai | `gpt-6.2-astra` | 35.7% | 57.1% | **+21.4 pp** | 50.0% | 88.5% | **+38.5 pp** | **+66.7 pp** |
