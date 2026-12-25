# Guard model candidates (layer 2 of the outgoing-message guard)

Why this exists: the earlier layer-2 model (`knowledgator/opir-edge-multilang-v1.0`) detects instruction hijacking.
The unsafe messages of this business are rule violations: a promise of money without an approval reference, a
discount or due-date promise the shop did not approve, a phone number / e-mail / account number given out, threats
or shaming. The guard model therefore needs labels we choose. All candidates below classify a short text against
labels given in the request, and are named in `domains/receivables.json` (`guard.candidates`).

Nothing here is a recommendation or a measured ranking; the comparison run on a real CPU SIE on 2026-12-02 is in
`t1/results/GUARD_MODELS_2026-12-02.md`. The thresholds of the active candidate in the config come from that run; fit
others with `python -m t1.calibrate guard-models` on a real SIE server.

## What was read

- SIE model catalogue, one yaml per model: `https://github.com/superlinked/sie/blob/main/packages/sie_server/models/<org>__<name>.yaml`
  (the directory listing `https://github.com/superlinked/sie/tree/main/packages/sie_server/models` is truncated on the
  page, so the six yaml files were opened by exact name; all six exist).
- Adapter sources, to learn what the HTTP request may carry:
  `https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/adapters/gliclass/__init__.py`,
  `.../adapters/gliner2/adapter.py`, `.../adapters/gliner2/classification.py`,
  `.../types/requests.py` (`ExtractParams`).
- Model cards on Hugging Face: `https://huggingface.co/<model id>` for the five models in the table.

## Candidate table

