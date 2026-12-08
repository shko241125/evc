"""End-to-end check of the spike on the self-made fixture `toycart`.

    python -m evc0.demo_fixture

Machinery check only. See fixtures/make_toycart.py for why the numbers mean nothing.
"""
from __future__ import annotations

import importlib.util
import json

from .common import ROOT, RESULTS, dump, git, ensure_box, own
from .envsetup import repo_dir, setup
from . import repos

repos.BY_NAME["toycart"] = dict(name="toycart", url="(local fixture)", stratum="fixture")


def main():
    spec = importlib.util.spec_from_file_location("make_toycart", ROOT / "fixtures" / "make_toycart.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    d = repo_dir("toycart")
    ensure_box()
    mod.build(d)   # our own fixture: built directly, then handed to the sandbox user
    own(d)

    info = setup("toycart")
    dump(RESULTS / "env" / "toycart.json", info)
    print("env:", "ok" if info["ok"] else "FAILED", "collected", info.get("collected"))
    if not info["ok"]:
        print(json.dumps(info, indent=1)[-3000:])
        return

    from .applicability import measure_repo
    app = measure_repo("toycart")
    dump(RESULTS / "fixture" / "applicability.json", app)
    print("\n== applicability (existing tests as the only oracle) ==")
    for c in app["commits"]:
        print(f"{c['sha'][:8]} {c['subject']}")
        for u in c["units"]:
            print(f"   {'executed' if u['executed_v2'] else 'NOT RUN '}  {u['file']}::{u['qualname']} ({u['kind']})")
        for o in c["opaque"]:
            print(f"   no oracle  {o['file']} ({o['category']})")
        for s in c["skipped"]:
            print(f"   skipped    {s['file']} ({s['category']})")

    from .s1 import s1_commit, render
    shas = git(d, "log", "--format=%H", "-n3").split()
    head, base = shas[1], shas[2]
    rep = s1_commit("toycart", base, head)
    git(d, "checkout", "-f", "-q", "main")
    dump(RESULTS / "fixture" / "s1.json", rep)
    print("\n== S1: behaviour-change report for commit 2 ==")
    print(render(rep))

    from .mutants_run import candidate_functions, index_run, run_function, summarize
    git(d, "checkout", "-f", "-q", base)
    try:
        funcs = candidate_functions(d, ["src/cart/core.py", "src/cart/report.py"], min_stmts=1)
        by_func, _ = index_run("toycart", funcs)
        records = [run_function("toycart", rel, q, by_func.get(f"{rel}::{q}", []))
                   for rel, q in funcs if by_func.get(f"{rel}::{q}")]
    finally:
        git(d, "checkout", "-f", "-q", "main")
    dump(RESULTS / "fixture" / "mutants.json", records)
    print("\n== seeded faults on commit 1 ==")
    for r in records:
        for m in r["mutants"]:
            verdict = "killed by tests" if m["killed_by_tests"] else (
                "SURVIVED, surfaced by S1" if m["s1_changed"] else "SURVIVED, silent")
            print(f"   {r['function']:38s} {m['desc']:28s} {verdict}")
    print(json.dumps(summarize(records), indent=1))


if __name__ == "__main__":
    main()
