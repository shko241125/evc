"""Did the change weaken the tests?  Pure AST comparison of test files at HEAD and now.

These are the cheap, well-documented ways a change (an agent's in particular)
turns a red suite green without fixing anything. A hit is never proof of bad
faith: intended behaviour changes edit tests too. That is why the gate is
"confirm", not "block".
"""
from __future__ import annotations

import ast
from dataclasses import dataclass

from .model import Diag

SKIP_MARKS = {"skip", "skipif", "xfail"}
ALL = "<all>"


@dataclass
class TestInfo:
    node: ast.AST
    asserts: int
    skipped: bool        # by its own marker, its class's marker, or a module-level pytestmark
    hollow: bool         # the body returns or passes before doing anything


def _marks_skip(expr) -> bool:
    for node in ast.walk(expr):
        if isinstance(node, ast.Attribute) and node.attr in SKIP_MARKS:
            return True
    return False


def _decorated_skip(node) -> bool:
    return any(_marks_skip(d) for d in getattr(node, "decorator_list", []))


def _assertions(fn) -> int:
    n = 0
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            n += 1
        elif isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name.startswith("assert") or name in {"raises", "warns", "fail"}:
                n += 1
    return n


def _body(fn):
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    return body


def _hollow(fn) -> bool:
    body = _body(fn)
    return not body or isinstance(body[0], (ast.Return, ast.Pass))


def _calls_skip(fn) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"skip", "xfail"}:
            return True
    return False


def tests_in(src) -> dict | None:
    """{qualname: TestInfo} for the test functions of a file, or None if it does not parse."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    module_skip = any(
        isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in n.targets) and _marks_skip(n.value)
        for n in tree.body)
    out = {}

    def walk(body, prefix, skipped):
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, prefix + node.name + ".", skipped or _decorated_skip(node))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                out[prefix + node.name] = TestInfo(node, _assertions(node),
                                                   skipped or _decorated_skip(node) or _calls_skip(node), _hollow(node))

    walk(tree.body, "", module_skip)
    return out


def check_test_file(path: str, base_src: str | None, head_src: str | None, moved_to=()) -> list[Diag]:
    """Compare one test file before and after.

    base_src None = new file, head_src None = deleted file. `moved_to` holds the test names found in
    test files this change adds: a deleted file whose tests all reappear there was renamed, not removed.
    """
    if base_src is None:
        return []
    base = tests_in(base_src)
    if base is None:
        return []
    if head_src is None:
        gone = [name for name in base if name not in moved_to]
        if not gone:
            return []
        return [Diag("integrity", path, 1, f"테스트 파일이 삭제됐다 (사라진 테스트 {len(gone)}개)", symbol="<file>",
                     detail=gone[:8])]
    head = tests_in(head_src)
    if head is None:
        return []                      # syntax errors are reported separately
    out, last = [], head_src.count("\n") + 1
    for name, b in base.items():
        if name not in head:
            if name not in moved_to:
                out.append(Diag("integrity", path, min(b.node.lineno, last), f"테스트 {name} 이(가) 삭제됐다",
                                symbol=name, at_line=False))
            continue
        h = head[name]
        if h.asserts < b.asserts:
            out.append(Diag("integrity", path, h.node.lineno,
                            f"테스트 {name} 의 검증이 줄었다 (assert {b.asserts}개 → {h.asserts}개)", symbol=name))
        if h.skipped and not b.skipped:
            out.append(Diag("integrity", path, h.node.lineno, f"테스트 {name} 이(가) skip/xfail 처리됐다",
                            symbol=name + "#skip"))
        if h.hollow and not b.hollow:
            out.append(Diag("integrity", path, h.node.lineno,
                            f"테스트 {name} 이(가) 아무것도 하지 않고 끝나도록 바뀌었다", symbol=name + "#hollow"))
    return out


def _shared_code(src):
    """The file with its test functions taken out: imports, constants, fixtures, helpers."""
    tree = ast.parse(src)

    def strip(body):
        out = []
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                continue
            if isinstance(node, ast.ClassDef):
                node = ast.ClassDef(name=node.name, bases=node.bases, keywords=node.keywords,
                                    body=strip(node.body) or [ast.Pass()], decorator_list=node.decorator_list)
            out.append(node)
        return out

    return ast.dump(ast.Module(body=strip(tree.body), type_ignores=[]))


def edited_tests(base_src: str | None, head_src: str | None) -> set[str]:
    """Names of pre-change tests this change touched. ALL when the file's shared code changed.

    A pre-change test that fails is only a plain regression if the change left it
    alone. If the change rewrote the test, or the imports and fixtures the test
    stands on, the failure may be the intended new behaviour: a human decides.
    """
    base = tests_in(base_src or "") or {}
    if head_src is None:
        return {ALL}
    head = tests_in(head_src)
    if head is None:
        return {ALL}
    out = set()
    try:
        if _shared_code(base_src or "") != _shared_code(head_src):
            out.add(ALL)
    except SyntaxError:
        out.add(ALL)
    for name, b in base.items():
        if name not in head or ast.dump(b.node) != ast.dump(head[name].node):
            out.add(name)
    return out
