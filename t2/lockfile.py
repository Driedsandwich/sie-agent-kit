"""Read and edit pinned versions in `uv.lock` and in `requirements.txt` style files.

Record version (for the surface's optimistic preconditions): `1 + crc32("<pkg>==<pinned>")`, so it
changes whenever the pin changes and is never 0 (0 means "absent" in the surface contract).
"""
from __future__ import annotations

import re
import zlib

from .osv import normalize_name


def detect_format(text: str) -> str:
    return "uv.lock" if "[[package]]" in text else "requirements"


def read_pins(text: str) -> dict[str, list[str]]:
    pins: dict[str, list[str]] = {}
    if detect_format(text) == "uv.lock":
        for block in text.split("[[package]]")[1:]:
            m = re.match(r'\s*name = "([^"]+)"\s*\nversion = "([^"]+)"', block)
            if m:
                pins.setdefault(normalize_name(m.group(1)), []).append(m.group(2))
    else:
        for line in text.splitlines():
            m = re.match(r"^\s*([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*==\s*([^\s;#\\]+)", line)
            if m:
                pins.setdefault(normalize_name(m.group(1)), []).append(m.group(2))
    return pins


def pinned(text: str, package: str) -> str | None:
    found = read_pins(text).get(normalize_name(package), [])
    return found[0] if len(found) == 1 else None   # several pins (forked resolution) -> not decidable


def record_version(package: str, version: str | None) -> int:
    if version is None:
        return 0
    return 1 + zlib.crc32(f"{normalize_name(package)}=={version}".encode())


def set_pin(text: str, package: str, new_version: str) -> str:
    """Return `text` with the single pin of `package` moved to `new_version` (text edit only).

    For uv.lock this edits the version line only; hashes and wheel URLs of that entry become stale,
    so a real run must use `uv lock --upgrade-package <pkg>==<version>` (see Workspace).
    """
    want = normalize_name(package)
    if detect_format(text) == "uv.lock":
        parts = text.split("[[package]]")
        for i, block in enumerate(parts[1:], start=1):
            m = re.match(r'(\s*name = "([^"]+)"\s*\nversion = ")([^"]+)(")', block)
            if m and normalize_name(m.group(2)) == want:
                parts[i] = m.group(1) + new_version + m.group(4) + block[m.end():]
                return "[[package]]".join(parts)
        raise KeyError(package)
    out, done = [], False
    for line in text.splitlines(keepends=True):
        m = re.match(r"^(\s*)([A-Za-z0-9_.\-]+)((?:\[[^\]]*\])?\s*==\s*)([^\s;#\\]+)(.*)$", line, re.S)
        if m and normalize_name(m.group(2)) == want and not done:
            line = f"{m.group(1)}{m.group(2)}{m.group(3)}{new_version}{m.group(5)}"
            done = True
        out.append(line)
    if not done:
        raise KeyError(package)
    return "".join(out)
