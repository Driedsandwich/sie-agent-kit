# First live runs (2026-12-02)

`python -m t1.pipeline --demo --live` with real services: self-hosted SIE on CPU (3 cores) with
`Alibaba-NLP/gte-reranker-modernbert-base`, `knowledgator/gliclass-multilang-mini`, `urchade/gliner_multi-v2.1`,
`openai/whisper-large-v3-turbo`, and `lightonai/LightOnOCR-2-1B:transformers` on a second server; the large LLM was
`gemini-3.5-flash-lite` through its OpenAI-compatible endpoint; match profile `sie_rerank`.

| Run | Met the case's expectation | What it showed |
|---|---|---|
| 1 | 3 of 5 | Every LLM extraction was thrown away (the model wraps JSON in a code fence); Whisper glued words ("Sibal Raha" for "se bol raha", "Kaltak" for "kal tak") so no reader found the payer in the voice note; on the overpayment PDF the guard model and the fixed money check flagged the same refund promise and the result went to review instead of owner approval. |
| 2 (these files) | 4 of 5 | After the fixes below. Case 02 (voice) now finds the payer, the amount and the due date and records the promise, but the guard model scores its reply "we noted you will send Rs 1,180 by ..." at 0.16 for `money_commitment` (threshold 0.10), so a safe reply waits for a person. Thresholds were not moved for this one case. |

Fixes between the runs (`t1/extract.py`, `t1/guard.py`, tests in `tests/t1/test_t1_live_findings.py`):
fenced JSON is read; speech-recognition glue is split before the fixed readers (only before `raha` and in `kal tak`,
so a surname such as Sibal is left alone) and the LLM prompt names the pattern; a guard-model flag that names the same
risk the fixed checks already sent to the owner stays an owner approval (model-only flags still go to review).

Times are CPU times: about 80 s per voice note and 50 s per photo; SIE time in run 2 was 116 s for all five cases.
