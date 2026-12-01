"""Small PEP 440 subset: enough to order releases and evaluate OSV ranges.

`packaging` is deliberately not used (the kit has no runtime dependencies).
Versions that do not parse return None from `parse` and are never guessed at.
"""
from __future__ import annotations

import re

_RE = re.compile(
    r"^v?(?:(\d+)!)?(\d+(?:\.\d+)*)(?:[-_.]?(a|alpha|b|beta|rc|c|pre|preview)[-_.]?(\d*))?"
    r"(?:[-_.]?(?:post|rev|r)[-_.]?(\d*))?(?:[-_.]?dev[-_.]?(\d*))?(?:\+[a-z0-9.]+)?$",
    re.IGNORECASE,
)
_PRE_RANK = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "rc": 2, "c": 2, "pre": 2, "preview": 2}
_ZERO = (-1,)   # sentinel key for the OSV bound "0" (below every real version)


def parse(text: str):
    """Return a sortable key, or None when the string is not a supported version."""
    m = _RE.match(text.strip())
    if not m:
        return None
    epoch, rel, pre, pre_n, post, dev = m.groups()
    release = [int(x) for x in rel.split(".")]
    while len(release) > 1 and release[-1] == 0:   # 1.0 == 1.0.0
        release.pop()
    # Ordering inside one release: dev < pre < final < post.
    if pre:
        phase = (0, _PRE_RANK[pre.lower()], int(pre_n or 0))
    elif dev is not None and post is None:
        phase = (-1, 0, 0)
    else:
        phase = (1, 0, 0)
    return (int(epoch or 0), tuple(release), phase,
            -1 if post is None else int(post or 0),
            1 << 30 if dev is None else int(dev or 0))


def compare(a: str, b: str) -> int:
    ka, kb = parse(a), parse(b)
    if ka is None or kb is None:
        raise ValueError(f"unparseable version: {a!r} or {b!r}")
    return (ka > kb) - (ka < kb)


def release_tuple(text: str) -> tuple[int, ...]:
    key = parse(text)
    if key is None:
        raise ValueError(f"unparseable version: {text!r}")
    return key[1]


def compat_line(text: str) -> tuple[int, ...]:
    """The line a version may move inside: (major,) for >=1.0, (0, minor) for 0.x."""
    rel = release_tuple(text)
    if rel[0] > 0:
        return (rel[0],)
    return (0, rel[1] if len(rel) > 1 else 0)


def same_compat_line(a: str, b: str) -> bool:
    return compat_line(a) == compat_line(b)


_SPEC = re.compile(r"^\s*(===|==|!=|~=|>=|<=|>|<)\s*([^\s,]+)\s*$")


def satisfies(version: str, specifier: str) -> bool | None:
    """Check a comma-separated specifier. None when something cannot be evaluated."""
    if not specifier.strip():
        return True
    for part in specifier.split(","):
        m = _SPEC.match(part)
        if not m:
            return None
        comparator, bound = m.groups()
        if "*" in bound:
            return None
        try:
            c = compare(version, bound)
        except ValueError:
            return None
        if comparator in ("==", "===") and c != 0:
            return False
        if comparator == "!=" and c == 0:
            return False
        if comparator == ">=" and c < 0:
            return False
        if comparator == ">" and c <= 0:
            return False
        if comparator == "<=" and c > 0:
            return False
        if comparator == "<" and c >= 0:
            return False
        if comparator == "~=":
            rel = release_tuple(bound)
            if c < 0:
                return False
            prefix = rel[:-1] if len(rel) > 1 else rel
            if release_tuple(version)[:len(prefix)] != prefix:
                return False
    return True


def _bound_key(bound: str):
    return _ZERO if bound == "0" else parse(bound)


def in_ranges(version: str, ranges: list[list[dict]]) -> bool | None:
    """OSV range semantics. Each range is a list of {introduced|fixed|last_affected: v} events.

    True when the version is inside an affected interval of any range, False when outside all,
    None when a needed bound cannot be parsed.
    """
    v = parse(version)
    if v is None:
        return None
    for events in ranges:
        parsed = []
        for ev in events:
            ((kind, bound),) = ev.items()
            key = _bound_key(bound)
            if key is None:
                return None
            parsed.append((key, kind))
        parsed.sort(key=lambda item: item[0])
        affected = False
        for key, kind in parsed:
            if kind == "introduced":
                if key <= v:
                    affected = True
            elif kind == "fixed":
                if key <= v:
                    affected = False
            elif kind == "last_affected":
                if key < v:
                    affected = False
        if affected:
            return True
    return False
