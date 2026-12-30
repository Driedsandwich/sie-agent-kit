"""The Track 1 desk page is built offline from a run summary: every case is embedded, the script tag stays intact,
and the page makes no outside request."""
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUMMARY = ROOT / "t1" / "results" / "live_2026-12-02" / "run_summary.json"
PAGE = ROOT / "viewer" / "t1_desk.html"

_spec = importlib.util.spec_from_file_location("build_t1_desk", ROOT / "viewer" / "build_t1_desk.py")
build_t1_desk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_t1_desk)

SLOT = re.compile(r'<script id="summary" type="application/json">(.*?)</script>', re.S)


def _built(tmp_path, summary=None):
    src = tmp_path / "run_summary.json"
    src.write_text(json.dumps(summary if summary is not None else json.loads(SUMMARY.read_text(encoding="utf-8")), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "t1_desk.html"
    assert build_t1_desk.main(["--summary", str(src), "--template", str(PAGE), "--out", str(out)]) == 0
    return out.read_text(encoding="utf-8")


def test_every_case_id_is_embedded_and_round_trips(tmp_path):
    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
    html = _built(tmp_path, summary)
    slots = SLOT.findall(html)
    assert len(slots) == 1
    embedded = json.loads(slots[0])
    ids = [c["case_id"] for c in summary["cases"]]
    assert len(ids) == 5
    assert [c["case_id"] for c in embedded["cases"]] == ids
    for case_id in ids:
        assert case_id in slots[0]


def test_closing_tags_inside_the_data_cannot_end_the_script(tmp_path):
    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
    summary["cases"][0]["outbound"]["text"] = 'x </script><script>alert(1)</script> <!-- y'
    html = _built(tmp_path, summary)
    slots = SLOT.findall(html)
    assert len(slots) == 1
    assert "</" not in slots[0] and "<!--" not in slots[0]
    assert json.loads(slots[0])["cases"][0]["outbound"]["text"] == summary["cases"][0]["outbound"]["text"]
    assert html.count("</script>") == html.count("<script")


def test_page_has_no_outside_url_and_a_strict_policy(tmp_path):
    html = _built(tmp_path)
    assert not re.search(r"https?:", html)
    assert "connect-src 'none'" in html and "default-src 'none'" in html
    assert 'type="file"' in html


def test_committed_page_is_in_step_with_the_summary():
    page = PAGE.read_text(encoding="utf-8")
    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
    embedded = json.loads(SLOT.search(page).group(1))
    assert embedded == summary


def test_a_template_without_the_slot_is_refused():
    try:
        build_t1_desk.build("<html></html>", {"cases": []})
    except ValueError:
        return
    raise AssertionError("expected ValueError")


@pytest.mark.skipif(shutil.which("node") is None, reason="optional JS behavior check needs Node")
@pytest.mark.parametrize("case", ['failed', 'skipped'])
def test_desk_shows_actual_status(case):
    result = subprocess.run(["node", "tests/t1/desk_check.js", case], cwd=ROOT,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
