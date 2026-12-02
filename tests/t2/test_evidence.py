"""Evidence in the agent's path: SIE rerank (or BM25) in analyze_dependency, evidence-driven test selection,
and the demo's `--sie` setting. Offline: a fake client stands in for SIE, no socket is opened."""
import json
import math
import subprocess

import pytest

from agentkit import sie as sie_mod
from agentkit.trace import MemoryTraceSink, load_jsonl
from t2 import demo_e2e, evidence, osv, remediate

GIT = ["git", "-c", "user.name=demo", "-c", "user.email=demo@example.invalid", "-c", "commit.gpgsign=false"]


class ReverseSIE:
    """Scores grow with the position in the batch: the reverse of the BM25 order, so a test can tell that
    the order really came from the reranker. Counts its calls."""

    def __init__(self, fail=None):
        self.calls, self.fail, self.docs = 0, fail, []

    def score(self, query, documents, model):
        self.calls += 1
        self.docs.append((query, list(documents), model))
        if self.fail:
            raise self.fail
        return [float(i + 1) for i in range(len(documents))]


def vuln(vid="V1", fixed="1.2.0", summary="pkg_up parser crash", details="crafted input crashes the parser"):
    return {"id": vid, "aliases": [], "summary": summary, "details": details, "severity": None,
            "ranges": [[{"introduced": "0"}, {"fixed": fixed}]], "named_symbols": [], "named_imports": [],
            "published": "2026-01-01T00:00:00Z"}


def many_chunks_files(n=30):
    body = "".join(f"def f{i}():\n    return pkg_up.parse('x{i}')\n\n\n" for i in range(n))
    return {"src/app.py": "import pkg_up\n\n\n" + body, "src/other.py": "import pkg_up\n\n\ndef g():\n    return pkg_up\n"}


# ---- gather -------------------------------------------------------------------------------------------
def test_rerank_order_differs_from_bm25_and_calls_are_counted():
    index = evidence.ChunkIndex(many_chunks_files(30))
    base = evidence.gather(index, "pkg-up", [vuln()], k=5, candidates=100)
    client = ReverseSIE()
    ranked = evidence.gather(index, "pkg-up", [vuln()], client=client, model="fake/rerank", k=5, candidates=100)
    assert base.info["backend"] == "bm25" and base.info["sie_calls"] == 0 and base.info["model"] is None
    assert ranked.info["backend"] == "sie_rerank" and ranked.info["model"] == "fake/rerank"
    cands = ranked.info["candidates"]
    assert cands > evidence.RERANK_BATCH   # two batches
    assert client.calls == ranked.info["sie_calls"] == math.ceil(cands / evidence.RERANK_BATCH) == 2
    assert [e["score"] for e in ranked.items] == sorted([e["score"] for e in ranked.items], reverse=True)
    assert ranked.items[0]["score"] == float(evidence.RERANK_BATCH)   # the last document of the first batch
    assert [e["path"] + str(e["lines"]) for e in ranked.items] != [e["path"] + str(e["lines"]) for e in base.items]
    # same call shape as retrieval.run._rerank: capped query, capped documents, small batches
    assert all(len(q) <= evidence.QUERY_CHARS and len(d) <= evidence.RERANK_BATCH for q, d, _ in client.docs)
    assert all(len(t) <= evidence.DOC_CHARS for _, d, _ in client.docs for t in d)
    assert client.docs[0][0].startswith("pkg-up\n") and "parser crash" in client.docs[0][0]
    assert ranked.info["sent_chars"] > 0 and ranked.info["sie_seconds"] >= 0 and ranked.info["seconds"] >= 0
    assert ranked.info["read_chars"] > 0
    assert ranked.info["chunks_total"] == len(index.chunks) and ranked.info["decision_unchanged"]


