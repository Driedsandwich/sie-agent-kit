import json
import subprocess
from pathlib import Path

import pytest

from agentkit import sie as sie_mod
from t2 import osv, replay
from t2.cases import build_cases
from t2.gitsrc import DirSource, GitRepo
from t2.retrieval import run as rrun
from t2.retrieval.bm25 import BM25, tokenize
from t2.retrieval.chunker import chunk_source

SRC = '''import pkg

CONST = 1

def load(x):
    """Load things."""
    return pkg.parse(x)

class Box:
    size = 3

    def open(self):
        return pkg.open_box(self)

    def close(self):
        return 0
'''


def test_chunker_splits_functions_methods_and_module():
    ids = [c.qualname for c in chunk_source("m.py", SRC)]
    assert ids == ["load", "Box.open", "Box.close", "Box.<class>", "<module>"]
    assert chunk_source("bad.py", "def (:\n")[0].qualname == "<file>"


def test_bm25_prefers_matching_chunk_and_splits_identifiers():
    assert "open" in tokenize("openBox open_box")
    docs = ["alpha beta", "gamma delta open box", "zzz"]
    assert BM25(docs).top("open box", 1) == [1]


def make_tree(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "a.py").write_text(SRC)
    (tmp_path / "b.py").write_text("def other():\n    return 1\n")
    (tmp_path / "c.py").write_text("import pkg.sub\n\ndef use():\n    return pkg.sub.go()\n")
    return tmp_path


def fake_case():
    return {"case_id": "x-1", "package": "pkg", "pr": {"parent_commit": ""},
            "advisories": [{"summary": "box parsing flaw", "details": "open box handling", "named_symbols": []}],
            "answer": {"import_files": ["a.py", "c.py"]}}


def test_all_arms_run_with_stub_and_embedding_is_optional(tmp_path):
    tree = make_tree(tmp_path)
    snap = rrun.Snapshot(DirSource(tree), "")
    client = sie_mod.StubSIE()
    cfg = rrun.Config({})
    out = rrun.run_case(fake_case(), snap, client, cfg)
    assert out["arms"]["a_sie_embed_then_rerank"] == {"skipped": "T2_EMBED_MODEL is not set"}
    assert out["arms"]["c_read_all_importers"]["recall_all"] == 1.0
    assert out["arms"]["b_grep_package_name"]["recall@5"] == 1.0
    assert "recall@10" in out["arms"]["a_prime_bm25_then_sie_rerank"]
    cfg2 = rrun.Config({"T2_EMBED_MODEL": "stub-embed", "T2_CAND_SOURCE": "grep", "T2_CANDIDATES": "5"})
    out2 = rrun.run_case(fake_case(), snap, client, cfg2)
    assert out2["arms"]["a_sie_embed_then_rerank"]["candidates"] <= 5
    # stub is deterministic
    assert rrun.run_case(fake_case(), snap, client, cfg2)["arms"]["a_sie_embed_then_rerank"]["mrr"] == \
        out2["arms"]["a_sie_embed_then_rerank"]["mrr"]


def test_real_server_url_is_taken_from_environment(monkeypatch):
    monkeypatch.setenv("SIE_BASE_URL", "http://127.0.0.1:9")
    assert type(sie_mod.from_env()).__name__ == "HttpSIE"
    assert rrun.Config({"T2_RERANK_MODEL": "m"}).rerank_model == "m"
    assert rrun.Config({}).rerank_model == "Alibaba-NLP/gte-reranker-modernbert-base"


def test_cli_runs_over_real_case_files_with_a_tree(tmp_path, capsys):
    tree = make_tree(tmp_path / "t")
    cases = tmp_path / "cases"
    cases.mkdir()
    (cases / "1-pkg.json").write_text(json.dumps(fake_case()))
    assert rrun.main(["--cases", str(cases), "--tree", str(tree), "--out", str(tmp_path / "r.json")]) == 0
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["backend"] == "StubSIE" and report["quality_numbers_valid"] is False
    assert "StubSIE is hash noise" in capsys.readouterr().out


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
                               "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo)}).stdout.strip()


def fake_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "app.py").write_text("import pkg\n")
    (repo / "uv.lock").write_text('[[package]]\nname = "pkg"\nversion = "1.0"\n\n[[package]]\nname = "z"\nversion = "2.0"\n')
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    parent = git(repo, "rev-parse", "HEAD")
    (repo / "uv.lock").write_text('[[package]]\nname = "pkg"\nversion = "1.2"\n\n[[package]]\nname = "z"\nversion = "2.0"\n')
    git(repo, "commit", "-q", "-am", "bump")
    return repo, parent, git(repo, "rev-parse", "HEAD")


