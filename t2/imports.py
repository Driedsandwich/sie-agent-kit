"""Mechanical answer labels: which own-code files import a package, and which use named symbols."""
from __future__ import annotations

import ast
import re

# PyPI distribution name -> top-level import names, where they differ from the name itself.
IMPORT_ALIASES = {
    "pyjwt": ["jwt"],
    "graphql-core": ["graphql"],
    "pydantic-settings": ["pydantic_settings"],
    "python-ldap": ["ldap"],
    "pyyaml": ["yaml"],
    "beautifulsoup4": ["bs4"],
    "pillow": ["PIL"],
    "python-dateutil": ["dateutil"],
    "protobuf": ["google.protobuf"],
    "msgpack": ["msgpack"],
}


def import_names(package: str) -> list[str]:
    key = re.sub(r"[-_.]+", "-", package).lower()
    return IMPORT_ALIASES.get(key, [key.replace("-", "_")])


def _matches(module: str, names: list[str]) -> bool:
    return any(module == n or module.startswith(n + ".") for n in names)


def file_imports(source: str, package: str) -> dict:
    """AST scan of one file. Returns {"imports": bool, "names": [...], "lines": [...]} (no regex)."""
    names = import_names(package)
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {"imports": False, "names": [], "lines": [], "parse_error": True}
    bound, lines = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _matches(alias.name, names):
                    bound.append((alias.asname or alias.name.split(".")[0], alias.name))
                    lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if _matches(node.module, names):
                for alias in node.names:
                    bound.append((alias.asname or alias.name, f"{node.module}.{alias.name}"))
                lines.append(node.lineno)
    return {"imports": bool(lines), "names": sorted({b[1] for b in bound}), "lines": sorted(set(lines)),
            "_bound": bound}


def uses_symbols(source: str, package: str, symbols: list[str]) -> list[str]:
    """Symbols (by last dotted component) of an advisory that the file references via the package."""
    info = file_imports(source, package)
    if not info["imports"] or not symbols:
        return []
    wanted = {s.split(".")[-1] for s in symbols}
    found = set()
    for _, dotted in info["_bound"]:
        if dotted.split(".")[-1] in wanted:
            found.add(dotted.split(".")[-1])
    try:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Attribute) and node.attr in wanted:
                found.add(node.attr)
    except (SyntaxError, ValueError):
        pass
    return sorted(found)


def label_files(files: dict[str, str], package: str, symbols: list[str] | None = None) -> dict:
    """files: path -> source. Returns the answer set and how it was produced."""
    importing, symbol_files = [], []
    for path in sorted(files):
        src = files[path]
        if not any(n in src for n in import_names(package)):
            continue   # cheap substring pre-filter; the AST scan below decides
        info = file_imports(src, package)
        if info["imports"]:
            importing.append(path)
            if symbols and uses_symbols(src, package, symbols):
                symbol_files.append(path)
    return {
        "import_files": importing,
        "symbol_files": symbol_files,
        "method": "ast.walk over every .py file at the parent commit; a file is an answer when it has "
                  "`import <name>[.x]` or `from <name>[.x] import ...` for a top-level name of the package "
                  "(relative imports ignored). symbol_files are the subset that reference a symbol named "
                  "by the advisory (OSV ecosystem_specific.imports), when OSV names any.",
        "import_names": import_names(package),
    }