def test_evidence_items_have_path_lines_score_and_a_200_char_excerpt():
    index = evidence.ChunkIndex(many_chunks_files(3))
    ev = evidence.gather(index, "pkg-up", [vuln()], k=2)
    assert len(ev.items) == 2
    for item in ev.items:
        assert set(item) == {"path", "symbol", "lines", "score", "excerpt"}
        assert len(item["lines"]) == 2 and item["lines"][0] <= item["lines"][1]
        assert 0 < len(item["excerpt"]) <= evidence.EXCERPT_CHARS
    long_files = {"src/big.py": "import pkg_up\n\n\ndef big():\n    return pkg_up.parse('" + "z" * 900 + "')\n"}
    big = evidence.gather(evidence.ChunkIndex(long_files), "pkg-up", [vuln()], k=5)
    func = next(e for e in big.items if e["symbol"] == "big")
    assert len(func["excerpt"]) == evidence.EXCERPT_CHARS
    assert big.info["read_chars"] > sum(len(e["excerpt"]) for e in big.items)   # read_chars: whole chunks


@pytest.mark.parametrize("failure, reason", [
    (RuntimeError("https://secret.example/x?key=abc"), "RuntimeError"),
    (sie_mod.SIEError("SIE HTTP 500 (Authorization: [REDACTED])"), "SIE HTTP 500 (Authorization: [REDACTED])"),
])
def test_sie_failure_falls_back_to_bm25_with_a_reason(failure, reason):
    index = evidence.ChunkIndex(many_chunks_files(3))
    base = evidence.gather(index, "pkg-up", [vuln()], k=5)
    client = ReverseSIE(fail=failure)
    ev = evidence.gather(index, "pkg-up", [vuln()], client=client, model="fake/rerank", k=5)
    assert ev.info["backend"] == "bm25" and ev.info["fallback_reason"] == reason
    assert ev.info["sie_calls"] == 1 == client.calls   # the failed call is still counted
    assert ev.items == base.items                      # the BM25 order, same shape
    assert "secret" not in json.dumps(ev.info)


def test_a_reply_that_does_not_match_the_documents_is_a_failure():
    class Short:
        def score(self, query, documents, model):
            return [1.0]

    class Nan:
        def score(self, query, documents, model):
            return [float("nan")] * len(documents)

    index = evidence.ChunkIndex(many_chunks_files(3))
    for client in (Short(), Nan()):
        ev = evidence.gather(index, "pkg-up", [vuln()], client=client, k=3)
        assert ev.info["backend"] == "bm25" and ev.info["fallback_reason"] == "ValueError"


def test_no_candidate_chunk_means_no_sie_call_and_no_sie_label():
    client = ReverseSIE()
    ev = evidence.gather(evidence.ChunkIndex({"src/x.py": "def f():\n    return 1\n"}), "pkg-up", [vuln()],
                         client=client, model="fake/rerank")
    assert ev.items == [] and client.calls == 0 and ev.info["backend"] == "bm25"
    assert "SIE was not called" in ev.info["note"] and ev.info["fallback_reason"] is None


def test_stub_client_is_labelled_as_noise():
    ev = evidence.gather(evidence.ChunkIndex(many_chunks_files(2)), "pkg-up", [vuln()], client=sie_mod.StubSIE(),
                         model="stub/rerank")
    assert ev.info["client"] == "StubSIE" and "hash noise" in ev.info["note"] and ev.info["backend"] == "sie_rerank"


# ---- Remediator.analyze_dependency -----------------------------------------------------------------------
def workspace(tmp_path, files=None):
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "uv.lock").write_text('[[package]]\nname = "pkg-up"\nversion = "1.0.0"\n')
    (root / "pyproject.toml").write_text('dependencies = ["pkg-up>=1.0"]\n')
    for rel, text in (files or many_chunks_files(3)).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "pkg-up.json").write_text(json.dumps({"package": "pkg-up", "vulns": [vuln()]}))
    return root, osv.OsvClient(cache)


def strip_evidence(result):
    return {k: v for k, v in result.items() if k not in ("evidence", "evidence_info", "evidence_backend")}


