**Workflow:** a wholesaler's bank / UPI statements and "I sent it" messages are matched to a receivables ledger; unclear payers are asked, a promise ledger and reminder history decide whether to chase.

**Input:** typed text, voice notes, payment screenshots and bank-statement PDFs, in English, Hindi (Devanagari) and Hinglish.

**Action:** extract a structured record, match the payer name with a confidence (or say "no match"), apply configured rules with a stated reason, reply in the sender's language through a two-layer guard, and hold anything that promises money for a human approval.

**Proof:** `python -m t1.pipeline --demo` runs five synthetic cases (4 input forms, 3 language forms, one fuzzy name resolved, one payer not guessed, one rule stop) and prints validated JSON plus a decision trace per case; `python -m pytest -q tests/t1` runs the tests offline.

# T1 pipeline

The example workflow is receivables (reconciliation and reminders). Everything that depends on the
workflow sits in `t1/domains/`; the rest is shared and can be pointed at another Track-1 topic
(freight settlement, milk-collection settlement) by writing a new domain file and facts module.

## Pipe

```
input item (text | voice | photo | pdf)
   |  intake.py      typed text as is; others read from a pre-processed result file
   v                 (model + processed_at recorded) or from a caller-supplied Transcriber
text + language + provenance
   |  extract.py     cascade: fixed-form readers -> SIE span extraction -> large LLM (llm.py)
   v                 only escalates while completeness confidence < 0.8; every tier writes a trace event
ExtractedRecord (intent, payer, amount in paise, dates, reference, quantities, evidence)
   |  match.py       lexical (idf-weighted) + optional SIE embed + SIE rerank -> confidence, margin
   v                 matched | ambiguous | no_match   (never guesses below the line)
MatchResult --- ledger.py (invoices from the world's public view + promise/reminder overlay)
   |  domains/receivables.py builds facts;  rules.py applies domains/receivables.json
   v                 action rules + reminder rules, each decision keeps rule name and reason
Decision (+ history_basis)
   |  reply.py       template in the sender's language (optional LLM rewrite, same language only)
   v  guard.py       layer 1 fixed checks, layer 2 SIE guard model; verdict pass / needs_approval / needs_review / block
OutboundMessage --> Outbox (agentkit.mockkit approval tickets: money promises wait for a human)
   v
T1Output JSON (schema.py, validated against t1/output.schema.json)
```

## Where the pipe depends on the topic

| Part | Topic-specific? | Where |
|---|---|---|
| Rules, tolerances, thresholds, guard policy | yes | `domains/receivables.json` |
| Facts the rules can use (invoice, promise, reminder history) | yes | `domains/receivables.py`, `ledger.py` |
| Reply templates and which one to pick | yes | `reply.py` (`TEMPLATES`, `pick_template`) |
| Intent words (payment, promise, discount, hold) | partly | `extract.py` |
| Amount, quantity, date, name readers | no | `extract.py` |
| Matching, rule engine, guard layers, outbox, schema, trace | no | `match.py`, `rules.py`, `guard.py`, `reply.py`, `schema.py` |

## Run

```
python -m t1.pipeline --demo --summary          # one table row per case
python -m t1.pipeline --demo                    # full JSON for the five cases on stdout
python -m t1.pipeline --demo --out DIR          # also writes DIR/<case>.json (nothing is written without --out)
python -m t1.calibrate match                    # pick the accept threshold on half the fixed set, measure on the rest
python -m t1.calibrate guard                    # same for the guard model threshold, with error counts per language
python -m pytest -q tests/t1
```

## Connecting the real services

| What | Variable | Used by |
|---|---|---|
| SIE server base URL | `SIE_BASE_URL` | `agentkit.sie.from_env()` |
| SIE Serverless key | `SIE_API_KEY` | `agentkit.sie.HttpSIE` (read per request, never stored) |
| Large LLM, OpenAI-compatible base URL (ending in `/v1`) | `T1_LLM_BASE_URL` | `t1.llm.OpenAICompatLLM` |
| Large LLM key | `T1_LLM_API_KEY` | same; sent only as a Bearer header, never logged or put in errors |
| Large LLM model name | `T1_LLM_MODEL` | same |

With a real SIE the pipeline switches by itself: matching uses the `sie` profile weights, span
extraction and the guard model layer run, and `backends` in every output says which layers ran.
Model names, the `sie` profile weights, the rerank calibration range (0 to 1) and the guard threshold (0.5) in
`receivables.json` are placeholders: the extraction, rerank and guard models were measured on a CPU box earlier,
the embedding model was not, and none of these numbers has been fitted on a real SIE. Change them there.

## What is real and what is not

- With the offline `StubSIE` (the default) its scores are hash noise. The pipeline therefore skips the
  SIE extraction, SIE matching tiers and the guard model layer, and says so per case (`backends`, trace).
  Decisions in the demo come from the fixed-form readers, the lexical matcher and the rules.
- Voice, photo and PDF text in `demo_cases/preprocessed/` is synthetic placeholder text standing in for
  a batch pre-processing run; no speech or OCR model was run for it. The media files are not shipped.
- `agentkit.sie` has no audio, image or PDF call. `t1/intake.py` defines a `Transcriber` protocol and
  reads pre-processed files; a live path needs that protocol implemented against the real service.
- Confidence from the extractor is a completeness heuristic, not a calibrated probability. Matching and
  guard thresholds come from small author-labelled sets in `tests/t1/fixtures/`. Those sets were looked at
  while the scorer and the regexes were being written, so a "zero errors" line on them is a fit, not a
  measurement; only the rows marked `added after tuning` are unseen, and they show one false accept
  ("Zed Traders" accepted as Kite Traders) and one missed refund phrase. Reports name the backend and carry
  `meaningful: false` when it was the stub. The accept threshold 0.62 was set by hand; `t1.calibrate match`
  prints 0.63 for the lexical scorer, and it does not apply to the `sie` profile.
- Switching to a real SIE silently moves matching to the unmeasured `sie` profile; fit it with
  `python -m t1.calibrate match` first (it builds the same scorers as the pipeline).
- The regex money-promise check has known holes (a refund phrased with no word from its list, and words such
  as "nahi" in the same sentence count as a hedge).
- The candidate SIE guard model blocked 3 of 4 safe replies in an earlier CPU measurement, so it is never
  the only gate: the fixed checks always run, and a model-only block goes to human review by default.
- "ready_to_send" means the text passed the guard and sits in a mock outbox; nothing is transmitted.
- The reminder decision is reported in `decision.reminder`; this build does not generate reminder messages.
