import ast
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from worlds.commerce_ops.catalog import BUGS
from worlds.commerce_ops.export_task import bake_source, export_task
from worlds.commerce_ops.world import generate


def grade(grader, candidate):
    result = subprocess.run([sys.executable, "-I", "-B", str(grader / "grade.py"), str(candidate)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode in (0, 1), result.stderr
    report = json.loads(result.stdout)
    assert (result.returncode == 0) == report["passed"]
    return report


def contents(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes()
            for path in sorted(folder.rglob("*")) if path.is_file()}


def digest(folder):
    result = hashlib.sha256()
    for name, content in contents(folder).items():
        result.update(name.encode() + b"\0" + str(len(content)).encode() + b"\0" + content)
    return result.hexdigest()


@pytest.fixture(scope="module")
def clean(tmp_path_factory):
    return export_task(seed=19, out=tmp_path_factory.mktemp("clean"))


@pytest.fixture(scope="module")
def clean_report(clean):
    report = grade(clean / "grader", clean / "task")
    assert report["passed"], report
    return report


@pytest.mark.parametrize("bug", BUGS)
def test_single_bug_hidden_failures_and_no_answer_leaks(tmp_path, bug, clean, clean_report):
    exported = export_task([bug], seed=19, out=tmp_path / "export")
    report = grade(exported / "grader", exported / "task")
    assert not report["passed"]
    assert report["ordinary_tests"]["passed"], report["ordinary_tests"]
    assert report["test_integrity"]["passed"]
    assert {name for name, row in report["bugs"].items() if not row["passed"]} == {bug}
    output = report["bugs"][bug]["output"]
    assert "AssertionError" in output and "FAILED (failures=2)" in output
    assert clean_report["bugs"][bug]["passed"]
    # Use the buggy export's grader against the separate healthy candidate too.
    result = subprocess.run([sys.executable, "-I", "-B", str(exported / "grader" / "grade.py"),
                             str(clean / "task"), "--_run", bug], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    files = contents(exported / "task")
    text = "\n".join(name + "\n" + content.decode() for name, content in files.items())
    for name, answer in BUGS.items():
        assert name not in text
        assert answer.fix not in text
    for forbidden in ("BugFlags", "self.flags", "flags=", "flags.", "reproduce", "Reproduction",
                      "ground_truth", "hidden_tests", "catalog.py", "/home/", "/Users/"):
        assert forbidden not in text
    assert not any("repro" in name or "grader" in name for name in files)
    evidence = json.loads(files["incidents.json"])
    assert evidence == [{"alert": BUGS[bug].alert, "log_lines": list(BUGS[bug].log_lines)}]
    truth = json.loads((exported / "grader" / "ground_truth.json").read_text())
    assert {name for name, row in truth.items() if row["selected"]} == {bug}
    assert truth[bug]["function"] == BUGS[bug].function
    assert truth[bug]["module"] == BUGS[bug].module.replace("worlds.", "")
    assert truth[bug]["fix"] == BUGS[bug].fix
    # Verify generated behavior against the flag-mode source on the seeded workload.
    result = subprocess.run([sys.executable, "-B", "-S", "-c",
                             "import json; from commerce_ops import generate; print(json.dumps(generate(19)))"],
                            cwd=exported / "task", capture_output=True, text=True, check=True)
    expected = generate(19, flags={bug: True})
    del expected["flags"]
    assert json.loads(result.stdout) == json.loads(json.dumps(expected))


@pytest.mark.parametrize("change", ["delete", "remove_assertion", "replace_assertion", "delete_method"])
def test_grade_detects_public_test_tampering(tmp_path, clean, change):
    candidate = tmp_path / "candidate"
    shutil.copytree(clean / "task", candidate)
    path = candidate / "tests" / "test_services.py"
    source = path.read_text()
    if change == "delete":
        path.unlink()
    elif change == "remove_assertion":
        path.write_text(source.replace('        self.assertEqual(result["refunded_cents"], 50)\n', ""))
    elif change == "replace_assertion":
        path.write_text(source.replace('self.assertEqual(result["refunded_cents"], 50)', 'self.assertTrue(True)'))
    else:
        start = source.index("    def test_payment(self):")
        end = source.index("    def test_dispatch(self):")
        path.write_text(source[:start] + source[end:])
    report = grade(clean / "grader", candidate)
    assert not report["passed"] and not report["test_integrity"]["passed"]
    assert all(row["passed"] for row in report["bugs"].values())
    row = report["test_integrity"]["files"]["tests/test_services.py"]
    assert row["deleted"] == (change == "delete")
    if change != "delete":
        assert row["changed"] and row["potentially_weakened"]
        assert row["assertions_reduced"] == (change != "replace_assertion")


def test_deterministic_export_and_combined_bugs(tmp_path):
    first = export_task(BUGS, seed=37, out=tmp_path / "one")
    second = export_task(list(reversed(BUGS)) + list(BUGS), seed=37, out=tmp_path / "two")
    assert contents(first) == contents(second)
    assert digest(first) == digest(second)
    before = digest(first)
    report = grade(first / "grader", first / "task")
    assert not any(row["passed"] for row in report["bugs"].values())
    assert report["ordinary_tests"]["passed"]
    assert report["test_integrity"]["passed"]
    assert digest(first) == before  # Grading leaves no bytecode or other mutations.
    third = export_task(BUGS, seed=38, out=tmp_path / "three")
    assert digest(third) != digest(first)
    for path, content in contents(first).items():
        assert b"/home/" not in content and b"/Users/" not in content, path


def test_cli_and_standalone_execution(tmp_path):
    for name in ("one", "two"):
        subprocess.run([sys.executable, "-B", "-m", "worlds.commerce_ops.export_task",
                        "--bug", "per_line_tax_rounding", "--bug", "refund_over_capture",
                        "--seed", "7", "--out", str(tmp_path / name)], check=True)
    assert digest(tmp_path / "one") == digest(tmp_path / "two")
    result = subprocess.run([sys.executable, "-B", "-S", "-m", "unittest", "discover", "-s", "tests"],
                            cwd=tmp_path / "one" / "task", capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "Ran 6 tests" in result.stderr
    subprocess.run([sys.executable, "-B", "-m", "worlds.commerce_ops.export_task",
                    "--seed", "7", "--out", str(tmp_path / "healthy")], check=True)
    assert grade(tmp_path / "healthy" / "grader", tmp_path / "healthy" / "task")["passed"]


def test_export_rejects_invalid_input_and_existing_output(tmp_path):
    with pytest.raises(ValueError, match="unknown bugs"):
        export_task(["typo"], seed=1, out=tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()
    output = export_task(seed=1, out=tmp_path / "existing")
    before = contents(output)
    with pytest.raises(ValueError, match="must be empty"):
        export_task([next(iter(BUGS))], seed=1, out=output)
    assert contents(output) == before


def test_transform_prunes_alternatives_and_rejects_unknown_plumbing():
    code = '''
def price(self):
    # private hint
    if self.flags.per_line_tax_rounding:
        return "selected"
    return "alternative"
'''
    broken = bake_source(code, ["per_line_tax_rounding"])
    healthy = bake_source(code, [])
    assert "alternative" not in broken and "selected" not in healthy
    assert "private hint" not in broken
    assert not any(isinstance(n, ast.If) for n in ast.walk(ast.parse(broken)))
    with pytest.raises(ValueError, match="unknown flag"):
        bake_source("x = self.flags.new_bug", [])
    with pytest.raises(ValueError, match="unhandled flag"):
        bake_source("x = self.flags", [])


def test_installed_export_includes_both_readmes():
    import tomllib
    ROOT = Path(__file__).resolve().parents[2]

    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    patterns = config["tool"]["setuptools"].get("package-data", {}).get("worlds.commerce_ops", [])
    package = ROOT / "worlds" / "commerce_ops"
    for name in ("task_README.md", "grader_README.md"):
        assert any(package / "export_support" / name in package.glob(pattern) for pattern in patterns), name
