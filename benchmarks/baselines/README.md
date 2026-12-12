# Model scorecards (Phase 0, Apple M5 Max 128 GB, Ollama 0.40, n=5 structured-output probes each)

| Model | Thinking | Validity | p50 latency | tokens/s | Notes |
|---|---|---|---|---|---|
| qwen3-coder:30b (MoE 30B-A3B) | n/a | 100% | 2.2 s | 36.7 | fast; strong candidate for `code` and `classifier` |
| qwen3:8b | off | 100% | 3.6 s | 26.1 | candidate for `classifier` |
| qwen3:8b | on | 100% | 14.5 s | 24.3 | thinking cost dominates |
| qwen3:32b (dense) | off | 100% | 10.4 s | 7.7 | slow on this host |
| qwen3:32b (dense) | on | 100% | 48.3 s | 7.9 | too slow for routine `reasoning`; Deep profile only |

Interpretation: all candidates produce schema-valid output. Throughput, not validity, drives routing. The dense
32B model's 8 tok/s makes it unsuitable as the default `reasoning`/`auditor` model on this host; the next step is a
quality-vs-latency comparison of `qwen3-coder:30b` (no thinking) against `qwen3:32b` on the Phase 2 benchmark
scenarios before the routing table is pinned. These numbers are n=5 smoke measurements, not the 50-prompt Phase 0
acceptance run.
