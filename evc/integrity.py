"""Did the change weaken the tests?  Pure AST comparison of test files at HEAD and now.

These are the cheap, well-documented ways a change (an agent's in particular)
turns a red suite green without fixing anything. A hit is never proof of bad
faith: intended behaviour changes edit tests too. That is why the gate is
"confirm", not "block".
"""
from __future__ import annotations

import ast

from .model import Diag

SKIP_MARKS = {"skip", "skipif", "xfail"}


def _tests(src):
    """{qualname: (node, number of assertions, has skip marker)} for test functions."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    out = {}

    def walk(body, prefix):
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, prefix + node.name + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                out[prefix + node.name] = (node, _assertions(node), _skipped(node))

    walk(tree.body, "")
    return out


def _assertions(fn):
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


def _skipped(fn):
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr in SKIP_MARKS:
            return True
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"skip", "xfail"}:
            return True
    return False


def check_test_file(path: str, base_src: str | None, head_src: str | None) -> list[Diag]:
    """Compare one test file before and after. base_src None = new file, head_src None = deleted file."""
    if base_src is None:
        return []
    base = _tests(base_src)
    if base is None:
        return []
    if head_src is None:
        if not base:
            return []
        return [Diag("integrity", path, 1, f"테스트 파일이 삭제됐다 (테스트 {len(base)}개)", symbol="<file>")]
    head = _tests(head_src)
    if head is None:
        return []                      # syntax errors are reported separately
    out = []
    for name, (bnode, bassert, bskip) in base.items():
        if name not in head:
            out.append(Diag("integrity", path, min(bnode.lineno, head_src.count("\n") + 1),
                            f"테스트 {name} 이(가) 삭제됐다", symbol=name))
            continue
        hnode, hassert, hskip = head[name]
        if hassert < bassert:
            out.append(Diag("integrity", path, hnode.lineno,
                            f"테스트 {name} 의 검증이 줄었다 (assert {bassert}개 → {hassert}개)", symbol=name))
        if hskip and not bskip:
            out.append(Diag("integrity", path, hnode.lineno,
                            f"테스트 {name} 에 skip/xfail 이 추가됐다", symbol=name + "#skip"))
    return out


ALL = "<all>"


def _shared_code(src):
    """The file with its test functions blanked out: imports, constants, fixtures, helpers."""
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
    base = _tests(base_src or "") or {}
    if head_src is None:
        return {ALL}
    head = _tests(head_src)
    if head is None:
        return {ALL}
    out = set()
    try:
        if _shared_code(base_src or "") != _shared_code(head_src):
            out.add(ALL)
    except SyntaxError:
        out.add(ALL)
    for name, (bnode, _, _) in base.items():
        if name not in head or ast.dump(bnode) != ast.dump(head[name][0]):
            out.add(name)
    return out
