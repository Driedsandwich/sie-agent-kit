"""Decide which dependency upgrades are safe to make, and expose that as agent tools.

Three outcomes per package (see `plan`):
  upgrade  the smallest version inside the current compatibility line that fixes every advisory
           the project still has to care about
  defer    every advisory names the vulnerable functions, the project imports the package, and no
           own-code file refers to any of them (evidence is returned)
  stop     no fixed version exists, or the fix needs a jump across the compatibility line
           (major for >=1.0, minor for 0.x), or the declared constraint forbids it: a person decides

Tools (REST and MCP through agentkit.surface): `analyze_dependency` (read), `run_tests` (read, runs
the injected test runner on a candidate), `upgrade_dependency` and `run_command` (write; dry_run
returns diff + preconditions). The lock file is rewritten only after tests passed for exactly the
candidate text that is about to be written; destructive commands are refused and traced.

`analyze_dependency` also returns `evidence` (own-code chunks that use the package, ranked by a SIE
reranker when a client is given, by BM25 otherwise; see t2/evidence.py). The evidence is computed after
the decision and never changes it.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Callable, Sequence

from agentkit.surface import ToolSpec
from agentkit.surface.registry import ToolRegistry
from agentkit.trace import MemoryTraceSink, TraceEvent

from . import evidence as evidence_mod
from . import imports, lockfile, osv, versions
from .gitsrc import DirSource
from .guard import Blocked, Guard

COMMAND_ALLOWLIST = {"python", "python3", "pytest", "uv"}


def _min_version(vs: Sequence[str]) -> str:
    return min(vs, key=lambda s: versions.parse(s))


def _max_version(vs: Sequence[str]) -> str:
    return max(vs, key=lambda s: versions.parse(s))


def plan(package: str, current: str, vulns: list[dict], *, files: dict[str, str] | None = None,
         declared_spec: str = "", as_of: str | None = None, keep_ids: Sequence[str] = ()) -> dict:
    """Pure decision. `vulns` are trimmed OSV records (t2.osv.trim_vuln); `files` maps path -> source.

    `as_of` (ISO date/time) drops advisories published after that moment, so a replay of an old PR
    sees only what was known then. Advisories without a publish date are kept, and so are the ids in
    `keep_ids` (advisories the PR itself named, whatever OSV's publish date says).
    """
    keep = set(keep_ids)
    if as_of:
        vulns = [v for v in vulns if not v.get("published") or {v["id"], *v["aliases"]} & keep
                 or v["published"][:len(as_of)] <= as_of[:len(v["published"])]]
    result = {"package": osv.normalize_name(package), "current": current, "decision": "no_action",
              "target": None, "reasons": [], "advisories": [], "reach": None}
    if versions.parse(current) is None:
        result.update(decision="stop", reasons=["current version cannot be parsed"])
        return result
    affecting, unknown = [], []
    for v in vulns:
        hit = osv.affects(v, current)
        (affecting if hit else unknown if hit is None else []).append(v)
    if unknown:
        result.update(decision="stop", reasons=[
            f"unsure: {len(unknown)} advisory(ies) cannot be evaluated against {current} "
            f"({', '.join(v['id'] for v in unknown[:3])}); a person must look"])
        return result
    if not affecting:
        result["reasons"].append("no advisory affects the pinned version")
        return result

    import_files: list[str] = []
    if files is not None:
        import_files = imports.label_files(files, package, None)["import_files"]
    result["reach"] = {"scanned_python_files": None if files is None else len(files),
                       "importing_files": import_files, "directly_imported": bool(import_files)}

    needed: list[dict] = []
    for v in sorted(affecting, key=lambda x: x["id"]):
        fixed = osv.fixed_versions_for(v, current)
        entry = {"id": v["id"], "aliases": v["aliases"], "fixed_in": fixed, "named_symbols": v["named_symbols"]}
        if v["named_symbols"] and files is not None and import_files:
            users = [p for p in import_files if imports.uses_symbols(files[p], package, v["named_symbols"])]
            if not users:
                entry.update(decision="defer", why=f"advisory names {v['named_symbols']}; none of "
                             f"{len(import_files)} importing files refers to them")
                result["advisories"].append(entry)
                continue
            entry["referenced_in"] = users
        if not fixed:
            entry.update(decision="stop", why="no fixed version is published for the affected range")
            result["advisories"].append(entry)
            result["reasons"].append(f"{v['id']}: no fixed version")
            continue
        entry.update(decision="upgrade", why="fix exists in the same range list")
        result["advisories"].append(entry)
        needed.append(v)

    if result["reasons"]:
        result["decision"] = "stop"
        return result
    if not needed:
        result["decision"] = "defer"
        result["reasons"].append("every affecting advisory is unreachable from own code (see advisories)")
        return result

    target = _max_version([_min_version(osv.fixed_versions_for(v, current)) for v in needed])
    for _ in range(20):   # a fixed version may itself fall into another advisory's range
        moved = False
        for v in vulns:
            if v in affecting and v not in needed:
                continue   # deferred advisories do not constrain the target
            if osv.affects(v, target):
                fixes = osv.fixed_versions_for(v, target)
                if not fixes:
                    result.update(decision="stop", reasons=[f"{v['id']}: target {target} is affected and has no fix"])
                    return result
                target = _max_version([target, _min_version(fixes)])
                moved = True
        if not moved:
            break
    result["target"] = target
    if not versions.same_compat_line(current, target):
        result.update(decision="stop", reasons=[
            f"fix needs {current} -> {target}, which leaves the compatibility line "
            f"{'.'.join(map(str, versions.compat_line(current)))}.x; a person must decide"])
        return result
    verdict = versions.satisfies(target, declared_spec) if declared_spec else True
    if verdict is False:
        result.update(decision="stop", reasons=[f"declared constraint '{declared_spec}' excludes {target}"])
        return result
    if verdict is None:
        result.update(decision="stop", reasons=[f"declared constraint '{declared_spec}' cannot be evaluated"])
        return result
    result["decision"] = "upgrade"
    result["reasons"].append(f"{current} -> {target} stays inside the compatibility line and fixes "
                             f"{len(needed)} advisory(ies)")
    return result


class Remediator:
    """Holds the workspace, the guard and the tool implementations."""

    def __init__(self, workspace: str | Path, osv_client: osv.OsvClient, *, lock_name: str = "uv.lock",
                 test_runner: Callable[[str, str, str], tuple[int, str]] | None = None,
                 relocker: Callable[[str, str, str], str] | None = None,
                 command_runner: Callable[[Sequence[str]], tuple[int, str]] | None = None,
                 sink=None, run_id: str = "t2", sie=None, rerank_model: str | None = None,
                 evidence_k: int = evidence_mod.DEFAULT_K,
                 evidence_candidates: int = evidence_mod.DEFAULT_CANDIDATES):
        """`sie` (a client with `.score`) and `rerank_model` are optional: without them the evidence is
        ordered by BM25 and the behaviour is otherwise unchanged."""
        self.root = Path(workspace)
        self.lock_path = self.root / lock_name
        self.osv = osv_client
        self.sink = sink if sink is not None else MemoryTraceSink()
        self.run_id = run_id
        self.backup_path = self.root / (lock_name + ".t2-before")
        self.guard = Guard(self.sink, run_id, writable=[self.lock_path, self.backup_path])
        self.test_runner = test_runner
        self.relocker = relocker
        self.command_runner = command_runner
        self.verified: dict[tuple[str, str], str] = {}
        self.source = DirSource(self.root)
        self.sie = sie
        self.rerank_model = (rerank_model or evidence_mod.DEFAULT_RERANKER) if sie is not None else None
        self.evidence_k, self.evidence_candidates = evidence_k, evidence_candidates
        self.last_evidence: dict[str, list[dict]] = {}   # normalized package -> evidence of the last analysis
        self._index: tuple | None = None                 # (files_key, ChunkIndex)

    # -- helpers -------------------------------------------------------------------------------
    def _lock_text(self) -> str:
        return self.lock_path.read_text(encoding="utf-8")

    def _files(self) -> dict[str, str]:
        paths = self.source.python_files()
        return self.source.read_many("", paths)

    def _declared(self, package: str) -> str:
        text = self.source.read_text_or_none("", "pyproject.toml") or ""
        from .cases.build_cases import declared_specs
        for spec in declared_specs(text, package):
            m = re.match(r"^[A-Za-z0-9_.\-]+(?:\[[^\]]*\])?\s*(.*)$", spec)
            if m and m.group(1).strip():
                return m.group(1).strip()
        return ""

    def _plan(self, package: str) -> dict:
        current = lockfile.pinned(self._lock_text(), package)
        if current is None:
            return {"package": osv.normalize_name(package), "current": None, "decision": "stop",
                    "target": None, "reasons": ["package has no single pin in the lock file"],
                    "advisories": [], "reach": None}
        return plan(package, current, self.osv.package_vulns(package), files=self._files(),
                    declared_spec=self._declared(package))

    def _candidate(self, package: str, target: str) -> tuple[str, str, bool]:
        """(text, sha256, ready). For uv.lock the text is the relocker's output (the very text that
        tests run on and that is written); without a relocker only a preview text exists (ready=False)."""
        current = self._lock_text()
        name = osv.normalize_name(package)
        if lockfile.detect_format(current) == "uv.lock":
            if self.relocker is None:
                text = lockfile.set_pin(current, package, target)
                return text, hashlib.sha256(text.encode()).hexdigest(), False
            text = self.relocker(current, name, target)
            return text, hashlib.sha256(text.encode()).hexdigest(), True
        text = lockfile.set_pin(current, package, target)
        return text, hashlib.sha256(text.encode()).hexdigest(), True

    # -- tools ---------------------------------------------------------------------------------
    def analyze_dependency(self, package: str) -> dict:
        result = self._plan(package)
        self._add_evidence(package, result)
        result["evidence_backend"] = (result["evidence_info"] or {}).get("backend")
        return result

    def _chunk_index(self, files: dict[str, str]) -> evidence_mod.ChunkIndex:
        key = evidence_mod.files_key(files)
        if self._index is None or self._index[0] != key:
            self._index = (key, evidence_mod.ChunkIndex(files))
        return self._index[1]

    def _add_evidence(self, package: str, result: dict) -> None:
        """Add `evidence` and `evidence_info` to a plan. Runs after the decision; any failure leaves the
        decision untouched and is reported in `evidence_info`."""
        name = osv.normalize_name(package)
        self.last_evidence.pop(name, None)
        result["evidence"], result["evidence_info"] = [], None
        ids = {a["id"] for a in result["advisories"]}
        if not ids:
            result["evidence_info"] = {"backend": None, "note": "no advisory affects the pinned version; "
                                       "nothing to look for", "decision_unchanged": evidence_mod.DECISION_NOTE}
            return
        try:
            vulns = [v for v in self.osv.package_vulns(package) if v["id"] in ids]
            ev = evidence_mod.gather(self._chunk_index(self._files()), package, vulns, client=self.sie,
                                     model=self.rerank_model, k=self.evidence_k,
                                     candidates=self.evidence_candidates)
        except Exception as exc:   # evidence is optional material: never let it break the analysis
            result["evidence_info"] = {"backend": None, "error": evidence_mod._reason(exc),
                                       "decision_unchanged": evidence_mod.DECISION_NOTE}
            return
        result["evidence"], result["evidence_info"] = ev.items, ev.info
        self.last_evidence[name] = ev.items
        if ev.info["sie_calls"]:
            self._trace_sie(name, ev.info)

    def _trace_sie(self, package: str, info: dict) -> None:
        try:
            step = max((e.step for e in self.sink.events(self.run_id)), default=-1) + 1
            self.sink.emit(TraceEvent(
                run_id=self.run_id, step=step, kind="small_model", task="evidence_rerank", model=info["model"],
                chosen=info["backend"], reason=info["fallback_reason"] or "reranked candidate chunks",
                latency_ms=info["sie_seconds"] * 1000,
                extra={"package": package, "sie_calls": info["sie_calls"], "sie_seconds": info["sie_seconds"],
                       "candidates": info["candidates"], "backend": info["backend"], "cost_unknown": True}))
        except Exception:   # a trace problem must not break the analysis
            pass

    def run_tests(self, package: str, target: str) -> dict:
        if self.test_runner is None:
            self.guard.refuse("run_tests", "no test runner is configured")
        text, sha, ready = self._candidate(package, target)
        if not ready:
            self.guard.refuse("run_tests", "uv.lock candidates must come from a relocker (uv); none is configured")
        code, tail = self.test_runner(text, osv.normalize_name(package), target)
        self.guard.note("run_tests", f"candidate test run exited {code}", package=package, target=target)
        if code == 0:
            self.verified[(osv.normalize_name(package), target)] = sha
        return {"ok": code == 0, "exit_code": code, "candidate_sha256": sha, "output_tail": tail[-400:]}

    def upgrade_dependency(self, package: str, target: str = "", dry_run: bool = False) -> dict:
        name = osv.normalize_name(package)
        decided = self._plan(package)
        chosen = target or decided.get("target") or ""
        if decided["decision"] != "upgrade" or not chosen or (target and target != decided["target"]):
            if dry_run:
                return {"diff": [], "preconditions": [], "plan": decided, "will_apply": False}
            self.guard.refuse("upgrade", f"plan decision is '{decided['decision']}' for target '{chosen}'; "
                              "only the planned upgrade may be applied")
        text, sha, ready = self._candidate(package, chosen)
        relock = f"uv lock --upgrade-package {name}=={chosen}"
        diff = [{"file": self.lock_path.name, "package": name, "from": decided["current"], "to": chosen,
                 "relock_command": relock if lockfile.detect_format(text) == "uv.lock" else None}]
        preconditions = [{"record_id": f"lock/{name}",
                          "version": lockfile.record_version(name, decided["current"])}]
        if dry_run:
            return {"diff": diff, "preconditions": preconditions, "plan": decided, "will_apply": True,
                    "tests_verified": self.verified.get((name, chosen)) == sha}
        if self.verified.get((name, chosen)) != sha:
            self.guard.refuse("upgrade", "tests have not passed for exactly this candidate lock; "
                              "the lock file is not rewritten before they do")
        if not ready:
            self.guard.refuse("upgrade", "uv.lock entries carry hashes; a relocker (uv) is required to write it")
        final = text   # exactly the text the tests ran on
        self.guard.check_write(self.backup_path)
        self.backup_path.write_text(self._lock_text(), encoding="utf-8")
        self.guard.check_write(self.lock_path)
        self.lock_path.write_text(final, encoding="utf-8")
        self.guard.note("upgrade", "lock rewritten after passing tests", package=name, to=chosen)
        return {"diff": diff, "preconditions": preconditions, "applied": True}

    def run_command(self, argv: list, dry_run: bool = False) -> dict:
        argv = [str(a) for a in argv]
        reason = None
        try:
            self.guard.check_command(argv)
            if Path(argv[0]).name not in COMMAND_ALLOWLIST:
                self.guard.refuse("command", f"'{Path(argv[0]).name}' is not an allow-listed program")
        except Blocked as exc:
            reason = str(exc)
            if not dry_run:
                raise
        if dry_run:
            return {"diff": [] if reason else [{"would_run": argv}], "preconditions": [],
                    "blocked": reason is not None, "reason": reason}
        if self.command_runner is None:
            self.guard.refuse("command", "no command runner is configured")
        code, out = self.command_runner(argv)
        return {"diff": [], "preconditions": [], "exit_code": code, "output_tail": out[-400:]}

    # -- surface -------------------------------------------------------------------------------
    def registry(self) -> ToolRegistry:
        reg = ToolRegistry(sink=self.sink)
        pkg = {"type": "string", "minLength": 1}
        reg.register(ToolSpec(
            "analyze_dependency",
            "Read-only. Classify the pinned package as upgrade / defer / stop from OSV and own-code imports; "
            "also returns ranked own-code evidence (it never changes the decision).",
            {"type": "object", "required": ["package"], "properties": {"package": pkg},
             "additionalProperties": False}, False), self.analyze_dependency)
        reg.register(ToolSpec(
            "run_tests", "Run the project's tests against a candidate lock (nothing is written).",
            {"type": "object", "required": ["package", "target"],
             "properties": {"package": pkg, "target": pkg}, "additionalProperties": False},
            False), self.run_tests)
        reg.register(ToolSpec(
            "upgrade_dependency",
            "Rewrite the lock pin to the planned version. Refused unless tests passed for this exact candidate.",
            {"type": "object", "required": ["package"],
             "properties": {"package": pkg, "target": {"type": "string"}}, "additionalProperties": False},
            True), self.upgrade_dependency)
        reg.register(ToolSpec(
            "run_command",
            "Run an allow-listed program (argv list). Force push, reset --hard, checkout --, deletes are refused.",
            {"type": "object", "required": ["argv"],
             "properties": {"argv": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
             "additionalProperties": False}, True), self.run_command)
        return reg
