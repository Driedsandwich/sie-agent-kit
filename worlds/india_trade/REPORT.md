# Implementation report

Implemented a live, seeded India trade world with seven mock-kit services,
credit terms and limits, unit conversions, balanced immutable ledger vouchers,
three-language chat, partial payments and bounced cheques, returns, conditional
counterparty responses, purchase reconciliation, annotated invoice images and
three executable scenarios. The shared kit and all files outside
`worlds/india_trade/` and `tests/india_trade/` are unchanged.

The supplied source directories can be overlaid onto the original repository.
`sample_seed7/` contains an agent observation, a **grader-only** full checkpoint,
nine SVG invoices and nine optional Pillow PNG previews. The font and its license
are included in `assets/`. Do not expose the source fixtures, grader checkpoint,
ground truth or controller to an evaluated agent; use `world.agent()`.

Validation: **224 passed, 8 xfailed** for the full repository suite. The India
trade tests contribute **50 passed**; the eight expected failures are existing
commerce bug reproductions. Checks cover deterministic generation across seeds
and hash-randomized processes, all manifest/annotation counts, standard-library
execution without site packages, dry-run purity, idempotency and duplicate
events, hidden-state isolation, behavioral reactions, accounting, all six
reconciliation defects, and all three scenario goals. Tests perform no networking.

Two calls to `generate(7)` produced identical JSON SHA256:

```text
4c6547755ae0e194a24a95a8efc0b0b3a5e496b0f551f84102f208e483923880
```

Serialization: `json.dumps(value, sort_keys=True, ensure_ascii=False,
allow_nan=False).encode("utf-8")`. The JSON includes all SVG strings, including
embedded Hindi fonts. SVG files were also compared byte for byte. PNGs are
optional previews and are outside the canonical checkpoint/hash.

| Seeded kind, seed 7 | Count |
| --- | ---: |
| Counterparties | 10 |
| Orders | 25 |
| Invoices | 25 |
| Payment instruments | 7 |
| Settled payments / bounced cheques | 6 / 1 |
| Returns | 2 |
| Ledger vouchers | 33 |
| Chat messages | 40 |
| Promises | 11 |
| Kept / broken promises | 6 / 5 |
| Disputes | 5 |
| Relationship contexts with recommended actions | 10 |
| Reconciliation mismatches | 6 |
| Invoice documents | 9 |
| Annotated invoice fields | 138 |
| Hindi / stamped / handwritten-total documents | 3 / 3 / 3 |
| Scenarios | 3 |

Format scope and uncertainties: the accessible
[GST portal FAQ](https://tutorial.gst.gov.in/userguide/returns/FAQ_gstr2b.htm)
supports the B2B/ITC/tax breakdown used here. The fixture is explicitly a
**simplified** statement, not an official portal JSON schema or a tax eligibility
engine. The exact portal export schema was not asserted. Checksum arithmetic
follows the cited toolkit author's implementation documentation, rather than a
government algorithm specification. Reconciliation grades correction workpapers
and preserves source data; it does not file or amend returns. Chat actions use
explicit intents rather than infer intent from unrestricted text. Bounding boxes
are layout regions; cursive rendering and Hindi shaping can vary by renderer.

See [README.md](README.md) for APIs, action schemas, public format/font citations,
privacy boundaries, scenario loading, and export instructions.