def test_decision_is_the_same_with_and_without_evidence_or_sie(tmp_path):
    root, osv_client = workspace(tmp_path)
    plain = remediate.Remediator(root, osv_client).analyze_dependency("pkg-up")
    with_sie = remediate.Remediator(root, osv_client, sie=ReverseSIE(), rerank_model="fake/rerank")
    failing = remediate.Remediator(root, osv_client, sie=ReverseSIE(fail=RuntimeError("down")))
    a, b = with_sie.analyze_dependency("pkg-up"), failing.analyze_dependency("pkg-up")
    assert plain["decision"] == "upgrade" and plain["evidence"] and plain["evidence_info"]["backend"] == "bm25"
    assert strip_evidence(a) == strip_evidence(b) == strip_evidence(plain)
    assert a["evidence_info"]["backend"] == "sie_rerank" and b["evidence_info"]["backend"] == "bm25"
    assert b["evidence_info"]["fallback_reason"] == "RuntimeError"
    assert a["evidence"] != plain["evidence"]
    assert remediate.plan("pkg-up", "1.0.0", osv_client.package_vulns("pkg-up"),
                          files={p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*.py")},
                          declared_spec=">=1.0") == strip_evidence(plain)   # the pure decision is untouched


def test_only_analyze_calls_sie_and_the_call_is_traced(tmp_path):
    root, osv_client = workspace(tmp_path)
    client, sink = ReverseSIE(), MemoryTraceSink()
    rem = remediate.Remediator(root, osv_client, sie=client, rerank_model="fake/rerank", sink=sink, run_id="r")
    rem.registry().call("analyze_dependency", {"package": "pkg-up"}, run_id="r")
    calls_after_analyze = client.calls
    assert calls_after_analyze >= 1
    rem.registry().call("upgrade_dependency", {"package": "pkg-up"}, dry_run=True, run_id="r")
    assert client.calls == calls_after_analyze   # the write path never asks SIE
    events = [e for e in sink.events("r") if e.kind == "small_model"]
    assert len(events) == 1 and events[0].model == "fake/rerank" and events[0].task == "evidence_rerank"
    assert events[0].extra["sie_calls"] == calls_after_analyze and events[0].extra["sie_seconds"] >= 0
    assert events[0].extra["cost_unknown"] is True
    assert rem.last_evidence["pkg-up"]


def test_no_affecting_advisory_means_no_evidence_and_no_sie_call(tmp_path):
    root, osv_client = workspace(tmp_path)
    (root / "uv.lock").write_text('[[package]]\nname = "pkg-up"\nversion = "9.9.9"\n')
    client = ReverseSIE()
    out = remediate.Remediator(root, osv_client, sie=client).analyze_dependency("pkg-up")
    assert out["decision"] == "no_action" and out["evidence"] == [] and client.calls == 0
    assert out["evidence_info"]["backend"] is None


def test_evidence_errors_never_break_the_analysis(tmp_path, monkeypatch):
    root, osv_client = workspace(tmp_path)
    monkeypatch.setattr(evidence, "gather", lambda *a, **k: (_ for _ in ()).throw(KeyError("boom")))
    out = remediate.Remediator(root, osv_client).analyze_dependency("pkg-up")
    assert out["decision"] == "upgrade" and out["evidence"] == [] and out["evidence_info"]["error"] == "KeyError"


# ---- test selection ----------------------------------------------------------------------------------------
EVIDENCE = [{"path": "src/other.py"}, {"path": "tests/test_helper_uses.py"}, {"path": "src/pkgx/core/__init__.py"},
            {"path": "src/app.py"}]


def selection_files():
    return {"src/app.py": "import pkg_x\n", "src/other.py": "import pkg_x\n", "src/pkgx/core/__init__.py": "import pkg_x\n",
            "tests/test_app.py": "import app\n", "tests/test_other.py": "from other import f\n",
            "tests/test_core.py": "from pkgx.core import thing\n", "tests/test_unrelated.py": "import os\n",
            "tests/test_broken.py": "import other(\n", "tests/sub/test_nested.py": "import app\n"}


def test_tests_importing_top_ranked_users_are_chosen_in_evidence_order():
    sel = demo_e2e.select_test_files(selection_files(), "pkg-x", limit=3, evidence=EVIDENCE)
    assert sel["rule"] == demo_e2e.TEST_SELECTION_RULE_EVIDENCE and "top-ranked users of the package" in sel["rule"]
    assert sel["selected"] == ["tests/test_other.py", "tests/test_core.py", "tests/test_app.py"]
    assert sel["via"] == {"tests/test_other.py": "src/other.py", "tests/test_core.py": "src/pkgx/core/__init__.py",
                          "tests/test_app.py": "src/app.py"}
    assert sel["evidence_files"] == ["src/other.py", "src/pkgx/core/__init__.py", "src/app.py"]
    assert demo_e2e.select_test_files(selection_files(), "pkg-x", limit=1, evidence=EVIDENCE)["selected"] == \
        ["tests/test_other.py"]   # the existing limit applies


def test_a_test_that_imports_the_package_directly_wins_over_evidence():
    files = {**selection_files(), "tests/test_direct.py": "import pkg_x\n"}
    sel = demo_e2e.select_test_files(files, "pkg-x", evidence=EVIDENCE)
    assert sel["selected"] == ["tests/test_direct.py"] and sel["rule"] == demo_e2e.TEST_SELECTION_RULE


def test_without_direct_tests_or_evidence_the_import_check_remains():
    files = {"src/app.py": "import pkg_x\n", "tests/test_unrelated.py": "import os\n"}
    for evidence_arg in (None, [], [{"path": "src/app.py"}]):
        plan = demo_e2e.plan_test_command(files, "pkg-x", "2.0", evidence_arg)
        assert plan["argv"][3:5] == ["python", "-c"] and "fallback" in plan["selection"]
        assert plan["selection"]["selected"] == [] and "import and version check" in plan["selection"]["rule"]
    plan = demo_e2e.plan_test_command(selection_files(), "pkg-x", "2.0", EVIDENCE)
    assert plan["argv"][-3:] == ["tests/test_other.py", "tests/test_core.py", "tests/test_app.py"]
    assert "fallback" not in plan["selection"]


# ---- the demo ----------------------------------------------------------------------------------------------
def git(repo, *args):
    return subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def world(tmp_path):
    clone = tmp_path / "clone"
    (clone / "src").mkdir(parents=True)
    (clone / "tests").mkdir()
    (clone / "uv.lock").write_text('[[package]]\nname = "pkg-up"\nversion = "1.0.0"\n')
    (clone / "pyproject.toml").write_text('dependencies = ["pkg-up>=1.0"]\n')
    (clone / "src" / "app.py").write_text("import pkg_up\n\n\ndef run():\n    return pkg_up.parse('a')\n")
    (clone / "src" / "helper.py").write_text("import pkg_up\n\n\ndef help():\n    return pkg_up.parse('parser crash')\n")
    (clone / "tests" / "test_app.py").write_text("import app\n\n\ndef test_run():\n    assert app.run\n")
    (clone / "tests" / "test_helper.py").write_text("from helper import help\n\n\ndef test_h():\n    assert help\n")
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "parent")
    parent = git(clone, "rev-parse", "HEAD").strip()
    cases = tmp_path / "cases"
    cache = cases / "osv_cache"
    cache.mkdir(parents=True)
    (cases / "1-pkg-up.json").write_text(json.dumps({
        "case_id": "demo-1-pkg-up", "package": "pkg-up", "from_version": "1.0.0", "to_version": "1.2.0",
        "lock": {"file": "uv.lock"}, "pr": {"number": 1, "parent_commit": parent, "merged_at": "2026-06-01T00:00:00Z"}}))
    (cache / "pkg-up.json").write_text(json.dumps({"package": "pkg-up", "vulns": [vuln()]}))
    return {"clone": clone, "cases": cases, "tmp": tmp_path}


