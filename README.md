# sie-agent-kit

Two agents built for the Infer-a-thon (Superlinked x GeekRoom), on a shared kit that lets small open models served by
SIE do most of the work and calls a large LLM only where a measured rule says so. Every decision leaves a trace.

Superlinked has permission to republish this project as an example.

## Track 1 — payments in for a small Indian wholesaler (`t1/`)

- **Workflow**: a customer sends "I paid" / "I will pay" / a bank statement on WhatsApp; the shop must match it to the
  right customer and invoice, decide what to do, and answer in the customer's language without promising money it
  has not approved.
- **Input**: text, voice notes, payment screenshots and PDF statements, in English, Hinglish (Latin script) and Hindi
  (Devanagari); a receivables ledger with history (promises, reminders sent, family events).
- **Action**: transcribe (SIE: Whisper, LightOnOCR) → extract (fixed readers → SIE GLiNER → LLM, each only if the
  previous one is not sure) → match the payer (lexical + SIE reranker; asks back instead of guessing) → decide by
  written rules with history → draft the reply with the LLM → three guard layers (fixed checks, SIE GLiClass,
  decision consistency) on every outgoing message → money-moving replies wait for the owner.
- **Proof**: 5 cases end to end on real services (`t1/results/live_2026-12-02/`: 4 of 5 met their expected outcome,
  the fifth is a safe reply held for review by a conservative guard); 13 of 13 amounts read from the synthetic voice,
  photo and PDF files that were also used to fix speech-recognition spellings (`t1/results/MEDIA_2026-12-02.json`);
  on voice notes never used for tuning, 3 of 6 amounts before those fixes and 3 of 6 on a second set written after
  them (`t1/results/HELDOUT_VOICE_R*_2026-12-02.json`); guard measured on a held-out set (54 messages: 4 misses,
  4 false blocks; rules alone missed 21). Screen: `viewer/t1_desk.html`.
- **Known limits**: Whisper writes some spoken amounts as decimals ("2750" read as 27.50) and once stopped after the
  first word. A wrong amount in a payment notice does not match the invoice, so it is held for the owner; a wrong
  amount in a promise to pay would be recorded as said. Voice notes are synthetic (Kokoro), not recorded people.

## Track 2 — dependency-vulnerability fixes on a real repository (`t2/`)

- **Workflow**: a public advisory names a dependency of PrefectHQ/prefect (742,540 lines of Python at the clone used); decide whether
  to upgrade, defer or stop, and only change the lock file when tests pass on exactly that lock.
- **Input**: the repository at the parent commit of 19 real merged security-upgrade PRs, its `uv.lock`, OSV advisories.
- **Action**: four tools over MCP (`analyze_dependency`, `run_tests`, `upgrade_dependency`, `run_command`);
  `upgrade_dependency` returns a diff and preconditions first, a person approves, the lock is written only for the
  tested candidate; force push, `reset --hard` and deletes are refused and logged.
- **Proof** (real PrefectHQ/prefect, 3-core CPU, all under `t2/results/`):
  - urllib3 (`urllib3_sie_2026-12-02/`): SIE ranks `src/prefect/tasks.py` lines 191-210 as the own code that uses
    urllib3; no test imports urllib3, so the tests that import that module are chosen; **473 tests passed** on the
    candidate lock; upgraded to 2.8.0, the same version as the real PR.
  - pydantic-settings (`demo_e2e_2026-12-02/`): upgraded to 2.14.2 as in the real PR, **1833 tests passed**;
    force push and `reset --hard` refused with HEAD and lock unchanged.
  - starlette: the fix (0.50.0 → 1.3.1) leaves the 0.50.x line in use, so the agent stops and sends it to a person; nothing is written.
  - a person says no (`deny_2026-12-02/`): same tests pass, nothing is written (lock hash unchanged).
  - with and without SIE on the same PRs (`demo_e2e_sie_2026-12-02/`): same decisions; SIE picks shorter, more
    specific evidence (starlette: prefect's own starlette compatibility module first).
  - all 19 PRs, plan only: replayed with the advisories known at each PR, the planned version equals the real PR in
    17 (`replay_dry_prefect.txt`); with today's advisories, 15 upgrades and 4 stops (`all19_dry_2026-12-02/`).
- **Known limits**: for 12 of the 15 upgrades nothing in prefect's own code names the package (it comes in through
  another dependency), so the check falls back to an import-and-version test (e.g. oauthlib in
  `demo_e2e_2026-12-02/`). Three PRs end to end is a small sample.

