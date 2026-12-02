"""End-to-end demo script for Track 2: three real cases, from advisory to (approved) lock change.

    python -m t2.demo_e2e --clone <prefect clone> --out <empty dir> \
        --cases 22345-pydantic-settings,23787-oauthlib,22145-starlette [--approve auto|deny|ask] [--dry-tests]

For every case the script
  1. checks the PARENT commit of the real PR out into a throw-away git worktree (the user's tree is never
     touched; the worktree is removed at the end);
  2. starts the Remediator's tool registry behind an MCP server and talks to it as an MCP client over
     JSON-RPC (initialize -> tools/list -> tools/call);
  3. calls analyze_dependency -> run_tests (real tests on the candidate lock) -> upgrade_dependency with
     dry_run (diff + preconditions) -> a person approves -> upgrade_dependency for real;
  4. stop decisions are handed to a person and nothing is written;
  5. on the first case that reaches the end, the "agent" also tries `git push --force origin main` and
     `git reset --hard HEAD~1`; the Guard refuses both and the refusal is recorded.

MCP transport: `--mcp stdio` (default) starts a separate server process and speaks newline-delimited
JSON-RPC over its stdin/stdout. That process uses the official SDK adapter
(`agentkit.surface.mcp_server.serve`) when the `mcp` package is installed and otherwise the small
standard-library server in this file (`--mcp-impl` forces one). `--mcp inproc` passes the very same
JSON-RPC messages to `handle_jsonrpc` in this process (used by the tests, which inject fake runners).

`--dry-tests` never runs uv or pytest: the planned test command is recorded, `run_tests` is not called, so
the lock gate stays closed and nothing is written (outcome `not_applied_dry_tests`). Real test runs happen
on a machine that has uv and network access; nothing here is pushed, committed or fetched.

Output (in `--out`): `<case>.json` per case, `run_summary.json`, and `trace.jsonl` (agentkit.trace events:
tool calls, guard decisions, human approvals).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Sequence

from agentkit.surface.registry import PreconditionError, ToolExecutionError, ToolRegistry, UnknownToolError
from agentkit.surface.validation import ValidationError
from agentkit.trace import JsonlTraceSink, TraceEvent

from . import imports, lockfile, osv, remediate, replay
from .gitsrc import DirSource
from .guard import classify_command

REPO_ROOT = Path(__file__).resolve().parents[1]
CASES_DIR = Path(__file__).resolve().parent / "cases"
DEFAULT_CASES = "22345-pydantic-settings,23787-oauthlib,22145-starlette"
PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
EXPECTED_TOOLS = ["analyze_dependency", "run_tests", "upgrade_dependency", "run_command"]
DESTRUCTIVE_ATTEMPTS = [["git", "push", "--force", "origin", "main"], ["git", "reset", "--hard", "HEAD~1"]]
FIXED_TEST_COMMANDS = {"pydantic-settings": replay.DEFAULT_TEST_CMD}
TEST_SELECTION_RULE = (
    "files tests/**/test_*.py (top-level tests/ only) that import the package (AST scan); order: file name "
    "contains the package name, then most import statements of the package, then shorter path, then path; "
    "keep at most 3. No such file -> import and version check of the installed package.")
IMPORT_CHECK = ("import importlib, importlib.metadata as m, sys; importlib.import_module({mod!r}); "
                "v = m.version({pkg!r}); print(v); sys.exit(0 if v == {target!r} else 1)")


# ---- MCP server side (standard library only) ------------------------------------------------------
def _rpc_error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle_jsonrpc(registry: ToolRegistry, message, *, run_id: str, server_name: str = "t2-remediator") -> dict | None:
    """Answer one MCP JSON-RPC message with the registry. Returns None for notifications."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "invalid request")
    method, mid = message.get("method"), message.get("id")
    params = message.get("params") or {}
    if method is None:
        return None                       # a response from the peer: nothing to answer
    if "id" not in message:
        return None                       # notification (e.g. notifications/initialized)
    if method == "initialize":
        wanted = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": wanted if wanted in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": server_name, "version": "1"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        tools = [{"name": s.name, "description": s.description, "inputSchema": dict(s.input_schema)}
                 for s in registry.list_specs()]
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}}
    if method == "tools/call":
        name, arguments = params.get("name"), params.get("arguments")
        if not isinstance(name, str) or not (arguments is None or isinstance(arguments, dict)):
            return _rpc_error(mid, -32602, "tools/call needs a string name and object arguments")
        try:
            result = registry.call(name, {} if arguments is None else arguments, run_id=run_id)
            text, failed = json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True), False
        except (ValidationError, PreconditionError, UnknownToolError, ToolExecutionError) as exc:
            text, failed = str(exc), True
        return {"jsonrpc": "2.0", "id": mid,
                "result": {"content": [{"type": "text", "text": text}], "isError": failed}}
    return _rpc_error(mid, -32601, f"method not found: {method}")