def run_demo(world, name, **kwargs):
    out = world["tmp"] / name
    kwargs.setdefault("mcp", "inproc")
    kwargs.setdefault("dry_tests", True)
    summary = demo_e2e.run_demo(clone=str(world["clone"]), case_ids=["1-pkg-up"], out=out, cases_dir=world["cases"],
                                **kwargs)
    return summary, json.loads((out / "1-pkg-up.json").read_text()), out


def test_demo_sie_none_fills_the_summary_with_bm25_evidence(world):
    summary, case, out = run_demo(world, "none", sie="none")
    row = summary["cases"][0]
    assert row["sie_calls"] == 0 and row["sie_seconds"] == 0 and row["evidence_backend"] == "bm25"
    assert row["evidence_read_chars"] > 0
    assert sorted(row["selected_tests"]) == ["tests/test_app.py", "tests/test_helper.py"]
    assert "top-ranked users of the package" in row["test_selection_rule"]
    assert summary["mode"]["sie"] == {"mode": "none", "model": None, "client": None, "quality_valid": True}
    assert summary["totals"]["sie_calls"] == 0 and case["evidence"] and case["evidence_info"]["backend"] == "bm25"
    assert case["test"]["selection"]["selected"] == row["selected_tests"]
    assert case["test"]["command"][-2:] == row["selected_tests"][-2:] and case["decision"] == "upgrade"
    assert not [e for e in load_jsonl(str(out / "trace.jsonl")) if e.kind == "small_model"]


