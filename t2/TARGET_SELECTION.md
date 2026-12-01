# Target repository selection (measured 2026-12-02)

Conditions: public, OSI licence, Python-primary, >= 50k lines of own Python, pinned-dependency file,
>= 5 merged PRs that raised a dependency for a named advisory (GHSA/CVE), tests expected to run on CPU
without Docker/external services in <= 10 min.

## Three candidates

| | PrefectHQ/prefect (chosen) | apache/superset | saleor/saleor |
|---|---|---|---|
| Licence | Apache-2.0 | Apache-2.0 | BSD-3-Clause |
| Python bytes (GitHub languages API) | 25,827,677 (of 32.5 M listed) | 44,518,807 | 27,262,792 |
| Own `.py` lines | **742,540** counted in a shallow clone (`git grep -c ''`; src 411,753, tests 320,147; 1,876 files) | not counted (API bytes only, ~1.3 M lines if 35 B/line) | not counted (API bytes only) |
| Pin file | `uv.lock` (359 packages) | `requirements/*.txt` (not opened) | `uv.lock` (named in PR titles; not opened) |
| Merged PRs with GHSA in body (search API) | 65 (all kinds); 19 usable as Python lock bumps naming an advisory (this kit's cases) | 101 (all kinds; >= 6 Python bumps by title: pydantic, pyjwt, msgpack, flask, python-ldap, fastmcp) | 9 (about 7 Python by title) |
| Tests without services | **not verified** (own docs say SQLite default; nothing was run here) | **not verified** | **not verified** |
| Repo size (API, full history) | 258 MB (shallow clone used here: 29 MB at HEAD, 64 MB after 40 extra commit fetches) | 1.6 GB | 252 MB |
| Sources | https://github.com/PrefectHQ/prefect | https://github.com/apache/superset | https://github.com/saleor/saleor |

Why Prefect: it is the only one of the three where the merged-PR condition was checked down to the
lock file at the parent and merge commits (19 cases, 100 % of them with a uv.lock pin change that
OSV confirms fixes a named advisory), and its shallow clone fits the 300 MB limit. Superset and Saleor were not
dropped for a failed condition: both have enough search hits (101 and 9, the 5-PR condition is met on
count), but they were not checked further (time, clone size, test needs unknown).

## Known weakness of this choice (important)

Most of Prefect's advisory bumps are for **transitive** packages (pyasn1, urllib3, werkzeug, ...). Of
the 19 cases only **3** have a non-empty answer set (own code that imports the package):
`pydantic-settings` (40 files), `starlette` (47 files), `uv` (9 files). The other 16 are valid
"upgrade the lock only" cases for the remediation tool but cannot score retrieval. The 8-case
retrieval target is therefore NOT met on this repo; a repo whose security bumps hit direct imports
(Superset's Python bumps include pydantic, pyjwt, msgpack, flask by title, which is only a guess that
they are imported directly; unchecked) would be needed for a retrieval study.

## What is mechanical and what is not

* Answer = own-code `.py` files importing the package at the parent commit (AST scan). With such a
  label, "grep the package name" and "read every importer" are near-perfect on recall by construction;
  only reading volume and order can differ. OSV rarely names affected functions for PyPI
  (`ecosystem_specific.imports`): counted, it never did here: 0 of 56 advisories in the 19 cases and 0 of
  726 advisories in `t2/cases/osv_cache/` carry `named_symbols`/`named_imports`, so the function-level labels (`symbol_files`) are empty and the "defer" outcome is exercised only by
  synthetic tests, not by real Prefect data.
* Advisories are matched by OSV version ranges of the pinned `from` and `to` versions; "mentioned in
  PR" means the PR body names the GHSA/CVE (or an alias).
* PR numbers and merge commits come from `gh api`; the OSV records are cached trimmed under
  `t2/cases/osv_cache/`; PR facts under `t2/cases/pr_cache/`.

## Network use (hard limit 300)

About 190 in total, counted from a call log: GitHub API (repo meta, languages, searches, 46 PR reads),
OSV (one `/v1/query` per package, 54 packages), and `git fetch --depth 2` per merge
commit plus one `git clone --depth 1`. The first ~25 calls were made before the call log existed and
are an estimate. Several early searches got HTTP 403 secondary-rate-limit answers (counted).
