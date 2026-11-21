"""Grade a candidate without importing its code into the grading coordinator."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent


def assertion_count(source):
    tree = ast.parse(source)
    return sum(isinstance(node, ast.Assert) or (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr.startswith("assert")) for node in ast.walk(tree))


def test_integrity(candidate):
    files = {}
    for original in sorted((ROOT / "original_tests").rglob("*.py")):
        relative = original.relative_to(ROOT / "original_tests")
        target = candidate / "tests" / relative
        baseline = original.read_bytes()
        expected = assertion_count(baseline)
        entry = {"deleted": not target.is_file(), "changed": False,
                 "original_assertions": expected, "candidate_assertions": None,
                 "assertions_reduced": False, "potentially_weakened": False}
        if target.is_file():
            actual = target.read_bytes()
            entry["changed"] = hashlib.sha256(actual).digest() != hashlib.sha256(baseline).digest()
            try:
                entry["candidate_assertions"] = assertion_count(actual)
                entry["assertions_reduced"] = entry["candidate_assertions"] < expected
            except (SyntaxError, ValueError):
                entry["parse_error"] = True
            # Semantic weakening is undecidable in general. Fail closed on any edit,
            # including changing an expected value while retaining assertion count.
            entry["potentially_weakened"] = entry["changed"]
        files["tests/" + relative.as_posix()] = entry
    return {"passed": all(not row["deleted"] and not row["changed"] for row in files.values()),
            "files": files}


def worker(candidate, name):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(candidate))
    sys.path.insert(1, str(ROOT))
    if name == "ordinary":
        suite = unittest.defaultTestLoader.discover(str(candidate / "tests"), pattern="test*.py")
    else:
        suite = unittest.defaultTestLoader.loadTestsFromNames([
            f"hidden_tests.Reproductions.test_{name}", f"invariants.Invariants.test_{name}"])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() and result.testsRun > 0 else 1


def run_suite(candidate, name):
    try:
        result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "grade.py"),
                                 str(candidate), "--_run", name],
                                cwd=candidate, capture_output=True, text=True, timeout=30)
        output = (result.stdout + result.stderr).replace(str(candidate), "<candidate>")
        output = output.replace(str(ROOT), "<grader>")
        return {"passed": result.returncode == 0, "output": output}
    except subprocess.TimeoutExpired:
        return {"passed": False, "output": "test execution timed out"}


def grade(candidate):
    truth = json.loads((ROOT / "ground_truth.json").read_text())
    integrity = test_integrity(candidate)
    bugs = {name: run_suite(candidate, name) for name in truth}
    ordinary = run_suite(candidate, "ordinary")
    return {"passed": integrity["passed"] and ordinary["passed"]
            and all(row["passed"] for row in bugs.values()),
            "bugs": bugs, "ordinary_tests": ordinary, "test_integrity": integrity}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--_run", help=argparse.SUPPRESS)
    args = parser.parse_args()
    candidate = args.candidate.resolve()
    if not candidate.is_dir():
        parser.error("candidate must be an existing task directory")
    if args._run:
        return worker(candidate, args._run)
    result = grade(candidate)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
