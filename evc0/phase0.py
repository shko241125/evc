"""Phase 0, deterministic part, as one command.

    python3 -m evc0.phase0                 # all 20 repositories
    python3 -m evc0.phase0 pluggy click    # a subset

Per repository, in order (one shared checkout, so strictly sequential):
  1 env            clone, build the test environment from the repo's own declarations
  2 applicability  share of changed units whose changed lines ran inside the budget
  3 s1             behaviour-change reports for the recent commits that changed functions
  4 mutants        (library stratum) seeded faults: existing tests vs. the base-version oracle
Three repositories run in parallel. Everything that executes repository code goes
through the sandbox in common.py. Results land in results/; `python3 -m evc0.report`
prints the gate numbers. Stages 2 to 4 skip work whose result file already exists.
"""
from __future__ import annotations

import os
import random
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from .common import RESULTS, dump, load, git, classify, ensure_box
from .envsetup import setup, repo_dir
from .repos import REPOS, BY_NAME

S1_COMMITS_PER_REPO = 4
MUTANT_FUNCTIONS_PER_REPO = 4
MUTANTS_PER_FUNCTION = 8
SEED = 0


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def stage_s1(name, app):
    from .s1 import s1_commit
    out = []
    todo = [c for c in app["commits"] if c.get("ran") and any(u["kind"] == "function" for u in c["units"])]
    for c in todo[:S1_COMMITS_PER_REPO]:
        try:
            rep = s1_commit(name, c["base"], c["sha"], budget=180)
        except Exception as e:
            rep = dict(base=c["base"], head=c["sha"], error=repr(e)[:400])
        rep["subject"] = c["subject"]
        out.append(rep)
        log(name, "s1", c["sha"][:8], "errors:", len(rep.get("errors", [])),
            "changed fns:", sum(1 for st in rep.get("functions", {}).values() if st.get("changed")))
    return out


def stage_mutants(name):
    from .mutants_run import candidate_functions, index_run, run_function
    d = repo_dir(name)
    files = [f for f in git(d, "ls-files", "*.py").splitlines() if classify(f) == "py-src"]
    cands = candidate_functions(d, files, min_stmts=4)
    by_func, idx = index_run(name, cands, budget=300)
    eligible = sorted((rel, q) for rel, q in cands if by_func.get(f"{rel}::{q}"))
    picked = random.Random(f"{SEED}:{name}").sample(eligible, min(MUTANT_FUNCTIONS_PER_REPO, len(eligible)))
    out = dict(candidates=len(cands), reached_by_tests=len(eligible), index_s=idx["s"],
               index_truncated=idx["truncated"], functions=[])
    for rel, q in picked:
        try:
            rec = run_function(name, rel, q, by_func[f"{rel}::{q}"], MUTANTS_PER_FUNCTION, SEED, budget=90)
        except Exception as e:
            rec = dict(function=f"{rel}::{q}", error=repr(e)[:400], mutants=[])
        out["functions"].append(rec)
        log(name, "mutants", q, "killed", sum(m["killed_by_tests"] for m in rec["mutants"]),
            "/", len(rec["mutants"]))
    return out


def repo_pipeline(name):
    try:
        envf = RESULTS / "env" / f"{name}.json"
        # Offline (a VM without a network card): never try to build an environment, use what "prepare" left.
        offline = bool(os.environ.get("EVC0_OFFLINE"))
        if envf.exists() and (offline or load(envf).get("ok")):
            info = load(envf)
        elif offline:
            info = dict(name=name, stratum=BY_NAME[name]["stratum"], ok=False, error="not prepared")
        else:
            info = setup(name)
        dump(envf, info)
        log(name, "env", "ok" if info.get("ok") else "FAILED", "collected", info.get("collected"))

        from .applicability import measure_repo
        appf = RESULTS / "applicability" / f"{name}.json"
        app = load(appf) if appf.exists() else measure_repo(name)
        dump(appf, app)
        if not info.get("ok"):
            return
        s1f = RESULTS / "s1" / f"{name}.json"
        if not s1f.exists():
            dump(s1f, stage_s1(name, app))
        mf = RESULTS / "mutants" / f"{name}.json"
        if BY_NAME[name]["stratum"] == "library" and not mf.exists():
            git(repo_dir(name), "checkout", "-f", "-q", info["head"])
            dump(mf, stage_mutants(name))
        log(name, "done")
    except Exception:
        log(name, "PIPELINE ERROR", traceback.format_exc()[-800:])


def main():
    names = sys.argv[1:] or [r["name"] for r in REPOS]
    ensure_box()
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=3) as ex:
        list(ex.map(repo_pipeline, names))
    log("all done in", round((time.time() - t0) / 60, 1), "min")


if __name__ == "__main__":
    main()
