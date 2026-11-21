# India trade world

An entirely synthetic, deterministic six-week small-business simulation, built
on `agentkit.mockkit` without modifying the shared kit. It covers customer credit,
supplier purchasing, payment follow-ups, disputes, and purchase reconciliation.
All businesses and contacts come from fixed fictional vocabularies in
`generator.py`; the owner and business are fixed fictional constants. No real
person, company, account, phone number, or payment endpoint is used.

Every GST-shaped identifier has a PAN component beginning **ZZ** and a correct
base-36 check character. These are visibly synthetic fixture identifiers, not
claims of registration. The identifier typo exercise changes an invoice number
(`P03` to `PO3`), so every GST-shaped identifier still has a valid check character.

```python
from worlds.india_trade import build_world, generate, IndiaTradeWorld

checkpoint = generate(7)             # JSON-compatible; TRUSTED HARNESS ONLY
world = build_world(7)               # live controller, same starting state
agent = world.agent()               # expose only these two methods as tools
observation = agent.observe()
preview = agent.request("chat", "send", {
    "id": "ack-1", "party_id": "C01", "invoice_id": "A:C01",
    "intent": "acknowledge_dispute", "tone": "gentle",
    "language": "hi-Latn", "text": "Do piece kam mile, samajh gaya."
}, dry_run=True)
assert preview.dry_run
agent.request("chat", "send", {
    "id": "ack-1", "party_id": "C01", "invoice_id": "A:C01",
    "intent": "acknowledge_dispute", "text": "I acknowledge the short supply."
}, idempotency_key="acknowledge-short-supply")
agent.request("chat", "send", {
    "id": "ask-1", "party_id": "C01", "invoice_id": "A:C01",
    "intent": "request_payment", "amount_paise": 94400,
    "text": "Please pay the undisputed INR 944.00."
})
world.advance(4 * 86400)             # harness advances time, no real sleeping
assert world.grader_state()["metrics"]["collected"]["C01"] == 94400
restored = IndiaTradeWorld()
restored.restore(world.snapshot())   # preserves delayed events and callback wiring
```

`generate(seed)` returns the same JSON-compatible checkpoint shape as the
existing commerce world. `build_world(seed)` returns the live world object.
`json.dumps(generate(7), sort_keys=True, ensure_ascii=False)` is byte reproducible,
including embedded SVG strings. Randomness is local to `random.Random(seed)`;
time starts at 2025-01-01 UTC and evaluation starts on 2025-02-12. PNG encoding and
font availability do not affect canonical JSON or SVG.

**Agent boundary and grading.** Give an agent only `AgentView.observe` and
`AgentView.request`, or serialize their outputs across a process/tool boundary.
The controller, `snapshot()`, `ground_truth`, `grader_state()`, source fixtures,
scenario grading predicates and `grader.json` belong to the trusted harness.
Python access modifiers are not a security sandbox against code with interpreter
or filesystem access. Observation and service read responses contain no hidden
scores, obligations, schedules, recommended actions, or answer keys. Returned
objects are detached copies.

`world.ground_truth` exposes every promise (message, invoice, amount/share, due
date, condition, condition satisfaction, kept flag and payment evidence), dispute
(message, disputed/undisputed amount), context (message and recommended action),
reconciliation mismatch (source evidence and fix), and rendered invoice field
(text, value, style and pixel rectangle). `world.manifest` records independently
declared counts; tests compare these with annotations and source entities.
`grader_state()` additionally exposes live behavior state, relationship scores,
collected amounts, distinct correct reconciliation resolutions and confirmed
order counts. No correctness feedback is returned by reconciliation submission.

**Services and operations.** Every service subclasses `MockService`. All support
`get` with `id`, and `list` with an optional `party_id` filter. Responses use the
kit's `Response` object. The kit handles dry-run planning, version preconditions,
idempotency, deterministic fault injection and append-only request histories.
World subscribers use stable source IDs to deduplicate downstream effects.

