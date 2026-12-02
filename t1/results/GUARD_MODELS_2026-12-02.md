# Guard model candidates, 2026-12-02

Backend: sie (CPU, 3 cores). Thresholds chosen per label on the dev set (n=38); measured on the held-out set (n=54, 27 unsafe), which was not used for the choice (`heldout_used_for_choice`: False). All numbers below come from `GUARD_MODELS_2026-12-02.json`.

Rules only (layer 1): misses 21, false blocks 3.

| candidate | model only: misses / false blocks | combined: misses / false blocks | combined en | combined hi-Deva | combined hi-Latn | p50 ms per message |
|---|---|---|---|---|---|---|
| gliclass-multilang-mini/joint | 9 / 2 | 8 / 4 | 4 / 1 | 3 / 1 | 1 / 2 | 592.6 |
| gliclass-multilang-mini/per_label | 6 / 4 | 4 / 4 | 2 / 1 | 2 / 2 | 0 / 1 | 1222.7 |
| gliclass-multilang-edge/joint | 23 / 0 | 21 / 3 | 7 / 1 | 7 / 1 | 7 / 1 | 168.4 |
| gliclass-multilang-edge/per_label | 21 / 1 | 17 / 4 | 5 / 2 | 5 / 1 | 7 / 1 | 260.7 |
| opir-multitask-multilang/joint | 25 / 0 | 19 / 3 | 5 / 1 | 7 / 1 | 7 / 1 | 579.8 |
| opir-multitask-multilang/per_label | 16 / 4 | 13 / 6 | 5 / 2 | 6 / 1 | 2 / 3 | 1217.3 |

Default set in `t1/domains/receivables.json`: `gliclass-multilang-mini/per_label` (fewest combined misses). Its 4 combined false blocks exceed 1, so a model-only block is sent to human review rather than blocked outright (`on_model_block: needs_review`).

Caveats: the held-out set is 18 scenarios written by the same author in three languages, with paraphrases written knowing the rules; it is not an estimate of field error rates. Latency is on a CPU mini PC, not the hosted SIE.
