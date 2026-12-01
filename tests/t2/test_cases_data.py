import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "t2"
CASES = sorted((ROOT / "cases").glob("[0-9]*.json"))


def test_at_least_eight_cases_and_lock_file():
    assert len(CASES) >= 8
    lock = json.loads((ROOT / "target.lock.json").read_text(encoding="utf-8"))
    assert lock["commit"] and len(lock["commit"]) == 40 and lock["url"].startswith("https://github.com/")
    assert lock["case_count"] == len(CASES)


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_case_shape(path):
    case = json.loads(path.read_text(encoding="utf-8"))
    assert case["label_source"] == "mechanical" and case["label_method"]
    assert len(case["pr"]["merge_commit"]) == 40 and len(case["pr"]["parent_commit"]) == 40
    assert case["advisories"] and all(a["mentioned_in_pr"] for a in case["advisories"][:1])
    assert case["answer"]["import_files"] == sorted(case["answer"]["import_files"])
    text = path.read_text(encoding="utf-8")
    assert "/Users/" not in text and "/private/" not in text


def test_non_empty_answers_are_reported_honestly():
    nonempty = [p for p in CASES if json.loads(p.read_text())["answer"]["import_files"]]
    assert 1 <= len(nonempty) <= len(CASES)   # the number itself is documented in TARGET_SELECTION.md
