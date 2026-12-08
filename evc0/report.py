"""Aggregate results/ into the Phase 0 gate numbers.

    python3 -m evc0.report

Denominators for applicability (all shown, none hidden):
  D1  Python source units (functions and module-level blocks) with executable changed lines
  D2  D1 + other code and runtime data/config files (each file one unit, no oracle in the spike)
  D3  D2 + build and CI files
Units of a repo whose environment could not be built count as "not executed".
Units of commits beyond the per-repo run cap were not measured and are left out.
"""
from __future__ import annotations

import statistics
from collections import defaultdict

from .common import RESULTS, load, dump
from .repos import BY_NAME


def applicability():
    rows, totals = [], defaultdict(lambda: defaultdict(int))
    v2_times = []
    for f in sorted((RESULTS / "applicability").glob("*.json")):
        r = load(f)
        if r["name"] not in BY_NAME:
            continue
        c = defaultdict(int)
        for cm in r.get("commits", []):
            if cm.get("over_cap"):
                c["units_not_measured"] += len(cm["units"])
                continue
            if cm.get("ran") and "v2_s" in cm:
                v2_times.append(cm["v2_s"])
            for u in cm["units"]:
                c["py"] += 1
                c["py_v2"] += u["executed_v2"]
                c["py_ext"] += u["executed_ext"]
                if u["kind"] == "function":
                    c["fn"] += 1
                    c["fn_v2"] += u["executed_v2"]
            for o in cm.get("opaque", []):
                c["opaque_runtime" if o["category"] in {"other-code", "data-config"} else "opaque_build"] += 1
            c["commits"] += 1
            c["commits_run"] += bool(cm.get("ran"))
        row = dict(name=r["name"], stratum=r.get("stratum"), env_ok=r.get("env_ok"), **c)
        rows.append(row)
        for k, v in c.items():
            totals[r.get("stratum")][k] += v
            totals["ALL"][k] += v
    return rows, {k: dict(v) for k, v in totals.items()}, v2_times


def rate(n, d):
    return f"{n}/{d} = {100 * n / d:.0f}%" if d else "n/a"


def mutants():
    tot = defaultdict(int)
    per = []
    for f in sorted((RESULTS / "mutants").glob("*.json")):
        r = load(f)
        c = defaultdict(int)
        for fn in r.get("functions", []):
            for m in fn["mutants"]:
                if not m["ran"]:
                    continue
                c["mutants"] += 1
                if m["killed_by_tests"]:
                    c["killed"] += 1
                else:
                    c["survived"] += 1
                    c["surv_surfaced"] += bool(m["s1_changed"])
                    c["surv_new_raise"] += bool(m["s1_new_raise"])
        per.append(dict(name=f.stem, functions=len(r.get("functions", [])), **c))
        for k, v in c.items():
            tot[k] += v
    return per, dict(tot)


def s1():
    tot = defaultdict(int)
    errors = []
    for f in sorted((RESULTS / "s1").glob("*.json")):
        for rep in load(f):
            tot["commits"] += 1
            fns = rep.get("changed_functions", [])
            tot["changed_functions"] += len(fns)
            per = rep.get("functions", {})
            tot["functions_compared"] += sum(1 for st in per.values() if st.get("compared"))
            tot["functions_with_change"] += sum(1 for st in per.values() if st.get("changed"))
            tot["new_functions"] += len(rep.get("new_functions", []))
            for e in rep.get("errors", []):
                tot["error_" + e["claim"]] += 1
                errors.append(dict(e, repo=f.stem, commit=rep["head"][:10], subject=rep.get("subject")))
    return dict(tot), errors


def main():
    rows, totals, v2 = applicability()
    print("== applicability (oracle: existing tests only, budget 90 s) ==")
    print(f"{'repo':16s}{'stratum':9s}{'env':5s}{'D1 py units':>16s}{'functions':>16s}{'ext budget':>16s}  opaque(rt/build)")
    for r in rows:
        print(f"{r['name']:16s}{str(r['stratum']):9s}{'ok' if r['env_ok'] else 'FAIL':5s}"
              f"{rate(r.get('py_v2', 0), r.get('py', 0)):>16s}{rate(r.get('fn_v2', 0), r.get('fn', 0)):>16s}"
              f"{rate(r.get('py_ext', 0), r.get('py', 0)):>16s}  {r.get('opaque_runtime', 0)}/{r.get('opaque_build', 0)}")
    for k, t in totals.items():
        py, hit = t.get("py", 0), t.get("py_v2", 0)
        d2 = py + t.get("opaque_runtime", 0)
        d3 = d2 + t.get("opaque_build", 0)
        print(f"-- {k}: D1 {rate(hit, py)}  D2 {rate(hit, d2)}  D3 {rate(hit, d3)}  "
              f"functions {rate(t.get('fn_v2', 0), t.get('fn', 0))}  not measured (over cap) {t.get('units_not_measured', 0)}")
    if v2:
        print(f"V2 wall time per executed commit: median {statistics.median(v2):.0f} s, max {max(v2):.0f} s, n={len(v2)}")
    mper, mtot = mutants()
    print("\n== seeded faults (library stratum) ==")
    for r in mper:
        print(f"{r['name']:16s} functions {r['functions']}  mutants {r.get('mutants', 0)}  killed by tests {r.get('killed', 0)}"
              f"  survived {r.get('survived', 0)}  of those surfaced by S1 {r.get('surv_surfaced', 0)}")
    print("-- total:", mtot)
    stot, errors = s1()
    print("\n== S1 on real commits ==")
    print(stot)
    for e in errors[:30]:
        print("  ", e["repo"], e["commit"], e["claim"], e.get("function") or e.get("test"), "|", (e.get("subject") or "")[:50])
    dump(RESULTS / "phase0_summary.json", dict(applicability_rows=rows, applicability_totals=totals,
                                               v2_times=v2, mutants=mper, mutants_total=mtot,
                                               s1_total=stot, s1_errors=errors))


if __name__ == "__main__":
    main()
