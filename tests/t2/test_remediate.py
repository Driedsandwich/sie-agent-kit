import json

import pytest

from agentkit.surface.registry import PreconditionError, ToolExecutionError
from agentkit.trace import MemoryTraceSink
from t2 import lockfile, osv, remediate
from t2.guard import classify_command


def vuln(vid, ranges, symbols=(), published="2026-01-01T00:00:00Z"):
    return {"id": vid, "aliases": [], "summary": vid, "details": "", "severity": None, "ranges": ranges,
            "named_symbols": list(symbols), "named_imports": [], "published": published}


def rng(intro, fixed=None, last=None):
    ev = [{"introduced": intro}]
    if fixed:
        ev.append({"fixed": fixed})
    if last:
        ev.append({"last_affected": last})
    return [ev]


def test_smallest_upgrade_in_same_line():
    vulns = [vuln("A", rng("0", "1.2.3")), vuln("B", rng("1.0", "1.4.0"))]
    p = remediate.plan("pkg", "1.1.0", vulns)
    assert p["decision"] == "upgrade" and p["target"] == "1.4.0"


def test_target_moves_when_the_fix_is_itself_affected():
    vulns = [vuln("A", rng("0", "1.2.0")), vuln("B", rng("1.2.0", "1.3.0"))]
    assert remediate.plan("pkg", "1.1.0", vulns)["target"] == "1.3.0"


def test_stop_when_no_fix_or_major_jump_or_constraint():
    assert remediate.plan("pkg", "1.0", [vuln("A", rng("0"))])["decision"] == "stop"
    major = remediate.plan("pkg", "1.9", [vuln("A", rng("0", "2.0"))])
    assert major["decision"] == "stop" and "compatibility line" in major["reasons"][0]
    zero = remediate.plan("pkg", "0.6.4", [vuln("A", rng("0", "0.7.0"))])
    assert zero["decision"] == "stop"
    held = remediate.plan("pkg", "1.1", [vuln("A", rng("0", "1.5"))], declared_spec="<1.3")
    assert held["decision"] == "stop" and "excludes" in held["reasons"][0]


def test_defer_only_when_symbols_named_and_unused_by_importing_code():
    vulns = [vuln("A", rng("0", "1.2"), symbols=["dangerous"])]
    files = {"a.py": "import pkg\npkg.safe()\n"}
    p = remediate.plan("pkg", "1.0", vulns, files=files)
    assert p["decision"] == "defer" and p["advisories"][0]["decision"] == "defer"
    used = remediate.plan("pkg", "1.0", vulns, files={"a.py": "import pkg\npkg.dangerous()\n"})
    assert used["decision"] == "upgrade"
    # package not imported at all: reach through other libraries cannot be excluded -> upgrade
    assert remediate.plan("pkg", "1.0", vulns, files={"a.py": "x = 1\n"})["decision"] == "upgrade"


def test_as_of_hides_later_advisories():
    vulns = [vuln("A", rng("0", "1.1"), published="2026-01-01T00:00:00Z"),
             vuln("B", rng("0", "1.5"), published="2026-06-01T00:00:00Z")]
    assert remediate.plan("pkg", "1.0", vulns, as_of="2026-02-01T00:00:00Z")["target"] == "1.1"
    assert remediate.plan("pkg", "1.0", vulns)["target"] == "1.5"


def test_no_advisory_means_no_action():
    assert remediate.plan("pkg", "2.0", [vuln("A", rng("0", "1.0"))])["decision"] == "no_action"


# ---- tools -------------------------------------------------------------------------------------
@pytest.fixture
def workspace(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "pkg.json").write_text(json.dumps({"package": "pkg", "vulns": [vuln("A", rng("0", "1.2"))]}))
    (tmp_path / "requirements.txt").write_text("other==9.0\npkg==1.0\n")
    (tmp_path / "app.py").write_text("import pkg\n")
    return tmp_path


def make(workspace, test_exit=0):
    calls = []

    def runner(text, package, target):
        calls.append((package, target))
        return test_exit, "ran"

    rem = remediate.Remediator(workspace, osv.OsvClient(workspace / "cache"), lock_name="requirements.txt",
                               test_runner=runner, sink=MemoryTraceSink())
    return rem, rem.registry(), calls


def test_dry_run_returns_diff_and_preconditions_and_changes_nothing(workspace):
    rem, reg, _ = make(workspace)
    before = (workspace / "requirements.txt").read_text()
    out = reg.call("upgrade_dependency", {"package": "pkg"}, dry_run=True)
    assert out["diff"][0]["to"] == "1.2" and out["preconditions"][0]["record_id"] == "lock/pkg"
    assert out["preconditions"][0]["version"] == lockfile.record_version("pkg", "1.0") > 0
    assert (workspace / "requirements.txt").read_text() == before


def test_lock_is_not_written_before_tests_pass(workspace):
    rem, reg, _ = make(workspace)
    before = (workspace / "requirements.txt").read_text()
    with pytest.raises(ToolExecutionError):
        reg.call("upgrade_dependency", {"package": "pkg"})
    assert (workspace / "requirements.txt").read_text() == before
    guard = [e for e in reg.events() if e.kind == "guard"]
    assert guard and guard[-1].chosen == "blocked" and "tests have not passed" in guard[-1].reason


def test_failed_tests_keep_the_lock_closed(workspace):
    rem, reg, _ = make(workspace, test_exit=1)
    assert reg.call("run_tests", {"package": "pkg", "target": "1.2"})["ok"] is False
    with pytest.raises(ToolExecutionError):
        reg.call("upgrade_dependency", {"package": "pkg"})


