"""Small AST mutator: seeded faults for the replay-style corpus of spikes S1 to S3.

One mutant = one changed operator or constant inside one function. Only the
function's own source lines are rewritten, so the rest of the file is intact.
"""
from __future__ import annotations

import ast
import copy
import random
import textwrap

CMP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
       ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn, ast.NotIn: ast.In}
BIN = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Add, ast.FloorDiv: ast.Mult, ast.Div: ast.Mult,
       ast.Mod: ast.FloorDiv}
BOOL = {ast.And: ast.Or, ast.Or: ast.And}


def find_function(tree, qualname):
    node = tree
    for part in qualname.split("."):
        nxt = None
        for child in getattr(node, "body", []):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and child.name == part:
                nxt = child
        if nxt is None:
            return None
        node = nxt
    return node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def _replace_node(root, old, new):
    for parent in ast.walk(root):
        for field, value in ast.iter_fields(parent):
            if value is old:
                setattr(parent, field, new)
                return
            if isinstance(value, list):
                for k, item in enumerate(value):
                    if item is old:
                        value[k] = new
                        return


def _sites(fn):
    """Mutation sites of a function in a stable order: [(node, description, apply(root, node))]."""
    doc = None
    if fn.body and isinstance(fn.body[0], ast.Expr) and isinstance(fn.body[0].value, ast.Constant) \
            and isinstance(fn.body[0].value.value, str):
        doc = fn.body[0].value
    sites = []
    for node in ast.walk(fn):
        if node is doc:
            continue
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in CMP:
            new = CMP[type(node.ops[0])]
            sites.append((node, f"L{line} compare {type(node.ops[0]).__name__}->{new.__name__}",
                          lambda root, n, new=new: n.ops.__setitem__(0, new())))
        elif isinstance(node, ast.BinOp) and type(node.op) in BIN:
            if isinstance(node.op, ast.Mod) and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
                continue  # string formatting, not arithmetic
            new = BIN[type(node.op)]
            sites.append((node, f"L{line} binop {type(node.op).__name__}->{new.__name__}",
                          lambda root, n, new=new: setattr(n, "op", new())))
        elif isinstance(node, ast.BoolOp) and type(node.op) in BOOL:
            new = BOOL[type(node.op)]
            sites.append((node, f"L{line} boolop {type(node.op).__name__}->{new.__name__}",
                          lambda root, n, new=new: setattr(n, "op", new())))
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            sites.append((node, f"L{line} const {node.value}->{not node.value}",
                          lambda root, n: setattr(n, "value", not n.value)))
        elif isinstance(node, ast.Constant) and type(node.value) is int and abs(node.value) < 1000:
            sites.append((node, f"L{line} const {node.value}->{node.value + 1}",
                          lambda root, n: setattr(n, "value", n.value + 1)))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            sites.append((node, f"L{line} drop not", lambda root, n: _replace_node(root, n, n.operand)))
        elif isinstance(node, ast.If):
            sites.append((node, f"L{line} negate if",
                          lambda root, n: setattr(n, "test", ast.UnaryOp(op=ast.Not(), operand=n.test))))
    return sites


def mutants(src: str, qualname: str, limit: int = 8, seed: int = 0):
    """Return [(description, mutated full source)] for up to `limit` distinct mutants of one function."""
    tree = ast.parse(src)
    fn = find_function(tree, qualname)
    if fn is None:
        return []
    order = list(range(len(_sites(fn))))
    random.Random(f"{seed}:{qualname}").shuffle(order)
    lines = src.splitlines(keepends=True)
    start = min([fn.lineno] + [d.lineno for d in fn.decorator_list]) - 1
    end = fn.end_lineno
    indent = " " * fn.col_offset
    out, seen = [], {ast.unparse(fn)}
    for idx in order:
        fn2 = copy.deepcopy(fn)           # same shape, so the idx-th site is the same site
        node, desc, apply = _sites(fn2)[idx]
        apply(fn2, node)
        ast.fix_missing_locations(fn2)
        try:
            text = ast.unparse(fn2)
        except Exception:
            continue
        if text in seen:
            continue
        seen.add(text)
        new_src = "".join(lines[:start]) + textwrap.indent(text, indent) + "\n" + "".join(lines[end:])
        try:
            ast.parse(new_src)
        except SyntaxError:
            continue
        out.append((desc, new_src))
        if len(out) >= limit:
            break
    return out
