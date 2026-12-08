"""Seeded-fault experiment: what do the existing tests miss, and what does S1 add?

For each target function and each mutant of it:
  baseline  "existing tests only": does any test that passed on the original fail on the mutant?
  S1        base-version oracle over the same tests as carriers: is there a recorded call
            with the same input and a different outcome (surfaced), or a new exception (safe)?

A mutant the tests do not kill but S1 surfaces is a behaviour change that the
existing suite carries an input for and never asserts on.
"""
from __future__ import annotations

import ast
import random
from pathlib import Path

from .common import git
from .envsetup import repo_dir
from .mutate import mutants, find_function
from .s1 import to_targets, trace_run, unstable_calls, compare, regressions


def candidate_functions(d: Path, src_files, min_stmts=3):
    """Top-level public functions with a docstring: importable by name and documented enough to state intent."""
    out = []
    for rel in src_files:
        try:
            tree = ast.parse((d / rel).read_text())
        except (SyntaxError, OSError, UnicodeDecodeError):
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and not node.name.startswith("_") \
                    and ast.get_docstring(node) and len(node.body) - 1 >= min_stmts:
                out.append((rel, node.name))
    return out


def index_run(name, funcs, budget=600):
    """One traced run of the whole suite: which tests call which candidate function."""
    d = repo_dir(name)
    res = trace_run(name, d, to_targets(d, funcs), [], "index", budget, max_calls=1)
    by_func = {}
    for (test, func) in res["calls"]:
        if "::" in test:
            by_func.setdefault(func, []).append(test)
    return by_func, res


def run_function(name, rel, qualname, tests, n_mutants=8, seed=0, budget=120, max_tests=150):
    d = repo_dir(name)
    key = f"{rel}::{qualname}"
    path = d / rel
    original = path.read_text()
    tests = sorted(tests)
    if len(tests) > max_tests:
        tests = sorted(random.Random(seed).sample(tests, max_tests))
    targets = to_targets(d, [(rel, qualname)])
    tag = f"{Path(rel).stem}.{qualname}"
    b1 = trace_run(name, d, targets, tests, tag + ".b1", budget)
    b2 = trace_run(name, d, targets, tests, tag + ".b2", budget)
    unstable = unstable_calls(b1, b2)
    passed = {t for t in tests if b1["outcomes"].get(t) == "passed" and b2["outcomes"].get(t) == "passed"}
    rec = dict(function=key, carriers=len(tests), carriers_passing=len(passed),
               base_calls=sum(len(v) for v in b1["calls"].values()), unstable_calls=len(unstable),
               original_source=_fn_source(original, qualname), mutants=[])
    try:
        for i, (desc, new_src) in enumerate(mutants(original, qualname, n_mutants, seed)):
            path.write_text(new_src)
            h = trace_run(name, d, targets, tests, f"{tag}.m{i}", budget)
            st = compare(b1, h, unstable).get(key, {})
            failed = regressions(b1, b2, h)
            # A mutant that breaks import/collection or hangs is also caught by "just run the tests".
            if failed:
                kill = "test-failure"
            elif h["truncated"]:
                kill = "timeout"
            elif h["rc"] in (2, 3, 4):
                kill = "import-or-collection-error"
            else:
                kill = None
            rec["mutants"].append(dict(
                id=i, desc=desc, source=_fn_source(new_src, qualname),
                ran=bool(h["outcomes"]) or kill is not None, truncated=h["truncated"], rc=h["rc"],
                killed_by_tests=kill is not None, kill_kind=kill, failing_tests=len(failed),
                s1_compared=st.get("compared", 0), s1_changed=st.get("changed", 0),
                s1_new_raise=st.get("new_raise", 0), s1_drift=st.get("drift", 0),
                witness=(st.get("witnesses") or [None])[0],
            ))
    finally:
        path.write_text(original)
    return rec


def _fn_source(src, qualname):
    """Source text of one function: the material later shown to (or hidden from) the LLM oracles in S2/S3."""
    node = find_function(ast.parse(src), qualname)
    return ast.get_source_segment(src, node) if node is not None else None


def summarize(records):
    ms = [m for r in records for m in r["mutants"] if m["ran"]]
    killed = [m for m in ms if m["killed_by_tests"]]
    survived = [m for m in ms if not m["killed_by_tests"]]
    return dict(
        functions=len(records), mutants=len(ms),
        killed_by_existing_tests=len(killed),
        survived=len(survived),
        survivors_surfaced_by_s1=sum(1 for m in survived if m["s1_changed"]),
        survivors_new_raise=sum(1 for m in survived if m["s1_new_raise"]),
        survivors_silent=sum(1 for m in survived if not m["s1_changed"]),
        killed_also_surfaced_by_s1=sum(1 for m in killed if m["s1_changed"]),
    )