def test_build_cases_and_replay_on_a_tiny_git_repo(tmp_path):
    repo, parent, merge = fake_repo(tmp_path)
    cache = tmp_path / "osv"
    cache.mkdir()
    (cache / "pkg.json").write_text(json.dumps({"package": "pkg", "vulns": [{
        "id": "GHSA-aaaa-bbbb-cccc", "aliases": ["CVE-2026-0001"], "summary": "flaw", "details": "d",
        "severity": None, "ranges": [[{"introduced": "0"}, {"fixed": "1.2"}]], "named_symbols": [],
        "named_imports": [], "published": "2026-01-01T00:00:00Z"}]}))
    (cache / "z.json").write_text(json.dumps({"package": "z", "vulns": []}))
    pr = {"number": 7, "url": "https://example.invalid/pr/7", "title": "Bump pkg from 1.0 to 1.2",
          "author": "bot", "merged": True, "merged_at": "2026-02-01T00:00:00Z", "merge_commit": merge,
          "head_ref": "dependabot/uv/pkg-1.2", "base_ref": "main", "advisory_ids_in_body": ["CVE-2026-0001"]}
    client = osv.OsvClient(cache, online=False)
    cases, notes = build_cases.build_cases_for_pr("acme/app", pr, GitRepo(repo), client)
    assert [c["package"] for c in cases] == ["pkg"] and not notes
    case = cases[0]
    assert case["pr"]["parent_commit"] == parent and case["answer"]["import_files"] == ["app.py"]
    assert case["label_source"] == "mechanical"
    report = replay.replay(case, str(repo), client, run=False, test_cmd=["true"])
    assert report["comparison"]["verdict"] == "same_version" and report["executed"] is False
    # offline guard: asking for an uncached package without --online fails loudly
    with pytest.raises(FileNotFoundError):
        client.package_vulns("never-cached")


def test_replay_refuses_dangerous_steps(tmp_path):
    out = replay.run_commands([["git", "push", "--force"], ["echo", "hi"]], tmp_path)
    assert "skipped" in out[0] and out[1]["exit_code"] == 0


def test_sie_errors_are_recorded_per_case_not_fatal(tmp_path):
    class Broken(sie_mod.StubSIE):
        def score(self, query, documents, model):
            raise sie_mod.SIEError("boom")

    snap = rrun.Snapshot(DirSource(make_tree(tmp_path)), "")
    out = rrun.run_case(fake_case(), snap, Broken(), rrun.Config({}))
    assert out["arms"]["a_prime_bm25_then_sie_rerank"] == {"error": "boom"}
    assert out["arms"]["b_grep_package_name"]["recall@5"] == 1.0
    assert rrun.summarize([out])["a_prime_bm25_then_sie_rerank"]["skipped"] is True


def test_rerank_is_batched_and_query_is_capped(tmp_path):
    seen = []

    class Spy(sie_mod.StubSIE):
        def score(self, query, documents, model):
            seen.append((len(query), len(documents)))
            return super().score(query, documents, model)

    snap = rrun.Snapshot(DirSource(make_tree(tmp_path)), "")
    chunks = snap.chunks * 20
    rrun._rerank(Spy(), "m", "q" * 10000, chunks)
    assert max(n for n, _ in seen) == rrun.QUERY_CHARS and max(d for _, d in seen) <= rrun.RERANK_BATCH
    assert sum(d for _, d in seen) == len(chunks)


def test_replay_run_with_a_fake_runner_on_a_tiny_repo(tmp_path):
    repo, parent, merge = fake_repo(tmp_path)
    cache = tmp_path / "osv"
    cache.mkdir()
    (cache / "pkg.json").write_text(json.dumps({"package": "pkg", "vulns": [{
        "id": "GHSA-aaaa-bbbb-cccc", "aliases": [], "summary": "flaw", "details": "d", "severity": None,
        "ranges": [[{"introduced": "0"}, {"fixed": "1.2"}]], "named_symbols": [], "named_imports": [],
        "published": "2026-01-01T00:00:00Z"}]}))
    case = {"case_id": "c", "package": "pkg", "from_version": "1.0", "to_version": "1.2",
            "pr": {"parent_commit": parent, "merged_at": "2026-02-01T00:00:00Z"},
            "advisories": [{"id": "GHSA-aaaa-bbbb-cccc"}]}
    calls = []

    def fake_runner(argv, cwd, capture_output, text):
        calls.append(argv)
        if argv[0] == "git":
            return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    report = replay.replay(case, str(repo), osv.OsvClient(cache), run=True, test_cmd=["pytest", "-q"],
                           workdir=tmp_path / "wt", runner=fake_runner)
    assert report["executed"] and report["comparison"]["verdict"] == "same_version"
    assert ["uv", "lock", "--upgrade-package", "pkg==1.2"] in calls and ["pytest", "-q"] in calls
    # a missing uv is reported, not raised
    def no_uv(argv, **kw):
        if argv[0] == "uv":
            raise FileNotFoundError
        return fake_runner(argv, **kw)
    r2 = replay.replay(case, str(repo), osv.OsvClient(cache), run=True, test_cmd=["pytest"],
                       workdir=tmp_path / "wt2", runner=no_uv)
    assert r2["steps"][1]["exit_code"] == 127 and "tests were not run" in r2["steps"][-1]["note"]