def test_demo_sie_rerank_with_a_fake_client_reorders_and_traces(world):
    client = ReverseSIE()
    summary, case, out = run_demo(world, "rerank", sie="rerank", sie_client=client, rerank_model="fake/rerank")
    none_summary, none_case, _ = run_demo(world, "none2", sie="none")
    row = summary["cases"][0]
    assert row["evidence_backend"] == "sie_rerank" and row["sie_calls"] == client.calls >= 1
    assert row["sie_seconds"] >= 0 and row["evidence_read_chars"] > 0 and summary["totals"]["sie_calls"] == client.calls
    assert summary["mode"]["sie"]["mode"] == "rerank" and summary["mode"]["sie"]["model"] == "fake/rerank"
    assert case["sie_calls"] == client.calls and case["evidence_backend"] == "sie_rerank"
    assert [e["path"] for e in case["evidence"]] == [e["path"] for e in none_case["evidence"]][::-1]
    assert row["selected_tests"] == none_summary["cases"][0]["selected_tests"][::-1]   # follows the evidence rank
    assert case["decision"] == none_case["decision"] and case["target"] == none_case["target"]
    events = [e for e in load_jsonl(str(out / "trace.jsonl")) if e.kind == "small_model"]
    assert len(events) == 1 and events[0].model == "fake/rerank" and events[0].extra["sie_calls"] == client.calls
    assert "127.0.0.1" not in (out / "run_summary.json").read_text() + (out / "trace.jsonl").read_text()


def test_demo_default_sie_mode_follows_the_environment(monkeypatch):
    assert demo_e2e.default_sie_mode(None) == "none"
    monkeypatch.setenv("SIE_BASE_URL", "http://127.0.0.1:1")
    assert demo_e2e.default_sie_mode(None) == "none"   # model name missing
    monkeypatch.setenv("T2_RERANK_MODEL", "some/reranker")
    assert demo_e2e.default_sie_mode(None) == "rerank" and demo_e2e.default_sie_mode("none") == "none"
    monkeypatch.delenv("SIE_BASE_URL")
    assert demo_e2e.default_sie_mode(None) == "none" and demo_e2e.default_sie_mode(None, sie_client=object()) == "rerank"
    with pytest.raises(ValueError):
        demo_e2e.default_sie_mode("bogus")


