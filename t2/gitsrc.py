"""Read files of a git commit without checking it out (works in a shallow, no-checkout clone)."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path


class GitRepo:
    def __init__(self, path: str | Path, call_log: str | Path | None = None):
        self.path = str(path)
        self.call_log = Path(call_log) if call_log else None

    def _git(self, *args: str, check: bool = True) -> str:
        res = subprocess.run(["git", "-C", self.path, *args], capture_output=True, text=True, check=False)
        if check and res.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {res.stderr.strip()[:200]}")
        return res.stdout

    def _log(self, line: str) -> None:
        if self.call_log:
            with self.call_log.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} git {line}\n")

    def has(self, sha: str) -> bool:
        return subprocess.run(["git", "-C", self.path, "cat-file", "-e", sha + "^{commit}"],
                              capture_output=True).returncode == 0

    def fetch_with_parent(self, sha: str) -> None:
        """Network: fetch `sha` and its first parent (depth 2), unless both are already present."""
        if self.has(sha) and self.parent(sha, missing_ok=True):
            return
        self._log(f"fetch --depth 2 origin {sha[:12]}")
        self._git("fetch", "--depth", "2", "--quiet", "origin", sha)

    def parent(self, sha: str, missing_ok: bool = False) -> str | None:
        out = self._git("rev-list", "--parents", "-n", "1", sha, check=False).split()
        if len(out) >= 2 and self.has(out[1]):
            return out[1]
        if missing_ok:
            return None
        raise RuntimeError(f"parent of {sha[:12]} is not available locally")

    def python_files(self, commit: str) -> list[str]:
        out = self._git("ls-tree", "-r", "--name-only", commit)
        return [p for p in out.splitlines() if p.endswith(".py")]

    def read(self, commit: str, path: str) -> str:
        return self._git("show", f"{commit}:{path}")

    def read_many(self, commit: str, paths: list[str]) -> dict[str, str]:
        """One `git cat-file --batch` process for many files."""
        if not paths:
            return {}
        proc = subprocess.Popen(["git", "-C", self.path, "cat-file", "--batch"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        stdin_data = "".join(f"{commit}:{p}\n" for p in paths).encode()
        out, _ = proc.communicate(stdin_data)
        result, pos = {}, 0
        for p in paths:
            nl = out.index(b"\n", pos)
            header = out[pos:nl].decode().split()
            if len(header) == 3 and header[1] == "blob":
                size = int(header[2])
                result[p] = out[nl + 1:nl + 1 + size].decode("utf-8", errors="replace")
                pos = nl + 1 + size + 1
            else:
                result[p] = ""
                pos = nl + 1
        return result

    def read_text_or_none(self, commit: str, path: str) -> str | None:
        res = subprocess.run(["git", "-C", self.path, "show", f"{commit}:{path}"],
                             capture_output=True, text=True, check=False)
        return res.stdout if res.returncode == 0 else None


class DirSource:
    """Same read interface over a plain directory (used for fake repos in tests and replays)."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def python_files(self, commit: str = "") -> list[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*.py")
                      if ".git" not in p.parts)

    def read(self, commit: str, path: str) -> str:
        return (self.root / path).read_text(encoding="utf-8", errors="replace")

    def read_many(self, commit: str, paths: list[str]) -> dict[str, str]:
        return {p: self.read(commit, p) for p in paths}

    def read_text_or_none(self, commit: str, path: str) -> str | None:
        p = self.root / path
        return p.read_text(encoding="utf-8", errors="replace") if p.exists() else None
