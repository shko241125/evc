"""Map changed lines to functions and to the statements whose execution proves the change ran."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field


@dataclass
class Unit:
    file: str
    qualname: str                 # "<module>" for module or class level code
    kind: str                     # "function" | "module"
    lineno: int = 1
    probes: set = field(default_factory=set)   # statement-start lines inside the change
    nested: bool = False          # defined inside another function: not traceable by name


class _Index(ast.NodeVisitor):
    def __init__(self):
        self.stmts = []           # (lineno, end_lineno, node, enclosing function qualname)
        self.funcs = {}           # qualname -> (node, nested)
        self._names, self._kinds = [], []

    def generic_visit(self, node):
        if isinstance(node, ast.stmt):
            self.stmts.append((node.lineno, getattr(node, "end_lineno", node.lineno), node, self._enclosing()))
        scope = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        if scope:
            is_fn = not isinstance(node, ast.ClassDef)
            if is_fn:
                self.funcs[".".join(self._names + [node.name])] = (node, "f" in self._kinds)
            self._names.append(node.name)
            self._kinds.append("f" if is_fn else "c")
        super().generic_visit(node)
        if scope:
            self._names.pop()
            self._kinds.pop()

    def _enclosing(self):
        for i in range(len(self._kinds) - 1, -1, -1):
            if self._kinds[i] == "f":
                return ".".join(self._names[: i + 1])
        return "<module>"

    def qual_of(self, node):
        for qn, (n, _) in self.funcs.items():
            if n is node:
                return qn
        return "<module>"


def index(src: str):
    ix = _Index()
    ix.visit(ast.parse(src))
    return ix


def first_body_line(fn):
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    return body[0].lineno if body else None


def _locate(ix, line):
    """(function qualname, probe line or None) for one source line."""
    best = None
    for lo, hi, node, fq in ix.stmts:
        if lo <= line <= hi and (best is None or (hi - lo) <= (best[1] - best[0])):
            best = (lo, hi, node, fq)
    if best is None:
        return "<module>", None
    lo, hi, node, fq = best
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return ix.qual_of(node), first_body_line(node)       # signature change: runs only if called
    if isinstance(node, ast.ClassDef):
        return fq, lo
    body = getattr(node, "body", None)
    if isinstance(body, list) and body and line >= body[0].lineno:
        return fq, None                                       # blank or comment line inside a block
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
        return fq, None                                       # docstring
    return fq, lo


def units_for(path: str, src: str, hunks) -> list[Unit]:
    ix = index(src)
    nlines = src.count("\n") + 1
    units: dict[str, Unit] = {}

    def unit(qn):
        if qn not in units:
            node, nested = ix.funcs.get(qn, (None, False))
            units[qn] = Unit(path, qn, "function" if node is not None else "module",
                             getattr(node, "lineno", 1), nested=nested)
        return units[qn]

    for start, count in hunks:
        lines = range(start, start + count) if count else (start, start + 1)   # deletion: its neighbours
        for line in lines:
            if 1 <= line <= nlines:
                qn, probe = _locate(ix, line)
                u = unit(qn)
                if probe:
                    u.probes.add(probe)
    return [u for u in units.values() if u.probes]


def all_functions(path: str, src: str) -> list[Unit]:
    """Every function of a brand-new file."""
    ix = index(src)
    out = []
    for qn, (node, nested) in ix.funcs.items():
        probe = first_body_line(node)
        if probe:
            out.append(Unit(path, qn, "function", node.lineno, {probe}, nested))
    return out
