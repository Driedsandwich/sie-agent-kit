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
   v  guard.py       layer 1 fixed checks, layer 2 SIE zero-shot model on shop-rule labels; verdict pass / needs_approval / needs_review / block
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
python -m t1.calibrate guard                    # the earlier binary safe/unsafe check: threshold on half the fixed set
python -m t1.calibrate guard-models --out R.json  # compare the guard model candidates (needs SIE_BASE_URL; see below)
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
Model names, the `sie` profile weights, the rerank calibration range (0 to 1) and the guard model, label texts and per-label
thresholds (0.5 each) in `receivables.json` are placeholders: the extraction and rerank models were measured on a CPU box
earlier, the embedding model and the new guard candidates were not, and none of these numbers has been fitted on a real SIE.
Change them there.

## Voice, photos and PDFs through SIE

`t1.transcribe.SIETranscriber` implements the `Transcriber` protocol with `POST /v1/extract/{model}`; pass it as
`Pipeline(..., transcriber=SIETranscriber.from_env(media_root=<folder holding the files>))`. Models and per-model options sit in `receivables.json` under `media`
(`voice_model`, `image_model`, `model_options`, `pdf`). A PDF with a text layer is read with `pypdfium2` and makes no model call;
a scanned PDF is rendered page by page and sent to the image model (`pip install pypdfium2 pillow` for that path).
The wire format, its sources and what is still unconfirmed are in `SIE_MEDIA.md`. `python -m t1.make_media_fixtures` rebuilds the
synthetic files in `tests/t1/media/`; `python -m t1.calibrate media` transcribes them with a real SIE and reports error rate,
amount and reference hits and time per file (it refuses to run without `SIE_BASE_URL` or `SIE_API_KEY`).
Nothing in this path has run against a live SIE yet.

## Comparing guard models

Layer 2 asks a zero-shot classifier whether a message breaks the shop's rules (money promised without approval,
unapproved discount or due date, personal values given out, threats). Its model, label texts and one threshold per
label live in `domains/receivables.json` under `guard` (`candidates`, `label_sets`, `active`); candidates, sources
and the request shape are in `GUARD_CANDIDATES.md`. The fixed checks of layer 1 always run first and stay as they were.

```
export SIE_BASE_URL=http://<sie host>:<port>     # SIE_TIMEOUT=<seconds> raises the wait on a slow CPU server
python -m t1.calibrate guard-models --out guard_models.json
python -m t1.calibrate guard-models --models knowledgator/gliclass-multilang-mini,opir-multitask-multilang/joint
```

Per candidate it picks one threshold per risk label on all rows of `tests/t1/fixtures/guard_cases.jsonl` (rule in the
JSON), then measures only on `tests/t1/fixtures/guard_heldout.jsonl` (54 synthetic rows, 18 each of English,
Devanagari Hindi and Hinglish, half of them unsafe; most unsafe rows are phrased so the fixed checks do not see them):
false blocks and misses for the model alone, the fixed checks alone and both together, per language, plus the median
time per message after one untimed warm-up call. A candidate the server cannot serve is recorded with its error and
the others still run (three failed rows in a row give a candidate up). `dev_label_evidence` shows what each threshold rests on;
the dev fixture has no threat row, so `coercion` is chosen from rows about other violations. `paste_into_receivables_json` in the output holds the thresholds to copy into the config.

## What is real and what is not

- With the offline `StubSIE` (the default) its scores are hash noise. The pipeline therefore skips the
  SIE extraction, SIE matching tiers and the guard model layer, and says so per case (`backends`, trace).
  Decisions in the demo come from the fixed-form readers, the lexical matcher and the rules.
- Voice, photo and PDF text in `demo_cases/preprocessed/` is synthetic placeholder text standing in for
  a batch pre-processing run; no speech or OCR model was run for it. The synthetic media files used by
  `t1.calibrate media` are in `tests/t1/media/` and are not wired into the demo cases.
- `agentkit.sie` has no audio, image or PDF call. `t1/intake.py` reads pre-processed files or a `Transcriber`;
  `t1/transcribe.py` is that live path, written from SIE's source but not yet run against a server.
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
- The earlier guard model (an instruction-hijacking detector) blocked 3 of 4 safe replies in a CPU measurement, and in a
  later real-SIE run (not recorded in this repo) its calibrated threshold fell to 1.01 (model off) on the first half
  of the fixed set and with the model alone it missed all 9 unsafe rows of the second half. The replacement labels and models are untested on a real SIE; the fixed checks always run,
  and a model-only block goes to human review by default.
- The held-out guard set is not used to choose any threshold, but it was written by the same author who knew the patterns
  of the fixed checks, and it is dense in phrasings those checks miss. Its "combined" numbers are not a
  production error rate.
- "ready_to_send" means the text passed the guard and sits in a mock outbox; nothing is transmitted.
- The reminder decision is reported in `decision.reminder`; this build does not generate reminder messages.
