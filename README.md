# sie-agent-kit — two Infer-a-thon agents on SIE

## Track 1 — payments in for a small Indian wholesaler (`t1/`)

- **Workflow**: the owner or a clerk of a small wholesale shop. Today they read customers' WhatsApp messages ("I
  paid", "I will pay", a screenshot, a voice note, a bank statement) by hand, find the customer and the invoice in the
  ledger, and reply.
- **Input**: text, voice notes, payment screenshots and PDF statements, in English, Hinglish (Latin script) and Hindi
  (Devanagari); a receivables ledger with history (promises, reminders sent, family events).
- **Action**: transcribe (SIE: Whisper, LightOnOCR) → extract (fixed readers first; SIE GLiNER and then the LLM only
  when the fixed readers are not sure) → match the payer (lexical + SIE reranker; asks back instead of guessing) →
  decide by written rules with history → draft the reply with the LLM → three guard layers (fixed checks, SIE
  GLiClass, decision consistency) on every outgoing message → replies that commit money wait for the owner.
- **Proof**: 5 cases end to end on real services (`t1/results/live_2026-12-02/`): 4 of 5 met their expected outcome on
  the second run, after fixes found in the first run on the same five cases (3 of 5); the fifth is a safe reply held
  for review by a conservative guard.

## Track 2 — dependency-vulnerability fixes on a real repository (`t2/`)

- **Workflow**: a maintainer of PrefectHQ/prefect. Today a bot or an advisory says a pinned dependency is vulnerable,
  and a person decides whether to upgrade, bumps the lock file, and relies on CI and review.
- **Input**: the repository (742,540 lines of Python at the clone's head, tests and blank lines included) at the
  parent commit of 19 real merged security-upgrade PRs, its `uv.lock`, OSV advisories.
- **Action**: four tools over MCP (`analyze_dependency`, `run_tests`, `upgrade_dependency`, `run_command`):
  upgrade / defer / stop per advisory, the project's own tests on the exact candidate lock, a diff and preconditions
  shown for approval, then the lock written; force push, `reset --hard` and deletes are refused and logged.
- **Proof**: 4 real PRs end to end (`t2/results/`): pydantic-settings and urllib3 upgraded to the real PRs' versions
  with the project's tests passing (1833 and 473 passed), oauthlib upgraded with an import-and-version check only,
  starlette stopped and sent to a person; a second pydantic-settings run with the approval denied wrote nothing;
  force push and `reset --hard` refused with HEAD and lock unchanged.

Superlinked has permission to republish this project as an example.

Both agents share a kit that lets small open models served by SIE do most of the work and calls a large LLM only
where a rule says so. Every decision leaves a trace.

## Track 1 details

- 13 of 13 amounts were read from the synthetic voice, photo and PDF files in `tests/t1/media`, which were also used
  to fix speech-recognition spellings (`t1/results/MEDIA_2026-12-02.json`). On voice notes never used for tuning: 3 of
  6 amounts before those fixes and 3 of 6 on a second set written after them (`t1/results/HELDOUT_VOICE_R*`; the
  audio is in `tests/t1/media_heldout/` and rebuilt by `python -m t1.make_heldout_voice --set 1|2`).
- Guard model (SIE GLiClass): thresholds were chosen on 38 dev messages; on 54 other messages the combined guard
  missed 4 unsafe replies and blocked 4 safe ones (rules alone missed 21). Two candidate models tied on the dev set and
  the held-out count decided between them, so these 54 messages are not fully held out
  (`t1/results/GUARD_MODELS_2026-12-02.*`).
- In the five live cases the fixed readers were sure every time, so SIE GLiNER and the LLM extraction were not
  called; the LLM wrote the five replies. Screen for the run: `viewer/t1_desk.html`.
- **Known limits**: Whisper writes some spoken amounts as decimals ("2750" as 27.50) and once stopped after the first
  word. A wrong amount in a payment notice does not match the invoice, so it is held for the owner; a wrong amount in a
  promise to pay would be recorded as said. Voice notes are synthetic (Kokoro), not recorded people.

## Track 2 details

Real PrefectHQ/prefect on a 3-core CPU; every result is under `t2/results/`.

- pydantic-settings (`demo_e2e_2026-12-02/`): upgraded to 2.14.2 as in the real PR, 1833 tests passed on the candidate
  lock; force push and `reset --hard` refused with HEAD and lock unchanged.
- urllib3 (`urllib3_sie_2026-12-02/`): no test and no module imports urllib3; one own-code chunk names it (a docstring
  in `src/prefect/tasks.py`), so the tests that import that module were run (473 passed) and the lock went to 2.8.0,
  the version of the real PR. These tests are not aimed at urllib3; the same tests are chosen without SIE.
- starlette: the fix (0.50.0 → 1.3.1) requires leaving the 0.50.x compatibility line, a major-version jump, so the
  agent stops and sends it to a person; nothing is written.
- a person says no (`deny_2026-12-02/`): the tests pass, nothing is written (lock hash unchanged).
- Approvals in these recordings come from `--approve auto` and `--approve deny` standing in for a person;
  `--approve ask` asks at the terminal.
- all 19 PRs, plan only: replayed with the advisories known at merge time plus those the PR names, the planned version
  equals the real PR in 17 (`replay_dry_prefect.txt`); with today's advisories, 15 upgrades and 4 stops
  (`all19_dry_2026-12-02/`).
- What the agent may run: `python`, `python3`, `pytest`, `uv` (the guard refuses the rest); it writes only the lock
  file and its backup. `run_command` has no runner connected in these recordings, so it only refuses or reports.
- **Known limits**: for 12 of the 15 upgrades nothing in prefect's own code names the package (it comes in through
  another dependency), so the check falls back to an import-and-version test (e.g. oauthlib in `demo_e2e_2026-12-02/`).
  "Defer" (the advisory names functions this code never calls) is tested on synthetic cases only: none of the 56 real
  advisories named such functions. Four PRs end to end is a small sample.

