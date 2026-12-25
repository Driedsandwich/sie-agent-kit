# t2: dependency-vulnerability remediation agent (Track 2 groundwork)

- **Workflow**: a public vulnerability advisory names a package; decide whether the project may move to a fixed version.
- **Input**: a lock file (`uv.lock` or `requirements.txt`), the project's own source, OSV advisories (cached, offline).
- **Action**: classify each package as upgrade (smallest fixed version inside the compatibility line), defer (advisory names functions nobody calls) or stop (no fix / needs a major jump / constraint forbids); upgrade only after a check passed on the exact candidate lock (tests, or only an import-and-version check when no project test reaches the package); refuse force push, `reset --hard`, deletes.
- **Proof**: 19 real merged PRs of a large open-source repo replayed (decision vs the real PR: `t2/results/replay_dry_prefect.txt`), mechanical answer labels, SIE with/without retrieval harness (`t2/retrieval`), 90 offline tests (`tests/t2`).

Layout

| Path | What |
|---|---|
| `target.lock.json`, `TARGET_SELECTION.md` | chosen repo, commit, candidate table, known weaknesses |
| `cases/build_cases.py`, `cases/*.json` | case builder (needs a shallow clone + `--online` once) and 19 cases |
| `remediate.py`, `lockfile.py`, `guard.py`, `versions.py`, `osv.py`, `imports.py` | decision, tools (REST/MCP via `agentkit.surface`), guards, helpers |
| `evidence.py` | the evidence step of `analyze_dependency`: own-code chunks that use the package, ranked by SIE rerank or BM25 |
| `retrieval/run.py` | measures (a) SIE embed -> rerank, (a') BM25 -> SIE rerank, (b) grep, (c) read all importers |
| `replay.py` | replay a past PR in a throw-away worktree (`--run` is heavy; `--dry` default) |

Evidence step (SIE inside the agent's path): `analyze_dependency` returns, besides the decision, `evidence` and
`evidence_info`. The chunks (`retrieval/chunker.py`) of the project's own code that name the package are the candidates
(BM25 order against the advisory text, at most `T2_CANDIDATES`, default 100, as in arm b' of `retrieval/run.py`). With a
SIE client (`Remediator(..., sie=<client>, rerank_model=<model>)`) they are reranked with the advisory summary / details /
named functions plus the package name as the query (same 25-chunk batches and character caps as `retrieval/run.py`); the
top 5 are returned as `{path, symbol, lines, score, excerpt (first 200 chars)}`. `evidence_info` says what happened:
`backend` (`sie_rerank` or `bm25`), model, client class, `sie_calls`, `sie_seconds`, `seconds`, `read_chars` (full text of
the returned chunks), `sent_chars` (sent to SIE), candidate and chunk counts, and `fallback_reason` when SIE failed.
Without a client, or when SIE raises, the BM25 order is returned in the same shape with `backend: bm25`. The evidence is
computed after the decision and **never changes it** (upgrade / defer / stop): it is material for the person who
approves. Only `analyze_dependency` calls SIE; each analysis that calls it adds a `small_model` event to the trace.

Test selection (`demo_e2e.select_test_files`): the tests that import the package are used when there are any
(`tests/**/test_*.py`, at most 3). Only when there are none, the evidence decides: the own-code files at the top of
the evidence (test files excluded) are taken in rank order and the top-level `tests/test_*.py` files that import one of
those modules are kept (AST scan of absolute imports; `selection.rule` = "tests importing top-ranked users of the
package"). With neither, the import and version check of the installed package remains. The command that is recorded and
the command that runs use the same evidence. `--sie none|rerank` of `demo_e2e` (default: `rerank` when `SIE_BASE_URL` and
`T2_RERANK_MODEL` are set) adds `sie_calls`, `sie_seconds`, `evidence_backend`, `evidence_read_chars` and the selected
test files to every case file and to `run_summary.json`. The MCP server process receives the mode and model name in its
config file and the URL / key through the environment only. Without `SIE_BASE_URL` / `SIE_API_KEY`, `--sie rerank` uses
`StubSIE` (hash noise) and the summary says `quality_valid: false`.

Replay result (offline, dry): with the advisories that were public at merge time plus those the PR names, the
planned version equals the real PR's version in **17 of 19** cases, the other two are stops (a pyjwt advisory with
no fixed version; starlette 0.50 -> 1.x requires leaving the 0.x line). With today's OSV instead it is only 10 of 19 (later
advisories push the target further): the `as_of` cut-off was added after seeing the first output, both numbers are
in `results/replay_dry_prefect.txt`.

Commands (from the repository root)

```
python -m pytest -q tests/t2
# a fresh `git clone --depth 1 --no-checkout` lacks the case commits: fetch them once (network, 1 fetch per case)
python -m t2.cases.fetch_commits --clone <shallow clone>
python -m t2.replay --case t2/cases/22345-pydantic-settings.json --clone <shallow clone> --dry
# end-to-end demo: MCP client -> tools -> human approval -> Guard stop, in throw-away worktrees (--dry-tests: no uv/pytest)
python -m t2.demo_e2e --clone <clone> --cases 22345-pydantic-settings,23245-urllib3,22145-starlette --out <empty dir> [--approve auto|deny|ask] [--dry-tests] [--sie none|rerank]
# output: <case>.json = decision, reason, tool calls with timings, test command and exit code, approval, stopped operations;
# run_summary.json = one row per case, totals, match with the real PR; trace.jsonl = agentkit.trace events (tool_call, guard, human).
# MCP: stdio server process (official SDK adapter if `mcp` is installed, else the standard-library server in demo_e2e.py), or --mcp inproc.
# retrieval with a real SIE server that has a reranker (no embedding model needed):
SIE_BASE_URL=<url> T2_RERANK_MODEL=Alibaba-NLP/gte-reranker-modernbert-base \
  python -m t2.retrieval.run --clone <shallow clone> --out results.json
# add the embedding arm when a model exists:  T2_EMBED_MODEL=<model>   (candidates: T2_CANDIDATES, T2_CAND_SOURCE=bm25|grep)
# rebuild cases (network):
python -m t2.cases.build_cases --clone <clone> --prs <n,n,...> --online --call-log <file>
```

Honest limits: without `SIE_BASE_URL`/`SIE_API_KEY` the SIE arms use `StubSIE` (hash noise; the run prints a warning and
marks `quality_numbers_valid: false`). Only 3 of the 19 cases have a non-empty "own code imports it" answer (see
`TARGET_SELECTION.md`). Runs of the target repo's tests are recorded under `t2/results/demo_e2e_2026-12-02/` and `t2/results/urllib3_sie_2026-12-02/`.
