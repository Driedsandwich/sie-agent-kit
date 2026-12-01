"""OSV access with an on-disk cache of small trimmed records.

Online access is opt-in (`online=True`); every request is appended to an optional call log so the
total number of network calls can be reported. Tests use the cache only.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

from . import versions

API = "https://api.osv.dev"
DETAILS_LIMIT = 1200


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def trim_vuln(vuln: dict, package: str) -> dict:
    """Keep only what the kit uses, for this package; ranges only (no per-version lists)."""
    want = normalize_name(package)
    ranges, symbols, imports = [], [], []
    for aff in vuln.get("affected", []):
        pkg = aff.get("package", {})
        if pkg.get("ecosystem") != "PyPI" or normalize_name(pkg.get("name", "")) != want:
            continue
        for r in aff.get("ranges", []):
            if r.get("type") in ("ECOSYSTEM", "SEMVER"):
                ranges.append([{k: v for k, v in ev.items()} for ev in r.get("events", [])])
        for imp in aff.get("ecosystem_specific", {}).get("imports", []) or []:
            imports.append(imp.get("path"))
            symbols.extend(imp.get("symbols", []) or [])
    severity = (vuln.get("database_specific") or {}).get("severity")
    return {
        "id": vuln["id"],
        "aliases": sorted(vuln.get("aliases", [])),
        "summary": vuln.get("summary", ""),
        "details": (vuln.get("details") or "")[:DETAILS_LIMIT],
        "severity": severity,
        "ranges": ranges,
        "named_symbols": sorted(set(s for s in symbols if s)),
        "named_imports": sorted(set(p for p in imports if p)),
        "published": vuln.get("published"),
    }


def affects(trimmed: dict, version: str) -> bool | None:
    return versions.in_ranges(version, trimmed["ranges"]) if trimmed["ranges"] else None


def fixed_versions_for(trimmed: dict, version: str) -> list[str]:
    """`fixed` bounds of the ranges that contain `version` (usually one)."""
    out = []
    for events in trimmed["ranges"]:
        if versions.in_ranges(version, [events]):
            out.extend(ev["fixed"] for ev in events if "fixed" in ev)
    return sorted(set(out), key=lambda s: versions.parse(s))


class OsvClient:
    def __init__(self, cache_dir: str | Path, online: bool = False, call_log: str | Path | None = None,
                 pause: float = 0.3):
        self.cache = Path(cache_dir)
        self.online = online
        self.call_log = Path(call_log) if call_log else None
        self.pause = pause
        self.calls = 0

    def _log(self, line: str) -> None:
        self.calls += 1
        if self.call_log:
            with self.call_log.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} osv {line}\n")

    def _post(self, path: str, payload: dict) -> dict:
        self._log(f"POST {path} {payload.get('package', {}).get('name', '')}")
        req = urllib.request.Request(API + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
        time.sleep(self.pause)
        return data

    def package_vulns(self, package: str) -> list[dict]:
        """Every PyPI advisory OSV lists for the package, trimmed. Cached as <package>.json."""
        path = self.cache / f"{normalize_name(package)}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))["vulns"]
        if not self.online:
            raise FileNotFoundError(f"no OSV cache for {package} and online access is off")
        vulns, token = [], None
        while True:
            payload = {"package": {"name": package, "ecosystem": "PyPI"}}
            if token:
                payload["page_token"] = token
            data = self._post("/v1/query", payload)
            vulns.extend(trim_vuln(v, package) for v in data.get("vulns", []))
            token = data.get("next_page_token")
            if not token:
                break
        vulns.sort(key=lambda v: v["id"])
        self.cache.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"package": normalize_name(package), "source": API + "/v1/query",
                                    "vulns": vulns}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return vulns

    def affecting(self, package: str, version: str) -> list[dict]:
        return [v for v in self.package_vulns(package) if affects(v, version)]