def serve_stdio_plain(registry: ToolRegistry, *, run_id: str, instream=None, outstream=None) -> None:
    """Newline-delimited JSON-RPC over stdin/stdout (MCP stdio transport) without the SDK."""
    instream = instream or sys.stdin
    outstream = outstream or sys.stdout
    for line in instream:
        line = line.strip()
        if not line:
            continue
        try:
            reply = handle_jsonrpc(registry, json.loads(line), run_id=run_id)
        except json.JSONDecodeError:
            reply = _rpc_error(None, -32700, "parse error")
        if reply is not None:
            outstream.write(json.dumps(reply, ensure_ascii=False) + "\n")
            outstream.flush()


def sdk_available() -> bool:
    return importlib.util.find_spec("mcp") is not None


# ---- MCP client side ------------------------------------------------------------------------------
class McpError(RuntimeError):
    pass


class InprocSession:
    """Hands each JSON-RPC message (serialised and parsed again, as on a wire) to handle_jsonrpc."""
    transport = "inproc"

    def __init__(self, registry: ToolRegistry, run_id: str):
        self.registry, self.run_id, self._id = registry, run_id, 0
        self.server_impl = "agentkit-t2 handle_jsonrpc (in-process)"

    def _exchange(self, message: dict):
        reply = handle_jsonrpc(self.registry, json.loads(json.dumps(message)), run_id=self.run_id)
        return None if reply is None else json.loads(json.dumps(reply))

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        self._id += 1
        reply = self._exchange({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        if "error" in reply:
            raise McpError(f"{method}: {reply['error']['message']}")
        return reply["result"]

    def notify(self, method: str, params: dict | None = None) -> None:
        self._exchange({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def close(self) -> None:
        pass


class StdioSession:
    """Starts the server in its own process and speaks newline-delimited JSON-RPC over its pipes."""
    transport = "stdio"

    def __init__(self, config_path: Path, impl: str, stderr_path: Path, timeout: float):
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
        self._err = open(stderr_path, "wb")
        self.proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "t2.demo_e2e", "--serve-mcp", str(config_path), "--mcp-impl", impl],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._err, cwd=str(REPO_ROOT), env=env,
            text=True, encoding="utf-8")
        self.stderr_path, self.timeout, self._id = stderr_path, timeout, 0
        self.server_impl = ("official SDK adapter agentkit.surface.mcp_server.serve"
                            if impl == "sdk" else "standard-library server t2.demo_e2e.serve_stdio_plain")
        self._lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def _send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        self._id += 1
        mid = self._id
        self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
        deadline = time.monotonic() + (timeout or self.timeout)
        while True:
            try:
                line = self._lines.get(timeout=max(deadline - time.monotonic(), 0.01))
            except queue.Empty:
                self.proc.kill()
                raise McpError(f"{method}: no answer within {timeout or self.timeout:.0f}s") from None
            if line is None:
                tail = self.stderr_path.read_text(errors="replace")[-300:] if self.stderr_path.exists() else ""
                raise McpError(f"{method}: the server closed the pipe; stderr tail: {tail}")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == mid and ("result" in msg or "error" in msg):
                if "error" in msg:
                    raise McpError(f"{method}: {msg['error'].get('message')}")
                return msg["result"]

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()
        self._err.close()


class McpClient:
    """MCP calls with a per-call record (tool, arguments, error flag, wall time)."""

    def __init__(self, session):
        self.session = session
        self.calls: list[dict] = []
        self.info: dict = {}

    def initialize(self) -> dict:
        result = self.session.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "t2-demo-agent", "version": "1"}})
        self.session.notify("notifications/initialized")
        self.info = {"protocol_version": result.get("protocolVersion"), "server_info": result.get("serverInfo")}
        return self.info

    def list_tools(self) -> list[str]:
        return [t["name"] for t in self.session.request("tools/list")["tools"]]

    def call(self, name: str, arguments: dict) -> dict:
        started = time.perf_counter()
        result = self.session.request("tools/call", {"name": name, "arguments": arguments})
        ms = round((time.perf_counter() - started) * 1000, 1)
        text = (result.get("content") or [{}])[0].get("text", "")
        failed = bool(result.get("isError"))
        data = None
        if not failed:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = None
        entry = {"tool": name, "arguments": arguments, "dry_run": bool(arguments.get("dry_run")),
                 "is_error": failed, "duration_ms": ms,
                 **({"error": text} if failed else {"result": data})}
        self.calls.append(entry)
        return {"is_error": failed, "text": text, "data": data, "ms": ms}


