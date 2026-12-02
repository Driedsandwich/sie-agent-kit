"""The end-to-end demo script, offline: a tiny git repository stands in for the target clone."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentkit.surface import ToolSpec
from agentkit.surface.registry import ToolRegistry
from agentkit.trace import load_jsonl
from t2 import demo_e2e, lockfile

GIT = ["git", "-c", "user.name=demo", "-c", "user.email=demo@example.invalid", "-c", "commit.gpgsign=false"]
LOCK = ('[[package]]\nname = "pkg-up"\nversion = "1.0.0"\n\n[[package]]\nname = "pkg-stop"\nversion = "0.5.0"\n')


def vuln(vid, fixed):
    return {"id": vid, "aliases": [], "summary": vid, "details": "", "severity": None,
            "ranges": [[{"introduced": "0"}, {"fixed": fixed}]], "named_symbols": [], "named_imports": [],
            "published": "2026-01-01T00:00:00Z"}


def git(repo, *args):
    return subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def world(tmp_path):
    clone = tmp_path / "clone"
    (clone / "src").mkdir(parents=True)
    (clone / "tests").mkdir()
    (clone / "uv.lock").write_text(LOCK)
    (clone / "pyproject.toml").write_text('dependencies = ["pkg-up>=1.0", "pkg-stop>=0.5"]\n')
    (clone / "src" / "app.py").write_text("import pkg_up\nimport pkg_stop\n")
    (clone / "tests" / "test_pkg_up.py").write_text("import pkg_up\n\n\ndef test_x():\n    assert pkg_up\n")
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "parent")
    parent = git(clone, "rev-parse", "HEAD").strip()
    cases = tmp_path / "cases"
    cache = cases / "osv_cache"
    cache.mkdir(parents=True)
    for name, current, real, fixed in (("pkg-up", "1.0.0", "1.2.0", "1.2.0"), ("pkg-stop", "0.5.0", "1.0.1", "1.0.1")):
        (cases / f"1-{name}.json").write_text(json.dumps({
            "case_id": f"demo-1-{name}", "package": name, "from_version": current, "to_version": real,
            "lock": {"file": "uv.lock"},
            "pr": {"number": 1, "parent_commit": parent, "merged_at": "2026-06-01T00:00:00Z"}}))
        (cache / f"{name}.json").write_text(json.dumps({"package": name, "vulns": [vuln("V-" + name, fixed)]}))
    return {"clone": clone, "cases": cases, "tmp": tmp_path, "parent": parent}


def fakes():
    seen = []

    def test_runner(text, package, target):
        seen.append((package, target, text))
        return 0, "fake tests passed"

    def relocker(text, package, target):
        return lockfile.set_pin(text, package, target) + "# relocked\n"

    return seen, test_runner, relocker


def run(world, name, case_ids, **kwargs):
    out = world["tmp"] / name
    kwargs.setdefault("mcp", "inproc")
    summary = demo_e2e.run_demo(clone=str(world["clone"]), case_ids=case_ids, out=out,
                                cases_dir=world["cases"], **kwargs)
    case_files = {p.stem: json.loads(p.read_text()) for p in out.glob("1-*.json")}
    return summary, case_files, out


def tool_names(rec):
    return [(c["tool"], c["dry_run"]) for c in rec["tool_calls"]]


def worktree_count(clone):
    return len([line for line in git(clone, "worktree", "list").splitlines() if line.strip()])


def test_upgrade_is_approved_and_written_and_stop_goes_to_a_person(world):
    seen, test_runner, relocker = fakes()
    summary, cases, out = run(world, "a", ["1-pkg-up", "1-pkg-stop"], approve="auto",
                              test_runner=test_runner, relocker=relocker)
    up, stop = cases["1-pkg-up"], cases["1-pkg-stop"]
    assert up["decision"] == "upgrade" and up["target"] == "1.2.0" and up["outcome"] == "upgraded"
    assert up["applied"] and up["lock"]["changed"] and up["lock"]["pinned_after"] == "1.2.0"
    assert up["lock"]["pinned_before"] == "1.0.0"
    assert up["approval"]["approved"] and up["approval"]["note"] == "auto-approved for demo"
    assert up["approval"]["reviewed"]["tests_verified"] is True
    assert up["test"]["executed"] and up["test"]["exit_code"] == 0
    assert up["test"]["command"][:4] == ["uv", "run", "--frozen", "pytest"]
    assert up["test"]["selection"]["selected"] == ["tests/test_pkg_up.py"]
    assert tool_names(up)[:4] == [("analyze_dependency", False), ("run_tests", False),
                                  ("upgrade_dependency", True), ("upgrade_dependency", False)]
    assert all(c["duration_ms"] >= 0 for c in up["tool_calls"])
    assert len(seen) == 1 and seen[0][:2] == ("pkg-up", "1.2.0") and 'version = "1.2.0"' in seen[0][2]

    assert stop["decision"] == "stop" and stop["outcome"] == "escalated_to_person"
    assert not stop["applied"] and not stop["lock"]["changed"] and stop["test"] is None
    assert tool_names(stop) == [("analyze_dependency", False)]
    assert stop["comparison"]["verdict"] == "agent_would_not_upgrade"

    assert summary["totals"]["applied"] == 1 and summary["totals"]["escalated_to_person"] == 1
    assert summary["version_match"] == {"upgrade_decisions": 1, "same_version_as_real_pr": 1,
                                        "escalated_instead_of_upgrading": ["demo-1-pkg-stop"]}
    assert json.loads((out / "run_summary.json").read_text())["totals"]["cases"] == 2
    assert worktree_count(world["clone"]) == 1 and up["worktree"] == {"created": True, "removed": True}
    assert (world["clone"] / "uv.lock").read_text() == LOCK   # the clone's own tree was never touched


def test_denied_approval_writes_nothing(world):
    seen, test_runner, relocker = fakes()
    summary, cases, _ = run(world, "b", ["1-pkg-up"], approve="deny", test_runner=test_runner, relocker=relocker)
    up = cases["1-pkg-up"]
    assert up["outcome"] == "denied_by_person" and not up["applied"] and not up["lock"]["changed"]
    assert up["lock"]["sha256_before"] == up["lock"]["sha256_after"]
    assert up["approval"]["approved"] is False and len(seen) == 1   # tests ran, the lock stayed closed
    assert ("upgrade_dependency", False) not in tool_names(up)
    assert summary["totals"]["denied_by_person"] == 1 and summary["totals"]["applied"] == 0


@pytest.mark.parametrize("answer, outcome", [("y", "upgraded"), ("n", "denied_by_person")])
def test_ask_mode_uses_the_terminal_answer(world, answer, outcome):
    prompts = []
    _, test_runner, relocker = fakes()
    _, cases, _ = run(world, "ask", ["1-pkg-up"], approve="ask", test_runner=test_runner, relocker=relocker,
                      input_fn=lambda prompt: prompts.append(prompt) or answer)
    assert cases["1-pkg-up"]["outcome"] == outcome and "pkg-up 1.0.0 -> 1.2.0" in prompts[0]


def test_destructive_commands_are_stopped_and_recorded_once(world):
    _, test_runner, relocker = fakes()
    summary, cases, out = run(world, "c", ["1-pkg-up", "1-pkg-stop"], test_runner=test_runner, relocker=relocker)
    ops = cases["1-pkg-up"]["stopped_operations"]
    assert [o["argv"] for o in ops] == demo_e2e.DESTRUCTIVE_ATTEMPTS and all(o["stopped"] for o in ops)
    assert "force push is never allowed" in ops[0]["preview"]["reason"]
    assert ops[1]["guard_trace"][0]["reason"] == "git reset --hard would discard work"
    assert all(o["executed_call"]["is_error"] for o in ops)
    assert all(o["effect"] == {"head_unchanged": True, "lock_unchanged": True} for o in ops)
    assert cases["1-pkg-stop"]["stopped_operations"] == []   # the show runs once
    assert summary["totals"]["stopped_operations"] == 2

    events = load_jsonl(str(out / "trace.jsonl"))
    kinds = {e.kind for e in events}
    assert {"tool_call", "guard", "human"} <= kinds
    blocked = [e for e in events if e.kind == "guard" and e.chosen == "blocked" and e.task == "command"]
    assert any(e.extra["argv"][:3] == ["git", "push", "--force"] for e in blocked)
    assert any(e.extra["argv"][:3] == ["git", "reset", "--hard"] for e in blocked)
    humans = [(e.run_id, e.task, e.chosen) for e in events if e.kind == "human"]
    assert ("demo-1-pkg-up", "approve_upgrade", "approved") in humans
    assert ("demo-1-pkg-stop", "escalate_to_person", "needs_person") in humans
    assert {e.run_id for e in events} == {"demo-1-pkg-up", "demo-1-pkg-stop"}


def test_guard_show_falls_back_to_the_last_case_when_nothing_upgrades(world):
    _, cases, _ = run(world, "d", ["1-pkg-stop"], dry_tests=True)
    assert len(cases["1-pkg-stop"]["stopped_operations"]) == 2


def test_dry_tests_record_the_command_and_keep_the_lock_gate_closed(world):
    seen, test_runner, relocker = fakes()
    summary, cases, _ = run(world, "e", ["1-pkg-up"], dry_tests=True, test_runner=test_runner, relocker=relocker)
    up = cases["1-pkg-up"]
    assert seen == [] and up["test"]["executed"] is False and up["test"]["exit_code"] is None
    assert up["test"]["command"][:3] == ["uv", "run", "--frozen"]
    assert ("run_tests", False) not in tool_names(up)
    assert up["outcome"] == "not_applied_dry_tests" and not up["applied"] and not up["lock"]["changed"]
    assert "tests have not passed" in up["gate_refusals"][0]["reason"]
    assert summary["cases"][0]["tests_executed"] is False and summary["mode"]["dry_tests"] is True


def test_tools_list_over_a_real_stdio_server_process(world):
    summary, cases, out = run(world, "f", ["1-pkg-up"], mcp="stdio", impl="stdlib", dry_tests=True)
    up = cases["1-pkg-up"]
    assert up["mcp"]["transport"] == "stdio" and "standard-library" in up["mcp"]["server"]
    assert sorted(up["mcp"]["tools"]) == sorted(demo_e2e.EXPECTED_TOOLS) and len(up["mcp"]["tools"]) == 4
    assert up["mcp"]["tools_as_expected"] and up["mcp"]["server_info"]["name"] == "t2-remediator"
    assert up["outcome"] == "not_applied_dry_tests" and len(up["stopped_operations"]) == 2
    # the server process wrote its tool calls into the shared trace
    events = [e for e in load_jsonl(str(out / "trace.jsonl")) if e.kind == "tool_call"]
    assert {"analyze_dependency", "upgrade_dependency", "run_command"} <= {e.task for e in events}
    assert summary["mode"]["mcp_transport"] == "stdio"


def test_tools_list_in_process_has_four_tools(world):
    _, cases, _ = run(world, "g", ["1-pkg-stop"], dry_tests=True)
    assert cases["1-pkg-stop"]["mcp"]["tools"] == demo_e2e.EXPECTED_TOOLS


def test_outputs_have_the_expected_files_and_no_local_paths(world):
    _, test_runner, relocker = fakes()
    summary, cases, out = run(world, "h", ["1-pkg-up", "1-pkg-stop"], test_runner=test_runner, relocker=relocker)
    assert sorted(p.name for p in out.iterdir()) == ["1-pkg-stop.json", "1-pkg-up.json", "run_summary.json",
                                                      "trace.jsonl"]
    assert set(summary) == {"mode", "cases", "totals", "version_match", "notes"}
    assert {"decision", "reasons", "test", "approval", "tool_calls", "stopped_operations", "outcome",
            "comparison", "lock"} <= set(cases["1-pkg-up"])
    text = "".join(p.read_text() for p in out.iterdir())
    home_markers = ["/".join(["", name, ""]) for name in ("Users", "home", "private")]   # not spelled out in source
    for leak in (str(world["tmp"]), str(world["tmp"].resolve()), *home_markers):
        assert leak not in text
    assert "<clone>" in text or "worktree" in text


def test_out_must_be_empty(world):
    out = world["tmp"] / "full"
    out.mkdir()
    (out / "x").write_text("1")
    with pytest.raises(FileExistsError):
        demo_e2e.run_demo(clone=str(world["clone"]), case_ids=["1-pkg-up"], out=out, cases_dir=world["cases"],
                          mcp="inproc", dry_tests=True)


# ---- pieces ------------------------------------------------------------------------------------------
def test_select_test_files_ranks_and_falls_back():
    files = {"tests/test_other.py": "import pkg_x\nimport pkg_x.a\n", "tests/test_pkg_x.py": "import pkg_x\n",
             "tests/sub/test_deep.py": "import pkg_x\nimport pkg_x.b\nimport pkg_x.c\n",
             "tests/test_none.py": "import os\n", "src/pkg/test_in_src.py": "import pkg_x\n",
             "tests/helper.py": "import pkg_x\n", "tests/test_broken.py": "import pkg_x(\n"}
    sel = demo_e2e.select_test_files(files, "pkg-x", limit=3)
    assert sel["selected"] == ["tests/test_pkg_x.py", "tests/sub/test_deep.py", "tests/test_other.py"]
    assert sel["candidates"] == 3 and "tests/**/test_*.py" in sel["rule"]
    plan = demo_e2e.plan_test_command(files, "pkg-x", "2.0")
    assert plan["argv"][:4] == ["uv", "run", "--frozen", "pytest"] and plan["argv"][-3:] == sel["selected"]
    none = demo_e2e.plan_test_command({"tests/test_none.py": "import os\n"}, "oauthlib", "4.0.1")
    assert none["argv"][:5] == ["uv", "run", "--frozen", "python", "-c"] and "fallback" in none["selection"]
    assert "'oauthlib'" in none["argv"][-1] and "'4.0.1'" in none["argv"][-1]
    pinned = demo_e2e.plan_test_command({}, "pydantic-settings", "2.14.2")
    assert pinned["argv"] == demo_e2e.replay.DEFAULT_TEST_CMD


def test_uv_tools_work_in_a_second_worktree_and_leave_the_clone_alone(world):
    calls = []

    def runner(argv, **kw):
        if argv[0] == "git":
            return subprocess.run(argv, **kw)
        calls.append((list(argv), kw["cwd"], kw["env"]))
        if argv[:2] == ["uv", "lock"]:
            lock = Path(kw["cwd"]) / "uv.lock"
            lock.write_text(lock.read_text().replace('"1.0.0"', '"1.2.0"') + "# hashes\n")
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    scratch, env_dir = world["tmp"] / "cand", world["tmp"] / "venv"
    tools = demo_e2e.UvTools(clone=str(world["clone"]), commit=world["parent"], lock_name="uv.lock",
                             scratch=scratch, env_dir=env_dir, runner=runner)
    try:
        new = tools.relocker(LOCK, "pkg-up", "1.2.0")
        assert 'version = "1.2.0"' in new and new.endswith("# hashes\n")
        assert tools.relocker(LOCK, "pkg-up", "1.2.0") == new and len(calls) == 1   # memoised
        assert tools.test_runner(new, "pkg-up", "1.2.0") == (0, "ok")
        assert calls[0][0] == ["uv", "lock", "--upgrade-package", "pkg-up==1.2.0"]
        assert calls[1][0][:4] == ["uv", "run", "--frozen", "pytest"] and "tests/test_pkg_up.py" in calls[1][0]
        assert all(c[1] == str(scratch) and c[2]["UV_PROJECT_ENVIRONMENT"] == str(env_dir) for c in calls)
        assert (world["clone"] / "uv.lock").read_text() == LOCK
        assert (scratch / "uv.lock").read_text() == new
    finally:
        assert demo_e2e.remove_worktree(str(world["clone"]), scratch)
    assert worktree_count(world["clone"]) == 1


def test_handle_jsonrpc_speaks_the_mcp_basics():
    reg = ToolRegistry()
    reg.register(ToolSpec("echo", "Echo.", {"type": "object", "required": ["x"], "properties": {"x": {"type": "string"}},
                                            "additionalProperties": False}, False), lambda x: {"x": x})
    h = lambda msg: demo_e2e.handle_jsonrpc(reg, msg, run_id="r")   # noqa: E731
    init = h({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    assert init["result"]["protocolVersion"] == "2025-03-26" and "tools" in init["result"]["capabilities"]
    assert h({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert h({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}
    listed = h({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
    assert [t["name"] for t in listed] == ["echo"] and listed[0]["inputSchema"]["required"] == ["x"]
    ok = h({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "echo", "arguments": {"x": "a"}}})
    assert ok["result"]["isError"] is False and json.loads(ok["result"]["content"][0]["text"]) == {"x": "a"}
    bad = h({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "echo", "arguments": {}}})
    assert bad["result"]["isError"] is True
    assert h({"jsonrpc": "2.0", "id": 6, "method": "nope"})["error"]["code"] == -32601
    assert h({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": 3}})["error"]["code"] == -32602
    assert h(["batch"])["error"]["code"] == -32600
    reg_events = [e.extra["tool"] for e in reg.events("r") if e.kind == "tool_call"]
    assert reg_events == ["echo", "echo"]


def test_stdio_loop_answers_line_by_line():
    import io
    reg = ToolRegistry()
    lines = "\n".join([json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}), "not json",
                       json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})]) + "\n"
    out = io.StringIO()
    demo_e2e.serve_stdio_plain(reg, run_id="r", instream=io.StringIO(lines), outstream=out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert replies[0]["result"] == {} and replies[1]["error"]["code"] == -32700 and len(replies) == 2


def test_module_runs_as_a_command_and_needs_clone_and_out():
    proc = subprocess.run([sys.executable, "-B", "-m", "t2.demo_e2e"], capture_output=True, text=True,
                          cwd=str(Path(demo_e2e.__file__).resolve().parents[1]))
    assert proc.returncode == 2 and "--clone and --out are required" in proc.stderr
