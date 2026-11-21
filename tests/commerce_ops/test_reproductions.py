from dataclasses import fields
import importlib
import pytest
from worlds.commerce_ops import BUG_CATALOG, BugFlags, reproduce


# These are actual invariant tests: each enabled defect must fail its assertion.
# strict=True makes an accidental fix (XPASS) fail the suite until the flag/test
# expectation is updated. Fixed variants execute the exact same assertion.
@pytest.mark.parametrize("bug", BUG_CATALOG, ids=lambda bug: bug.flag)
@pytest.mark.parametrize("enabled", [False, pytest.param(True, marks=pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="intentional seeded defect"))])
def test_minimal_reproduction(bug, enabled):
    reproduce(bug.flag, enabled).assert_healthy()


@pytest.mark.parametrize("bug", BUG_CATALOG, ids=lambda bug: bug.flag)
def test_each_flag_flips_result_and_emits_evidence(bug):
    fixed = reproduce(bug.flag, False)
    broken = reproduce(bug.flag, True)
    assert fixed.healthy and not broken.healthy
    assert fixed.expected == broken.expected
    assert fixed.alert is None and fixed.log_lines == ()
    assert broken.alert == bug.alert and broken.log_lines == bug.log_lines
    assert len(bug.log_lines) >= 2 and len(bug.fix.split()) >= 25
    module = importlib.import_module(bug.module)
    cls, method = bug.function.split(".")
    assert callable(getattr(getattr(module, cls), method))


def test_catalog_covers_exactly_all_flags():
    assert {bug.flag for bug in BUG_CATALOG} == {field.name for field in fields(BugFlags)}
    assert len(BUG_CATALOG) >= 8
