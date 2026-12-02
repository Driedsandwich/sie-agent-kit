# urllib3 (PR 23245), end to end with SIE on (2026-12-02, real prefect)

Upgraded to 2.8.0, the version of the real PR, after 473 tests passed on the candidate lock.

Read this carefully: nothing in prefect's own code imports urllib3. Exactly one own-code chunk names it (a docstring
in `src/prefect/tasks.py`), so the SIE reranker had a single candidate and ranked nothing (`evidence_info.candidates:
1`). No test imports urllib3 either, so the tests that import `prefect.tasks` were run (`tests/test_tasks.py`,
`test_assets.py`, `test_task_worker.py`). The same three tests are chosen without SIE
(`../all19_dry_2026-12-02/23245-urllib3.json`). These tests show that prefect still works with urllib3 2.8.0; they are
not aimed at urllib3.