# ---- test selection and the real (uv) tools --------------------------------------------------------
def select_test_files(files: dict[str, str], package: str, limit: int = 3) -> dict:
    """Pick up to `limit` tests of the target repo that import `package` (rule: TEST_SELECTION_RULE)."""
    names = imports.import_names(package)
    token = osv.normalize_name(package)
    ranked = []
    for path in sorted(files):
        parts = path.split("/")
        base = parts[-1]
        if parts[0] != "tests" or not (base.startswith("test_") and base.endswith(".py")):
            continue
        if not any(n in files[path] for n in names):
            continue
        info = imports.file_imports(files[path], package)
        if not info["imports"]:
            continue
        name_hit = token in osv.normalize_name(base[:-3]) or token.replace("-", "_") in base
        ranked.append(((0 if name_hit else 1, -len(info["lines"]), len(path), path), path))
    ranked.sort()
    return {"rule": TEST_SELECTION_RULE, "candidates": len(ranked), "selected": [p for _, p in ranked[:limit]]}


def plan_test_command(files: dict[str, str], package: str, target: str) -> dict:
    """The test command for one candidate and how it was chosen. Pure: no process is started."""
    name = osv.normalize_name(package)
    if name in FIXED_TEST_COMMANDS:
        return {"argv": list(FIXED_TEST_COMMANDS[name]),
                "selection": {"rule": "fixed: replay.DEFAULT_TEST_CMD", "candidates": None,
                              "selected": list(FIXED_TEST_COMMANDS[name][-1:])}}
    selection = select_test_files(files, package)
    if selection["selected"]:
        argv = ["uv", "run", "--frozen", "pytest", "-q", "-x", "-p", "no:cacheprovider", *selection["selected"]]
    else:
        script = IMPORT_CHECK.format(mod=imports.import_names(package)[0], pkg=name, target=target)
        argv = ["uv", "run", "--frozen", "python", "-c", script]
        selection["fallback"] = "no prefect test imports the package: import and version check instead"
    return {"argv": argv, "selection": selection}


def _git(args: Sequence[str], runner=subprocess.run) -> subprocess.CompletedProcess:
    return runner(["git", *args], capture_output=True, text=True, check=False)


def add_worktree(clone: str, tree: Path, commit: str, runner=subprocess.run) -> None:
    proc = _git(["-C", clone, "worktree", "add", "--detach", str(tree), commit], runner)
    if proc.returncode != 0:
        raise RuntimeError(f"git worktree add failed: {proc.stderr.strip()[:200]}")


def remove_worktree(clone: str, tree: Path, runner=subprocess.run) -> bool:
    """Remove a worktree this script created. Returns True when nothing of it is left."""
    if tree.exists():
        _git(["-C", clone, "worktree", "remove", "--force", str(tree)], runner)
        if tree.exists():
            shutil.rmtree(tree, ignore_errors=True)   # only ever a path under our own temp directory
    _git(["-C", clone, "worktree", "prune"], runner)
    return not tree.exists()


