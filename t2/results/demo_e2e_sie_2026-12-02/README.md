# Track 2 end to end, with and without SIE (2026-12-02, real PrefectHQ/prefect, 3-core CPU)

Same three PRs, same commands, `--approve auto`; only `--sie` differs. `analyze_dependency` returns the project's own
code that uses the vulnerable package (test files excluded), as evidence a person reads before approving. With SIE
the candidates are reranked by `Alibaba-NLP/gte-reranker-modernbert-base` against the advisory text; without SIE
they stay in BM25 order. The evidence never changes the decision.

| | with SIE (`rerank/`) | without SIE (`none/`) |
|---|---|---|
| decisions | upgrade 2.14.2, upgrade 4.0.1, stop (same as the real PRs' versions for the two upgrades) | identical |
| SIE calls / SIE time | 4 calls, 239 s | 0 |
| whole run | 470 s | 229 s |
| pydantic-settings: top-5 evidence | settings model modules (import headers), 1,060 characters | `settings/__init__.py`, `sources.py`, `base.py` ..., 6,985 characters |
| starlette: first evidence item | `src/prefect/_internal/compatibility/starlette.py` (prefect's own starlette compatibility layer) | `src/prefect/server/api/validation.py` |
| oauthlib | no own code mentions oauthlib (it comes in through another package): no candidates, no SIE call | same |

What this shows: SIE runs inside the agent's path; its evidence is shorter for pydantic-settings only (starlette: about the same length) and costs about twice the run time on CPU; on three cases it is not
shown to be better or worse than BM25 for a reviewer. The SIE call is visible in `trace.jsonl`
(`kind=small_model`, `task=evidence_rerank`) and in `run_summary.json` (`sie_calls`, `sie_seconds`).