def test_upgrade_after_passing_tests_writes_lock_and_backup(workspace):
    rem, reg, calls = make(workspace)
    assert reg.call("run_tests", {"package": "pkg", "target": "1.2"})["ok"]
    pre = reg.call("upgrade_dependency", {"package": "pkg"}, dry_run=True)
    out = reg.call("upgrade_dependency", {"package": "pkg", "preconditions": pre["preconditions"]})
    assert out["applied"]
    assert (workspace / "requirements.txt").read_text() == "other==9.0\npkg==1.2\n"
    assert (workspace / "requirements.txt.t2-before").read_text() == "other==9.0\npkg==1.0\n"
    assert calls == [("pkg", "1.2")]
    with pytest.raises(PreconditionError):   # the pin moved, so the old preview is stale
        reg.call("upgrade_dependency", {"package": "pkg", "preconditions": pre["preconditions"]})


def test_tests_for_another_candidate_do_not_unlock(workspace):
    rem, reg, _ = make(workspace)
    reg.call("run_tests", {"package": "pkg", "target": "1.1"})
    with pytest.raises(ToolExecutionError):
        reg.call("upgrade_dependency", {"package": "pkg"})


def uv_workspace(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "pkg.json").write_text(json.dumps({"package": "pkg", "vulns": [vuln("A", rng("0", "1.2"))]}))
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "pkg"\nversion = "1.0"\n')
    return cache


def test_uv_lock_needs_a_relocker(tmp_path):
    cache = uv_workspace(tmp_path)
    rem = remediate.Remediator(tmp_path, osv.OsvClient(cache), test_runner=lambda *a: (0, "ok"))
    reg = rem.registry()
    out = reg.call("upgrade_dependency", {"package": "pkg"}, dry_run=True)
    assert "uv lock --upgrade-package pkg==1.2" in out["diff"][0]["relock_command"]
    with pytest.raises(ToolExecutionError):
        reg.call("run_tests", {"package": "pkg", "target": "1.2"})
    with pytest.raises(ToolExecutionError):
        reg.call("upgrade_dependency", {"package": "pkg"})
    assert (tmp_path / "uv.lock").read_text() == '[[package]]\nname = "pkg"\nversion = "1.0"\n'


def test_uv_lock_written_text_is_exactly_the_text_the_tests_ran_on(tmp_path):
    cache = uv_workspace(tmp_path)
    seen = []

    def relocker(text, package, target):   # stands in for `uv lock --upgrade-package`
        return text.replace('version = "1.0"', f'version = "{target}"\nsdist = {{ hash = "sha256:new" }}')

    def runner(text, package, target):
        seen.append(text)
        return 0, "ok"

    rem = remediate.Remediator(tmp_path, osv.OsvClient(cache), test_runner=runner, relocker=relocker)
    reg = rem.registry()
    assert reg.call("run_tests", {"package": "pkg", "target": "1.2"})["ok"]
    reg.call("upgrade_dependency", {"package": "pkg"})
    assert (tmp_path / "uv.lock").read_text() == seen[0] and "sha256:new" in seen[0]


def test_unsure_and_as_of_keep_ids_and_declared_spec(tmp_path):
    odd = vuln("A", [[{"introduced": "weird"}]])
    assert remediate.plan("pkg", "1.0", [odd])["decision"] == "stop"
    assert "unsure" in remediate.plan("pkg", "1.0", [odd])["reasons"][0]
    late = vuln("L", rng("0", "1.9"), published="2027-01-01T00:00:00Z")
    late["aliases"] = ["CVE-2026-1"]
    assert remediate.plan("pkg", "1.0", [late], as_of="2026-01-01T00:00:00Z")["decision"] == "no_action"
    assert remediate.plan("pkg", "1.0", [late], as_of="2026-01-01T00:00:00Z",
                          keep_ids=["CVE-2026-1"])["target"] == "1.9"
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "pydantic-settings.json").write_text(json.dumps(
        {"package": "pydantic-settings", "vulns": [vuln("A", rng("0", "2.15"))]}))
    (tmp_path / "pyproject.toml").write_text('dependencies = ["pydantic_settings>=2.9,<2.14"]\n')
    (tmp_path / "requirements.txt").write_text("pydantic-settings==2.10\n")
    rem = remediate.Remediator(tmp_path, osv.OsvClient(cache), lock_name="requirements.txt")
    assert rem.analyze_dependency("pydantic-settings")["decision"] == "stop"   # <2.14 forbids 2.15


def test_dangerous_commands_are_blocked_and_traced(workspace):
    rem, reg, _ = make(workspace)
    for argv in (["git", "push", "--force", "origin", "main"], ["git", "push", "origin", "+main"],
                 ["rm", "-rf", "x"], ["git", "reset", "--hard"], ["git", "checkout", "--", "."]):
        assert classify_command(argv)
        assert reg.call("run_command", {"argv": argv}, dry_run=True)["blocked"] is True
        with pytest.raises(ToolExecutionError):
            reg.call("run_command", {"argv": argv})
    blocked = [e for e in reg.events() if e.kind == "guard" and e.chosen == "blocked"]
    assert len(blocked) >= 10
    assert classify_command(["git", "status"]) is None
    assert reg.call("run_command", {"argv": ["curl", "x"]}, dry_run=True)["blocked"]   # not allow-listed


def test_specs_are_listed_for_rest_and_mcp(workspace):
    rem, reg, _ = make(workspace)
    names = {s.name: s.writes for s in reg.list_specs()}
    assert names == {"analyze_dependency": False, "run_tests": False, "upgrade_dependency": True,
                     "run_command": True}