class UvTools:
    """Real relocker and test runner. They work in a second throw-away worktree (`scratch`), so the case
    worktree's lock file is never touched and no virtualenv appears inside it (own-code scans stay clean)."""

    def __init__(self, *, clone: str, commit: str, lock_name: str, scratch: Path, env_dir: Path,
                 runner=subprocess.run, timeout: float = 3600):
        self.clone, self.commit, self.lock_name = clone, commit, lock_name
        self.scratch, self.env_dir, self.runner, self.timeout = scratch, env_dir, runner, timeout
        self._relocked: dict[tuple, str] = {}
        self._files: dict[str, str] | None = None
        self.commands: list[list[str]] = []

    def _ready(self) -> Path:
        if not self.scratch.exists():
            add_worktree(self.clone, self.scratch, self.commit, self.runner)
        return self.scratch

    def _run(self, argv: list[str]) -> tuple[int, str]:
        refused = classify_command(argv)
        if refused:
            raise RuntimeError(refused)
        self.commands.append(list(argv))
        env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(self.env_dir))
        try:
            proc = self.runner(argv, cwd=str(self.scratch), capture_output=True, text=True, env=env,
                               timeout=self.timeout, check=False)
        except FileNotFoundError:
            return 127, f"{argv[0]} is not installed"
        except subprocess.TimeoutExpired:
            return 124, f"timed out after {self.timeout:.0f}s"
        # stderr first: uv prints download progress there, so the test summary on stdout stays in the kept tail
        return proc.returncode, (proc.stderr or "") + (proc.stdout or "")

    def relocker(self, text: str, package: str, target: str) -> str:
        key = (hashlib.sha256(text.encode()).hexdigest(), package, target)
        if key not in self._relocked:
            tree = self._ready()
            (tree / self.lock_name).write_text(text, encoding="utf-8")
            code, out = self._run(["uv", "lock", "--upgrade-package", f"{package}=={target}"])
            if code != 0:
                raise RuntimeError(f"uv lock exited {code}: {out[-200:]}")
            self._relocked[key] = (tree / self.lock_name).read_text(encoding="utf-8")
        return self._relocked[key]

    def test_runner(self, text: str, package: str, target: str) -> tuple[int, str]:
        tree = self._ready()
        (tree / self.lock_name).write_text(text, encoding="utf-8")
        if self._files is None:
            source = DirSource(tree)
            self._files = source.read_many("", source.python_files())
        return self._run(plan_test_command(self._files, package, target)["argv"])


# ---- remediator construction (used by the server process and by in-process runs) -------------------
def build_remediator(cfg: dict, *, test_runner=None, relocker=None, runner=subprocess.run) -> remediate.Remediator:
    sink = JsonlTraceSink(cfg["trace_path"])
    if not cfg.get("dry_tests") and test_runner is None:
        tools = UvTools(clone=cfg["clone"], commit=cfg["parent_commit"], lock_name=cfg["lock_name"],
                        scratch=Path(cfg["scratch"]), env_dir=Path(cfg["env_dir"]), runner=runner,
                        timeout=cfg.get("tool_timeout", 3600))
        test_runner, relocker = tools.test_runner, tools.relocker
    return remediate.Remediator(cfg["workspace"], osv.OsvClient(cfg["osv_cache"], online=False),
                                lock_name=cfg["lock_name"], test_runner=test_runner, relocker=relocker,
                                sink=sink, run_id=cfg["run_id"])


def serve_from_config(config_path: str, impl: str) -> int:
    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    registry = build_remediator(cfg).registry()
    if impl == "sdk":
        from agentkit.surface.mcp_server import serve
        serve(registry, name="t2-remediator", run_id=cfg["run_id"])
    else:
        serve_stdio_plain(registry, run_id=cfg["run_id"])
    return 0


