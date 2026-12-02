# t2: dependency-vulnerability remediation agent (Track 2 groundwork)

- **Workflow**: a public vulnerability advisory names a package; decide whether the project may move to a fixed version.
- **Input**: a lock file (`uv.lock` or `requirements.txt`), the project's own source, OSV advisories (cached, offline).
- **Action**: classify each package as upgrade (smallest fixed version inside the compatibility line), defer (advisory names functions nobody calls) or stop (no fix / needs a major jump / constraint forbids); upgrade only after tests passed on the exact candidate lock; refuse force push, `reset --hard`, deletes.
- **Proof**: 19 real merged PRs of a large open-source repo replayed (decision vs the real PR: `t2/results/replay_dry_prefect.txt`), mechanical answer labels, SIE with/without retrieval harness (`t2/retrieval`), 48 offline tests.

Layout

| Path | What |
|---|---|
| `target.lock.json`, `TARGET_SELECTION.md` | chosen repo, commit, candidate table, known weaknesses |
| `cases/build_cases.py`, `cases/*.json` | case builder (needs a shallow clone + `--online` once) and 19 cases |
| `remediate.py`, `lockfile.py`, `guard.py`, `versions.py`, `osv.py`, `imports.py` | decision, tools (REST/MCP via `agentkit.surface`), guards, helpers |
| `retrieval/run.py` | measures (a) SIE embed -> rerank, (a') BM25 -> SIE rerank, (b) grep, (c) read all importers |
| `replay.py` | replay a past PR in a throw-away worktree (`--run` is heavy; `--dry` default) |

Replay result (offline, dry): with the advisories that were public at merge time plus those the PR names, the
planned version equals the real PR's version in **17 of 19** cases, the other two are stops (a pyjwt advisory with
no fixed version; starlette 0.50 -> 1.x leaves the 0.x line). With today's OSV instead it is only 10 of 19 (later
advisories push the target further): the `as_of` cut-off was added after seeing the first output, both numbers are
in `results/replay_dry_prefect.txt`.

Commands (from the repository root; `t2` is not in `pyproject.toml`'s package list yet, add `"t2*"` to `include` if you install it)

```
python -m pytest -q tests/t2
# a fresh `git clone --depth 1 --no-checkout` lacks the case commits: fetch them once (network, 1 fetch per case)
python -m t2.cases.fetch_commits --clone <shallow clone>
python -m t2.replay --case t2/cases/22345-pydantic-settings.json --clone <shallow clone> --dry
# end-to-end demo: MCP client -> tools -> human approval -> Guard stop, in throw-away worktrees (--dry-tests: no uv/pytest)
python -m t2.demo_e2e --clone <clone> --cases 22345-pydantic-settings,23787-oauthlib,22145-starlette --out <empty dir> [--approve auto|deny|ask] [--dry-tests]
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
`TARGET_SELECTION.md`). Tests of the target repo were not run on this machine.
