# `eprj3-lens-bench-v3-extreme v3.0-extreme` Leaderboard

| Vendor | Model | Group | Exact-Board | Defect F1 | Recall | Precision | Pure-Vision Recall | Clean FPR (N=4) | Verdict Acc | Grounding |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| google | `gemini-4-neon` | `G2` | 85.7% | 96.4% | 93.1% | 100.0% | 86.7% | 0.0% | 100.0% | 100.0% |
| google | `gemini-4-carbon` | `G2` | 85.7% | 94.9% | 96.5% | 93.3% | 93.3% | 25.0% | 92.9% | 100.0% |
| google | `gemini-4-hydrogen` | `G2` | 78.6% | 91.2% | 89.7% | 92.9% | 93.3% | 0.0% | 100.0% | 100.0% |
| openai | `gpt-6.2-astra` | `G2` | 71.4% | 89.3% | 86.2% | 92.6% | 86.7% | 25.0% | 92.9% | 100.0% |
| openai | `gpt-6.2-sol` | `G2` | 50.0% | 85.2% | 89.7% | 81.2% | 93.3% | 50.0% | 85.7% | 100.0% |
| openai | `gpt-6-astra` | `G2` | 42.9% | 76.6% | 62.1% | 100.0% | 53.3% | 0.0% | 100.0% | 100.0% |
| openai | `gpt-6.1-sol` | `G2` | 42.9% | 61.9% | 44.8% | 100.0% | 26.7% | 0.0% | 92.9% | 100.0% |
| openai | `gpt-6.1-terra` | `G2` | 35.7% | 66.7% | 55.2% | 84.2% | 60.0% | 25.0% | 92.9% | 100.0% |
| google | `gemini-4-neon` | `G1` | 35.7% | 59.1% | 44.8% | 86.7% | 0.0% | 25.0% | 85.7% | 100.0% |
| openai | `gpt-6.2-astra` | `G1` | 35.7% | 50.0% | 37.9% | 73.3% | 0.0% | 25.0% | 85.7% | 100.0% |
| openai | `gpt-6-sol` | `G2` | 14.3% | 53.1% | 44.8% | 65.0% | 26.7% | 50.0% | 85.7% | 100.0% |
| openai | `gpt-6-luna` | `G2` | 14.3% | 27.0% | 17.2% | 62.5% | 0.0% | 50.0% | 57.1% | 85.7% |

## Single-Variable Pure-Vision Net Gain (`G2 - G1`)

| Vendor | Model | G1 Exact | G2 Exact | Δ Exact | G1 F1 | G2 F1 | Δ F1 | Δ Pure-Vision Recall |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| google | `gemini-4-neon` | 35.7% | 85.7% | **+50.0 pp** | 59.1% | 96.4% | **+37.3 pp** | **+86.7 pp** |
| openai | `gpt-6.2-astra` | 35.7% | 71.4% | **+35.7 pp** | 50.0% | 89.3% | **+39.3 pp** | **+86.7 pp** |