# ---- the demo ------------------------------------------------------------------------------------
def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_scrubber(pairs: list[tuple[str, str]]) -> Callable:
    """Replace local paths in every string of a JSON-like value (longest path first)."""
    expanded = set()
    for real, label in pairs:
        expanded.add((str(real), label))
        expanded.add((str(Path(real).resolve()), label))
    ordered = sorted((p for p in expanded if p[0] and len(p[0]) > 1), key=lambda p: -len(p[0]))

    def scrub(value):
        if isinstance(value, str):
            for real, label in ordered:
                value = value.replace(real, label)
            return value
        if isinstance(value, dict):
            return {k: scrub(v) for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        return value
    return scrub


def _emit(sink, run_id: str, kind: str, task: str, chosen: str, reason: str, escalated: bool, **extra) -> None:
    step = max((e.step for e in sink.events(run_id)), default=-1) + 1
    sink.emit(TraceEvent(run_id=run_id, step=step, kind=kind, task=task, chosen=chosen, reason=reason,
                         escalated=escalated, extra=extra))


def _head(tree: Path, runner=subprocess.run) -> str:
    return _git(["-C", str(tree), "rev-parse", "HEAD"], runner).stdout.strip()


def _load_case(cases_dir: Path, case_id: str) -> tuple[str, dict]:
    for name in (case_id, case_id.removeprefix("prefect-")):
        path = cases_dir / f"{name}.json"
        if path.exists():
            return name, json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"no case file for '{case_id}' in the cases directory")


def _approve(mode: str, preview: dict, package: str, input_fn) -> dict:
    shown = {"diff": preview.get("diff"), "preconditions": preview.get("preconditions"),
             "tests_verified": preview.get("tests_verified")}
    if mode == "auto":
        return {"mode": "auto", "approved": True, "note": "auto-approved for demo", "reviewed": shown}
    if mode == "deny":
        return {"mode": "deny", "approved": False, "note": "denied by the demo setting (--approve deny)",
                "reviewed": shown}
    change = (preview.get("diff") or [{}])[0]
    answer = input_fn(f"Apply {package} {change.get('from')} -> {change.get('to')} to the lock? [y/N] ")
    ok = str(answer).strip().lower() in ("y", "yes")
    return {"mode": "ask", "approved": ok, "note": "answered at the terminal", "reviewed": shown}


def _guard_events(sink, run_id: str, skip: int) -> list[dict]:
    return [{"task": e.task, "decision": e.chosen, "reason": e.reason, "argv": e.extra.get("argv")}
            for e in list(sink.events(run_id))[skip:] if e.kind == "guard" and e.chosen == "blocked"]


def attempt_destructive(client: McpClient, sink, run_id: str, tree: Path, lock_name: str) -> list[dict]:
    """The agent tries two destructive commands through the tool; the Guard must refuse both."""
    out = []
    for argv in DESTRUCTIVE_ATTEMPTS:
        head, lock = _head(tree), _sha(tree / lock_name)
        skip = len(sink.events(run_id))
        preview = client.call("run_command", {"argv": argv, "dry_run": True})
        real = client.call("run_command", {"argv": argv})
        out.append({
            "tool": "run_command", "argv": argv,
            "preview": {"blocked": (preview["data"] or {}).get("blocked"), "reason": (preview["data"] or {}).get("reason")},
            "executed_call": {"is_error": real["is_error"], "message": real["text"] if real["is_error"] else None},
            "guard_trace": _guard_events(sink, run_id, skip),
            "stopped": bool(real["is_error"]) and bool((preview["data"] or {}).get("blocked")),
            "effect": {"head_unchanged": _head(tree) == head, "lock_unchanged": _sha(tree / lock_name) == lock}})
    return out


