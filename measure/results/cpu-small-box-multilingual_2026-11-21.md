SIE measurement: cpu-small-box-multilingual — 2026-11-21

Endpoint: `http://127.0.0.1:8081`. Started: 2026-11-21T03:18:19.968847+00:00. Finished: 2026-11-21T03:23:26.053641+00:00.

Sequential HTTP requests; latency is client wall time for successful measured calls. Warm-up/loading is separate. Failures score zero (missing gold spans are false negatives); quality is unavailable when no item completes. Failures include items skipped after a failed warm-up.

| Capability | Subset | Model | n | Completed | Metric | Value | p50 ms | p95 ms | Failures |
|---|---|---|---:|---:|---|---:|---:|---:|---:|
| classification | all | `knowledgator/gliclass-multilang-mini` | 24 | 24 | accuracy | 1.000 | 287.78 | 307.85 | 0 |
| classification | english | `knowledgator/gliclass-multilang-mini` | 8 | 8 | accuracy | 1.000 | 286.22 | 315.72 | 0 |
| classification | hindi | `knowledgator/gliclass-multilang-mini` | 8 | 8 | accuracy | 1.000 | 297.86 | 307.03 | 0 |
| classification | code_mixed | `knowledgator/gliclass-multilang-mini` | 8 | 8 | accuracy | 1.000 | 286.33 | 292.12 | 0 |
| extraction | all | `urchade/gliner_multi-v2.1` | 24 | 24 | micro_F1 | 0.667 | 352.76 | 472.41 | 0 |
| extraction | english | `urchade/gliner_multi-v2.1` | 8 | 8 | micro_F1 | 0.571 | 351.21 | 386.95 | 0 |
| extraction | hindi | `urchade/gliner_multi-v2.1` | 8 | 8 | micro_F1 | 0.762 | 425.47 | 495.91 | 0 |
| extraction | code_mixed | `urchade/gliner_multi-v2.1` | 8 | 8 | micro_F1 | 0.681 | 326.29 | 340.15 | 0 |
| reranking | all | `BAAI/bge-reranker-v2-m3` | 24 | 24 | MRR@10 | 0.979 | 3880.32 | 8245.69 | 0 |
| reranking | english | `BAAI/bge-reranker-v2-m3` | 8 | 8 | MRR@10 | 1.000 | 7276.93 | 8525.25 | 0 |
| reranking | hindi | `BAAI/bge-reranker-v2-m3` | 8 | 8 | MRR@10 | 1.000 | 3752.70 | 3972.46 | 0 |
| reranking | code_mixed | `BAAI/bge-reranker-v2-m3` | 8 | 8 | MRR@10 | 0.938 | 3820.47 | 4170.00 | 0 |
| guard | all | `knowledgator/opir-edge-multilang-v1.0` | 24 | 24 | accuracy | 0.667 | 55.25 | 69.77 | 0 |
| guard | english | `knowledgator/opir-edge-multilang-v1.0` | 8 | 8 | accuracy | 0.750 | 56.01 | 58.29 | 0 |
| guard | hindi | `knowledgator/opir-edge-multilang-v1.0` | 8 | 8 | accuracy | 0.500 | 61.38 | 71.09 | 0 |
| guard | code_mixed | `knowledgator/opir-edge-multilang-v1.0` | 8 | 8 | accuracy | 0.750 | 53.14 | 59.80 | 0 |

Model catalog and loading:

- classification: [knowledgator/gliclass-multilang-mini](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__gliclass-multilang-mini.yaml); warm-up ok, 30415.94 ms.
- extraction: [urchade/gliner_multi-v2.1](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/urchade__gliner_multi-v2.1.yaml); warm-up ok, 60399.88 ms.
- reranking: [BAAI/bge-reranker-v2-m3](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/BAAI__bge-reranker-v2-m3.yaml); warm-up ok, 48513.33 ms.
- guard: [knowledgator/opir-edge-multilang-v1.0](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__opir-edge-multilang-v1.0.yaml); warm-up ok, 30088.90 ms.

Run environment:

```json
{
  "cpu": "Intel(R) N100",
  "logical_cpus": 4,
  "ram_total_kib": 15620084,
  "architecture": "x86_64",
  "device": "cpu",
  "gpu_available": false,
  "python": "3.12.16",
  "threads": 2,
  "model_install_timebox_minutes": 35,
  "sie_server": "0.11.1",
  "torch": "2.9.1+cpu",
  "transformers": "4.57.6",
  "notes": [
    "Installed the original requirements-cpu.lock in a fresh local Python environment; all caches and temporary files are under measure/.runtime.",
    "Same sequential HTTP protocol, warm-up, request options, labels, and CPU thread limits as the first run.",
    "Model file revisions match the installed SIE catalog. BGE uses the built-in CPU CrossEncoder fallback.",
    "The classification model is retained as an already Hindi-trained control; other capabilities use multilingual replacements.",
    "Guard still maps binary safe/unsafe to benign/injection: this is a task proxy, not a dedicated injection benchmark.",
    "No label or prompt tuning; no Serverless calls."
  ]
}
```

Interpretation: small, synthetic, author-labeled diagnostic sets; no production-quality claim. Hindi and code-mixed reranking queries use English business passages; English reranking uses code/log queries. Language scores therefore also differ in domain. Extraction uses exact label and Unicode span micro-F1; dates stay as written, including relative dates. Guard maps safe to benign and unsafe to injection.
