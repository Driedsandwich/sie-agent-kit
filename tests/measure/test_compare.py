"""Check report provenance, including changed inputs and unavailable measurements."""
import copy
import json
from pathlib import Path

import pytest

from measure import compare


RESULTS = Path(__file__).resolve().parents[2]/'measure/results'
FIRST = RESULTS/'cpu-small-box_2026-11-21.json'
NEW = RESULTS/'cpu-small-box-multilingual_2026-11-21.json'


def test_committed_comparison_is_regenerated_from_results():
    first, new = (json.loads(p.read_text()) for p in (FIRST, NEW))
    assert (RESULTS/'COMPARE_2026-11-21.md').read_text() == compare.markdown(first, new)


def test_comparison_reads_each_numeric_column_and_handles_missing_values():
    first = json.loads(FIRST.read_text())
    new = copy.deepcopy(first)
    a = first['capabilities']['extraction']['subsets']['hindi']
    b = new['capabilities']['extraction']['subsets']['hindi']
    a.update(n=7, metric=.1234, p50_ms=12.34, p95_ms=56.78)
    b.update(n=9, metric=.8765, p50_ms=43.21, p95_ms=87.65)
    expected = '| extraction | hindi | 7 / 9 | 0.123 | 0.876 | 12.34 | 43.21 | 56.78 | 87.65 |'
    assert expected in compare.markdown(first, new)
    b.update(metric=None, p50_ms=None, p95_ms=None)
    assert '| extraction | hindi | 7 / 9 | 0.123 | — | 12.34 | — | 56.78 | — |' in compare.markdown(first, new)


def test_comparison_refuses_changed_sets():
    first = json.loads(FIRST.read_text())
    new = copy.deepcopy(first)
    new['capabilities']['extraction']['set_sha256'] = 'changed'
    with pytest.raises(ValueError, match='different labeled sets'):
        compare.markdown(first, new)