def test_demo_mcp_server_process_gets_the_sie_setting_from_its_config(world):
    # no SIE_BASE_URL / SIE_API_KEY (the conftest clears them): the server process builds StubSIE from the
    # config's mode and says so; nothing leaves the machine
    summary, case, out = run_demo(world, "stdio", sie="rerank", mcp="stdio", impl="stdlib", rerank_model="some/reranker")
    row = summary["cases"][0]
    assert case["mcp"]["transport"] == "stdio" and row["sie_calls"] >= 1 and row["evidence_backend"] == "sie_rerank"
    assert summary["mode"]["sie"] == {"mode": "rerank", "model": "some/reranker", "client": "StubSIE",
                                      "quality_valid": False}
    events = [e for e in load_jsonl(str(out / "trace.jsonl")) if e.kind == "small_model"]
    assert len(events) == 1 and events[0].model == "some/reranker"


def test_the_test_that_runs_is_the_one_planned_from_the_evidence(world):
    """build_remediator -> tools.evidence_of -> UvTools.test_runner: the argv that is executed equals the argv
    planned from the analysis (this is the real, non-dry path, with a fake process runner)."""
    calls = []

    def runner(argv, **kw):
        if argv[0] == "git":
            return subprocess.run(argv, **kw)
        calls.append(list(argv))
        if argv[:2] == ["uv", "lock"]:
            lock = demo_e2e.Path(kw["cwd"]) / "uv.lock"
            lock.write_text(lock.read_text().replace('"1.0.0"', '"1.2.0"'))
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    tmp, clone = world["tmp"], world["clone"]
    case = json.loads((world["cases"] / "1-pkg-up.json").read_text())
    cfg = {"workspace": str(clone), "osv_cache": str(world["cases"] / "osv_cache"), "lock_name": "uv.lock",
           "run_id": "wire", "trace_path": str(tmp / "wire.jsonl"), "dry_tests": False, "clone": str(clone),
           "parent_commit": case["pr"]["parent_commit"], "scratch": str(tmp / "cand"), "env_dir": str(tmp / "venv"),
           "sie": {"mode": "none", "model": "x", "candidates": 100}}
    rem = demo_e2e.build_remediator(cfg, runner=runner)
    try:
        plan = rem.analyze_dependency("pkg-up")
        source = demo_e2e.DirSource(clone)
        planned = demo_e2e.plan_test_command(source.read_many("", source.python_files()), "pkg-up", "1.2.0",
                                             plan["evidence"])
        assert planned["selection"]["rule"] == demo_e2e.TEST_SELECTION_RULE_EVIDENCE
        assert rem.run_tests("pkg-up", "1.2.0")["ok"]
        ran = calls[-1]
        assert ran == planned["argv"] and ran[:4] == ["uv", "run", "--frozen", "pytest"]
        assert set(ran[-2:]) == {"tests/test_app.py", "tests/test_helper.py"}
        without = demo_e2e.plan_test_command(source.read_many("", source.python_files()), "pkg-up", "1.2.0")
        assert without["argv"] != ran and without["argv"][3] == "python"   # without evidence: import check only
    finally:
        assert demo_e2e.remove_worktree(str(clone), tmp / "cand")


def test_t2_candidates_environment_reaches_the_evidence_step(world, monkeypatch):
    monkeypatch.setenv("T2_CANDIDATES", "1")
    _, case, _ = run_demo(world, "cand", sie="none")
    assert case["evidence_info"]["candidates"] == 1 and len(case["evidence"]) == 1
    assert case["evidence_backend"] == "bm25"


def test_test_files_are_not_evidence():
    from t2.evidence import is_test_path
    assert is_test_path("tests/server/test_workers.py") and is_test_path("src/pkg/conftest.py")
    assert is_test_path("src/pkg/test_utils.py") and is_test_path("pkg/testing/fixtures.py")
    assert not is_test_path("src/prefect/_internal/compatibility/starlette.py")
    assert not is_test_path("src/prefect/settings/models/testing.py")