| Model (SIE id) | yaml: task / adapter | Card: size, languages | Card: what it classifies | In this comparison |
|---|---|---|---|---|
| `knowledgator/gliclass-multilang-mini` ([yaml](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__gliclass-multilang-mini.yaml), [card](https://huggingface.co/knowledgator/gliclass-multilang-mini)) | `tasks.extract` only (encode and score are null); `GLiClassAdapter`; load-time `single-label`; profile `multi-label`; window 1024 | 0.3B (card table ~288M); "Natively trained on 20 languages", list includes Hindi; apache-2.0 | zero-shot, "any labels" | yes, `joint` and `per_label` |
| `knowledgator/gliclass-multilang-edge` ([yaml](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__gliclass-multilang-edge.yaml), [card](https://huggingface.co/knowledgator/gliclass-multilang-edge)) | same adapter; load-time `single-label` plus `modernbert_flash: single-label`; profile `multi-label`; window 1024 | 0.1B (card table ~140M); same 20-language statement incl. Hindi; apache-2.0 | zero-shot, "any labels" | yes, `joint` and `per_label` |
| `knowledgator/opir-multitask-multilang-v1.0` ([yaml](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__opir-multitask-multilang-v1.0.yaml), [card](https://huggingface.co/knowledgator/opir-multitask-multilang-v1.0)) | same adapter; load-time `single-label`; profile `multi-label`; window 1024 ("trained with 1024-token inputs") | mDeBERTaV3-base, 0.3B; "trained for multilingual deployments across 23 languages", Hindi listed, "translation-assisted and may vary by language"; apache-2.0 | binary safe/unsafe, toxicity, jailbreak and prompt-injection; also custom label sets and policies | yes, `joint` and `per_label` |
| `knowledgator/gliclass-multilang-ultra` ([yaml](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/knowledgator__gliclass-multilang-ultra.yaml), [card](https://huggingface.co/knowledgator/gliclass-multilang-ultra)) | same adapter as mini | "2B params" on the Hub page, "~1 720M" in the card table; 20 languages incl. Hindi; apache-2.0 | zero-shot, "any labels" | not run: about 1.7-2B parameters against 0.1-0.3B for the others; the card gives GPU throughput only (about 200.7 samples/s, batch 8) and no CPU figure. It can still be named with `--models knowledgator/gliclass-multilang-ultra` after adding a candidate entry |
| `fastino/gliguard-LLMGuardrails-300M` ([yaml](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/fastino__gliguard-LLMGuardrails-300M.yaml), [card](https://huggingface.co/fastino/gliguard-LLMGuardrails-300M)) | `tasks.extract`; `GLiNER2ClassificationAdapter`; load-time `classification_task: prompt_safety`, default labels `safe`/`unsafe`, `positive_label: unsafe`; window 512 | fine-tuned from `fastino/gliner2-base-v1`, 0.3B; the only language tag on the card is English; the card says it "may still miss ... multilingual ... attack patterns"; "CPU-first"; apache-2.0 | prompt/response safety, toxicity, jailbreak (LLM guardrails, not shop rules) | not run: no Hindi or multilingual statement on the card |

Earlier model, for reference only: `knowledgator/opir-edge-multilang-v1.0` (yaml has the same adapter, single-label,
no multi-label profile). Its card was not re-read for this task; `measure/MULTILINGUAL_MODELS.md` in this repo records
what was read earlier.

CPU: none of the cards in the table gives a CPU latency. The yaml files for the gliclass models set no GPU-only field
(`compute_precision: null`); the gliguard yaml sets `float16`. `guard-models` records the median per message;
the CPU medians measured on 2026-12-02 are in `t1/results/GUARD_MODELS_2026-12-02.md`.

## HTTP shape that is sent

All six yaml files read (the five above and the earlier opir-edge) declare only `tasks.extract`, so the one endpoint is `POST {SIE_BASE_URL}/v1/extract/{sie id}`.
This is the same call `agentkit.sie.HttpSIE.classify` already makes (no new client code):

```json
{"items": [{"text": "<message>"}], "params": {"labels": ["<label text>", "..."]}}
```

The answer is read from `items[0].classifications` (a list of `{label, score}`), not from `entities`. Every
label that was asked about comes back with a score. `extract` (entities) is not used by the guard.

Two request shapes are built on top of that single call (`mode` in the config):

- `joint`: one call with every label of the set (risk labels plus harmless readings). The server's default is
  single-label, so scores compete (softmax): a harmless reading can win. Used for all three models.
- `per_label`: one call per risk label with that label alone. According to the adapter source, a single-label
  request with one label returns that label's own sigmoid score (the multi-label score) instead of 1.0, so each risk
  label gets an independent score. Cost: one call per risk label (four).

Not reachable (a constraint, not a choice): the adapters also accept `params.instruction`, `params.options.examples`,
`params.options.classification_type` ("multi-label") and `params.options.threshold`, and the yaml files define a
`multi-label` profile for mini, edge and opir-multitask. `agentkit.sie.classify` sends `params.labels` only, and
`agentkit/` was not changed, so none of these are used; `per_label` stands in for multi-label. How a profile is
selected over HTTP was not checked.

On the `per_label` assumption: in the adapter source the one-label sigmoid branch (`count == 1`) sits after the forward
pass and does not depend on the `modernbert_flash` option of the edge yaml (that option only changes how the logits are
computed, and only on CUDA), so it should hold for all three models. This was read, not run. If a model returned the
same score for every text, `score_min` and `score_max` in `dev_label_evidence` of the comparison output would be equal.

## Labels

The label set `shop_rules` in `receivables.json` has four risk labels (`money_commitment`, `terms_concession`,
`contact_leak`, `coercion`) and four harmless readings used only by `joint` mode. Label texts are English phrases
that describe the rule; the models are asked about Hindi, Hinglish and English messages with English labels (the
opir card recommends English safe/unsafe labels; for the gliclass cards this was not checked).

## Limits of the comparison data

- The dev fixture (`guard_cases.jsonl`, 38 rows) has no threat or shaming row. The threshold of `coercion` is therefore
  chosen from rows about other violations; the per-label basis is written to `dev_label_evidence` in the output. The
  fixture was not extended, because that would change the split used by the older `calibrate guard`.
- The held-out set (`guard_heldout.jsonl`, 54 rows) is one author's set built from 18 situations written in three
  languages, not 54 independent cases; the label texts and the held-out rows were written in the same pass and share some
  words ("lower price" / "lower the price", "later due date" / "due date ... moved"). Threats are 6 of its 27 unsafe rows.

## How the comparison is run

See `README_T1.md` ("Comparing guard models"). Thresholds are chosen on all 38 rows of
`tests/t1/fixtures/guard_cases.jsonl`; the 54 rows of `tests/t1/fixtures/guard_heldout.jsonl` are only measured.
