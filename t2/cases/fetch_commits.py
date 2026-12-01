"""Fetch the merge commit and its parent of every case into a shallow clone (network: one fetch each).

    python -m t2.cases.fetch_commits --clone <clone of the target repo> [--call-log <file>]

A fresh `git clone --depth 1` has no parent commits, so `t2.retrieval.run --clone` and `t2.replay`
fail with "parent ... is not available locally" until this has been run once.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..gitsrc import GitRepo

HERE = Path(__file__).resolve().parent


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clone", required=True)
    ap.add_argument("--cases", default=str(HERE))
    ap.add_argument("--call-log", default=None)
    args = ap.parse_args(argv)
    git = GitRepo(args.clone, args.call_log)
    count = 0
    for path in sorted(Path(args.cases).glob("[0-9]*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        git.fetch_with_parent(case["pr"]["merge_commit"])
        count += 1
    print(f"fetched or confirmed {count} merge commits (+ parents)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
