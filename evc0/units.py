"""Turn a commit into "units of change" and map changed lines to executable statements."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from .common import git, classify

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def changed_files(repo, base, head):
    """Return [(status, path)] for base..head; renames reported under the new path."""
    out = git(repo, "diff", "--name-status", "-M", base, head)
    res = []
    for line in out.splitlines():
        parts = line.split("\t")
        if not parts or not parts[0]:
            continue
        st = parts[0][0]
        res.append((st, parts[-1]))
    return res


def head_hunks(repo, base, head, path):
    """Changed line ranges on the head side: [(start, count)]; count 0 = pure deletion at `start`."""
    out = git(repo, "diff", "-U0", "-M", base, head, "--", path)
    hunks = []
    for line in out.splitlines():
        m = HUNK.match(line)
        if m:
            start = int(m.group(3))
            count = int(m.group(4)) if m.group(4) is not None else 1
            hunks.append((start, count))
    return hunks


@dataclass
class Unit:
    file: str
    qualname: str            # "<module>" for module/class level
    kind: str                # "function" | "module"
    lineno: int = 0
    end_lineno: int = 0
    probe_lines: set = field(default_factory=set)   # statement-start lines whose execution proves the change ran
    deletion_only: bool = True


class _Index(ast.NodeVisitor):
    """Statement and function index of one module."""

    def __init__(self):
        self.stmts = []        # (lineno, end_lineno, node, func_qualname)
        self.funcs = {}        # qualname -> node
        self._stack = []
        self._fstack = []

    def generic_visit(self, node):
        if isinstance(node, ast.stmt):
            self.stmts.append((node.lineno, getattr(node, "end_lineno", node.lineno), node,
                               self._fstack[-1] if self._fstack else "<module>"))
        is_scope = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        if is_scope:
            self._stack.append(node.name)
            if not isinstance(node, ast.ClassDef):
                qn = ".".join(self._stack)
                self.funcs[qn] = node
                self._fstack.append(qn)
        super().generic_visit(node)
        if is_scope:
            self._stack.pop()
            if not isinstance(node, ast.ClassDef):
                self._fstack.pop()


def index_source(src: str):
    tree = ast.parse(src)
    ix = _Index()
    ix.visit(tree)
    return ix


def _first_body_line(fn):
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]  # docstring is not an executable statement
    return body[0].lineno if body else None


def _probe_for_line(ix: _Index, line: int):
    """Map a source line to (function qualname, statement-start line) or (qualname, None) if not in a statement."""
    best = None
    for lo, hi, node, fq in ix.stmts:
        if lo <= line <= hi and (best is None or (hi - lo) <= (best[1] - best[0])):
            best = (lo, hi, node, fq)
    if best is None:
        return "<module>", None
    lo, hi, node, fq = best
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        # Header, decorator or docstring of a def: the change runs only if the function is called.
        qn = _qual_of(ix, node)
        return qn, _first_body_line(node)
    if isinstance(node, ast.ClassDef):
        return fq, lo
    body = getattr(node, "body", None)
    if isinstance(body, list) and body and line >= body[0].lineno:
        return fq, None  # blank/comment line inside a compound statement's body
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
        return fq, None  # docstring / bare string
    return fq, lo


def _qual_of(ix, node):
    for qn, n in ix.funcs.items():
        if n is node:
            return qn
    return "<module>"


def units_for_file(path: str, head_src: str, hunks) -> list[Unit]:
    try:
        ix = index_source(head_src)
    except SyntaxError:
        return [Unit(file=path, qualname="<unparsable>", kind="module")]
    units: dict[str, Unit] = {}
    nlines = head_src.count("\n") + 1

    def unit(qn):
        if qn not in units:
            fn = ix.funcs.get(qn)
            units[qn] = Unit(file=path, qualname=qn, kind="function" if fn is not None else "module",
                             lineno=getattr(fn, "lineno", 0), end_lineno=getattr(fn, "end_lineno", 0))
        return units[qn]

    for start, count in hunks:
        if count == 0:
            # Pure deletion: the surviving neighbours stand in for the removed lines.
            for line in (start, start + 1):
                if 1 <= line <= nlines:
                    qn, probe = _probe_for_line(ix, line)
                    u = unit(qn)
                    if probe:
                        u.probe_lines.add(probe)
            continue
        for line in range(start, start + count):
            qn, probe = _probe_for_line(ix, line)
            u = unit(qn)
            if probe:
                u.probe_lines.add(probe)
                u.deletion_only = False
    return list(units.values())


def commit_units(repo, base, head):
    """All units of a commit. Non-Python files become one opaque unit per file."""
    py_units, opaque, skipped = [], [], []
    for st, path in changed_files(repo, base, head):
        cat = classify(path)
        if cat == "py-src":
            if st == "D":
                skipped.append(dict(file=path, category=cat, reason="deleted"))
                continue
            src = git(repo, "show", f"{head}:{path}", check=False)
            py_units += units_for_file(path, src, head_hunks(repo, base, head, path))
        elif cat in {"other-code", "data-config", "build", "ci"}:
            opaque.append(dict(file=path, category=cat))
        else:
            skipped.append(dict(file=path, category=cat, reason="not a unit"))
    return py_units, opaque, skipped
