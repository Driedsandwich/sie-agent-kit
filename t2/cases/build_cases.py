"""Build answer-labelled cases from merged dependency-vulnerability PRs of the target repo.

    python -m t2.cases.build_cases --clone <path-to-shallow-clone> --prs 23708,23542 --online \
        --call-log <file>

Network use (only with --online): one `gh api` call per PR, one OSV query per package, one
`git fetch --depth 2` per merge commit. Everything fetched is cached under t2/cases/ so that a
re-run (and every test) is offline.

Label (the "answer"): the own-code .py files that import the vulnerable package at the PARENT
commit of the merge, found by an AST scan (t2.imports). label_source is "mechanical".
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from .. import imports, osv, versions
from ..gitsrc import GitRepo

HERE = Path(__file__).resolve().parent
ID_RE = re.compile(r"\b(GHSA-[23456789cfghjmpqrvwx]{4}-[23456789cfghjmpqrvwx]{4}-[23456789cfghjmpqrvwx]{4}|"
                   r"CVE-\d{4}-\d{4,7}|PYSEC-\d{4}-\d+)\b")


def gh_pull(repo: str, number: int, call_log: Path | None, pause: float) -> dict:
    if call_log:
        with call_log.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')} gh api repos/{repo}/pulls/{number}\n")
    res = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{number}"], capture_output=True, text=True)
    time.sleep(pause)
    if res.returncode != 0:
        raise RuntimeError(f"gh api failed for PR {number}: {res.stderr.strip()[:200]}")
    return json.loads(res.stdout)


def trim_pr(raw: dict) -> dict:
    body = raw.get("body") or ""
    return {
        "number": raw["number"], "url": raw["html_url"], "title": raw["title"],
        "author": raw["user"]["login"], "merged": bool(raw.get("merged")),
        "merged_at": raw.get("merged_at"), "merge_commit": raw.get("merge_commit_sha"),
        "head_ref": raw["head"]["ref"], "base_ref": raw["base"]["ref"],
        "advisory_ids_in_body": sorted(set(ID_RE.findall(body))),
    }


def load_pr(repo: str, number: int, cache: Path, online: bool, call_log: Path | None, pause: float) -> dict:
    path = cache / f"{number}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if not online:
        raise FileNotFoundError(f"PR {number} is not cached and --online is off")
    pr = trim_pr(gh_pull(repo, number, call_log, pause))
    cache.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(pr, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return pr


def lock_pins(lock_text: str) -> dict[str, set[str]]:
    """All pinned versions per normalized package name in a uv.lock text."""
    pins: dict[str, set[str]] = {}
    for block in lock_text.split("[[package]]")[1:]:
        m = re.match(r'\s*name = "([^"]+)"\s*\nversion = "([^"]+)"', block)
        if m:
            pins.setdefault(osv.normalize_name(m.group(1)), set()).add(m.group(2))
    return pins


def declared_specs(pyproject_text: str, package: str) -> list[str]:
    want = osv.normalize_name(package)
    out = []
    for m in re.finditer(r'"([A-Za-z0-9_.\-]+)(\[[^\]]*\])?\s*([<>=!~][^"]*)?"', pyproject_text):
        if osv.normalize_name(m.group(1)) == want:
            out.append((m.group(1) + (m.group(2) or "") + (m.group(3) or "")).strip())
    return sorted(set(out))


def build_cases_for_pr(repo_name: str, pr: dict, git: GitRepo, osv_client: osv.OsvClient,
                       max_per_pr: int = 12) -> tuple[list[dict], list[str]]:
    """One case per package whose uv.lock pin changed in the merge and whose change fixed an advisory
    that the PR text names. Returns (cases, skip notes)."""
    notes: list[str] = []
    if not pr["merged"] or not pr["merge_commit"]:
        return [], ["not merged"]
    git.fetch_with_parent(pr["merge_commit"])
    parent = git.parent(pr["merge_commit"])
    lock_before = git.read_text_or_none(parent, "uv.lock")
    lock_after = git.read_text_or_none(pr["merge_commit"], "uv.lock")
    if lock_before is None or lock_after is None:
        return [], ["no uv.lock at parent or merge"]
    pins_before, pins_after = lock_pins(lock_before), lock_pins(lock_after)
    pyproject = git.read_text_or_none(parent, "pyproject.toml") or ""
    mentioned = set(pr["advisory_ids_in_body"])
    changed = []
    for package in sorted(pins_before.keys() & pins_after.keys()):
        removed, added = pins_before[package] - pins_after[package], pins_after[package] - pins_before[package]
        if len(removed) == 1 and len(added) == 1:
            before, after = next(iter(removed)), next(iter(added))
            if versions.parse(before) and versions.parse(after) and versions.compare(after, before) > 0:
                changed.append((package, before, after))
    paths = git.python_files(parent)
    files = git.read_many(parent, paths)
    cases: list[dict] = []
    for package, before, after in changed:
        quick = imports.label_files(files, package, None)
        # Group PRs touch many pins; only look up OSV for packages the own code imports.
        if len(changed) > 2 and not quick["import_files"]:
            continue
        try:
            vulns = osv_client.package_vulns(package)
        except FileNotFoundError:
            notes.append(f"{package}: no OSV cache (offline)")
            continue
        advisories = []
        for v in vulns:
            if not osv.affects(v, before):
                continue
            ids = {v["id"], *v["aliases"]}
            advisories.append({
                "id": v["id"], "aliases": v["aliases"], "summary": v["summary"], "details": v["details"][:600],
                "severity": v["severity"], "ranges": v["ranges"], "named_symbols": v["named_symbols"],
                "named_imports": v["named_imports"],
                "fixed_by_this_change": osv.affects(v, after) is False,
                "mentioned_in_pr": bool(ids & mentioned),
            })
        fixed = [a for a in advisories if a["fixed_by_this_change"]]
        # Keep the case when the PR names one of its advisories; in a group PR that names some
        # advisory, also keep imported packages whose bump fixed an advisory the text did not list.
        relevant = [a for a in fixed if a["mentioned_in_pr"]] or (fixed if (mentioned and len(changed) > 2) else [])
        if not relevant:
            continue
        relevant.sort(key=lambda a: a["id"])
        symbols = sorted({s for a in relevant for s in a["named_symbols"]})
        answer = imports.label_files(files, package, symbols)
        answer["python_files_scanned"] = len(files)
        answer["import_files_in_src"] = [p for p in answer["import_files"]
                                         if not p.startswith("tests/") and "/tests/" not in p]
        answer["osv_names_symbols"] = bool(symbols)
        answer["named_symbols"] = symbols
        cases.append({
            "case_id": f"{repo_name.split('/')[-1].lower()}-{pr['number']}-{package}",
            "repo": repo_name,
            "pr": {k: pr[k] for k in ("number", "url", "title", "merged_at", "head_ref")}
                  | {"merge_commit": pr["merge_commit"], "parent_commit": parent},
            "package": package, "ecosystem": "PyPI",
            "from_version": before, "to_version": after,
            "lock": {"file": "uv.lock", "pinned_before": before, "pinned_after": after},
            "declared_specs": declared_specs(pyproject, package),
            "advisories": relevant,
            "answer": answer,
            "label_source": "mechanical",
            "label_method": answer["method"],
        })
    return cases[:max_per_pr], notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clone", required=True, help="path of a (shallow, --no-checkout) clone of the target repo")
    ap.add_argument("--repo", default="PrefectHQ/prefect")
    ap.add_argument("--prs", required=True, help="comma-separated PR numbers")
    ap.add_argument("--out", default=str(HERE))
    ap.add_argument("--online", action="store_true", help="allow gh/OSV/git-fetch network calls")
    ap.add_argument("--call-log", default=None)
    ap.add_argument("--pause", type=float, default=2.5)
    args = ap.parse_args(argv)

    out = Path(args.out)
    call_log = Path(args.call_log) if args.call_log else None
    git = GitRepo(args.clone, call_log if args.online else None)
    osv_client = osv.OsvClient(out / "osv_cache", online=args.online, call_log=call_log)
    summary = []
    for number in [int(x) for x in args.prs.split(",") if x.strip()]:
        pr = load_pr(args.repo, number, out / "pr_cache", args.online, call_log, args.pause)
        cases, notes = build_cases_for_pr(args.repo, pr, git, osv_client)
        for case in cases:
            (out / f"{number}-{case['package']}.json").write_text(
                json.dumps(case, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            summary.append((number, case["package"], f"{case['from_version']}->{case['to_version']} "
                            f"import_files={len(case['answer']['import_files'])} "
                            f"advisories={len(case['advisories'])}"))
        if not cases:
            summary.append((number, "no case", "; ".join(notes) or "no changed pin fixed an advisory named in the PR"))
    for row in summary:
        print(*row)
    return 0


if __name__ == "__main__":
    sys.exit(main())
