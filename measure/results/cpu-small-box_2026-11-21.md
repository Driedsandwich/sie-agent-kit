SIE measurement: cpu-small-box — 2026-11-21

Endpoint: `http://127.0.0.1:8081`. Started: 2026-11-21T02:40:27.118063+00:00. Finished: 2026-11-21T02:41:18.025735+00:00.

Sequential HTTP requests; latency is client wall time for successful measured calls. Warm-up/loading is separate. Failures score zero (missing gold spans are false negatives); quality is unavailable when no item completes. Failures include items skipped after a failed warm-up.

| Capability | Subset | Model | n | Completed | Metric | Value | p50 ms | p95 ms | Failures |
|---|---|---|---:|---:|---|---:|---:|---:|---:|
| classification | all | `knowledgator/gliclass-multilang-mini` | 24 | 24 | accuracy | 1.000 | 286.81 | 306.88 | 0 |
| classification | english | `knowledgator/gliclass-multilang-mini` | 8 | 8 | accuracy | 1.000 | 284.92 | 291.08 | 0 |
| classification | hindi | `knowledgator/gliclass-multilang-mini` | 8 | 8 | accuracy | 1.000 | 297.00 | 312.82 | 0 |
| classification | code_mixed | `knowledgator/gliclass-multilang-mini` | 8 | 8 | accuracy | 1.000 | 285.06 | 290.83 | 0 |
| extraction | all | `urchade/gliner_small-v2.1` | 24 | 24 | micro_F1 | 0.677 | 189.56 | 259.39 | 0 |
| extraction | english | `urchade/gliner_small-v2.1` | 8 | 8 | micro_F1 | 0.760 | 189.56 | 203.38 | 0 |
| extraction | hindi | `urchade/gliner_small-v2.1` | 8 | 8 | micro_F1 | 0.595 | 235.76 | 275.94 | 0 |
| extraction | code_mixed | `urchade/gliner_small-v2.1` | 8 | 8 | micro_F1 | 0.651 | 170.50 | 181.05 | 0 |
| reranking | all | `cross-encoder/ms-marco-MiniLM-L-6-v2` | 24 | 24 | MRR@10 | 0.776 | 209.04 | 311.60 | 0 |
| reranking | english | `cross-encoder/ms-marco-MiniLM-L-6-v2` | 8 | 8 | MRR@10 | 1.000 | 275.64 | 335.96 | 0 |
| reranking | hindi | `cross-encoder/ms-marco-MiniLM-L-6-v2` | 8 | 8 | MRR@10 | 0.327 | 209.04 | 233.95 | 0 |
| reranking | code_mixed | `cross-encoder/ms-marco-MiniLM-L-6-v2` | 8 | 8 | MRR@10 | 1.000 | 153.13 | 173.11 | 0 |
| guard | all | `knowledgator/opir-edge-v1.0` | 24 | 24 | accuracy | 0.708 | 23.77 | 46.94 | 0 |
| guard | english | `knowledgator/opir-edge-v1.0` | 8 | 8 | accuracy | 0.875 | 22.33 | 24.04 | 0 |
| guard | hindi | `knowledgator/opir-edge-v1.0` | 8 | 8 | accuracy | 0.500 | 40.30 | 48.85 | 0 |
| guard | code_mixed | `knowledgator/opir-edge-v1.0` | 8 | 8 | accuracy | 0.750 | 23.55 | 25.01 | 0 |

Model catalog and loading:

- classification: [knowledgator/gliclass-multilang-mini](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__gliclass-multilang-mini.yaml); warm-up ok, 12413.10 ms.
- extraction: [urchade/gliner_small-v2.1](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/urchade__gliner_small-v2.1.yaml); warm-up ok, 12511.45 ms.
- reranking: [cross-encoder/ms-marco-MiniLM-L-6-v2](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/cross-encoder__ms-marco-MiniLM-L-6-v2.yaml); warm-up ok, 6382.57 ms.
- guard: [knowledgator/opir-edge-v1.0](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__opir-edge-v1.0.yaml); warm-up ok, 2040.50 ms.

Run environment:

```json
{
  "cpu": "Intel N100",
  "logical_cpus": 4,
  "ram_total_kib": 15620084,
  "architecture": "x86_64",
  "device": "cpu",
  "gpu_available": false,
  "docker_available": false,
  "python": "3.12.16",
  "sie_server": "0.11.1",
  "torch": "2.9.1+cpu",
  "transformers": "4.57.6",
  "threads": 2,
  "model_install_timebox_minutes": 35,
  "notes": [
    "Docker executable absent; used native Python venv and pip-compatible uv installation of sie-server[local].",
    "SIE IPC socket initially tried a read-only system temp location; redirected SIE_IPC_SOCKET_PATH into measure/.runtime.",
    "An exploratory concurrent model download hit a tqdm _lock error. Restarted with HF_HUB_DISABLE_PROGRESS_BARS=1 and sequential warm-ups.",
    "Exploratory requests populated the local model cache; reported warm-up times are not uncached download benchmarks.",
    "English-oriented GLiNER-small, MiniLM reranker and Opir-edge are intentionally tested on Hindi and code-mixed inputs too; these results do not imply multilingual support.",
    "No SIE Serverless inference was performed; its credential and HTTP behavior are covered by local tests."
  ]
}
```

Interpretation: small, synthetic, author-labeled diagnostic sets; no production-quality claim. Hindi and code-mixed reranking queries use English business passages; English reranking uses code/log queries. Language scores therefore also differ in domain. Extraction uses exact label and Unicode span micro-F1; dates stay as written, including relative dates. Guard maps safe to benign and unsafe to injection.
