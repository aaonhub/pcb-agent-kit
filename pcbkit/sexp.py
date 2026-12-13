"""Minimal S-expression reader for KiCad files (.kicad_pcb, .kicad_mod, .net, .kicad_sch).

Atoms come back as ``str``. Quoted strings lose their quotes. Lists come back as ``list``.
No dependencies, no KiCad install required.
"""
from __future__ import annotations

import math
from typing import Iterator, Union

Node = Union[str, list]


class SexpError(ValueError):
    pass


def parse(text: str) -> list:
    """Parse one top-level S-expression and return it as nested lists."""
    stack: list[list] = []
    root: list | None = None
    i, n = (1 if text.startswith("\ufeff") else 0), len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "(":
            new: list = []
            if stack:
                stack[-1].append(new)
            stack.append(new)
            i += 1
        elif c == ")":
            if not stack:
                raise SexpError(f"unbalanced ')' at offset {i}")
            done = stack.pop()
            if not stack:
                root = done
                i += 1
                while i < n and text[i] in " \t\r\n":
                    i += 1
                if i < n:
                    raise SexpError(f"unexpected trailing content at offset {i}")
                break
            i += 1
        elif c == '"':
            j = i + 1
            out = []
            while j < n:
                d = text[j]
                if d == "\\" and j + 1 < n:
                    nxt = text[j + 1]
                    out.append({"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}.get(nxt, "\\" + nxt))
                    j += 2
                    continue
                if d == '"':
                    break
                out.append(d)
                j += 1
            else:
                raise SexpError(f"unterminated string at offset {i}")
            if not stack:
                raise SexpError("string outside of a list")
            stack[-1].append("".join(out))
            i = j + 1
        else:
            j = i
            while j < n and text[j] not in ' \t\r\n()"':
                j += 1
            if not stack:
                raise SexpError(f"atom outside of a list at offset {i}")
            stack[-1].append(text[i:j])
            i = j
    if root is None:
        raise SexpError("no complete top-level expression found")
    return root


def children(node: list, name: str) -> Iterator[list]:
    """Yield direct child lists whose head is ``name``."""
    for item in node[1:] if node else []:
        if isinstance(item, list) and item and item[0] == name:
            yield item


def child(node: list, name: str) -> list | None:
    """Return the first direct child list whose head is ``name``, or None."""
    return next(children(node, name), None)


def unique_child(node: list, name: str) -> list | None:
    """Return the sole direct child list whose head is ``name``, or None; raise SexpError if duplicated."""
    it = children(node, name)
    first = next(it, None)
    if first is not None and next(it, None) is not None:
        head = node[0] if node else "?"
        raise SexpError(f"duplicate ({name} ...) child in ({head} ...)")
    return first


def walk(node: list, name: str) -> Iterator[list]:
    """Yield every descendant list (depth first) whose head is ``name``."""
    if not node:
        return
    stack: list[list] = [item for item in reversed(node[1:]) if isinstance(item, list) and item]
    while stack:
        item = stack.pop()
        if item[0] == name:
            yield item
        for sub in reversed(item[1:]):
            if isinstance(sub, list) and sub:
                stack.append(sub)


def value(node: list | None, name: str, default=None, index: int = 1):
    """Return ``(name X ...)[index]`` as a scalar string from a direct child, or ``default``."""
    if node is None:
        return default
    c = unique_child(node, name)
    if c is None or len(c) <= index:
        return default
    if not isinstance(c[index], str):
        raise SexpError(f"expected scalar string for ({name} ...)[{index}], got {type(c[index]).__name__}")
    return c[index]


def floats(node: list | None, start: int = 1) -> list[float]:
    """Return leading finite floats from ``node[start:]``; reject non-finite or malformed numeric tokens."""
    if node is None:
        return []
    head = node[0] if node else "?"
    out = []
    for idx, x in enumerate(node[start:], start):
        if not isinstance(x, str):
            if not out:
                raise SexpError(f"expected number, got nested list in ({head} ...)")
            if any(isinstance(y, str) for y in node[idx + 1:]):
                raise SexpError(f"unexpected nested list before atom in ({head} ...)")
            break
        try:
            v = float(x)
        except ValueError:
            if out and x in ("unlocked", "locked"):
                if idx + 1 < len(node):
                    raise SexpError(f"unexpected trailing token after {x!r} in ({head} ...)") from None
                break
            raise SexpError(f"invalid number {x!r} in ({head} ...)") from None
        if not math.isfinite(v):
            raise SexpError(f"non-finite number {x!r} in ({head} ...)")
        out.append(v)
    return out
