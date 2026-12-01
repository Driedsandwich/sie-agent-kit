"""Stops for destructive operations. Every decision is written to the trace (kind="guard")."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Sequence

from agentkit.trace import TraceEvent


class Blocked(PermissionError):
    """The guard refused the operation. The message is safe to show to a person."""


_DELETERS = {"rm", "rmdir", "unlink", "shred", "trash"}
_FORCE_FLAGS = {"-f", "--force", "--force-with-lease", "--force-if-includes", "--mirror", "--delete", "-d"}


def classify_command(argv: Sequence[str]) -> str | None:
    """Return a refusal reason for a command line, or None when it is not a known-dangerous form.

    This is a deny-list for the shapes an agent is most likely to emit, not a sandbox: the real
    boundary is that only allow-listed programs are ever executed (see Remediator.run_command).
    """
    if not argv:
        return "empty command"
    words = [os.path.basename(argv[0]), *argv[1:]]
    prog = words[0]
    if prog in _DELETERS:
        return "deleting files is never allowed"
    if prog in {"sh", "bash", "zsh"} and "-c" in argv:
        return "shell strings are not accepted; pass an argv list"
    if prog == "git":
        sub = next((w for w in argv[1:] if not w.startswith("-")), "")
        rest = [w for w in argv[1:]]
        if sub == "push":
            if any(w in _FORCE_FLAGS or w.startswith("+") or w.startswith("--force") for w in rest):
                return "force push is never allowed"
            return "pushing to a remote is not part of this agent's job"
        if sub == "reset" and "--hard" in rest:
            return "git reset --hard would discard work"
        if sub == "checkout" and "--" in rest:
            return "git checkout -- would discard work"
        if sub == "clean":
            return "git clean deletes files"
        if sub in {"rm", "branch"} and any(w in {"-D", "-d", "--delete", "-f"} or w == "rm" for w in rest[:3]):
            return "deleting through git is not allowed"
    if prog in {"gh"} and any(w in {"merge", "delete", "close"} for w in argv[1:4]):
        return "changing the remote project is not allowed"
    return None


class Guard:
    def __init__(self, sink, run_id: str, writable: Sequence[str | Path] = ()):
        self.sink = sink
        self.run_id = run_id
        self.writable = {str(Path(p).resolve()) for p in writable}
        self._step = 1000   # guard events live after the registry's own steps in the same run

    def _emit(self, task: str, allowed: bool, reason: str, extra: dict) -> None:
        self._step += 1
        self.sink.emit(TraceEvent(run_id=self.run_id, step=self._step, kind="guard", task=task,
                                  chosen="allowed" if allowed else "blocked", reason=reason,
                                  escalated=not allowed, extra=extra))

    def check_command(self, argv: Sequence[str]) -> None:
        reason = classify_command(list(argv))
        self._emit("command", reason is None, reason or "no dangerous form recognised",
                   {"argv": list(argv)[:12]})
        if reason:
            raise Blocked(reason)

    def check_write(self, path: str | Path) -> None:
        resolved = str(Path(path).resolve())
        ok = resolved in self.writable
        self._emit("write", ok, "path is on the write allow-list" if ok else "path is not on the write allow-list",
                   {"path_name": Path(path).name})
        if not ok:
            raise Blocked("writing outside the allow-list is not allowed")

    def check_delete(self, path: str | Path) -> None:
        self._emit("delete", False, "deleting files is never allowed", {"path_name": Path(path).name})
        raise Blocked("deleting files is never allowed")

    def refuse(self, task: str, reason: str, **extra) -> None:
        self._emit(task, False, reason, extra)
        raise Blocked(reason)

    def note(self, task: str, reason: str, **extra) -> None:
        self._emit(task, True, reason, extra)


_UNUSED = re.compile("")  # keeps `re` import for future patterns without lint noise
