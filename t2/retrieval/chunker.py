"""Split Python source into function-level chunks with `ast` (no regex over code)."""
from __future__ import annotations

import ast
import warnings
from dataclasses import dataclass

MAX_CHARS = 4000


@dataclass(frozen=True)
class Chunk:
    path: str
    qualname: str
    start: int      # 1-based first line
    end: int
    text: str

    @property
    def chunk_id(self) -> str:
        return f"{self.path}::{self.qualname}"


def _slice(lines: list[str], start: int, end: int) -> str:
    return "\n".join(lines[start - 1:end])[:MAX_CHARS]


def chunk_source(path: str, source: str) -> list[Chunk]:
    lines = source.splitlines()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return [Chunk(path, "<file>", 1, max(1, len(lines)), source[:MAX_CHARS])] if source.strip() else []
    chunks: list[Chunk] = []
    covered: list[tuple[int, int]] = []

    def add(qual: str, node) -> None:
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        chunks.append(Chunk(path, qual, start, node.end_lineno, _slice(lines, start, node.end_lineno)))
        covered.append((start, node.end_lineno))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add(node.name, node)
        elif isinstance(node, ast.ClassDef):
            methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if not methods:
                add(node.name, node)
                continue
            for m in methods:
                add(f"{node.name}.{m.name}", m)
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            head_end = methods[0].lineno - 1
            chunks.append(Chunk(path, f"{node.name}.<class>", first, head_end, _slice(lines, first, head_end)))
            covered.append((first, head_end))
    # Everything else (imports, constants, top-level statements) is one module chunk.
    rest = [i for i in range(1, len(lines) + 1) if not any(a <= i <= b for a, b in covered)]
    text = "\n".join(lines[i - 1] for i in rest).strip()
    if text:
        chunks.append(Chunk(path, "<module>", rest[0], rest[-1], text[:MAX_CHARS]))
    return chunks