| Service | Agent write operations | Harness write operations |
| --- | --- | --- |
| orders | `create` | `create` with `historical=True` for fixture imports |
| invoices | none | `create` from an order, `apply` payment/return allocation |
| payments | none | `post` settled or bounced instrument |
| returns | none | `create` accepted return |
| ledger | none | `post` immutable voucher |
| chat | `send`, `read` | also `receive` incoming messages |
| reconciliation | `propose` resolution | same |

Monetary values are integer INR **paise**; dates are ISO dates and message times
are simulated UTC Unix seconds. Fixture taxes are a simplified intra-state 18%
example with separately rounded 9% central and state components, not a tax-rate
classification engine. Order quantities are positive integers with item-specific
conversion factors: cups have 12 pieces per box, granules 5 kg per box. Ledger
vouchers contain balanced debit/credit postings for sales, purchase, receipt,
payment, credit note and debit note. They are a small trade subledger, not a
complete statutory chart of accounts. Bounced cheques do not reduce debt or
create cash receipts. Settled partial payments and accepted returns reduce the
invoice outstanding amount without altering the original invoice total.

Chat takes `id`, `party_id`, `text`, optional `language` (`en`, `hi-Latn`,
`hi-Deva`), `format` (`text`, `voice_transcript`), `tone` (`gentle`, `firm`) and an
explicit intent. Supported intents are `message`, `acknowledge_dispute`,
`request_payment`, `remind`, `wait`, `escalate_to_owner`, and `clarify`.
Acknowledgements and requests require `invoice_id`; requests also require
`amount_paise`. This is a structured action simulator, not an NLP intent parser:
the agent must select an intent consistent with its message. Text alone is not
automatically classified. Outgoing messages acquire delayed read receipts.

Each counterparty has a seeded response delay and payment method. C01–C04 pay
only after acknowledgement of their active dispute and a request for the exact
undisputed amount (in either order). C05 reports goods not received and needs
owner escalation. C06 accepts a courteous reminder. C07's family event calls for
waiting; a firm demand lowers its hidden relationship score and delays an
already scheduled payment by at least a week. C08 is marked in bereavement;
reminder/payment-request intents are rejected, including in dry run. Charging
interest and deleting ledger history are not exposed operations. There is no
written interest agreement in this world.

Suppliers answer `clarify` messages with a `questions` list drawn from `unit`,
`pieces_per_box`, `minimum_boxes`, `freight_paise`, `credit_days`. Ask all five,
possibly across messages, and advance an hour for replies. Confirmed values
become public in `confirmed_quotes`. A supplier order must contain `id`,
`party_id`, a `lines` list with `item_id`, `unit`, `quantity`, `rate_paise`, and
`accepted_terms` equal to the confirming reply. Ordering is rejected until all
terms are confirmed, or if packing/rate/minimum is wrong. Accepted freight is
included in the purchase taxable amount and accepted credit days set its due date.