### With and without SIE (Track 2)

Inside the agent, `analyze_dependency` ranks the project's own code that uses the package with the SIE reranker
(`gte-reranker-modernbert-base`), as the evidence a person reads before approving. Same three PRs, with and without
SIE (`t2/results/demo_e2e_sie_2026-12-02/`): the decisions are the same; with SIE, starlette's first item is prefect's
own starlette compatibility module, pydantic-settings' five items are 1,060 characters instead of 6,985 (starlette:
8,375 vs 8,959); the run takes 470 s instead of 229 s.

The same question measured on its own (which files import the vulnerable package; 3 PRs, same candidate chunks for
every arm, `t2/results/retrieval_2026-12-02/`, CPU):

| Arm | success@5 | recall@5 | recall@10 | MRR | characters read | seconds |
|---|---|---|---|---|---|---|
| No SIE: grep chunks in BM25 order | 1.0 | 0.10 | 0.19 | 1.00 | 16,479 | 0.4 |
| No SIE: grep files by match count | 1.0 | 0.11 | 0.37 | 0.83 | 176,204 | 0.3 |
| SIE `gte-reranker-modernbert-base` | 1.0 | 0.08 | 0.25 | 0.33 | 6,989 | 167 |
| SIE `jina-reranker-v2-base-multilingual` | 1.0 | 0.11 | 0.24 | 0.78 | 5,570 | 1,295 |
| Read every importing file | — | — | — | — | 657,294 | 0.2 |

With SIE the agent reads 34-42% of the text of the BM25 chunk arm, with higher recall@10, recall@5 lower (gte) or slightly
higher (jina), a worse first hit, at a large time cost on CPU. Three cases decide nothing; the table is reported as measured.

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
the same update in other public repositories. What this agent adds: a decision per advisory (upgrade; stop and ask a
person when the fix requires leaving the version line in use; defer when the advisory names functions this code never
calls, so far tested on synthetic cases only), the project's own tests run on the exact candidate lock before anything
is written, an approval step before the write, and destructive git operations refused and logged.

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
