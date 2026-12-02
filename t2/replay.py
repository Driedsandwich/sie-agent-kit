"""Replay a past dependency-upgrade PR: would the agent have made the same change, and do tests agree?

For one case file (t2/cases/<pr>-<package>.json) and a clone that holds its commits:

  1. check out the PARENT commit into a throw-away git worktree (never the user's tree);
  2. ask t2.remediate.plan for the decision, using the OSV cache (offline);
  3. apply the planned pin with the same code path as the tool (candidate text -> relocker);
  4. run the test command on the worktree and record its exit code and the command;
  5. compare the chosen version with the real PR's `to_version`.

`--dry` stops after step 2 and prints what would be done. Heavy steps (checkout, uv lock, pytest) run
only with `--run`; this Mac does not run them. Test commands are recorded in the output so a reviewer
can re-run them. Nothing is pushed anywhere.

    python -m t2.replay --case t2/cases/22345-pydantic-settings.json --clone <clone> --dry
    python -m t2.replay --case ... --clone <clone> --run --test-cmd "uv run pytest tests/test_settings.py -q -x"
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Sequence

from . import lockfile, osv, remediate, versions
from .gitsrc import DirSource
from .guard import classify_command

DEFAULT_TEST_CMD = ["uv", "run", "--frozen", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                    "tests/test_settings.py"]


def decide_for_case(case: dict, osv_client: osv.OsvClient, files: dict[str, str], as_of: bool = True) -> dict:
    return remediate.plan(case["package"], case["from_version"], osv_client.package_vulns(case["package"]),
                          files=files, declared_spec="", as_of=case["pr"]["merged_at"] if as_of else None,
                          keep_ids=[a["id"] for a in case["advisories"]])


def compare_with_real(decision: dict, case: dict) -> dict:
    target = decision.get("target")
    real = case["to_version"]
    out = {"decision": decision["decision"], "agent_target": target, "real_pr_target": real}
    if decision["decision"] != "upgrade" or target is None:
        out["verdict"] = "agent_would_not_upgrade"
    elif target == real:
        out["verdict"] = "same_version"
    elif versions.compare(target, real) < 0:
        out["verdict"] = "agent_smaller_step"      # the real PR jumped further than needed
    else:
        out["verdict"] = "agent_larger_step"
    return out


def run_commands(argvs: Sequence[Sequence[str]], cwd: Path,
                 runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> list[dict]:
    results = []
    for argv in argvs:
        refused = classify_command(list(argv))
        if refused:
            results.append({"argv": list(argv), "skipped": refused})
            continue
        try:
            proc = runner(list(argv), cwd=str(cwd), capture_output=True, text=True)
        except FileNotFoundError:
            results.append({"argv": list(argv), "exit_code": 127, "output_tail": f"{argv[0]} is not installed"})
            continue
        results.append({"argv": list(argv), "exit_code": proc.returncode,
                        "output_tail": (proc.stderr + proc.stdout)[-400:]})   # summary on stdout stays in the tail
    return results


def replay(case: dict, clone: str, osv_client: osv.OsvClient, *, run: bool, test_cmd: Sequence[str],
           workdir: Path | None = None, runner=subprocess.run, as_of: bool = True) -> dict:
    parent = case["pr"]["parent_commit"]
    from .gitsrc import GitRepo
    git = GitRepo(clone)
    paths = git.python_files(parent)
    files = git.read_many(parent, paths)
    decision = decide_for_case(case, osv_client, files, as_of)
    report = {"case_id": case["case_id"], "parent_commit": parent, "plan": decision,
              "comparison": compare_with_real(decision, case), "test_command": list(test_cmd), "executed": False}
    if not run:
        return report
    base = workdir or Path(tempfile.mkdtemp(prefix="t2-replay-"))
    tree = base / case["case_id"]
    steps = [["git", "-C", clone, "worktree", "add", "--detach", str(tree), parent]]
    out = run_commands(steps, Path(clone), runner)
    report["executed"] = True
    report["steps"] = out
    if out[0].get("exit_code") != 0:
        return report
    if decision["decision"] == "upgrade":
        # uv itself rewrites uv.lock (hashes included); this module never edits the lock by text.
        relock = run_commands([["uv", "lock", "--upgrade-package", f"{case['package']}=={decision['target']}"]],
                              tree, runner)
        report["steps"] += relock
        if relock[0].get("exit_code") != 0:
            report["steps"].append({"note": "relock failed or was skipped; tests were not run"})
            return report
    report["steps"] += run_commands([list(test_cmd)], tree, runner)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--case", required=True)
    ap.add_argument("--clone", required=True)
    ap.add_argument("--run", action="store_true", help="really check out, relock and run tests (heavy)")
    ap.add_argument("--no-as-of", action="store_true", help="use today's advisories instead of those known at merge time")
    ap.add_argument("--dry", action="store_true", help="decision and comparison only (default)")
    ap.add_argument("--test-cmd", default=" ".join(DEFAULT_TEST_CMD))
    args = ap.parse_args(argv)
    case = json.loads(Path(args.case).read_text(encoding="utf-8"))
    cache = Path(args.case).resolve().parent / "osv_cache"
    report = replay(case, args.clone, osv.OsvClient(cache, online=False), run=args.run and not args.dry, as_of=not args.no_as_of,
                    test_cmd=args.test_cmd.split())
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