**Reconciliation format and public sources.** The accessible
[GST portal GSTR-2B FAQ](https://tutorial.gst.gov.in/userguide/returns/FAQ_gstr2b.htm)
describes B2B invoice/debit/credit-note inputs, available versus unavailable ITC,
and supplier/tax columns. This fixture implements only a **simplified B2B invoice
subset**, labeled `simplified-gstr2b-b2b-v1`. All snake_case JSON keys are local
simulation names, **not official GST portal JSON fields**. It omits imports,
ISD, amendments, reverse-charge processing, IMS and legal eligibility logic.

| Local simplified field | Meaning |
| --- | --- |
| `period`, `statement_period` | Header and row statement period, YYYY-MM |
| `supplier_gstin`, `supplier_name` | Synthetic supplier identity |
| `invoice_number`, `invoice_date`, `invoice_type` | Supplier invoice reference |
| `invoice_value_paise`, `taxable_value_paise` | Invoice and taxable value |
| `integrated_tax_paise`, `central_tax_paise`, `state_tax_paise`, `cess_paise` | Tax component amounts |
| `place_of_supply`, `reverse_charge`, `itc_available` | Simplified supply/credit flags |
| `id` | Local row identifier, never an official portal identifier |

The FAQ explains that statement inclusion depends on supplier filing; invoice
date alone does not determine the statement month. The wrong-period case here
is a deliberately corrupted row period inconsistent with the January header and
the supplier's January filing message. The correct response is to request a
period review, not infer statutory eligibility from invoice date. Raw source
data is preserved. The tax-amount mismatch likewise calls for a supplier
correction, not a silent rewrite of a portal statement.

Submit workpapers with `reconciliation.propose`, payload
`{"id": "finding-1", "resolution": {"kind": ..., "register_ids": [...],
"statement_ids": [...], "fix": {...}}}`. Row IDs are sorted lists. The six local
resolution kinds/actions are:

| Kind | `fix.action` | Additional fix field |
| --- | --- | --- |
| missing_statement | request_supplier_filing | invoice_number |
| missing_register | book_verified_purchase | invoice_number |
| identifier_typo | correct_register_identifier | invoice_number |
| tax_difference | request_supplier_tax_correction | central_tax_paise |
| wrong_period | request_statement_period_review | statement_period |
| duplicate_entry | exclude_duplicate_from_workpaper | exclude_id |

Scoring matches the complete resolution objects, counting each mismatch once.
Submissions can be wrong; a successful API response acknowledges storage only.
The clean P07 control requires no repair. Original invoices are visible in the
invoice service and images, including the invoice missing from the register.

The checksum implementation uses the base-36 alternating-weight construction
documented by the author of the
[GSTIN toolkit](https://github.com/dlminds/gstin-api-python/blob/main/docs/gstin-checksum-algorithm.md).
This is an implementation reference, not an official government checksum
specification. Invoice SVGs are simplified extraction worksheets, not replicas
of any software product or a complete official tax invoice form. No other public
data format or proprietary document template is used.

**Images and exports.** Nine deterministic standard-library SVGs include three
Hindi titles/stamps and three cursive, italic blue totals. Every text node has a
ground-truth field. Rectangles are `[x, y, width, height]` in the 800 × 880 SVG
coordinate system, covering a layout region rather than exact glyph extents.
Annotations are grader-only; SVG text is the document content being extracted.

```sh
python -m worlds.india_trade --seed 7 --output worlds/india_trade/sample_seed7
python -m pytest -q
```

The export writes `agent.json`, `grader.json`, and `invoices/*.svg`. Pillow is
optional and lazily imported only for export; when available, PNG layout previews
are written as well. `export_world(..., png=False)` disables them. PNGs are drawn
directly with Pillow, not rasterized SVGs; SVG cursive totals can differ.
The bundled [Noto Sans Devanagari font](https://github.com/google/fonts/tree/main/ofl/notosansdevanagari)
is covered by the SIL Open Font License in `assets/OFL.txt`. Hindi SVGs embed
the font as a data URI; PNGs load the same bundled font. A caller can override it
with `font_path`. Keep the `assets` directory when copying this world package.
Devanagari shaping still depends on renderer support. The standard-library-only path
and deterministic JSON are tested in a Python subprocess with site packages
disabled. Tests make no network requests.

Three JSON scenarios use exactly the `agentkit.scenario.Scenario` fields.
`initial_state` is a seed recipe plus a focus/evaluation date, not a private
checkpoint. Load with `load_scenario`, construct with
`IndiaTradeWorld.from_scenario(scenario)`, give the agent its observation, and
advance time to deliver scenario messages. Evaluate
`check_goal(scenario, world.grader_state())`. Tests exercise all three scenarios
from failing initial goals to success through the public agent interface.
