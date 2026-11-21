# SIE CPU measurements

Run commands from the repository root. All added source, data, and results are in
`measure/` and `tests/measure/`. Runtime dependencies, Python, caches, sockets,
bytecode, and temporary files live in ignored `measure/.venv/` and
`measure/.runtime/`. No API credential is written to reports or logs by the harness.

The four fixed JSONL sets contain 24 synthetic, author-labeled items each: eight
English, eight Hindi in Devanagari, and eight Hindi-English code-mixed requests.
All names denote invented organizations; no real people are used. Labels were
written before inference, with `label_source: "author"` on every item. The files
are the evaluation input, not generated at run time. Reports include their SHA-256
fingerprints. These are small diagnostics, with simple, related examples; do not
interpret perfect scores as evidence of production readiness.

Install and start on CPU:

```bash
bash measure/install.sh
bash measure/serve.sh
```

`uv` must already be on PATH. The installer creates a local Python 3.12 venv and
installs the pinned dependency snapshot in `requirements-cpu.lock`. The initial
installation followed the [SIE README native quickstart](https://github.com/superlinked/sie#quickstart):

```bash
source measure/env.sh
uv venv --python 3.12 --seed measure/.venv
uv pip install --python measure/.venv/bin/python 'sie-server[local]==0.11.1' pytest \
  --index https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
```

Docker was not installed on this host. The [Linux CPU quickstart](https://superlinked.com/docs/quickstart/)
uses Docker, so this run used the README's pip package through uv's pip-compatible
installer, with CPU PyTorch wheels and `--device cpu`. No SIE source was patched.
`serve.sh` binds loopback and disables remote model serving. Model weights download
on demand. It disables Hugging Face progress bars to avoid a download-progress
race encountered during exploratory concurrent loading. The CPU reranker selects
SIE's built-in CrossEncoder fallback because its accelerated adapter needs CUDA.

Measure a running server, defaulting to `http://localhost:8080`:

```bash
source measure/env.sh
measure/.venv/bin/python -m measure.harness --host-tag cpu-small-box \
  --environment measure/results/cpu-environment.json
```

Alternatively, start an isolated server, measure it, and stop it automatically:

```bash
source measure/env.sh
measure/.venv/bin/python -m measure.run_cpu 8081
```

The isolated run uses a separate port and socket. `run_cpu` refuses an occupied
port. Reports are `measure/results/<host_tag>_<UTC-date>.json` and `.md`.
An existing same-day JSON is never overwritten: move it to a separate directory,
choose another output directory with `--output-dir`, or choose another host tag.
The initial failed setup run is preserved in `results/attempts/`. The final run's
JSON is authoritative; its Markdown is generated solely by `harness.markdown`
from that persisted JSON. `cpu-environment.json` is the nonsecret metadata input.
The model installation budget was about 35 minutes; no larger-model search or
label/prompt tuning was performed after inspecting evaluation scores.

The selected models and their SIE catalog configurations are:

| Capability | Model ID | Catalog |
|---|---|---|
| Classification | `knowledgator/gliclass-multilang-mini` | [config](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__gliclass-multilang-mini.yaml) |
| Entity extraction | `urchade/gliner_small-v2.1` | [config](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/urchade__gliner_small-v2.1.yaml) |
| Reranking | `cross-encoder/ms-marco-MiniLM-L-6-v2` | [config](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/cross-encoder__ms-marco-MiniLM-L-6-v2.yaml) |
| Guard | `knowledgator/opir-edge-v1.0` | [config](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__opir-edge-v1.0.yaml) |

`models.json` records the exact HF revisions from the installed SIE catalog, the
labels, and request options. The classifier is multilingual; the other selections
favor small CPU models. Testing them on Hindi is intentional. Opir-edge is an
English binary safety classifier, not a specialized Hindi injection detector.
Following its [model card](https://huggingface.co/knowledgator/opir-edge-v1.0), the
request labels are `safe` and `unsafe`; the evaluator maps these to `benign` and
`injection`. This measures how that safety decision serves the injection task.

The harness uses only Python's standard library, including `urllib`. The
[HTTP API](https://superlinked.com/docs/reference/api/) endpoints are
`POST /v1/extract/<model>` for classification, extraction, and guard, and
`POST /v1/score/<model>` for reranking. It sends JSON with `Accept: application/json`
and URL-encodes model IDs. Each request carries one example; a reranking request
carries its entire ten-candidate list. Gold labels never enter the request.

For [SIE Serverless](https://superlinked.com/serverless), supply the documented
`SIE_API_KEY` environment variable using your normal secret-management mechanism:

```bash
# SIE_API_KEY must already be exported; do not put its value in command history.
python3 -m measure.harness --base-url https://api.superlinked.com \
  --host-tag serverless --models measure/models.json
```

The client sends `Authorization: Bearer <credential>`. It refuses credential-bearing
URLs and insecure remote authentication, does not follow redirects, does not save
HTTP error bodies or exception text from the transport, and rejects credential
echoes. Credentials are neither CLI arguments nor report fields. Serverless model
availability can differ from a self-hosted catalog; use `--models` with another
configuration file if necessary. This run did not call Serverless. Its auth, wire
format, and error paths are tested against a local fake server.

Measurement rules:

- Warm-up reuses the first item once successfully before measurement. Loading and
  provisioning responses are retried within `--warmup-timeout` (default 600 seconds),
  respecting numeric `Retry-After` up to 60 seconds. Warm-up time and attempt count
  are recorded separately. It may include download, load, queueing, and inference;
  the final CPU run reused an exploratory download cache. Other errors stop that
  capability, explicitly marking all its items skipped. `--no-warmup` instead
  measures the first call, including any loading errors.
- Timed calls run serially, once per item, with no automatic retries and a default
  120-second request timeout. Client wall time includes HTTP, queueing, inference,
  and JSON decoding. Successful-call p50/p95 exclude warm-ups and failures and use
  linear interpolation at `(n-1)*q`. Failed attempted calls retain their own latency.
- Classification and guard use exact-label accuracy. Reranking uses mean reciprocal
  rank over ten candidates, with exactly one relevant passage per query. Ranks are
  zero-based on the wire, so an answer at rank zero scores one. Invalid, incomplete,
  duplicate, or nonfinite rankings count as failures.
- Extraction uses corpus micro-F1 on exact `(entity label, start, end)` matches,
  with half-open Unicode character offsets. Amounts include their currency marker;
  dates stay as written, including relative dates. All explicitly mentioned amounts
  and organizations are labeled, including subtotal and tax; no values are inferred.
  Duplicate predictions count as false positives. Empty gold and empty prediction
  have per-item F1 one but add no counts to corpus micro-F1. The threshold is 0.5.
- The `correct` field means exact classification, top-one retrieval, or the complete
  exact entity set. `score` means per-item accuracy, reciprocal rank, or entity F1.
  Aggregate extraction F1 is computed from totals, not averaged per-item F1.
- Failed/skipped items score zero; extraction counts their gold entities as false
  negatives. All aggregate quality values are null if no example completes.
  `failures` includes both attempted errors and skipped examples; `attempted`,
  `completed`, `skipped`, status, and error code explain the distinction.
- Reports separate English, Hindi, and code-mixed inputs. Reranking's English
  subset is code/log troubleshooting; Hindi and mixed queries retrieve English
  business passages. This is a cross-language retrieval test, confounded with domain,
  not a controlled language-only comparison. All ten candidates are plausible
  runbook/business passages, and gold positions rotate across all candidate slots.

Run the tests with no external network (they bind only a local fake server):

```bash
source measure/env.sh
measure/.venv/bin/python -m pytest tests/measure -q \
  -o cache_dir=measure/.runtime/pytest --basetemp=measure/.runtime/pytest-tmp
```

The tests reject non-loopback DNS lookups and cover endpoint payloads, credential
handling, malformed responses, timeouts, loading, failures, ranks, exact spans,
percentiles, language subsets, and regeneration of the real summary from JSON.

## Multilingual rerun

See [the card-based model choices](MULTILINGUAL_MODELS.md) and
[the comparison](results/COMPARE_2026-11-21.md). The fixed sets and first-run
artifacts are preserved. Use the existing harness `--models` flag, now also
supported by the isolated CPU launcher:

```bash
source measure/env.sh
measure/.venv/bin/python -m measure.run_cpu 8081 \
  --models measure/models_multilingual.json \
  --host-tag cpu-small-box-multilingual \
  --environment measure/results/cpu-environment-multilingual.json
```

The launcher passes the same model file to the server and the harness. To start
the server separately, use `SIE_MODEL_FILE=measure/models_multilingual.json bash
measure/serve.sh`, then pass `--models measure/models_multilingual.json` to the
harness. For another same-day run choose a fresh `--output-dir`; existing result
JSON files are intentionally never overwritten. Warm-up can include downloads;
the successful-call latency excludes them.

Regenerate the comparison directly from the persisted reports:

```bash
python3 -m measure.compare \
  measure/results/cpu-small-box_2026-11-21.json \
  measure/results/cpu-small-box-multilingual_2026-11-21.json \
  --output measure/results/COMPARE_2026-11-21.md
```