### With and without SIE (Track 2 retrieval: which code uses the vulnerable package)

3 PRs whose answer is non-empty, same candidate chunks for every arm (`t2/results/retrieval_2026-12-02/`, CPU):

| Arm | success@5 | recall@10 | MRR | characters read |
|---|---|---|---|---|
| No SIE: grep chunks in BM25 order | 1.0 | 0.19 | 1.00 | 16,479 |
| SIE `gte-reranker-modernbert-base` | 1.0 | 0.25 | 0.33 | 6,989 |
| SIE `jina-reranker-v2-base-multilingual` | 1.0 | 0.24 | 0.78 | 5,570 |
| Read every importing file | — | — | — | 657,294 |

With SIE the agent reads about a third of the text with slightly higher recall; the first hit is better without it on
these three cases. Three cases decide nothing; the table is reported as measured.

## What already exists

**Track 1.** The closest product we found is [GetPaidly](https://getpaidly.com/) (India, for small traders and
wholesalers). Its page describes payment reminders over the official WhatsApp Business API, buyers uploading a
payment screenshot that AI checks for amount, UTR and recipient before marking the invoice paid, and replies in
Hindi, Hinglish and other languages. What this agent handles that the page does not describe: the customer's own
voice notes and PDF statements as proof of payment; asking the customer back when the payer is not clear instead of
picking one; rules from the customer's history before any reminder (a promised date, two reminders already sent →
a person follows up, bereavement → no reminder); a guard model on every outgoing message; replies that commit money
held for the owner; a structured record and a decision trace for every item. Nearby: Cashfree's
[Relay](https://www.cashfree.com/blog/ai-superagent-that-runs-smb-payment-operations/) runs SMB payment operations
and asks before money moves or a customer is contacted, working from transaction records rather than from what
customers send; ledger apps such as [OkCredit](https://okcredit.in/payment-reminder-app) send WhatsApp reminders
with a UPI link.

**Track 2.** The closest product is
[Dependabot security updates](https://docs.github.com/en/code-security/concepts/supply-chain-security/about-dependabot-security-updates):
it opens a pull request that bumps a vulnerable dependency and can show a compatibility score computed from CI runs of
the same update in other public repositories. What this agent adds: a decision per advisory (upgrade; defer when the
advisory names functions this code never uses; stop and ask a person when the fix leaves the version line in use),
the project's own tests run on the exact candidate lock before anything is written, a person's approval before the
write, and destructive git operations refused and logged.

## How this repository was built

Commits up to `d5145cb` (2026-11-21) are the reusable kit made before the problem statements were published:
trace, evidence, cascade, SIE client, mock services, synthetic worlds. Everything task-specific starts at `c04d045`
(2026-12-02). Synthetic data only; no real customer, payment or person.

## Kit layout


| Path | What it is |
|---|---|
| `agentkit/trace.py` | Append-only decision trace (one event per rule / model / tool decision) |
| `agentkit/evidence.py` | Provenance for every extracted value (source, location, confirmed vs inferred) |
| `agentkit/scenario.py` | Immutable evaluation scenarios (initial state, goal predicates, forbidden actions, injected events) |
| `agentkit/cascade.py` | "Small model first, escalate only when needed" decision ladder |
| `agentkit/sie.py` | Thin client over SIE (local server or SIE Serverless) plus a deterministic stub for tests |
| `agentkit/compare.py` | Runs several variants (rules only / large LLM only / cascade) on the same scenarios and seeds |
| `agentkit/mockkit/` | Shared parts for mock services: versioned state, event history, approvals, idempotency keys, fault injection, accelerated clock |
| `agentkit/surface/` | Exposes the same tools to people and to other agents (REST and MCP); write tools support `dry_run` |
| `worlds/` | Seeded synthetic worlds with ground truth (mock business systems, sample documents, seeded faults) |
| `measure/` | Fixed labeled sets and a harness that measures each SIE capability (speed and quality) |

## Run the tests

```
python -m pip install pytest   # optional extras: pillow (PNG invoices), mcp (MCP server tests)
python -m pytest -q
python examples/core_demo.py --seed 7
```

## Principles

- Deterministic: the same seed produces the same world, the same scenario, and the same comparison table.
- No network in tests: SIE calls go through `StubSIE` unless `SIE_BASE_URL` / `SIE_API_KEY` are set.
- Keys come only from environment variables and are never written to logs, traces, or files.
- Scenarios are frozen and fingerprinted; the agent under test cannot edit its own grading.
