from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_demo_is_identical_across_processes():
    command = [sys.executable, "-B", "examples/surface_demo.py"]
    first = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True, timeout=10)
    second = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True, timeout=10)
    assert first.stdout == second.stdout
    assert first.stderr == second.stderr == ""
    assert '"steps": 3' in first.stdout
    assert '"version": 1' in first.stdout
    assert '"version": 0' in first.stdout


def test_viewer_is_standalone_and_network_disabled():
    text = (ROOT / "viewer/index.html").read_text(encoding="utf-8")
    assert "connect-src 'none'" in text
    assert "default-src 'none'" in text
    assert "<link" not in text and "<style" not in text
    assert "<script src" not in text and "innerHTML" not in text
    assert "textContent" in text and "file.text()" in text


@pytest.mark.skipif(shutil.which("node") is None, reason="optional JS behavior check needs Node")
def test_viewer_loads_rows_totals_errors_and_untrusted_text():
    result = subprocess.run(["node", "tests/surface/viewer_check.js"], cwd=ROOT,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
