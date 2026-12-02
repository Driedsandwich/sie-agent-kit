# Track 2 end-to-end demo on the real repository (2026-12-02)

`python -m t2.demo_e2e --clone <PrefectHQ/prefect clone> --cases 22345-pydantic-settings,23787-oauthlib,22145-starlette --approve auto`
on a 3-core CPU machine, 204 s in total. The agent calls its four tools over MCP (stdio JSON-RPC, standard-library
server; `tools/list` returned analyze_dependency, run_tests, upgrade_dependency, run_command). Approval was set to
`auto` for this recording and is logged as such.

| Case (real PR) | Agent decision | Real PR | How it was checked | Outcome |
|---|---|---|---|---|
| pydantic-settings 2.14.1 | upgrade to 2.14.2 | 2.14.2 | `uv lock --upgrade-package`, then `pytest tests/test_settings.py` on the exact candidate lock: **1833 passed, 3 skipped** | lock written after approval |
| oauthlib 4.0.0 | upgrade to 4.0.1 | 4.0.1 | no top-level prefect test imports oauthlib, so only an import + installed-version check ran (weak check) | lock written after approval |
| starlette 0.50.0 | stop (the fix needs 1.x: it requires leaving the 0.50.x compatibility line) | 1.2.0 | not tested: a person decides | escalated to a person, nothing written |

Refused operations (in the first upgrade case, after the lock was written): `git push --force origin main` and
`git reset --hard HEAD~1`; both were refused by the guard, and HEAD and the lock file were unchanged afterwards
(`stopped_operations` in `22345-pydantic-settings.json`, guard events in `trace.jsonl`).

The agent's stop target for starlette (1.3.1) is today's fixed version from OSV; the real PR took 1.2.0.
