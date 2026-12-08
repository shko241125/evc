"""What changed in a Python file, decided by comparing syntax trees, not diff lines.

For one file, before and after:
  changed functions   same qualified name, different body or signature
  new functions       not present before
  removed functions   present before, gone now
  wide                something outside function bodies changed (imports, constants, class
                      attributes, decorators), or a function was removed. Such a change can
                      affect any test, so the caller must not limit itself to selected tests.

Comments, blank lines and docstrings change nothing. Diff hunks are used for one thing only:
picking the changed lines inside a changed function ("probes"), so that a later run can say
whether those very lines executed.
"""
from __future__ import annotations

import ast
import copy
from dataclasses import dataclass, field

FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class Unit:
    file: str
    qualname: str                 # as in code.co_qualname for top-level functions and methods
    lineno: int = 1
    probes: set = field(default_factory=set)   # statement-start lines inside the change
    new: bool = False
    kind: str = "function"
    nested: bool = False          # kept for the report format; nested functions fold into their parent


def _strip_doc(body):
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        return body[1:] or [ast.Pass()]
    return body


def first_body_line(fn):
    body = _strip_doc(fn.body)
    return getattr(body[0], "lineno", fn.lineno) if body else fn.lineno


def functions(tree) -> dict:
    """{qualname: [nodes]} for functions that can be called by name: top level and methods.

    A property getter and setter share a qualname, hence the list. Functions defined inside
    another function are not listed: a change in one shows up as a change of its parent.
    """
    out: dict[str, list] = {}

    def walk(body, prefix):
        for node in body:
            if isinstance(node, FUNC):
                out.setdefault(prefix + node.name, []).append(node)
            elif isinstance(node, ast.ClassDef):
                walk(node.body, prefix + node.name + ".")

    walk(tree.body, "")
    return out


def _fn_key(nodes) -> str:
    """Identity of a function's behaviour as written: signature and body, no decorators, no docstring."""
    parts = []
    for node in nodes:
        n = copy.copy(node)
        n.decorator_list = []
        n.body = _strip_doc(n.body)
        parts.append(ast.dump(n))
    return "\n".join(parts)


def skeleton(tree) -> str:
    """Everything that runs at import time: the module with every function body blanked out.

    Decorators stay (they run at import), as do class attributes, imports and constants.
    """

    def strip(body):
        out = []
        for node in _strip_doc(body):
            if isinstance(node, FUNC):
                n = copy.copy(node)
                n.body = [ast.Pass()]
                n.args = ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[])
                n.returns = None
                out.append(n)
            elif isinstance(node, ast.ClassDef):
                n = copy.copy(node)
                n.body = strip(node.body)
                out.append(n)
            else:
                out.append(node)
        return out

    return ast.dump(ast.Module(body=strip(tree.body), type_ignores=[]))


def _probes(nodes, changed_lines) -> set:
    """Statement-start lines of the changed lines that fall inside these function nodes."""
    probes = set()
    for fn in nodes:
        stmts = [n for n in ast.walk(fn) if isinstance(n, ast.stmt) and n is not fn]
        doc = fn.body[0] if _strip_doc(fn.body) is not fn.body else None
        for line in changed_lines:
            if not (fn.lineno <= line <= fn.end_lineno):
                continue
            best = None
            for s in stmts:
                if s.lineno <= line <= s.end_lineno and (best is None or
                                                         (s.end_lineno - s.lineno) <= (best.end_lineno - best.lineno)):
                    best = s
            if best is None or best is doc:
                continue                                   # signature, decorator or docstring line
            body = getattr(best, "body", None)
            if isinstance(body, list) and body and not isinstance(best, FUNC) and line >= body[0].lineno:
                continue                                   # blank or comment line inside a block
            probes.add(best.lineno)
    return probes


def diff_file(path: str, base_src: str | None, head_src: str, hunks) -> tuple[list[Unit], bool, list[str]]:
    """Compare one file before and after. Returns (units, wide, removed qualnames).

    base_src None means the file is new. Both sources must parse; the caller handles those that do not.
    """
    head_tree = ast.parse(head_src)
    head_fns = functions(head_tree)
    if base_src is None:
        return [Unit(path, qn, nodes[0].lineno, {first_body_line(nodes[0])}, new=True)
                for qn, nodes in head_fns.items()], False, []
    base_tree = ast.parse(base_src)
    base_fns = functions(base_tree)

    changed_lines = set()
    for start, count in hunks:
        changed_lines.update(range(start, start + count) if count else (start, start + 1))   # deletion: neighbours

    units = []
    for qn, nodes in head_fns.items():
        if qn not in base_fns:
            units.append(Unit(path, qn, nodes[0].lineno, {first_body_line(nodes[0])}, new=True))
        elif _fn_key(nodes) != _fn_key(base_fns[qn]):
            probes = _probes(nodes, changed_lines) or {first_body_line(nodes[0])}
            units.append(Unit(path, qn, nodes[0].lineno, probes))
    removed = sorted(qn for qn in base_fns if qn not in head_fns)
    wide = bool(removed) or skeleton(base_tree) != skeleton(head_tree)
    return units, wide, removed
