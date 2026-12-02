# All 19 PRs, plan and test choice only (`--dry-tests`, no SIE, 2026-12-02)

Advisories are today's OSV data, so a later fix may exist than the one the real PR used (5 upgrades target a newer
version than the PR did; the replay with advisories as of each PR is `t2/results/replay_dry_prefect.txt`).
Decisions: 15 upgrade, 4 stop (sent to a person). Test choice for the upgrades: 1 fixed command (pydantic-settings),
2 by "tests importing top-ranked users of the package" (both urllib3 PRs: `tests/test_tasks.py`, `test_assets.py`,
`test_task_worker.py` through `src/prefect/tasks.py`), 12 fall back to an import-and-version check because nothing in
prefect's own code names the package (it arrives through another dependency).