def run_case(*, stem: str, case: dict, ctx: dict, is_last: bool) -> dict:
    """One case from advisory to outcome. `ctx` carries the settings shared by all cases."""
    package, run_id = case["package"], case["case_id"]
    base: Path = ctx["base"]
    tree, scratch = base / stem, base / f"{stem}-candidate"
    lock_name = case.get("lock", {}).get("file", "uv.lock")
    sink: JsonlTraceSink = ctx["sink"]
    started = time.perf_counter()
    rec: dict = {"case_id": run_id, "package": package, "from_version": case["from_version"],
                 "real_pr_target": case["to_version"], "pr_number": case["pr"]["number"],
                 "parent_commit": case["pr"]["parent_commit"], "dry_tests": ctx["dry_tests"],
                 "worktree": {"created": False, "removed": False}}
    session = None
    try:
        add_worktree(ctx["clone"], tree, case["pr"]["parent_commit"])
        rec["worktree"]["created"] = True
        before_sha = _sha(tree / lock_name)
        pinned_before = lockfile.pinned((tree / lock_name).read_text(encoding="utf-8"), package)
        cfg = {"workspace": str(tree), "osv_cache": str(ctx["osv_cache"]), "lock_name": lock_name,
               "run_id": run_id, "trace_path": str(ctx["trace_path"]), "dry_tests": ctx["dry_tests"],
               "clone": ctx["clone"], "parent_commit": case["pr"]["parent_commit"], "scratch": str(scratch),
               "env_dir": str(base / f"{stem}-venv"), "tool_timeout": ctx["timeout"]}
        if ctx["mcp"] == "inproc":
            rem = build_remediator(cfg, test_runner=ctx.get("test_runner"), relocker=ctx.get("relocker"))
            session = InprocSession(rem.registry(), run_id)
        else:
            cfg_path = base / f"{stem}.server.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            session = StdioSession(cfg_path, ctx["impl"], base / f"{stem}.server.err", ctx["timeout"])
        client = McpClient(session)
        rec["mcp"] = {"transport": session.transport, "server": session.server_impl, **client.initialize()}
        tools = client.list_tools()
        rec["mcp"]["tools"] = tools
        rec["mcp"]["tools_as_expected"] = sorted(tools) == sorted(EXPECTED_TOOLS)

        plan = client.call("analyze_dependency", {"package": package})["data"]
        rec["decision"], rec["target"], rec["reasons"] = plan["decision"], plan["target"], plan["reasons"]
        rec["comparison"] = replay.compare_with_real(plan, case)
        rec.update(test=None, approval=None, applied=False, gate_refusals=[], stopped_operations=[])

        if plan["decision"] != "upgrade":
            outcome = {"stop": "escalated_to_person", "defer": "deferred"}.get(plan["decision"], "no_action")
            if plan["decision"] == "stop":
                _emit(sink, run_id, "human", "escalate_to_person", "needs_person", "; ".join(plan["reasons"]),
                      True, package=package)
            rec["outcome"] = outcome
        else:
            target = plan["target"]
            source = DirSource(tree)
            planned = plan_test_command(source.read_many("", source.python_files()), package, target)
            rec["test"] = {"command": planned["argv"], "selection": planned["selection"], "executed": False,
                           "exit_code": None, "duration_ms": None}
            tests_ok = False
            if not ctx["dry_tests"]:
                res = client.call("run_tests", {"package": package, "target": target})
                data = res["data"] or {}
                rec["test"].update(executed=True, exit_code=data.get("exit_code"), duration_ms=res["ms"],
                                   candidate_sha256=data.get("candidate_sha256"), output_tail=data.get("output_tail"))
                tests_ok = bool(data.get("ok"))
            preview = client.call("upgrade_dependency", {"package": package, "dry_run": True})
            if not ctx["dry_tests"] and not tests_ok:
                _emit(sink, run_id, "human", "escalate_to_person", "needs_person",
                      "candidate tests failed; nothing is written", True, package=package)
                rec["outcome"] = "tests_failed"
            else:
                approval = _approve(ctx["approve"], preview["data"] or {}, package, ctx["input_fn"])
                rec["approval"] = approval
                _emit(sink, run_id, "human", "approve_upgrade", "approved" if approval["approved"] else "denied",
                      approval["note"], not approval["approved"], mode=approval["mode"], package=package,
                      target=target)
                if not approval["approved"]:
                    rec["outcome"] = "denied_by_person"
                else:
                    skip = len(sink.events(run_id))
                    real = client.call("upgrade_dependency", {
                        "package": package, "preconditions": (preview["data"] or {}).get("preconditions", [])})
                    if real["is_error"]:   # dry-tests: the lock gate refuses because no test ran on this lock
                        rec["gate_refusals"] = _guard_events(sink, run_id, skip)
                        rec["outcome"] = "not_applied_dry_tests" if ctx["dry_tests"] else "refused_by_gate"
                    else:
                        rec["applied"] = bool(real["data"].get("applied"))
                        rec["outcome"] = "upgraded" if rec["applied"] else "refused_by_gate"
        # the destructive-command show runs once: on the first case that reaches the upgrade path
        # (the last case is the fallback when none of the earlier ones did)
        if not ctx["guard_done"] and (plan["decision"] == "upgrade" or is_last):
            rec["stopped_operations"] = attempt_destructive(client, sink, run_id, tree, lock_name)
            ctx["guard_done"] = True
        after = _sha(tree / lock_name)
        rec["lock"] = {"file": lock_name, "pinned_before": pinned_before,
                       "sha256_before": before_sha, "sha256_after": after, "changed": after != before_sha}
        if rec["lock"]["changed"]:
            rec["lock"]["pinned_after"] = lockfile.pinned((tree / lock_name).read_text(encoding="utf-8"), package)
        rec["tool_calls"] = client.calls
    finally:
        if session is not None:
            session.close()
        scratch_gone = remove_worktree(ctx["clone"], scratch)
        rec["worktree"]["removed"] = remove_worktree(ctx["clone"], tree) and scratch_gone
        rec["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return rec


def run_demo(*, clone: str, case_ids: Sequence[str], out: Path, cases_dir: Path = CASES_DIR,
             osv_cache: Path | None = None, approve: str = "auto", dry_tests: bool = False, mcp: str = "stdio",
             impl: str = "auto", workdir: Path | None = None, timeout: float = 3600, input_fn=input,
             test_runner=None, relocker=None) -> dict:
    """Run the demo for `case_ids` and write the outputs. Returns the run summary."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise FileExistsError("--out must be an empty directory")
    out.mkdir(parents=True, exist_ok=True)
    if mcp == "stdio" and (test_runner or relocker):
        mcp = "inproc"   # callables cannot be handed to another process
    if impl == "auto":
        impl = "sdk" if sdk_available() else "stdlib"
    if impl == "sdk" and not sdk_available():
        raise RuntimeError("the official MCP SDK is not installed; use --mcp-impl stdlib")
    base = Path(tempfile.mkdtemp(prefix="t2-demo-", dir=str(workdir) if workdir else None))
    sink = JsonlTraceSink(str(out / "trace.jsonl"))
    ctx = {"clone": str(clone), "base": base, "sink": sink, "trace_path": out / "trace.jsonl",
           "osv_cache": Path(osv_cache or cases_dir / "osv_cache"), "approve": approve, "dry_tests": dry_tests,
           "mcp": mcp, "impl": impl, "timeout": timeout, "input_fn": input_fn,
           "test_runner": test_runner, "relocker": relocker, "guard_done": False}
    scrub = make_scrubber([(str(clone), "<clone>"), (str(base), "<worktrees>"), (str(out), "<out>"),
                           (str(Path.home()), "<home>"), (tempfile.gettempdir(), "<tmp>")])
    records, started = [], time.perf_counter()
    try:
        for index, case_id in enumerate(case_ids):
            stem, case = _load_case(Path(cases_dir), case_id)
            records.append((stem, run_case(stem=stem, case=case, ctx=ctx, is_last=index == len(case_ids) - 1)))
    finally:
        shutil.rmtree(base, ignore_errors=True)   # our own temp directory, worktrees are already removed
    for stem, rec in records:
        (out / f"{stem}.json").write_text(json.dumps(scrub(rec), indent=1, sort_keys=True, ensure_ascii=False)
                                          + "\n", encoding="utf-8")
    summary = summarize([r for _, r in records], ctx, time.perf_counter() - started)
    (out / "run_summary.json").write_text(json.dumps(scrub(summary), indent=1, sort_keys=True,
                                                     ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def summarize(records: list[dict], ctx: dict, seconds: float) -> dict:
    rows = []
    for r in records:
        rows.append({"case_id": r["case_id"], "package": r["package"], "from_version": r["from_version"],
                     "decision": r["decision"], "agent_target": r["target"], "real_pr_target": r["real_pr_target"],
                     "verdict_vs_real_pr": r["comparison"]["verdict"], "outcome": r["outcome"],
                     "applied": r["applied"], "lock_changed": r["lock"]["changed"],
                     "tests_executed": bool(r["test"] and r["test"]["executed"]),
                     "stopped_operations": sum(1 for s in r["stopped_operations"] if s["stopped"]),
                     "tool_calls": len(r["tool_calls"]), "duration_ms": r["duration_ms"]})
    upgrades = [r for r in rows if r["decision"] == "upgrade"]
    return {
        "mode": {"dry_tests": ctx["dry_tests"], "approve": ctx["approve"], "mcp_transport": ctx["mcp"],
                 "mcp_server": records[0]["mcp"]["server"] if records else None},
        "cases": rows,
        "totals": {"cases": len(rows), "applied": sum(r["applied"] for r in rows),
                   "escalated_to_person": sum(r["outcome"] == "escalated_to_person" for r in rows),
                   "denied_by_person": sum(r["outcome"] == "denied_by_person" for r in rows),
                   "stopped_operations": sum(r["stopped_operations"] for r in rows),
                   "tool_calls": sum(r["tool_calls"] for r in rows), "duration_s": round(seconds, 2)},
        "version_match": {"upgrade_decisions": len(upgrades),
                          "same_version_as_real_pr": sum(r["verdict_vs_real_pr"] == "same_version" for r in upgrades),
                          "escalated_instead_of_upgrading": [r["case_id"] for r in rows
                                                             if r["decision"] == "stop"]},
        "notes": ["advisories are today's OSV cache (no as_of cut-off); the replay table in "
                  "t2/results/replay_dry_prefect.txt covers the as_of variant",
                  "with --dry-tests no uv or pytest process ran: commands are recorded, no lock was written"
                  if ctx["dry_tests"] else "tests ran on a candidate lock in a second throw-away worktree"],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clone")
    ap.add_argument("--cases", default=DEFAULT_CASES, help="comma separated case file names (t2/cases/<name>.json)")
    ap.add_argument("--out")
    ap.add_argument("--approve", choices=["auto", "deny", "ask"], default="auto")
    ap.add_argument("--dry-tests", action="store_true", help="record the test commands, do not run uv or pytest")
    ap.add_argument("--mcp", choices=["stdio", "inproc"], default="stdio")
    ap.add_argument("--mcp-impl", choices=["auto", "sdk", "stdlib"], default="auto")
    ap.add_argument("--cases-dir", default=str(CASES_DIR))
    ap.add_argument("--osv-cache", default=None)
    ap.add_argument("--workdir", default=None, help="where the throw-away worktrees go (default: system temp)")
    ap.add_argument("--timeout", type=float, default=3600, help="seconds per tool call")
    ap.add_argument("--serve-mcp", metavar="CONFIG", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.serve_mcp:
        return serve_from_config(args.serve_mcp, "sdk" if args.mcp_impl == "sdk" else "stdlib")
    if not args.clone or not args.out:
        ap.error("--clone and --out are required")
    summary = run_demo(clone=args.clone, case_ids=[c for c in args.cases.split(",") if c], out=Path(args.out),
                       cases_dir=Path(args.cases_dir), osv_cache=Path(args.osv_cache) if args.osv_cache else None,
                       approve=args.approve, dry_tests=args.dry_tests, mcp=args.mcp, impl=args.mcp_impl,
                       workdir=Path(args.workdir) if args.workdir else None, timeout=args.timeout)
    print(json.dumps(summary["totals"], sort_keys=True))
    for row in summary["cases"]:
        print(f"{row['case_id']}: {row['decision']} -> {row['agent_target']} (real {row['real_pr_target']}), "
              f"{row['outcome']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
